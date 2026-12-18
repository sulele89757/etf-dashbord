#!/bin/sh
# 一条命令启动看板（Linux VPS）
#
#   sh deploy/up.sh
#
# 首次运行分别生成入口和长期台随机凭据、配置代理模式 → 启动三件套 → 打印访问方式。
# 已有 deploy/.env 只读校验，不改写、不注入、不打印旧口令；缺代理令牌或写密钥时提示补配置。
set -eu
# 默认按真实脚本所在仓库定位；测试入口要求显式夹具根目录与绝对 Docker 可执行文件，
# 拒绝半配置的测试入口，避免测试意外运行真实部署。
project_root=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
docker_bin=docker
if [ -n "${ETF_DEPLOY_TEST_ROOT:-}" ]; then
    if [ -z "${ETF_DEPLOY_TEST_DOCKER:-}" ]; then
        echo '[up] 错误：临时部署测试必须同时指定 ETF_DEPLOY_TEST_ROOT 与 ETF_DEPLOY_TEST_DOCKER。' >&2
        exit 1
    fi
    project_root=$ETF_DEPLOY_TEST_ROOT
    docker_bin=$ETF_DEPLOY_TEST_DOCKER
fi
cd "$project_root"
umask 077
if [ -f deploy/docker-compose.yml ]; then
    deploy_dir=deploy
    private_env="$project_root/deploy/.env"
    public_url=http://127.0.0.1:8080
elif [ -f docker-compose.standalone.yml ]; then
    deploy_dir=$project_root
    # 环境文件跟随独立 Compose 所在的根目录，和镜像的上级构建上下文无关。
    private_env="$project_root/.env"
    public_url=http://127.0.0.1:18880
else
    echo '[up] 错误：未找到 deploy/docker-compose.yml 或项目根的 docker-compose.standalone.yml。' >&2
    exit 1
fi

if [ ! -f "$private_env" ]; then
    # 两个角色分别用系统随机源生成，保留入口原有强度；不能用同一串。
    suffix=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 10)
    write_secret=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
    proxy_secret=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
    {
        echo '# 由 up.sh 首次生成；含跨容器秘密，保持仅当前用户可读，勿提交'
        echo 'SITE_ADDRESS=:8080'
        echo 'BASIC_AUTH_USER=viewer'
        echo "BASIC_AUTH_PASSWORD=etf-$suffix"
        echo 'LONGTERM_WRITE_POLICY=trusted_proxy'
        echo "LONGTERM_WRITE_PASSWORD=$write_secret"
        echo 'LONGTERM_TRUSTED_PROXY_IPS=172.18.0.1'
        echo "LONGTERM_PROXY_TOKEN=$proxy_secret"
        echo 'ETF_TRUSTED_PROXY_IP=172.18.0.1'
        echo 'TZ=Asia/Shanghai'
    } > "$private_env"
    echo "[up] 新 .env 已分别随机生成入口、长期台口令和内部令牌；本次不回显任何凭据。请妥善保存 $private_env。"
fi

# 不改动原 env，不把旧密码或内部的令牌回显到 stdout；compose 本身会读取相应环境文件。
pass=$(sed -n 's/^BASIC_AUTH_PASSWORD=\(.*\)/\1/p' "$private_env" | tail -1)
if [ -z "$pass" ] || [ "$pass" = "etf-dashboard" ] || [ "${#pass}" -lt 8 ]; then
    echo "[up] 错误：当前 .env 的 BASIC_AUTH_PASSWORD 不符合要求。请按 README 手动设置强随机口令后重试。" >&2
    exit 1
fi
missing=''
for key in LONGTERM_PROXY_TOKEN LONGTERM_WRITE_PASSWORD; do
    val=$(sed -n "s/^$key=//p" "$private_env" | tail -1)
    if [ -z "$val" ]; then missing="$missing $key"; fi
done
policy=$(sed -n 's/^LONGTERM_WRITE_POLICY=//p' "$private_env" | tail -1)
if [ -n "$missing" ]; then
    echo "[up] 当前 .env 未设置：$missing。请手动补上（含 Caddy 的 LONGTERM_PROXY_TOKEN），再重启；不会改写或打印现有口令。" >&2
    exit 1
fi
if [ -z "$policy" ] || [ "$policy" = 'local' ]; then
    echo '[up] 提示：旧 .env 未指定代理写策略；本地直连模式经 Docker 写入会返回 403。按 README 手动设 LONGTERM_WRITE_POLICY=trusted_proxy。' >&2
fi

echo '[up] 构建并启动（首次约 2–3 分钟）……'
if [ "$deploy_dir" = deploy ]; then
    "$docker_bin" compose up -d --build
else
    # 不切换目录：同一路径同时传给独立 Compose 和显式 env-file，镜像上下文仍由 YAML 决定。
    "$docker_bin" compose -f "$project_root/docker-compose.standalone.yml" --env-file "$private_env" up -d --build
fi

echo '[up] 等待服务健康检查……'
i=0
while [ "$i" -lt 60 ]; do
    state=$("$docker_bin" inspect -f '{{.State.Health.Status}}' etf-app 2>/dev/null || echo unknown)
    [ "$state" = "healthy" ] && break
    i=$((i + 1))
    sleep 5
done

if [ "$state" = "healthy" ]; then
    echo "[up] 服务已就绪：$public_url"
    if [ "$deploy_dir" = "$project_root" ]; then
        echo '[up] 独立 Compose 默认只映射宿主机 18880；自动生成的 .env 中 SITE_ADDRESS=:8080 是容器内监听地址，请不要把独立 Compose 的手动 SITE_ADDRESS 改成 :18880。'
    fi
else
    echo "[up] 健康检查未通过，先看日志：docker compose logs -f app"
fi
echo "[up] 访问凭据请查看 $private_env（入口口令与长期台写口令不同；本脚本不回显）。"
echo '[up] 停止：docker compose down'
