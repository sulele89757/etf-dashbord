# 一条命令启动看板（Windows / PowerShell）
#
#   pwsh deploy/up.ps1
#
# 做的事：首次运行自动生成 deploy/.env（含随机口令）→ 构建镜像 → 启动 app/collector/caddy
#        → 等健康检查通过 → 打印访问地址与口令。
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

# 首次运行生成随机口令，避免所有人拿到同一个默认密码
if (-not (Test-Path '.env')) {
    $bytes = New-Object byte[] 9
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $suffix = ([Convert]::ToBase64String($bytes) -replace '[^A-Za-z0-9]', '').Substring(0, 10)
    $password = "etf-$suffix"
    @(
        '# 由 deploy/up.ps1 自动生成',
        'SITE_ADDRESS=:8080',
        'BASIC_AUTH_USER=viewer',
        "BASIC_AUTH_PASSWORD=$password",
        'TZ=Asia/Shanghai'
    ) | Set-Content '.env' -Encoding utf8
    Write-Host "[up] 已生成 deploy/.env，口令：viewer / $password" -ForegroundColor Yellow
}

$settings = @{}
Get-Content '.env' | ForEach-Object {
    if ($_ -match '^\s*([A-Z_]+)\s*=\s*(.+)$') { $settings[$matches[1]] = $matches[2].Trim() }
}
$user = if ($settings['BASIC_AUTH_USER']) { $settings['BASIC_AUTH_USER'] } else { 'viewer' }
$pass = $settings['BASIC_AUTH_PASSWORD']

Write-Host '[up] 构建并启动（首次约 2–3 分钟）……'
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { throw 'docker compose 启动失败，请检查上方日志' }

Write-Host '[up] 等待服务健康检查……'
$healthy = $false
for ($i = 0; $i -lt 60; $i++) {
    $state = (docker inspect -f '{{.State.Health.Status}}' etf-app 2>$null)
    if ($state -eq 'healthy') { $healthy = $true; break }
    Start-Sleep -Seconds 5
}

$url = 'http://127.0.0.1:8080'
if ($healthy) {
    Write-Host "[up] 服务已就绪：$url" -ForegroundColor Green
} else {
    Write-Host "[up] 健康检查未通过，先看日志：docker compose logs -f app" -ForegroundColor Red
}
Write-Host "[up] 访问口令：$user / $pass"
Write-Host '[up] 停止：docker compose down ｜ 重建数据：docker compose restart collector 前先删 data/dashboard.db'
