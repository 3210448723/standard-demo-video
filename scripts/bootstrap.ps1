param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$SkillRoot = Split-Path -Parent $PSScriptRoot
$VenvDir = Join-Path $SkillRoot ".venv"
$Python = Join-Path $VenvDir "Scripts\python.exe"
$Requirements = Join-Path $SkillRoot "requirements.txt"

if ((Test-Path -LiteralPath $Python) -and -not $Force) {
    & $Python -c "import sys; print(sys.executable)" *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Existing environment is not portable; rebuilding it."
        $Force = $true
    }
}

if ($Force -and (Test-Path -LiteralPath $VenvDir)) {
    $resolved = (Resolve-Path -LiteralPath $VenvDir).Path
    $expected = [System.IO.Path]::GetFullPath($VenvDir)
    if ($resolved -ne $expected -or -not $resolved.StartsWith([System.IO.Path]::GetFullPath($SkillRoot), [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to clean a path outside the skill directory: $resolved"
    }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}

if (-not (Test-Path -LiteralPath $Python)) {
    Write-Host "Creating skill-local Python environment: $VenvDir"
    python -m venv $VenvDir
}

& $Python -m pip install --disable-pip-version-check --upgrade pip
& $Python -m pip install --disable-pip-version-check -r $Requirements
if ($LASTEXITCODE -ne 0) {
    throw "Dependency installation failed. Check network or pip index configuration."
}

Write-Host "Environment ready: $Python"
Write-Host "This script installs Python dependencies only; it does not install Chrome, OBS, JianyingPro, or Windows speech packs."
