param(
    [switch]$Deploy,
    [string]$StackName = "serverless-image-pipeline",
    [string]$Region = "us-east-1"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $ProjectRoot

try {
Write-Host "=== [1/4] Preparando capa Linux de Pillow (manylinux2014_x86_64) SIN Docker ===" -ForegroundColor Cyan
py -3.13 scripts/build_layer.py

Write-Host "=== [2/4] Validando plantilla AWS SAM (template.yaml) ===" -ForegroundColor Cyan
sam validate --region $Region

Write-Host "=== [3/4] Construyendo artefactos con AWS SAM (sin contenedores Docker) ===" -ForegroundColor Cyan
sam build

if ($Deploy) {
    Write-Host "=== [4/4] Desplegando arquitectura Serverless en AWS ($Region) ===" -ForegroundColor Cyan
    sam deploy --stack-name $StackName --region $Region --resolve-s3 --capabilities CAPABILITY_IAM --no-confirm-changeset
} else {
    Write-Host "=== Build completado exitosamente ===" -ForegroundColor Green
    Write-Host "Para desplegar en tu cuenta AWS ejecuta: .\scripts\deploy.ps1 -Deploy" -ForegroundColor Yellow
}
} finally {
    Pop-Location
}
