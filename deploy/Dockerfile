# 看板镜像：只装运行期依赖，代码与数据都挂在容器外
FROM python:3.12-slim

WORKDIR /app

# 复制依赖清单与源码
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY server ./server
COPY quant ./quant
COPY ingest ./ingest
COPY web ./web
COPY assets ./assets
COPY scripts ./scripts

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8

EXPOSE 8770

# 单进程即可：SQLite 只读查询，低并发场景不需要多 worker
CMD ["python", "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8770"]
