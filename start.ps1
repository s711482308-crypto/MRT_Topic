param(
    [switch]$Dev,
    [ValidateRange(1, 65535)]
    [int]$Port = 8765
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$pythonPath = Join-Path $projectRoot 'backend\.venv\Scripts\python.exe'
$serverPath = Join-Path $projectRoot 'backend\server.py'
$frontendPath = Join-Path $projectRoot 'frontend'
$installStatePath = Join-Path $projectRoot 'backend\.venv\.mrt-project-hash'

function Get-InputHash([System.IO.FileInfo[]]$Files) {
    $entries = @($Files | Sort-Object FullName | ForEach-Object {
        "$($_.FullName):$((Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash)"
    })
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes(($entries -join "`n"))))
    } finally { $sha.Dispose() }
}

function Test-InputHash([string]$Path, [string]$Hash) {
    return (Test-Path -LiteralPath $Path) -and ((Get-Content -LiteralPath $Path -Raw).Trim() -eq $Hash)
}

function Test-FrontendBuild {
    $indexPath = Join-Path $projectRoot 'assets/frontend/dist/index.html'
    if (-not (Test-Path -LiteralPath $indexPath)) { return $false }
    $references = [regex]::Matches((Get-Content -LiteralPath $indexPath -Raw), '(?:src|href)="(/assets/frontend/dist/[^"]+)"')
    if (-not $references.Count) { return $false }
    foreach ($reference in $references) {
        if (-not (Test-Path -LiteralPath (Join-Path $projectRoot $reference.Groups[1].Value.TrimStart('/')) -PathType Leaf)) {
            return $false
        }
    }
    return $true
}

Push-Location -LiteralPath $projectRoot
try {
    if (-not (Test-Path -LiteralPath $pythonPath)) {
        Write-Host 'Creating backend/.venv...'
        python -I -m venv backend/.venv
        if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed.' }
    }
    # The same interpreter validates, installs and starts the service. No activation or PATH fallback.
    $environmentJson = & $pythonPath -I $serverPath --check-environment
    if ($LASTEXITCODE -ne 0) { throw 'The project virtual environment failed validation.' }
    $environmentInfo = $environmentJson | ConvertFrom-Json
    $dependencyArgs = @('-I', $serverPath, '--check-dependencies')
    if ($Dev) { $dependencyArgs += '--dev' }
    $dependencyJson = & $pythonPath @dependencyArgs
    if ($LASTEXITCODE -ne 0) { throw 'Backend dependency inspection failed.' }
    $dependencyInfo = $dependencyJson | ConvertFrom-Json
    $projectHash = Get-InputHash @(Get-Item -LiteralPath 'pyproject.toml')
    & $pythonPath -I -m pip --isolated --require-virtualenv check
    $dependenciesValid = $LASTEXITCODE -eq 0
    if (-not $dependencyInfo.ready -or -not $dependenciesValid -or -not (Test-InputHash $installStatePath $projectHash)) {
        Write-Host 'Updating dependencies in backend/.venv...'
        # --isolated ignores PIP_TARGET/PREFIX/USER; devnull also disables global/site pip.ini.
        $hadPipConfig = Test-Path Env:PIP_CONFIG_FILE
        $previousPipConfig = $env:PIP_CONFIG_FILE
        try {
            $env:PIP_CONFIG_FILE = $environmentInfo.devnull
            if (@($dependencyInfo.missing | Where-Object { $_ -match '^(torch|torchvision)([<>=!~;\[]|$)' }).Count -gt 0) {
                & $pythonPath -I -m pip --isolated --require-virtualenv install torch torchvision --index-url https://download.pytorch.org/whl/cpu
                if ($LASTEXITCODE -ne 0) { throw 'PyTorch installation failed.' }
            }
            if ($Dev) {
                & $pythonPath -I -m pip --isolated --require-virtualenv install -r backend/requirements-dev.txt
            } else {
                & $pythonPath -I -m pip --isolated --require-virtualenv install -e . -r backend/requirements.txt
            }
            if ($LASTEXITCODE -ne 0) { throw 'Backend installation failed.' }
            & $pythonPath -I -m pip --isolated --require-virtualenv check
            if ($LASTEXITCODE -ne 0) { throw 'Backend dependencies are inconsistent after installation.' }
            $verifiedJson = & $pythonPath @dependencyArgs
            if ($LASTEXITCODE -ne 0 -or -not ($verifiedJson | ConvertFrom-Json).ready) {
                throw 'Backend dependencies failed verification after installation.'
            }
            Set-Content -LiteralPath $installStatePath -Value $projectHash -Encoding ASCII
        } finally {
            if ($hadPipConfig) { $env:PIP_CONFIG_FILE = $previousPipConfig }
            else { Remove-Item Env:PIP_CONFIG_FILE -ErrorAction SilentlyContinue }
        }
    }

    $packageFiles = @(Get-Item -LiteralPath 'frontend/package.json', 'frontend/package-lock.json')
    $packageHash = Get-InputHash $packageFiles
    $packageStatePath = Join-Path $frontendPath 'node_modules/.mrt-package-hash'
    $buildStatePath = Join-Path $frontendPath 'node_modules/.mrt-build-hash'
    $frontendValid = $false
    if (Test-InputHash $packageStatePath $packageHash) {
        npm --prefix $frontendPath --global=false ls --all --offline --silent | Out-Null
        $frontendValid = $LASTEXITCODE -eq 0
    }
    if (-not $frontendValid) {
        Write-Host 'Updating frontend/node_modules...'
        npm --prefix $frontendPath --global=false ci
        if ($LASTEXITCODE -ne 0) { throw 'Frontend installation failed.' }
        Set-Content -LiteralPath $packageStatePath -Value $packageHash -Encoding ASCII
    }
    $buildFiles = @($packageFiles) + @(Get-Item -LiteralPath 'frontend/index.html', 'frontend/tsconfig.json', 'frontend/vite.config.ts')
    $buildFiles += @(Get-ChildItem -LiteralPath 'frontend/src' -File -Recurse)
    $buildFiles += @(Get-ChildItem -LiteralPath 'assets/frontend' -File -Recurse | Where-Object {
        -not $_.FullName.StartsWith((Join-Path $projectRoot 'assets\frontend\dist\'), [StringComparison]::OrdinalIgnoreCase)
    })
    $buildHash = Get-InputHash $buildFiles
    if (-not (Test-FrontendBuild) -or -not (Test-InputHash $buildStatePath $buildHash)) {
        Write-Host 'Building frontend...'
        npm --prefix $frontendPath --global=false run build
        if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' }
        if (-not (Test-FrontendBuild)) { throw 'Frontend build assets are incomplete.' }
        Set-Content -LiteralPath $buildStatePath -Value $buildHash -Encoding ASCII
    }
    Write-Host "Python environment: $($environmentInfo.prefix)"
    & $pythonPath -I $serverPath --host 127.0.0.1 --port $Port
    $serverExitCode = $LASTEXITCODE
} finally { Pop-Location }
exit $serverExitCode
