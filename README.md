# 国家队 ETF 资金监测看板

复刻两篇公众号文章里的「国家队/重点宽基 ETF 资金看板」，并补上分指数颗粒度与异动亮灯。

核心问题：**今天大资金有没有动作，动的是哪一层。**

数据全部来自免费公开行情接口（腾讯 / 新浪），**不需要 Tushare 积分或 token**，
原因见 [`docs/DATA_SOURCE.md`](docs/DATA_SOURCE.md)。

## 技术栈

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 采集 | Python 3.12 标准库（`urllib`） | 无第三方依赖；新浪 K 线 + 腾讯快照 |
| 存储 | SQLite（WAL） | 单机只读查询，原子替换实现热更新 |
| 接口 | FastAPI + uvicorn | 只读查询 + 20 秒 TTL 缓存 |
| 页面 | 原生 ES module + ECharts（本地内置） | 无构建链、无 CDN，断网可用 |
| 部署 | Docker Compose + Caddy | HTTPS + HTTP BasicAuth 口令 |

## 环境要求

- Python 3.10+（开发用 3.12.10 验证）
- 依赖：`fastapi==0.108.0`、`uvicorn==0.34.2`（见 `requirements.txt`）
- 网络：需要能访问 `quotes.sina.cn`、`qt.gtimg.cn`、`web.ifzq.gtimg.cn`
  （若本机需要代理，设置 `HTTPS_PROXY` / `HTTP_PROXY`）
- 部署另需：Docker 24+ 与 Docker Compose v2

## 安装与启动

```powershell
# 1. 装依赖
pip install -r requirements.txt

# 2. 抓数落库（约 60–90 秒，默认 27 只 ETF + 14 个指数含上证综指）
python -m ingest.build_db

# 3. 起服务
python -m uvicorn server.app:app --host 127.0.0.1 --port 8770
# 或
pwsh scripts/run.ps1
```

打开 <http://127.0.0.1:8770/>。

### 采集与自检命令

| 命令 | 用途 |
| --- | --- |
| `python -m ingest.build_db` | 全量采集并原子替换数据库（失败标的 > 3 时保留旧库） |
| `python -m ingest.build_db --offline` | 只重建空表结构，不抓数据 |
| `python -m quant.backtest` | 跑 20 交易日回放，校准阈值并生成 `quant/backtest_result.json` |
| `python scripts/smoke_api.py` | 9 个接口逐条冒烟，打印关键读数 |
| `python scripts/backup_db.py` | 在线备份数据库，保留最近 7 份 |

## 功能说明（四区块）

1. **盘中总览** — 20 只核心 ETF 的 1 分钟成交额合计柱 + 上证综指分时线（双轴）；
   三条累计曲线（今日 / 上一交易日 / 过去 20 日同时点均值）；两张 15 分钟分桶对照
   （历史放量日 vs 常态日）。
2. **分指数异动** — 13 张跟踪指数卡片，显示放量倍数、对数正态 z、**主动净买入（方向）**、
   三态亮灯（正在放量 / 今日曾触发 / 常态）、当日净申赎；点击卡片联动切换中间的分钟柱
   与分时线，红标保留全天。卡片核心池优先，没有核心池标的的指数（中证A500）标 `watch_only`。
3. **托底信号** — 核心池日度净申赎红绿柱（>100 亿标记托底日）+ 单只产品明细表；
   份额源未按日更新时明确标注「未日更」而不是显示 0。
4. **日度资金全景** — 2023-10 以来核心池成交额与上证综指；13 类指数的逐日净申赎矩阵。
5. **收盘复盘** — 收盘后顶部切换为「收盘复盘」，给出结论（全面护盘 / 局部护盘 /
   守指数放个股 / 放量方向不对 / 有买盘没护盘 / 没人上班）+ 关键读数 + 明日可证伪条件。
6. **自动刷新 + 倒计时** — **只在交易时段（盘中）**按北京时间整分钟对齐刷新：每到整分 `:00` 重拉全部接口，
   头部「下次刷新」显示距下一个整分 `:00` 的 `mm:ss`（如北京时间 09:45:04 显示 `00:56`）；刷新页面或一轮刷新结束都重新对齐下一个整分，不会重置成 `01:00`；刷新中显示「刷新中」。盘前 / 午休 / 收盘显示「**休市暂停**」并停止请求，开盘自动恢复倒计时（收盘后开着的页面到下一个交易日 09:30 会自动恢复）。徽标文案统一由 `meta.mode_label` 给出：盘中快照 / 午间休市 / 盘前 / 收盘复盘。
7. **面板说明** — 顶部右上角「面板说明」按钮打开 `web/glossary.html`（状态与名词解释），
   逐项解释徽标状态、亮灯三态、方向 chip、托底日、跨期样本、份额源未日更、各指标口径与局限。
8. **自选管理** — 顶部「自选管理」按钮打开抽屉：按指数分组查看当前监测池，点标签在核心 / 观察间切换，
   输入 6 位代码查询后加入（实时行情取名称、自动猜跟踪指数），可移除、可恢复默认名单；保存即写
   `config/watchlist.json` 并在后台重新采集（约 45–60 秒，完成后页面自动刷新）。
   核心池计入总览合计 / 复盘结论 / 托底信号，观察池只做对照。

方向校验是贯穿全页的一条规则：放量必须配主动净买入同向才更像护盘。2026-12-14 的实例是
科创50 峰值 13.95× 且主动净买入 +24.66 亿，而沪深300 为 −4.19 亿、中证1000 −7.93 亿——
这类分歧正是看板要看的东西。

### 口径要点（错一条结论就废）

- **同时点对齐**：不能拿半天成交额去除以全天均额。基线用「过去 20 个交易日同一时刻已走完全天的比例」，分子分母都代表「到此刻为止」。
- **5 分钟桶打分**：1 分钟成交额约是 5 分钟桶的 1/5，直接比会系统性低估 5 倍；且 1 分钟过灵敏。
- **对数正态**：分钟成交额严重右偏厚尾，直接套正态会疯狂误报；先取 ln 再套正态，阈值由回测校准，不硬卡理论概率。
- **屏蔽窗口**：按 5 分钟桶标签对齐——开盘桶 `09:35`（含 09:30–09:35 竞价与开盘脉冲）与收盘桶 `15:00`（含尾盘竞价）不报警，柱子照画。
- **亮灯保留**：触发后保留 5 分钟，分钟图红标保留全天。
- **亮灯三态**：`alert_state`（此刻仍在保持期）/ `alert_today`（今日曾触发，收盘复盘用）/ 常态。
- **校准阈值**：`倍数 ≥ 5.25 且 z ≥ 2.25`（默认名单下 17 个交易日回放：召回 71.6%、日均亮灯事件 7.06 次），阈值为回测产物，不手工改；**改名单后应重跑 `python -m quant.backtest`**。
- **自选与历史池分离**：`assets/huijin_pool.json` 是只读的 2025 年报汇金历史持仓池（给老成员标 `huijin_yi`）；`assets/watchlist.default.json` 是默认监测池（核心 20 + 观察 7）；运行期实际名单在 `config/watchlist.json`（首次运行自动从默认生成，已 gitignore，由面板写入）。新增的 ETF 没有历史标注，显示「—」，不代表汇金持有。
- **份额可信度**：同市场 ≥70% 标的两日份额不变 → 该市场份额源未日更，不给数字。
- **主动净买入** ≠ 资金净流入，也 ≠ 基金申赎；只用来看方向。

完整的接口字段见 [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md)，
算法与回测结论见 `docs/ALGORITHM.md`、`docs/REPORT_BACKTEST.md`。

## 部署（一条命令启动）

前置：Docker 24+ 与 Docker Compose v2（Docker Desktop 自带）。

```bash
cd deploy
docker compose up -d --build
```

就这一步，打开 <http://localhost:8080> 即可，默认口令 `viewer / etf-dashboard`
（**公网部署前务必改掉**）。

首次启动会自动完成：构建镜像 → app 容器发现没有数据库、自动采集一次（约 45 秒）
→ caddy 用明文口令现算哈希并启动 → 健康检查通过后对外服务。全程不需要手工生成
口令哈希，也不需要预先准备数据库。

Windows 上想连随机口令一起自动生成：

```powershell
pwsh deploy/up.ps1     # 首次运行生成随机口令的 deploy/.env，然后启动
```

Linux VPS 用 `sh deploy/up.sh`，行为一致。

### 三个容器

| 容器 | 作用 | 说明 |
| --- | --- | --- |
| `etf-app` | FastAPI + 静态页面 | 首次启动自动采集；健康检查为 `/api/meta` |
| `etf-collector` | 定时采集 | 只在**交易时段 08:55–11:32、12:58–16:10** 每 5 分钟跑一次（午休 11:33–12:57 跳过），夜间不打扰数据源；失败保留旧库 |
| `etf-caddy` | 反代 + BasicAuth | 启动时用 `BASIC_AUTH_PASSWORD` 现算哈希；默认只暴露 8080 |

### 换成域名 + 自动 HTTPS

1. `deploy/.env` 里写 `SITE_ADDRESS=dashboard.example.com`
2. 取消 `docker-compose.yml` 中 caddy 的 `80:80` / `443:443` 端口注释
3. `docker compose up -d`

域名解析到本机且 80/443 可达时，Caddy 自动签发证书；境内服务器需先完成 ICP 备案。
默认只映射 8080，就是为了避开「本机已有站点占用 80/443」这个最常见的启动失败原因。

### 常用运维命令

```bash
docker compose ps                                        # 状态
docker compose logs -f app                               # 服务日志
docker compose down                                      # 停止（保留 data/ 与证书卷）
docker compose up -d --build                             # 改代码后重建
rm ../data/dashboard.db && docker compose restart app     # 强制重新采集
```

数据落在宿主机 `../data`（容器重建不丢），备份用 `python scripts/backup_db.py` 挂定时任务。

### 发布镜像（GitHub Actions → GHCR）

工作流文件：`.github/workflows/docker-publish.yml`，只需 push 即可触发，无需任何额外配置。

| 触发 | 产物 |
| --- | --- |
| push 到 `main` | `ghcr.io/<owner>/<repo>:latest` |
| push 任意 tag（如 `v0.1.0`） | `ghcr.io/<owner>/<repo>:v0.1.0`（tag 名原样作镜像标签，**不会移动 latest**） |

```bash
# 发版：主分支更新 → latest
git push origin main

# 发版：打 tag → 同名镜像标签
git tag v0.1.0 && git push origin v0.1.0
```

镜像同时构建 `linux/amd64` 与 `linux/arm64`。首次发布后到仓库的 Packages 页面确认包可见性
（默认私有：要么改成 Public，要么使用者先 `docker login ghcr.io`）。

使用已发布的镜像（不本地构建）：

```bash
cd deploy
ET_IMAGE=ghcr.io/<owner>/<repo> ET_TAG=latest docker compose pull app collector
ET_IMAGE=ghcr.io/<owner>/<repo> ET_TAG=latest docker compose up -d --no-build
```

说明：本仓库 origin 为 `sulele89757/etf-dashbord`，对应镜像名 `ghcr.io/sulele89757/etf-dashbord`。
若在 GitHub 上把仓库改名，工作流里的 `github.repository` 会自动跟随，无需改文件。

### 独立单文件部署（只用已发布镜像）

不想带源码或 `deploy/` 目录，只需拷走仓库根目录的 `docker-compose.standalone.yml` 一个文件：

```bash
# 私有包先登录（公开包可跳过）
echo <带 read:packages 的 GitHub PAT> | docker login ghcr.io -u <GitHub 用户名> --password-stdin

docker compose -f docker-compose.standalone.yml up -d
# 打开 http://<主机>:8080，默认口令 viewer / etf-dashboard
```

- 镜像默认 `ghcr.io/sulele89757/etf-dashbord:latest`，用 `ET_IMAGE` / `ET_TAG` 可换仓库或换版本（如 `ET_TAG=v0.1.0`）。
- 同一个文件完整带齐 app / collector / caddy 三件套，Caddyfile 内联在 `configs.caddyfile.content` 里，无需额外文件；要求 Docker Compose ≥ 2.23。
- 数据库落在 compose 文件同级的 `./data/`；`SITE_ADDRESS`、`BASIC_AUTH_USER`、`BASIC_AUTH_PASSWORD` 等变量与 `deploy/.env.example` 同名同义。
- 前端缓存：`web/index.html`、`web/glossary.html` 中的静态资源带 `?v=0.2.2` 版本查询串，首页与 `/static/*` 返回 `Cache-Control: no-cache, must-revalidate`（ETag 命中仍 304）。发版改过 `web/` 后请把这两处 `v` 递增并重新构建；用户普通刷新即可拿到新前端，升级部署后若仍见旧界面先确认镜像 tag 已更新。

## 已知问题与注意事项

1. **名单不等于当前持仓。** 默认核心池（20 只、7 类主流宽基）是按规模/流动性推荐的监测池，可自定义；只有历史池 24 只曾在 2025 年报中实名披露为汇金重仓（`huijin_yi` 仅作历史标签）。2026 年起已无实名持仓披露，真实持仓不可验证；新加入的 ETF 更不代表汇金持有。
2. **日成交额误差 1–2%。** 新浪日线接口不给 `amount`，按 `volume × close` 近似；近 20 个交易日因有 5 分钟真实额，误差为 0。
3. **份额只有 13–14 天历史。** 初始份额快照来自第三方回填，之后靠每日收盘快照累积；托底日样本数会随天数增长。
4. **日线源当日数据要收盘后才更新**，`/api/daily` 已用当日分钟数据补最后一根，但收盘前该值不完整。
5. **公开行情源的份额字段不稳定**：沪市曾整片不更新，遇到 `trust.markets = stale` 时页面会隐藏数字。
6. **东财接口可能限流**（`RemoteDisconnected`），因此新浪是主源、东财是兜底；采集失败超过 3 个标的会放弃本次替换。
7. **`--offline` 会清空数据**（只建空表），不要在正式库上误用。

## 目录结构

```
etf-dashboard/
├── assets/huijin_pool.json   # 2025 年报汇金历史持仓池（只读，24 只，仅作历史标注）
├── assets/watchlist.default.json  # 默认监测池：核心 20 + 观察 7
├── config/watchlist.json     # 运行期自选名单（首次运行自动生成，面板「自选管理」维护）
├── data/dashboard.db         # SQLite（采集生成，已 gitignore）
├── deploy/                   # Dockerfile / compose / Caddyfile / .env 示例
├── docs/                     # 接口契约、数据源、算法、回测报告、验收报告
├── ingest/                   # 免费源采集（新浪 / 腾讯 / 东财兜底）与落库
├── quant/                    # 异动打分与回测校准
├── scripts/                  # 启动、冒烟、备份
├── server/                   # FastAPI 接口层 + SQLite 访问层
└── web/                      # 静态看板（ECharts 本地内置）
```

## 合规说明

本看板输出的是**量价推测**，不是投资建议，也不是对任何机构当日交易的确认。
分钟放量只代表交易活跃度突变，公开行情无法识别买方身份；份额数据为 T+1 披露。
