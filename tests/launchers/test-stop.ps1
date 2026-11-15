# Identity and stop selection tests. All process/network/stop commands are mocks.
$ErrorActionPreference = 'Stop'
$testWorkspaceRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
. (Join-Path $testWorkspaceRoot 'stop.ps1')

$testRoot = $projectRoot
$basePython = 'C:\Python310\python.exe'
$venvPython = Join-Path $testRoot 'backend\.venv\Scripts\python.exe'
$serverPath = Join-Path $testRoot 'backend\server.py'
$birth = [datetime]'2026-01-01T00:00:00Z'
$script:CasesPassed = 0

function New-TestProcess {
    param([int]$Number, [string]$Executable, [string]$Arguments, [int]$Parent = 0)
    return [pscustomobject]@{
        ProcessId = $Number; ParentProcessId = $Parent; Name = 'python.exe'
        ExecutablePath = $Executable; CommandLine = ('"{0}" {1}' -f $Executable, $Arguments)
        CreationDate = $birth
    }
}

function Reset-TestState {
    $script:Records = @{}
    $script:Listeners = @()
    $script:StoppedIds = @()
    $script:QueryCounts = @{}
    $script:ChangedIdentity = 0
}

function Get-NetTCPConnection {
    [CmdletBinding()]
    param([string]$State)
    return $script:Listeners
}

function Get-CimInstance {
    [CmdletBinding()]
    param([string]$ClassName, [string]$Filter)
    $number = [int]([regex]::Match($Filter, '\d+').Value)
    $script:QueryCounts[$number] = 1 + $script:QueryCounts[$number]
    $record = $script:Records[$number]
    if ($number -eq $script:ChangedIdentity -and $script:QueryCounts[$number] -gt 1) {
        $record = $record.PSObject.Copy()
        $record.CreationDate = $record.CreationDate.AddSeconds(1)
    }
    return $record
}

function Stop-Process {
    [CmdletBinding()]
    param([int]$Id, [switch]$Force)
    $script:StoppedIds += $Id
}

function Set-TestListener {
    param([int[]]$Owners)
    $script:Listeners = @($Owners | ForEach-Object {
        [pscustomobject]@{ LocalPort = 8765; OwningProcess = $_ }
    })
}

function Assert-Test {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
    $script:CasesPassed++
}

function Assert-Refused {
    $rejected = $false
    try { Invoke-MrtForceStop -Port 8765 *> $null } catch { $rejected = $true }
    Assert-Test ($rejected -and $script:StoppedIds.Count -eq 0) 'Expected refusal with no stopped process.'
}

if ((Get-Command Stop-Process).CommandType -ne 'Function') {
    throw 'Process stop mock is missing; refusing to run tests.'
}

Reset-TestState
Invoke-MrtForceStop -Port 8765 *> $null
Assert-Test ($script:StoppedIds.Count -eq 0) 'No-listener case should be a no-op.'

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython '-m http.server 8765'
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython 'D:\Other\backend\server.py --port 8765'
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython ('"{0}" --port 8765' -f $serverPath)
Set-TestListener @(100)
Invoke-MrtForceStop -Port 8765 *> $null
Assert-Test ($script:StoppedIds.Count -eq 1 -and $script:StoppedIds[0] -eq 100) 'Absolute local entry must select only its exact PID.'

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython 'backend/server.py --port 8765' 200
$script:Records[200] = New-TestProcess 200 $venvPython 'backend/server.py --port 8765'
Set-TestListener @(100)
Invoke-MrtForceStop -Port 8765 *> $null
Assert-Test ($script:StoppedIds.Count -eq 1 -and $script:StoppedIds[0] -eq 100) 'Venv delegation must stop the verified child only.'

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython 'backend/server.py --port 8765' 200
$script:Records[200] = New-TestProcess 200 'D:\Other\backend\.venv\Scripts\python.exe' 'backend/server.py --port 8765'
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython 'backend/server.py --port 8765' 200
$script:Records[200] = New-TestProcess 200 $venvPython 'backend/server.py --port 9999'
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython 'backend/server.py --port 8765' 200
$script:Records[200] = New-TestProcess 200 $venvPython 'backend/server.py --port 8765'
$script:Records[200].CreationDate = $birth.AddSeconds(1)
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$moduleArguments = '-m uvicorn app.application:build_app --factory --app-dir "{0}" --port 8765' -f (Join-Path $testRoot 'backend\src')
$script:Records[100] = New-TestProcess 100 $basePython $moduleArguments
Set-TestListener @(100)
Invoke-MrtForceStop -Port 8765 *> $null
Assert-Test ($script:StoppedIds.Count -eq 1 -and $script:StoppedIds[0] -eq 100) 'Module entry needs a verified local app directory.'

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython '-m uvicorn app.application:build_app --factory --port 8765'
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$script:Records[100] = New-TestProcess 100 $venvPython '-m uvicorn app.application:build_app --app-dir D:\Other\src --port 8765'
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$duplicateDirectories = $moduleArguments + ' --app-dir D:\Other\src'
$script:Records[100] = New-TestProcess 100 $basePython $duplicateDirectories
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython ('"{0}" --port 8765' -f $serverPath)
$script:Records[200] = New-TestProcess 200 $basePython '-m http.server 8765'
Set-TestListener @(100, 200)
Assert-Refused

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython ('"{0}" --port 8765' -f $serverPath)
$script:ChangedIdentity = 100
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython ('"{0}" --port 8765' -f $serverPath)
$script:Records[100].Name = 'another.exe'
Set-TestListener @(100)
Assert-Refused

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython ('-I "{0}" --port 8765' -f $serverPath)
Set-TestListener @(100)
Invoke-MrtForceStop -Port 8765 *> $null
Assert-Test ($script:StoppedIds.Count -eq 1 -and $script:StoppedIds[0] -eq 100) 'Isolated local absolute entry must select its exact PID.'

Reset-TestState
$script:Records[100] = New-TestProcess 100 $basePython '-I backend/server.py --port 8765' 200
$script:Records[200] = New-TestProcess 200 $venvPython '-I backend/server.py --port 8765'
Set-TestListener @(100)
Invoke-MrtForceStop -Port 8765 *> $null
Assert-Test ($script:StoppedIds.Count -eq 1 -and $script:StoppedIds[0] -eq 100) 'Isolated venv delegation must verify the same isolated arguments.'

foreach ($foreignEntry in @('-I D:\Other\backend\server.py --port 8765',
        '-I -m uvicorn app.application:build_app --app-dir D:\Other\src --port 8765')) {
    Reset-TestState
    $script:Records[100] = New-TestProcess 100 $venvPython $foreignEntry
    Set-TestListener @(100)
    Assert-Refused
}

Write-Output "$script:CasesPassed guarded-stop checks passed. All process stops were mocked."
