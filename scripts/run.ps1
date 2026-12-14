# 本地一键启动：先确保库存在，再起服务
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$env:PYTHONIOENCODING = 'utf-8'

if (-not (Test-Path 'data/dashboard.db')) {
    Write-Host '未发现数据库，先执行采集……'
    python -m ingest.build_db
}

Write-Host '启动看板：http://127.0.0.1:8770'
python -m uvicorn server.app:app --host 127.0.0.1 --port 8770
