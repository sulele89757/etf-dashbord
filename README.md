# 国家队 ETF 资金监测看板

复刻两篇公众号文章里的「国家队/重点宽基 ETF 资金看板」，并补上分指数颗粒度与异动亮灯。

核心问题：**今天大资金有没有动作，动的是哪一层。**

数据全部来自免费公开行情接口（腾讯 / 新浪），**不需要 Tushare 积分或 token**，
原因见 [`docs/DATA_SOURCE.md`](docs/DATA_SOURCE.md)。

内置「**长期持有参考台**」：在 `config/funds.json` 里只填基金代码（可选权重、跟踪指数覆盖、
组合纪律规则），页面给出①持仓穿透与重叠、②估值/赔率与历史分位、③回撤与风险、④阶段资金面四类事实读数、
⑤用户自设规则（偏离容忍带 / 回撤复核阈值）的触发状态，以及⑥按固定规则计算的**判断支持**（估值档位、
集中度结论、增减仓复核提示）。只做事实监测与用户自设规则提示，
**不构成投资建议、不做自动交易**；完整口径见 [`docs/LONGTERM_SPEC.md`](docs/LONGTERM_SPEC.md) 与
[`docs/REVIEW_FIX_SPEC.md`](docs/REVIEW_FIX_SPEC.md)。
第二轮修复的并发、写保护与口径增补见 [`docs/REVIEW_FIX2_SPEC.md`](docs/REVIEW_FIX2_SPEC.md)。

### 运行期间的历史回看

主看板与长期台顶部都有「历史快照」。成功读取后自动保存本地原始记录：主看板保留当时的行情、复盘和规则，长期台保留当时持仓、计算结果、判断阈值和政策；结果变化时追加记录，已经保存的旧记录不会被新数据替换。长期台刷新部分成功时，原始缺口和失败提示一起保留；未就绪或不完整的结果不当作有效快照。

历史抽屉选择记录后会收起列表，保留顶部只读条与保存时点；想要回看另一份就再次打开「历史快照」。只读查看不触发刷新、不轮换到当前持仓，隐藏编辑入口并禁用刷新。返回当前后恢复读写入口，重新按当前配置和公开数据读取；刷新成功后也会尝试重载当前页。历史存放在 `data/history/`（首次采集或读取时自动创建，无需预先手工建目录），按本次服务进程隔离，旧记录不会在重启后自动作为当前值显示；不保证停服、重启或容器重建后的历史。现有默认页面读取直接留档；行情查询可用 `date` 回看指定交易日的数据，但不会因此追加实时快照。选用历史记录时页头明确显示保存时间，关闭列表后可继续查看该只读快照，点「返回当前」恢复当前数据。

## 技术栈

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 采集 | Python 3.12 标准库（`urllib`） | 无第三方依赖；新浪 K 线 + 腾讯快照 |
| 存储 | SQLite（WAL） | 单机只读查询，原子替换实现热更新 |
| 接口 | FastAPI + uvicorn | 查询走本地 SQLite 只读连接；长期台刷新写独立缓存，配置保存与新名单保存受写闸门限制；总览 30 秒 TTL，变更会使缓存失效 |
| 页面 | 原生 ES module + ECharts（本地内置） | 无构建链、无 CDN，断网可用 |
| 部署 | Docker Compose + Caddy | 入口口令与长期台写口令分开；Caddy 提供 HTTPS（默认 HTTP）与入口 BasicAuth，应用自主校验长期台写权限 |

## 环境要求

- Python 3.10+（开发用 3.12.10 验证）
- 依赖：`fastapi==0.108.0`、`uvicorn==0.34.2`（见 `requirements.txt`）
- 网络：需要能访问 `quotes.sina.cn`、`qt.gtimg.cn`、`web.ifzq.gtimg.cn`
  （若本机需要代理，设置 `HTTPS_PROXY` / `HTTP_PROXY`）
- 长期持有参考台刷新（`python -m ingest.longterm_refresh` 或页面「刷新」按钮）另需能访问：
  `www.csindex.com.cn`（中证指数官网估值/PE 历史/前十大权重）、`danjuanfunds.com`（蛋卷估值与周频历史）、
  `fundf10.eastmoney.com`（天天基金 F10 基本概况/季报重仓）、`datacenter-web.eastmoney.com`（东财数据中心 10 年期国债）。
  同样遵循 `HTTPS_PROXY` / `HTTP_PROXY`；页面 GET 请求不访问外网。刷新时只有上游明确「未覆盖」才记 `not_covered`，
  其余失败按分区/键沿用旧缓存并标 `carried_from`、写入 `errors[]`（不会用空值覆盖旧缓存，也不计入本次成功）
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

# 4.（可选）启用长期持有参考台：复制示例配置 → 只改基金代码 → 离线刷新外部数据缓存
Copy-Item config/funds.example.json config/funds.json
python -m ingest.longterm_refresh
```

打开 <http://127.0.0.1:8770/>；长期持有参考台页面为 <http://127.0.0.1:8770/static/longterm.html>。
`config/funds.json` 是用户运行期配置（已 gitignore，仓库只带示例）；不存在或 `funds` 为空时接口返回
`state="empty_config"` 空态引导，不会 500。

### 采集与自检命令

| 命令 | 用途 |
| --- | --- |
| `python -m ingest.build_db` | 采集并原子替换数据库，失败标的 > 3 时保留旧库；重建时静态份额优先，再只读回灌旧库 `etf_share`，最后追加收盘份额；旧库损坏会中止替换、保留旧库 |
| `python -m ingest.build_db --offline` | 不抓数据；重建空表并回灌旧 `etf_share`（静态快照优先），不会删光旧份额历史 |
| `python -m quant.backtest` | 跑 20 交易日回放，校准阈值并生成 `quant/backtest_result.json` |
| `python -m ingest.longterm_refresh` | 刷新长期持有参考台外部缓存 `data/longterm_market.json`（基金元数据/估值/分位/前十大/季报重仓/10Y 国债）；只有合法未覆盖记 `not_covered`，其余失败按分区/键沿用旧缓存并标 `carried_from`、记 `errors[]`，摘要只计本次成功；有失败项时 `ok=false, partial=true, cache_written=true` 且 CLI 退出码 1，不写数据库 |
| `python scripts/test_history.py` | 仅使用临时目录、合成数据，检查快照写入、幂等、只读索引和失败恢复 |
| `python scripts/test_longterm.py` | 长期台后端只读测试（31 组，默认离线且 1 组真库样例按环境跳过；含配置校验、空配置、坏配置 422、权重／政策归一与可信映射指纹、缓存失配与沿用、刷新计划及失败保留、等权／目标偏离、估值降级、样本短／stale／覆盖不全、未知指数、判断支持与资金面呈现和合规扫描；`--live` 另加 1 组在线 F10 实测） |
| `python scripts/test_longterm_editor.py` | 临时目录、合成缓存与桩源回归自动／手动指数、修订冲突、写策略与短期会话；自选接口共用桩上下文，不读写运行期资金配置或数据库 |
| `python scripts/test_longterm_readonly.py` | 隔离只读站点与真实 Chromium：检查首读与轮询后隐藏编辑入口、禁用只读刷新、不创建抽屉且无横向溢出；不访问外网或运行期配置 |
| `python scripts/test_history.py` | 隔离目录检查原样留档、幂等与摘要校验、变化追加、快照损坏与重启代的处理、失败不覆盖原记录 |
| `python scripts/test_share_history.py` | 离线 `unittest` 验证重建时旧份额保留、静态优先、幂等与损坏中止；静态清单与旧库均为自建合成夹具，连副本也不读取真实库，不联网 |
| `node scripts/test_longterm_reload.cjs` | Node 隔离回归刷新终态与页面重读的分别反馈、失败保留旧数据与草稿、阻止重读与误归因轮询失败 |
| `python scripts/test_deploy_launcher.py` | 临时项目根实际执行 PowerShell／POSIX 启动脚本；假 Docker 仅记录调用、检查环境和健康检查，只读验证两种部署的 Compose 配置与端口，不启动真实服务 |
| `python scripts/verify_deploy_ops.py` | 部署配置／脚本、Compose 安全缺省、临时 env 生成与匿名／无凭据守卫；不启动 app、不发真实配置／刷新请求、不改真实密钥或数据库。应用层真实拒绝与浏览器链路由临时夹具及独立复验覆盖 |
| `python scripts/smoke_api.py` | 既有业务接口 + 长期台接口逐条冒烟（只发 GET，打印关键读数；`--base` 可指向临时端口） |
| `python scripts/backup_db.py` | 在线备份数据库，保留最近 7 份 |

`docs/VERIFICATION_LONGTERM.md`、`docs/REVIEW_FIX_HEADER_SYNC.md`、`docs/REVIEW_FIX_VERIFICATION.md` 与 `docs/ACCEPTANCE.md` 的历史记录对应各自代码快照，不随后续修复回写；现行口径见本 README、`docs/API_CONTRACT.md`、`docs/REVIEW_FIX_SPEC.md`、`docs/REVIEW_FIX2_SPEC.md`，最终由独立复验报告确认。

## 功能说明

1. **盘中总览** — 20 只核心 ETF 的 1 分钟成交额合计柱 + 上证综指分时线（双轴）；
   三条累计曲线（今日 / 上一交易日 / 过去 20 日同时点均值）；两张 15 分钟分桶对照
   （历史放量日 vs 常态日）。桌面窄窗中的图表与卡片同步收缩；移动端保留原来的图表高度和复盘卡片排版。主图在重绘和窗口变化后同步画布尺寸；长期台的代理走势图随卡片缩放，报告图表保留内部横向滚动。面板说明的导航在窄窗自动换行。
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
9. **长期持有参考台**（`/static/longterm.html`，接口 `/api/longterm/*`）— 面向长期持有的事实监测页（**支持场外相关基金**：ETF 联接、普通场外指数、LOF、指数增强按跟踪指数口径纳入；主动基金可手动填写参考指数作为 `manual_proxy` 代理纳入，见下文配置说明）：
   - **页面内编辑持仓**：顶部「编辑持仓」读取保存配置与派生解析，由用户确认后再保存 `config/funds.json`，保存成功后才另外由用户触发刷新（两者各自鉴权）。等权（全部留空权重）或按相对权重（每只都填正数）二选一；`policy` 等仍在文件中维护。配置有哪些显式意图、版本冲突如何保留草稿与如何恢复自动，见[配置与编辑器约定](#配置与编辑器约定)。页面写入权限以 [`write_policy`](docs/API_CONTRACT.md) 为准，普通入口口令不等于长期台写口令。
   - **持仓穿透与重叠**：基金 → 跟踪指数/风格映射、按指数与按风格的暴露、同指数重复暴露、集中度（指数 HHI / 有效指数数 / Top1 / Top3 / 基金 HHI）；增强项为「指数前十大成分重叠」与「基金季报前十大重仓重叠」两套披露口径（仅前十大口径下的下界，不混用）。场外指数基金按其跟踪指数代理（`mapping_mode="tracked_index"` + `INDEX_FUND_PROXY_CALIBER` 说明）；主动基金参考指数代理（`mapping_mode="manual_proxy"` + `REFERENCE_INDEX_PROXY` 警告），不代表真实持仓穿透或净值。
   - **估值与赔率**：逐持有指数 PE(TTM)、PB、股息率、ROE、盈利收益率、ERP = 100/PE − 10 年期国债收益率，以及 PE/PB/ERP 历史分位（窗口、样本数、频率、来源与 as_of 随响应返回；缺失字段为 `null` + `missing`，页面显示「暂无估值」）。
   - **回撤与风险**：各持有指数距 1/3 年高点回撤、全样本最大回撤（峰/谷/收复日）、200 日均线偏离、20/60/250 日已实现波动率；组合「指数代理」曲线（1000 起、恒定权重每日再平衡）——用指数价格收益代理基金净值，**不是用户真实账户收益**。
   - **阶段资金面（周度参考）**：配置基金直接口径（`configured_funds`）的 5/20 日累计净申赎估算、连续净申购天数、净申购广度、托底日时间线、按指数资金流、风格相对强弱（价格口径，非资金流）；样本起止日、快照日数、单日区间数与覆盖缺口随响应返回，当前样本极短、20 日累计必然不足，页面必须显著标注。另提供**场内 ETF 指数代理口径**（`flows.etf_proxy`，见下文配置说明与 `docs/API_CONTRACT.md` §13）：场外基金为主的配置下，按持有基金跟踪的指数用本地监测池中对应指数场内 ETF 的真实份额变化给出代理读数（示例配置：8 只代理 ETF、5 日 +36.05 亿元、20 日样本不足、托底 2 日、广度 3/8），并强制标注「场内 ETF 份额代理，仅反映对应指数场内 ETF，不代表你持有的场外基金真实申赎，也不是你的账户」。
   - **纪律/再平衡提醒**：按 `policy` 输出实际暴露相对自设目标的偏离（pp）与容忍带、距 1 年高点回撤是否触及自设复核阈值；未配置 `policy` 时全部为「未配置」状态，不填默认阈值。只陈述事实与用户自设规则状态，不生成买卖建议。
   - **判断支持（`judgment`）**：在事实读数之上按固定规则给出三块结论（只做事实归纳与规则触发，不预测、不输出交易指令；响应带固定 `disclaimer`/`method`/`thresholds`）：
     - **估值档位**：对每个持有指数按 PE/PB 历史分位分别判定偏低（≤ `valuation_low_pct`，默认 30）/ 偏高（≥ `valuation_high_pct`，默认 70）/ 中性；再按 偏低 −1、中性 0、偏高 +1 求和（≤ −1 偏低、0 中性、≥ +1 偏高；全缺为 `insufficient` 数据不足）。缺失指标不参与、不按 0 或 50 代入。
     - **重叠/集中度结论**：在已解析指数暴露上判断单指数重复暴露、Top1、Top3 是否达到 `duplicate_exposure_review_pct` / `top1_review_pct` / `top3_review_pct`（默认 50/50/80）阈值，输出 `normal` / `elevated` / `unevaluated` 与逐条 `triggers`；覆盖不足 100% 时标 `partial_coverage` 并给 `JUDGMENT_COVERAGE_PARTIAL`。
     - **增减仓复核提示**：逐指数五状态（`increase_review` / `decrease_review` / `none` / `not_configured_target` / `insufficient_data`）。高于自设目标达到 `deviation_pp` 且估值偏高或集中度偏高 → 触发降低敞口复核；低于目标达到 `deviation_pp`、估值偏低且集中度正常 → 触发增加敞口复核；其余不触发。阈值生效值与来源（`default`/`policy`）见 `judgment.thresholds`；文本经禁用词扫描。
   - 数据来源：本地 `data/dashboard.db`（只读）+ 外部缓存 `data/longterm_market.json`（由 `python -m ingest.longterm_refresh` 或页面刷新按钮离线抓取，只写 `data/` 下独立文件）；页面 GET 请求不打外网。

### 长期持有参考台配置（`config/funds.json`）

- 仓库示例 `config/funds.example.json`（**以场外相关基金为主**：易方达沪深300ETF联接A 110020、天弘沪深300ETF联接A 000961、兴全沪深300指数(LOF)A 163407、天弘上证50ETF联接A 001548、易方达上证50增强A 110003、建信中证500指数增强A 000478，另保留 510300 场内 ETF 作对照）；用户在本机用编辑器保存，或复制为 `config/funds.json`（已 gitignore）后修改。应用变更会置为需重新计算；部署的配置目录须可写，示例文件只用于初始化，不会覆盖个人配置。
- 最小可用配置只需基金代码（名称/类型/跟踪指数由 F10 元数据缓存自动解析；缓存缺失时名称可回退本地 `etf_basic` 或代码本身，但元数据不可信时只用于展示，按 `degraded` / `mapping_mode=null` 处理，不参与任何聚合）：

  ```json
  {
    "version": 1,
    "funds": [
      { "code": "110020", "weight": 40 },
      { "code": "000961", "weight": 20 },
      { "code": "110003", "weight": 20 },
      { "code": "000478", "weight": 20 }
    ]
  }
  ```

- `version`（可选）：缺省允许（按 `1` 处理）；一旦出现必须是整数 `1`，`null`、字符串 `"1"`、`1.0`、布尔或其它值一律 HTTP 422。
- `funds[]` 字段：`code`（必填，6 位数字字符串，不可重复）；`name`（可选，手动名称覆盖）；`index` / `index_code`（可选，手动覆盖跟踪指数；两者冲突报 422；仅填 `index` 时必须能按内置别名解析。对主动基金，表示用户显式指定的**参考指数**）；`weight`（可选，相对仓位权重，**全有或全无**：全部省略 → 等权 `equal_default`，只给一部分 → 422；全部给出 → 按相对值归一化，不是金额/市值/份额）。
- **支持哪些基金**（`funds[].mapping_mode` 标明口径）：
  - **指数基金**：`type` 含「指数型-股票」的场内 ETF、场外 ETF 联接（含「联接」）、普通场外指数、LOF、指数增强，只要自动解析出的跟踪指数在已支持指数映射内，一律 `supported=true`、`mapping_mode="tracked_index"`，正常参与暴露/重叠/估值/回撤/资金面/纪律全部聚合；不再因名称含「联接/LOF/增强」或非 ETF 而排除。场外/联接/增强/LOF 附 `INDEX_FUND_PROXY_CALIBER`（info）中性说明：「按跟踪指数代理，非真实持仓穿透，也不代表基金净值」。
  - **主动基金**（股票型/混合型/债券型/货币型等非指数型）：默认 `unsupported`（`mapping_mode=null`，权重进未识别，不参与聚合，提示可手动填写参考指数）。若在配置中显式填写 `index` 或 `index_code` 且能归一为已支持指数，则作为「参考指数代理」纳入：`supported=true`、`mapping_mode="manual_proxy"`、`REFERENCE_INDEX_PROXY`（warn）警告——估值/回撤/暴露/目标偏离/组合指数代理按该参考指数代理；基金季报前十大重仓仍按其实际披露持仓参与 `fund_top10` 重叠参考，但不进入指数成分口径，也不代表真实持仓穿透。手动参考指数不在注册表内 → 仍 `unsupported`（`mapping_mode=null`）+ `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`。
  - 指数无法解析（`index_code=null`）保持 `degraded` + `INDEX_UNRESOLVED`，可手动 `index`/`index_code`；未识别与 unsupported 权重计入 `exposure.unresolved_weight_pct`。
  - **未知/未支持指数**：只有规范指数注册表（`ingest/indices.py`：13 个监测指数 + 上证综指 `000001` 基准）内的代码才可纳入聚合。指数型基金解析或手动覆盖出的 `index_code` 不在注册表内（如 `999999`）时，该基金仍返回 HTTP 200，但 `supported=false`、`status="unsupported"`、`mapping_mode=null`、给 `INDEX_UNSUPPORTED`，权重计入未识别、不参与任何聚合与刷新所需指数。`index` 与 `index_code` 指向不同指数（别名冲突）、只填无法解析的 `index`、`policy.targets` 含注册表外 key 属于配置错误 → HTTP 422。
  - **未知代码/元数据不可信**：只有 F10 缓存同时具备有效基金简称（非空且不是代码本身）与可信类型（非空且非 `unknown`）才采信其类型并尝试映射；缓存缺失、无有效简称或类型缺失（如无效代码 `999999`）一律按 `type="unknown"`、`status="degraded"`、`supported=false`、`mapping_mode=null` 处理（名称回退仅用于展示，权重进未识别、不参与聚合、不伪造），给 `METADATA_MISSING`；本地 `etf_basic` 参与回退时加 `METADATA_FALLBACK_LOCAL`（info），配置了 `index`/`index_code` 也忽略并加 `INDEX_OVERRIDE_IGNORED`。有有效简称的真实非指数基金（货币基金、主动基金）才走 `unsupported`（`FUND_TYPE_UNSUPPORTED`）。刷新时 F10 无有效简称/类型的元数据不写入缓存并记 `errors[eastmoney_f10_jbgk]`。
- `policy`（可选，组合级用户自设规则）：`targets`（按指数代码或内置规范指数名的目标权重，归一化到合计 100%；未覆盖的持有指数偏离为 `not_evaluated`）、`deviation_pp`（偏离容忍度，正数，单位 pp）、`drawdown_review_pct`（回撤复核阈值，正数且 ≤100，单位 %）；判断支持另有 5 个可选阈值：`valuation_low_pct` / `valuation_high_pct`（估值分位偏低上界 / 偏高低下界，`0 ≤ v ≤ 100` 且 low < high，默认 30/70）、`duplicate_exposure_review_pct` / `top1_review_pct` / `top3_review_pct`（`0 < v ≤ 100`，默认 50/50/80）。五个判断阈值缺省或为 `null` 时按默认值生效并标 `source="default"`，显式合法值标 `source="policy"`；`targets`、`deviation_pp`、`drawdown_review_pct` 未设置时不生成默认规则。上述数值字段出现非法值（非数、布尔、越界、NaN/Infinity）→ HTTP 422。`policy.configured` 在 `targets` 非空或任一字段/判断阈值非 null 时为 `true`；`config.policy` 原样回显用户输入（未设置为 `null`，不注入默认值），判断生效值与来源只放在 `judgment.thresholds`。未配置的规则返回 `not_configured`。
- **配置与编辑器约定（0.3.3）**：`version:1` 只是 schema；实际并发修订用单独的 `config_revision`（`cfg-v1:sha256`，由文件字节计算，相同草稿内容有稳定值；文件缺失与空文件也有各自的稳定标识）。保存必须带 `config_revision` 或 `If-Match`，两者同时给出但值不同、缺失或基于旧版本一律 409（`CONFIG_REVISION_REQUIRED` / `CONFIG_REVISION_CONFLICT`），不覆盖磁盘、不自动重写草稿。冲突先展示本地与最新配置的差异，可由用户核对后带新版本重试；无法自动合并的文本/结构改动可导出草稿、人工合并，不要求「重新取最新再盲存」。权限拒绝是 401/403，校验非法是 422，版本冲突不冒充权限错误。应用内锁只覆盖单进程单写者，不同时开放第二个 app 写实例。
- **只读入口与保存反馈**：写策略未确认或 `off` 时隐藏并禁用编辑、禁用刷新；权限与回看先后结束不会让入口重新显露，后端写拒绝不变。保存只在配置响应完成后确认成功并就地更新修订标签，失败继续按既有逻辑处理授权或冲突。没有新增接口或配置迁移。`web/longterm.js` 的变动对应 `?v=0.4.0`。
- **自动与手动参考指数分存**：`funds[]` 持久化只有用户显式字段；`index` / `index_code` 任一存在就是手动（指数基金按跟踪指数、主动基金按参考指数），改权重或移除相邻基金不能改写它。自动跟踪在 `GET /config.resolution[]` 中只读派生；选「恢复自动」才从该条删除两个显式键，主动基金恢复后会按原规则不参与指数聚合。自动派生即使与输入的旧字段字面相等也不会被保存；指数注册表 `indexes[]` 不混入用户配置。详见 API_CONTRACT §13.6。
- 校验失败（JSON 语法错误、`code` 非 6 位、重复代码、`weight` 部分提供、`index` 冲突、`policy` 非法等）→ HTTP 422 中文原因；`funds` 为空或文件不存在 → HTTP 200 `state="empty_config"` 空态。
- 编辑接口：`GET /api/longterm/config` 同时返回 `config_revision`、只读 `resolution`、`ETag`；`PUT /api/longterm/config` 在锁内重查修订号后原子写已通过校验的声明字段，保留合法 `policy`，清 overview 缓存；`GET /api/longterm/fund_lookup?code=` 查询 F10（上游失败 502，无有效名称/类型 404）；`GET /api/longterm/write_policy` 只下发策略、能力与请求头名称，`POST /api/longterm/write_session` 仅在可信代理配置有效时签发短期内存会话。详见 API_CONTRACT §13.6 与下文“写入权限与部署迁移”。
- **config_fingerprint 与缓存**：读取和刷新由同一份有效映射计划生成指纹；元数据不可信或未纳入聚合的基金不是有效映射，刷新既不据其获取指数数据，也不把其旧键标成本次沿用或合法未覆盖。`schema_version=2` 与 `lm-config-v3:` 前缀不代表账本或配置修订号；旧 `lm-config-v2`/更早缓存仍可读取、展示，首次需要刷新以建立新版匹配，参考[指纹与兼容约定](docs/API_CONTRACT.md#135-缓存指纹与刷新计划)。
- **资金面与场外基金**：本地 `etf_share` / `etf_daily` 只覆盖场内 ETF，场外基金（ETF 联接/普通指数/LOF/指数增强/主动基金）没有份额快照与收盘价序列，直接口径会列入 `flows.coverage.missing`；按口径「不完整合计不进入累计、托底判定与广度」，当配置含场外基金时直接口径 `flows.daily[].net_flow_yi` 为 `null`（`status="partial"`）、5/20 日累计为 `insufficient_history`、连续净申购/广度为 `unavailable`、托底 0 条，页面应如实展示「已覆盖 n/m 只；缺：…」而非显示 0（示例配置即为此状态，仅 510300 有份额序列）。
- **资金面呈现与直接覆盖（0.3.3）**：`flows.presentation.basis` 只区分 `onsite` / `offsite` / `mixed` / `unknown`。纯场外配置或混合配置的场外部分以**场内 ETF 指数代理**作主要可读参考，直接口径仍独立展示（混合用 `basis=mixed`、`primary=mixed`、`proxy_role=mixed_reference`、`direct_role=independent`）；纯场内以直接为主、代理作对照，代理不可读不能盖住直接值，直接口径仍不可与代理相加。`flows.coverage.configured/total` 始终是全部已配置基金数，`covered` 是有份额序列的只数，`eligible` 是符合直接资金口径的只数；未在直接范围的代码列 `not_in_direct_scope`，不当作缺份额。有效完整单日数与日历快照数分开，最近 20 日 `covered_days` 不足不能替代合计或广度。`flows.presentation.basis` 是配置角色判定，和 `flows.etf_proxy.basis`（代理规则说明文本）不是同义词。
- **基金 HHI 与指数 HHI 分开读**：`exposure.concentration.fund_hhi` 对**全部配置权重**求平方和（`fund_hhi_coverage_pct=100`，空配置不适用）；`index_hhi` / `effective_n` 只在已解析指数内归一，`coverage_pct` 是该解析权重，不可用后者当作基金 HHI 覆盖。`fund_count` / `resolved_fund_count` 与实际分母可对照；两者不互相替代，均不代表真实资产穿透。
- **场内 ETF 指数代理口径（`flows.etf_proxy`）**：为让场外为主的配置下阶段资金面仍可用，在 `flows` 下追加 `etf_proxy`，**不覆盖**直接口径字段。规则：取 `mapping_mode ∈ {tracked_index, manual_proxy}` 的基金映射到的不同指数（不是仅凭 `supported` 字段）；每个指数从本地 `etf_basic` 监测池选跟踪它的场内 ETF——优先 `grp=core`，该指数没有 core 时用 watch 全部；跨指数并集去重、每只只算一次；用这些 ETF 的真实份额变化×当日收盘估算净申赎，沿用 70% 份额可信度规则、`span_days=1` 才进累计/托底/广度、跨期进 `bridged`、样本短照实。合计只对「全部代理 ETF 齐全且市场可信」的单日给数值，覆盖不全/无数据返回 `null` + `partial`/`unavailable`，不拿个别 ETF 数据冒充完整；`by_index[]` 每指数只取决于自己的代理 ETF，不因其它指数缺数据被阻塞。`label`/`basis`/`notice` 与 warning `ETF_PROXY_CALIBER` 必须显著展示：**「场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。」** 市场读数随数据更新，不把规格样例当预测；`topup` 阈值仍读 `quant/config.json`，但 scope 为「代理 ETF 合计」，与 `/api/topup`（核心池）和直接口径均不可互相替代。字段详见 `docs/API_CONTRACT.md` §13.2 `flows.etf_proxy`。
- 外部缓存 `data/longterm_market.json` 过期（`fetched_at` 超 3 天或估值日早于本地最新交易日）→ 旧值照常展示并标 `stale` 并给 `CACHE_STALE`。刷新计划与读取共用同一份可信映射：不纳入的基金、仅展示指数、已移除键不参与本次所需指数和指纹；未纳入有效计划的基金也不本次请求 F10 重仓、不沿用其旧重仓、不计入 `errors`/`not_covered`，摘要「基金重仓」分母仍按配置基金数展示。缓存指纹匹配同时核对有效映射、权重比例及生效的规则目标与阈值。只改名称、展示时间或权重显示舍入不会改变匹配；归一权重同比例缩放、缺省与显式等权等价。旧版本缓存继续展示和标注，但需重新刷新才建立新版匹配。这仅在数值上核对配置语义，不推断真实市值或名义账户盈亏。详见[缓存指纹约定](docs/API_CONTRACT.md#135-缓存指纹与刷新计划)。
- **刷新失败与实际沿用**：只有上游明确「该指数/基金/字段未覆盖」才算合法缺口（记 `not_covered[]`，不沿用旧键、不影响 `ok`）；其余失败可保留旧值并标 `carried_from`，`errors[]` 记 `source`/`target`/`category`/`message`/`carried`，本次成功新数据不继承旧标记。刷新状态 `{ok, partial, cache_written, errors_count, ...}`：全量成功 `ok=true, partial=false, cache_written=true`；部分失败但缓存已原子写入 `ok=false, partial=true, cache_written=true, errors_count=N`；致命失败 `ok=false, partial=false, cache_written=false`。摘要成功计数只计本次成功，CLI 有任一处失败即退出码 1。读取侧 `meta.market_cache.carried[]` **只列当前计算实际采用的旧缓存** `{partition,key,carried_from,reason,used_for}`，按原时点标保留，不能叫“上次刷新成功”；已移除、仅配置变更而尚未取值的新键、不被当前结果使用的旧值不报沿用。键的机器结构只保留 `partition` 加 `key`（整块 `key="-"`），详情见[兼容性与现有部署迁移](#兼容性与现有部署迁移)。`CACHE_CARRIED` 与 `CACHE_STALE` 可并存，指纹失配 `CACHE_CONFIG_MISMATCH` 不能代替实际沿用证据。沿用提示用统一键格式生成，原缓存文件不因此改写。
- 页面刷新（`POST /api/longterm/refresh` + 状态轮询）：先报告本次刷新结果（全量成功或部分源失败且缓存已写入），再报告页面是否重新读到总览；致命失败不重复拼接错误前缀。刷新结束但页面重读失败时显示单独提示并保留旧页面、旧时点和编辑草稿，不谎称轮询失败，也不把上一条「刷新完成」提示继续当成本次重读结论。正在编辑或其他操作占用时不会强行重读；需要时手动重试。
- 字段、单位、状态与错误码详见 [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) §13；公式与口径详见 [`docs/LONGTERM_SPEC.md`](docs/LONGTERM_SPEC.md)。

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

## 部署（Docker Compose）

前置：Docker 24+ 与 Docker Compose v2（Docker Desktop 自带）。

服务经 Caddy 提供 HTTP BasicAuth，**没有默认口令**：必须显式设置 `BASIC_AUTH_PASSWORD`（至少 8 位随机强口令）。
未设置、少于 8 位或仍是旧版公开默认口令时，`etf-caddy` 会拒绝启动并在日志中打印指引，不会回退到公开已知口令。
用户名默认 `viewer`（可用 `BASIC_AUTH_USER` 修改）。
入口 BasicAuth 只证明能否进入受限服务，不承担长期台写入授权。**普通入口口令不能保存配置或触发长期台刷新**；代理长期台写入口需要另行配置独立 `LONGTERM_WRITE_PASSWORD`，凭它换取短暂写会话。Caddy 代理专属的内部令牌是另一个值。部署前按[写入权限与部署迁移](#写入权限与部署迁移)同步变量和 Docker 网络地址。

### 快速开始（deploy 目录，带源码）

推荐用脚本：首次运行在 `deploy/.env` 分开生成入口口令、独立写口令与内部令牌，再构建并启动三件套。

```powershell
pwsh deploy/up.ps1     # Windows：生成部署文件并启动；脚本不回显凭据，请妥善保存 .env
```

```bash
sh deploy/up.sh        # Linux VPS，行为一致
```

也可以手动配置：

```bash
cd deploy
cp .env.example .env
# 在 .env 填 BASIC_AUTH_PASSWORD、独立 LONGTERM_WRITE_PASSWORD、随机 LONGTERM_PROXY_TOKEN；
# LONGTERM_WRITE_POLICY=trusted_proxy 时也填实际 LONGTERM_TRUSTED_PROXY_IPS（规则见下）
docker compose up -d --build
```

就绪后打开 <http://localhost:8080>，用 `deploy/.env` 中的**入口**用户名/口令登录。编辑持仓或刷新时再输入独立的长期台写口令；不是入口口令，也不在浏览器中持久保存。

首次启动会自动完成：构建镜像 → app 容器发现没有数据库、自动采集一次（约 45 秒）；若挂载的 `config/` 为空，
entrypoint 会把镜像内的 `config/funds.example.json` 补齐过去（只补示例模板，不自动创建 `config/funds.json`）
→ caddy 校验口令、用明文现算哈希并启动 → 健康检查通过后对外服务。全程不需要手工生成口令哈希，
也不需要预先准备数据库。

`deploy/up.ps1` / `deploy/up.sh` 新建 `.env` 时会分角色随机生成，不在输出中回显已有凭据；已有 `.env` 不改写、不打印旧口令，先校验入口口令是否满足规则，再提醒补齐 `LONGTERM_PROXY_TOKEN` 和 `LONGTERM_WRITE_PASSWORD`。独立部署请从项目根调用 `pwsh deploy/up.ps1` 或 `sh deploy/up.sh`：留存项目读写 `deploy/.env`，只保留根 Compose 文件的独立部署读写同目录 `.env`，不借用另一布局的环境文件。也可手动新建独立部署同目录 `.env`，不改已有文件。生成 `LONGTERM_WRITE_PASSWORD` 与 `BASIC_AUTH_PASSWORD` 应分别随机，旧部署已有合格入口口令可保留。Caddy 缺内部令牌拒绝启动，应用缺独立写口令则拒绝**长期台**写入，没有回落到入口口令的通路。脚本显示的地址随部署变化：`deploy` 为 `8080`，独立 Compose 为 `18880`；手动将独立 Compose 暴露到域名 HTTPS 时按该文件注释另开放 80/443。部署脚本的自动回归在临时副本运行，通过假 Docker 记录调用并只读执行 `compose config`，不启动容器，不读取真实运行凭据。

### 写入权限与部署迁移

应用端口的访问控制以 `LONGTERM_WRITE_POLICY` 为准：`local` 是未设时的默认（仅回环直连 peer 和 loopback Host，不新增写口令，仅适用于用户可控的单机单实例单用户）；`off` 让所有非 GET/HEAD/OPTIONS 请求 403，读接口照常；`trusted_proxy` 仅接受 `LONGTERM_TRUSTED_PROXY_IPS` 所列实际 Docker 对端 IP，并要求 `LONGTERM_PROXY_TOKEN` 与 Caddy 注入的内部头一致。`X-Forwarded-For`、`X-Real-IP`、`Origin` 或 `Referer` 都不是写授权依据。可信代理下，长期台配置保存和刷新还必须有已配置的独立写口令及有效的 `X-Longterm-Write-Session`。普通入口口令不足，无口令能力不降级为可写；口令错误返回 401，非法/过期/重启失效的写会话或资源不被授权返回 403，配置版本冲突仍是 409。

**兼容性**：本版本没有把既有 `POST /api/watchlist` 纳入长期台独立写口令会话，避免升级后自选管理不可用。其编辑仍由 Caddy 入口 BasicAuth 保护（需先经受信网关），`LONGTERM_WRITE_PASSWORD` 缺失不会连带拒绝此既有写入口，这是明确的残余风险，后续按同一原则单独审查。`off` 是整站只读，自选也不能写入；`local` 回环直连仍按既有规则写自选。除上述写入口外，未知非只读路由在应用层 fail-closed（可信代理下返回 `WRITE_SESSION_INVALID`）。长期台会话不得拿来修改自选。

**升级已有部署（0.3.2 → 0.3.3，不改数据）**：

1. 备份 `data/` 与 `config/`，保留原入口口令及资金配置；不要用新模板覆盖已有 `.env`。两个部署家族只选一个实际正在用的文件，已位于 `deploy/` 或只用根目录独立文件；若两份文件都留档，接入迁移时同步 `LONGTERM_*`、代理地址和同名镜像 tag，不能让两个 app 同时写同一份数据。
2. 手动为现有部署设置 `LONGTERM_WRITE_POLICY=trusted_proxy`，分别生成 `LONGTERM_WRITE_PASSWORD`、`LONGTERM_PROXY_TOKEN` 并填到对应秘密文件。文件应仅管理员可读、不放构建参数或聊天日志；在终端读取生成结果时慎防 shell history。
3. 两份 Compose 以**同一个固定内网**连接 caddy/app：默认 Caddy 地址 `ETF_TRUSTED_PROXY_IP=172.18.0.1`，Docker 地址池 `ETF_TRUSTED_PROXY_SUBNET=172.18.0.0/16`；`LONGTERM_TRUSTED_PROXY_IPS=172.18.0.1` 是 Caddy 到 app 的固定对端 IP，不是浏览器地址或任意私网白名单。docker compose 自带网段可能需在**部署后**用 `docker network inspect` 确认真实 caddy 地址，或将两个地址同时改成规划好的空闲固定地址；不要用通配或盲改运行中的共享网络。`internal: true` 下容器可经同一内部网络互访；只有 caddy 暴露 8080（standalone 18880）。不要把 app:8770 发布到公网/LAN，不要把公网入口当可信来源。
4. `app` 应只保留一个应用写实例；`../data`（standalone `./data`）要可写，长期台配置、备份临时文件与缓存都落盘。`config` 挂载必须保持目录 RW（standalone `./config:/app/config`，deploy `../config:/app/config`，**不要加 `:ro`**）；仅把资金 JSON 标只读也会使编辑失败。新建或重建 app 并观察健康状态后，用**入口口令**读 overview，再由浏览器单独验证写口令；最终部署校验应由 T6/运维在隔离环境做，不把只读 403 当数据损坏，也不在真实资金文件上测试保存。
5. `off` 可在任意家族中使用作整站只读；它会拒绝旧自选写入，需写回前先切回已验过的适用策略。直连 `python -m uvicorn ... --host 127.0.0.1` 的本机开发仍默认无需额外写口令；用局域网 IP 直连本机或容器 8770 不享有 local 授权。通过 Caddy 使用 `http://` 时两把口令均为明文传输，仅能角色隔离；跨网络请配置域名 HTTPS 或受控 HTTPS 代理。

`LONGTERM_*` 变更后需重新创建对应服务使配置生效。Compose 中 Caddy 对非 `/api/longterm` 前缀路径剥离三组 `X-Longterm-*` 头；`/api/longterm` 前缀路径由 Caddy 用受信值覆盖客户端自带的内部令牌，同时透传写口令/写会话头供应用校验（内部令牌不注入到 Caddy 进程环境外）。口径缺口见 [`docs/REVIEW_FIX2_SPEC.md`](docs/REVIEW_FIX2_SPEC.md) §7 与 [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) §13.6；T6 独立复验和浏览器端写口令流程结果不要以本 README 或历史报告代替。

### 三个容器

| 容器 | 作用 | 说明 |
| --- | --- | --- |
| `etf-app` | FastAPI + 静态页面 | 首次启动自动采集，并把示例配置 `funds.example.json` 补齐到空的 `config/` 挂载目录（不创建 `funds.json`）；健康检查为 `/api/meta` |
| `etf-collector` | 定时采集 | 只在**交易时段 08:55–11:32、12:58–16:10** 每 5 分钟跑一次（午休 11:33–12:57 跳过），夜间不打扰数据源；失败保留旧库 |
| `etf-caddy` | 反代 + BasicAuth | 启动时校验 `BASIC_AUTH_PASSWORD` 并用其现算哈希（不回显、不写入镜像/日志）；deploy compose 默认只暴露 8080 |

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

不想带源码或 `deploy/` 目录，只需拷走仓库根目录的 `docker-compose.standalone.yml` 一个文件，
在同目录手动创建 `.env` 设置以下独立凭据（不提供默认口令；正常首次安装可在仓库中运行 `sh deploy/up.sh` 或 `pwsh deploy/up.ps1`，它们会自动写独立部署 `.env`）：

```bash
# 私有包先登录（公开包可跳过）
echo <带 read:packages 的 GitHub PAT> | docker login ghcr.io -u <GitHub 用户名> --password-stdin

# 示例仅展示三份独立随机值如何写入非日志的私有 .env；按需追加其他变量。
# 三个非空值各自随机，保存到仅管理员可读的同目录 .env，不要粘贴进聊天或日志。
# 必须再设置 LONGTERM_WRITE_POLICY=trusted_proxy、LONGTERM_TRUSTED_PROXY_IPS=<同一固定地址_ip>、
# ETF_TRUSTED_PROXY_IP=<同一固定地址_ip>、LONGTERM_PROXY_TOKEN=<第三随机值>。
docker compose -f docker-compose.standalone.yml up -d
# 打开 http://<主机>:18880，先用入口用户名 viewer 与入口口令登录。
# 实际写步骤与 .env 权限/网络地址迁移见上一节，勿把写口令当 BasicAuth 密码。
```

- 端口：宿主机 **18880** 映射到容器内 caddy 的 8080（`SITE_ADDRESS` 仍写 `:8080`）；deploy compose 的宿主机端口是 8080，两者不同。
- 口令：`BASIC_AUTH_PASSWORD` 必须在同目录 `.env` 或环境变量中显式设置；未设置、少于 8 位或仍是旧版公开默认口令时 caddy 拒绝启动并打印指引。
- 镜像默认 `ghcr.io/sulele89757/etf-dashbord:latest`，用 `ET_IMAGE` / `ET_TAG` 可换仓库或换版本（如 `ET_TAG=v0.1.0`）。
- 同一个文件完整带齐 app / collector / caddy 三件套，Caddyfile 内联在 `configs.caddyfile.content` 里，无需额外文件；要求 Docker Compose ≥ 2.23。
- 数据库落在 compose 文件同级的 `./data/`，配置在 `./config/`（要可写，`./config:/app/config` 不附加 `:ro`）；首次启动 entrypoint 会把镜像内的 `funds.example.json` 补齐到 `./config/`，按长期台页面空态用「编辑持仓」增加基金即可，不会自动创建 `funds.json`；同目录的 `.env` 不需复制进容器，Docker Compose 读取后按变量下发。
- 变量：`SITE_ADDRESS`、`BASIC_AUTH_USER`、`BASIC_AUTH_PASSWORD`、`LONGTERM_*`、`ETF_TRUSTED_PROXY_*` 与 `deploy/.env.example` 同名同义；部署前查看[写入权限与部署迁移](#写入权限与部署迁移)。
- 前端缓存：`web/longterm.html`、`web/index.html`、`web/glossary.html` 的静态资源统一带 `?v=0.4.0`；首页与 `/static/*` 是 `Cache-Control: no-cache, must-revalidate`（ETag 命中仍 304），页面不依赖 CDN。项目**没有前端构建链**，改过 `web/` 后把资源引用的版本串统一递增并发布/拉取新镜像；普通刷新即可生效，旧界面需确认镜像版本，不要只换 `latest` 标签而不拉新。

## 已知问题与注意事项

1. **名单不等于当前持仓。** 默认核心池（20 只、7 类主流宽基）是按规模/流动性推荐的监测池，可自定义；只有历史池 24 只曾在 2025 年报中实名披露为汇金重仓（`huijin_yi` 仅作历史标签）。2026 年起已无实名持仓披露，真实持仓不可验证；新加入的 ETF 更不代表汇金持有。
2. **日成交额误差 1–2%。** 新浪日线接口不给 `amount`，按 `volume × close` 近似；近 20 个交易日因有 5 分钟真实额，误差为 0。
3. **份额只有 13–14 天历史。** 初始份额快照来自第三方回填，之后靠每日收盘快照累积；托底日样本数会随天数增长。
4. **日线源当日数据要收盘后才更新**，`/api/daily` 已用当日分钟数据补最后一根，但收盘前该值不完整。
5. **公开行情源的份额字段不稳定**：沪市曾整片不更新，遇到 `trust.markets = stale` 时页面会隐藏数字。
6. **东财接口可能限流**（`RemoteDisconnected`），因此新浪是主源、东财是兜底；采集失败超过 3 个标的会放弃本次替换。
7. **`--offline` 不抓行情，重建仍会替换数据库并回灌份额**：它保留静态历史及可读的旧 `etf_share`，但并不保留其它表的旧业务数据；不要把它当恢复命令，勿误用。
8. **长期台份额样本短，缺失历史不会凭空补**：`etf_share` 在本地 2026-12-17 修复前的运行库只留下 387 行（360 条静态快照到 12-14、27 条收盘快照到 12-16），原 12-15 行已丢失，不能从静态模板或当前库凭空补回；需真实备份或源端记录，不能伪造。0.3.3 起重建静态优先→旧库只读回灌→收盘快照追加入新库；`--offline` 同样回灌，重复构建幂等。`meta.share_history_rows`、`share_carried_rows`（实际新增回灌数）、`share_carry_skipped_rows`、`share_close_rows` 分别记录各类行数；旧库缺失/空/无表按正常空库，`ShareCarryError` 表示旧库无法读取且中止替换，旧库不覆盖。缺失日期需要备份或源端真实记录再回补，本仓库不伪造；建议在收盘后按 [备份命令](#采集与自检命令) 保留数据库，并定期做恢复演练。净申赎为「份额变动 × 收盘价」估算，不是官方申赎确认；份额源未日更时不给数字。
9. **长期台估值覆盖不均**：PE(TTM) 以中证官网为主源（快照 `peg` 或 `indexCsiDsPe` 日频历史），未覆盖/失败回退蛋卷 `pe`（周频）；PB/股息率/ROE 仅蛋卷覆盖的 8 个指数（缺失时 PB/股息率回退中证快照）；股息率历史分位无可靠免费源（恒为 `null`）；创业板50（399673）无任何估值源 → 显示「暂无估值」。不同指数 PE 来源不同，跨指数读数严格可比性有限；每个字段带 `*_source` / `*_as_of`。
10. **股票级重叠只是披露前十大口径的下界**：指数前十大成分仅覆盖中证/上证系列（深证系 399006 等未覆盖，列入 `uncovered_index_codes`）；基金重仓来自最新季报（当前 2026-09-30，滞后一个季度）。两者都不代表实时或全部持仓，不能当完整穿透。
11. **组合指数代理不是真实账户收益**：用跟踪指数价格收益（不含分红再投资、管理费、托管费、交易成本、跟踪误差与折溢价）按配置相对权重恒定权重每日再平衡合成，权重不是持仓市值或成本，历史仅自 2023-10-09 起；仅作回撤/风险代理读数。
12. **长期台外部公开源可能限流或改版**：中证 `indexCsiDsPe` 单只耗时可达十余秒、蛋卷接口需特定 Referer、天天基金 F10 为 HTML 页面、东财数据中心每页最多 500 条（国债需 19 页）。刷新时合法未覆盖记 `not_covered[]`；失败按分区/键沿用旧缓存并标 `carried_from`、`errors[]` 记录 `source/target/category/message/carried`，摘要只计本次成功、`ok=false/partial=true/cache_written=true` 并给退出码 1；读取侧 `meta.market_cache.carried[]` 列出沿用明细并给 `CACHE_CARRIED`。旧缓存也没有的字段返回 `null`「暂无」，绝不编造。缓存缺失/损坏时估值与股票级重叠降级，本地库模块（暴露/风险/资金面/纪律）照常。
13. **长期台只做事实监测、用户自设规则提示与固定规则判断支持**：`discipline[].message` 的「触发」只代表用户自设阈值条件成立；`judgment` 的估值档位、集中度结论与增减仓复核五状态只由公开数据与用户自设阈值按固定规则归纳，是事实与规则触发结果，不是交易指令、不预测收益；「托底日」是配置基金单日估算净申赎超过 `quant/config.json` 阈值的观察标签，scope 与主看板 `/api/topup`（核心池口径）不同，同一天结果可能不同，两处互不替代。
14. **长期台场外基金与资金面覆盖**：本地 `etf_share` / `etf_daily` 只覆盖场内 ETF；场外 ETF 联接/普通指数/LOF/指数增强/主动基金没有份额快照与收盘价序列，直接口径 `flows`（`configured_funds`）会将其列入 `flows.coverage.missing`，按口径单日合计为 `null`（不完整合计不进入累计/托底/广度/连续天数），不是 0——示例配置（场外为主）下直接口径即为此「覆盖不全/样本不足」降级状态（仅 510300 有份额序列）。**阶段资金面的可用读数来自并列追加的 `flows.etf_proxy`（场内 ETF 指数代理口径）**：按持有基金跟踪的指数用本地监测池中对应指数场内 ETF 的真实份额变化估算（2026-12-15 快照示例：8 只代理 ETF、5 日 +36.05 亿元、20 日样本不足、托底 2 日、广度 3/8），显著标注为「场内 ETF 份额代理，仅反映对应指数场内 ETF，不代表你持有的场外基金真实申赎，也不是你的账户」；它不覆盖直接口径，也不伪造场外基金每日份额。代理 ETF 覆盖不全（如新纳入 ETF 尚无份额历史）或份额源 stale 时，合计与对应指数如实 `partial`/`null`，不得用个别 ETF 数据冒充完整。场外基金的估值/回撤/暴露/重叠/纪律不受影响。
15. **场外指数基金按跟踪指数代理**：ETF 联接、普通场外指数、指数增强、LOF 的暴露/估值/回撤均按其跟踪指数口径计算（`mapping_mode="tracked_index"`），不是基金真实持仓穿透，也不代表基金净值；指数增强的主动偏离、联接基金的现金仓位/费用与跟踪误差未建模。主动基金仅在用户显式填写 `index`/`index_code` 时以参考指数代理（`manual_proxy`）纳入，其季报前十大重仓仍按实际披露参与 `fund_top10` 重叠参考，不代表全部持仓。
16. **长期台季报前十大重仓按表头解析并做值域校验（t9 修复 F2）**：天天基金 F10 旧年度页面为七列表格（第 7 列是「持仓市值（万元）」）、当期页面为九列；解析按 `<thead>` 表头列名定位「占净值比例」列（兼容空白/百分比/千分位），不再按固定下标取列，报告期取「截止至」并与标题季度交叉校验。每只权重须在 `(0,100]`、前十大合计须在 `(0,100.5]`、`top10_weight_pct` 与个股合计一致，否则本次解析判失败：刷新记入 `errors`（`eastmoney_f10_jjcc`，带原因）、不写/不覆盖缓存、有效旧缓存保留并标 `carried_from`、坏旧缓存丢弃；摘要「基金重仓 x/N」只统计本次真正成功的条数并给「失败 N 项」。读取旧缓存时同样校验：异常值（如历史错列产生的 `4122829.66` / `792367.85`）不展示、不参与 `fund_top10` 重叠，列入 `fund_top10.invalid_fund_codes/invalid_holdings` 并给 `FUND_HOLDINGS_INVALID`（warn）。当年页面为空才回退上一年，任一年解析失败立即抛错不静默回退；真实页面 fixture 见 `scripts/fixtures/jjcc_*.txt`。
17. **长期台未知基金代码与未知指数**：F10 缓存必须同时有有效基金简称与可信类型才采信；无简称/元数据缺失（如无效代码 `999999`，其 F10 页面返回「货币型」但无简称）按 `type="unknown"`、`status="degraded"`、`supported=false`、`mapping_mode=null` 处理，权重进未识别、不参与聚合、不伪造，给 `METADATA_MISSING`（本地池回退加 `METADATA_FALLBACK_LOCAL`，配置覆盖被忽略加 `INDEX_OVERRIDE_IGNORED`）；有有效简称的真实非指数基金（货币基金 `000198`、主动基金 `110022` 等）才按 `unsupported` + `FUND_TYPE_UNSUPPORTED` 处理。指数型基金解析或手动覆盖出的 `index_code` 不在规范注册表内（如 `999999`）时为 `unsupported` + `INDEX_UNSUPPORTED` + `mapping_mode=null`，不参与任何聚合。刷新侧 F10 无有效简称/类型的元数据不写入缓存并记 `errors[eastmoney_f10_jbgk]`。
18. **0.3.1 起部署不再提供公开默认口令（迁移）**：`deploy/docker-compose.yml`、`docker-compose.standalone.yml` 的 caddy 不再有 `etf-dashboard` 默认口令回退；`BASIC_AUTH_PASSWORD` 未设置、少于 8 位或仍是旧默认口令时拒绝启动并打印指引。升级前在 `deploy/.env`（独立部署为同目录 `.env`）设置至少 8 位随机强口令即可，`deploy/up.ps1` / `up.sh` 会自动生成并校验。开发时直接运行 `uvicorn` 的本地 8770 用法不变（不经 caddy，无 BasicAuth）。

## 目录结构

```
etf-dashboard/
├── assets/huijin_pool.json   # 2025 年报汇金历史持仓池（只读，24 只，仅作历史标注）
├── assets/watchlist.default.json  # 默认监测池：核心 20 + 观察 7
├── config/funds.example.json # 长期持有参考台配置示例（复制为 config/funds.json 后修改，后者已 gitignore）
├── config/watchlist.json     # 运行期自选名单（首次运行自动生成，面板「自选管理」维护）
├── data/dashboard.db         # SQLite（采集生成，已 gitignore）
│   ├── history/                 # 本次运行的只读历史快照与索引（成功后写入，停服/重启后不承诺恢复）
│   └── longterm_market.json     # 长期台外部数据缓存（刷新脚本生成，已 gitignore；只读服务端）
├── deploy/                   # Dockerfile / compose / Caddyfile / entrypoint.sh / up 脚本 / .env 示例
├── docs/                     # 接口契约、数据源、算法、回测报告、长期台规格与 REVIEW_FIX / REVIEW_FIX2 修复口径与验收
├── ingest/                   # 免费源采集（新浪 / 腾讯 / 东财兜底）与落库；indices.py 为规范指数注册表；longterm_refresh/sources 为长期台刷新
├── quant/                    # 异动打分与回测校准
├── scripts/                  # 启动、冒烟、备份、长期台/自选/份额/重载/启动脚本回归，以及发布检查（verify_deploy_ops.py）
├── server/                   # FastAPI 接口层 + SQLite 访问层；longterm.py 为长期台路由与计算
└── web/                      # 静态看板（ECharts 本地内置；theme.js 公共主题；carried.js 沿用追溯格式化；无构建链）
```

## 合规说明

本看板输出的是**量价推测**，不是投资建议，也不是对任何机构当日交易的确认。
分钟放量只代表交易活跃度突变，公开行情无法识别买方身份；份额数据为 T+1 披露。

长期持有参考台的固定免责声明：「本页仅基于公开数据做事实监测与用户自设规则提示，不构成投资建议，也不代表任何机构持仓或交易确认。」
判断支持（`judgment`）的固定免责声明：「以下档位、集中度结论与复核提示仅由公开数据与用户自设阈值按固定规则计算，是事实归纳与规则触发结果，不构成投资建议。」
其估值/分位/成分/重仓/国债为公开数据缓存，可能延迟或调整，以数据源为准；纪律提醒只复述用户自设规则与事实读数，
判断支持只归纳公开数据的档位与规则触发结果，不预测收益，
不输出买入/卖出/加仓/减仓建议、目标价或仓位建议，也不产生任何交易指令。
