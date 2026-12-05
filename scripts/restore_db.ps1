param(
    [Parameter(Mandatory = $true)][string]$DumpFile,
    [Parameter(Mandatory = $true)][string]$TargetDb,
    [string]$ProjectName = $(if ($env:COMPOSE_PROJECT_NAME) { $env:COMPOSE_PROJECT_NAME } else { "dis-rep-pilot" })
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path $DumpFile)) {
    throw "Dump not found: $DumpFile"
}

$dbUser = (docker compose -p $ProjectName exec -T db printenv POSTGRES_USER).Trim()
$dbName = (docker compose -p $ProjectName exec -T db printenv POSTGRES_DB).Trim()
if ($TargetDb -eq $dbName) {
    throw "Refusing to restore over the live database $dbName. Choose a separate target."
}

docker compose -p $ProjectName exec -T db psql -U $dbUser -d postgres -v ON_ERROR_STOP=1 `
    -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$TargetDb' AND pid <> pg_backend_pid();" `
    -c "DROP DATABASE IF EXISTS `"$TargetDb`";" `
    -c "CREATE DATABASE `"$TargetDb`" OWNER `"$dbUser`";"

Get-Content -Path $DumpFile -Raw | docker compose -p $ProjectName exec -T db psql -U $dbUser -d $TargetDb -v ON_ERROR_STOP=1
Write-Host "Restored $DumpFile into $TargetDb"
