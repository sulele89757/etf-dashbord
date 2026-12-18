# 一条命令启动看板（Windows / PowerShell）
#
#   pwsh deploy/up.ps1
#
# 首次运行分别生成入口口令、长期台写口令与内部令牌；已有 .env 只读校验、不改写、不回显。
$ErrorActionPreference = 'Stop'
# 默认跟随真实脚本位置。测试必须同时提供独立的根目录夹具和绝对 Docker 可执行文件；
# 启动后不读取调用方工作目录，也不从环境变量取 Compose 配置或候选文件路径。
$projectRoot = $PSScriptRoot
$dockerExe = 'docker'
if ($env:ETF_DEPLOY_TEST_ROOT) {
    if ($env:ETF_DEPLOY_TEST_DOCKER) {
        $projectRoot = $env:ETF_DEPLOY_TEST_ROOT
        $dockerExe = $env:ETF_DEPLOY_TEST_DOCKER
    } else {
        throw '临时部署测试必须同时指定 ETF_DEPLOY_TEST_ROOT 与 ETF_DEPLOY_TEST_DOCKER。'
    }
}
Set-Location -LiteralPath $projectRoot

if (Test-Path -LiteralPath (Join-Path $projectRoot 'deploy/docker-compose.yml') -PathType Leaf) {
    $deployDir = Join-Path $projectRoot 'deploy'
    $composeArgs = @()
    $privateEnv = Join-Path $deployDir '.env'
    $publicUrl = 'http://127.0.0.1:8080'
} elseif (Test-Path -LiteralPath (Join-Path $projectRoot 'docker-compose.standalone.yml') -PathType Leaf) {
    $deployDir = $projectRoot
    # 独立 Compose 的镜像构建上下文在上一级，但环境文件与 Compose 同目录，不能拿前者的路径。
    $privateEnv = Join-Path $deployDir '.env'
    $composeArgs = @('-f', (Join-Path $deployDir 'docker-compose.standalone.yml'), '--env-file', $privateEnv)
    $publicUrl = 'http://127.0.0.1:18880'
} else {
    throw '未找到 deploy/docker-compose.yml 或项目根的 docker-compose.standalone.yml'
}
function New-RandomSecret([int]$byteCount) {
    $raw = New-Object byte[] $byteCount
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($raw)
    return [Convert]::ToBase64String($raw).Replace('+', '-').Replace('/', '_').TrimEnd('=')
}

# 首次运行生成三份不同角色秘密，不在脚本或日志中输出。
if (-not (Test-Path -LiteralPath $privateEnv -PathType Leaf)) {
    $bytes = New-Object byte[] 9
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $suffix = ([Convert]::ToBase64String($bytes) -replace '[^A-Za-z0-9]', '').Substring(0, 10)
    $password = "etf-$suffix"
    $writeSecret = New-RandomSecret 32
    $proxySecret = New-RandomSecret 32
    [IO.File]::WriteAllText($privateEnv, (@(
        "# 由 $deployDir/up.ps1 自动生成",
        'SITE_ADDRESS=:8080',
        'BASIC_AUTH_USER=viewer',
        "BASIC_AUTH_PASSWORD=$password",
        'LONGTERM_WRITE_POLICY=trusted_proxy',
        "LONGTERM_WRITE_PASSWORD=$writeSecret",
        'LONGTERM_TRUSTED_PROXY_IPS=172.18.0.1',
        "LONGTERM_PROXY_TOKEN=$proxySecret",
        'ETF_TRUSTED_PROXY_IP=172.18.0.1',
        'TZ=Asia/Shanghai'
    ) -join "`n") + "`n", (New-Object Text.UTF8Encoding($false)))
    Write-Host '[up] 新 .env 已分别随机生成入口、长期台口令和内部令牌；本次不回显任何凭据。请妥善保管 .env。' -ForegroundColor Yellow
}

$settings = @{}
Get-Content $privateEnv -Encoding utf8 | ForEach-Object {
    if ($_ -match '^\s*([A-Z_]+)\s*=\s*(.*)$') { $settings[$matches[1]] = $matches[2].Trim() }
}
$pass = $settings['BASIC_AUTH_PASSWORD']

# 已有 .env 的口令校验：拒绝空口令、过短口令和已公开的旧默认口令（与 caddy 启动校验一致）
if (-not $pass -or $pass -eq 'etf-dashboard' -or $pass.Length -lt 8) {
    Write-Host '[up] 错误：当前 .env 的 BASIC_AUTH_PASSWORD 不符合要求。请手动设置强随机口令后重试。' -ForegroundColor Red
    exit 1
}
$missing = @('LONGTERM_PROXY_TOKEN', 'LONGTERM_WRITE_PASSWORD') | Where-Object { -not $settings[$_] }
if ($missing) {
    Write-Host "[up] 当前 .env 未设置：$($missing -join ' / ')。请手动补上（含 Caddy 的 LONGTERM_PROXY_TOKEN），再重启；不会改写或打印现有口令。" -ForegroundColor Red
    exit 1
}
$policy = $settings['LONGTERM_WRITE_POLICY']
if (-not $policy -or $policy -eq 'local') {
    Write-Warning '[up] 旧 .env 未指定代理写策略；本地直连模式经 Docker 写入会返回 403。按 README 手动设 LONGTERM_WRITE_POLICY=trusted_proxy。'
}

Write-Host '[up] 构建并启动（首次约 2–3 分钟）……'
if ($composeArgs.Count -gt 0) {
    & $dockerExe compose @composeArgs up -d --build
} else {
    & $dockerExe compose up -d --build
}
if ($LASTEXITCODE -ne 0) { throw 'docker compose 启动失败，请检查上方日志' }

Write-Host '[up] 等待服务健康检查……'
$healthy = $false
for ($i = 0; $i -lt 60; $i++) {
    $state = (& $dockerExe inspect -f '{{.State.Health.Status}}' etf-app 2>$null)
    if ($state -eq 'healthy') { $healthy = $true; break }
    Start-Sleep -Seconds 5
}

if ($healthy) {
    Write-Host "[up] 服务已就绪：$publicUrl" -ForegroundColor Green
    if ($deployDir -eq $projectRoot) {
        Write-Host '[up] 独立 Compose 默认只映射宿主机 18880；自动生成的 .env 中 SITE_ADDRESS=:8080 是容器内监听地址，请不要把独立 Compose 的手动 SITE_ADDRESS 改成 :18880。'
    }
} else {
    Write-Host "[up] 健康检查未通过，先看日志：docker compose logs -f app" -ForegroundColor Red
}
Write-Host '[up] 访问凭据请查看当前 .env（入口口令与长期台写口令不同；本脚本不回显）。'
Write-Host '[up] 停止：docker compose down；普通升级不要删除运行期数据库或配置。'
