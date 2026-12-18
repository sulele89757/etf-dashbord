# 看板镜像：Python 3.12 slim + 运行期依赖
#
# 构建参数 PIP_INDEX_URL 默认走清华镜像（境内构建更快）；需要官方源时：
#   docker compose build --build-arg PIP_INDEX_URL=https://pypi.org/simple
FROM python:3.12-slim

# tzdata 用于让容器内时间是 Asia/Shanghai（market_state 依赖本地时钟判断盘中/收盘）
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*
ENV TZ=Asia/Shanghai

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -i "$PIP_INDEX_URL" -r requirements.txt

COPY server ./server
COPY quant ./quant
COPY ingest ./ingest
COPY web ./web
COPY assets ./assets
COPY scripts ./scripts
COPY deploy/entrypoint.sh ./deploy/entrypoint.sh
# 长期台示例配置：一份放进镜像的 config/ 供直接运行镜像时使用；另一份放在不被
# compose 挂载覆盖的 deploy/ 下，作为 entrypoint 首次向空挂载目录补齐示例的模板。
# 只补 funds.example.json，绝不自动生成用户私有的 config/funds.json。
COPY config/funds.example.json ./config/funds.example.json
COPY config/funds.example.json ./deploy/funds.example.json
RUN chmod +x ./deploy/entrypoint.sh

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8

EXPOSE 8770

# 首次启动没有数据库时会先采集一次，所以容器起来就能看到页面；
# entrypoint 另外负责把示例配置补齐到空的 config 挂载目录（不创建运行期 funds.json）
ENTRYPOINT ["/app/deploy/entrypoint.sh"]
