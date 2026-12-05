param(
    [switch]$WithTunnel,
    [string]$OllamaModel = 'qwen2.5:3b'
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$dockerBin = Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin'
if ((Test-Path $dockerBin) -and -not ($env:PATH -split ';' | Where-Object { $_ -eq $dockerBin })) {
    $env:PATH = "$dockerBin;$env:PATH"
}

$dockerRunning = $false
& {
    $ErrorActionPreference = 'Continue'
    docker info *> $null
    if ($LASTEXITCODE -eq 0) {
        $script:dockerRunning = $true
    }
}
if (-not $dockerRunning) {
    Write-Host 'Starting Docker Desktop...'
    docker desktop start
    if ($LASTEXITCODE -ne 0) {
        throw 'Failed to start Docker Desktop.'
    }
}

$composeArgs = @('-f', 'docker-compose.yaml', '-f', 'docker-compose.local-ai.yaml')
if ($WithTunnel) {
    $composeArgs += @('--profile', 'tunnel')
}
$composeArgs += @('up', '-d', '--remove-orphans')

Write-Host 'Starting Dograh + local AI services (Ollama, Speaches/Whisper, Kokoro)...'
docker compose @composeArgs
if ($LASTEXITCODE -ne 0) {
    throw "docker compose up failed with exit code $LASTEXITCODE"
}

Write-Host 'Waiting for Ollama server to be ready...'
$ollamaReady = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        Invoke-RestMethod -Uri 'http://localhost:11434/api/tags' -TimeoutSec 2 *> $null
        $ollamaReady = $true
        break
    } catch {
        Start-Sleep -Seconds 1
    }
}
if (-not $ollamaReady) {
    throw 'Ollama server did not become ready on port 11434 in time.'
}

Write-Host "Ensuring Ollama model '$OllamaModel' is pulled..."
$modelsOutput = & {
    $ErrorActionPreference = 'Continue'
    docker exec ollama ollama list 2>&1 | Out-String
}
if (-not ($modelsOutput -match [regex]::Escape($OllamaModel))) {
    docker exec ollama ollama pull $OllamaModel
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to pull Ollama model '$OllamaModel'."
    }
}

Write-Host 'Ensuring Speaches STT and Piper Fast TTS models are ready & warmed...'
try {
    $speachesModels = (Invoke-RestMethod -Uri 'http://localhost:8001/v1/models' -TimeoutSec 5).data.id
    if ($speachesModels -notcontains 'Systran/faster-whisper-small') {
        Invoke-WebRequest -UseBasicParsing -Method Post -Uri 'http://localhost:8001/v1/models/Systran%2Ffaster-whisper-small' -TimeoutSec 180 *> $null
    }
    if ($speachesModels -notcontains 'speaches-ai/piper-en_US-amy-medium') {
        Invoke-WebRequest -UseBasicParsing -Method Post -Uri 'http://localhost:8001/v1/models/speaches-ai%2Fpiper-en_US-amy-medium' -TimeoutSec 180 *> $null
    }
    Invoke-RestMethod -Method Post -Uri 'http://localhost:8090/v1/audio/speech' -ContentType 'application/json' -Body '{"model":"speaches-ai/piper-en_US-amy-medium","input":"Namaste!","voice":"amy","response_format":"pcm"}' -TimeoutSec 20 *> $null
} catch {}
try {
    Invoke-RestMethod -Method Post -Uri 'http://localhost:11434/api/generate' -ContentType 'application/json' -Body ('{"model":"' + $OllamaModel + '","prompt":"hi","stream":false}') -TimeoutSec 120 *> $null
} catch {}

Write-Host ''
Write-Host 'Dograh Local AI stack is running!' -ForegroundColor Green
Write-Host '  Dograh UI:       http://localhost:3010'
Write-Host '  Dograh API:      http://localhost:8000'
Write-Host '  Shashvat DB API: http://localhost:8090/health'
Write-Host '  Ollama API:      http://localhost:11434  (inside Docker: http://ollama:11434/v1)'
Write-Host '  Speaches (STT):  http://localhost:8001   (inside Docker: http://speaches:8000/v1)'
