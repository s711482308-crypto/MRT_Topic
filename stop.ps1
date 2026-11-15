param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8765
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path

function Test-MrtExactPath {
    param([string]$Candidate, [string]$Expected)
    if (-not $Candidate -or -not [IO.Path]::IsPathRooted($Candidate)) { return $false }
    try {
        return [string]::Equals([IO.Path]::GetFullPath($Candidate),
            [IO.Path]::GetFullPath($Expected), [StringComparison]::OrdinalIgnoreCase)
    } catch { return $false }
}

function Get-MrtArguments {
    param([string]$CommandLine)
    # Server paths may be quoted; embedded quotes are not valid entry paths.
    return @([regex]::Matches($CommandLine, '"[^"]*"|\S+') |
        ForEach-Object { $_.Value.Trim('"') })
}

function Get-MrtEntryKind {
    param([string[]]$Arguments, [string]$Root)
    $entryIndex = 1
    if ($Arguments.Count -gt 1 -and $Arguments[1] -ceq '-I') { $entryIndex++ }
    if ($Arguments.Count -le $entryIndex) { return $null }
    if (Test-MrtExactPath $Arguments[$entryIndex] (Join-Path $Root 'backend\server.py')) {
        return 'absolute'
    }
    if ($Arguments[$entryIndex].Replace('/', '\') -in @('backend\server.py', '.\backend\server.py')) {
        return 'relative'
    }
    if ($Arguments.Count -gt $entryIndex + 2 -and $Arguments[$entryIndex] -eq '-m' -and
        $Arguments[$entryIndex + 1] -eq 'uvicorn' -and
        $Arguments[$entryIndex + 2] -eq 'app.application:build_app') {
        return 'module'
    }
    return $null
}

function Test-MrtOwnedProcess {
    param($ProcessRecord, [string]$Root)
    if ($null -eq $ProcessRecord -or $ProcessRecord.Name -notin @('python.exe', 'pythonw.exe') -or
        -not $ProcessRecord.CommandLine -or $null -eq $ProcessRecord.CreationDate) { return $false }
    $arguments = @(Get-MrtArguments $ProcessRecord.CommandLine)
    if ($arguments.Count -eq 0 -or
        -not (Test-MrtExactPath $arguments[0] $ProcessRecord.ExecutablePath)) { return $false }
    $kind = Get-MrtEntryKind $arguments $Root
    if ($null -eq $kind) { return $false }
    if ($kind -eq 'absolute') { return $true }

    if ($kind -eq 'module') {
        $appDirectories = @()
        $entryIndex = 1
        if ($arguments[1] -ceq '-I') { $entryIndex++ }
        for ($index = $entryIndex + 3; $index -lt $arguments.Count; $index++) {
            if ($arguments[$index] -eq '--app-dir') {
                if ($index + 1 -ge $arguments.Count) { return $false }
                $appDirectories += $arguments[$index + 1]
                $index++
            } elseif ($arguments[$index].StartsWith('--app-dir=')) {
                $appDirectories += $arguments[$index].Substring('--app-dir='.Length)
            }
        }
        if ($appDirectories.Count -gt 0) {
            # An explicit foreign or repeated app directory overrides venv
            # provenance; never accept an earlier matching duplicate flag.
            return $appDirectories.Count -eq 1 -and
                (Test-MrtExactPath $appDirectories[0] (Join-Path $Root 'backend\src'))
        }
    }

    $venvPython = Join-Path $Root 'backend\.venv\Scripts\python.exe'
    if (Test-MrtExactPath $ProcessRecord.ExecutablePath $venvPython) { return $true }
    # Windows venv stubs can delegate to base Python. Its direct parent must
    # be this workspace's stub with the same arguments and an earlier birth.
    $parentProcessId = [int]$ProcessRecord.ParentProcessId
    if ($parentProcessId -le 0) { return $false }
    $parentRecord = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $parentProcessId"
    if ($null -eq $parentRecord -or $parentRecord.Name -notin @('python.exe', 'pythonw.exe') -or
        -not (Test-MrtExactPath $parentRecord.ExecutablePath $venvPython) -or
        $null -eq $parentRecord.CreationDate -or $parentRecord.CreationDate -gt $ProcessRecord.CreationDate) {
        return $false
    }
    $parentArguments = @(Get-MrtArguments $parentRecord.CommandLine)
    if ($parentArguments.Count -ne $arguments.Count -or
        -not (Test-MrtExactPath $parentArguments[0] $venvPython)) { return $false }
    for ($index = 1; $index -lt $arguments.Count; $index++) {
        if ($arguments[$index] -cne $parentArguments[$index]) { return $false }
    }
    return $true
}

function Invoke-MrtForceStop {
    param([ValidateRange(1, 65535)][int]$Port)
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop |
        Where-Object LocalPort -eq $Port)
    $listenerIds = @($listeners.OwningProcess | Sort-Object -Unique)
    if ($listenerIds.Count -eq 0) {
        Write-Host "No listener on port $Port; MRT is already stopped."
        return
    }

    $verified = @()
    # Verify every owner before stopping any of them, including IPv4/IPv6.
    foreach ($targetProcessId in $listenerIds) {
        $serverRecord = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $targetProcessId"
        if (-not (Test-MrtOwnedProcess $serverRecord $projectRoot)) {
            throw "Refusing to stop PID $targetProcessId on port ${Port}: it is not a verified server for $projectRoot."
        }
        $verified += $serverRecord
    }

    foreach ($serverRecord in $verified) {
        $targetProcessId = [int]$serverRecord.ProcessId
        $currentRecord = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $targetProcessId"
        if ($null -eq $currentRecord) { continue }
        if ($currentRecord.CreationDate -ne $serverRecord.CreationDate -or
            -not (Test-MrtOwnedProcess $currentRecord $projectRoot)) {
            throw "Refusing to stop PID ${targetProcessId}: process identity changed."
        }
        $currentListeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop |
            Where-Object { $_.LocalPort -eq $Port -and $_.OwningProcess -eq $targetProcessId })
        if ($currentListeners.Count -eq 0) { continue }
        Stop-Process -Id $targetProcessId -Force -ErrorAction Stop
        Write-Host "Stopped verified MRT server PID $targetProcessId on port $Port."
    }
}

# Dot-sourcing exposes the pure identity checks for tests without stopping.
if ($MyInvocation.InvocationName -ne '.') {
    try {
        Invoke-MrtForceStop -Port $Port
        exit 0
    } catch {
        Write-Error $_ -ErrorAction Continue
        exit 1
    }
}
