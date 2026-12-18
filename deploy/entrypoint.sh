#!/bin/sh
# 容器入口：保证「一条命令启动」成立。
#
# 首次启动时 data/dashboard.db 不存在，直接起 uvicorn 会让所有接口 500。
# 这里先尝试采集（最多 5 次），采集成功后正常启动服务；
# 若外网不通，仍会启动服务（页面显示降级），由 collector 容器在交易时段继续重试。
set -e

DB=/app/data/dashboard.db
CONFIG_DIR=/app/config
EXAMPLE_SRC=/app/deploy/funds.example.json

# 独立部署或 compose 首次启动时，宿主机挂载的 config/ 可能是空目录，镜像内自带的
# 示例配置会被挂载覆盖而不可见；这里把示例模板补到挂载卷，供页面空态指引复制为
# config/funds.json。只补 funds.example.json，不自动创建运行期 funds.json，也不覆盖已有文件。
if [ -d "$CONFIG_DIR" ] || mkdir -p "$CONFIG_DIR" 2>/dev/null; then
    if [ ! -f "$CONFIG_DIR/funds.example.json" ] && [ -f "$EXAMPLE_SRC" ]; then
        if cp "$EXAMPLE_SRC" "$CONFIG_DIR/funds.example.json" 2>/dev/null; then
            echo "[entrypoint] 已补齐示例配置 config/funds.example.json（不会自动创建 config/funds.json，请按页面空态指引复制）"
        else
            echo "[entrypoint] 警告：示例配置未能写入 /app/config，请手动复制示例模板"
        fi
    fi
else
    echo "[entrypoint] 警告：/app/config 不可写，未补齐示例配置，请手动复制示例模板"
fi

if [ ! -f "$DB" ]; then
    # 主库缺失时，目录里残留的 -wal/-shm 属于上一份库；不清掉的话 SQLite 打开新库
    # 会尝试用不匹配的 WAL 做恢复，可能直接报错或读出脏数据
    rm -f "$DB-wal" "$DB-shm"
    echo "[entrypoint] 未发现数据库，开始首次采集……"
    i=1
    while [ "$i" -le 5 ]; do
        if python -m ingest.build_db; then
            echo "[entrypoint] 首次采集完成（第 $i 次尝试）"
            break
        fi
        echo "[entrypoint] 第 $i 次采集失败，10 秒后重试（可能是外网不通）"
        i=$((i + 1))
        sleep 10
    done
fi

if [ ! -f "$DB" ]; then
    echo "[entrypoint] 警告：仍无数据库，服务将以降级状态启动，等待 collector 补数"
fi

exec python -m uvicorn server.app:app --host 0.0.0.0 --port 8770 --log-level warning
