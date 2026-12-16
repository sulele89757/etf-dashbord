# 长期持有参考台 · 独立验收报告（VERIFICATION_LONGTERM）

> **最终状态（t7 最终整体复验，2026-12-16 12:43–12:53，Asia/Shanghai）：PASS（通过，可放行）。**
> F1（场外基金被排除）、F2（季报重仓解析错列/坏缓存/错误未上报）、F3（文档/CHANGELOG 缺口）、F4（未知代码状态）均已修复并通过独立复验；复验对象为修复后的新快照，详见文末 **「10. 最终整体复验（t7）」**。
> **以下 §0–§9 为 t4 对 2026-12-16 11:55 修复前快照的历史 FAIL 记录，按原样保留，不因复验通过而改写。**

- 验收任务：t4 [verify] 独立验收（指标复算、边界、页面、只读与回归）；后续 t7 最终整体复验见 §10
- 验收人：verifier（独立验收，不改产品代码、不提交 git）
- 报告日期：2026-12-16（Asia/Shanghai）
- 验收对象快照：`D:\Tools\deepseek-harness\etf-dashboard` 工作区在 **2026-12-16 11:55 左右**的完整副本（git HEAD `94e0460` + t1~t3 的未提交改动），复制到 `D:\Tools\deepseek-harness\.tmp\lt-verify\app` 后隔离运行。快照中 `server/longterm.py` 为修复前版本（100,576 字节，sha256 `7C82D128…D3DD2A1`）；验收进行期间 backend-dev/frontend-dev 已在真实工作区开始修复（`server/longterm.py`、`config/funds.example.json` 等有更新），**本报告的 FAIL 结论针对上述修复前快照**，修复完成后需按新快照复验。
- 总体结论：**FAIL（不通过）**。核心数值口径、边界降级、页面呈现、只读与回归大体通过，但存在 **2 项阻断**（场外指数基金被全部排除；基金季报前十大重仓解析在真实刷新中产出异常数值并显示到页面），另有 2 项低优先级规范/文档偏差。
- 产物位置：测试脚本、原始响应、日志、结果 JSON、截图均在 `.playwright/longterm-verify/`；验收未改动 `server/`、`ingest/`、`web/`、`config/`、`data/` 等产品文件，未创建 `config/funds.json` 与 `data/longterm_market.json`（真实仓库验收后仍只有 `config/funds.example.json`、`config/watchlist.json` 与数据库文件），未执行 git 提交（HEAD 仍为 `94e0460`）。

---

## 0. 结论一览

| 验收项 | 结果 | 说明 |
| --- | --- | --- |
| 1) 规格符合与数值复算 | **FAIL（仅 1 处数据异常）** | 示例 6 只 ETF 配置 125 项独立核对 124 项通过；唯一失败为基金重仓 `588000` 的 `report_date=2025-12-31`、`top10_weight_pct=4122829.66`（明显错误，见 F2）。其余暴露/重叠/风格/偏离/净申赎/广度/回撤/均线偏离/波动率/估值分位/降级全部与独立手算一致。另两组配置（等权 4 只、覆盖+权重和 200+未知指数）56 项复算全部通过（同样受 `588000` 数据异常影响）。 |
| 2) 配置与边界 | PASS | 101 项矩阵全部通过：空/缺失配置、32 类非法配置 422、仅代码等权、手动覆盖、权重和≠100 归一化、未知指数/未知代码、policy 缺失/部分目标/阈值含等于触发/超线、缓存缺失/损坏/部分/过期/指纹不匹配，均不 500、不伪造估值；刷新失败后可正常重试（文件锁释放）。 |
| 3) 只读与回归 | PASS | 真实库 `dashboard.db`、`-wal`、`-shm` 内容哈希在测试前后一致；真实仓库只读服务上 24 个 GET 路径均按预期 200（仅故意请求的未知路由 404）；`scripts/smoke_api.py` 退出码 0；首页 13 卡片、自选抽屉、面板说明均正常。 |
| 4) 浏览器实测 | PASS（真实状态） | 真实接口联调：首页/面板说明/长期台就绪/空配置/场外基金配置均无 JS 错误或 console error；1440 浅/深、820、390 宽度均无横向溢出；主题切换正常；部分降级与 500 用真实响应体 mock 验证通过（仅 mock 500 时浏览器自动打印一条网络 500 日志，属预期）。 |
| 5) 文案与合规边界 | PASS（页面与 API 文案） | 长期台页面/说明/API `discipline[].message`（54 条）严格禁用词 0 命中；仅有「不是用户真实账户的买入持有路径」这一否定式代理假设含「买入」；汇金/国家队在长期页 0 次出现；免责声明、指数代理≠真实账户、样本短、来源与截至日、前十大为下界、托底日非机构确认均明确展示。场外基金被标为「非指数型基金」属 F1 连带文案问题。 |
| 6) 规范与交付 | 部分通过（低优先级偏差 F3/F4） | 前端 HTML/CSS/JS 中文注释 0；后端新增注释与 docstring 中文（ASCII 注释仅分隔线）；`?v=` 全部为 `0.3.0`、无旧版本引用；README/API_CONTRACT §13/glossary 与实现一致；CHANGELOG 0.3.0 仅后端条目、未记录前端页面/入口/说明页改动，DATA_SOURCE/ALGORITHM 未补长期台章节（低优先级）；无新增第三方依赖、无硬编码密钥/代理，部署仅复用已有 config/data 挂载；无 git 提交。 |

**阻断项：F1（场外基金全部被排除）、F2（基金重仓解析数据异常，真实刷新复现并可显示在页面）。**

---

## 1. 阻断发现（FAIL）

### F1【阻断】场外指数基金被全部判为 unsupported 并排除出所有聚合

- 位置（修复前快照）：`server/longterm.py` `_resolve_funds()` 第 408–414 行，支持条件写死为
  `supported = ("指数型-股票" in fund_type) and ("ETF" in name) and ("联接" not in name)`。
  这会把所有场外 ETF 联接基金（名称含「联接」）、指数增强基金、LOF 等 `指数型-股票` 基金判为不支持；与用户「只买场外相关基金、不买场内 ETF」的实际需求直接冲突。
- 独立复现（隔离副本 `app3`，真实外网刷新，非 mock）：
  - 配置（`config-otc`）：`110020`(易方达沪深300ETF联接A) 30%、`000961`(天弘沪深300ETF联接A) 15%、`163407`(兴全沪深300指数(LOF)A) 10%、`001548`(天弘上证50ETF联接A) 15%、`110003`(易方达上证50增强A) 10%、`000478`(建信中证500指数增强A) 20%；policy targets 000300:45 / 000016:25 / 000905:30，deviation_pp 5，drawdown_review_pct 15。
  - 命令：在隔离副本执行 `python -m ingest.longterm_refresh`（经 `HTTPS_PROXY/HTTP_PROXY=http://127.0.0.1:7890`）→ 退出码 0，元数据 6/6、估值 3/3、成分 3/3、重仓 6/6；再 `GET /api/longterm/overview`（结果存 `overview-otc.json`）。
  - 实测每位基金的 F10 名称、类型、跟踪指数均自动解析正确：`110020 易方达沪深300ETF联接A / 指数型-股票 / 沪深300 / 000300`、`110003 易方达上证50增强A / 指数型-股票 / 上证50 / 000016`、`000478 建信中证500指数增强A / 指数型-股票 / 中证500 / 000905` 等；但 6 只全部 `status=unsupported, supported=false`，warning 均为 `FUND_TYPE_UNSUPPORTED`。
  - 聚合结果：`exposure.resolved_weight_pct=0`、`unresolved=100`、`by_index=[]`、`by_style` 未分类 100；`valuation=[]`；`risk.indices=[]`、`portfolio_proxy.status=unavailable`；`flows.coverage.configured=0`、`with_share_series=0`、5 日 `net_flow_yi=null`；`discipline` 仅 1 条（组合代理 `not_evaluated`），用户设置的 3 个目标、偏离阈值、回撤阈值完全未生效。
  - 页面实测（`http://127.0.0.1:18963/static/longterm.html?v=0.3.0`，截图 `shots/otc-excluded-1440-light.png`）：6 只基金全部显示「不纳入统计」，行内文案为「非指数型基金，本页不纳入指数暴露、估值、风险与资金面统计」——这些实际是指数型-股票基金，文案也不准确；估值区「暂无估值数据」；资金面显示「已有 0/20 个相邻单日区间」，而本地库实际有 16 个快照日/13 个单日区间（范围被过滤为 0 后样本提示产生误导）。
- 期望：场外指数基金（ETF 联接、指数增强、LOF 等指数型-股票份额）应按可解析的跟踪指数计入暴露/风格/重叠/估值/回撤/资金面（或其声明的代理口径），至少不能因名称不含「ETF」或含「联接」被排除；不支持的判断应基于「基金类型/跟踪标的能否解析」，而非名称关键词；不支持的提示文案需与实际类型一致，样本区间提示不得因范围为 0 而显示错误的实际样本数。
- 关联修复：captain 已告知后续任务会扩展场外基金支持并增加「场内 ETF 指数代理口径」`flows.etf_proxy`（t8/t6）；本报告仅对修复前快照判 FAIL，修复后按新快照复验（包括代理 ETF 集合、direct 口径降级等）。

### F2【阻断·数据正确性】基金季报前十大重仓解析把「持仓市值」当「占净值比例」，真实刷新产出并展示异常数值

- 位置（修复前快照）：
  - `ingest/longterm_sources.py` `parse_jjcc()` 第 179 行固定取 `cells[6]` 作为权重：`wt = cells[6].replace("%", ...)`；
  - 同文件 `fetch_fund_holdings()` 第 203–214 行：当年（`year`）响应解析不到内容时回退上一年（`year-1`），并把回退结果当作正常披露返回。
- 根因实测：天天基金 F10 `FundArchivesDatas.aspx?type=jjcc` 的表格列数会变化。2026 年三季报块为 9 列（含「最新价/涨跌幅/相关资讯」），第 7 列（index 6）恰为「占净值比例」；2025 年各季度块为 7 列（无最新价/涨跌幅），index 6 实为「持仓市值（万元）」，真正的「占净值比例」在 index 4。`parse_jjcc` 对 7 列块会把市值当百分比。
- 独立复现 A（确定性，纯解析）：`raw/jjcc_588000_2026.txt` 与 `raw/jjcc_588000_2025.txt` 为本次验收从真实源抓取的原始响应；运行 `python .playwright/longterm-verify/audit_jjcc.py`：
  - 2026 原文：表头 9 列，`parse_jjcc → ('2026-09-30', 58.92, [('688256', 9.61), ('688012', 7.77), ('688008', 7.56)])`（正确，与规格 §3.7「588000 第一 688256 寒武纪 9.61%」一致）；
  - 2025 原文：表头 7 列，`parse_jjcc → ('2025-12-31', 4122829.66, [('688981', 792367.85), ('688256', 725381.78), ('688041', 676284.55)])`；而该表真实占净值比例为 10.42%、9.54%、8.90%，前十合计应为 54.23%。解析器把 792,367.85 万元市值当成 792,367.85% 权重。
- 独立复现 B（真实刷新，间歇触发）：第一次在隔离副本执行 `python -m ingest.longterm_refresh`（2026-12-16 11:56:56 开始，43.0s 完成，退出码 0）写入的缓存中，`fund_holdings["588000"] = {report_date:"2025-12-31", top10_weight_pct:4122829.66, stocks:[{code:"688981", weight_pct:792367.85}, …]}`；`errors[]` 中没有任何针对 588000 的记录，刷新摘要反而显示「基金重仓 6/6」。第二次经 `POST /api/longterm/refresh` 真实刷新（12:04:54）得到的是正确的 `2026-09-30 / 58.92`（`app4` 缓存）。同一会话内 `probe_fetch.py 588000` 单独抓取也返回正确的 `2026-09-30 58.92`，说明当年响应偶发为空/不可解析时静默回退上一年，把错误数据带入缓存。
- 对 API 与页面的实际影响：
  - 第一次刷新后的 `GET /api/longterm/overview`（`overview-ready.json`）中 `overlap.stock_level.fund_top10.funds` 的 588000 条目返回 `top10_weight_pct=4122829.66` 与上述市值权重；前端按接口直接展示，真实页面（`shots/ready-1440-light.png`、`ready-1440-dark.png`）在「基金前十大重仓股重叠」表中显示 `4122829.66%`（浏览器实测文本命中 `4,?122,?829\.66`）。这违反规格「绝不合成数据/不伪造」「权重为占净值比例」的要求，属于用户可见的错误读数。
  - 本次示例配置里 588000 前十大均为科创板 688 代码，与其他 5 只基金前十大无交集，因此 15 对基金级重叠的公共股票数与加权值恰好未受影响；但任何包含相同重仓股（如 688981 中芯国际等）的配置都会以「市值」参与 `min()` 计算，得到虚高的加权重叠下界，属实质性计算污染。
- 期望：解析应按表头定位「占净值比例」列（或仅接受带 `%` 的单元格并换算），并对结果做值域校验（`0 < weight_pct ≤ 100`、`top10_weight_pct ≤ 100`）；当年无数据时回退上一年应按该年真实表头正确解析，且若解析结果异常应拒绝写入（不写猜测值，标 `errors[]`/缺口）。摘要中的「基金重仓 6/6」不应把异常/错误报告期计入成功。

---

## 2. 低优先级发现（不阻断，但建议一并修正）

### F3【低·文档】CHANGELOG 0.3.0 只记录了后端条目；DATA_SOURCE / ALGORITHM 未补长期台章节
- `CHANGELOG.md` 的 `## [0.3.0]` 仅有「新增 / 长期持有参考台后端与数据层」一条，未记录同一版本新增的前端页面 `web/longterm.*`、首页「长期持有」入口、`web/glossary.html` 新增章节与 `?v=0.3.0` 版本串（t3 交付说明中也注明待补）。按 AGENTS.md「任何会影响使用方的变更写 CHANGELOG」，应补前端条目。
- `docs/DATA_SOURCE.md`、`docs/ALGORITHM.md` 在快照中无长期台内容（grep `长期|longterm` 无命中），而 `docs/LONGTERM_SPEC.md §5.6` 的文档清单列了这两项（未勾选）。当前 README 与 API_CONTRACT 指向 `LONGTERM_SPEC.md` 的口径说明，可接受但建议补齐或明确不再更新这两份文档。

### F4【低·口径】未知基金代码 `999999` 被标为 `unsupported` 而非规格示例的 `degraded`；场外基金文案问题并入 F1
- 实测配置含 `999999`（F10 返回无基金简称、类型「货币型」）时：`name=999999`、`name_source=code_fallback`、`type=货币型`、`status=unsupported`、`supported=false`、`index_source=unresolved`；权重进入未识别权重，未当作 ETF、未产生估值/风险数据。功能上满足「不得当作 ETF、不伪造」，但与规格 §3.6 括注的「`degraded`/无有效名称」状态不完全一致；建议统一未知代码的状态判定。

---

## 3. 验收环境、测试配置与口径

### 3.1 隔离方式与测试配置
- 所有运行期配置/缓存/刷新均在被验快照的临时副本中进行：`D:\Tools\deepseek-harness\.tmp\lt-verify\app`（示例）、`app2`（边界矩阵）、`app3`（场外真实配置）、`app4`（页面/接口刷新全流程）；真实工作区未被写入运行期文件。临时服务端口：18961（真实仓库只读服务）、18962（示例就绪）、18963（场外配置）、18964（刷新流程）、18965（空配置）。
- 配置 A（原示例 6 只，`cache-example.json`+`overview-ready.json`）：510300 30、159919 10、510500 20、588000 15、159915 15、512100 10；policy targets 000300:40/000905:20/000688:15/399006:15/000852:10，deviation_pp 5，drawdown_review_pct 15。
- 配置 B（仅代码、等权、无 policy，`overview-equalweight.json`）：`510300,510500,588000,512100` 均不填 weight。
- 配置 C（覆盖/权重和 200/未知指数、`overview-override.json`）：510300 80（手动 `index=中证500,index_code=000905`）、510500 50（仅 `index_code=000905`）、159915 40（仅 `index=沪深300`）、510050 30（`index_code=999999`）；policy targets 000905:50/000300:25/000688:10，deviation_pp 5，drawdown_review_pct 40。
- 配置 D（场外，F1）：见 F1；扩展场外配置另加 `000001`（华夏成长混合，混合型-灵活）与 `999999`，结果 `overview-otc-extended.json`。
- 容差：金额/暴露/偏离/收益率/回撤/波动率/均线偏离等两位小数字段 ±0.005（收益率、相对强弱、代理点位 ±0.011 以覆盖舍入）；分位在同一数据源、同一窗口下按 0.1% 精确比对；日期、数量、状态精确比对。代理水平序列 775 点逐点差 ≤0.011（实测最大差 0.0）。

### 3.2 外部刷新（真实外网，经本机 HTTP 代理，环境变量传入，不在代码中硬编码）
- 首次 CLI 刷新：`fetched_at=2026-12-16T11:56:56+08:00`，耗时 43.0s，退出码 0；元数据 6/6、估值 5/5、成分权重 4/5、基金重仓 6/6、国债 19 页；`errors[]` 仅 `csindex_pe_history/399006 data 为空` 与 `csindex_top10/399006 weightList 为空`（未覆盖，预期降级）。`data/longterm_market.json` 528,494 字节。
- 第二次经服务端 `POST /api/longterm/refresh`（`app4`，18964）：首次 POST 返回 `200 {ok:true, started:true}`，紧接着第二次 POST 返回 `200 {ok:true, started:false, message:"已有刷新任务在运行"}`；轮询 `GET /api/longterm/refresh/status` 每 2s，约 61.2s 后 `running:false, ok:true`，message 含「基金元数据 6/6；估值 5/5；成分权重 4/5；基金重仓 6/6；国债 19 页」；随后 `GET /api/longterm/overview` 为 `ready`，`market_cache={present:true, stale:false, config_match:true}`。刷新前后 `app4` 的 `dashboard.db` 与 `-wal` 哈希与基线一致，刷新不写数据库。
- 刷新失败路径（空配置）：`run_refresh()` 返回 `ok:false`、message「刷新失败：未配置基金…（旧缓存保留）」；锁文件已释放，再次调用可正常重试执行（不返回 busy）。

### 3.3 原始数据独立来源
- 本地数据：真实仓库 `data/dashboard.db` 以 SQLite `file:...?mode=ro` 只读打开，独立读取 `index_daily`（14 个指数 × 775 个交易日，2023-10-09~2026-12-15）、`etf_daily`、`etf_share`（JOIN `etf_basic` 排除孤儿快照）、`etf_basic`、`meta`。
- 外部数据交叉核对（`live_crosscheck.py` 重新实时抓取，24 项全部通过）：中证 `indexValuation`（tradeDate 20261215，沪深300 peg 13.16、中证500 peg 21.52）、中证 `indexCsiDsPe?indexCode=000300`（3841 点，最后 2026-12-15/13.16，窗口 2569 点，分位 50.3%）、中证 `top10new` 000300/000905（top10Sum 20.92/5.88，明细逐项一致）、蛋卷 `index_eva/dj` 当前值（5 个持有指数 pe/pb/yeild/roe 逐项一致）、蛋卷 `pe_history/pb_history`（000300、399006 各 517 点、末点 2026-12-15 与缓存完全一致；399006 PE 分位 5.4%、PB 分位 17.6%）、东财 10Y 国债 19 页 6232 个有效点（最后 2026-12-15/1.501，与缓存逐点一致）。缓存与实时源一致，未发现缓存被篡改或使用旧值。

---

## 4. 指标复算与对账（验收项 1）

### 4.1 配置 A（示例 6 只）：独立脚本 125 项，124 通过 / 1 失败（F2）
独立脚本 `independent_calc.py` 不导入 `server.longterm`，仅用 sqlite3/数学公式重算；结果 `independent-results.json`、`independent-calc.log`。

| 指标 | 独立手算 | API | 结论 |
| --- | --- | --- | --- |
| 权重归一化 | 30/10/20/15/15/10 | 同 | PASS |
| 指数暴露 | 000300:40、000905:20、000688:15、399006:15、000852:10 | 同 | PASS |
| 风格占比 | 大盘 40、中小盘 30、成长 30、未分类 0 | 同 | PASS |
| 同指数重复 | 仅 000300：2 只（510300 30 + 159919 10），重复暴露 40.0% | 同 | PASS |
| 集中度 | HHI=0.255、有效指数 3.92、Top1 40.0、Top3 75.0（沪深300/中证500/科创50）、基金 HHI 0.195、coverage 100 | 同 | PASS |
| 目标偏离（5 项） | 实际=目标，偏离均 0.00pp，阈值 5pp → 全部 ok | 同 | PASS |
| 回撤复核（7 项） | 6 只持仓基金与组合代理距 1 年高点幅度均 ≥15% → 全部 triggered | 同 | PASS |
| 组合指数代理 | 775 日、起点 2023-10-09、末值 1184.92、区间收益 18.49%、距 1 年/3 年高点 -29.49%（2026-06-30）、最大回撤 -34.52%（2026-06-30→2026-11-26，未收复）、MA200 偏离 -16.03%、250 日波动 27.30%；775 个水平点逐点差最大 0.0 | 同 | PASS |
| 单指数风险 | 沪深300 -21.11%（高点 2026-06-22）、最大回撤 -22.95%（→2026-11-25）、MA200 偏离 -12.13%、波动 18.43/16.41/18.00；中证500 -27.40%、-35.08%、-15.22%、40.84/33.67/29.28；中证1000 -30.82%、-38.23%、-18.66%、48.28/38.22/30.62；科创50 -39.14%、-47.86%、-13.72%、65.00/54.49/46.72；创业板指 -46.73%、-50.06%、-30.20%、54.14/46.20/38.43 | 全部 ±0.01 内一致 | PASS |
| 快照样本 | 16 个快照日（2026-11-16~12-15）、13 个相邻单日、2 个跨期（各跨 4 个交易日） | 同 | PASS |
| 单日净申赎 | 13 个有效单日，逐日与 API 一致到 0.005 亿元；跨期 11-16→11-20 +624.37、11-20→11-26 +835.04（不计单日/累计/托底） | 同 | PASS |
| 5 日累计 | 12-09~12-15 合计 +78.34 亿元，window_start 2026-12-09 | 同 | PASS |
| 20 日累计 | 样本不足：net_flow_yi=null、covered_days=13、observed_total_days=13、required 20 | 同 | PASS |
| 连续净申购 | 3 日（2026-12-11~2026-12-15）；12-10 为负终止 | 同 | PASS |
| 净申购广度 | 2026-12-15：3/6 = 50.0%（510300、588000、159915 增；159919、510500、512100 减） | 同 | PASS |
| 托底日（阈值 100 亿） | 4 日：11-27 +110.63、11-30 +271.22、12-07 +108.57、12-08 +100.39；不含跨期 | 同 | PASS |
| 按指数资金流 | 沪深300 最新 +0.43 亿、5 日 +4.00 亿（ok） | 同 | PASS |
| 风格相对强弱 | 基准 000001 5/20/60 日：-0.33/+1.20/-6.63；大盘 -0.56/0.37/-10.91，相对 -0.23/-0.83/-4.28；中小盘 +0.42/+3.03/-15.22，相对 +0.75/+1.83/-8.59；成长 -0.96/+5.83/-20.59，相对 -0.63/+4.63/-13.96；20 日排名 成长>中小盘>大盘 | 全部 ±0.011 内一致 | PASS |
| 估值 沪深300 | PE 13.16（中证）分位 50.3%（n=2569，日频，2016-12-15 起）；PB 1.367 分位 29.0%（n=517 周频）；股息率 2.96%；ROE 10.37%；EY 7.60；10Y 1.501%；ERP 6.10pp、分位 84.4%（n=2569） | 同 | PASS |
| 估值 中证500 | PE 21.52 分位 56.3%；PB 1.9203 分位 50.7%；ERP 3.15pp 分位 84.2% | 同 | PASS |
| 估值 中证1000 | PE 25.02（中证历史末点）分位 42.2%（n=2569）；PB 1.9442 分位 11.8%（n=517）；ERP 2.50pp 分位 93.3% | 同 | PASS |
| 估值 科创50 | PE 33.55 分位 19.7%（n=1681，起始 2020-07-06）；PB 7.6471 分位 90.8%（n=360）；ERP 1.48pp 分位 96.3% | 同 | PASS |
| 估值 创业板指（蛋卷回退） | PE 26.9567（danjuan，周频）分位 5.4%（n=517）；PB 3.8641 分位 17.6%；ERP 2.21pp 分位 99.0%（n=517）；股息率历史分位 null + 提示 | 同 | PASS |
| 指数前十大重叠 | 覆盖 4/5（000300、000905、000688、000852），未覆盖 399006；6 对公共股票数与加权下界与缓存明细独立重算一致（如 000300 top10Sum 20.92、000905 5.88） | 同 | PASS |
| 基金前十大重仓重叠 | 15 对公共股票数与加权下界与缓存独立重算一致（510300 vs 159919：10 只公共、22.51%） | 同 | PASS（数据来源受 F2 影响） |
| **数据合理性（失败项）** | 基金 588000 的 top10 权重合计与个股权重应 ≤100% | API/页面返回 `4122829.66`、`792367.85` 等 | **FAIL → F2** |

补充：`independent_variants.py` 对配置 B/C 56 项核对全部通过（结果 `variants-results.json`）：
- 配置 B：等权 25 each；4 指数各 25；风格 大盘25/中小盘50/成长25/未分类0；HHI 0.25、有效指数 4.0、Top3 75、基金 HHI 0.25、无重复；5 日 +15.39 亿、20 日 null(13)、连续 3 日、广度 2/4=50.0%、托底 1 日（11-30 +241.40）、by_index 000300 +1.43/5.65、000688 +22.49/26.94、000852 -9.05/-12.73、000905 -13.44/-4.47、代理末值 1205.83、收益 20.58%、最大回撤 -35.52%、MA200 偏离 -14.39%、250 日波动 29.50%；组合含 4 指数等权时成长组为科创50单指数（5 日 -1.64%/相对 -1.31pp 等），与 API 一致。无 policy 时 9 条纪律全部 `not_configured`。
- 配置 C：权重 80/50/40/30 归一化为 40/25/20/15；000905 暴露 65%（重复，510300+510500）、000300 20%、999999 15%；风格 大盘20/中小盘65/成长0/未分类15；HHI 0.485、有效指数 2.06、Top3 100、基金 HHI 0.285；目标归一化 58.82/29.41/11.76，偏离 +6.18pp/-9.41pp 均 triggered，999999 not_evaluated，未持有目标 000688 给 info 警告；回撤阈值 40% 下 000300/000905/组合（-25.59%）均 ok；5 日 +59.79 亿、广度 2/4、托底 3 日（11-30 +170.36、12-07 +131.25、12-08 +110.01）、by_index 000905 -12.01/1.18、000300 +16.89/64.60、999999 -1.95/-5.98；代理 partial（剔除 999999，权重 000905 76.47%/000300 23.53%），末值 1145.86、最大回撤 -32.07%、MA200 偏离 -14.39%、250 日波动 26.21%，与独立重算一致；成长组 status=empty 全部 null。

### 4.2 边界与降级（验收项 2）：`boundary_tests.py` 101 项全部通过
- 空/缺失：文件不存在 → 200 `empty_config`、`CONFIG_MISSING`、present=false；`funds: []` → 200 `empty_config`、`CONFIG_EMPTY`、present=true；额外未知字段忽略。空态结构完整（state/as_of/generated_at/disclaimer/sources/warnings/config/meta/funds/exposure/overlap/valuation/risk/flows/discipline）。
- 非法配置 422（32 类，均中文 `config/funds.json 校验失败：…`，无 500、无半成品）：语法错误；根非对象；缺 funds；funds 非数组；条目非对象；code 数字/5 位/字母；重复代码；weight 部分提供/0/负数/字符串/布尔；version 2/“1”；name 空串；仅 index 未知；index 与 index_code 冲突；index_code 非 6 位；policy 非对象；targets 非对象；target key 未知；target 0/负数/字符串；target 同指数别名重复；deviation_pp 0/字符串；drawdown_review_pct 0/101/字符串。未知字段（含 policy 未知键）忽略 → 200 ready。
- 仅代码自动解析 + 等权：名称/类型/指数来源均自动（`eastmoney_f10`/`auto`），`weight_mode=equal_default`、`weight_raw=1.0`；policy 缺失 → `configured=false`、targets []、阈值为 null；纪律 9 条 `not_configured`，消息含「未配置」且不含「触发」。
- 手动覆盖：`index+index_code`、仅 `index_code`、仅 `index`（别名归一）均为 `index_source=config`；`index` 与 `index_code` 冲突 → 422。
- 权重和 ≠100：80/50/40/30 → 40/25/20/15，`weight_mode=explicit`。
- 未知指数 `999999`：不 500；作为标签暴露 15%（未分类）、`degraded`；估值 `unavailable`、pe/pb/股息率/ROE/EY/ERP/各分位与 as_of 全 null、`missing` 四项；风险 `unavailable`、回撤/均线/波动全 null + `INDEX_DAILY_MISSING`；代理剔除并重归一化、`PROXY_PARTIAL`；未编造任何数据。
- policy 状态与边界：阈值含等于触发实测通过（偏离 +5.00pp/-5.00pp 对 5pp → 双 triggered；回撤幅度 21.11% 对 21.11% → triggered）；仅 targets（单目标 40 归一化到 100%）无阈值 → 偏离 `not_configured`（仍给偏离数值 -55.00pp / null）、回撤 `not_configured`；targets+deviation 无回撤阈值 → 偏离 triggered、回撤 `not_configured` 且仍给事实回撤值；仅阈值无 targets → 偏离 `not_configured`（未配置目标权重）、回撤按阈值评估；单基金 100% + 额外未持有目标 → 偏离 +60pp triggered + `POLICY_PARTIAL_TARGETS` info；目标未覆盖持有指数 → `not_evaluated` + warn。
- 缓存降级：
  - 缓存缺失（删除文件）→ 200 ready + `CACHE_MISSING`；5 个估值全部 `unavailable` 且各字段 null、missing 四项；`index_top10`/`fund_top10` 均 `unavailable`、空数组 + `CONSTITUENTS_UNAVAILABLE`/`FUND_HOLDINGS_UNAVAILABLE`；暴露/风险/资金面/纪律改用本地数据仍正确（暴露 40/20/15/15/10、5 日 78.34、5 条偏离 ok）；基金名回退本地 `etf_basic`（`name_source=local_db`）。
  - 缓存损坏（非法 JSON）→ 同上（200 ready、CACHE_MISSING、估值 unavailable、无 500）。
  - 缓存部分缺失（`treasury.points=[]` 且删除蛋卷当前值 000905、399006）→ `TREASURY_UNAVAILABLE`；5 行 10Y/ERP/ERP 分位/erp_source/窗口全 null（不是 0）；399006 pe/pb/股息率/ROE/分位全 null → `unavailable`；000905 PE 仍 21.52（中证），PB 回退中证 1.82、股息率 1.79（source=csindex_official）、ROE null、status=partial、missing 仅 `erp_pct`；000852 partial missing erp，PE 25.02/PB 1.9442 保留；000300 partial missing erp，PE/PB 分位仍可算；风险/资金面不受影响（5 日 78.34、7 条回撤 triggered）。
  - 缓存过期（fetched_at/valuation as_of 改为 2026-12-10）→ `CACHE_STALE`、`meta.market_cache.stale=true`、`config_match=true`、旧值仍展示。
  - 配置指纹不匹配（新增 510050）→ `CACHE_CONFIG_MISMATCH`、`config_match=false`；510050 元数据回退本地 etf_basic 解析出 000016；000016 不在蛋卷缓存但中证快照覆盖 → PE 11.90/PB 1.20/股息率 3.52（csindex_official 回退）、ROE/分位 null、ERP 6.90 自算、status=ok、missing=[]（真实回退，非编造）。
- 刷新：启动 → 运行中 → 完成状态与 30s TTL 缓存失效（overview 变为 ready）均正常；并发第二次 POST 返回 started=false；失败后旧缓存保留、锁释放。

---

## 5. 只读与回归（验收项 3）

### 5.1 dashboard.db 哈希（含 WAL 场景说明）
- 本地库处于 WAL 模式且存在未 checkpoint 的 `data/dashboard.db-wal`（279,537,912 字节）：**只校验主库文件不足以代表完整逻辑状态**，故同时记录 `dashboard.db`、`dashboard.db-wal`、`dashboard.db-shm` 的 SHA-256、大小与 mtime。`-shm` 是 SQLite 的共享内存索引文件，可被重建；读取服务打开数据库时其 mtime 会更新，故以其内容哈希是否变化为准。

| 文件 | SHA-256（验收前 = 验收后） | 大小 | mtime（UTC） |
| --- | --- | --- | --- |
| data/dashboard.db | `97334B09CC29417F5A3037EADDDB073EA32B8BC4FA10431FB634F80EB4EB87DF` | 7,708,672 | 2026-12-15 03:38:38.1307923Z（未变） |
| data/dashboard.db-wal | `4223A135584834E93CFA5F50712BAA5A55DCD4CA3ABEB39D6065929E2974094D` | 279,537,912 | 2026-12-15 07:41:26.3750574Z（未变） |
| data/dashboard.db-shm | `06D12AAB501AF0BA9D69FE2F36491E926E34B2C10D6FB6109634058C00F65CE9` | 557,056 | 验收期间由 03:42:04Z 变为 03:57:49Z（打开 WAL 共享索引时的正常元数据更新；内容哈希不变） |

- 记录点：11:55 基线（服务未启动）→ 真实仓库只读服务（18961）完成 smoke 与 24 个 GET 路径后 → 全部临时服务停止后；三份文件的 SHA-256 始终与基线一致（`db-hashes-pre.txt`、`db-hashes-after-all-real-api.json`、`db-hashes-final.json`）。
- 隔离副本 `app4` 经页面接口完整刷新后，`dashboard.db` 与 `-wal` 哈希同样与基线一致，证明刷新路径不写数据库。
- 验收后真实仓库 `config/` 仅 `funds.example.json`、`watchlist.json`；`data/` 仅数据库三件套；未留下 `config/funds.json`、`data/longterm_market.json`、状态或锁文件。

### 5.2 接口回归与冒烟
- `python scripts/smoke_api.py --base http://127.0.0.1:18961`：退出码 0；共 13 行输出全部 200：
  - `[meta]` 交易日 2026-12-15、核心池 20、指数类 13；
  - `[overview]` 分钟点 238、今日 602.8 亿、昨日 568.89 亿、20 日均 862.33 亿、倍数 0.7；
  - `[indices]` 卡片 13；`[series]` 沪深300 分钟柱 238、5 分钟桶 47、红标 1；
  - `[topup]` 天数 13、托底日 5、份额可信度 sh/sz=ok、产品 18；
  - `[daily]` 775 行、2023-10-09~2026-12-15；`[categories]` 指数类 13、天数 15、月份 2026-12；`[session-compare]` 桶 48、放量日 5、常态日 5；`[backtest]` 口径 6、已校准；`[review]` 收盘复盘、结论 bid_only、倍数 0.7、净买入 56.98、明日条件 2；
  - `[longterm]` 200 `state=empty_config`、warnings=`['CONFIG_MISSING']`；`[longterm/refresh/status]` 200 `running=False ok=None message=尚未刷新`（未触发刷新）。
- 另外直接 GET（`endpoint-check-real.json`）：`/api/meta`、`/api/overview`、`/api/indices`、`/api/series/000300`、`/api/topup`、`/api/daily`、`/api/categories`、`/api/backtest`、`/api/session-compare`、`/api/review`、`/api/watchlist`（items 27）、`/api/watchlist/status`、`/api/watchlist/lookup?code=510300`、`/api/longterm/overview`、`/api/longterm`（别名）、`/api/longterm/refresh/status`、`/`、`/static/index.html`、`/static/glossary.html`、`/static/longterm.html`、`/static/longterm.js`、`/static/longterm.css`、`/static/vendor/echarts.min.js` 全部 200；故意请求的 `/api/nonexistent` 返回 404。未发送任何改变状态的 POST（真实环境）。
- 缓存头：`GET /`、`/static/longterm.html?v=0.3.0`、`/static/longterm.js?v=0.3.0`、`/static/glossary.html?v=0.3.0` 均返回 `Cache-Control: must-revalidate, no-cache` 与 ETag（js 类型 `application/javascript`）；与版本串配套。
- 首页/面板浏览器回归（18962，真实接口）：首页 `#cards button.card` 数量 13（代码 000010/000018/000016/000852/000905/000906/000510/399673/399006/000300/399330/000698/000688），标题「国家队 ETF 资金监测看板」，meta「13 个指数 · 亮灯 1 个 · 今日触发 3 个…」；顶栏保留「自选管理」按钮与「面板说明」链接（`/static/glossary.html?v=0.3.0`），新增「长期持有」链接 `/static/longterm.html?v=0.3.0`；点击「自选管理」抽屉打开（aria-hidden=false），摘要「共 27 只 核心池 20 观察池 7 覆盖 13 类指数 改动在保存前不生效」，分组子节点 13 个、含关闭按钮与输入框，未修改任何数据；面板说明页面 `#longterm` 章节存在（文本 3,921 字，含 长期持有参考台/指数暴露/HHI/有效指数数/PE(TTM)/ERP/最大回撤/MA200/波动率/组合指数代理/bridged/净申购广度/风格相对强弱/用户自设规则 等）；首页与说明页 console error/pageerror 均为 0。

---

## 6. 浏览器实测（验收项 4）

脚本 `browser_verify.js`（Playwright + 本机 Chromium，`--no-sandbox`），结果 `browser-results.json`、`browser.log`，截图 `shots/`。真实后端使用隔离副本服务（18962 示例就绪、18965 空配置、18963 场外配置）。

### 6.1 就绪态（示例配置，真实接口）
- 状态徽标「数据就绪」，`数据截至 2026-12-15`；五大区块全部可见且有内容：我的持仓（高 2135px，文本 3220 字）、估值与赔率（1210px / 2498 字）、回撤与位置（1570px / 2432 字）、阶段资金面（2241px / 4054 字）、纪律与再平衡（1133px / 2353 字）。
- 关键数字 25/25 探针全部命中：13.16、50.3%、6.10、84.4%、29.0%、2.96%、10.37%、1.501%、21.11%、34.52%、1184.92、16.03%、27.30%、78.34、50.0%、29.49%、22.51%、40.0%、0.255、3.92、5.4%、99.0%、27.40%、26.96、2.21；组合指数代理 ECharts canvas 已渲染（实测 719×250，1 个 canvas）；托底日/跨期/按指数/风格相对强弱/纪律消息均呈现。
- 合规要素（页面文本实测）：固定免责声明页头与页脚同时出现；「指数代理」与「非真实账户收益/不是任何真实账户…」；「样本」提示包含「20 日累计样本不足」「13/20」；页脚来源列表 5 项均带「截至 2026-12-15」或「截至 2026-09-30」；「以数据源为准」；前十大「仅披露…下界/非全持仓」与「季报」；「用户自设规则」；托底日说明含「不代表任何机构…观察标签」；全文「汇金」「国家队」0 次；无「当前持仓/实时持仓/国家队持仓」。
- 纪律区末尾明确「状态为『触及复核线』或『超出容忍带』只表示你设定的条件成立，不代表任何操作指令，也不构成投资建议」「本页未接入个人成本价与实际持仓市值…」。
- 文案扫描：严格禁用词（建议买入/建议卖出/买入建议/卖出建议/建议加仓/建议减仓/加仓/减仓/推荐买入/推荐/目标价/仓位建议/抄底/逃顶/必涨/稳赚/调仓/止损/应买入/应卖出）在渲染文本与 HTML 中 0 命中；裸词「买入/卖出」仅 1 处上下文「不是用户真实账户的买入持有路径」（代理假设的否定句，规格原文），无「卖出」，不构成建议。
- **异常显示确认（F2 证据）**：页面文本命中 `4122829.66`（`bogus588000=true`），截图中「基金前十大重仓股重叠」表 588000 行显示 `4122829.66%`。
- 主题切换：点击 `#themeToggle` 序列为 跟随系统(light, rgb(238,240,243)) → 浅色(light) → 深色(dark, rgb(13,16,20)) → 跟随系统，localStorage `ntd-theme` 同步写入 light/dark/auto，深浅背景色明显不同；通过 localStorage 设为 light/dark 后刷新，`data-theme` 与背景色正确。
- 宽度矩阵：1440×900、820×1000、390×844 × 浅色/深色共 6 组，`documentElement.scrollWidth == body.scrollWidth == innerWidth`（1440/820/390），越界元素扫描 0；每个真实加载的 console error/pageerror 为 0（`console.ready=[]`）。移动端截图 `ready-390-light.png`/`ready-390-dark.png` 显示单列卡片，表格在自身横向滚动容器内。
- 截图：`shots/ready-1440-light.png`、`ready-1440-dark.png`、`ready-820-light.png`、`ready-820-dark.png`、`ready-390-light.png`、`ready-390-dark.png`。

### 6.2 空配置（真实接口，18965）
- 徽标「空配置」，引导卡可见：三步（复制示例配置 PowerShell 命令 / 编辑 code/weight/policy / 运行 `python -m ingest.longterm_refresh` 或点刷新），提示「未找到 config/funds.json…」；展开示例 JSON 长度 470 字；指标区块不渲染；严格禁用词 0；1440 与 390 无横向溢出；console/pageerror 0。截图 `empty-1440-light.png`、`empty-390-light.png`。

### 6.3 外部源失败/估值缺失态（真实响应体 mock，18962 拦截 `/api/longterm/overview`）
- 部分缺失（`overview-partial-cache.json`：国债缺失 + 399006 蛋卷缺失）→ 仍「数据就绪」，创业指卡显示「暂无估值」、样本不足提示保留、其余卡片正常；无横向溢出；严格禁用词 0；console/pageerror 0。截图 `mock-partial-1440-light.png`。
- 缓存缺失（`overview-no-cache.json`）→「数据就绪」；估值区显示「暂无估值」、重叠区显示「暂无成分披露」「暂无基金持仓披露」、样本不足提示保留，暴露/风险/资金面照常；无溢出；禁用词 0；console/pageerror 0。截图 `mock-nocache-1440-light.png`。
- 后端 500（`{"detail":"模拟后端故障"}`）→ 徽标「加载失败」，错误条显示「模拟后端故障」与重试按钮，不渲染指标区；JS 错误 0（仅浏览器自动记录一条 `Failed to load resource: … 500` 网络日志，属 mock 500 的预期现象，不计为应用缺陷）。截图 `mock-error500-1440-light.png`。
- 场外配置实际页面（18963）：6 只场外基金全部「不纳入统计」，估值「暂无估值数据」，资金面「已有 0/20 个相邻单日区间」；console/pageerror 0；无溢出。截图 `otc-excluded-1440-light.png`（F1 证据）。

### 6.4 汇总
- `browser-results.json`：39 项检查，38 通过；唯一未通过项为上述 mock 500 的浏览器网络日志（预期）。真实状态（首页、说明页、就绪、空配置、场外配置、partial、no-cache）console errors 与 pageerror 全部为 0。

---

## 7. 文案、合规与规范审计（验收项 5、6）

- 前端中文注释：对快照 `web/` 下全部 HTML/CSS/JS（不含 `vendor` 第三方）扫描：`longterm.js` 13 条注释、`app.js` 2 条，`longterm.html`/`longterm.css`/`index.html`/`glossary.html`/`styles.css` 0 条；**中文注释 0**（`longterm.js` 为英文注释）。
- 后端注释：`server/longterm.py` 103 条注释中 74 条含中文、53 个 docstring **全部含中文、0 个 ASCII-only**；ASCII-only 注释 28 条全部为 `# -----` 分隔线。`ingest/longterm_refresh.py`（19 注释/15 docstring，ASCII 非分隔 0）、`ingest/longterm_sources.py`（18/20，ASCII 非分隔 10 条全为分隔线）、`scripts/test_longterm.py`（44/21，ASCII 非分隔 4 条全为分隔线）、`scripts/smoke_api.py`（1/2 全中文）。`server/app.py` 新增 4 行中 2 行中文注释；`scripts/smoke_api.py` 新增 15 行含 5 行中文说明；`.gitignore` 新增中文注释。
- 版本查询串：`web/index.html` 4 处、`web/glossary.html` 1 处、`web/longterm.html` 5 处（含 2 处 `?v=0.3.0#longterm` 锚点）全部为 `0.3.0`；`web/` 下 `0.2.x`/`v=0.1` 引用 0 命中。快照与实时仓库 grep 结果一致。
- 禁用词：长期台页面/空态/说明页章节/API `discipline[].message`（accept 7 份响应共 54 条）严格禁用词 0 命中。文档命中均为合规声明/否定句：README 5 条（4 条为「不输出买入/卖出/加仓/减仓建议、目标价或仓位建议」等否定句，1 条为已有自选池「推荐默认名单」旧文案，与长期台无关）；API_CONTRACT 17 条均为 §13 的禁用词清单本身与「不做买入推荐」声明；CHANGELOG 0.3.0 段 0 命中（全文 1 条「推荐默认名单」在 0.2.x 旧条目）。
- 文档与实现一致性：
  - `README.md`：项目简介与功能第 9 项介绍长期台、配置节说明 schema 与校验、刷新命令 `python -m ingest.longterm_refresh`、`HTTPS_PROXY/HTTP_PROXY` 说明（未硬编码代理）、数据源域名、已知问题（样本短、估值缺失、季报滞后、代理非账户、公开源限流）、合规声明与固定免责声明、目录结构包含 `config/funds.example.json`、`ingest/longterm_refresh.py`、`server/longterm.py`、`web/longterm.*`；与实测行为一致。
  - `docs/API_CONTRACT.md`：§13（第 307 行起）含 13.1 通用约定、13.2 overview（含别名 `/api/longterm`）、13.3 refresh、13.4 status、13.5 缓存文件、13.6 配置与错误码、13.7 合规约束；路由、状态码、响应字段与实测一致（本轮实测覆盖 overview/刷新/状态/降级/422/404）。
  - `web/glossary.html`：导航含 `#longterm`，章节 `id="longterm"` 存在，术语内容与实现口径一致，已由浏览器校验。
  - `CHANGELOG.md`：`## [0.3.0] - 2026-12-16` 位于最上方、历史 `0.2.2` 条目保留；但 0.3.0 仅后端条目，缺前端与说明页条目（F3）；`docs/DATA_SOURCE.md`、`docs/ALGORITHM.md` 未补长期台章节（F3）。
- 依赖与部署：`requirements.txt` 未变（仅 `fastapi==0.108.0`、`uvicorn==0.34.2`）；新后端模块的非标准库导入仅 `fastapi` 及项目内 `server`/`ingest`（其余为 stdlib：urllib、concurrent.futures、sqlite3、threading、hashlib 等）；无外部 SDK、无 token/密钥/密码硬编码（扫描 0 命中）；代理仅读环境变量；`deploy/Dockerfile` 未改（已 `COPY ingest`、`COPY server`、`COPY web` 等），`deploy/docker-compose.yml` 已有 `../data:/app/data` 与 `../config:/app/config` 挂载，长期台仅写 `data/longterm_market.json` 等运行期文件，部署无新增依赖或挂载需求。
- git：`git log -1` 仍为 `94e0460 fix: 前端静态资源增加版本查询串…`，验收期间无新提交；工作区改动全部来自 t1~t3（及验收期间其他成员的修复改动），未出现运行期文件。本轮验收新增文件仅为 `docs/VERIFICATION_LONGTERM.md` 与 `.playwright/longterm-verify/**`（`.playwright/` 已 gitignore）。

---

## 8. 已运行命令与产物摘要

| 命令（均在隔离副本或只读方式下） | 结果 |
| --- | --- |
| `python -m ingest.longterm_refresh`（示例 6 只，隔离副本 app，代理环境变量） | 退出码 0，43.0s；日志 `refresh-cli.log`；缓存副本 `cache-example.json` |
| `python scripts/test_longterm.py`（隔离副本 app） | 退出码 0，13 组全部 PASS；`own-tests.log`（实现自带测试通过，但未覆盖 F2 的真实 7 列响应） |
| `python independent_calc.py`（真实库只读 + 缓存 + API 响应） | 125 项，124 PASS / 1 FAIL（F2 数据合理性）；`independent-results.json`、`independent-calc.log` |
| `python live_crosscheck.py`（实时外网源） | 24 PASS / 0 FAIL；`live-crosscheck-results.json`、`live-crosscheck.log`、`raw/live/*` |
| `python boundary_tests.py`（隔离副本 app2，FastAPI TestClient） | 101 PASS / 0 FAIL；`boundary-results.json`、`boundary.log`、`overview-override.json`、`overview-no-cache.json`、`overview-partial-cache.json` |
| `python variants_api.py` + `python independent_variants.py` | 56 PASS / 0 FAIL；`variants-results.json`、`independent-variants.log`、`overview-equalweight.json`、`overview-override.json` |
| `python scripts/smoke_api.py --base http://127.0.0.1:18961` | 退出码 0，全部 200；`smoke-real.log` |
| 直接 GET 24 个路径（真实仓库只读服务） | 除故意未知路由 404 外全部 200；`endpoint-check-real.json` |
| `python refresh_api_test.py`（隔离副本 app4 的 18964 服务，真实外网刷新） | 首次 started=true、并发 started=false、约 61.2s 后 ok=true，overview ready；`refresh-server-test.json`、`refresh-api.log` |
| `python -m ingest.longterm_refresh`（场外配置 app3） | 退出码 0，11.1s，元数据 6/6；`refresh-otc-cli.log`、`overview-otc.json`；扩展场外/未知代码 8 只 `refresh-otc-extended-cli.log`、`overview-otc-extended.json` |
| `node browser_verify.js` | 39 项，38 PASS（1 项为预期 mock 500 网络日志）；`browser-results.json`、`browser.log`、`shots/*.png`、`browser-ready-innertext.txt` |
| `python static_audit.py` | 前端中文注释 0、禁用词（页面/说明/消息）0、后端注释中文、版本 0.3.0、无硬编码密钥；`static-audit.json`、`static-audit.log` |
| `python audit_jjcc.py`、`python probe_fetch.py 588000 …`、`python fetch_raw.py 588000 510300` | 复现 F2：2025 七列表格 index 6 为持仓市值；实时抓取字段核对；`raw/jjcc_*.txt` |

**截图清单（`.playwright/longterm-verify/shots/`）**：`home-1440-light.png`、`home-watchlist-1440-light.png`、`glossary-longterm-1440-light.png`、`ready-1440-light.png`、`ready-1440-dark.png`、`ready-820-light.png`、`ready-820-dark.png`、`ready-390-light.png`、`ready-390-dark.png`、`empty-1440-light.png`、`empty-390-light.png`、`mock-partial-1440-light.png`、`mock-nocache-1440-light.png`、`mock-error500-1440-light.png`、`otc-excluded-1440-light.png`。

---

## 9. 复验建议（给后续修复任务）

1. 修复 F1 后，用真实场外代码（至少包含 `110020`、`000961`、`001548`、`110003`、`000478`、`163407`，并混入 `510300` 场内对照）在隔离副本做真实刷新并复验暴露/风格/重复/估值/回撤/纪律聚合，以及 `flows.etf_proxy` 的覆盖、去重、样本不足、托底/广度/连续/by_index 与 direct 口径的透明降级（captain 已规划的 t7 范围）；页面需明确标注代理不等于场外真实申赎。
2. 修复 F2 后，至少重跑：`audit_jjcc.py` 对 2025 七列原文应解析为 10.42/9.54/8.90…（合计 54.23%，2025-12-31），2026 九列原文仍为 9.61/7.77/7.56…（合计 58.92%，2026-09-30）；连续多次真实刷新 `588000` 不再出现 `top10_weight_pct > 100`；并检查 `fetch_fund_holdings` 当年响应为空时的回退策略（正确解析上一年表头或拒绝写入并在 `errors[]` 记录）。
3. 低优先级 F3/F4 建议同批处理：补 CHANGELOG 0.3.0 前端/说明页条目与长期台文档章节；统一未知代码状态；修正不支持文案与零覆盖样本区间计数。
4. 修复后复验仍应使用隔离副本与只读连接，并重复本报告 §5.1 的 db/wal/shm 哈希对照。

---

# 10. 最终整体复验（t7，2026-12-16 12:43–12:53）

- 复验任务：t7 复验（场外相关基金支持、主动基金参考指数代理边界、`flows.etf_proxy`、F2 回归、页面/文档回归、只读与回归）。
- 复验对象快照：修复后的真实工作区 `D:\Tools\deepseek-harness\etf-dashboard` 在 **2026-12-16 12:43 左右**的完整副本，复制到 `D:\Tools\deepseek-harness\.tmp\lt-verify2\app` 后隔离运行（git HEAD 仍 `94e0460` + t1–t6/t8/t9 未提交改动）。关键文件指纹：`server/longterm.py` 129,293 字节 sha256 `FC20E307AF477648…`、`ingest/longterm_sources.py` 24,633 字节 `91FE603C7D41061F…`、`ingest/longterm_refresh.py` 22,990 字节 `CA1277A2DDBBE7A0…`、`web/longterm.js` 138,481 字节 `B93768C87D033F9E…`、`web/longterm.css` 47,025 字节 `190B1623F34C540D…`、`web/longterm.html` 13,773 字节 `F6A8C935628F7AD8…`、`web/glossary.html` 68,594 字节 `A22F24ED6CE04CB3…`、`CHANGELOG.md` 33,060 字节 `AC72ACA095BBD691…`。
- 最终结论：**PASS（通过，无阻断项）**。t4 的 F1、F2 阻断与 F3、F4 低优先级偏差全部关闭；t7 各项验收全部通过；另记录 3 条不影响放行的低优先级观察（§10.9）。
- 本阶段全部测试仍在隔离副本/只读连接中完成；产出目录 `.playwright/longterm-verify/t7/`（脚本、原始响应、日志、结果 JSON、截图 `shots/` 共 10 张）。真实仓库未创建 `config/funds.json` 与任何 `data/longterm_*` 运行期文件，未执行 git 提交，所有临时服务（18661/18662/18663/18664/18665/18669）已停止。

## 10.1 F1 关闭：真实场外基金解析、暴露、估值、回撤、纪律与资金面（真实刷新）

测试配置即新 `config/funds.example.json`：110020 25、000961 15、163407 10、510300 5、001548 15、110003 10、000478 20（权重和 100）；policy targets 000300:45 / 000016:25 / 000905:30，deviation_pp 5，drawdown_review_pct 15。隔离副本执行 `python -m ingest.longterm_refresh`（真实外网，2026-12-16 12:43:38 开始，32.7s，退出码 0）：**基金元数据 7/7；估值 3/3；成分权重 3/3；基金重仓 7/7；国债 19 页；errors=[]**（`t7/refresh-example-otc.log`、`t7/cache-example-otc.json`）。

| 代码 | 实测名称 / 类型 | 跟踪指数（来源） | mapping_mode / status | 权重 | 单基金 warnings |
| --- | --- | --- | --- | --- | --- |
| 110020 | 易方达沪深300ETF联接A / 指数型-股票 | 沪深300 000300（auto） | tracked_index / ok / supported | 25.0% | INDEX_FUND_PROXY_CALIBER(info) |
| 000961 | 天弘沪深300ETF联接A / 指数型-股票 | 沪深300 000300（auto） | tracked_index / ok / supported | 15.0% | INDEX_FUND_PROXY_CALIBER(info) |
| 163407 | 兴全沪深300指数(LOF)A / 指数型-股票 | 沪深300 000300（auto） | tracked_index / ok / supported | 10.0% | INDEX_FUND_PROXY_CALIBER(info) |
| 510300 | 沪深300ETF华泰柏瑞 / 指数型-股票 | 沪深300 000300（auto） | tracked_index / ok / supported | 5.0% | 无（场内 ETF 对照） |
| 001548 | 天弘上证50ETF联接A / 指数型-股票 | 上证50 000016（auto） | tracked_index / ok / supported | 15.0% | INDEX_FUND_PROXY_CALIBER(info) |
| 110003 | 易方达上证50增强A / 指数型-股票 | 上证50 000016（auto） | tracked_index / ok / supported | 10.0% | INDEX_FUND_PROXY_CALIBER(info) |
| 000478 | 建信中证500指数增强A / 指数型-股票 | 中证500 000905（auto） | tracked_index / ok / supported | 20.0% | INDEX_FUND_PROXY_CALIBER(info) |

- **无任何 unsupported / degraded**；6 只场外基金全部计入聚合，仅附中性代理口径说明「按跟踪指数代理，非真实持仓穿透，也不代表基金净值」。
- 暴露/风格/重复/集中度（API 与独立手算一致）：沪深300 55.0%（4 只：110020 25、000961 15、163407 10、510300 5，重复）、上证50 25.0%（2 只：001548 15、110003 10，重复）、中证500 20.0%（1 只）；resolved 100 / unresolved 0；风格 大盘 80 / 中小盘 20 / 成长 0 / 未分类 0（和 100）；重复暴露 80%；HHI 0.405、有效指数 2.47、Top1 55、Top3 100（沪深300/上证50/中证500）、基金 HHI 0.17、coverage 100、status ok。
- 目标偏离（阈值 5pp）：000300 实际 55 vs 目标 45 → **+10.0pp triggered**；000016 25 vs 25 → **0.0 ok**；000905 20 vs 30 → **-10.0pp triggered**。回撤复核（15%）：7 只基金 + 组合代理共 8 条——000300 系 4 只（-21.11%）triggered、000016 系 2 只（-12.06%）ok、000905（-27.40%）triggered、组合代理（-18.87%）triggered。纪律合计 11 条，8 条 triggered / 3 条 ok。
- 估值（3 个持有指数全部 ok，缺失 []）：沪深300 PE 13.16（分位 50.3%，n=2569）、PB 1.367（29.0%，n=517）、股息率 2.96%、ROE 10.37%、EY 7.60%、ERP 6.10pp（84.4%）；上证50 PE 11.90（85.4%，n=2569）、PB 1.2798（67.7%，n=517）、股息率 3.55%、ROE 10.82%、EY 8.40%、ERP 6.90pp（57.2%）；中证500 PE 21.52（56.3%）、PB 1.9203（50.7%）、股息率 1.81%、ROE 7.36%、EY 4.65%、ERP 3.15pp（84.2%）；10Y 均 1.501%（2026-12-15）。
- 回撤/风险（独立手算与 API 全部 ±0.01 一致）：沪深300 距 1 年高点 -21.11%（2026-06-22）、全样本最大回撤 -22.95%（→2026-11-25）、MA200 偏离 -12.13%、20/60/250 日波动 18.43/16.41/18.00；上证50 -12.06%（2026-01-06）、最大回撤 -13.74%（→2026-10-22）、MA200 偏离 -3.92%、波动 12.65/11.15/15.25；中证500 -27.40%、最大回撤 -35.08%、MA200 偏离 -15.22%、波动 40.84/33.67/29.28。组合指数代理（权重 55/25/20，775 个交易日）：末值 1112.12、区间收益 11.21%、距 1 年高点 -18.87%、全样本最大回撤 -21.86%、MA200 偏离 -10.60%、250 日波动 18.55%，775 个水平点逐点差 ≤0.011（结果 `t7/overview-example-otc.json`、`t7/independent-otc-results.json`：**91 项独立核对全部通过**）。
- 外部源实时交叉核对（`t7/live_crosscheck_otc.py`，17 项全部 PASS）：实时 F10 对 7 只基金的名称/类型/跟踪标的原文与缓存一致；中证 `indexValuation` 20261215 上证50 peg 11.90/pb 1.20/dp 3.52；中证 `indexCsiDsPe?indexCode=000016` 3839 点、末点 2026-12-15/11.90、10 年窗口 2569 点、分位 85.4%；蛋卷当前 000016 pe 11.8308/pb 1.2798/yeild 0.0355/roe 0.1082、PB/PE 周频历史 517 点逐点与缓存一致、PB 分位 67.7%；国债 19 页 6232 点逐点一致；实时源独立计算 000016 ERP 6.90pp/分位 57.2%（n=2569）；实时中证 `top10new/000016` updateDate 2026-12-15、top10Sum 47.69 与 10 只成分逐项一致（`t7/live-crosscheck-otc.log`、`t7/raw/live/`）。
- 重叠：指数前十大覆盖 000300/000016/000905（status ok，无未覆盖；3 对：000300–000016 公共 7 只/加权下界 15.01%，其余两对 0）；基金前十大 7 只全部 2026-09-30、invalid/uncovered 为空、共 21 对公共股票数与加权下界与缓存明细独立 min-sum 重算一致（例如 110020–000961 9 只 0.16%、510300–110020 8 只 0.11%、163407–510300 2 只 5.23%；全量 21 对逐项通过）。

## 10.2 `flows.etf_proxy`（场内 ETF 指数代理口径）独立复算

- 跟踪指数/代理 ETF 独立选样（按 `etf_basic.index_name → meta.index_map`，core 优先）：000300 → core 4 只 `[159919, 510300, 510310, 510330]`；000016 → core 1 只 `[510050]`；000905 → core 3 只 `[159922, 510500, 512500]`；跨指数并集 **8 只** `[159919, 159922, 510050, 510300, 510310, 510330, 510500, 512500]`（去重、每只一次，未混入 A500 159338；与 API `etf_codes/etf_count=8` 及 `indices[].pool="core"` 完全一致）。
- API 字段：`scope="tracked_index_etf_proxy"`、`label="场内 ETF 指数代理口径"`、`notice` 原文含「仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认」、`basis` 说明 core 优先/每只只计一次、`valuation_label` 为收盘价近似；`status="ok"`、`as_of=2026-12-15`、`etf_count=8`。
- 逐项独立复算与 API 全部一致（容差 ±0.005 亿元 / ±0.011 百分点）：
  - 13 个单日有效样本（11-27 ~ 12-15），全部 `status=ok、complete=true、trusted=true、covered 8/8`；数值如 11-27 +32.23、11-30 +192.65、12-01 -143.89、12-07 +173.74、12-15 -15.54（`trust sh/sz=ok`，latest_pair 12-14/12-15）。
  - 跨期 2 条：11-16→11-20 +699.97、11-20→11-26 +1097.36（span=4，仅作跨期差额，不参与单日/累计/托底）。
  - 5 日累计 **+36.05 亿元**（2026-12-09~12-15，covered_days 5）；20 日 `insufficient_history`、`net_flow_yi=null`、covered_days 13、observed_total_days 13、required 20（未用已有天数冒充）。
  - 连续净申购：最新日 2026-12-15 为 -15.54 ≤0 → `days=0、from_date=null、to_date=2026-12-15、status=ok`（独立复算一致）。
  - 广度：代理 ETF 3/8 = **37.5%**（`basis="proxy_etfs"`），指数层面 1/3；与独立计数一致。
  - 托底日（阈值 100 亿，来源 `quant/config.json:topup_threshold`）：2 日 **11-30 +192.65、12-07 +173.74**；`note` 明示为代理 ETF 合计的观察标签、不代表机构行为确认，也不代表场外基金真实申赎。
  - 按指数（最新单日 / 5 日 / 20 日）：沪深300 +1.39 / -1.94 / null(insufficient)；上证50 -1.95 / -5.98 / null；中证500 -14.98 / +43.97 / null；各指数只依赖自身代理 ETF，全部 `coverage_status=ok、status=ok`。
  - 覆盖：tracked_indices 3、indices_ok 3、partial/unavailable 0、proxy_etfs 8、with_share_series/history/latest_interval 8、missing/insufficient []；样本 16 快照日/13 有效单日、short_sample true；`etf_proxy.warnings` = `ETF_PROXY_CALIBER(info)`、`ETF_PROXY_SAMPLE_SHORT(info)`，无 coverage partial/stale/unavailable。
- 直接口径 `flows`（`scope="configured_funds"`）透明降级、未被代理覆盖：`coverage={configured:7, with_share_series:1, with_latest_interval:1, missing:[110020,000961,163407,001548,110003,000478]}`；13 个单日 `net_flow_yi=null、status=partial、covered 1/7、complete=false`；5 日与 20 日累计均 `insufficient_history`/null/covered_days 0；连续净申购 `unavailable`/null；广度 `unavailable`/null；托底 `sample_count=0、days=[]`；按指数 3 行全部 `unavailable` 且数值 null；跨期 2 条均 `net_flow_yi=null、complete=false、status=partial`（未把 510300 的单只部分当作合计）。风格相对强弱（价格口径）：基准 000001 5/20/60 日 -0.33/+1.20/-6.63；大盘（000300,000016 等权）-1.03/+0.36/-6.91，相对 -0.70/-0.84/-0.27；中小盘（000905）+0.51/+4.36/-13.40，相对 +0.84/+3.16/-6.76；成长（无持有指数）null + status empty；20 日排名 中小盘 1、大盘 2；与独立计算一致。
- 结论：t8 场外+ETF 代理口径正确、去重、不重不漏、不把代理写成真实申赎；direct 字段透明降级。

## 10.3 主动基金边界（110022）：未配置 vs 手动参考指数代理

- 真实刷新配置 A（`t7/config-unsupported-110022.json`，隔离 app4）：示例 7 只 + 110022 10%（不填 index/index_code）；退款 `t7/refresh-app4.log`：元数据 8/8、估值 3/3、成分 3/3、基金重仓 8/8、国债 19 页、失败 1 项（`index_resolve/110022`，符合其无跟踪标的预期）；缓存 `110022 = 易方达消费行业股票A / 股票型 / tracked=None / index_code=None / holdings 2026-09-30 72.45%`。
  - 实测 API/页面：110022 `supported=false、status=unsupported、mapping_mode=null、index_code=null、warnings=[FUND_TYPE_UNSUPPORTED]`；其余 7 只全部 `ok/tracked_index`，聚合不受影响（000300 50、000016 25、000905 15；resolved 90 / unresolved 10；by_style 大盘75/中小盘15/成长0/未分类10，和 100；concentration partial、coverage 90、HHI 0.4136、Neff 2.42）；110022 不出现在估值/风险/纪律/`fund_top10`（7 只/21 对），其权重未识别；`etf_proxy` 仍按剩余 7 只的跟踪指数 000300/000016/000905 给出 8 只代理 ETF、5 日 +36.05（weight_pct 展示为 50/25/15，仅展示）。页面 `t7/shots/unsupported-1440-light.png`：110022 行「不纳入统计 / 股票型 / 未识别 / 不参与聚合」，并有「可填写 index / index_code 作为参考指数代理」提示；其余场外基金正常。
- 真实刷新配置 B（`t7/config-manual-proxy.json`，隔离 app3，`110022` 10% + `index_code:"000300"`）：刷新退出码 0、8/8 元数据/估值 3/3/成分 3/3/重仓 8/8/国债 19 页、errors=[]；缓存 `110022 index_code=000300`、`holdings 2026-09-30 72.45%`、`tracked_index_raw=None`。
  - 实测 API：110022 `supported=true、status=ok、mapping_mode="manual_proxy"、index=沪深300、index_code=000300、index_source="config"、style=大盘、warnings=[REFERENCE_INDEX_PROXY(warn)]`；权重 10% 计入 000300 → 暴露 000300 60%（5 只：4 只 tracked + 1 只参考指数代理）、000016 25%（2 只）、000905 15%（1 只）；duplicate 85%；HHI 0.445、Neff 2.25、Top3 100、fund_hhi 0.14；resolved 100/unresolved 0；风格 大盘85/中小盘15/成长0/未分类0。
  - 估值/风险/纪律按代理指数生效：估值三行 000300/000016/000905 全 ok；组合代理权重 000300 60 / 000016 25 / 000905 15、末值 1107.21、最大回撤/回撤代理 -18.63%；偏离：000300 +10.00pp（60 vs 50）triggered、000016 0.00 ok、000905 -10.00pp（15 vs 25）triggered；回撤复核共 12 条 = 3 偏离 + 9 回撤（含 110022 一条 `drawdown_review`，fund_code=110022、index_code=000300、drawdown -21.11%、triggered）；110022 实际季报重仓 72.45% 进入 `fund_top10`（8 只/28 对），`index_top10` 仍为 3 个指数成分口径（000300/000016/000905）。
  - 边界：仅填 `index:"沪深300"`（无 index_code）同样解析为 000300、manual_proxy、index_source=config、REFERENCE_INDEX_PROXY、resolved 100；手动 `index_code:"999999"`（不在已支持映射）→ 110022 仍 `unsupported、mapping_mode=null`、warnings 含 `PROXY_INDEX_UNSUPPORTED(warn)` + `FUND_TYPE_UNSUPPORTED`、不进暴露（resolved 90/unresolved 10）、不产生 999999 估值；仅填未知 `index:"不存在的参考指数"` → 422 中文校验错误；边界 API 检查 app7（F4，5 项）与 app8（手动代理边界，10 项）共 15 项全部通过。
  - 页面（`http://127.0.0.1:18662` 真实接口，截图 `manual-proxy-1440-light.png`、`manual-proxy-390-light.png`）：110022 行显示「参考指数代理」徽标、沪深300 000300、指数来源：手动配置、10.0%；全页「参考指数代理/按参考指数代理」出现 27 处（配置表、暴露/重复、回撤/代理、纪律等），含「非真实持仓穿透 / 不代表基金真实持仓穿透或净值」说明与 `REFERENCE_INDEX_PROXY` 告警文案；未出现将 110022 包装成真实持仓穿透的肯定表述；数值 60.0%、85.0%、0.445、2.25、72.45%、1107.21、-18.63%、13.16/11.9/21.52 均渲染；严格禁用词 0；console/pageerror 0；1440 与 390 无横向溢出。

## 10.4 F2 回归（588000 重仓解析、值域校验、坏缓存防护、错误上报、摘要计数）

- 真实刷新（隔离 app2，配置 `588000 30 + 510300 30 + 110020 40`，`t7/config-f2-588000.json`，真实外网 12:46:52，6.0s）：**errors=[]；基金元数据 3/3；估值 2/2；成分权重 2/2；基金重仓 3/3；国债 19 页**；缓存 `588000 = 2026-09-30 / top10 58.92% / 10 只`，前三 `688256 寒武纪 9.61%、688012 中微公司 7.77%、688008 澜起科技 7.56%`，`carried_from` 不存在；`510300 22.51%`、`110020 0.18%`。`GET /api/longterm/overview`（`t7/overview-f2-588000.json`）：588000 条目 `report_date=2026-09-30、top10_weight_pct=58.92`，全部基金重仓权重均在 `(0,100]`，`invalid_fund_codes=[]、invalid_holdings=[]、uncovered_fund_codes=[]`；响应文本不含 `4122829.66`/`792367.85`；`fund_top10` 3 只/3 对。真实页面（18665，`t7/shots/f2-588000-1440-light.png`）显示「588000（前十大占净值 58.92%）」「报告期 2026-09-30」，无 4122829/792367 或任何 >100% 的权重字符串；console/pageerror 0。
- 解析器真实原文（`t7/f2_regression.py` 对 t4 抓取的 2026 九列与 2025 七列原文调用新版 `parse_jjcc`）：2026-09-30 → 58.92%，寒武纪 9.61/中微 7.77/澜起 7.56；2025-12-31 → **54.23%**，中芯国际 10.42/寒武纪 9.54/海光信息 8.90（不再出现市值巨值）。18 类畸形/值域用例全部按预期：缺「占净值比例」表头、缺 `thead`、权重 161%/-9.61%/非数字、标题季度与截止日不一致、数据行缺单元格 → 抛 `HoldingsParseError`；空文本/无数据块 → 返回 None（允许回退）；`validate_fund_holdings` 拒绝 top10>100（含 4122829.66、101）、个股权重 792367.85/0、合计与个股不一致、报告期非法、股票代码重复/非法、空 stocks、非数值等全部用例。
- 读取侧旧缓存防护（在隔离 app6 注入坏 `fund_holdings["588000"]=2025-12-31/4122829.66/792367.85`）：`GET /api/longterm/overview` 200 ready；`fund_top10.funds` 只剩 510300、110020（2 只/1 对，status partial），`invalid_fund_codes=["588000"]`、`invalid_holdings=[{fund_code:"588000", reason:"688981 占净值比例超出 (0, 100]：792367.85"}]`、`uncovered_fund_codes` 含 588000，并出现 `FUND_HOLDINGS_INVALID(warn)`；结构化 `funds/pairs` 中不含任何异常数值，`pairs` 不含 588000。坏值仅作为 `invalid_holdings[].reason` 诊断文本被引用（见 §10.9 观察 O2），不作为权重展示/计算。
- 刷新侧防护（隔离 app6，mock 各源返回以模拟失败/异常，不联网）：
  - 588000 抓取抛 `SourceError("simulated network failure")`、510300 返回异常载荷 `top10=9999.0`、110020 正常：摘要 **「基金重仓 1/3；失败 2 项」**；588000 沿用旧有效缓存（2026-09-30/58.92，`carried_from=2026-09-30`）；510300 的 9999 结果被值域校验拒绝，沿用旧有效缓存（22.51，`carried_from=2026-09-30`）；110020 新有效结果写入且无 `carried_from`；`errors[eastmoney_f10_jjcc]` 分别记录 588000 网络失败+沿用旧缓存、510300「解析结果值域校验失败：300308 占净值比例超出 (0, 100]：9999.0；沿用旧缓存（报告期 2026-09-30）」；新缓存 `fund_holdings` 内无 9999/4122829。
  - 旧缓存本身是坏值（588000=2025-12-31/4122829.66/792367.85），本次 588000 源返回 None、其余正常：摘要 **「基金重仓 2/3；失败 1 项」**；新缓存 `fund_holdings` 只含 510300、110020（588000 被丢弃，不沿用、不计成功）；errors 记录「未解析到季报前十大重仓…；旧缓存同样无效已丢弃（688981 占净值比例超出 (0, 100]：792367.85）」；新缓存 `fund_holdings` 内无 4122829/792367。
  - `t7/f2_regression.py` 共 **36 项全部通过**（日志 `t7/f2-regression.log`、`t7/f2-regression-results.json`）。

## 10.5 F3 文档与 F4 未知代码状态关闭

- F3：`docs/DATA_SOURCE.md` 新增「长期持有参考台（0.3.0 新增）数据源」（第 60 行起，含场内 ETF 代理选样/场外覆盖限制/代理局限）；`docs/ALGORITHM.md` 新增「9. 长期持有参考台指标口径」（第 295 行起，含基金解析、`manual_proxy`、直接口径 vs `etf_proxy`、F10 重仓解析）；`docs/API_CONTRACT.md` §13 已含 `mapping_mode`、场外/主动代理规则、`etf_proxy` 字段与警告、`invalid_fund_codes/invalid_holdings`、F4 未知代码规则；`README.md` 功能第 9 项与配置/已知问题已同步场外与代理口径；`CHANGELOG.md` 0.3.0「新增」已包含前端页面/入口/说明页条目（第 22–26 行）、t5 场外支持、t8 `etf_proxy`、t9 文档补齐条目；`web/glossary.html` `#longterm` 章节已扩至 5,467 字，含 场外 / ETF 联接 / 参考指数代理 / manual_proxy / 场内 ETF 指数代理口径 / 非真实申赎免责 等术语。文档关键词覆盖检查 5 个文档全部 `missing=[]`（`t7/static-audit-t7.log`）。
- F4 真实刷新（隔离 app7，配置 `110020 30 + 510300 30 + 999999 20 + 000198 20`，`t7/config-f4-unknown.json`，真实外网 19.5s，退出码 0）：刷新元数据 3/4（999999 未写入缓存，errors 记 `eastmoney_f10_jbgk/999999 F10 基本概况未解析到有效基金简称…`），持仓 2/4。API（`t7/boundary-app7.log`，5 项全部通过）：
  - `999999`：`name="999999"、name_source=code_fallback、type="unknown"、status="degraded"、supported=true、mapping_mode=null、index_code=null、index_source=unresolved`，warnings = `METADATA_MISSING(warn)` + `INDEX_UNRESOLVED(warn)`（无 `FUND_TYPE_UNSUPPORTED`）；权重 20% 进未识别，不参与估值/风险/聚合，不伪造数据。
  - `000198`（天弘余额宝货币，真名、货币型-普通货币）：`status="unsupported"、supported=false、mapping_mode=null`，仅 `FUND_TYPE_UNSUPPORTED`；不进聚合。
  - 其余 2 只仍 ok；暴露仅 000300 60%、resolved 60/unresolved 40（和 100）、by_style 未分类 40、concentration partial；估值/风险仅 000300 一行；基金重仓仅 110020、510300。
- 前端/后端注释与静态规范（`t7/static-audit-t7.log`）：`web/` 全部 HTML/CSS/JS 中文注释 0（`longterm.js` 13 条注释均非中文）；版本串全部 `0.3.0`（`index.html`、`glossary.html`、`longterm.html`），旧 `0.2.x` 引用 0；`web/longterm.*` 与 `glossary#longterm` 严格禁用词 0；全部 92 条 API `discipline[].message` 禁用词 0；后端新增/修改文件注释与 docstring 均含中文（非中文非分隔注释 0，非中文 docstring 0）；无硬编码密钥/token/密码赋值；依赖未变、部署挂载未变（沿用 t4 结论，diff 中无新增依赖/部署改动）。

## 10.6 浏览器实测（真实页面，`t7/browser_t7.js`：40 项全部通过）

| 场景/URL | 结果与证据 |
| --- | --- |
| 场外示例 `/static/longterm.html?v=0.3.0`（18661，真实接口） | 「数据就绪」；五大区块可见有内容（持仓 3116px、估值 885、回撤 1217、资金面 2927、纪律 938）；7 只基金全部显示；27 项关键数字探针全部命中（55.0%/25.0%/20.0%/80.0%/0.405/2.47/13.16/11.9/21.52/84.4%/57.2%/84.2%/-21.11%/-12.06%/-27.40%/1112.12/-18.87%/36.05/37.5%/192.65/173.74/1.39/-1.94/-14.98/43.97/699.97/1097.36 等）；阶段资金面以「场内 ETF 指数代理口径」为主区块，显著展示 label/notice/basis 与「不代表你持有的场外基金真实申赎、不是你的账户收益或交易确认」，直接口径以「1/7 覆盖、缺 6 只场外」次级提示；「按跟踪指数」徽标 19 处；无「仅支持场内 ETF / 联接被排除 / 不支持场外」等错误文案；场外基金未被标「非指数型基金不纳入统计」；严格禁用词 0；裸词「买入」仅在否定句「不是用户真实账户的买入持有路径」；console errors/pageerror 0。 |
| 上述页面断点与主题 | 1440×900 浅色/深色、820×1000 浅色/深色、390×844 浅色/深色共 6 组 `scrollWidth==innerWidth`（1440/820/390）、越界元素 0；主题切换 auto(light)→light→dark→auto，深色背景 `rgb(13,16,20)`、浅色 `rgb(238,240,243)` 正常；截图 `otc-1440-light.png`、`otc-1440-dark.png`、`otc-390-light.png`、`otc-390-dark.png`。 |
| 手动参考指数代理（18662，真实接口，`overview-manual-proxy.json`） | 110022 行显示「参考指数代理 / 沪深300 000300 / 指数来源：手动配置 / 股票型 / 10.0%」；全页「参考指数代理」27 处；含「非真实持仓穿透」与「这是参考指数代理，不代表基金真实持仓穿透或净值」告警；60.0%/85.0%/0.445/2.25/72.45%/1107.21/-18.63%/13.16/11.9/21.52 渲染；无误导性真实穿透表述；禁用词 0；1440 与 390 无横向溢出；console/pageerror 0；截图 `manual-proxy-1440-light.png`、`manual-proxy-390-light.png`。 |
| 110022 未配置（18663，真实接口，`overview-unsupported-110022.json`） | 110022 行「不纳入统计 / 股票型 / 未识别 / 不参与聚合 / 10.0%」；含「可填写 index / index_code 作为参考指数代理」提示；其余 7 只仍显示且代理资金面 36.05 正常；未识别权重 10% 可见；禁用词 0；无溢出；console/pageerror 0；截图 `unsupported-1440-light.png`。 |
| F2 588000（18665，真实刷新） | 报告期 2026-09-30、前十大占净值 58.92% 显示；寒武纪出现在指数重叠；无 4122829/792367 或任何 >100% 权重字符串；禁用词 0；console/pageerror 0；截图 `f2-588000-1440-light.png`。（该 3 基金配置下 588000 与其他基金无公共重仓股，页面按设计只列公共股票明细，故 9.61% 由 API/缓存/解析器层面验证） |
| 空配置（18664，真实接口） | 「空配置」；场外/联接/LOF/增强引导与 FAQ；示例 JSON 含 7 只真实代码且可解析；提及代理口径；禁用词 0；1440/390 无溢出；console/pageerror 0；截图 `empty-1440-light.png`、`empty-390-light.png`。 |
| 首页 + 说明页（18661） | 首页 13 张指数卡片、「长期持有」入口（`/static/longterm.html?v=0.3.0`）、「自选管理」「面板说明」均在；`glossary.html#longterm` 已更新（5,467 字，含场外/ETF 联接/manual_proxy/场内 ETF 指数代理口径/非真实申赎免责等）；console/pageerror 0。 |

## 10.7 回归与只读（t7 第 4 项）

- `python -m compileall -q server ingest scripts quant`（隔离快照）：退出码 0（`t7/compileall.log`）。
- `python scripts/test_longterm.py`（隔离快照）：退出码 0，**21 组用例全部 PASS**（含新增场外指数基金映射/聚集、主动基金 manual_proxy 边界、真实库+示例 etf_proxy 手算对账、etf_proxy 覆盖场景、F2 新旧表解析与值域校验、旧缓存/刷新防护、F4 未知代码等）；`t7/own-tests-t7.log`。
- `python scripts/smoke_api.py --base http://127.0.0.1:18669`（真实仓库只读服务）：退出码 0；meta/overview/indices/series/topup/daily/categories/session-compare/backtest/review/longterm/refresh-status 全部 200；既有读数与 t4 一致（13 卡片、日度 775 行、托底 5、review bid_only 等）；`t7/smoke-real-t7.log`。未对真实仓库执行 POST refresh。
- `dashboard.db` 哈希（t7 基线 = 12:43 快照前，与最终停止服务后对比）：`dashboard.db` `97334B09…EB87DF`、`-wal` `4223A135…74094D` 的 sha256/size/mtime 全部一致；`-shm` `06D12AAB…F65CE9` 内容哈希一致（mtime 因只读连接维护 WAL 共享索引而更新，属正常）。（`lt-verify2/db-baseline.json`、`t7/db-hashes-after.json`、`t7/db-hashes-final.json`）
- 隔离副本 `app4` 由刷新生成缓存时未写库；真实仓库验收后 `config/` 仅 `funds.example.json`（470 字节）、`watchlist.json`，`data/` 仅数据库三件套；无 `config/funds.json`、`data/longterm_*` 残留；`git log -1` 仍为 `94e0460`，无新提交；临时服务 18661–18665、18669 全部停止。
- 说明：验收期间真实工作区可能仍有其他成员的后续编辑；本报告依据上述 12:43 快照，结论针对该快照。

## 10.8 最终判定

**PASS（通过，可放行）。** t4 两项阻断（F1 场外基金被排除、F2 重仓库解析错列/脏缓存）均已关闭并通过独立复验；F3/F4 关闭；场外相关基金支持、主动基金参考指数代理、`flows.etf_proxy`、页面与文档、F2 回归、只读与既有功能回归均满足验收要求，无阻断项或关键项失败。

## 10.9 低优先级观察（不影响本次放行）

- **O1（缓存元信息回声，提示性）**：在「先按手动参考指数刷新、随后从配置删除 index/index_code 但尚未重新刷新」的过渡态下，110022 仍正确判为 `unsupported`、`mapping_mode=null`、被排除出全部聚合且不影响其它基金；但响应里 110022 的 `index/index_code` 仍回显上次刷新写入缓存的 `沪深300/000300`（`index_source=auto`），`market_cache.config_match` 仍为 true。重新执行刷新后缓存被重写为 `index_code=None`（app4 真实刷新结果 `overview-unsupported-110022.json` 即干净状态，errors 记 index_resolve）。若希望过渡态也无回声，可在读取侧对 non-index 且无手动覆盖的条目忽略缓存 index_code，或把缓存中 index_code 纳入指纹；属显示一致性优化，不阻断验收。
- **O2（异常值仅出现在诊断原因文本）**：读取坏旧缓存时，`fund_top10.invalid_holdings[].reason`（以及刷新 errors）会把被拒绝的异常数值作为原因文本引用（如「688981 占净值比例超出 (0, 100]：792367.85」）；结构化 `funds/pairs` 与任何权重字段均不含该值，不参与计算。页面将其作为忽略提示的说明文本展示，属诊断信息而非读数；若不希望在界面出现该原值，可只显示值域范围而省略原值。
- **O3（口径说明）**：`etf_proxy.indices[].weight_pct` 为各跟踪指数在总配置中的暴露权重（当存在 unsupported/未识别权重时其和可小于 100，例如 unsupported 场景为 50/25/15），文档已注明「`weight_pct` 仅展示」，计算合计只按代理 ETF 自身份额数据，不受该权重影响，无需修改。

## 10.10 t7 已运行命令与产物索引

| 命令（均隔离副本/只读） | 结果 | 产物（`.playwright/longterm-verify/t7/`） |
| --- | --- | --- |
| `python -m ingest.longterm_refresh`（示例 7 只场外为主，app） | 退出码 0，32.7s，7/7 元数据、3/3 估值、3/3 成分、7/7 重仓、国债 19 页、errors=[] | `refresh-example-otc.log`、`cache-example-otc.json` |
| `python independent_otc.py` | 91 项全部 PASS | `independent-otc-results.json`、`independent-otc.log` |
| `python live_crosscheck_otc.py` | 17/17 PASS | `live-crosscheck-otc.log`、`live-crosscheck-otc-results.json`、`raw/live/` |
| `python -m ingest.longterm_refresh`（app2 F2 / app3 manual / app4 unsupported / app7 F4） | 均退出码 0；app2 3/3+errors=[]、app3 8/8+errors=[]、app4 8/8+失败 1 项(index_resolve)、app7 元数据 3/4/重仓 2/4、失败 4 项 | `refresh-app2.log`、`refresh-app3.log`、`refresh-app4.log`、`refresh-f4-unknown.log`、`config-*.json` |
| `python boundary_api.py app7` / `app8` | 5/5、10/10 PASS | `boundary-app7-results.json`、`boundary-app8-results.json`、`overview-f2-588000.json`、`overview-manual-proxy.json`、`overview-unsupported-110022.json`、`overview-empty.json` |
| `python f2_regression.py` | 36/36 PASS | `f2-regression-results.json`、`f2-regression.log` |
| `node browser_t7.js` | 40/40 PASS | `browser-t7-results.json`、`browser-t7.log`、`otc-page-innertext.txt`、`shots/`（10 张） |
| `python static_audit_t7.py` | 前端中文注释 0、页面/说明/API 禁用词 0、版本全 0.3.0、文档覆盖完整、后端注释中文、无硬编码密钥 | `static-audit-t7.log`、`static-audit-t7.json` |
| `python -m compileall -q server ingest scripts quant` | 退出码 0 | `compileall.log` |
| `python scripts/test_longterm.py` | 退出码 0，21 组全部 PASS | `own-tests-t7.log` |
| `python scripts/smoke_api.py --base http://127.0.0.1:18669` | 退出码 0，全部 200 | `smoke-real-t7.log` |

**t7 截图（`.playwright/longterm-verify/t7/shots/`）**：`otc-1440-light.png`、`otc-1440-dark.png`、`otc-390-light.png`、`otc-390-dark.png`、`manual-proxy-1440-light.png`、`manual-proxy-390-light.png`、`unsupported-1440-light.png`、`f2-588000-1440-light.png`、`empty-1440-light.png`、`empty-390-light.png`。
