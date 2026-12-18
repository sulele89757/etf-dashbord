# 数据源说明（为什么不用 Tushare）

## 结论

本看板的全部数据来自**免费公开行情接口**，不需要 Tushare token、不需要积分。

## 起因

最初按原文用 Tushare 复刻。但 Tushare 积分权限表显示：`ETF 列表和日线`需要 **8000 积分**，
免费档（120 积分）只有 `pro.daily()` 股票日线，**拿不到任何 ETF 数据**，更没有 ETF 分钟线。
ETF 份额（`fund_share`）与分钟数据门槛更高。因此 Tushare 无法作为主路径。

## 实际采用的三类源（均已实测可用）

| 用途 | 接口 | 返回 | 备注 |
| --- | --- | --- | --- |
| ETF 快照 | `https://qt.gtimg.cn/q=sh510300,sz159919,…` | 现价、成交额、**外盘/内盘**、规模、**总份额** | GBK 编码；一次可批量取 24 只 |
| 当日 1 分钟 | 新浪 `getKLineData?scale=1` | 每分钟 `amount`（元） | 与 5 分钟/日线同一接口，口径统一 |
| 5 分钟 / 日线 | `https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=1.510300&klt=5` | `klt=1` 当日分钟、`klt=5` 近 20 日（1000 根）、`klt=101` 日线（2000 根，回溯到 2018） | 字段 f51 时间 / f52 开 / f53 收 / f56 量 / **f57 成交额（元）** |
| 份额历史 | `assets/share_history/shares_YYYYMMDD.json`（项目自带 15 天） | 收盘总份额（亿份） | 第三方回填；可用环境变量 `SHARE_HISTORY_DIR` 指向自定义目录 |

## 份额历史累积与重建保留（t7 修复）

- `ingest/build_db.py` 每轮构建先写空 schema 临时库 `.building`：先导入静态 `assets/share_history`（`source=skill_snapshot`，静态优先）；再从旧正式库 `data/dashboard.db` **只读**（`mode=ro` URI）读取既有 `etf_share(ts_code, trade_date, share_fen, source)`，以 `INSERT OR IGNORE` 回灌旧累积行（不覆盖静态重叠键）；最后 `persist_close_snapshot` 仅在最新快照日已收盘（15:05 后或非当日）时写入本轮 `tencent_close`（`INSERT OR REPLACE`）。
- 发布（`publish`）前完成全部合并，半成品不会写入正式库。旧库不存在或为空（`etf_share` 无行 / 兼容旧 schema 无该表）→ 首次运行正常空；旧库存在但损坏、无法只读打开、SQL 读取失败 → 抛出 `ShareCarryError`，清理 `.building` 并退出（SystemExit 1），**中止替换、旧库原样保留**，避免历史静默丢失。
- 异常数据处理：逐行校验 `ts_code` 为非空字符串、`trade_date` 为合法 `YYYY-MM-DD`、`share_fen` 有限正数、`source` 为非空字符串；坏行/未来日期（超过北京今天 +1 个自然日）**不写入**新库，仅计入跳过数并在日志与 meta 报告，不污染历史；已有记录不做数值修补/猜测。
- 观察字段（`meta` 表，旧字段保持）：`share_history_rows`（本轮静态导入行数）、`share_carried_rows`（从旧库实际回灌的新增行数，不含被静态覆盖的键）、`share_carry_skipped_rows`（校验跳过/未来日期跳过合计）、`share_close_rows`（本轮收盘快照写入行数）。日志分别打印静态/旧库回灌/收盘追加三类行数。
- 恢复注意：修复只保证今后重建不再丢；历史已丢失的日期（如本机当前缺 `2026-12-15`、部署库可能缺更晚日期）无法从静态文件或当前库凭空恢复；`data/backups/` 若存在每日 `backup_db.py` 备份可据此回补，否则须从源端重新采集原始份额，不得伪造数值。`--offline` 重建同样回灌旧 `etf_share` 历史。

## 腾讯快照字段索引（按 `~` 切分，0 起）

| 索引 | 含义 | 索引 | 含义 |
| --- | --- | --- | --- |
| 1 | 名称 | 30 | 时间戳 `YYYYMMDDHHMMSS` |
| 3 | 现价 | 32 | 涨跌幅 % |
| 4 | 昨收 | 37 | 成交额（万元） |
| 6 | 成交量（手） | 45 | 总市值（亿，价格×份额） |
| **7** | **外盘（主动买）** | **72** | **总份额（份）** |
| **8** | **内盘（主动卖）** | | |

## 主动净买入

```
主动净买入 = (外盘 − 内盘) ÷ (外盘 + 内盘) × 成交额
```

这是**逐笔成交方向的推算**，不是资金净流入、不是基金申赎，且会被 ETF 一二级套利对冲稀释。
只用于判断方向（正负），不用来量化「买了多少钱」。

## 份额可信度自检（70% 规则）

同一市场（sh/sz）内若 ≥70% 的标的两日份额完全相同（差值 < 1000 份），判定该市场
「份额源未日更」，`/api/topup` 与 `/api/categories` 返回 `trust.markets.xx = "stale"`，
此时不给数字。宁可承认数据源不可用，也不能把数据滞后讲成「今天没有申赎」。

## 数据链路

```
ingest/build_db.py  →  data/dashboard.db  →  server/app.py  →  web/
（离线抓取落库）        （SQLite 只读）        （接口 + 缓存）    （ECharts 渲染）
```

页面请求不打外网：所有外部抓取都在 `build_db.py` 里离线完成，避免多人刷新把接口打爆。
盘中重新采集只需再跑一次 `python -m ingest.build_db`（约 40–60 秒）。

---

## 长期持有参考台（0.3.0 新增）数据源

实现：`ingest/longterm_sources.py`（抓取/解析）、`ingest/longterm_refresh.py`（离线刷新与缓存）、
`server/longterm.py`（只读计算与接口）。完整口径与实测记录见 [`LONGTERM_SPEC.md`](LONGTERM_SPEC.md) §3。

### 数据链路

```
config/funds.json ──► ingest.longterm_refresh（CLI 或 POST /api/longterm/refresh）
                         │  抓取：天天基金 F10 / 中证指数官网 / 蛋卷 / 东财数据中心
                         ▼  原子写（.tmp → os.replace，逐键沿用旧缓存并记 errors[]）
              data/longterm_market.json（外部缓存，gitignore；服务端只读）
                         │
data/dashboard.db ───────┴──► server/longterm.py ──► GET /api/longterm/overview（30s TTL）
（SQLite mode=ro，只读）                                  └─ /api/longterm、/refresh、/refresh/status
```

- 页面 GET 请求只读本地库与缓存文件，**不访问外网**；外部数据更新只通过离线刷新（`python -m ingest.longterm_refresh` 或页面刷新按钮）。
- 刷新不写 `data/dashboard.db`；只写 `data/longterm_market.json`、`data/longterm_refresh_status.json` 与临时锁文件 `data/longterm_market.json.lock`（均已 gitignore）。并发 ≤4，文件锁避免并发刷新。**fetcher 契约（REVIEW_FIX_SPEC §4）**：只有上游明确「未覆盖」的合法信号才返回 `None`（中证 PE 历史 `code=200` 且 `data=[]`；中证 top10 `code=200` 且 `weightList` 键存在为 `null`/`[]`；蛋卷历史 `result_code=0` 且对应数组 `[]`；F10 持仓合法 JS 外层下两年均无「股票投资明细」块），写入 `not_covered[]`、**不进 errors、不沿用旧键、不计成功**；其余失败（网络/超时/非2xx、空 body、业务码非成功、非JSON/限流页、缺必需字段、零有效点、F10 无有效简称/类型）一律抛带 `category` 的 `SourceError`，沿用旧缓存同一分区/键并标 `carried_from`，写入 `errors[]`（`{source,target,category,message,carried}`）；旧缓存也无则该键缺失（读取侧返回 `null`）。`ok` 仅表示无失败项：部分失败 `ok=false, partial=true, cache_written=true, errors_count=len(errors)`，摘要只计本次成功并附「失败 N 项」；读取侧 `meta.market_cache.carried` + `CACHE_CARRIED` 呈现沿用值。
- 网络沿用环境变量 `HTTPS_PROXY` / `HTTP_PROXY`；外部源可能限流或改版，失败只影响缓存更新，不影响服务启动。

### 外部源一览（均为免费公开接口，无需 token/账号）

| 用途 | 源 / 请求 | 关键字段与口径 | 失败/未覆盖时 |
| --- | --- | --- | --- |
| 基金元数据（名称/类型/跟踪标的） | 天天基金 F10 `https://fundf10.eastmoney.com/jbgk_{code}.html`（HTML，UA + Referer `fundf10.eastmoney.com`） | `<title>{简称}({code})…` 取简称；表格行「基金类型」「跟踪标的」；「该基金无跟踪标的」视为无跟踪标的。抓取层要求 HTTP 200 且含可识别结构（`基金类型` 行或含 `基金基本概况` 的 title），空 body→`empty_response`、限流/登录页→`rate_limited`、缺结构→`invalid_structure`；**refresh 采信判据为有效简称（非空且≠代码）+ 非空非 `unknown` 类型**，否则 `invalid_metadata`（如 999999） | 有效旧元数据（name+type 齐全）沿用并标 `carried_from=旧 carried_from or fetched_at`；坏旧缓存丢弃、不写该代码、`errors` 说明；读取侧不可信元数据 `degraded`/`mapping_mode=null`，名称/指数仅可回退本地 `etf_basic` 展示（`METADATA_MISSING`/`METADATA_FALLBACK_LOCAL`），不参与任何聚合 |
| 季报前十大重仓 | 天天基金 F10 `https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc&code={code}&topline=10&year={year}&month=`（返回 JS 字符串内嵌 HTML） | 响应须为 `var apidata={...content:"..."...}`，缺失时限流页→`rate_limited`、其余→`invalid_structure`；只解析标题含「股票投资明细」的季度块；报告期取「截止至：<font>YYYY-MM-DD</font>」并与标题「YYYY年N季度」交叉校验；**按 `<thead>` 表头列名映射列位置**（`股票代码`/`股票名称`/`占净值比例`/`序号` 等），兼容旧年度七列（无 最新价/涨跌幅，第 7 列是持仓市值）与当期九列；`weight_pct` 取「占净值比例」（%），允许 `%`、千分位逗号、空白；前十大按权重合计 `top10_weight_pct`（2 位小数） | 严格值域校验（见下）；`HoldingsParseError` 归 `invalid_value` → 失败进 `errors`、不写坏数据、有效旧缓存沿用（标 `carried_from`）、坏旧缓存丢弃并说明；合法 JS 外层下当年与上一年均无块 → 返回 `None`（合法未覆盖，记 `not_covered`，不写键、不沿用、不进 errors、不计成功） |
| 估值快照（PE/PB/股息率交叉核对） | 中证指数官网 `https://www.csindex.com.cn/csindex-home/data-service/indexValuation`（UA + Referer `csindex.com.cn`） | 仅 8 只指数；`peg` 字段是滚动市盈率 PE(TTM)（不是 PEG）、`pe` 静态 PE、`pb`、`dp` 股息率（%）；成功须 JSON 对象、`code` 200、`data` 对象、`tradeDate` 可归一日期、`indexValuations` 非空且至少 1 条含 `indexName` 与有限正数 `peg`/`pb`/`dp` | 业务码非200→`business_code`、结构不符→`invalid_structure`、空/全无效/日期无效→`invalid_value`；失败沿用旧 `csindex.valuation` 整分区（`carried_from=旧 as_of`），无旧值空分区 + `carried=false`；成功快照未列出的所需指数记 `not_covered`；读取侧 PE 仍可回退历史最后一点/蛋卷 |
| PE(TTM) 日频历史 | 中证指数官网 `https://www.csindex.com.cn/csindex-home/perf/indexCsiDsPe?indexCode={code}`（超时 45s、重试 2；单只可达 300KB+、耗时十余秒） | `data[].tradeDate/peg`（日频，`peg`=PE TTM）；用于中证系指数 PE 最新值（快照缺失时）与 PE/ERP 近 10 年分位；`code` 必须 200，`data` 必须存在且为数组 | 仅 `code=200` 且 `data==[]`（如 399006/399673/399330）为合法未覆盖返回 `None`（记 `not_covered`、不沿用旧键、不计成功）；缺 data/`null`/非数组→`invalid_structure`、非空零有效点→`invalid_value`、业务码非200→`business_code`；失败逐键沿用旧 `csindex.pe_history[code]`（`carried_from=旧 as_of`），读取侧可回退蛋卷 `pe` |
| 指数前十大成分权重 | 中证指数官网 `https://www.csindex.com.cn/csindex-home/index/weight/top10new/{indexCode}` | `weightList[].securityCode/securityName/weight/csiTypeL1`、`top10Sum`、`updateDate`；`code` 必须 200、`data` 必须对象；仅 `weightList` 键存在且为 `null`/`[]` 是合法未覆盖（深证系 399006 等），返回 `None` 记 `not_covered`、不沿用旧键 | `data:null`/`data:{}`/`weightList` 键缺失→`invalid_structure`、非空全无效/`updateDate` 无效/`top10Sum` 存在但非有限正数→`invalid_value`、业务码非200→`business_code`；失败沿用旧 `csindex.top10[code]`（`carried_from=旧 as_of`）；无值该指数不参与 `index_top10`，状态 `partial/unavailable` + `CONSTITUENTS_UNAVAILABLE` |
| 当前估值（PB/股息率/ROE/蛋卷 PE） | 蛋卷基金 `https://danjuanfunds.com/djapi/index_eva/dj`（必须带 Referer `danjuanfunds.com/djmodule/value-center` + 浏览器 UA） | `items[].index_code`（SH/SZ 前缀）/`pe`/`pb`/`yeild`（小数→×100 为 %）/`roe`（小数→×100 为 %）/`ts`；`bond_yeild` 是模型常数不用于 ERP，`peg` 是 PEG 比率不当 PE；覆盖 8 个指数；成功须 `result_code` 整数 0、`data` 对象、`items` 非空、至少 1 条含合法 SH/SZ 代码+有效 `ts`+至少一个有限正数 `pe`/`pb`/`yeild` | `result_code` 非0/缺失（如 200007、300001 请重新登录）→`business_code`，`data` 缺失/null→`invalid_structure`，`items:[]` 或全无效→`invalid_value`，HTML/限流→`rate_limited`/`invalid_json`；整源失败沿用旧 `danjuan.current`（仅所需代码）+ 旧 `as_of`，`danjuan.carried_from=旧 carried_from or 旧 as_of`；响应整体有效但缺所需代码→这些代码记 `not_covered`；读取侧缺失字段回退中证快照或 null |
| PE/PB 周频历史 | 蛋卷 `https://danjuanfunds.com/djapi/index_eva/pe_history/{SH/SZ}{code}?day=all`、`pb_history/...?day=all`（必须 `day=all`） | `index_eva_pe_growths[].pe/ts`、`index_eva_pb_growths[].pb/ts`（周频，约 517 点/10 年；科创50 约 360 点）；`result_code` 必须整数 0、`data` 对象、对应键存在 | `300001`/`200007`/`999001`/`600001` 等一律 `business_code`（绝不当无数据）；`data` 缺失/null、键缺失/null→`invalid_structure`；仅 `result_code=0` 且键为 `[]` 是合法未覆盖（`None`，记 `not_covered`、不沿用旧键、不计成功）；非空零有效点→`invalid_value`；失败逐键沿用旧历史（`carried_from=旧 as_of`）；读取侧对应分位 null，不影响当前值 |
| 中国 10 年期国债收益率 | 东方财富数据中心 `https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_TREASURYYIELD&columns=ALL&sortColumns=SOLAR_DATE&sortTypes=-1&pageSize=500&pageNumber={n}`（共 19 页） | `SOLAR_DATE`、`EMM00166466`（%，中国债券信息网）；全量历史缓存；取 ≤ as_of 的最新有效值，距 as_of 超 10 个自然日视为缺失；每页须 `success is True`（或等价成功标志且 result 存在）、`result` 对象、`pages` 正整数、`result.data` 数组，全部分页后有效点非空 | 任一分页失败（`success=false`→`business_code`、result/pages/data 结构不符→`invalid_structure`）即整源失败，不返回残缺序列；零有效点→`invalid_value`；沿用旧 `treasury` 整分区（`carried_from=旧 carried_from or as_of`）；无旧值写 `{"as_of":null,"points":[]}` + `carried=false`；读取侧 `treasury_10y_pct=null`、ERP 与分位 null + `TREASURY_UNAVAILABLE` |
| 本地行情/份额/日线 | 只读 `data/dashboard.db`：`index_daily`（指数日线，回撤/波动/组合代理/风格强弱）、`etf_daily`（收盘价）、`etf_share`（份额快照）、`etf_basic`（监测池 `grp=core/watch` 与 `index_name`，用于场内 ETF 指数代理选样）、`meta.index_map` | 只读连接 `file:...?mode=ro`；`etf_share` 只统计仍在 `etf_basic` 的标的（孤儿快照不计） | 库读取失败降级为 null + warning，不写库、不造数 |

未采用/实测失败的源：东财 `push2`/`push2his` 行情快照（不稳定，长期台不使用）、`fundmobapi`（返回网络繁忙）、蛋卷 `djapi/fund/{code}`（暂不销售）、蛋卷 `yeild_history`/`yield_history`（需登录）、`legulegu.com`（403）——一律不绕过登录、不伪造，缺口显式返回 null/暂无。

### F10 季报前十大重仓解析与值域校验（t9 修复 F2）

- **历史问题**：旧实现把 `<td>` 固定下标 `cells[6]` 当「占净值比例」。旧年度七列表格（序号、股票代码、股票名称、相关资讯、占净值比例、持股数、持仓市值）第 7 列实际是「持仓市值（万元）」，于是把 792,367.85 等市值当权重，产生 `top10_weight_pct=4122829.66`、`report_date=2025-12-31` 的脏缓存，且 `errors` 为空、摘要仍显示成功。
- **现规则**（`parse_jjcc`）：只解析标题含「股票投资明细」的块；报告期从「截止至：<font>YYYY-MM-DD</font>」取并与标题「YYYY年N季度」交叉校验；表头按列名归一后映射（`股票代码`/`股票名称`/`占净值比例` 为必需列，`序号` 可选），不按固定下标猜列；单元格允许 `%`、千分位逗号与空白；缺失值/占位行（「暂无」「无数据」）跳过。
- **拒绝条件**（抛 `HoldingsParseError`，带诊断原因）：表头缺失/不识别/缺必需列；数据行单元格不足；股票代码非 6 位；股票名称为空；权重非数字/非有限/`≤0`/`>100`；前十大合计 `≤0` 或 `>100+0.5` 容差；报告期缺失/无效/与季度标题不一致；`top10_weight_pct` 与个股权重合计不一致（误差 >0.1）或股票代码重复。
- **回退**：`fetch_fund_holdings` 先校验 JS 外层 `var apidata`/`content`（缺失时 `rate_limited` 或 `invalid_structure`，不得当作无数据），仅在「当年页面为合法结构但无股票投资明细数据块（`parse_jjcc` 返回 None）」时回退上一年；任一年份解析失败立即抛错，不静默回退、不返回坏数据；两年都合法为空返回 `None`（合法未覆盖：refresh 记 `not_covered`，不进 `errors`、不写键、不沿用旧键、不计成功）。
- **刷新防护**：本次失败/异常 → 不写坏数据，`errors[]` 记录 `{source:"eastmoney_f10_jjcc", target:code, category:"invalid_value"|..., message:诊断原因+"；沿用旧缓存（报告期 …）"|"；无旧缓存可沿用", carried:true|false}`；若旧缓存同键存在且通过值域校验则沿用（标 `carried_from=旧 carried_from or report_date`、摘要不计成功并计入「失败 N 项」）；坏旧缓存丢弃并记录原因（`旧缓存同样无效已丢弃（原因）`）；摘要「基金重仓 x/N」只统计本次真正成功的条数；部分失败 `ok=false`、`partial=true`、`cache_written=true`。
- **读取侧校验**（`validate_fund_holdings`，服务端读取旧缓存共用）：报告期 `YYYY-MM-DD`；stocks 1..10 条、代码 6 位且不重复；每只 `0 < weight_pct ≤ 100` 有限数；`0 < top10_weight_pct ≤ 100+容差` 且与个股合计一致。异常缓存**不展示、不参与 `fund_top10` 重叠**，列入 `overlap.stock_level.fund_top10.invalid_fund_codes / invalid_holdings`，并给 `FUND_HOLDINGS_INVALID`（warn）说明原因，绝不透传异常数值。
- **持久化 fixture**：`scripts/fixtures/jjcc_588000_2025.txt`（旧年度七列，2025-12-31，权重 10.42/9.54/8.90…合计 54.23%）、`jjcc_588000_2026.txt`（当期九列，2026-09-30，寒武纪 9.61…合计 58.92%）、`jjcc_510300_2025.txt`（合计 22.74%）、`jjcc_510300_2026.txt`（合计 22.51%），以及 `f10_jbgk_real.json`（F10 基本概况真实摘录）。确定性单测见 `scripts/test_longterm.py` 的 `test_jjcc_holdings_parsing` / `test_holdings_cache_validation` / `test_refresh_guards`。

### 降级与已知限制（摘要）

- 估值覆盖碎片化：PE 以中证官网优先（日频）→ 蛋卷回退（周频）；PB/股息率/ROE 仅蛋卷 8 个指数，缺失时 PB/股息率回退中证快照；股息率历史分位不可得（恒 null）；创业板50（399673）两源都无 → 暂无估值。跨源 PE 定义不同，字段均带 `*_source`/`*_as_of`。
- 缓存新鲜度：`fetched_at` 超 3 天或估值日早于本地最新交易日 → `stale` + `CACHE_STALE`（旧值仍展示并标 as_of）；配置新增代码/指数而缓存指纹不匹配 → `CACHE_CONFIG_MISMATCH`；缓存缺失/损坏 → `CACHE_MISSING`，估值与股票级重叠降级，本地库模块照常。
- 场外基金（ETF 联接/普通指数/LOF/指数增强/主动基金）无日度份额与收盘价序列：直接口径 `flows` 如实 `partial`/全 null，不伪造；阶段资金面另给 `flows.etf_proxy`（场内 ETF 指数代理口径，仅用本地监测池中对应指数场内 ETF 的真实份额，显著标注不代表场外基金真实申赎/账户）。
- 指数代理局限：场外指数基金按跟踪指数代理（`mapping_mode="tracked_index"`）；主动基金仅手动参考指数时 `manual_proxy` 代理；组合指数代理为指数价格收益恒定权重每日再平衡，不含分红/费用/跟踪误差，非真实账户收益；基金重仓仅季报前十大（滞后一个季度、仅股票），指数前十大仅中证/上证系列；份额样本短（当前 16 个快照日/13 个单日区间，20 日累计必然不足），`stale` 时不给数字。
- 判断支持（`judgment`，REVIEW_FIX_SPEC §1）不新增任何外部数据源、不改变抓取契约：估值档位只读既有 `valuation[]` 的 PE/PB 当前值、分位与来源/窗口字段；集中度结论只读既有 `exposure.by_index`/`duplicates`/`concentration`；增减仓复核只读 `exposure.by_index` 的目标/偏离与 `judgment.valuation`/`judgment.concentration`，阈值来自用户 `policy`（缺省默认 30/70/50/50/80）。缺失指标不补数、不按 0 计，未识别/未纳入权重不进入分子与分母；仅输出公开数据档位与用户自设规则复核状态，不构成投资建议，不输出交易指令。
