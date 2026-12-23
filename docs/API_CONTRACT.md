# 接口契约（前后端唯一依据）

数据全部来自免费公开源，**不依赖 Tushare token**（详见 `docs/DATA_SOURCE.md`）。
本文件由后端维护，前端按此消费；任何字段增删必须先改本文件。

适用范围：§1–§12 为既有盘中看板 / 复盘 / 自选管理接口（语义保持不变）；§13 为 0.3.0 新增的
「长期持有参考台」`/api/longterm*` 接口，其字段以本文件 §13 为准，指标公式、数据源实测与页面
信息架构见 [`docs/LONGTERM_SPEC.md`](LONGTERM_SPEC.md)。

## 0. 通用约定

| 项目 | 约定 |
| --- | --- |
| 服务地址 | `http://127.0.0.1:8770`，业务接口统一前缀 `/api` |
| 静态页面 | `/` → `web/index.html`，`/static` → `web/` 目录 |
| 时间 | 交易日 `YYYY-MM-DD`；分钟/桶 `HH:MM`；时区 Asia/Shanghai |
| 金额单位 | 一律「亿元」，2 位小数（库内为元） |
| 份额单位 | 一律「亿份」，4 位小数（库内为份） |
| 分钟轴 | 当日 240 个 1 分钟点：`09:31`…`11:30`、`13:01`…`15:00` |
| 5 分钟桶 | 48 个桶，标签是**桶末**：`09:35`,`09:40`…`11:30`,`13:05`…`15:00` |
| 空数据 | `200` + 空数组 + `message`，不使用 5xx |

**关键口径**：异动打分在 **5 分钟桶**上做，不在 1 分钟上做。1 分钟成交额约是 5 分钟桶的 1/5，
直接比会把倍数系统性低估 5 倍；且 1 分钟过灵敏（原文实测结论）。

## 1. GET /api/meta

```json
{
  "mode": "live",
  "mode_label": "盘中快照",
  "generated_at": "2026-12-14T15:10:00+08:00",
  "trade_date": "2026-12-14",
  "market_state": "closed",
  "core_etf_count": 20,
  "index_map": {"沪深300": "000300", "科创50": "000688"},
  "data_version": "2026-12-14T15:11:51",
  "last_data_time": "15:00",
  "threshold_mode": "and",
  "indices": [{"index_name": "沪深300", "etf_count": 4}],
  "benchmark": {"index_code": "000001", "index_name": "上证综指"},
  "rules": {"z_threshold": 3.2, "multiple_threshold": 4.0, "hold_minutes": 5,
            "mask_windows": [["09:30","09:34"],["14:56","15:00"]], "topup_threshold": 100.0},
  "sources": "腾讯 qt.gtimg.cn / 东财 push2his / skill 份额快照历史",
  "disclaimer": "…",
  "explanations": {"overview": "…", "cards": "…", "topup": "…", "daily": "…", "categories": "…"}
}
```

`market_state` 取值 `pre` / `open` / `lunch` / `closed`（按服务端本地时钟推导，**不查交易日历**，
节假日会被判成 `open`，前端可结合 `trade_date` 校正），前端据此决定卡片显示
「最新桶倍数」还是「当日峰值倍数」（收盘后最新桶往往是竞价零头，没有信息量）。

`mode_label` 是页面徽标的**唯一文案来源**（盘中快照 / 午间休市 / 盘前 / 收盘复盘），
由 `mode_label_now(trade_date)` 统一生成，`/api/review` 的 `mode_label` 共用同一函数；
前端首屏拿到 `/api/meta` 即可显示，不依赖 `/api/review`。`mode: "live"` 只是数据模式标记，不用于展示。

`index_map` 是「指数名称 → 指数代码」映射，`data_version` 是库文件版本（每次采集后变化），
`threshold_mode` 是门槛组合方式（`and` 交集 / `or` 并集）。
`last_data_time` 是分钟数据的最后一分钟，徽标「数据截至」统一用它；
卡片的 `latest_time` 是「最近一个**完整** 5 分钟桶」，收盘后两者会相差一个桶，这是正常的。

`explanations` 是每个图表下方那句「这张图看什么」的文案，集中在这里维护，前端不要散落硬编码。

## 2. GET /api/overview?date=YYYY-MM-DD

```json
{
  "trade_date": "2026-12-14",
  "times": ["09:31", "…"],
  "minute_amount": [10.82, "…"],
  "index_close": [3210.55, "…"],
  "cumulative": {"today": [10.82, "…"], "prev_day": [8.5, "…"], "avg20": [7.9, "…"]},
  "summary": {"today_total": 324.94, "prev_day_total": 501.79,
              "avg20_total": 598.56, "ratio_vs_avg20": 0.54, "baseline_days": 20}
}
```

三个数组长度都等于 `times`。`prev_day` / `avg20` 由 5 分钟桶累计曲线按分钟时间点阶梯取值，
是「同一时点」口径的近似，不假设线性进度。

## 3. GET /api/session-compare

```json
{
  "buckets": ["09:35", "…"],
  "surge": {"dates": ["2026-12-11"], "avg_amount": [27.1, "…"], "avg_index_pct": [0.12, "…"]},
  "normal": {"dates": ["2026-11-20"], "avg_amount": [12.4, "…"], "avg_index_pct": [-0.03, "…"]}
}
```

`surge`/`normal` 各取近 20 个交易日里当日合计成交额最高/最低的 5 天。

## 4. GET /api/indices?date=YYYY-MM-DD

```json
{
  "trade_date": "2026-12-14",
  "cards": [{
    "index_code": "000688", "index_name": "科创50", "etf_count": 3,
    "bucket_amount": 4.44, "latest_time": "15:00",
    "multiple": 1.36, "z": 0.66, "pct": 74.2,
    "alert_state": false, "last_alert_time": "10:20", "alert_count": 1,
    "max_multiple": 5.69, "max_z": 3.8,
    "latest_net_flow": 14.49,
    "net_flow_status": "ok"
  }]
}
```

| 字段 | 含义 |
| --- | --- |
| `bucket_amount` | 最后一个有成交的 5 分钟桶的成交额（亿元） |
| `latest_time` | 该桶标签 |
| `scope` | `core`（用核心池聚合）/ `watch_only`（该指数下没有核心池标的，退回全部标的，噪声偏大） |
| `core_etf_count` / `etf_count` | 核心池只数 / 参与聚合的只数。`scope=core` 时两者恒等；`scope=watch_only` 时 `core_etf_count=0` |
| `watch_count` | 该指数下观察池只数（只出现在个股明细表，不参与卡片聚合） |
| `net_buy` | 主动净买入（亿元）= (外盘−内盘)/(外盘+内盘)×成交额。只是逐笔方向推算，**不是资金净流入、也不是基金申赎** |
| `multiple` / `z` / `pct` | 该桶相对「过去 20 个交易日同一桶」的放量倍数 / 对数正态 z / 上尾分位 |
| `alert_state` | 已含「最后一次触发后保留 5 分钟」滞回，前端直接用，不要自行推导 |
| `alert_count` | 当日触发次数 |
| `max_multiple` / `max_z` | 当日峰值，收盘后用它做卡片主读数 |
| `latest_net_flow` / `net_flow_status` | 最近一次份额快照推算的净申赎（亿元）及状态：`ok`；`stale`（份额源未日更）；`insufficient`（该指数下有的标的还没有两日份额快照，例如新加入的 ETF，**此时数字为 null，不能显示成「没有申赎」或「源未日更」**）；`none`（无份额数据）。前端按状态显示「份额源未日更 / 样本不足 / —」 |

## 5. GET /api/series/{index_code}?date=YYYY-MM-DD

`index_code` 为指数代码（`000300`、`000688`、`399006`…），映射见 `meta.index_map` 与 `cards[].index_code`。

```json
{
  "index_code": "000300", "index_name": "沪深300", "trade_date": "2026-12-14",
  "times": ["09:31", "…"], "amount": [2.10, "…"],
  "bucket_times": ["09:35", "…"], "bucket_amount": [27.1, "…"],
  "bucket_multiple": [3.2, "…"], "bucket_z": [1.8, "…"], "bucket_median": [8.4, "…"],
  "index_close": [3902.11, "…"],
  "markers": [{"time": "10:20", "multiple": 5.4, "z": 4.5}],
  "alert_state": false
}
```

`amount` 是 1 分钟柱（240 点，画图用）；`bucket_amount` 是 5 分钟桶（48 点，可画叠加线）。
`markers` 是全天保留的红标（不受屏蔽窗口与 5 分钟复位影响），用于盘后复盘。
`bucket_multiple` / `bucket_z` 是每个桶相对历史同桶的强度，`bucket_median` 是历史同桶中位数（亿元），
可用于画基准带或给桶做强度着色。
`alert_today` 表示当日是否曾触发（收盘后 `alert_state` 必然为 false，复盘用 `alert_today`）。

## 6. GET /api/topup

```json
{
  "threshold": 100.0,
  "scope": "core_20",
  "share_coverage": {"total": 20, "covered": 18, "missing": ["159352", "563360"]},
  "sample_count": 6,
  "trust": {"ok": true, "today": "2026-12-11", "prev": "2026-12-10",
            "markets": {"sh": "ok", "sz": "ok"}, "lag_days": 2},
  "days": [{"trade_date": "2026-12-11", "net_flow": 128.6, "span_days": 1, "is_topup": true}],
  "bridged": [{"trade_date": "2026-11-20", "net_flow": 1013.76, "span_days": 4, "is_topup": false}],
  "valuation": "close",
  "excluded_periods": [],
  "products": [{"ts_code": "510300", "market": "sh", "name": "沪深300ETF华泰柏瑞",
                "index_code": "000300", "index_name": "沪深300",
                "share_chg": 12.4, "net_flow": 49.6, "aum": 2422.6}]
}
```

`trust.markets` 的 `stale` 表示该市场 ≥70% 标的份额两日未变，属行情商字段未日更：
此时前端必须显示「份额源未日更」，**不得**把 0 讲成「没有申赎」。
`days` 覆盖份额快照已有的全部交易日（当前 13–60 天，取决于采集历史）。
`days` / `products` / `categories` 三处净申赎**口径一致**（都是核心池；`scope` 为 `core_{N}`，N 随自选名单动态变化），逐只相加等于合计。
`share_coverage` 给出核心池的份额覆盖：`missing` 里的标的是新纳入、还没攒够份额历史的 ETF——合计暂不含它们，前端必须如实提示，不能当成完整合计。
`trust.lag_days` 是份额快照相对最新交易日的滞后交易日数。

- `days` **只含相邻交易日的单日差额**（`span_days=1`），可以直接画柱、直接和 100 亿门槛比。
- `bridged` 是快照缺口造成的跨多日差额（`span_days>1`），它是累计流入，**不能**当单日、也永远不是托底日样本；请单独提示或灰化，不要混进柱状图。
- `valuation="close"`：净申赎用收盘价近似净值（ETF 折溢价通常 <0.5%），口径上必须写明。
- `excluded_periods`：托底日样本需要剔除的集中申购/赎回区间（当前为空，配置项 `topup_excluded_periods`）。
  元素结构固定为 `{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD", "reason": "说明"}`，命中区间的日子不参与 `sample_count`。

## 7. GET /api/daily?date_from=YYYY-MM-DD

```json
{"from": "2023-10-01",
 "rows": [{"trade_date": "2026-12-14", "amount": 324.86, "index_close": 3632.59, "net_flow": null}]}
```

核心池合计成交额，自 2023-10 起（实测可回溯到更早）。
`net_flow` 只在有份额快照的交易日有值（当前 13 天），其余为 `null`。

## 8. GET /api/categories?month=YYYY-MM

```json
{
  "month": "2026-12",
  "days": ["2026-12-10", "2026-12-11"],
  "trust": {"ok": true, "markets": {"sh": "ok", "sz": "ok"}},
  "rows": [{"index_code": "000300", "index_name": "沪深300", "month_net_flow": 96.4,
            "cells": [{"trade_date": "2026-12-10", "net_flow": 12.3}]}]
}
```

矩阵覆盖范围受份额快照可用天数限制，前端需说明「基于已有 N 天份额快照」。
口径与 `/api/topup` 一致（核心池 `core` 标的），所以同一天的合计应当相等。

## 9. GET /api/backtest

```json
{
  "generated_at": "2026-12-14T15:30:00+08:00",
  "replay_days": 20,
  "rules": [{"rule": "lognormal_z", "hits": 120, "misses": 18, "false_alarms": 34,
             "recall": 0.87, "alarms_per_day": 1.7}],
  "chosen": {"rule": "lognormal_z", "z_threshold": 3.5, "multiple_threshold": 4.0},
  "daily": [{"trade_date": "2026-12-11", "rule": "lognormal_z",
             "hits": 8, "misses": 1, "false_alarms": 2}]
}
```

文件不存在时返回 `200` + `message: "尚未运行回测校准"` 与空列表。

## 10. GET /api/review

收盘复盘：把「今天算不算有人上班、动的是哪一层」压成一句结论 + 关键读数 + 明日可证伪条件。

```json
{
  "trade_date": "2026-12-14",
  "market_state": "closed",
  "mode_label": "收盘复盘",
  "reviewed_at": "2026-12-14T15:50:00+08:00",
  "conclusion": {"key": "cool", "headline": "没人上班",
                 "reason": "量价都平静：既没放量，主动净买入也不为正。"},
  "metrics": {"today_total": 324.86, "avg20_total": 597.99, "ratio_vs_avg20": 0.54,
              "net_buy_total": 5.68, "large_net_buy": -6.05, "small_net_buy": 11.73,
    "multiple_threshold": 5.25, "z_threshold": 2.25, "alert_count": 1, "alerted_indices": ["科创50"]},
  "highlights": [{"index_name": "科创50", "scope": "core", "max_multiple": 13.95, "max_z": 3.56,
                  "net_buy": 24.66, "same_direction": true}],
  "layers": [{"index_name": "科创50", "scope": "core", "max_multiple": 13.95,
              "net_buy": 24.66, "net_buy_ratio": 0.17, "alert_today": true, "group": "中小盘"}],
  "next_day": ["…可被次日数据证伪的条件…"]
}
```

`conclusion.key` 取值：`hot`（全面护盘）/ `mid`（局部护盘）/ `index_only`（守指数放个股）/
`no_direction`（放量方向不对）/ `bid_only`（有买盘没护盘）/ `cool`（没人上班）/ `unknown`（数据不足）。
判定顺序固定：**放量但方向不对必须先于「放量即护盘」拦掉**。

字段分工（避免两处重复展示）：
- `highlights`：当日放量最猛的 3 个指数，用于横幅里的「今日亮点」三行；
- `layers`：全部跟踪指数（默认 13 类）的完整分层（含 `group` 大盘/中小盘），用于分层条形图；
- `metrics.net_buy_total` 恒等于 `large_net_buy + small_net_buy`（三者都只算核心池口径）。

## 11. 自选管理（watchlist）

运行期名单保存在 `config/watchlist.json`（首次运行从 `assets/watchlist.default.json` 复制生成）；
`assets/huijin_pool.json` 是只读历史池，仅用于给老成员标注 `huijin_yi`。

### GET /api/watchlist[?default=1]

返回当前名单（`default=1` 返回默认名单，用于「恢复默认」）。

```json
{
  "items": [
    {"code": "510300", "name": "沪深300ETF华泰柏瑞", "index": "沪深300", "index_code": "000300",
     "group": "core", "huijin_yi": 735.13, "aum": 2427.13, "building": true}
  ],
  "indexes": [{"name": "沪深300", "code": "000300"}],
  "updated_at": "2026-12-15T11:38:09+08:00",
  "core_count": 20, "watch_count": 7, "source": "config"
}
```

`group`：`core`（计入总览合计 / 复盘 / 托底）或 `watch`（只做对照；当某指数没有核心标的时卡片 `scope=watch_only`）。
`huijin_yi` 仅历史池成员有值，其余为 `null`；`building=false` 表示该代码还没进当前库（刚保存、待采集）。

### GET /api/watchlist/lookup?code=XXXXXX

用腾讯实时行情核对代码，返回名称、规模与猜测的跟踪指数（面板添加前的预览）。
错误：400 代码格式 / 404 取不到行情 / 502 行情源不可用。

### POST /api/watchlist

请求：`{"items": [{"code": "510300", "name": "…", "index": "沪深300", "group": "core"}]}`（整表替换）。
服务端校验：6 位代码、不重复、分组只能是 core/watch、指数必须在 `INDEX_MAP` 中（或条目自带 `index_code`）、
同一指数不能对应两个指数代码、至少 1 只核心且不超过 40 只、行情源能取到每个代码。
通过后原子写 `config/watchlist.json` 并在后台线程执行 `python -m ingest.build_db`（与 collector 用文件锁互斥）。
返回：`{"ok": true, "saved": 27, "rebuild_started": true, "message": "…"}`。
错误：400 校验失败原因（中文）；502 行情源不可用（未保存）；500 写文件失败。

### GET /api/watchlist/status

```json
{"running": true, "started_at": "…", "finished_at": null, "ok": null, "message": "正在按新名单重新采集（约 45–60 秒）…"}
```

后台采集结束后 `running=false, ok=true|false, message` 给出结果；面板轮询到成功后刷新页面。

## 12. 错误与降级

- 库缺失：服务启动即失败并提示 `请先执行 python -m ingest.build_db`。
- 未知 `index_code`：`404` + `{"detail": "unknown index_code"}`。
- 未知 `date`：`200` + 空数组 + `message`。

---

## 13. 长期持有参考台（0.3.0 新增）

只做公开数据事实监测与用户自设规则提示，**不构成投资建议**，不做买入推荐或自动交易。
实现文件：`server/longterm.py`（路由与计算）、`ingest/longterm_refresh.py`（离线刷新与缓存写入）、
`ingest/longterm_sources.py`（外部源抓取/解析）。路由由 `server/app.py` 以 `include_router` 最小接入，
既有 `/api/*` 字段语义不变。

### 13.1 通用约定

| 项目 | 约定 |
| --- | --- |
| 前缀 | `/api/longterm`；GET 只读本地库 `data/dashboard.db`（SQLite `mode=ro`）与缓存 `data/longterm_market.json`，**不在请求中外呼**；`GET /api/longterm/fund_lookup` 是例外，读上游 F10，不改本地配置。保存/刷新按 §13.3/§13.6 写独立缓存或配置，不写业务数据库 |
| 时间 | 日期 `YYYY-MM-DD`；时间戳 ISO 8601 带 `+08:00`（Asia/Shanghai） |
| 单位 | 金额「亿元」2 位小数；权重/暴露/分位/股息率/ROE/回撤/波动率/收益率「%」（回撤为负值）；偏离与 ERP「pp」；PE/PB「倍」；指数点位「点」；`net_flow_yi` 正=净申购估算、负=净赎回估算 |
| 缺省 | 数值字段无数据时返回 `null`，**不省略键**，并给 `status` / `missing` / `warnings`；前端不得把 null 显示成 0 |
| 顶层公共字段 | `state`（`ready`｜`empty_config`）、`as_of`、`generated_at`、`disclaimer`、`sources[]`、`warnings[]` |
| `warnings[]` 元素 | `{code, level: "info"|"warn"|"error", scope, message}`；同时会出现在对应模块对象的 `warnings[]` 中 |
| `sources[]` 元素 | `{id, name, as_of}`；`id` ∈ `local_db` / `csindex_official` / `danjuan` / `eastmoney_f10` / `eastmoney_treasury` |
| 状态枚举 | `ok` / `partial` / `degraded` / `unavailable` / `insufficient_history` / `stale` / `not_configured` / `not_evaluated` / `triggered`（及 `empty_config`、`empty`）；`judgment`：估值档位 `low|neutral|high|insufficient`、集中度 `normal|elevated|unevaluated`、复核 `increase_review|decrease_review|none|not_configured_target|insufficient_data` |
| 主要 warning code | `CONFIG_MISSING`、`CONFIG_EMPTY`、`METADATA_MISSING`（warn，元数据不可信：缺有效简称或类型缺失/unknown，`mapping_mode=null`、不参与任何聚合）、`METADATA_FALLBACK_LOCAL`（info，本地池仅用于展示、不参与聚合）、`INDEX_UNRESOLVED`（warn，仅元数据可信的指数型基金跟踪标的无法归一）、`INDEX_UNSUPPORTED`（warn，解析/配置的指数代码不在规范注册表内，不纳入聚合、仅展示；替换旧 `PROXY_INDEX_UNSUPPORTED`）、`INDEX_OVERRIDE_IGNORED`（warn，元数据不可信时配置的 `index/index_code` 未生效仅展示）、`FUND_TYPE_UNSUPPORTED`、`INDEX_FUND_PROXY_CALIBER`（info，场外 ETF 联接/普通指数/指数增强/LOF 按跟踪指数代理的口径说明）、`REFERENCE_INDEX_PROXY`（warn，主动基金手动参考指数以 `manual_proxy` 纳入）、`ETF_PROXY_CALIBER`（info）、`ETF_PROXY_COVERAGE_PARTIAL`（warn）、`ETF_PROXY_UNAVAILABLE`（warn）、`ETF_PROXY_SAMPLE_SHORT`（info）、`ETF_PROXY_STALE`（warn）、`FUND_HOLDINGS_INVALID`（warn，基金重仓缓存值域异常已忽略）、`CACHE_MISSING`、`CACHE_STALE`、`CACHE_CONFIG_MISMATCH`、`CACHE_CARRIED`（warn，scope `cache`，部分数据源上次刷新失败、相关读数沿用旧缓存）、`JUDGMENT_COVERAGE_PARTIAL`（warn，scope `judgment:concentration`，仅集中度可评估且部分覆盖时）、`VALUATION_UNAVAILABLE`、`VALUATION_PARTIAL`、`TREASURY_UNAVAILABLE`、`CONSTITUENTS_UNAVAILABLE`、`FUND_HOLDINGS_UNAVAILABLE`、`POLICY_PARTIAL_TARGETS`、`SHARE_SAMPLE_SHORT`、`SHARE_GAP_BRIDGED`、`SHARE_COVERAGE_PARTIAL`、`SHARE_STALE`、`HISTORY_INSUFFICIENT`、`RISK_HISTORY_SHORT`、`INDEX_DAILY_MISSING`、`PROXY_PARTIAL`、`DIVIDEND_PERCENTILE_UNAVAILABLE`、`TOPUP_THRESHOLD_MISSING` |
| 缓存 | 进程内 30 s TTL；`config/funds.json`、`data/dashboard.db`（含 `-wal`）、`data/longterm_market.json` 文件 mtime 变化会失效；应用修订及写缓存有显式失效，读取修订号按磁盘字节，不依赖 mtime 避免同秒漂移。缓存只是读模型，不影响用户保存的配置 |
| 配置读取 | 每次请求读取最新 `config/funds.json`；文件不存在或 `funds: []` → 200 空态；JSON 语法/schema 错误 → 422。无索引覆盖字段即自动派生，手动字段只保存用户显式值（§13.6） |

### 13.2 GET /api/longterm/overview（别名 GET /api/longterm）

无路径/查询参数（未知参数忽略）。一次返回页面全部数据。`GET /api/longterm` 与
`GET /api/longterm/overview` 返回完全相同的结构。

#### 顶层字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `state` | string | `ready` 或 `empty_config` |
| `as_of` | string\|null | 本地库最新交易日（`index_daily` 最大 `trade_date`）；空配置也会返回 |
| `generated_at` | string | 生成时间（ISO 8601 +08:00） |
| `disclaimer` | string | 固定免责声明（见 13.7） |
| `sources` | array | 来源与各自 as_of；空配置为 `[]` |
| `warnings` | array | 全部提示（配置、缓存、逐基金、估值、重叠、风险、资金面、纪律） |
| `config` | object | `{path, present, weight_mode, policy}` |
| `meta` | object | 见下 |
| `funds` | array | 逐基金解析结果 |
| `exposure` | object\|null | 持仓穿透；空配置为 `null` |
| `overlap` | object\|null | 股票级重叠；空配置为 `null` |
| `valuation` | array | 逐持有指数估值；空配置为 `[]` |
| `risk` | object\|null | 回撤/风险；空配置为 `null` |
| `flows` | object\|null | 阶段资金面；空配置为 `null` |
| `discipline` | array | 用户自设规则状态；空配置为 `[]` |
| `judgment` | object\|null | 判断支持（REVIEW_FIX_SPEC §1）：`disclaimer/method/thresholds/valuation/concentration/rebalance_review`；`ready` 恒为对象，`empty_config` 为 `null`（纯新增，不改旧字段） |

#### 空配置响应（HTTP 200）

```json
{
  "state": "empty_config",
  "as_of": "2026-12-15",
  "generated_at": "2026-12-16T11:20:00+08:00",
  "disclaimer": "本页仅基于公开数据做事实监测与用户自设规则提示，不构成投资建议，也不代表任何机构持仓或交易确认。",
  "sources": [],
  "warnings": [
    {"code": "CONFIG_MISSING", "level": "info", "scope": "config", "message": "未找到 config/funds.json。请复制 config/funds.example.json 为 config/funds.json，填入基金代码后刷新长期数据。"}
  ],
  "config": {"path": "config/funds.json", "present": false, "weight_mode": null,
             "policy": {"configured": false, "targets": [], "deviation_pp": null, "drawdown_review_pct": null,
                        "valuation_low_pct": null, "valuation_high_pct": null, "duplicate_exposure_review_pct": null,
                        "top1_review_pct": null, "top3_review_pct": null}},
  "meta": {"local_db_latest_trade_date": "2026-12-15"},
  "funds": [], "exposure": null, "overlap": null, "valuation": [], "risk": null, "flows": null, "discipline": [],
  "judgment": null
}
```

文件存在但 `"funds": []` 时：`state` 仍为 `empty_config`，`config.present=true`，warning 改为
`CONFIG_EMPTY`，其余结构相同。

#### `config`

```json
{
  "path": "config/funds.json",
  "present": true,
  "weight_mode": "explicit",
  "policy": {
    "configured": true,
    "targets": [
      {"key": "000300", "index": "沪深300", "index_code": "000300", "target_weight_pct": 40.0},
      {"key": "000905", "index": "中证500", "index_code": "000905", "target_weight_pct": 20.0}
    ],
    "deviation_pp": 5.0,
    "drawdown_review_pct": 15.0,
    "valuation_low_pct": null,
    "valuation_high_pct": null,
    "duplicate_exposure_review_pct": null,
    "top1_review_pct": null,
    "top3_review_pct": null
  }
}
```

- `weight_mode`：`explicit`（全部条目显式提供 `weight`，按相对值归一化）｜`equal_default`（全部省略，等权）｜`null`（空配置）。
- `policy.targets` 已按所给 key 归一化到合计 100%；`configured=true` 当 targets 非空，或 `deviation_pp`/`drawdown_review_pct`/5 个判断阈值任一非 null（仅设置判断阈值也算已配置）。`config.policy` 原样回显用户输入（未设置或显式 null 均为 null，不注入默认值）；生效的五个判断阈值及来源只在 `judgment.thresholds`。
- 目标权重 key 可为内置规范指数名或 6 位指数代码；支持：沪深300、上证50、中证500、中证1000、中证A500、科创50、创业板指、科创100、创业板50、上证180、上证180金融、深证100、中证800、上证综指。

#### `meta`

```json
{
  "local_db_latest_trade_date": "2026-12-15",
  "risk_window": {"start": "2023-10-09", "end": "2026-12-15", "trading_days": 775},
  "market_cache": {"present": true, "fetched_at": "2026-12-16T11:15:00+08:00", "age_seconds": 300, "stale": false, "config_match": true,
                   "carried": [{"partition": "csindex.valuation", "key": "-", "carried_from": "2026-11-28"}]},
  "valuation_as_of": "2026-12-15",
  "treasury_as_of": "2026-12-15",
  "share_sample": {"start": "2026-11-16", "end": "2026-12-15", "snapshot_dates": 16,
                   "valid_single_day_days": 13, "required_for_20d": 20, "short_sample": true}
}
```

- `market_cache.stale`：`age_seconds > 3×86400`、`fetched_at` 不可解析、缓存缺失，或 `valuation_as_of < 本地最新交易日` → `true`（旧值仍展示并标 as_of，给 `CACHE_STALE`）。
- `market_cache.config_match`：缓存 `config_fingerprint` 与当前可信有效映射及规范权重／规则计划的指纹一致。旧版缓存或缺指纹可展示但标失配；失配不证明旧值过期，也不等同于实际沿用；见 §13.5。
- `market_cache.carried`（REVIEW_FIX2_SPEC §3）：按本次结果实际读取是否仍使用旧值来判定，元素 `{partition, key, carried_from, reason, used_for}`（旧响应缺用途字段时按现结构兼容，不拼出误用证据）。`partition` 只能是 `funds` / `csindex.valuation` / `csindex.pe_history` / `csindex.top10` / `danjuan.current` / `danjuan.pe_history` / `danjuan.pb_history` / `fund_holdings` / `treasury`，整块 `key="-"`，其它键保持原始标识；文本显示由二字段规范格式生成：整块 `csindex.valuation`，子项如 `funds[510300]`。非空时顶层有 `CACHE_CARRIED`（warn，scope `cache`），文案说明所用旧值的原时点并对可读 `used_for` 标用途，不能说成上次刷新成功。不存在或只被已移除基金引用的键、本次用到的新值、无旧可用值的缺失键都不在清单里；`raw_carried` 若提供只作诊断，不等于在用证据。`CACHE_STALE` 可与 `CACHE_CARRIED` 独立并存，`CACHE_CONFIG_MISMATCH` 只报告缓存指纹已变、未确认新值入库，不冒充沿用证明。`as_of` / `report_date` / `item.fetched_at` 保持旧值原始时点；`market_cache.fetched_at` 是缓存写入时刻，`age_seconds` 不是逐项年龄。
- 缓存缺失/损坏：`present=false`、`age_seconds=null`、`config_match=false` + `CACHE_MISSING`；估值/重叠降级，其余本地库模块正常。

#### `funds[]`

```json
{"code": "510300", "name": "沪深300ETF华泰柏瑞", "type": "指数型-股票", "supported": true, "status": "ok", "mapping_mode": "tracked_index",
 "weight_raw": 30.0, "weight_basis": "explicit", "weight_pct": 30.0,
 "index": "沪深300", "index_code": "000300", "style": "大盘",
 "name_source": "eastmoney_f10", "index_source": "auto", "warnings": []}
```

- **元数据可信度与纳入规则（REVIEW_FIX_SPEC §2/§3，替换旧「类型未知仍参与/本地回退仍参与」口径）**：
  - 可信元数据 = `cache.funds[code].name` 为非空字符串且不等于 6 位基金代码本身，**且** `type` 为非空且不为 `"unknown"` 的字符串；只认 F10 缓存字段，配置 `name`/本地 `etf_basic.name`/代码回退都不能让元数据变可信。
  - **纳入不变量**：`status=="ok"` ⇔ `supported==true` ⇔ `mapping_mode ∈ {"tracked_index","manual_proxy"}`，纳入时 `index_code` 必在规范指数注册表内；`supported` 语义为「当前是否以有效映射参与聚合」。所有聚合消费点统一以 `mapping_mode` 是否为 `tracked_index`/`manual_proxy` 为唯一纳入条件。
  - 元数据可信 + `type` 含「指数型-股票」：解析出的 `index_code` 在注册表内 → `ok`/`tracked_index`（场内 ETF、场外 ETF 联接、普通场外指数、LOF、指数增强均按跟踪指数口径纳入，非场内 ETF 附 `INDEX_FUND_PROXY_CALIBER` info）；无法归一 → `degraded`/null/`index_code=null` + `INDEX_UNRESOLVED`；解析/配置代码不在注册表（如 `999999`）→ HTTP 200、`unsupported`/null + `INDEX_UNSUPPORTED`，`index/index_code` 仅作展示，权重入 `unresolved_weight_pct`、不进任何聚合。
  - 已知非指数型基金（股票型/混合型/债券型/货币型等）：未配置参考指数 → `unsupported`/null、`index/index_code=null` + `FUND_TYPE_UNSUPPORTED`；配置 `index`/`index_code` 且结果在注册表内 → `ok`/`manual_proxy`/`index_source="config"` + `REFERENCE_INDEX_PROXY`（warn），按参考指数参与暴露/估值/回撤/纪律/组合代理，实际季报重仓仍参与 `fund_top10` 但不进 `index_top10`；参考指数不在注册表 → `unsupported`/null + `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`（旧 `PROXY_INDEX_UNSUPPORTED` 已废弃）。
  - **元数据不可信**（无缓存条目/无有效简称/类型缺失或 `unknown`，含基金代码 `999999`）：不论本地池或配置能否解析指数，一律 `supported=false`、`status="degraded"`、`mapping_mode=null`、`type="unknown"`，不参与任何聚合（包括 `exposure.by_index`、`duplicates`、`concentration`（含 `fund_hhi`）、`valuation`、`risk.indices`、`portfolio_proxy`、`overlap.stock_level.index_top10`/`fund_top10`、`flows` 直接口径与 `etf_proxy`、`discipline`、`judgment`），权重只体现在 `exposure.unresolved_weight_pct` 与 `by_style`「未分类」残差。warnings：`METADATA_MISSING`（warn）；本地池参与回退时 `METADATA_FALLBACK_LOCAL`（info，仅展示不参与聚合）；配置了 `index`/`index_code` 时 `INDEX_OVERRIDE_IGNORED`（warn，固定文案：`配置的 index/index_code 因 F10 元数据不可信未生效，仅作展示；该基金 mapping_mode=null，不参与任何聚合。`）；解析出的代码不在注册表再加 `INDEX_UNSUPPORTED`（warn）。不输出 `FUND_TYPE_UNSUPPORTED`/`INDEX_UNRESOLVED`/`INDEX_FUND_PROXY_CALIBER`/`REFERENCE_INDEX_PROXY`。`name` 展示优先级不变；`index`/`index_code` 保留解析结果仅用于解释。
  - 真实非指数基金（如 `000198` 天弘余额宝货币、`110022` 易方达消费行业股票A，元数据可信）仍为 `unsupported` + `FUND_TYPE_UNSUPPORTED`，不带 `METADATA_MISSING`。
- `mapping_mode`：`tracked_index`（按跟踪指数口径）｜`manual_proxy`（主动基金按配置参考指数代理）｜`null`（未参与聚合：元数据不可信、unsupported、未识别或指数不在注册表）。
- `status`：`ok`｜`degraded`（元数据不可信，或元数据可信的指数型基金跟踪标的无法归一）｜`unsupported`（非指数型未获有效参考指数代理，或指数代码不在规范注册表）。
- `name_source`：`config`｜`eastmoney_f10`｜`local_db`｜`code_fallback`；`index_source`：`config`｜`auto`｜`local_db`｜`unresolved`。
- `weight_basis`：`explicit`｜`equal_default`；`weight_pct` 为归一化后的相对权重（4 位小数），不是市值/金额/份额。
- `style`：`大盘`｜`中小盘`｜`成长`｜`未分类`（静态展示分组，非官方分类）。

#### `exposure`

```json
{
  "total_weight_pct": 100.0, "resolved_weight_pct": 100.0, "unresolved_weight_pct": 0.0,
  "by_index": [
    {"index": "沪深300", "index_code": "000300", "style": "大盘", "weight_pct": 40.0,
     "fund_codes": ["510300", "159919"], "fund_count": 2, "duplicate": true,
     "target_weight_pct": 40.0, "deviation_pp": 0.0}
  ],
  "by_style": [
    {"style": "大盘", "weight_pct": 40.0, "index_codes": ["000300"]},
    {"style": "中小盘", "weight_pct": 30.0, "index_codes": ["000905", "000852"]},
    {"style": "成长", "weight_pct": 30.0, "index_codes": ["000688", "399006"]},
    {"style": "未分类", "weight_pct": 0.0, "index_codes": []}
  ],
  "duplicates": [
    {"index": "沪深300", "index_code": "000300", "weight_pct": 40.0, "fund_count": 2,
     "funds": [{"code": "510300", "weight_pct": 30.0}, {"code": "159919", "weight_pct": 10.0}]}
  ],
  "duplicate_exposure_pct": 40.0,
  "concentration": {"basis": "resolved_index_exposure", "status": "ok", "index_hhi": 0.255, "effective_n": 3.92,
                    "top1_index_pct": 40.0, "top3_index_pct": 75.0, "top3_indices": ["沪深300", "中证500", "科创50"],
                    "fund_hhi": 0.195, "coverage_pct": 100.0}
}
```

- `by_index` 按暴露权重降序、同权重按代码升序；`by_style` 固定四项顺序（大盘/中小盘/成长/未分类），权重之和恒为 100%，未识别与 unsupported 权重落入「未分类」。
- `concentration` 的两层分母不同：`fund_hhi=Σw_i²` 覆盖全部已配置基金权重，`fund_hhi_basis="configured_weight_funds"`、非空基金时 `fund_hhi_coverage_pct=100`（空配置无意义）；`index_hhi=Σ(E_k/r)²`、`effective_n=1/index_hhi` 只除已解析权重 r；`coverage_pct=100r`、`basis="resolved_index_exposure"`。附带 `fund_count` 与 `resolved_fund_count`，非空配置而 r=0 时指数层 `index_hhi=null/effective_n=null/status="unavailable"`，基金层仍为可比数值；不可信/未支持基金虽不入指数聚合仍计入基金 HHI。`resolved_weight_pct < 100` 时指数层可标 `status="partial"`，不是基金层数缺失。
- 口径：配置快照（读取时点），无历史序列。

#### `overlap.stock_level`

两套披露口径分开返回、不混用，均为「披露前十大口径下的加权重叠下界」，不是全持仓重叠。

```json
{
  "stock_level": {
    "index_top10": {
      "source": "csindex_official_top10", "as_of": "2026-12-15", "status": "partial",
      "indices": [
        {"index": "沪深300", "index_code": "000300", "as_of": "2026-12-15", "top10_weight_pct": 20.92,
         "stocks": [{"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 4.09, "industry": "主要消费"}]}
      ],
      "pairs": [
        {"a_index_code": "000300", "b_index_code": "000688", "a_index": "沪深300", "b_index": "科创50",
         "common_count": 1, "common_stocks": [{"code": "688256", "name": "寒武纪", "a_weight_pct": 1.33, "b_weight_pct": 9.69}],
         "weighted_overlap_pct": 1.33}
      ],
      "uncovered_index_codes": ["399006"]
    },
    "fund_top10": {
      "source": "eastmoney_f10_jjcc", "as_of": "2026-09-30", "status": "ok",
      "funds": [
        {"fund_code": "510300", "report_date": "2026-09-30", "top10_weight_pct": 22.51,
         "stocks": [{"rank": 1, "code": "300308", "name": "中际旭创", "weight_pct": 3.56}]}
      ],
      "pairs": [
        {"a_fund_code": "510300", "b_fund_code": "159919", "common_count": 10,
         "common_stocks": [{"code": "300308", "name": "中际旭创", "a_weight_pct": 3.56, "b_weight_pct": 3.58}],
         "weighted_overlap_nav_pct": 22.51}
      ],
      "uncovered_fund_codes": [],
      "invalid_fund_codes": [],
      "invalid_holdings": []
    }
  }
}
```

- `index_top10.status`：`ok`（全部持有指数覆盖）｜`partial`（部分覆盖）｜`unavailable`（无缓存或全部未覆盖）；`weighted_overlap_pct = Σ min(w_a, w_b)`（%），仅对披露的 10 只成分计算；深证系（399006 等）中证官网无覆盖 → 列入 `uncovered_index_codes`，不猜。
- `fund_top10.status` 同理；`weighted_overlap_nav_pct = Σ min(w_i, w_j)`（占净值 %）；报告期来自最新季报，滞后一个季度；未覆盖基金列入 `uncovered_fund_codes`。
- **值域校验（t9 修复 F2）**：`fund_top10` 读取缓存前逐条校验——报告期 `YYYY-MM-DD`；`stocks` 1..10 条、6 位股票代码不重复；每只 `0 < weight_pct ≤ 100` 有限数；`0 < top10_weight_pct ≤ 100.5` 且与个股合计一致（误差 ≤0.1）。异常缓存（例如旧版解析错列产生的 `top10_weight_pct=4122829.66`、单股 `792367.85`）**不展示、不参与重叠**：该基金列入 `uncovered_fund_codes`、`invalid_fund_codes`，`invalid_holdings=[{fund_code, reason}]` 给出可读原因，并在顶层 `warnings` 给 `FUND_HOLDINGS_INVALID`（warn）；响应中不会把异常值作为权重输出。合法缓存照常参与重叠。
- 示例中的个股/数值仅示意结构，实际以接口返回为准。

#### `valuation[]`（每持有指数一条）

```json
{"index": "沪深300", "index_code": "000300", "style": "大盘", "status": "ok", "as_of": "2026-12-15",
 "pe_ttm": 13.16, "pe_source": "csindex_official", "pe_as_of": "2026-12-15",
 "pe_percentile_pct": 50.3, "pe_percentile_window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 2569, "frequency": "daily"},
 "pb": 1.367, "pb_source": "danjuan", "pb_as_of": "2026-12-15",
 "pb_percentile_pct": 29.0, "pb_percentile_window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 517, "frequency": "weekly"},
 "dividend_yield_pct": 2.96, "dividend_yield_source": "danjuan", "dividend_yield_as_of": "2026-12-15",
 "dividend_yield_percentile_pct": null,
 "roe_pct": 10.37, "roe_source": "danjuan",
 "earnings_yield_pct": 7.60, "treasury_10y_pct": 1.501, "treasury_as_of": "2026-12-15",
 "erp_pct": 6.10, "erp_source": "computed_csindex_daily_pe_minus_treasury_10y",
 "erp_percentile_pct": 84.4, "erp_percentile_window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 2569, "frequency": "daily"},
 "missing": [], "warnings": []}
```

- `status`：`ok`（PE 与 ERP 可用且 PB/股息率至少一项可用）｜`partial`（部分字段可用）｜`unavailable`（PE、PB、股息率均无 → 页面显示「暂无估值」）。
- `missing[]` 取值为 `pe_ttm` / `pb` / `dividend_yield_pct` / `erp_pct` 的子集；缺失字段对应数值为 `null`。
- PE(TTM) 主源中证官网（快照 `peg` → `indexCsiDsPe` 最后一点；`pe_source="csindex_official"`，分位日频），未覆盖/失败回退蛋卷 `pe`（`pe_source="danjuan"`，分位周频）。**蛋卷 `peg` 是 PEG 比率，不使用；`bond_yeild` 是模型常数，不用于 ERP。**
- PB、股息率、ROE 主源蛋卷（股息率 `yeild` 小数 ×100 为 %）；PB/股息率缺失时回退中证快照 `pb`/`dp`（`*_source="csindex_official"`）。
- `earnings_yield_pct = 100 / PE_TTM`；`erp_pct = 100 / PE_TTM − treasury_10y_pct`（pp，可为负）；`erp_source` 标明所用 PE 历史频率（`computed_csindex_daily_pe_minus_treasury_10y` / `computed_danjuan_weekly_pe_minus_treasury_10y`）。
- 分位：窗口 `[as_of 往前 10 个日历年, as_of]`（序列起始更晚时 `start` 取序列首点），`pct = #(v < 当前值)/sample_n × 100`（严格小于，含当前观测在分母），1 位小数；`*_percentile_window` 返回 `{start, end, sample_n, frequency}`（`daily`/`weekly`）。
- `dividend_yield_percentile_pct` 恒为 `null`（无可靠免费历史源），并给 `DIVIDEND_PERCENTILE_UNAVAILABLE` info。
- 10Y 国债取 ≤ as_of 的最新有效值，距 as_of 超过 10 个自然日视为缺失（`treasury_10y_pct=null` → ERP 及分位 null + `TREASURY_UNAVAILABLE`）。
- 历史数据按点对齐：ERP 历史分位对每个 PE 历史日期取 ≤ 该日的最近有效 10Y，间隔 >10 自然日丢弃该点。

#### `risk.indices[]` 与 `risk.portfolio_proxy`

```json
{
  "indices": [
    {"index": "沪深300", "index_code": "000300", "status": "ok", "as_of": "2026-12-15", "close": 3991.326, "sample_days": 775,
     "drawdown_1y_pct": -21.11, "drawdown_1y_peak_date": "2026-06-22",
     "drawdown_3y_pct": -21.11, "drawdown_3y_peak_date": "2026-06-22", "drawdown_3y_full_window": true,
     "max_drawdown_pct": -22.95, "max_drawdown_peak_date": "2026-06-22", "max_drawdown_trough_date": "2026-11-25", "max_drawdown_recovery_date": null,
     "ma200": 4542.17, "ma200_deviation_pct": -12.13,
     "vol_20_pct": 18.43, "vol_60_pct": 16.41, "vol_250_pct": 18.0, "warnings": []}
  ],
  "portfolio_proxy": {
    "status": "ok", "method": "constant_weight_daily_rebalanced_index_proxy", "weights_basis": "actual_weight",
    "weights": [{"index_code": "000300", "index": "沪深300", "weight_pct": 40.0}],
    "excluded_index_codes": [], "start_date": "2023-10-09", "as_of": "2026-12-15", "trading_days": 775, "base_level": 1000.0,
    "last_level": 1184.92, "return_since_start_pct": 18.49,
    "drawdown_1y_pct": -29.49, "drawdown_1y_peak_date": "2026-06-30",
    "drawdown_3y_pct": -29.49, "drawdown_3y_peak_date": "2026-06-30", "drawdown_3y_full_window": true,
    "max_drawdown_pct": -34.52, "max_drawdown_peak_date": "2026-06-30", "max_drawdown_trough_date": "2026-11-26", "max_drawdown_recovery_date": null,
    "ma200_deviation_pct": -16.03, "vol_250_pct": 27.3,
    "assumptions": ["用跟踪指数日收盘价（价格指数，不含分红再投资）代理基金净值，不含管理费、托管费、交易成本、跟踪误差与折溢价。", "权重取自配置的相对权重并按指数合并归一化，不是真实持仓市值或成本。", "恒定权重、每日再平衡，不是用户真实账户的买入持有路径，也不是实盘再平衡。", "历史自 2023-10-09 起，未覆盖更早周期。"],
    "series": [{"trade_date": "2023-10-09", "level": 1000.0}],
    "warnings": []
  }
}
```

- 全部基于本地 `index_daily` 只读计算，**指数代理口径，非用户真实基金账户收益**；`indices[].status="unavailable"` 表示本地无该指数日线（字段 null + `INDEX_DAILY_MISSING`）。
- 窗口均以各自序列最后一日为终点：距 1 年高点回撤窗口 365 个自然日、距 3 年 1095 个自然日（历史不足 3 年时用可得全部并 `drawdown_3y_full_window=false` + `RISK_HISTORY_SHORT`）；最大回撤为全样本，`max_drawdown_peak_date` 为水下前高（达到该高点的最后一日）、`max_drawdown_recovery_date` 为谷底后首个 ≥ 前高的交易日（未收复为 null）。
- `ma200` 需 ≥200 个交易日；`vol_N_pct = stdev(最近 N 个对数日收益, ddof=1) × √252 × 100`，不足 N 个返回 null + `RISK_HISTORY_SHORT`。
- 组合代理：按实际权重合并到指数后，仅纳入有本地日线的指数（缺日线者剔除并对其余权重重新归一化，`status="partial"` + `excluded_index_codes` + `PROXY_PARTIAL`）；交易日历为纳入指数日期并集，`t0` 为全部纳入指数都有收盘价的第一天，中间缺失按前值填充；`L_t0=1000`，`R_t=Σw_k(P_{k,t}/P_{k,t−1}−1)`，`L_t=L_{t−1}(1+R_t)`（恒定权重每日再平衡）；`series[]` 返回全部 `{trade_date, level}`（level 2 位小数）。无任何可用指数时 `status="unavailable"`。

#### `flows`

```json
{
  "scope": "configured_funds", "valuation": "close",
  "valuation_label": "按估算日 ETF 收盘价近似净值（未扣费用；折溢价未计）",
  "as_of": "2026-12-15",
  "sample": {"start": "2026-11-16", "end": "2026-12-15", "snapshot_dates": 16, "valid_single_day_days": 13, "required_for_20d": 20, "short_sample": true,
             "notice": "份额快照样本仅自 2026-11-16 至 2026-12-15（16 个快照日、13 个相邻单日区间）；20 日累计样本不足；净申赎为份额变动×收盘价估算，非官方申赎确认。"},
  "trust": {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": {"sh": "ok", "sz": "ok"}, "latest_pair": ["2026-12-14", "2026-12-15"]},
  "coverage": {"configured": 6, "covered": 1, "total": 6, "with_share_series": 1, "with_latest_interval": 1, "eligible": 6, "missing": ["110020", "000961", "163407", "001548", "110003", "000478"], "not_in_direct_scope": [], "message": "…"},
  "daily": [
    {"trade_date": "2026-12-15", "net_flow_yi": 17.33, "span_days": 1, "covered_funds": 6, "total_funds": 6,
     "complete": true, "trusted": true, "is_topup": false, "status": "ok"}
  ],
  "bridged": [
    {"from_date": "2026-11-16", "trade_date": "2026-11-20", "net_flow_yi": 624.37, "span_days": 4,
     "covered_funds": 6, "total_funds": 6, "complete": true, "status": "ok",
     "note": "跨 4 个交易日的累计差额，不是单日流量，不参与单日/累计/托底判定。"}
  ],
  "cumulative": {
    "5d": {"status": "ok", "net_flow_yi": 78.34, "window_start": "2026-12-09", "window_end": "2026-12-15", "required_days": 5, "covered_days": 5},
    "20d": {"status": "insufficient_history", "net_flow_yi": null, "window_start": null, "window_end": "2026-12-15", "required_days": 20, "covered_days": 13, "observed_total_days": 13}
  },
  "net_subscription_streak": {"status": "ok", "days": 3, "from_date": "2026-12-11", "to_date": "2026-12-15"},
  "breadth": {"status": "ok", "trade_date": "2026-12-15", "net_subscribe_funds": 3, "valid_funds": 6, "breadth_pct": 50.0},
  "topup": {"threshold_yi": 100.0, "threshold_source": "quant/config.json:topup_threshold", "excluded_periods": [], "sample_count": 4,
            "days": [{"trade_date": "2026-11-27", "net_flow_yi": 110.63}],
            "note": "托底日沿用主看板阈值口径的观察标签：配置基金单日份额净申购估算额超过阈值，不代表任何机构行为确认。"},
  "by_index": [
    {"index": "沪深300", "index_code": "000300", "fund_codes": ["510300", "159919"], "status": "ok",
     "latest_trade_date": "2026-12-15", "latest_net_flow_yi": 0.43, "net_flow_5d_yi": 4.0, "cumulative_5d_status": "ok"}
  ],
  "style_strength": {
    "benchmark": {"index_code": "000001", "index_name": "上证综指", "return_5d_pct": -0.33, "return_20d_pct": 1.2, "return_60d_pct": -6.63},
    "windows": [5, 20, 60],
    "groups": [
      {"style": "大盘", "index_codes": ["000300"], "return_5d_pct": -0.56, "relative_5d_pp": -0.23,
       "return_20d_pct": 0.37, "relative_20d_pp": -0.83, "return_60d_pct": -10.91, "relative_60d_pp": -4.28,
       "indices": [{"index_code": "000300", "index": "沪深300", "return_5d_pct": -0.56, "return_20d_pct": 0.37, "return_60d_pct": -10.91}],
       "status": "ok", "rank_5d": 2, "rank_20d": 3, "rank_60d": 1}
    ]
  }
}
```

- `coverage.configured=total=|D|` 以去重后全部配置基金为分母；`covered=with_share_series=|A|` 是其中确有份额序列的基金，直接本金计算范围 `S` 可比 `eligible`，`S\A` 才列 `missing`（有资格但缺份额），`D\S` 列 `not_in_direct_scope[]`，不混在一起。`total` / `covered` 不以代理 ETF、非配置基金或超配权重计数；无 S 时按实际 `0/n` 解释配置覆盖。`with_latest_interval` 同样是序列存在性，持有当日有效读数另见 `trust`/对应规则。`covered<configured` 的文案只统计实际未覆盖者：`missing` 加上无份额序列的 `D\S`；`D\S` 中已有份额者计入 `covered`，但不进入直接合计。份额快照样本短由 `sample.short_sample` / `sample.notice` / `SHARE_SAMPLE_SHORT` 显式返回；短样本/桥接/不完整不冒充有效完整单日，单日有效计数与控制窗口不足区分。
- 净申赎估算：`net_flow_i,t = (S_i,t − S_i,prev) × C_i,t`（元 ÷1e8 为亿元，2 位小数）；`C` 用 `etf_daily.close` 近似净值，折溢价与费用未计，**不是官方申赎确认**。
- 快照区间：相邻快照日按基准指数交易日历计算 `span_days = #{d: prev < d ≤ day}`；`span_days=1` 才进 `daily`，`>1`（或 0）进 `bridged`（仅区间累计差额，永不进入累计/托底/广度/连续天数）。
- 份额可信度（逐区间，70% 规则）：同市场（代码以 `5` 开头为沪市，其余深市）两日都有快照且在 `etf_basic` 中的标的，`|Δ份额| < 1000` 份占比 ≥70% → 该市场 `stale`；无样本 → `unknown`；否则 `ok`。`trust.markets` 为最新区间的市场标记，`latest_pair` 为最新两快照日。
- `daily[]`：`complete = covered_funds == total_funds`；`trusted` = 配置基金所属市场全部 `ok`；`net_flow_yi` 仅当 `complete && trusted` 时给数值，否则 `null`；`status`：`ok`｜`stale`（完整但市场不可信）｜`partial`（覆盖不全）。`is_topup = span_days=1 ∧ 有效完整 ∧ net_flow_yi > threshold_yi ∧ 日期不在 excluded_periods`。
- `cumulative.5d/20d`：仅当最近 N 个交易日**每天**都有有效完整单日估算才返回数值（`status="ok"`，`window_start` 为窗口首日）；否则 `net_flow_yi=null`、`window_start=null`、`status="insufficient_history"`（窗口内含 stale 日时为 `"stale"`），并返回 `required_days`、`covered_days`（窗口内有效天数）、`observed_total_days`（全样本有效单日天数）。**不得用已有天数简单相加冒充 20 日累计。**
- `net_subscription_streak`：从最新交易日向前逐日检查 `F_d > 0`，遇 `F_d ≤ 0`、缺口或无效日即停（缺失日不跳过）；最新交易日无有效值 → `status="unavailable", days=null`；连续 0 日时 `days=0, from_date=null`。
- `breadth`：最新交易日有效时统计有效覆盖基金中 `S_t > S_prev` 的只数占比（1 位小数）；最新区间 stale → `status="stale"`、数值 null；无有效值 → `status="unavailable"`。
- `breadth` 只由实际当日可用完整估算的基金计数：`valid_funds` 是分母，`net_subscribe_funds` 是分子，不把缺失/不可信基金计入、不输出负广度。`sample.snapshot_dates` 为份额表日历快照数；`sample.valid_single_day_days` 为全部完整相邻单日的有效数，`sample.adjacent_single_day_intervals` 只作原始相邻区间诊断。20d 可用的 `covered_days` 只计最近要求交易日实际齐全的天数，不能套用全域 `valid_single_day_days`。
- `topup`：阈值读 `quant/config.json` 的 `topup_threshold`（亿元），剔除区间读 `topup_excluded_periods`；`sample_count = len(days)`；阈值不可得时 `threshold_yi=null, sample_count=0` + `TOPUP_THRESHOLD_MISSING`。口径为「配置基金单日估算净申赎超过阈值的观察标签」，scope 与 `/api/topup` 不同，两处互不替代。
- `by_index[]`：`latest_net_flow_yi` 为最新有效单日估算；`net_flow_5d_yi` 仅当该指数覆盖基金最近 5 个交易日全部有效齐全时给数值（`cumulative_5d_status="ok"`），否则 null + `insufficient_history`/`stale`；无有效值 `status="unavailable"`。
- `style_strength`：仅价格口径（`index_daily` 收盘价），不是资金流强弱。组为「大盘/中小盘/成长」三组固定返回（无持仓指数时 `status="empty"`、数值与 `rank_*` 为 null、`indices=[]`）；单指数 `R_k(N) = (P_{k,t}/P_{k,t−N} − 1)×100`（N ∈ {5,20,60}，以 as_of 为终点）；组收益 = 组内可得指数等权平均（原始收益求均值后再四舍五入）；基准为上证综指 `000001`；`relative_Nd_pp = 组收益 − 基准收益`；`rank_5d/20d/60d` 按对应窗口相对强弱降序（1 为最强，null 不参与排名）；基准缺数据时相对值为 null 并给 warning。
- `sample.valid_single_day_days` 为份额表中有效完整单日估算天数；`short_sample = valid_single_day_days < 20`。`20d.covered_days/20` 是要求窗口内的可用日数，可小于全局有效日数。桥接与不完整日期不计入有效单日合计/广度，缺规模时不给数字、不使用 0 冒充。`flows.presentation.reason` 与 `templates` 随 `summary_key` 描述缺数原因及自设阈值/判断默认阈值的来源，不把默认值说成用户规则。

#### `flows.etf_proxy`（场内 ETF 指数代理口径，0.3.0 t8 新增）

**用途与强制标注**：场外基金（ETF 联接/普通指数/指数增强/LOF/主动基金）没有日度份额，直接口径 `flows`（`configured_funds`）在纯场外配置下必然为 `partial`/全 `null`。为让阶段资金面仍可用，在 `flows` 下追加 `etf_proxy`：按持有基金跟踪的指数，用本地监测池中对应指数场内 ETF 的**真实份额变化**计算参考读数。它**不覆盖**直接口径字段，也不伪造场外基金份额。字段 `label`、`basis`、`notice` 与 warning `ETF_PROXY_CALIBER` 必须原样展示在代理数据旁，页面文案不得让读者误以为是场外基金真实申赎或账户数据。

```json
"etf_proxy": {
  "scope": "tracked_index_etf_proxy",
  "label": "场内 ETF 指数代理口径",
  "basis": "按你持有基金跟踪的指数（含主动基金手动指定的参考指数），用本地监测池中跟踪该指数的场内 ETF 的真实份额变化×当日收盘估算净申赎；优先核心池（grp=core），该指数没有核心池标的时用观察池全部；每只 ETF 只计一次。",
  "notice": "场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。",
  "status": "ok",
  "as_of": "2026-12-15",
  "valuation": "close",
  "valuation_label": "按估算日 ETF 收盘价近似净值（未扣费用；折溢价未计）",
  "indices": [
    {"index": "沪深300", "index_code": "000300", "style": "大盘", "weight_pct": 55.0, "pool": "core",
     "etf_codes": ["159919", "510300", "510310", "510330"],
     "etfs": [{"code": "159919", "name": "沪深300ETF嘉实", "grp": "core", "share_rows": 16, "share_start": "2026-11-16", "share_end": "2026-12-15", "status": "ok"}],
     "total": 4, "covered": 4, "with_share_series": 4, "missing": [], "insufficient_history": [], "status": "ok"}
  ],
  "etf_codes": ["159919", "159922", "510050", "510300", "510310", "510330", "510500", "512500"],
  "etf_count": 8,
  "sample": {"start": "2026-11-16", "end": "2026-12-15", "snapshot_dates": 16, "valid_single_day_days": 13, "required_for_20d": 20, "short_sample": true, "notice": "场内 ETF 指数代理口径：…仅反映所跟踪指数的场内 ETF，不代表你持有的场外基金真实申赎。"},
  "trust": {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": {"sh": "ok", "sz": "ok"}, "latest_pair": ["2026-12-14", "2026-12-15"]},
  "coverage": {"tracked_indices": 3, "indices_ok": 3, "indices_partial": 0, "indices_unavailable": 0, "proxy_etfs": 8, "with_share_series": 8, "with_history": 8, "with_latest_interval": 8, "missing": [], "insufficient_history": []},
  "daily": [
    {"trade_date": "2026-12-15", "net_flow_yi": -15.54, "span_days": 1, "covered_funds": 8, "total_funds": 8, "complete": true, "trusted": true, "is_topup": false, "status": "ok"}
  ],
  "bridged": [
    {"from_date": "2026-11-16", "trade_date": "2026-11-20", "net_flow_yi": 699.97, "span_days": 4, "covered_funds": 8, "total_funds": 8, "complete": true, "status": "ok", "note": "跨 4 个交易日的累计差额，不是单日流量，不参与单日/累计/托底判定。"}
  ],
  "cumulative": {
    "5d": {"status": "ok", "net_flow_yi": 36.05, "window_start": "2026-12-09", "window_end": "2026-12-15", "required_days": 5, "covered_days": 5},
    "20d": {"status": "insufficient_history", "net_flow_yi": null, "window_start": null, "window_end": "2026-12-15", "required_days": 20, "covered_days": 13, "observed_total_days": 13}
  },
  "net_subscription_streak": {"status": "ok", "days": 0, "from_date": null, "to_date": "2026-12-15"},
  "breadth": {"status": "ok", "trade_date": "2026-12-15", "basis": "proxy_etfs", "net_subscribe_funds": 3, "valid_funds": 8, "breadth_pct": 37.5, "net_subscribe_indices": 1, "valid_indices": 3},
  "topup": {"threshold_yi": 100.0, "threshold_source": "quant/config.json:topup_threshold", "excluded_periods": [], "sample_count": 2,
            "days": [{"trade_date": "2026-11-30", "net_flow_yi": 192.65}, {"trade_date": "2026-12-07", "net_flow_yi": 173.74}],
            "note": "托底日沿用主看板阈值口径的观察标签：代理 ETF 单日份额净申购估算额合计超过阈值，不代表任何机构行为确认，也不代表你持有的场外基金真实申赎。"},
  "by_index": [
    {"index": "沪深300", "index_code": "000300", "etf_codes": ["159919", "510300", "510310", "510330"], "pool": "core",
     "status": "ok", "coverage_status": "ok", "covered": 4, "total": 4, "missing": [], "insufficient_history": [],
     "latest_trade_date": "2026-12-15", "latest_net_flow_yi": 1.39, "net_flow_5d_yi": -1.94, "cumulative_5d_status": "ok",
     "net_flow_20d_yi": null, "cumulative_20d_status": "insufficient_history"}
  ],
  "warnings": [{"code": "ETF_PROXY_CALIBER", "level": "info", "scope": "flows:etf_proxy", "message": "…"}]
}
```

- 示例数值为 2026-12-15 实测（示例场外为主配置：110020/000961/163407/510300/001548/110003/000478 → 沪深300/上证50/中证500）。`indices`/`etfs`/`daily`/`bridged`/`by_index` 为节选，实现返回完整数组。
- **跟踪指数**：取 supported 基金映射到的 distinct 指数（`tracked_index` 与 `manual_proxy` 均计入；unsupported/未识别不计），顺序与 `exposure.by_index` 一致（暴露权重降序、同权重代码升序）；`weight_pct` 仅展示。
- **代理 ETF 选择**：本地 `etf_basic` 中 `index_name` 归一等于该指数的标的；优先 `grp="core"` 全部；该指数无 core 时用其余（watch）全部（`pool="watch_only"`）；都没有则 `pool="none"`、`etf_codes=[]`、`status="unavailable"`。跨指数取并集 `etf_codes` 去重，每只 ETF 只计一次。
- **逐指数覆盖 `indices[]`**：`etfs[]` 每只含 `share_rows`（份额快照行数）、`share_start/end`、`status`（`ok`：≥2 行；`insufficient_history`：仅 1 行；`missing`：0 行）；`covered` = 行数 ≥2 的只数，`total = len(etf_codes)`，`with_share_series` = ≥1 行的只数；`missing` / `insufficient_history` 为对应代码数组；`status`：`ok`（`total>0 ∧ covered==total`）｜`partial`（有部分份额数据）｜`unavailable`（无份额数据或无代理 ETF）。
- **合计 `daily[]`**：字段与直接口径对称；`covered_funds/total_funds` 为**代理 ETF 只数**（并集）。`complete = covered==total ∧ total>0`；`trusted` = 全部代理 ETF 所属市场 `ok`；`net_flow_yi` 仅当 `complete ∧ trusted` 时给数值，否则 `null`；`status`：`ok`｜`stale`（完整但市场不可信）｜`partial`（覆盖不全）。`is_topup = valid ∧ net_flow_yi > threshold_yi ∧ 不在 excluded_periods`。`bridged[]` 为 `span_days>1`（或 0）的区间累计差额，不参与单日/累计/托底/广度/连续天数。
- **不完整不冒充完整**：合计 `cumulative`（5d/20d）、`net_subscription_streak`、`breadth`、`topup` 只基于合计 `valid` 单日样本；任一跟踪指数覆盖不全（或并集有缺）时，合计单日全部 `null`/`partial`，累计 `insufficient_history`/`stale` + `null`，托底 0 条，广度/连续 `unavailable`。不得用覆盖完整的个别 ETF（如中证A500 的 159338）单独数据冒充该指数或合计的完整代理值。
- **`by_index[]` 按指数不互相阻塞**：每指数只取决于该指数自己的代理 ETF 是否齐全且市场可信。`status`：`ok`｜`partial`（该指数覆盖不全，数值 null）｜`unavailable`｜`stale`；`coverage_status` 为覆盖状态；`latest_trade_date/latest_net_flow_yi` 取该指数自己最近一个有效单日；`net_flow_5d_yi/net_flow_20d_yi` 仅当窗口内每个交易日该指数代理 ETF 都有效齐全才给数值（`cumulative_5d_status/cumulative_20d_status = "ok"`），否则 null + `insufficient_history`/`stale`。
- **`breadth`**：`basis="proxy_etfs"`；`net_subscribe_funds/valid_funds/breadth_pct` 为最新有效日代理 ETF 层面（份额增加只数/有效只数）；`net_subscribe_indices/valid_indices` 为有完整有效代理数据（`status="ok"`）的跟踪指数中当日代理 ETF 合计净申购的指数数/有效指数数（注明 n）。
- **`topup`**：阈值/剔除区间读 `quant/config.json`（与直接口径相同），但按**全部代理 ETF 合计单日估算净申赎**与阈值比较；scope 与 `/api/topup`（核心池）、直接口径（配置基金）不同，结果不可互相替代；`note` 明确不代表机构行为确认、也不代表场外基金真实申赎。
- **`sample`**：`valid_single_day_days` 为合计有效完整单日数；`notice` 含代理免责与样本不足提示；`short_sample = valid_single_day_days < 20`。
- **`status`（合计）**：`ok`（全部跟踪指数 `ok` 且至少一个合计有效单日）｜`partial`（有代理份额历史但覆盖不全，或仅跨期/stale 无有效单日）｜`unavailable`（无跟踪指数、无代理 ETF 或代理 ETF 均无 ≥2 行份额历史）。`unavailable` 时 `indices/daily/bridged/by_index=[]`、累计 `insufficient_history`/null、不报错；直接口径照常返回。
- **warnings**：`ETF_PROXY_CALIBER`（info，口径与免责）、`ETF_PROXY_COVERAGE_PARTIAL`（warn，列明覆盖不全的指数、`covered/total`、缺失/历史不足代码；或「暂无有效完整单日样本」）、`ETF_PROXY_UNAVAILABLE`（warn）、`ETF_PROXY_SAMPLE_SHORT`（info）、`ETF_PROXY_STALE`（warn）；同时写入 `etf_proxy.warnings[]` 与顶层 `warnings[]`。

#### `discipline[]`

```json
[
  {"kind": "deviation", "scope": "index", "index": "沪深300", "index_code": "000300", "status": "ok",
   "actual_pct": 40.0, "target_pct": 40.0, "deviation_pp": 0.0, "threshold_pp": 5.0,
   "message": "指数暴露「沪深300」实际 40.0%，自设目标 40.0%，偏离 0.00pp；用户规则：偏离绝对值达到 5.0pp 时复核。当前状态：未触发（用户自设规则）。"},
  {"kind": "drawdown_review", "scope": "holding", "fund_code": "510300", "index": "沪深300", "index_code": "000300", "status": "triggered",
   "metric": "drawdown_from_1y_high", "drawdown_pct": -21.11, "threshold_pct": 15.0,
   "message": "510300 跟踪的沪深300 距 1 年高点回撤 21.11%，达到用户自设复核阈值 15.0%。当前状态：触发（用户自设规则，仅陈述事实，不构成投资建议）。"},
  {"kind": "drawdown_review", "scope": "portfolio_proxy", "index": null, "index_code": null, "status": "triggered",
   "metric": "drawdown_from_1y_high", "drawdown_pct": -29.49, "threshold_pct": 15.0,
   "message": "组合指数代理距 1 年高点回撤 29.49%，达到用户自设复核阈值 15.0%。当前状态：触发（用户自设规则，仅陈述事实，不构成投资建议）。"}
]
```

- `kind="deviation"`（每个已解析且被持有的指数一条）：`deviation_pp = actual_pct − target_pct`（保留 2 位）；触发条件 `|deviation_pp| ≥ threshold_pp`（含等于）。状态优先级：未设 `targets` 或未设 `deviation_pp` → `not_configured`（容忍度缺失时仍返回 `deviation_pp` 数值但不判定）；已设容忍度但该指数无目标 → `not_evaluated`（`target_pct=null`、`deviation_pp=null`）；否则 `triggered` / `ok`（未触发）。
- `kind="drawdown_review"`：`scope="holding"` 对每只 supported 且指数已解析、1 年回撤可得的基金一条；`scope="portfolio_proxy"` 追加一条（代理不可得时 `status="not_evaluated"`、`drawdown_pct=null`）。触发条件 `−drawdown_pct ≥ threshold_pct`（含等于）；未设 `drawdown_review_pct` → `not_configured`；否则 `triggered` / `ok`。
- 回撤复核以跟踪指数（或组合指数代理）距 1 年高点回撤为代理，**未接入个人成本价与实际持仓市值，不计算个人账户持有收益回撤**；仅用户自设复核提醒，不是止损指令。
- 未配置 `policy` 时仍返回上述条目，状态均为 `not_configured`，不擅自填默认阈值。
- 每条 `message` 结构：「对象 + 事实读数 + 用户自设规则阈值 + 当前状态 +（用户自设规则，不构成投资建议）」。

#### `judgment`（判断支持，REVIEW_FIX_SPEC §1；纯新增）

```json
{
  "disclaimer": "以下档位、集中度结论与复核提示仅由公开数据与用户自设阈值按固定规则计算，是事实归纳与规则触发结果，不构成投资建议。",
  "method": {"valuation": "单指标：…", "concentration": "在已解析指数暴露上计算：…", "rebalance_review": "高于目标达阈值且（估值偏高或集中度偏高）→ 触发降低敞口复核；…"},
  "thresholds": {
    "valuation_low_pct": {"value": 30.0, "source": "default"}, "valuation_high_pct": {"value": 70.0, "source": "default"},
    "duplicate_exposure_review_pct": {"value": 50.0, "source": "default"}, "top1_review_pct": {"value": 50.0, "source": "default"}, "top3_review_pct": {"value": 80.0, "source": "default"}
  },
  "valuation": [
    {"index": "沪深300", "index_code": "000300", "tier": "neutral", "tier_label": "中性", "score": 0, "method": "pe_pb_score_sum",
     "basis": ["pe", "pb"], "missing": [],
     "pe": {"available": true, "percentile_pct": 33.3, "tier": "neutral", "tier_label": "中性", "reason": null, "current": 10.0, "source": "csindex_official", "as_of": "2026-12-15", "window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 3, "frequency": "daily"}},
     "pb": {"available": true, "percentile_pct": 50.0, "tier": "neutral", "tier_label": "中性", "reason": null, "current": 1.5, "source": "danjuan", "as_of": "2026-12-15", "window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 2, "frequency": "weekly"}},
     "thresholds": {"low_pct": {"value": 30.0, "source": "default"}, "high_pct": {"value": 70.0, "source": "default"}},
     "as_of": "2026-12-15", "message": "「沪深300」综合估值档位：中性。PE 分位 33.3%（中性）、PB 分位 50.0%（中性）；按可得指标打分求和为 0。阈值：偏低 ≤30.0%（默认）、偏高 ≥70.0%（默认）。分位为近 10 年可得历史的公开数据归纳，不构成投资建议。"}
  ],
  "concentration": {
    "status": "elevated", "status_label": "偏高", "reason": null,
    "metrics": {"duplicate_exposure_pct": 0.0, "max_duplicate_index_pct": null, "top1_index_pct": 60.0, "top3_index_pct": 100.0, "top3_indices": ["沪深300", "中证500"], "index_hhi": 0.52, "effective_n": 1.92, "coverage_pct": 100.0},
    "partial_coverage": false,
    "thresholds": {"duplicate_exposure_review_pct": {"value": 50.0, "source": "default"}, "top1_review_pct": {"value": 50.0, "source": "default"}, "top3_review_pct": {"value": 80.0, "source": "default"}},
    "triggers": [{"rule": "top1", "index": "沪深300", "index_code": "000300", "value_pct": 60.0, "threshold_pct": 50.0, "threshold_source": "default", "message": "第一大指数「沪深300」暴露 60.0%，达到复核阈值 50.0%（默认）。"}],
    "message": "集中度结论：偏高。触发原因：第一大指数暴露（沪深300 60.0% ≥ 50.0%，默认）；前三大指数合计 100.0% ≥ 80.0%（默认）。基于已解析指数暴露，覆盖 100.0%。"
  },
  "rebalance_review": {
    "note": "各指数条目相互独立，不汇总为单一组合方向；同一组合可能同时出现触发增加敞口复核与触发降低敞口复核的条目。",
    "items": [{"index": "沪深300", "index_code": "000300", "status": "decrease_review", "status_label": "触发降低敞口复核", "actual_pct": 60.0, "target_pct": 50.0, "deviation_pp": 10.0, "deviation_threshold_pp": 5.0,
               "valuation_tier": "neutral", "valuation_tier_label": "中性", "concentration_status": "elevated", "concentration_status_label": "偏高", "coverage_pct": 100.0,
               "thresholds": {"deviation_pp": {"value": 5.0, "source": "policy"}, "valuation_low_pct": {"value": 30.0, "source": "default"}, "valuation_high_pct": {"value": 70.0, "source": "default"}, "duplicate_exposure_review_pct": {"value": 50.0, "source": "default"}, "top1_review_pct": {"value": 50.0, "source": "default"}, "top3_review_pct": {"value": 80.0, "source": "default"}},
               "matched_rules": ["overweight_and_elevated_concentration"], "missing": [], "message": "指数「沪深300」实际暴露 60.0%，自设目标 50.0%，偏离 +10.00pp（偏离阈值 ±5.0pp，来源：policy.deviation_pp）；综合估值档位「中性」；集中度结论「偏高」（Top1 60.0%、Top3 100.0%、同指数重复暴露 0.0%，覆盖 100.0%）。按用户自设规则：高于目标达到偏离阈值且集中度偏高 → 触发降低敞口复核。当前状态：触发降低敞口复核（仅按用户自设规则生成的复核提示，不构成投资建议）。"}],
    "summary": {"total": 1, "increase_review": 0, "decrease_review": 1, "none": 0, "not_configured_target": 0, "insufficient_data": 0}
  }
}
```

- `thresholds`：五字段 `{value, source: "default"|"policy"}`，默认 30/70/50/50/80；policy 显式合法值（含等于默认）标 `policy`，缺省/null 标 `default`。`config.policy` 五键回显用户输入（null/数值），不回显默认值。
- `valuation[]`：顺序同 `exposure.by_index`；`tier ∈ low/neutral/high/insufficient`，`tier_label ∈ 偏低/中性/偏高/数据不足`；单指标 `pe`/`pb` 含 `available/percentile_pct/tier/tier_label/reason/current/source/as_of/window`，`reason ∈ value_missing/percentile_missing|null`；综合方法 `pe_pb_score_sum`：仅可得指标计分（偏低 -1/中性 0/偏高 +1），`score ≤ -1 → low`、`=0 → neutral`、`≥ +1 → high`、无可得指标 `score=null/tier=insufficient`；`basis` 与 `missing` 互斥且并集恒为 `["pe","pb"]`；`as_of` 取可得指标最大值，全不可得为 null；缺失不按 0/50 代入。
- 默认展示固定方法键、权重/缺失处理；每张综合卡回传实际 `method`（`pe_pb_score_sum`），缺失/未知显示方式不借用已知方法。集中度只对应已解析指数暴露阈值、复核读目标与估值和集中度，方法说明与 `method_ids` 是规则身份，前端仅负责颜色/文字展示。任何阈值/判断命中只是事实与自设规则状态，不输出交易指令或收益预测。
- `concentration`：`status ∈ normal/elevated/unevaluated`，`status_label ∈ 正常/偏高/未评估`；`metrics` 字段 `duplicate_exposure_pct/max_duplicate_index_pct/top1_index_pct/top3_index_pct/top3_indices/index_hhi/effective_n/coverage_pct`（与 `exposure.concentration` 同口径，未识别权重不进分母；重复触发按单指数 `weight_pct ≥ duplicate_exposure_review_pct`，非合计）；`triggers[].rule ∈ duplicate_index/top1/top3`（顺序 duplicate→top1→top3，含等号容差 1e-9；top1 带指数，top3 的 index/index_code 为 null）；`resolved_weight_pct=0` → `unevaluated`、`reason="no_resolved_exposure"`、metrics 数值 null、`partial_coverage=false`；`coverage_pct<100` 且可评估 → `partial_coverage=true`，message 注明「仅基于已解析指数暴露（覆盖 X%），未解析权重不计入分子与分母，结论不代表整体组合」，顶层附 `JUDGMENT_COVERAGE_PARTIAL`（warn，scope `judgment:concentration`）。
- `rebalance_review`：`items[]` 对每个已纳入持有指数（顺序同 by_index）；`status/status_label` 五状态：`increase_review`/触发增加敞口复核、`decrease_review`/触发降低敞口复核、`none`/无规则触发、`not_configured_target`/未配置目标、`insufficient_data`/数据不足；`matched_rules` 取值 `overweight_and_high_valuation`（R1：`D ≥ +T_dev` 且估值偏高）、`overweight_and_elevated_concentration`（R2：`D ≥ +T_dev` 且集中度偏高）、`underweight_low_valuation_normal_concentration`（R3：`D ≤ −T_dev` 且估值偏低且集中度正常），按 R1、R2、R3 顺序；命中 R1/R2 → decrease_review，否则 R3 → increase_review，否则 none。判定顺序：无目标 → `not_configured_target`（`target_pct/deviation_pp=null`、`missing=[]`、不做个性化方向判定）；目标存在但缺 `deviation_pp`（T_dev 未配置）/`valuation`（综合 insufficient）/`concentration`（unevaluated）→ `insufficient_data`，`missing[]` 按此顺序列出全部缺失项且不输出方向；输入齐全才按规则判定（含等号，`T_dev>0` 使 R1/R2 与 R3 互斥）。`thresholds.deviation_pp` 未配置时 `{value:null,source:null}`、`deviation_threshold_pp=null`；其余五项来源 default/policy。`summary` 恒含六键且状态计数之和=total。`partial_coverage=true` 的 increase/decrease 文案在「覆盖 X%」后加注「集中度仅基于已解析指数暴露」。
- 合规文案：`judgment.disclaimer`、`rebalance_review.note` 与 `method` 为固定文案；所有 message 由后端模板生成，仅陈述档位/规则命中复核状态，不输出买卖指令或收益预测。禁用词扫描：除固定短语「不构成投资建议」外，`judgment` 下所有面向用户字符串去空白、大小写不敏感后不得含：建议买入/建议卖出/买入建议/卖出建议/建议加仓/建议减仓/建议调仓/建议持有/加仓/减仓/买入/卖出/推荐/应买/应卖/目标价/仓位建议/抄底/逃顶/必涨/稳赚/看多/看空。

### 13.3 POST /api/longterm/refresh

无请求体。启动后台刷新任务（与 `python -m ingest.longterm_refresh` 同一实现，先获取文件锁 `data/longterm_market.json.lock`；只写 `data/longterm_market.json` 与 `data/longterm_refresh_status.json`，不写 `data/dashboard.db`）。
过应用写闸门后才进入此路由：`local` 需真实回环来源，`trusted_proxy` 还需已配置的独立写口令及有效 `X-Longterm-Write-Session`；`off` 或不支持的策略为 403 `WRITE_DISABLED`。长期台会话只绑定此 `POST` 方法与 `PUT /api/longterm/config`，不是通用写入凭据；失败不进入路由、不创建任务或临时缓存。

```json
{"ok": true, "started": true, "message": "正在刷新长期持有数据（基金元数据 / 估值 / 成分 / 持仓）…", "status_url": "/api/longterm/refresh/status"}
```

已有刷新在跑（本进程或采集进程持锁）：HTTP 200 `{"ok": true, "started": false, "message": "已有刷新任务在运行", "status_url": "/api/longterm/refresh/status"}`。启动失败（线程异常等）：500 `{"detail": "刷新任务启动失败：…"}`。配置非法/为空时任务会快速失败并在 status 中给出 `ok=false` 与原因，不写缓存、不 5xx。

### 13.4 GET /api/longterm/refresh/status

```json
{"running": false, "started_at": "2026-12-16T11:15:00+08:00", "finished_at": "2026-12-16T11:15:12+08:00",
 "ok": false, "partial": true, "cache_written": true, "errors_count": 2,
 "message": "已刷新（部分源失败，旧缓存已保留或缺口已标注）：基金元数据 6/6；估值 5/5；成分权重 4/5；基金重仓 6/6；国债 19 页；失败 2 项",
 "cache_mtime": "2026-12-16T11:15:12+08:00"}
```

- 字段：`{running, started_at, finished_at, ok, partial, cache_written, errors_count, message, cache_mtime}`（锁冲突另含 `busy: true`）。进程内状态与状态文件合并时补齐 `partial`/`cache_written`/`errors_count`；旧状态文件缺字段按 `false`/`0` 容错。
- 语义（REVIEW_FIX_SPEC §4.4）：全量成功（无失败项且缓存已写）`ok=true, partial=false, cache_written=true, errors_count=0`，message 为 `已刷新：基金元数据 x/N；估值 x/N；成分权重 x/N；基金重仓 x/N；国债 …`；部分失败但缓存已原子写入（失败键沿用旧值或标注缺口）`ok=false, partial=true, cache_written=true, errors_count=len(errors)`，message 为 `已刷新（部分源失败，旧缓存已保留或缺口已标注）：…；失败 N 项`；致命失败（配置非法/空配置/写缓存失败/异常）`ok=false, partial=false, cache_written=false, errors_count=0`，message 为 `刷新失败：…（旧缓存保留）`。`ok` 仅表示「无失败项」，不再表示进程跑完。摘要成功计数只计本次成功（沿用旧缓存/失败/合法未覆盖均不计）。
- 从未刷新过：`running=false, started_at=null, finished_at=null, ok=null, partial=false, cache_written=false, errors_count=0, message="尚未刷新", cache_mtime=null`（缓存文件不存在时 `cache_mtime=null`）。
- 有效映射计划为空（例如 F10 元数据全部不可信）时不请求指数级数据、不请求基金重仓、不沿用任何旧重仓，也不为这些未发起的来源写 `errors`/`not_covered`；摘要按配置基金数展示「基金元数据 0/N；基金重仓 0/N」。这是刷新范围收窄，不把未抓取伪造成成功。
- CLI `python -m ingest.longterm_refresh`：`ok=true` 退出码 0；部分失败或致命失败退出码 1（stdout 仍打印摘要，errors 写入缓存）。
- 前端每 2 s 轮询，单次状态请求超 180 s 视为异常并提示稍后重试。先报告刷新终态（全量成功；或部分源失败且 `cache_written=true`）；再独立发起 overview 重读。重读失败或无法启动时保留旧画面、旧时点与草稿并给单独的错误提示，不能误报为取不到刷新状态、仍显示上一条「刷新完成」提示，或在未实际读到新数据时声称页面已更新。正在编辑写入或其他操作占用重读时提示需手动重新加载；失败后的重试只读取总览，不重复写缓存或启动刷新。
- 编辑抽屉可见时自动重读会跳过，toast 明确「旧读数仍保留，关闭编辑或等待加载后手动重试」；不把旧画面说成已更新。渲染阶段抛错时从待提交快照恢复 `state` 与关键 DOM 可见性，不留下半更新画面；`vm.abort` 的回滚基线取自 `vm.pending.prior`，不从没有该字段的失败记录中取值。

### 13.5 缓存文件 `data/longterm_market.json`（采集侧写、服务端只读，已 gitignore）

```jsonc
{
  "schema_version": 2,
  "fetched_at": "2026-12-16T11:15:00+08:00",
  "config_fingerprint": "lm-config-v3:<64 位小写 sha256>",
  "funds": {"510300": {"name": "沪深300ETF华泰柏瑞", "type": "指数型-股票", "tracked_index_raw": "沪深300指数",
                        "index": "沪深300", "index_code": "000300", "fetched_at": "…", "source_url": "…"}},
  "csindex": {
    "valuation": {"as_of": "2026-12-15", "items": [{"indexName": "沪深300", "pe": 14.07, "peg": 13.16, "pb": 1.31, "dp": 2.92, "tradeDate": "2026-12-15"}]},
    "pe_history": {"000300": {"as_of": "2026-12-15", "points": [["2011-06-28", 14.32]]}},
    "top10": {"000300": {"as_of": "2026-12-15", "top10_sum_pct": 20.92, "stocks": [{"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 4.09, "industry": "主要消费"}]}}
  },
  "danjuan": {"as_of": "2026-12-15", "current": {"000300": {"danjuan_code": "SH000300", "pe": 13.1785, "pb": 1.367, "yeild": 0.0296, "roe": 0.1037}},
              "pe_history": {"399006": {"as_of": "2026-12-15", "points": [["2016-12-15", 42.4901]]}},
              "pb_history": {"000300": {"as_of": "2026-12-15", "points": [["2016-12-15", 1.4714]]}}},
  "treasury": {"as_of": "2026-12-15", "points": [["2002-01-04", 3.2096], ["2026-12-15", 1.501]]},
  "fund_holdings": {"510300": {"report_date": "2026-09-30", "top10_weight_pct": 22.51, "stocks": [{"rank": 1, "code": "300308", "name": "中际旭创", "weight_pct": 3.56}]}},
  "errors": [{"source": "danjuan_current", "target": "-", "category": "business_code",
              "message": "蛋卷当前估值业务码异常：result_code=300001 message='请重新登录'；沿用旧缓存（as_of 2026-11-28）", "carried": true}],
  "not_covered": [{"source": "csindex_top10", "target": "399006", "reason": "code=200 且 weightList 为 null/空（数据源明确未覆盖）"}]
}
```

- 采集侧逐键容错（REVIEW_FIX_SPEC §4.3）：`errors[]` 只记录失败，元素 `{source, target, category, message, carried}`；`category` ∈ `transport`/`empty_response`/`invalid_json`/`rate_limited`/`business_code`/`invalid_structure`/`invalid_value`/`invalid_metadata`/`unresolved_index`；`message` 带可诊断事实并追加 `；沿用旧缓存（as_of/report_date/fetched_at <原时间>）` 或 `；无旧缓存可沿用`；`carried` 表示是否实际沿用旧值。`not_covered[]` 记录合法未覆盖 `{source, target, reason}`（如中证 `pe_history` `data=[]`、`top10` `weightList` 为 `null`/`[]`、蛋卷历史数组 `[]`、F10 持仓两年均无明细块），不进 `errors`、不影响 `ok`、不沿用旧键。`carried_from` 位置：`csindex.valuation`、`csindex.pe_history[code]`、`csindex.top10[code]`、`danjuan`（当前值整块沿用）、`danjuan.pe_history[code]`、`danjuan.pb_history[code]`、`funds[code]`、`fund_holdings[code]`、`treasury`；沿用值保持原始 `as_of`/`report_date`/`fetched_at`，多轮失败保留最初 `carried_from`；本次成功对象不携带 `carried_from`。旧缓存缺 `not_covered`/`carried_from` 按空兼容读取。读取侧由 `meta.market_cache.carried` + `CACHE_CARRIED` 呈现。
- 写入方式：先写 `data/longterm_market.json.tmp`，fsync 后 `os.replace` 原子替换。刷新状态写 `data/longterm_refresh_status.json`（同为原子写）。
- 指纹 v3（`CONFIG_FINGERPRINT_VERSION="lm-config-v3"`）在读取侧与刷新侧由同一 `_finance_mapping_plan` 生成：按基金代码排序，纳入有效映射（mode/code/index_code/注册表规范名）、全部配置基金的归一化权重比例（含不可信基金权重，以匹配基金 HHI 分母）、`policy.targets` 比例与五个生效判断阈值及来源。缺省权重与显式等权、权重整体同比例缩放等价；仅展示映射字段、名称、时间或显示舍入变化不改指纹，配置权重或政策语义变化必改。`schema_version` 仍为 2；旧 `lm-config-v2`/更早缓存可读可展示，但 `config_match=false` + `CACHE_CONFIG_MISMATCH`，需刷新建立 v3 匹配。
- 服务端对缺失字段按 null 处理；缓存缺失/损坏时估值与重叠降级，其余模块照常；`funds` 元数据不可信时仅展示不参与聚合（见 13.2）。

### 13.6 配置 `config/funds.json` 与错误码

完整 schema、校验规则与示例见 `docs/LONGTERM_SPEC.md` §1 与 README「长期持有参考台配置」；示例文件 `config/funds.example.json`。要点：

- `version`：键缺省允许并归一化为 1；键出现时必须是 JSON 整数 `1`（`type(v) is int and v == 1`，排除 bool）——`null`、`true`/`false`、`1.0`、`"1"`、`0`、`2` 等一律 422，detail 以 `config/funds.json 校验失败：version 若出现必须为整数 1…` 开头。
- `funds[].code` 必填 6 位数字字符串、不可重复；`weight` 全有或全无（全缺省 → 等权 `equal_default`，部分提供 → 422）；`index`/`index_code` 可选手动覆盖（两者冲突 → 422；只给无法解析的 `index` 且无 `index_code` → 422；只给非注册表 `index_code` 不升级为 422，但该基金 `unsupported` + `INDEX_UNSUPPORTED`、`mapping_mode=null` 不纳入）；对非指数型（主动）基金，`index`/`index_code` 表示用户显式指定的**参考指数**（须归一为注册表内指数，才会以 `mapping_mode="manual_proxy"` 纳入并给 `REFERENCE_INDEX_PROXY` 警告；不在注册表 → `unsupported` + `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`）；`policy.targets` 按 key 归一化到 100%，key 无法识别（含 `"999999"`）→ 422；`deviation_pp` 正数（pp）；`drawdown_review_pct` 正数且 ≤100（%）。`policy` 新增五个可选判断阈值：`valuation_low_pct`/`valuation_high_pct`（有限数、非 bool、`0..100`，缺省或 `null` 按 30/70，补默认后须 `low<high`）、`duplicate_exposure_review_pct`/`top1_review_pct`/`top3_review_pct`（有限数且 `0<v≤100`，缺省或 `null` 按 50/50/80）；显式非法值（负数、0、>100、字符串、bool、NaN/Inf、low≥high）一律 422，中文原因指明字段与范围；`policy` 未知字段继续忽略；仅设置任一判断阈值即 `configured=true`。
- 支持范围：只有元数据可信（F10 有效简称 + 非空非 `unknown` 类型）且映射到规范指数注册表（000300、000016、000905、000852、000510、000688、399006、000698、399673、000010、000018、399330、000906、000001）的条目以 `mapping_mode ∈ {tracked_index, manual_proxy}` 纳入聚合；元数据不可信/无有效简称/类型缺失（如 999999）一律 `type="unknown"`、`status="degraded"`、`supported=false`、`mapping_mode=null` 并排除全部聚合（配置/本地解析的指数仅展示）。示例 `config/funds.example.json` 以场外相关基金为主（110020、000961、163407、001548、110003、000478），保留 510300 作场内对照。示例配置中场外基金无本地 `etf_share` 数据 → `flows.coverage.missing` 列出、直接口径合计按覆盖不全降级为 null（如实暴露缺口，不是 0）；阶段资金面另见 `flows.etf_proxy` 场内 ETF 指数代理口径。
- 运行期文件 `config/funds.json` 已 gitignore；仓库仅提供示例。未知字段忽略。
- `GET /api/longterm/config` 与新客户端写接口（REVIEW_FIX2_SPEC §1.2）：响应增加不透明 `config_revision`（`cfg-v1:<sha256>`，来自文件字节；文件缺失为固定 `cfg-v1:missing`）并回发 `ETag`，`indexes` 不变，`resolution` 仅给自动解析只读派生（不回写草稿）。`PUT /api/longterm/config` 必须携带 `config_revision` 或 `If-Match`（兼容弱/强引号）；缺失/过期/两处不一致返回 409（`error.code=CONFIG_REVISION_REQUIRED|CONFIG_REVISION_CONFLICT`，带 `reason:"missing"|"stale"|"mismatch"`、最新 `config_revision`、最新 `config` 与 `indexes` 供差异确认；非法外部编辑的 `config=null`，均不自动写）；422 返回 `{"detail": "...", "error": {"code": "CONFIG_VALIDATION_FAILED"}}`。锁内重读比较后才原子替换；自动跟踪项不写 `index`/`index_code`；手动覆盖保留；恢复自动即删除该条两个显式键；损坏旧文件不被覆盖。
- 阶段资金面只读派生 `flows.presentation`（REVIEW_FIX2_SPEC §4）：`{primary, proxy_role, direct_role, basis, summary_key, reason_codes, reason, message, templates}`。`basis` 枚举 `offsite|onsite|mixed|unknown`：仅有可信场外配置→`offsite`（`primary=etf_proxy/proxy_role=primary/direct_role=supplementary`，`summary_key=offsite_proxy_primary` 或代理不可读时 `no_flow_data+proxy_not_readable`；即使直接有一笔完整单日仍以代理为主）；仅可信场内配置→`onsite`（直接可读时 `primary=direct/…/summary_key=onsite_direct_primary`）；**同时存在可信场内与场外配置→`basis=mixed`**（`primary=mixed/proxy_role=mixed_reference/direct_role=independent`，`reason_codes` 含 `config_role_mixed/config_role_offsite/config_role_onsite`；代理可读 `summary_key=mixed_proxy_reference`（直接不可读时加 `direct_not_readable`）；代理不可读单独降为 `no_flow_data+proxy_not_readable+reason`（即使直接可读也不升格为整体主读数，直接不可读再加 `direct_not_readable`））；均无确认证据→`unknown`（不硬称场外，代理仅 `supplementary` 参考）。`reason_codes`/`reason` 说明不可读原因，不篡改原金额/状态字段；`basis=mixed` 不再归入 `offsite`。原有 `flows.coverage`（configured/total/covered/eligible/missing/not_in_direct_scope/message）、`sample`（日历快照数/有效完整单日/相邻区间数分离）、`etf_proxy`（status/coverage等）字段保持兼容。
- `judgment` 在原有 `disclaimer`、`method`（估值/集中度/复核三段固定说明）、`thresholds`（每项 `{value, source: policy|default}`）基础上增加 `method_ids`（`valuation=pe_pb_score_sum`、`concentration=resolved_index_concentration_thresholds`、`rebalance_review=target_deviation_valuation_concentration`）与 `notes`；每张估值卡带 `method`，集中度/复核子块带 `method` 与 `disclaimer`；不输出颜色/买卖建议（颜色由前端语义命名空间决定）。
- 写权限（captain t3 裁定）：`GET /api/longterm/write_policy` 返回 `{policy, writable, requires_password, session_ttl_seconds, session_header, password_header}`（不含任何 secret）；`POST /api/longterm/write_session` 仅 `trusted_proxy` 模式用 `X-Longterm-Write-Password` 换取短期内存 lease（`{ok, lease, expires_in, session_header}`，TTL 300s）。`local`（默认）：仅回环 peer+回环 Host，既有 `POST /api/watchlist`、`PUT /api/longterm/config`、`POST /api/longterm/refresh` 均放行，无需长期台写口令（config 仍需 `config_revision`）。`trusted_proxy`：所有非只读先验固定 peer（`LONGTERM_TRUSTED_PROXY_IPS`）+ 内部令牌（`LONGTERM_PROXY_TOKEN`）；`POST /api/watchlist` 兼容放行，不要求长期台会话、也不因缺 `LONGTERM_WRITE_PASSWORD` 被阻断；长期台 `PUT config`/`POST refresh` 必须有独立写口令且有效 `X-Longterm-Write-Session`（缺写口令 fail-closed 403 `WRITE_DISABLED`，租约无效 403 `WRITE_SESSION_INVALID`，口令错 401 `WRITE_AUTH_FAILED`）；未知非只读路由 403。`off`：所有非 GET/HEAD/OPTIONS（含 watchlist/config/refresh）403 `WRITE_DISABLED`。

| 场景 | HTTP / 行为 |
| --- | --- |
| `config/funds.json` 不存在或 `funds=[]` | 200，`state="empty_config"`（`CONFIG_MISSING` / `CONFIG_EMPTY`） |
| JSON 语法错误 / code 非法 / 重复 / weight 部分提供 / index 冲突 / policy 非法 / `version` 出现但非整数 1（含 `null`） | 422 `{"detail": "config/funds.json 校验失败：<中文原因>"}`，不返回半成品；`version` 非法 detail 以 `config/funds.json 校验失败：version 若出现必须为整数 1…` 开头 |
| `policy` 判断阈值非法（`valuation_low_pct:80` 与默认 high 冲突、low≥high、负值、>100、字符串/bool、重复/Top1/Top3 为 0、NaN/Inf） | 422 `{"detail": "config/funds.json 校验失败：policy.<字段> 若提供必须…"}`，detail 指明字段与期望范围；不静默回落默认值；显式 `null` 合法并按默认生效（`source="default"`） |
| 单条基金元数据不可信或未知代码（无有效简称/类型缺失或 unknown，含 999999） | 200，该基金 `type="unknown"`、`status="degraded"`、`supported=false`、`mapping_mode=null`（权重进未识别、不参与任何聚合、不伪造）+ `METADATA_MISSING`；本地池回退加 `METADATA_FALLBACK_LOCAL`（仅展示）；配置 `index`/`index_code` 加 `INDEX_OVERRIDE_IGNORED`（仅展示）；解析代码不在注册表加 `INDEX_UNSUPPORTED`；不输出 `FUND_TYPE_UNSUPPORTED`/`INDEX_UNRESOLVED`，也不标成 `ok`/`tracked_index`；其余正常 |
| 基金重仓缓存值域异常（旧版错列数据等） | 200，该基金不进入 `fund_top10.funds`、不参与重叠，列入 `uncovered_fund_codes` 与 `invalid_fund_codes`/`invalid_holdings`（含原因）+ `FUND_HOLDINGS_INVALID`（warn）；异常数值不作为权重输出，其余基金照常 |
| 指数型-股票（含场外 ETF 联接/普通场外指数/指数增强/LOF）且元数据可信、指数在注册表内 | 200，`supported=true`、`status="ok"`、`mapping_mode="tracked_index"`，正常参与全部聚合；非场内 ETF 的指数基金附 `INDEX_FUND_PROXY_CALIBER`（info）口径说明 |
| 指数型基金元数据可信但配置/解析 `index_code` 不在注册表（如 `999999`） | 200，`supported=false`、`status="unsupported"`、`mapping_mode=null` + `INDEX_UNSUPPORTED`（warn），`index/index_code` 仅展示；不进入任何聚合，权重入 `unresolved_weight_pct` |
| 指数型基金元数据可信、跟踪标的文本无法归一 | 200，`supported=false`、`status="degraded"`、`mapping_mode=null`、`index_code=null` + `INDEX_UNRESOLVED`（warn），不进入聚合 |
| 配置 `index:"沪深300"`+`index_code:"999999"` 冲突 / 只给无法解析 `index` / `policy.targets` 未知 key（如 `"999999"`） | 422 `ConfigError`（冲突时 detail 含 `INDEX_OVERRIDE_CONFLICT`） |
| 单条基金非指数型且未手动指定参考指数 | 200，该条 `status="unsupported"`、`mapping_mode=null` + `FUND_TYPE_UNSUPPORTED`，不计入聚合（权重进未识别），其余正常 |
| 主动基金手动指定参考指数（已支持映射内） | 200，`supported=true`、`status="ok"`、`mapping_mode="manual_proxy"` + `REFERENCE_INDEX_PROXY`（warn）；按参考指数参与暴露/估值/回撤/纪律，实际季报重仓仍参与 `fund_top10` |
| 主动基金手动参考指数不在规范注册表内（如 `index_code:"999999"`） | 200，仍 `status="unsupported"`、`mapping_mode=null` + `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`（均 warn；旧 `PROXY_INDEX_UNSUPPORTED` 已废弃），`index_code` 仅展示 |
| 缓存缺失/损坏/过期/指纹不匹配/含沿用旧值 | 200，对应字段 null/`unavailable`/`partial`（或实际在用旧值） + `CACHE_MISSING`/`CACHE_STALE`/`CACHE_CONFIG_MISMATCH`/`CACHE_CARRIED`，不 5xx；仅本次结果实际用到的旧缓存进 `meta.market_cache.carried` |
| 未知路由/方法 | 认证放行后由路由返回 404/405；`trusted_proxy` 的未知**非只读**请求、或错误的写方法组合未获授权时由写闸门返回 403（`WRITE_SESSION_INVALID` / `WRITE_FORBIDDEN`），不能用合法长期台会话探测/绕过 |

#### 13.6.1 编辑与写权限接口

- **`GET /api/longterm/config`**：读保存配置（去除未知字段，**不**把自动派生的 `index` / `index_code` 写入保存值）、`policy` 原值、兼容的 `version:1`、`config_revision`、`indexes[]` 注册表与 `resolution[]`（每基金只读解析；失败可 `null`，不是用户选择）、`path`。发 `ETag: "<config_revision>"`，带 `Cache-Control: no-store`。文件不存在为稳定 `cfg-v1:missing` 和可保存的空草稿，不把「已有空文件」误判为缺失；坏文件 422，读权限/IO 错误不伪造空配置。GET 不受长期台写策略阻断，但部署网关的普通入口保护（BasicAuth）仍生效。
- **`PUT /api/longterm/config`**：请求 `{config_revision?, config: {version:1, funds:[], policy?}}`，也接受 `config_revision` + 直接 `config` 字段的主体；使用 `If-Match` 时接受强/弱 ETag 引号，也兼容头部版本；同时给 JSON 与头但不同值返回 409 `CONFIG_REVISION_CONFLICT`（`reason:"mismatch"`），`If-Match:*` 不作为版本证据。409 均返回机器码、`reason`（缺失 `missing` / 过期 `stale` / 两处不同 `mismatch`）、最新 `config_revision`、最新可读 `config` 与 `indexes`，外部编辑非法时 `config=null`；页面不得自动把最新修订写回草稿。返回 `{ok:true,config,config_revision,path,message}`，附标准 `ETag`；写失败保留原文件与旧版本，无成功假象。`config.policy` 保持保存值/合法结构，未给时不得默认生成或丢弃原 policy；版本或字段错误由独立错误类型返回（无副作用）。合法修订与 `funds` 均为空可达，不能把空数组误当作「重置现有配置」。服务端支持单进程单写者，不能假定多实例共享锁；外部编辑或另一写者使修订过期，必须重新核对，不能盲存。
- **`GET /api/longterm/fund_lookup?code=NNNNNN`**：输入 6 位数字代码，上游 F10 查询只读返回 `{code,name,type,tracked_index_raw,kind,index,index_code}`；`kind` 为 `index` / `active`。主动基金自动识别只供推荐展示，未写 `index/index_code` 前不承诺纳入聚合。非 6 位代码 400、上游没有有效名称/类型 404、上游失败 502；不改持久配置，不把猜测写入草稿。
- **`GET /api/longterm/write_policy`**：响应 `{policy,writable,requires_password,session_ttl_seconds,session_header,password_header}`（当前策略枚举、当前请求可用写能力、是否需要独立口令、会话 TTL 与自定义头名）；不回传口令、令牌、lease。能力值会按**实际请求入口**变化：反向代理转发的 `local` 看到只读；`trusted_proxy` 缺伪令牌/写口令/对端不匹配时 `writable=false`。前端不能仅凭已知 `policy` 推断可写，读不到有效能力时保守只读。
- **`POST /api/longterm/write_session`**：只适用于 `trusted_proxy`；先验固定 peer+内部令牌，再以 `X-Longterm-Write-Password`（独立写口令）鉴权。成功 `200` 返回 `{ok:true,lease,expires_in,session_header}`，`Cache-Control: no-store`，TTL 300 秒；lease 仅在这个进程内存校验，重启或到期失效，不能代替原始口令入口认证。Caddy 与前端不得将密码/会话用 query 参数、日志/遥测或持久化存储传递。写口令错/未带 401 `{"detail":"写口令不正确","error":{"code":"WRITE_AUTH_FAILED"}}`；该模式下未受信来源 403 `WRITE_FORBIDDEN`、写能力关闭 403 `WRITE_DISABLED`。`local` / `off` / 不支持的策略拒绝签发（403 `WRITE_DISABLED`），不会把口令降级升级为可写。写操作以 `X-Longterm-Write-Session: <lease>` 发送，只有长期台的 `PUT config` 与 `POST refresh` 可凭它通过。
- **应用配置**：`LONGTERM_WRITE_POLICY=local` 是未设时的默认，要求实际 peer `127.0.0.1`/`::1` 且 Host 主名为 `localhost`/`127.0.0.1`/`[::1]`，不需额外写口令；`off` 对所有非只读（含既有自选写） 403 `WRITE_DISABLED`，无凭据可开启；`trusted_proxy` 要求 `LONGTERM_TRUSTED_PROXY_IPS` 逗号分隔的固定实际对端 IP、常量时间校验的 `LONGTERM_PROXY_TOKEN` 与请求自带 `X-Longterm-Proxy-Token` 一致，长期台还需 `LONGTERM_WRITE_PASSWORD` 已配置。在可信入口上 `POST /api/watchlist` **兼容放行**、沿用入口 BasicAuth，不索取长期台 lease、也不因长期台缺写口令被阻断；这是明确残余风险，不作为长期台写授权。其它非 GET/HEAD/OPTIONS 的未知/治理写路由在 trusted_proxy fail-closed，即使带合法长期台会话也返回 403 `WRITE_SESSION_INVALID`（全局 dispatcher 未公开写路由时可按路由层 404/405，但不可由此进入写路由）；`off` 一律先拒写。以上均不接受客户端自填 `X-Forwarded-For` / `Origin` 当作授权；Caddy 对非长期台路径剥离三组同名头，长期台前缀路径用受信内部令牌覆盖客户端自带的 `X-Longterm-Proxy-Token`，并透传写口令/写会话头供应用校验。
- **错误与草稿**：401 只给口令/鉴权失败，403 区分只读、来源或会话不合法；缺失/冲突修订号是 409、内容非法是 422，它们都不得把写权限失败误说成配置损坏。未知本地/代理错误不得切成可写。页面仅从内存恢复租约；跨站写入不能凭入口品牌/BasicAuth 自动完成，密码和租约均不应写 URL、服务器日志或浏览器持久存储。

### 13.7 合规与文案约束

- 固定免责声明（`disclaimer`，页面页头/页脚同时出现）：「本页仅基于公开数据做事实监测与用户自设规则提示，不构成投资建议，也不代表任何机构持仓或交易确认。」
- `discipline[].message` 禁止出现：建议买入、建议卖出、买入建议、卖出建议、建议加仓、建议减仓、目标价、仓位建议、抄底、逃顶、必涨、稳赚，以及带「建议」的买卖/调仓祈使句。允许中性状态名「触发 / 未触发 / 未配置 / 未评估」与用户规则标签；「触发」只代表用户自设规则条件成立。
- 后端不生成任何交易指令；「托底日」只是配置基金单日估算净申赎超过自设阈值的观察标签，不代表任何机构行为确认。
- 验收测试：`python scripts/test_longterm.py` 含禁用词扫描与真实库只读对账（库文件 sha256 前后一致）。

## 14. 本次运行的历史快照（只读接口）

两个看板原有读取入口分别保存完整结果；没有新的写历史接口。只有页面默认读取的指标与规则、当时已有的缓存或刷新状态随记录保留，指定 `date` 的行情查询不替代实时快照。停服或重启不承诺恢复，旧存档不自动作为当前值、不使用后台任务猜测当时结论。

| 只读接口 | 返回 |
| --- | --- |
| `GET /api/history/market` | `{generation, snapshots}`；`identity` 区分行情与收盘复盘，摘要有 `id`、`observed_at` 和保存时业务标签。 |
| `GET /api/history/market/{snapshot_id}` | `{generation, snapshot, payload}`；`payload` 含当时 `overview/meta/compare/indices/topup/daily/categories/review/series`；`snapshot.context` 保留当时适用名单和规则等说明。指标不全或未就绪不记账，失败不覆盖已存成功记录。 |
| `GET /api/longterm/history` | 同样信封；`context` 记录配置口径、来源/刷新备注；`refresh.outcome` 可为 `ok`、`partial` 或 `cache_written`（尚未确认刷新失败时仅沿用缓存成功时的说明）。 |
| `GET /api/longterm/history/{snapshot_id}` | 同样信封；`payload` 为当时的完整总览，保留持仓权重、估值和判断阈值、原结论、风险及资金面读数。权重/政策/映射变化或来源缺口不同可追加，不因同一配置指纹替换旧内容。 |

列表和详情仅当前进程代次可读。未知、跨代或跨类型 ID 返回 404，损坏摘要或索引返回 503；成功的列表/详情和两类路径的 404/422 都带 `Cache-Control: no-store`。行情或长期未就绪/不完整时不保存；已保存的原数据、原状态、跨时点缺口提示原文不重算。页面回看时隐藏写入口、禁用刷新，轮询/切换不替换当前持仓或把历史模式当作授权；返回当前才恢复写能力，并重新读取当前数据（读取失败时显示错误，不把历史数字当成实时结果）。历史已写成功但读取失败或不完整时，可从列表重试读取原记录。选择后列表关闭，页头只读条保留；关闭列表不会中断读取或关闭已打开的历史视图，返回当前后以当前页数据重新渲染并恢复刷新与编辑。不要把浏览器本地历史与行情数据库/长期估值刷新缓存混为一谈。
