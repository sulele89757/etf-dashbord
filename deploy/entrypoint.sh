#!/bin/sh
# 容器入口：保证「一条命令启动」成立。
#
# 首次启动时 data/dashboard.db 不存在，直接起 uvicorn 会让所有接口 500。
# 这里先尝试采集（最多 5 次），采集成功后正常启动服务；
# 若外网不通，仍会启动服务（页面显示降级），由 collector 容器在交易时段继续重试。
set -e

DB=/app/data/dashboard.db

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
