$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$dockerBin = Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin'
if ((Test-Path $dockerBin) -and -not ($env:PATH -split ';' | Where-Object { $_ -eq $dockerBin })) {
    $env:PATH = "$dockerBin;$env:PATH"
}

docker compose -f docker-compose.yaml -f docker-compose.local-ai.yaml --profile tunnel down
