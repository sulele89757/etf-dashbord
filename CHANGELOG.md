# 变更记录

格式参考 Keep a Changelog；分类固定为 新增 / 变更 / 修复 / 移除 / 安全。

## [0.3.0] - 2026-12-16

### 新增

- **长期持有参考台后端与数据层**（无破坏性变更，无需迁移；既有 `/api/*` 字段语义不变，`server/app.py` 仅新增 `from server import longterm` 与 `app.include_router(longterm.router)` 两处最小接入）：
  - 配置：`config/funds.json` 为用户运行期配置（已 gitignore；示例 `config/funds.example.json`）。支持只填 6 位基金代码自动解析名称/类型/跟踪指数（F10 缓存 → 本地 `etf_basic` + `meta.index_map` → 代码回退），支持手动 `name` / `index` / `index_code` 覆盖、可选 `weight`（全有或全无：全缺省等权、部分提供 422）、可选 `policy`（`targets` 归一化到 100%、`deviation_pp`、`drawdown_review_pct`）。JSON 语法或 schema 错误返回 422 中文原因；文件不存在或 `funds=[]` 返回 200 `state="empty_config"` 空态；单条元数据缺失/类型不支持按条降级为 `degraded`/`unsupported`，不阻塞其他条目。`config/watchlist.json` 全部行为保持不变。
  - 持仓穿透（`server/longterm.py`）：基金 → 指数/风格映射、指数暴露、风格分组（大盘/中小盘/成长/未分类，和为 100%）、同指数重复暴露、集中度（指数 HHI / 有效指数数 / Top1 / Top3 / 基金 HHI，部分覆盖标 `partial`）；股票级重叠分两套披露口径：指数前十大成分重叠（中证官网 `top10new`，未覆盖指数列 `uncovered_index_codes`）与基金季报前十大重仓重叠（天天基金 F10，占净值口径），均只给披露前十大口径的加权重叠下界。
  - 估值与赔率：PE(TTM) 中证官网优先（快照 `peg` / `indexCsiDsPe` 日频）→ 蛋卷 `pe` 回退；PB/股息率/ROE 蛋卷为主、PB/股息率可回退中证快照；ERP = 100/PE − 10 年期国债收益率（东财数据中心 `EMM00166466`，距 as_of 超 10 自然日视为缺失）；PE/PB/ERP 历史分位按近 10 日历年窗口自算并返回 `*_percentile_window`（start/end/sample_n/frequency）；股息率历史分位恒为 `null`；缺失字段返回 `null` + `missing[]` + 状态 `ok/partial/unavailable`，来源与 `*_as_of` 随字段返回。
  - 回撤与风险：只读 `index_daily` 计算各持有指数距 1/3 年高点回撤、全样本最大回撤（峰/谷/收复日）、200 日均线偏离、20/60/250 日已实现波动率；组合「指数代理」按实际权重合并指数、恒定权重每日再平衡、1000 起点，缺日线指数剔除并重新归一化（`partial` + `PROXY_PARTIAL`）；明确标注为指数代理、非用户真实基金账户收益。
  - 阶段资金面：只读 `etf_share` / `etf_daily` / `index_daily` 与现有 70% 份额可信度规则，输出 5/20 日累计净申赎（窗口内每个交易日都有效完整才给数值，否则 `null` + `insufficient_history`/`stale`，不拿已有天数相加冒充）、连续净申购天数、净申购广度、托底日时间线（阈值读 `quant/config.json:topup_threshold`，跨期 `bridged` 永不参与）、按指数资金流、风格相对强弱（价格口径等权组收益 vs 上证综指，5/20/60 日与排名），以及样本起止日、快照日数、单日区间数、覆盖缺口与 `SHARE_SAMPLE_SHORT` / `SHARE_GAP_BRIDGED` / `SHARE_COVERAGE_PARTIAL` / `SHARE_STALE` / `HISTORY_INSUFFICIENT` 等提示。
  - 纪律/再平衡提醒：按 `policy` 输出各持有指数偏离（pp）与容忍带触发状态（`triggered/ok/not_evaluated/not_configured`）、每只基金与组合代理距 1 年高点回撤是否触及自设复核阈值；未配置 `policy` 时全部为未配置状态；`message` 只陈述事实与用户自设规则状态，不生成买卖建议，并通过禁用词扫描。
  - 接口：`GET /api/longterm/overview`（别名 `GET /api/longterm`）、`POST /api/longterm/refresh`（后台刷新，文件锁互斥，返回 `started=false` 表示已有任务）、`GET /api/longterm/refresh/status`；总览进程内 30 秒 TTL，按 `config/funds.json`、`data/dashboard.db`（含 `-wal`）、`data/longterm_market.json` 的 mtime 立即失效；GET 请求不外呼。
  - 离线刷新：新增 `ingest/longterm_refresh.py`（`python -m ingest.longterm_refresh`，并发 ≤4、逐键容错、单源失败沿用旧缓存同一键并标 `carried_from` 与 `errors[]`、原子写 `data/longterm_market.json`、写刷新状态 `data/longterm_refresh_status.json`、文件锁 `data/longterm_market.json.lock`）与 `ingest/longterm_sources.py`（中证估值/PE 历史/前十大、蛋卷当前估值/PE-PB 周频历史、天天基金 F10 基本概况/季报重仓、东财 10Y 国债分页解析）。不写 `data/dashboard.db`。
  - 测试：新增只读测试脚本 `scripts/test_longterm.py`（13 组用例：配置校验、别名/解析器、空配置、坏配置 422、仅代码解析与等权、目标偏离四状态与阈值边界、估值来源/分位/ERP/陈旧/不匹配/部分缺失、阶段资金样本短/stale/bridged/覆盖不全、刷新锁、真实库样例数值对账、生产库 sha256 前后一致与禁用词扫描）；`scripts/smoke_api.py` 增加长期台 overview 与 refresh status 只读冒烟。
  - 文档与忽略：`docs/API_CONTRACT.md` 新增 §13 长期持有参考台接口契约；`README.md` 补充长期台功能、配置说明（`config/funds.json`）、刷新命令、外部源域名/代理、已知问题与合规声明；`.gitignore` 追加 `config/funds.json`、`data/longterm_market.json`（及 `.tmp`/`.lock`、刷新状态文件）。


- **长期持有参考台前端页面与入口**（新增 `web/longterm.html`、`web/longterm.css`、`web/longterm.js`；更新 `web/index.html`、`web/glossary.html`；无破坏性变更，无需迁移）：
  - 新增「长期持有参考台」独立页面（`/static/longterm.html`，`?v=0.3.0`，离线本地 ECharts）：① 我的持仓（基金配置清单与映射模式徽标、指数暴露、风格占比、同指数重复暴露、集中度、指数前十大与基金季报前十大重叠）；② 估值与赔率（PE/PB/股息率/ROE/ERP 与历史分位、来源与截止日、暂无估值降级）；③ 回撤与位置（距 1/3 年高点回撤、最大回撤、MA200 偏离、波动率与组合指数代理图）；④ 阶段资金面（直接口径配置基金 + 场内 ETF 指数代理口径 `flows.etf_proxy`：指数覆盖表、5/20 日累计、连续净申购、广度、托底日、日度柱与跨期桥接、按指数表、风格相对强弱、确定性摘要与复制）；⑤ 纪律与再平衡（自设规则状态、目标 vs 实际暴露、偏离与回撤复核或未配置引导）。所有代理读数显著标注「场内 ETF 份额代理，不代表场外基金真实申赎、非账户收益」与「参考指数代理，非真实持仓穿透或净值」。
  - 场外基金文案与状态：解析表新增「映射模式」列（`tracked_index` 按跟踪指数 / `manual_proxy` 参考指数代理 / 不参与聚合 / 未映射），场外 ETF 联接、普通场外指数、LOF、指数增强不再显示为不支持；主动基金未配置参考指数时保留原因与填写 `index` / `index_code` 的建议；单条降级只影响该条。空配置三步引导与「查看示例配置」同步为场外为主示例，并新增场外基金 / 主动基金 / 参考指数代理 FAQ（页内常驻与空态各一处）。
  - 状态与可用性：loading 骨架、空配置、422 配置校验失败、500 / 网络错误与重试、保留上次数据的重载失败提示、刷新成功 / 失败 / 轮询、部分降级与 `invalid_holdings` 值域校验忽略提示；深浅色主题（跟随系统 / 浅 / 深）、键盘可达与语义标签、1440 / 820 / 390 响应式无横向溢出、统一亿元 / 百分比 / 分位格式。
  - 入口与说明：主看板顶栏 `web/index.html` 在保留「自选管理」「面板说明」的同时新增「长期持有」入口（新标签打开 `/static/longterm.html?v=0.3.0`）；`web/glossary.html` 新增长期指标说明章节（配置与场外基金、映射模式、直接口径与场内 ETF 指数代理口径、纪律状态与禁用措辞说明）；`index.html`、`glossary.html`、`longterm.html` 及新增静态资源统一 `?v=0.3.0`。

### 变更

- **长期持有参考台支持场外相关基金与主动基金参考指数代理**（`server/longterm.py`、`config/funds.example.json`、`docs/LONGTERM_SPEC.md` v1.1、`docs/API_CONTRACT.md` §13、`README.md`、`scripts/test_longterm.py`、`scripts/fixtures/f10_jbgk_real.json`；无破坏性变更，既有 `/api/*` 不变）：
  - 类型口径：`type` 含「指数型-股票」的场内 ETF、场外 ETF 联接、普通场外指数、LOF、指数增强一律 `supported=true`、`mapping_mode="tracked_index"`，按跟踪指数口径参与暴露/重叠/估值/回撤/资金面/纪律聚合，不再因名称含「联接/LOF/增强」或非 ETF 而排除；场外/联接/增强/LOF 附 `INDEX_FUND_PROXY_CALIBER`（info）中性说明「按跟踪指数代理，非真实持仓穿透，也不代表基金净值」。
  - 主动基金：默认仍 `unsupported`、`mapping_mode=null`（`FUND_TYPE_UNSUPPORTED` 提示可手动填写参考指数）；若配置显式填写 `index`/`index_code` 且归一为已支持指数，则 `supported=true`、`mapping_mode="manual_proxy"`、`REFERENCE_INDEX_PROXY`（warn），按参考指数参与暴露/估值/回撤/目标偏离/组合代理，实际季报前十大重仓仍参与 `fund_top10` 重叠参考但不进入指数成分口径；手动参考指数不在已支持映射内 → 仍 `unsupported` + `PROXY_INDEX_UNSUPPORTED`（warn）。
  - `funds[]` 新增 `mapping_mode` 字段（`tracked_index`｜`manual_proxy`｜`null`）；新增 warning code：`INDEX_FUND_PROXY_CALIBER`、`REFERENCE_INDEX_PROXY`、`PROXY_INDEX_UNSUPPORTED`。
  - 示例 `config/funds.example.json` 改为以场外相关基金为主：110020（易方达沪深300ETF联接A）、000961（天弘沪深300ETF联接A）、163407（兴全沪深300指数(LOF)A）、001548（天弘上证50ETF联接A）、110003（易方达上证50增强A）、000478（建信中证500指数增强A），保留 510300（场内 ETF）作对照；实测解析暴露 沪深300 55% / 上证50 25% / 中证500 20%，重复暴露 80%；policy 目标 45/25/30 → 偏离 +10/0/−10pp（触发/未触发/触发）。
  - 资金面覆盖提示：本地 `etf_share`/`etf_daily` 仅覆盖场内 ETF，场外基金会列入 `flows.coverage.missing`，按既有口径合计标记不完整（`net_flow_yi=null`）且不进入累计/托底/广度/连续天数；示例配置（场外为主）下资金面为「覆盖不全/样本不足」降级状态，页面需如实展示覆盖缺口而非 0。
  - 测试：`scripts/test_longterm.py` 增至 16 组（新增场外指数基金映射与聚合、主动基金 `manual_proxy` 四种状态、真实库 + 示例配置检查；新增 `--live` 在线 F10 校验），F10 用真实响应摘录 fixture `scripts/fixtures/f10_jbgk_real.json`（110020/000961/163407/510300/001548/110003/000478/110022）。
- **长期持有参考台阶段资金面新增「场内 ETF 指数代理口径」`flows.etf_proxy`**（`server/longterm.py`、`docs/LONGTERM_SPEC.md` v1.2 §2.5.1/§4、`docs/API_CONTRACT.md` §13.2、`README.md`、`scripts/test_longterm.py`；无破坏性变更，直接口径 `flows` 字段与降级行为保持不变）：
  - 背景：场外基金（ETF 联接/普通指数/LOF/指数增强/主动基金）无日度份额，直接口径 `configured_funds` 在纯场外配置下必然 `partial`/全 `null`；为让阶段资金面仍可用，并列追加代理口径，不伪造场外基金份额、不覆盖直接口径。
  - 规则：取 supported 基金映射到的 distinct 指数（`tracked_index` 与 `manual_proxy` 均计入）；每个指数从本地 `etf_basic` 监测池选跟踪它的场内 ETF——优先 `grp=core`，无 core 时用 watch 全部；跨指数并集去重、每只只算一次；用代理 ETF 的真实 `etf_share` 份额变化×`etf_daily.close` 估算净申赎，沿用 70% 份额可信度规则、`span_days=1` 才进累计/托底/广度/连续天数、跨期进 `bridged`、样本短照实。合计只对「全部代理 ETF 份额与收盘齐全且市场可信」的单日有效样本给数值，覆盖不全/无数据返回 `null` + `partial`/`unavailable`（不用个别 ETF 数据冒充完整）；`by_index[]` 每指数只取决于自己的代理 ETF，不因其它指数缺数据被阻塞。
  - 强制标注：`etf_proxy.label="场内 ETF 指数代理口径"`、`basis`（选样/计算口径）、`notice`（「场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。」）；新增 warning code：`ETF_PROXY_CALIBER`（info）、`ETF_PROXY_COVERAGE_PARTIAL`（warn）、`ETF_PROXY_UNAVAILABLE`（warn）、`ETF_PROXY_SAMPLE_SHORT`（info）、`ETF_PROXY_STALE`（warn）。
  - 字段：`scope="tracked_index_etf_proxy"`、`label`、`basis`、`notice`、`status`（ok/partial/unavailable）、`as_of`、`valuation`、`valuation_label`、`indices[]`（index/index_code/style/weight_pct/pool/etf_codes/etfs[{code,name,grp,share_rows,share_start,share_end,status}]/total/covered/with_share_series/missing/insufficient_history/status）、`etf_codes`、`etf_count`、`sample`、`trust`、`coverage`、`daily[]`、`bridged[]`、`cumulative`（5d/20d）、`net_subscription_streak`、`breadth`（`basis="proxy_etfs"`，含 `net_subscribe_indices/valid_indices`）、`topup`（沿用 `quant/config.json` 阈值，按代理 ETF 合计判断，口径写入 note/文档）、`by_index[]`（每指数最新单日/5 日/20 日/状态/覆盖）、`warnings[]`。
  - 实测（示例场外为主配置，2026-12-15）：跟踪 沪深300/上证50/中证500 → 代理 ETF 8 只（159919、510300、510310、510330、510050、159922、510500、512500）；13 个单日有效样本（与直接读 sqlite 的手算逐项一致）；5 日累计 +36.05 亿元（12-09 至 12-15）、20 日 `insufficient_history`（covered_days=13）；连续净申购 0 日（最新日 −15.54 ≤ 0）；广度 3/8=37.5%（指数层面 1/3）；托底 2 日（11-30 +192.65、12-07 +173.74 > 100）；bridged 2 条（699.97 / 1097.36）；按指数最新/5 日：沪深300 +1.39/−1.94、上证50 −1.95/−5.98、中证500 −14.98/+43.97 亿元；直接口径仍为 `partial`/全 `null`。
  - 测试：`scripts/test_longterm.py` 增至 17 组（示例配置真实库对账新增 etf_proxy 全套断言与手算对账；新增 `test_etf_proxy_coverage_scenarios` 覆盖 core 优先/watch 回退、新纳入 ETF 缺历史→partial 不伪造、无份额指数 unavailable 不阻塞其它指数、仅未支持基金→unavailable、stale 不产数字、manual_proxy 计入、排除区间生效）。

### 修复

- **长期持有参考台：修复季报前十大重仓解析错列与脏缓存污染（验收 F2，t9）**（`ingest/longterm_sources.py`、`ingest/longterm_refresh.py`、`server/longterm.py`、`scripts/test_longterm.py`、`scripts/fixtures/jjcc_*.txt`）：
  - 根因：`parse_jjcc` 把 `cells[6]` 固定当「占净值比例」，旧年度七列表格第 7 列实际是「持仓市值（万元）」，曾把 588000 缓存写成 `report_date=2025-12-31`、`top10_weight_pct=4122829.66`、单股 `792367.85`，且 `errors` 为空、摘要仍显示成功。
  - 解析改为按 `<thead>` 表头列名映射（`股票代码`/`股票名称`/`占净值比例` 必需、`序号` 可选），兼容旧年度七列与当期九列、空白/换行/百分比/千分位；只解析标题含「股票投资明细」的块；报告期取「截止至」并与标题「YYYY年N季度」交叉校验；前 10 行取「占净值比例」并合计。
  - 严格值域校验（`validate_fund_holdings`，解析与读取旧缓存共用）：每只 `0 < weight_pct ≤ 100` 有限数；前十大合计 `0 < sum ≤ 100+0.5` 容差；`top10_weight_pct` 与个股合计一致（误差 ≤0.1）；代码 6 位不重复；报告期有效。表头不识别/缺列、单元格不足、代码无效、权重非数字/负值/零/越界、合计越界、报告期异常 → 抛 `HoldingsParseError`（带可诊断原因）。
  - 刷新防护：解析失败/异常值不写该代码、`errors[eastmoney_f10_jjcc]` 记录原因；有效旧缓存保留并标 `carried_from`，坏旧缓存丢弃并说明；摘要「基金重仓 x/N」只统计本次真正成功的条数（不再把失败/沿用旧缓存算成功），并给「失败 N 项」；`fetch_fund_holdings` 仅在当年页面为空时回退上一年，任一年解析失败立即抛错不静默回退。
  - 读取侧：旧缓存值域异常不展示、不参与 `fund_top10` 重叠，列入 `overlap.stock_level.fund_top10.invalid_fund_codes / invalid_holdings` 并给 `FUND_HOLDINGS_INVALID`（warn），不透传异常数值。
  - 真实页面 fixture 持久化：`scripts/fixtures/jjcc_588000_2025.txt`（七列 10.42/9.54/8.90…合计 54.23%）、`jjcc_588000_2026.txt`（九列 寒武纪 9.61…合计 58.92%）、`jjcc_510300_2025.txt`（22.74%）、`jjcc_510300_2026.txt`（22.51%）；新增确定性测试 `test_jjcc_holdings_parsing` / `test_holdings_cache_validation` / `test_refresh_guards`。真实刷新复测（临时目录、干净缓存）：588000 `report_date=2026-09-30`、`top10_weight_pct=58.92`、寒武纪 9.61%，`errors=[]`，摘要 8/8 全部成功；旧年度七列页在线解析亦为 54.23%（10.42/9.54/8.90）。
- **长期持有参考台：未知基金代码状态修正（验收 F4，t9）**（`server/longterm.py`、`ingest/longterm_refresh.py`、文档/测试）：F10 缓存必须有有效基金简称才采信其类型；无简称或元数据缺失（如无效代码 `999999` 的 F10 页面返回「货币型」但无简称）按 `type="unknown"`、`status="degraded"`、`mapping_mode=null` 处理（名称回退代码、权重进未识别、不参与聚合、不伪造），给 `METADATA_MISSING`+`INDEX_UNRESOLVED`，不再标成确定类型的 `unsupported`；有有效简称的真实非指数基金（货币基金 `000198`、主动基金 `110022` 等）仍为 `unsupported`+`FUND_TYPE_UNSUPPORTED`。刷新侧 F10 无有效简称的元数据不写入 `funds` 缓存、记 `errors[eastmoney_f10_jbgk]`、摘要「基金元数据」不计成功；新增测试 `test_unknown_code_state`。

### 变更

- **长期持有参考台文档补齐（验收 F3，t9）**：`docs/DATA_SOURCE.md` 新增「长期持有参考台（0.3.0 新增）数据源」章节（数据链路、外部源一览与口径、F10 季报按表头解析与值域校验、来源/降级/已知限制）；`docs/ALGORITHM.md` 新增「9. 长期持有参考台指标口径」（配置解析/暴露与重叠/估值 ERP 与分位/回撤波动与组合指数代理/阶段资金面直接口径与场内 ETF 指数代理口径/纪律状态/F10 重仓解析/已知限制）；`docs/LONGTERM_SPEC.md` 升至 v1.3（§1.3 元数据可信度、§2.2 fund_top10 值域校验、§3.7 表头解析与错误上报、§4.1 `FUND_HOLDINGS_INVALID`、§4.5 降级表）；`docs/API_CONTRACT.md` §13 同步 `fund_top10.invalid_fund_codes/invalid_holdings`、`FUND_HOLDINGS_INVALID`、未知代码 `degraded` 规则与降级表；`README.md` 已知问题新增 16/17 并同步配置说明；`scripts/test_longterm.py` 增至 21 组。前端页面/入口/说明页/版本串条目由前端在 0.3.0 的「新增/变更」中补充。

## [0.2.2] - 2026-12-16

### 修复

- 修复新版本已发布但浏览器 / CDN 仍沿用旧前端的问题：`index.html` 引用的 `styles.css`、`app.js`、`glossary.html` 与 `glossary.html` 引用的 `styles.css` 均加 `?v=0.2.2` 版本查询串（新增版本强制新 URL，旧缓存自然失效）；FastAPI 首页 `/` 返回 `Cache-Control: no-cache, must-revalidate`，`/static/*` 改用 `RevalidatingStaticFiles` 同样声明 `no-cache, must-revalidate`（保留 ETag / Last-Modified 条件请求，可 304）。发版改动 `web/` 后同步递增上述 `v` 即可，普通刷新生效，无需强刷或清 CDN。倒计时逻辑本身不变（0.2.1，已验证发布镜像 `v0.1.4` / `latest` 内已是新 `app.js`）。

## [0.2.1] - 2026-12-16

### 修复

- 顶部「下次刷新」倒计时改为按北京时间整分对齐：原先前端以 `Date.now() + 60 秒` 起算，每次刷新页面都会从 `01:00` 重新计时，一轮刷新结束也再等满 60 秒；现在计算到下一个整分 `:00` 的剩余时间（如北京时间 09:45:04 显示 `00:56`），页面刷新、刷新完成都重新对齐下一个整分，交易时段整分即刷新（250ms 检查粒度）。休市暂停 / 开盘恢复逻辑不变。

## [0.2.0] - 2026-12-15

### 新增

- **自选名单（watchlist）可自定义**：新增 `ingest/watchlist.py`（读取 / 校验 / 原子写）；
  `assets/huijin_pool.json`（只读历史池 24 只 + `huijin_yi`）与 `assets/watchlist.default.json`（默认监测池）分离；
  运行期名单在 `config/watchlist.json`（首次运行自动生成，已 gitignore）。
- 采集器改为读取自选名单：指数映射扩充（新增 科创100→000698、创业板50→399673），条目可显式带 `index_code`；
  非法指数 / 重复代码 / 无核心池等直接在采集前报错并保留旧库；新增文件锁 `data/dashboard.db.lock`，
  collector 与面板触发的重建互斥。
- **收盘份额快照自动累积**：`persist_close_snapshot()` 在每个交易日 15:05 之后的采集轮次把当日 `etf_snapshot`
  收盘份额写入 `etf_share`（`source=tencent_close`）；盘中不写，重复执行幂等。新加入的 ETF 从当天起逐日积累份额历史。
- 接口：`GET /api/watchlist[?default=1]`、`GET /api/watchlist/lookup?code=`、`POST /api/watchlist`、
  `GET /api/watchlist/status`；`cards[].net_flow_status`（ok / stale / insufficient / none）；
  `topup.share_coverage`（核心池份额覆盖度与缺失代码）；`topup.scope` 改为动态 `core_{N}`。
- 面板「自选管理」抽屉：按指数分组展示（汇金历史 / 核心 / 观察标签），点标签切换分组、移除、按代码查询加入
  （实时行情取名称并猜指数）、恢复默认名单、「保存并重新采集」（轮询进度、完成后自动刷新页面）。
- 推荐默认名单（按 2026-12-15 规模/流动性）：核心 20 只聚焦 7 类主流宽基——沪深300 ×4、上证50 ×1、
  中证500 ×3、中证1000 ×4、中证A500 ×3（563360/159352/159338）、科创50 ×3（588000/588080/588050）、
  创业板指 ×2；观察 7 只：510180、510230、515800、159901、512050、159949（创业板50）、588220（科创100）。
  覆盖 13 类指数，卡片 13 张。

### 变更

- 放量阈值随新名单重校准：`倍数 ≥ 8.0 且 z ≥ 1.25` → **`倍数 ≥ 5.25 且 z ≥ 2.25`**（17 个交易日回放：
  召回 71.6%、日均亮灯事件 7.06 次）；以后每次改名单建议重跑 `python -m quant.backtest`。
- 卡片「净申赎」为空时按原因区分文案：`样本不足`（新纳入标的份额历史 < 2 天）/ `份额源未日更` / `—`。
- 份额可信度自检 `share_trust()` 只统计当前监测池标的（JOIN `etf_basic`），避免已移出标的干扰 70% 规则。
- `deploy/docker-compose.yml` 与 `docker-compose.standalone.yml` 为 app / collector 增加 `./config:/app/config` 挂载；
  `.gitignore` 增加 `config/watchlist.json`、`data/*.lock`；`.dockerignore` 排除 `config`。
- 面板说明页、README、`docs/API_CONTRACT.md`、`docs/CALIBRATION_NOTES.md` 同步新名单、自选管理与新阈值。

### 移除

- 移除 `assets/universe.json`（拆分为 `assets/huijin_pool.json` 与 `assets/watchlist.default.json`）。
- 中证2000（563300）未纳入默认观察池：新浪指数线取不到 932000、东财当前被限流；需要时可在自选管理中自行添加。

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

- 休市期间不再空转刷新：前端倒计时只在交易时段（09:30–11:30、13:00–15:00 的工作日，按浏览器本地时钟的 Asia/Shanghai 时间）运行，盘前 / 午休 / 收盘显示「休市暂停」且不发任何自动请求，跨过开盘时刻自动恢复；collector 午休（11:33–12:57）跳过重建，只在 08:55–11:32、12:58–16:10 采集。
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
