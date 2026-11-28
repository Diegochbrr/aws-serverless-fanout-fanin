param(
    [switch]$Deploy,
    [string]$StackName = "serverless-image-pipeline",
    [string]$Region = "us-east-1"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $ProjectRoot

try {
Write-Host "=== [1/5] Sincronizando Frontend estatico hacia src/api/static ===" -ForegroundColor Cyan
$StaticDest = Join-Path $ProjectRoot "src\api\static"
if (Test-Path $StaticDest) { Remove-Item $StaticDest -Recurse -Force }
New-Item -ItemType Directory -Path $StaticDest -Force | Out-Null
Copy-Item -Path (Join-Path $ProjectRoot "frontend\*") -Destination $StaticDest -Recurse -Force

Write-Host "=== [2/5] Preparando capa Linux de Pillow (manylinux2014_x86_64) SIN Docker ===" -ForegroundColor Cyan
py -3.13 scripts/build_layer.py

Write-Host "=== [3/5] Validando plantilla AWS SAM (template.yaml) ===" -ForegroundColor Cyan
sam validate --region $Region

Write-Host "=== [4/5] Construyendo artefactos con AWS SAM (sin contenedores Docker) ===" -ForegroundColor Cyan
sam build

if ($Deploy) {
    Write-Host "=== [5/5] Desplegando arquitectura Serverless + Frontend en AWS ($Region) ===" -ForegroundColor Cyan
    sam deploy --stack-name $StackName --region $Region --resolve-s3 --capabilities CAPABILITY_IAM --no-confirm-changeset
    $DashboardUrl = aws cloudformation describe-stacks --stack-name $StackName --region $Region --query "Stacks[0].Outputs[?OutputKey=='DashboardUrl'].OutputValue" --output text
    Write-Host "`n>>> Dashboard Web listo en: $DashboardUrl <<<" -ForegroundColor Green
} else {
    Write-Host "=== Build completado exitosamente ===" -ForegroundColor Green
    Write-Host "Para desplegar en tu cuenta AWS ejecuta: .\scripts\deploy.ps1 -Deploy" -ForegroundColor Yellow
}
} finally {
    Pop-Location
}
