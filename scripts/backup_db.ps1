param(
    [string]$ProjectName = $(if ($env:COMPOSE_PROJECT_NAME) { $env:COMPOSE_PROJECT_NAME } else { "dis-rep-pilot" }),
    [string]$BackupDir = "./backups"
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$outFile = Join-Path $BackupDir "reviews_$stamp.sql"

$dbName = (docker compose -p $ProjectName exec -T db printenv POSTGRES_DB).Trim()
$dbUser = (docker compose -p $ProjectName exec -T db printenv POSTGRES_USER).Trim()

docker compose -p $ProjectName exec -T db pg_dump -U $dbUser -d $dbName --no-owner --no-acl | Set-Content -Path $outFile -Encoding utf8
Write-Host "Backup written to $outFile"
