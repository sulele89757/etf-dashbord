# 接口契约（前后端唯一依据）

数据全部来自免费公开源，**不依赖 Tushare token**（详见 `docs/DATA_SOURCE.md`）。
本文件由后端维护，前端按此消费；任何字段增删必须先改本文件。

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
