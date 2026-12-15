# 变更记录

格式参考 Keep a Changelog；分类固定为 新增 / 变更 / 修复 / 移除 / 安全。

## [0.1.0] - 2026-12-14

### 新增

- 面板说明页 `web/glossary.html` 视觉重设计：Hero 区（渐变 + 装饰 K 线）、吸顶胶囊目录（滚动高亮）、
  分组状态卡（徽标 / 工具区 / 亮灯三态 / 方向 chip / 标记 / 托底）、复盘结论矩阵卡片、
  公式条、四格读图卡、口径规则卡、回到顶部按钮、纯 CSS 入场动画与打印/减弱动效兜底。
- 新增面板说明文档 `web/glossary.html`（顶部工具区「面板说明」按钮打开，新标签页）：
  状态速查表 + 顶部徽标 / 复盘结论 / 四区块字段 / 名词与口径 / 局限与免责，深浅色自适应。
- 页面数据自动刷新与头部倒计时：每 60 秒重新拉取全部接口，头部「下次刷新」显示 `mm:ss`，
  刷新期间显示「刷新中」；有区块处于降级状态时退化为整页重载。对应字段 `meta.mode_label` 统一徽标文案。
- 独立单文件部署产物 `docker-compose.standalone.yml`（仓库根目录）：只拉 GHCR 已发布镜像，
  不依赖源码与 `deploy/` 目录；三容器（app / collector / caddy）与内联 Caddyfile 全部在一个文件里，
  `docker compose -f docker-compose.standalone.yml up -d` 即可运行。
- GitHub Actions 镜像发布工作流 `.github/workflows/docker-publish.yml`：push `main` 推
  `ghcr.io/<owner>/<repo>:latest`，push tag 推同名标签（不打 tag 不移动 latest），
  多架构 `linux/amd64` + `linux/arm64`，带 gha 缓存。
- `deploy/docker-compose.yml` 支持 `ET_IMAGE` / `ET_TAG` 环境变量：默认本地构建，设置后可直接
  拉取 GHCR 镜像运行（`docker compose up -d --no-build`）。
- 容器化一条命令启动：`docker compose up -d --build` 即可打开页面，无需预先生成口令哈希、
  无需预先准备数据库（app 首次启动自动采集）。新增 `deploy/entrypoint.sh`、`deploy/up.ps1`、
  `deploy/up.sh`、`.dockerignore`；collector 加交易时段守卫（08:55–16:10 才采集）。
- 免费数据源采集层：`ingest/source_sina.py`（5 分钟 / 1 分钟 / 日线，含真实成交额）、
  `ingest/source_tencent.py`（快照：外盘内盘、规模、总份额）、`ingest/source_eastmoney.py`（兜底 K 线）。
- `ingest/build_db.py`：36 个标的（24 只 ETF + 12 个指数）全量落库，写入临时库后
  **原子替换**正式库，采集失败标的超过阈值时保留旧库。
- 异动打分模块 `quant/anomaly.py`：按 5 分钟桶、对 ln(成交额) 建同一时点基线，
  输出放量倍数 / z / 分位；含屏蔽窗口、5 分钟亮灯保持、全天红标、最小成交额门槛、门槛并集/交集两种模式。
- 回测校准模块 `quant/backtest.py`：逐日回放 + 阈值扫描曲线，产出 `quant/backtest_result.json`。
- FastAPI 接口层 `server/app.py`：10 个接口（meta / overview / session-compare / indices /
  series / topup / daily / categories / backtest / **review**），只读 SQLite + 20 秒 TTL 缓存，
  库文件被替换后自动重连。
- 前端看板 `web/`：四区块（盘中总览 / 分指数卡片 / 托底信号 / 日度全景）+ 收盘复盘横幅，
  ECharts 本地内置，深浅色主题，卡片点击联动。
- 部署产物 `deploy/`：Dockerfile、docker-compose（app + collector + caddy）、
  Caddyfile（自动证书 + BasicAuth）。
- 脚本：`scripts/run.ps1`、`scripts/smoke_api.py`、`scripts/backup_db.py`。
- 文档：`docs/API_CONTRACT.md`、`docs/DATA_SOURCE.md`、`docs/ALGORITHM.md`、
  `docs/REPORT_BACKTEST.md`、`docs/CALIBRATION_NOTES.md`、`docs/ACCEPTANCE.md`。
- 项目自带 15 天份额快照 `assets/share_history/`，可用环境变量 `SHARE_HISTORY_DIR` 覆盖。
- 接口字段：`cards[].net_buy` / `net_buy_ratio` / `watch_count` / `core_etf_count` / `scope`、
  `series.bucket_multiple` / `bucket_z` / `bucket_median` / `bucket_alert`、
  `topup.scope` / `products[].market` / `trust.lag_days`、
  `meta.index_map` / `data_version` / `threshold_mode`、`daily.rows[].net_flow`、`/api/review` 整套。

### 变更

- **BREAKING**：数据源由 Tushare 改为免费公开源。Tushare 的 ETF 日线与分钟数据需要
  8000 积分以上，免费档只有股票日线，无法支撑本看板；迁移方式见 `docs/DATA_SOURCE.md`。
- **BREAKING**：异动阈值由首版 `z≥4.75 且 倍数≥5.0`（召回 12.5%）改为 `z≥1.25 且 倍数≥8.0`
  （召回 71.2%、日均亮灯事件 6.35 次）；真值代理同步追加流动性门槛。推导见 `docs/CALIBRATION_NOTES.md`。
- 异动打分下沉到 5 分钟桶（1 分钟成交额约为桶额的 1/5，直接比会系统性低估 5 倍）。
- 数据库结构重写：由演示库表（etf_minute / category_daily）改为
  `etf_minute1` / `etf_minute5` / `index_minute1` / `index_minute5` / `etf_share` / `etf_snapshot`。
- 卡片聚合口径统一为核心池；只有观察池标的的指数（中证A500）退回观察池并用 `scope=watch_only` 标注。
- 屏蔽窗口改为按 5 分钟桶标签对齐（`09:35` 开盘桶、`15:00` 收盘竞价桶）。

### 修复

- 修复多轴图表图例与右轴单位「点」挤在一起、字符外溢：`legendBase` 由右上角（`right: 0`）改为左上角（`left: 0`）独占一行，6 张带图例的图表 `grid.top` 由 34 提到 58，左轴「亿元」与右轴「点」各在自己的行上；日度全景图的月份 X 轴标签改为按容器宽度自适应抽稀（宽屏按季度显示）。
- 修复加载/自动刷新瞬间标题栏闪出「/api/overview 接口不可用，成交额与倍数暂缺」：
  `renderStatus` 原先在总览数据尚未返回（`state.overview` 为 null）时就按失败分支渲染；
  现在区分「加载中」与「确认失败」（新增 `overviewFailed`），且自动刷新期间的偶发请求失败
  保留上一次成功数据、不再把区块标成降级。
- 修复头部徽标在「LIVE」与「盘中快照」之间来回闪：删掉静态 HTML 里的 LIVE 占位与 `state.review`
  未就绪时的 LIVE 兜底，改由 `/api/meta` 的 `mode_label` 一处给出（盘中快照 / 午间休市 / 盘前 / 收盘复盘），
  `/api/review` 与 `/api/meta` 共用 `mode_label_now()`。
- 修复采集重建数据库期间的接口偶发 500（`TypeError: 'NoneType' object is not subscriptable`）：
  FastAPI 同步路由在线程池并发执行，原先共用一条 SQLite 只读连接并并发重连，导致连接被别的线程关闭；
  改为线程本地连接 + 缓存加锁，并对 `fetchone()` 结果做了空值防御。
- 修复新浪分钟线时间戳带秒（`09:31:00`）导致的时间解析崩溃。
- 修复 1 分钟成交额与 5 分钟桶基线混用导致的倍数低估。
- 修复当日日线缺失导致资金全景图表停在上一交易日（改用当日分钟数据补一根）。
- 修复屏蔽窗口与 5 分钟桶标签错位（开盘窗口原本永远命不中任何桶）。
- 修复「收盘后所有卡片必然熄灭」的复盘缺陷：新增 `alert_today`，区分「正在放量」与「今日曾触发」。
- 修复卡片口径混入观察池标的导致倍数被稀释：科创50 因此从「5.69× 未触发」纠正为「13.95× 已触发」（2026-12-14 真实数据）。
- 修复同一「净申赎」在 `topup.days` / `topup.products` / `categories` 三处量级不一致（2026-12-11 曾出现 17.52 亿 vs 32.46 亿）。
- 修复 `meta.index_map` 在契约中已声明但接口未返回、`daily.rows` 缺 `net_flow`、
  `trust.lag_days` 误用日线表计算导致恒为 0。
- 修复 `meta.explanations.cards` 文案把「5 分钟桶」写成「分钟」，与打分口径矛盾。
- 修复份额快照目录硬编码为个人绝对路径（容器内失效），改为项目自带目录 + 环境变量覆盖。
- 修复 README 中「34 个标的（24 只 ETF + 12 个指数）」的数目自相矛盾（实为 36 个）。

### 移除

- 移除 `ingest/tushare_client.py` 与 `ingest/seed_demo.py`（Tushare 与演示数据不再使用）。
- 移除未被调用的腾讯分时抓取（`fetch_minute` / `diff_amount`），当日 1 分钟数据统一走新浪。
- 移除 `topup.excluded` 空占位字段与 `api_daily` 的重复入参 `from_`。
