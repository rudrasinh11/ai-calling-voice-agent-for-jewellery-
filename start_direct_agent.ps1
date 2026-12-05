$ErrorActionPreference = 'Stop'

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppDir = Join-Path $RootDir 'shashvat_direct_agent'
$Candidates = @(
    (Join-Path $RootDir '.venv\Scripts\python.exe'),
    (Join-Path $RootDir 'venv\Scripts\python.exe'),
    'I:\jewellery_voice_receptionist\venv\Scripts\python.exe'
)
$PythonExe = ($Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1)
if (-not $PythonExe) {
    $PythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($PythonCmd) { $PythonExe = $PythonCmd.Source }
}
if (-not $PythonExe) {
    throw "Python executable not found. Create a venv and run: pip install -r shashvat_direct_agent/requirements.txt"
}

Write-Host "Starting Shashvat Jewels Direct AI Calling Agent on http://localhost:8095 ..." -ForegroundColor Green
Write-Host "  Live Voice WebPhone : http://localhost:8095/"
Write-Host "  Daily Rates & Admin : http://localhost:8095/admin"
Write-Host "  Exotel Webhook      : http://localhost:8095/api/exotel/inbound"

Set-Location $AppDir
& $PythonExe (Join-Path $AppDir 'app.py')
