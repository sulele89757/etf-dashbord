#!/bin/sh
# 一条命令启动看板（Linux VPS）
#
#   sh deploy/up.sh
#
# 首次运行自动生成 deploy/.env（含随机口令）→ 构建镜像 → 启动三件套 → 打印访问地址。
set -eu
cd "$(dirname "$0")"

if [ ! -f .env ]; then
    # 生成 10 位随机口令，避免默认密码上线
    suffix=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 10)
    {
        echo '# 由 deploy/up.sh 自动生成'
        echo 'SITE_ADDRESS=:8080'
        echo 'BASIC_AUTH_USER=viewer'
        echo "BASIC_AUTH_PASSWORD=etf-$suffix"
        echo 'TZ=Asia/Shanghai'
    } > .env
    echo "[up] 已生成 deploy/.env，口令：viewer / etf-$suffix"
fi

user=$(sed -n 's/^BASIC_AUTH_USER=\(.*\)/\1/p' .env | tail -1)
pass=$(sed -n 's/^BASIC_AUTH_PASSWORD=\(.*\)/\1/p' .env | tail -1)
user=${user:-viewer}

echo '[up] 构建并启动（首次约 2–3 分钟）……'
docker compose up -d --build

echo '[up] 等待服务健康检查……'
i=0
while [ "$i" -lt 60 ]; do
    state=$(docker inspect -f '{{.State.Health.Status}}' etf-app 2>/dev/null || echo unknown)
    [ "$state" = "healthy" ] && break
    i=$((i + 1))
    sleep 5
done

if [ "$state" = "healthy" ]; then
    echo "[up] 服务已就绪：http://127.0.0.1:8080"
else
    echo "[up] 健康检查未通过，先看日志：docker compose logs -f app"
fi
echo "[up] 访问口令：$user / $pass"
echo '[up] 停止：docker compose down'
