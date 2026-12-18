# 长期持有参考台 · 需求规格、指标口径与数据源验证（LONGTERM_SPEC）

- 文档版本：v1.3（2026-12-16；t9 修复验收 F2/F4：§3.7 季报重仓按表头列名解析 + 严格值域校验 + 错误上报/旧缓存校验；§1.3 未知代码元数据可信度规则；§4.1 新增 `FUND_HOLDINGS_INVALID`；§4.2 `fund_top10.invalid_fund_codes/invalid_holdings`；§4.5 降级表）
- 文档版本：v1.2（2026-12-16；t8 新增 §2.5「场内 ETF 指数代理口径」`flows.etf_proxy` 与 §4.2 字段、warning code：场外基金配置下阶段资金面用所跟踪指数的场内 ETF 真实份额变化提供明确标注的代理参考，不覆盖直接口径）
- 文档版本：v1.1（2026-12-16；t5 修订 §1.3 类型兼容性、§1.4 示例配置、§4 的 `mapping_mode` 与新增 warning code：支持场外 ETF 联接/普通指数/指数增强/LOF，主动基金可手动指定参考指数作为 `manual_proxy` 代理纳入）
- 适用仓库：`etf-dashboard`（只读调研基线：`main` @ `94e0460`，调研开始时工作区无未提交改动）
- 本文用途：作为后端、前端并行实现的唯一需求与契约依据；实现时若与本文字段冲突，先修订本文再改代码。
- 合规底线：本页只做**公开数据事实监测**与**用户自设规则提示**，不构成投资建议，不做买入推荐、不做自动交易。
- 本轮不改应用代码；交付物为本文与 `config/funds.example.json`。

---

## 0. 目标、范围与结论摘要

在现有「国家队 ETF 资金监测看板」旁新增独立页面「长期持有参考台」：用户只在 `config/funds.json` 里维护基金代码（可选权重、跟踪指数覆盖、组合纪律规则），页面据此给出四类事实读数与一类自设规则状态：

| 能力 | 核心输出 | 数据基础 | 本轮结论 |
| --- | --- | --- | --- |
| ① 持仓穿透与重叠 | 基金→指数映射、按指数暴露、风格分组、同指数重复暴露、集中度；可选股票级重叠 | 配置 + 基金元数据 + 中证指数官方前十大权重 + 天天基金季报前十大重仓（增强、可降级） | 可做；股票级为「披露前十大」近似下界 |
| ② 估值与赔率 | PE(TTM)、PB、股息率、ROE、ERP=1/PE−10Y 国债收益率，及历史分位 | 中证指数官网 + 蛋卷基金估值中心 + 东方财富数据中心（中国债券信息网 10 年期国债） | 多数指数可做；分指数覆盖不均，缺口明确显示「暂无估值」 |
| ③ 回撤与风险 | 距 1/3 年高点回撤、全样本最大回撤、200 日均线偏离、20/60/250 日已实现波动率、组合指数代理回撤 | 本地 `data/dashboard.db` 的 `index_daily`（2023-10-09 至 2026-12-15，775 个交易日） | 全部基于本地库即可做 |
| ④ 阶段资金面 | 5/20 日累计净申赎、连续净申购天数、净申购广度、托底日时间线、风格相对强弱 | 本地 `etf_share`（仅 2026-11-16 至 2026-12-15，16 个快照日 / 13 个相邻单日区间）+ `etf_daily` + `index_daily` | 可做但**样本极短**：20 日累计当前必然不足，须显著标注 |
| ⑤ 纪律提醒 | 实际指数暴露 vs 自设目标偏离（pp）、距 1 年高点回撤是否达到自设复核阈值 | 配置 `policy` + 上文暴露/回撤读数 | 只输出「事实 + 用户自设规则 + 触发/未触发状态」 |

**不做**：基金费率/跟踪误差体检（留待第 5 项）、买入卖出推荐、目标价、仓位建议、自动交易、对基金实时持仓或「国家队」当前持仓的任何声称、个人账户成本/盈亏还原、对现有盘中看板行为与接口的改动。详见 §6。

---

## 1. 配置：`config/funds.json` schema

### 1.1 文件与生效方式

- 运行期配置文件：`config/funds.json`（用户自行创建；建议加入 `.gitignore`，与 `config/watchlist.json` 同处理）。
- 仓库提供示例：`config/funds.example.json`（本轮已交付，内容见 §1.4）。
- 文件不存在或 `"funds": []` → 页面进入**空配置引导**（API 返回 `state: "empty_config"`，HTTP 200），不报 5xx。
- 文件存在但 JSON 语法错误或 schema 校验失败 → HTTP 422，返回中文校验原因，不做部分猜测解析。
- 服务端每次请求按文件 mtime 读取最新配置；修改后刷新页面即生效（估值缓存是否覆盖新代码由 `longterm_refresh` 决定，缺缓存只影响对应读数的可用性，不阻塞页面）。

### 1.2 完整 schema

```jsonc
{
  "version": 1,                         // 可选；缺省允许并归一化 1；出现时必须为 JSON 整数 1（其余含 null 一律 422）
  "funds": [                            // 必填数组；[] 表示空配置（走引导态）
    {
      "code": "510300",                 // 必填，字符串，^\d{6}$；同一文件内不可重复
      "name": "沪深300ETF华泰柏瑞",      // 可选，手动名称覆盖（字符串）
      "index": "沪深300",               // 可选，手动跟踪指数名称覆盖
      "index_code": "000300",           // 可选，手动指数代码覆盖，^\d{6}$
      "weight": 30                      // 可选，相对仓位权重，有限正数
    }
  ],
  "policy": {                           // 可选；组合级用户自设规则
    "targets": {                        // 可选；按指数（key 为指数代码或规范指数名）的目标权重，相对数值
      "000300": 40,
      "000905": 20
    },
    "deviation_pp": 5,                  // 可选；再平衡偏离容忍度，正有限数，单位：百分点 pp
    "drawdown_review_pct": 15,          // 可选；回撤复核阈值，正有限数且 <= 100，单位：%
    "valuation_low_pct": 25,            // 可选；估值分位「偏低」上界，有限数 0..100，默认 30（null 按默认）
    "valuation_high_pct": 70,           // 可选；估值分位「偏高」下界，有限数 0..100，默认 70（null 按默认）；补默认后须 low < high
    "duplicate_exposure_review_pct": 50,// 可选；单一指数重复暴露复核阈值，有限数 (0,100]，默认 50
    "top1_review_pct": 50,              // 可选；Top1 指数暴露复核阈值，有限数 (0,100]，默认 50
    "top3_review_pct": 80               // 可选；Top3 指数暴露复核阈值，有限数 (0,100]，默认 80
  }
}
```

字段规则：

| 字段 | 必填 | 校验 / 语义 |
| --- | --- | --- |
| `version` | 否 | 键**缺省**允许（向后兼容早期只写 `funds` 的配置），归一化输出 `version: 1`；键**出现**时必须是 JSON 整数 `1`（`type(v) is int and v == 1`，先排除 bool）——`null`、`true`/`false`、`1.0`、`"1"`、`0`、`2` 等显式非法值一律 422，detail 以 `config/funds.json 校验失败：version 若出现必须为整数 1…` 开头（REVIEW_FIX_SPEC §5）。 |
| `funds` | 是 | 必须为数组；为空走空配置引导。每条必须是对象。 |
| `funds[].code` | 是 | 必须为 JSON 字符串且匹配 `^\d{6}$`；写成数字、字母、少于 6 位均 422。重复代码 422。 |
| `funds[].name` | 否 | 非空字符串；提供即最终展示名，优先级最高。 |
| `funds[].index` | 否 | 字符串；仅提供 `index` 时按内置别名表解析出规范名与指数代码；不能解析且未给 `index_code` → 422。对「指数型-股票」基金是手动覆盖跟踪指数；对非指数型（主动）基金表示用户显式指定的**参考指数**（`mapping_mode = "manual_proxy"`，须能归一为已支持指数才会纳入）。 |
| `funds[].index_code` | 否 | 6 位字符串；提供即视为手动覆盖跟踪指数（对主动基金为手动参考指数）。若同时提供 `index` 且两者解析结果不一致 → 422 `INDEX_OVERRIDE_CONFLICT`；只给 `index_code` 时格式合法即通过配置校验（不因非注册表代码升级为 422）。`index_code` 权威；若只给 `index_code`，规范名优先取内置指数注册表，非注册表代码则用 `index` 或代码本身作标签，风格归「未分类」。**最终是否纳入只由 `mapping_mode ∈ {tracked_index, manual_proxy}` 决定**：非注册表代码（如 `999999`）对指数型基金 → HTTP 200、`unsupported`、`mapping_mode=null` + `INDEX_UNSUPPORTED`；对主动基金 → HTTP 200、`unsupported`、`mapping_mode=null` + `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`（旧 `PROXY_INDEX_UNSUPPORTED` 已废弃）；均不进入任何聚合，`index`/`index_code` 仅作展示诊断（REVIEW_FIX_SPEC §3）。 |
| `funds[].weight` | 否 | 有限正数（`> 0`）。**全有或全无**：`funds` 非空时，要么所有条目都省略 `weight` → 等权（缺省）；要么所有条目都显式提供 → 按相对值归一化。只给一部分 → 422，避免静默用 1 补齐。 |
| `policy.targets` | 否 | 对象；value 为有限正数；key 可为 6 位指数代码或内置规范指数名。目标权重按所给 key 归一化到合计 100%。key 无法识别 → 422。未覆盖所持有的某个指数 → 该指数偏离为 `null`、状态 `not_evaluated` 并给出 warning（不报错）。 |
| `policy.deviation_pp` | 否 | 有限正数；单位百分点。缺省视为「未设置容忍度」，所有偏离项 `not_configured`。 |
| `policy.drawdown_review_pct` | 否 | 有限正数且 `<= 100`；单位 %（幅度，正数）。缺省视为「未设置回撤复核规则」，回撤提醒项 `not_configured`。 |
| `policy.valuation_low_pct` / `valuation_high_pct` | 否 | 有限数（非 bool、非 NaN/Inf、非字符串），`0 ≤ v ≤ 100`，缺省或 `null` 按默认 30 / 70 生效（`source="default"`）；显式合法值（即使等于默认）`source="policy"`。先各自补默认值再做交叉校验，必须 `low < high`，否则 422。 |
| `policy.duplicate_exposure_review_pct` / `top1_review_pct` / `top3_review_pct` | 否 | 有限数且 `0 < v ≤ 100`，缺省或 `null` 按默认 50 / 50 / 80 生效（`source="default"`）；显式合法值 `source="policy"`。非法值（非数/布尔/字符串/负数/0/越界/NaN/Inf）一律 422，不得静默回落默认。 |
| `policy.configured` | — | `targets` 非空，或 `deviation_pp`、`drawdown_review_pct`、上述 5 个阈值任一非 null → `true`（仅设置判断阈值也算已配置）。`config.policy` 原样回显用户输入（未设置/显式 null 均为 `null`，不注入默认值），生效值只放在 `judgment.thresholds`。 |
| 未知字段 | — | 忽略（便于后续扩展），不报错。 |

数值归一化（与 `weight_mode`）：

- 若 `funds` 所有条目均无 `weight`：每条 `weight_raw = 1`，`weight_mode = "equal_default"`，`funds[].weight_basis = "equal_default"`，页面必须明确标注「未配置权重，按等权展示」。
- 否则每条 `weight_raw = weight`，`weight_mode = "explicit"`。
- 归一化实际权重：`a_i = weight_raw_i / Σ_j weight_raw_j`；百分比 `weight_pct_i = 100 × a_i`。权重是用户自设的相对仓位，不是市值、不是金额、不是份额。
- 目标权重归一化：`target_pct_k = 100 × targets_raw_k / Σ_m targets_raw_m`。

### 1.3 仅填基金代码时的自动解析

**解析优先级（逐字段）**

| 字段 | 优先级（高 → 低） |
| --- | --- |
| `name` | 配置 `name` → 缓存中的天天基金 F10 简称（`<title>`）→ 本地 `etf_basic.name`（若该代码在现有监测池中）→ 代码本身（`name_source = "code_fallback"`） |
| `type` | 缓存中的 F10「基金类型」→ `"unknown"` |
| 跟踪指数 | 配置 `index_code`/`index` → 缓存中的 F10「跟踪标的」经别名归一 → 本地 `etf_basic.index_name` + `meta.index_map` → 未识别 |
| 风格 | 由规范指数名查后端静态风格表（§2.2）；未识别 → `未分类` |

> **单一规范源（t4 收敛）**：指数注册表、代码↔名称、风格分组与跟踪标的别名统一由 `ingest/indices.py` 维护与解析——`INDEX_MAP` 为 13 个监测池默认指数，`INDEX_REGISTRY` 额外含基准上证综指/000001（共 14 个支持指数）；`ingest/watchlist.py`、`ingest/build_db.py`（写入 `meta.index_map`）、`server/app.py`（`index_code_of`/自选添加猜测/指数列表）与 `server/longterm.py`（配置 targets、F10 跟踪标的、指数注册表校验）全部引用该模块，不再各自维护副本；新增支持指数只在该文件登记一次。

**F10「跟踪标的」→ 规范指数别名表**（实测 16 只 ETF 样本全部可归一，原始值会存入缓存便于排查）：

| F10 原始跟踪标的（实测） | 规范指数名 | 指数代码 |
| --- | --- | --- |
| 沪深300指数 | 沪深300 | 000300 |
| 上证50指数 | 上证50 | 000016 |
| 中证500指数 | 中证500 | 000905 |
| 中证1000指数 | 中证1000 | 000852 |
| 中证A500指数 | 中证A500 | 000510 |
| 上证科创板50成份指数 | 科创50 | 000688 |
| 创业板指数(价格) / 创业板指数 | 创业板指 | 399006 |
| 上证科创板100指数 | 科创100 | 000698 |
| 创业板50指数 | 创业板50 | 399673 |
| 上证180指数 | 上证180 | 000010 |
| 上证180金融股指数 | 上证180金融 | 000018 |
| 深证100指数(价格) | 深证100 | 399330 |
| 中证800指数 | 中证800 | 000906 |

匹配规则：先查精确别名表；未命中再用内置 13 个规范名的**最长关键词包含匹配**（必须先匹配「上证180金融」再匹配「上证180」）；仍未命中则保留 F10 原始文本为 `index`、`index_code = null`、`index_source = "unresolved"`，基金状态 `degraded`，页面提示可手动配置 `index_code`。不猜测、不用名称硬套一个代码。

**类型兼容性**（v1.1 修订：用户主要持有场外相关基金，不能只认场内 ETF）

> **口径以 REVIEW_FIX_SPEC §2/§3 为准（本小节已按该规格重写）**：旧版「类型未知仍按解析指数参与」「本地池回退仍可参与聚合」「临时 `supported=true` 仅靠 `index_code` 展示」等表述全部作废。

**元数据可信度（两道门槛同时满足才可信）**

1. `cache.funds[code].name` 是字符串，`strip()` 后非空且不等于 6 位基金代码本身；来源必须是 F10 缓存字段——配置 `name`、本地 `etf_basic.name` 或代码回退都**不能**让元数据变可信。
2. `cache.funds[code].type` 是字符串，`strip()` 后非空且不等于 `"unknown"`。

**纳入不变量（实现与测试都按此断言）**：`status == "ok"` ⇔ `supported == true` ⇔ `mapping_mode ∈ {"tracked_index","manual_proxy"}`；纳入时 `index_code` 必在规范指数注册表内（现有 14 个代码）。`supported` 语义为「当前是否以有效映射参与聚合」，不再表示「类型是否为指数型」。所有消费点（`_held_indices`、暴露、`duplicates`、`concentration`、估值、风险、`portfolio_proxy`、`overlap.stock_level.index_top10`/`fund_top10`、`flows` 直接口径与 `etf_proxy`、`discipline`、`judgment`、刷新 `needed_codes`）统一以 `mapping_mode ∈ {"tracked_index","manual_proxy"}` 为唯一纳入条件，不得只判 `supported` 或 `index_code`。

逐情形结果：

| 情形 | `supported` | `status` | `mapping_mode` | `index`/`index_code` 输出 | 聚合 | 基金级 warnings |
| --- | --- | --- | --- | --- | --- | --- |
| 元数据可信 + `type` 含「指数型-股票」+ 解析到注册表内指数 | true | `ok` | `tracked_index` | 解析结果 | 全部纳入 | 场外/联接/增强/LOF 仍给 `INDEX_FUND_PROXY_CALIBER`（info） |
| 元数据可信 + 指数型 + 跟踪标的无法归一（`index_code=null`） | false | `degraded` | null | 原文, null | 不纳入，权重入 `unresolved_weight_pct` | `INDEX_UNRESOLVED`（warn） |
| 元数据可信 + 指数型 + 解析/配置代码不在注册表（如 `999999`） | false | `unsupported` | null | 解析结果（仅展示/诊断） | 不纳入 | `INDEX_UNSUPPORTED`（warn） |
| 元数据可信 + 已知非指数型，未配置参考指数 | false | `unsupported` | null | null, null | 不纳入 | `FUND_TYPE_UNSUPPORTED`（warn） |
| 元数据可信 + 已知非指数型 + 配置参考指数在注册表内 | true | `ok` | `manual_proxy` | 参考指数 | 纳入（参考指数代理口径） | `REFERENCE_INDEX_PROXY`（warn） |
| 元数据可信 + 已知非指数型 + 配置参考指数不在注册表 | false | `unsupported` | null | 解析结果（仅展示） | 不纳入 | `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`（均 warn；旧 `PROXY_INDEX_UNSUPPORTED` 已废弃） |
| **元数据不可信**（无缓存条目 / 无有效简称 / 类型缺失或 `unknown`），无论本地池或配置能否解析指数 | **false** | **`degraded`** | **null** | 若有解析结果则保留（仅展示/诊断，可为 null） | **不纳入任何聚合** | `METADATA_MISSING`（warn）；本地池参与回退时加 `METADATA_FALLBACK_LOCAL`（info，仅展示）；配置了 `index`/`index_code` 时加 `INDEX_OVERRIDE_IGNORED`（warn）；若解析出的代码不在注册表再加 `INDEX_UNSUPPORTED`（warn） |

补充规则：

- **指数基金**：`type` 含「指数型-股票」的基金——场内 ETF、场外 ETF 联接（名称含「ETF联接/联接」）、普通场外指数、LOF、指数增强——一律按指数基金处理；只要元数据可信、跟踪指数（或手动覆盖的跟踪指数）归一为注册表内代码，即 `ok`/`tracked_index`，按跟踪指数口径正常参与全部聚合，不因名称含「联接/LOF/增强」或不是 ETF 而排除。场外/联接/增强/LOF 附 `INDEX_FUND_PROXY_CALIBER`（info）。**元数据不可信时绝不再按解析指数参与**。
- **非指数型基金**（股票型/混合型/债券型/货币型等）：默认 `unsupported`、`mapping_mode=null`、`index/index_code` 输出 null，`FUND_TYPE_UNSUPPORTED`；仅当元数据可信且配置显式填写注册表内 `index`/`index_code` 时才 `ok`/`manual_proxy` + `REFERENCE_INDEX_PROXY`。手动 `index` 无法解析且未给 `index_code` → 配置校验 422。
- **元数据不可信时不输出** `FUND_TYPE_UNSUPPORTED`、`INDEX_UNRESOLVED`、`INDEX_FUND_PROXY_CALIBER`、`REFERENCE_INDEX_PROXY`（这些属于「类型/代理已获采信」分支）。不可信条目仍出现在 `funds[]`（展示配置代码/展示名/权重/状态/warnings），但不进入 `exposure.by_index`、`duplicates`、`concentration`、`valuation`、`risk.indices`、`portfolio_proxy`、`overlap.index_top10`、`overlap.fund_top10`、`flows`、`discipline`、`judgment`；其权重只体现在 `exposure.unresolved_weight_pct` 与 `by_style`「未分类」残差（`fund_hhi` 也只统计已纳入基金）。`name` 展示优先级不变（配置 → F10 → 本地 `etf_basic` → 代码）；`index`/`index_code`/`index_source` 保留解析结果用于解释，不代表纳入。
- **`METADATA_MISSING`** message 写明：缺少有效基金简称或类型、元数据不可信、`mapping_mode=null`、不参与任何聚合、配置/本地解析的指数不生效。**`METADATA_FALLBACK_LOCAL`** 旧文案「已回退本地监测池」改为「仅用于展示，不参与聚合」。**`INDEX_OVERRIDE_IGNORED`** message：`配置的 index/index_code 因 F10 元数据不可信未生效，仅作展示；该基金 mapping_mode=null，不参与任何聚合。`
- **`999999` 作为基金代码**：F10 页面只有类型无有效简称（或缓存缺失）→ 永远落入「元数据不可信」行：`name` 为配置/本地/代码回退、`type="unknown"`、`supported=false`、`status="degraded"`、`mapping_mode=null`，即使配置 `index:"沪深300"` 也仍是 `degraded`/null 并给 `INDEX_OVERRIDE_IGNORED`；不得输出 `unsupported` + `FUND_TYPE_UNSUPPORTED`，也不得输出 `ok`/`tracked_index`。
- **本地池回退**：缓存无该代码或缓存条目不可信，但 `etf_basic` 有该代码 → 名称/`index_name`+`meta.index_map` 只用于展示与诊断；`type` 仍为 `"unknown"`、`supported=false`、`status="degraded"`、`mapping_mode=null`，附 `METADATA_MISSING` + `METADATA_FALLBACK_LOCAL`，不参与任何聚合。若缓存与本地池都没有，则 `name=code`、`name_source="code_fallback"`，同样 `degraded` + `METADATA_MISSING`。
- **手动配置**：仅对元数据可信的主动基金生效（`manual_proxy`）；对元数据不可信条目（含 `999999`）不生效，仅触发 `INDEX_OVERRIDE_IGNORED`。元数据可信的指数型基金配置 `index/index_code` 为手动覆盖跟踪指数，走 `tracked_index`（但覆盖代码必须在注册表内，否则 `unsupported` + `INDEX_UNSUPPORTED`）。
- **真实非指数基金**（如 `000198` 天弘余额宝货币、`110022` 易方达消费行业股票A）有 F10 有效简称与类型，仍为 `unsupported` + `FUND_TYPE_UNSUPPORTED`，不带 `METADATA_MISSING`。
- **刷新侧**：只有本次 F10 成功解析到有效简称（非空且不等于代码）且类型非空非 `unknown` 的元数据才写入 `funds`、计入摘要；F10 抓取失败/结构不符/无有效简称或类型时，旧缓存仅当同时具备有效 `name` 与非空非 `unknown` `type` 才可沿用并标 `carried_from`；否则不写该代码并记 `errors`（见 §4.4 与 REVIEW_FIX_SPEC §4）。`needed_codes` 只包含 `mapping_mode` 非 null 的基金映射到的注册表内指数；未知代码不抓取中证/蛋卷指数数据。

### 1.4 示例 `config/funds.example.json`（v1.1：以场外相关基金为主，保留 1 只场内 ETF 作对照）

```json
{
  "version": 1,
  "funds": [
    { "code": "110020", "weight": 25 },
    { "code": "000961", "weight": 15 },
    { "code": "163407", "weight": 10 },
    { "code": "510300", "weight": 5 },
    { "code": "001548", "weight": 15 },
    { "code": "110003", "weight": 10 },
    { "code": "000478", "weight": 20 }
  ],
  "policy": {
    "targets": {
      "000300": 45,
      "000016": 25,
      "000905": 30
    },
    "deviation_pp": 5,
    "drawdown_review_pct": 15
  }
}
```

示例解析结果（全部仅靠代码自动解析，2026-12-16 实测 F10 基本概况）：

| 代码 | 自动名称 | 类型 | 类别 | 跟踪指数 | 指数代码 | 风格 | 权重% | 实测跟踪标的原文 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 110020 | 易方达沪深300ETF联接A | 指数型-股票 | 场外 ETF 联接 | 沪深300 | 000300 | 大盘 | 25 | 沪深300指数 |
| 000961 | 天弘沪深300ETF联接A | 指数型-股票 | 场外 ETF 联接 | 沪深300 | 000300 | 大盘 | 15 | 沪深300指数 |
| 163407 | 兴全沪深300指数(LOF)A | 指数型-股票 | LOF | 沪深300 | 000300 | 大盘 | 10 | 沪深300指数 |
| 510300 | 沪深300ETF华泰柏瑞 | 指数型-股票 | 场内 ETF（对照） | 沪深300 | 000300 | 大盘 | 5 | 沪深300指数 |
| 001548 | 天弘上证50ETF联接A | 指数型-股票 | 场外 ETF 联接 | 上证50 | 000016 | 大盘 | 15 | 上证50指数 |
| 110003 | 易方达上证50增强A | 指数型-股票 | 指数增强 | 上证50 | 000016 | 大盘 | 10 | 上证50指数 |
| 000478 | 建信中证500指数增强A | 指数型-股票 | 指数增强 | 中证500 | 000905 | 中小盘 | 20 | 中证500指数 |

示例解析结果（2026-12-16 实测缓存）：指数暴露 沪深300 55.0%（4 只重复暴露）/ 上证50 25.0%（2 只重复暴露）/ 中证500 20.0%，`duplicate_exposure_pct = 80.0`，`index_hhi = 0.405`、`effective_n = 2.47`、`fund_hhi = 0.17`；policy 目标归一化为 000300 45% / 000016 25% / 000905 30%，偏离 +10.0pp（触发）/ 0.0pp（未触发）/ −10.0pp（触发）；每只基金均按跟踪指数生成回撤复核条目（7 条）+ 组合指数代理 1 条。

> 说明：示例配置以场外基金为主，而本地 `etf_share` / `etf_daily` 只覆盖场内 ETF，因此直接口径 `flows.coverage.missing` 会列出 6 只场外基金（仅 510300 有份额序列），按 §2.5 口径单日合计标记不完整（`net_flow_yi = null`）且不进入累计/托底/广度/连续天数——这是如实暴露数据覆盖缺口，不是错误。**场外为主的配置请看 `flows.etf_proxy`（§2.5「场内 ETF 指数代理口径」，t8 新增）**：按持有基金跟踪的指数（沪深300/上证50/中证500）用本地监测池中对应场内 ETF 的真实份额变化给出代理读数（示例配置实测：8 只代理 ETF、13 个单日、5 日 +36.05 亿元、20 日样本不足、托底 2 日、广度 3/8 = 37.5%），并在 `label` / `basis` / `notice` / `warnings[ETF_PROXY_CALIBER]` 显著标注「场内 ETF 份额代理，仅反映对应指数场内 ETF，不代表你持有的场外基金真实申赎，也不是你的账户」。主动基金参考指数代理示例（片段）：`{ "code": "110022", "weight": 10, "index": "沪深300" }` → `mapping_mode = "manual_proxy"` + `REFERENCE_INDEX_PROXY` 警告。

手动覆盖示例（片段）：

```json
{ "code": "159915", "weight": 15, "index": "创业板指", "index_code": "399006" }
```

---

## 2. 指标口径与公式

通用约定：`t` 为数据截止交易日 `as_of`（当前本地库为 2026-12-15）；价格单位元、指数点；收益/回撤/波动率/股息率/ERP 用百分数或百分点并明确后缀；所有「当前」均指 `as_of` 当日，不使用未来数据。数据库为只读查询（`mode=ro`）。

### 2.1 符号

- `a_i`：基金 i 的归一化实际权重（小数，Σ=1）。
- `E_k`：规范指数 k 的指数暴露百分比（%），`E_k = 100 × Σ_{i: index_i = k} a_i`。
- `P_{k,t}`：指数 k 在交易日 t 的收盘点位（本地 `index_daily.close`）。
- `S_{i,t}`：基金 i 在 t 日的份额快照（本地 `etf_share.share_fen`，单位份）。
- `C_{i,t}`：基金 i 在 t 日的收盘价（本地 `etf_daily.close`，元）。
- `Y10_t`：t 日中国 10 年期国债收益率（%，来自外部缓存）。

### 2.2 ① 持仓穿透与重叠

**(A) 基金 → 指数映射与指数暴露（必有，核心口径）**

- 映射与解析见 §1.3；只对 `status != "unsupported"` 的基金计入。
- `E_k = 100 × Σ_{i∈k} a_i`。
- `resolved_weight_pct = Σ_k E_k`；`unresolved_weight_pct = 100 − resolved_weight_pct`（含未识别指数与 unsupported 条目权重）。
- 时间尺度：配置快照（读取时点）；无历史序列。

**(B) 风格分组（静态人工标签，仅用于暴露展示）**

后端维护常量表 `INDEX_STYLE`（规范指数名 → 风格），不属于用户配置 schema，不随行情变化：

| 风格 | 指数 |
| --- | --- |
| 大盘 | 沪深300、上证50、上证180、上证180金融、中证800、中证A500、深证100 |
| 中小盘 | 中证500、中证1000 |
| 成长 | 科创50、科创100、创业板指、创业板50 |
| 未分类 | 未识别指数、unsupported、以及非持仓基准（如上证综指） |

- 风格暴露 `G_s = Σ_{k: style(k)=s} E_k`；`by_style` 固定按 大盘 / 中小盘 / 成长 / 未分类 四项返回，权重之和 = 100%。
- 说明：这是项目自定的**展示分组**，不是中证/国证官方风格分类，也不同于现有 `/api/review` 的「大盘/中小盘」两分层（现有 `LARGE_CAP_INDICES` 为沪深300、上证50、上证180、上证180金融、中证800）。本页单独定义，不复用、不改动现有复盘口径。
- 时间尺度：配置快照。

**(C) 同指数重复暴露（必有）**

- 对每个有映射的指数 k，统计跟踪它的基金只数 `n_k`。若 `n_k ≥ 2`：
  - `duplicate = true`；`duplicate_weight_pct = E_k`；列出 `fund_codes` 及各自权重。
  - 组合重复暴露比例 `duplicate_exposure_pct = Σ_{k: n_k ≥ 2} E_k`。
- 页面提示示例：「配置中有 2 只基金均跟踪沪深300，合计指数暴露 40.0%」。仅陈述重复事实，不写「应合并」「建议更换」。

**(D) 集中度（必有）**

- 在已解析指数间归一：`p_k = E_k / resolved_weight_pct`（若 `resolved_weight_pct = 0` 则全部 `null`）。
- 指数 HHI：`HHI_index = Σ_k p_k²`（0–1）；有效指数数 `N_eff = 1 / HHI_index`。
- 最大指数暴露 `top1_index_pct = max(E_k)`；前三大指数合计 `top3_index_pct = Σ top3 E_k`（并列按指数代码升序取）。
- 基金层 HHI（辅助）：`HHI_fund = Σ_i a_i²`（含未识别条目）。
- 当 `resolved_weight_pct < 100` 时，以上集中度均标记 `partial`，页面同时展示未识别权重，不得把部分覆盖当成完整组合。
- 时间尺度：配置快照。

**(E) 股票级重叠（增强，可降级；两套披露口径分开返回，不混用）**

1. **指数前十大成分重叠** `overlap.stock_level.index_top10`：
   - 来源：中证指数官网 `top10new/{indexCode}`（实测 2026-12-15；字段见 §3.5）。仅覆盖中证/上证系列（实测本配置中 000300、000905、000852、000688、000510、000698、000010、000018、000906、000016 可用；399006、399673、399330 返回空 → `uncovered_index_codes`，不猜）。
   - 每个指数返回 `stocks[] = {rank, code, name, weight_pct, industry}`，`weight_pct = weight`（中证官方给出的百分比权重，如 600519 在 000300 为 4.09%），以及 `top10_weight_pct = top10Sum`。
   - 对每对**不同**的已覆盖指数 `(k, l)`：公共股票集合 `C = top10(k) ∩ top10(l)`（按 6 位股票代码对齐）；`common_count = |C|`；`weighted_overlap_pct = Σ_{s∈C} min(w_{k,s}, w_{l,s})`；`common_stocks[] = {code, name, a_weight_pct, b_weight_pct}`。
   - 解释：这是**仅披露前十大成分口径下的加权重叠下界**（%），不是全成分重叠，也不是实时全持仓；同指数 pair 的定义重叠恒为 100%，不在此重复计算（看 `exposure.duplicates`）。
2. **基金前十大重仓股重叠** `overlap.stock_level.fund_top10`：
   - 来源：天天基金 F10 `FundArchivesDatas.aspx?type=jjcc`（最新季报，实测报告期 2026-09-30，2026 年 3 季度；季度披露、时点滞后）。
   - 每只基金返回 `report_date`、`top10_weight_pct`（前十大占净值合计）与 `stocks[] = {rank, code, name, weight_pct}`，`weight_pct` 取「占净值比例」（%）。**读取缓存前先做值域校验**（`validate_fund_holdings`：报告期有效、1..10 条、代码 6 位不重复、每只 `0 < weight_pct ≤ 100`、`0 < top10_weight_pct ≤ 100+容差` 且与个股合计一致）；异常缓存不展示、不参与重叠，列入 `fund_top10.invalid_fund_codes` 与 `invalid_holdings[{fund_code, reason}]`，顶层给 `FUND_HOLDINGS_INVALID`（warn）。
   - 对每对基金 `(i, j)`：`C = top10(i) ∩ top10(j)`；`common_count`；`weighted_overlap_nav_pct = Σ_{s∈C} min(w_{i,s}, w_{j,s})`（占净值百分比的下界）；`common_stocks[]` 同上。
   - 解释：反映**基金实际季报重仓**的重叠，可能比指数前十大更新慢一个季度；与上层指数暴露互相独立，不用于计算指数暴露。
3. 两套数据都不可得（缓存缺失/请求失败/指数未覆盖）时：状态 `unavailable` 或 `partial`，页面显示「暂无成分披露」或「暂无基金持仓披露」，**不阻塞**其他模块，也绝不合成数据。

### 2.3 ② 估值与赔率

**数据主源与回退（逐指标）**

| 指标 | 主源 | 回退 | 缺失时 |
| --- | --- | --- | --- |
| PE(TTM) | 中证指数官网：最新优先取 `indexValuation.peg`；若该指数不在 8 只快照清单中，取 `indexCsiDsPe` 最后一个交易日；单位「倍」 | 蛋卷 `pe`（仅 399006、399330 等中证未覆盖指数；399673 也无 → null） | `pe_ttm: null`，页面「暂无估值」 |
| PE 历史分位 | 由与 `pe_ttm` 同源的历史序列自算（见下） | — | null |
| PB | 蛋卷 `pb`（倍） | 若蛋卷未覆盖但中证 `indexValuation.pb` 有（如上证综指 000001），用官方 | `pb: null` |
| PB 历史分位 | 蛋卷 `pb_history` 周频自算 | — | null |
| 股息率 | 蛋卷 `yeild`，小数转 %（×100） | 中证 `indexValuation.dp`（已是 %）；仅对蛋卷未覆盖者生效 | `dividend_yield_pct: null` |
| 股息率历史分位 | 无可验证的免费历史源（蛋卷历史接口要求登录） | — | 恒为 null，注「暂无历史分位」 |
| ROE（辅助） | 蛋卷 `roe`，小数转 % | — | null |
| 10Y 国债收益率 `Y10` | 东方财富数据中心 `RPTA_WEB_TREASURYYIELD` 的 `EMM00166466`（%）；取 ≤ as_of 的最新有效值，距 as_of 超过 10 个自然日视为缺失 | — | `treasury_10y_pct: null`，ERP null |
| ERP | 自算 `100/PE_TTM − Y10`，单位 pp | — | null |
| ERP 历史分位 | 自算：PE 同源历史序列逐点对齐当日可得 Y10（向前取最近有效值，间隔 >10 自然日丢弃） | — | null |

> 注意字段陷阱（实测核对）：中证官网 `peg` 字段是「滚动市盈率（PE TTM）」，不是 PEG；蛋卷的 `peg`（如 0.9932）才是 PEG 比率，**不使用**。蛋卷 `bond_yeild = 0.05` 是模型固定参数，不是市场 10 年期国债收益率，**不用于 ERP**。两源 PE 在部分指数上有差异（如 2026-12-15 中证500：官网 `peg=21.52`，蛋卷 `pe=26.0812`），所以 PE 统一以中证官网为主源，并在字段中返回 `*_source` 与 `*_as_of`，不混用。

**公式**

- 盈利收益率：`EY = 100 / PE_TTM`（%，PE_TTM > 0）。
- 股权风险溢价：`ERP = 100 / PE_TTM − Y10`（pp；可为负）。
- 历史分位：对某指标序列 `{v_τ}`（τ 为可得的观测点），窗口 `W = [as_of 往前 10 个日历年, as_of]`（含端点）；若该序列起始晚于窗口起点，则用全部可得样本；`sample_n` 为窗口内观测点数。`pct = ( # { τ∈W : v_τ < v_as_of } / sample_n ) × 100`（严格小于，含当前观测在分母内），保留 1 位小数。窗口起点、终点、样本数、频率随分位字段返回，保证可复核。
- 分位所用历史频率：中证官网 `indexCsiDsPe` 为日频；蛋卷 `pe_history`/`pb_history`（`day=all`）实测为周频（约 517 点覆盖 2016-12-15 至 2026-12-15；科创50 为 360 点、2019-12-31 起）。频率在 `*_percentile_window.frequency` 标注。
- 互补核对：蛋卷详情自带 `pe_percentile` / `pb_percentile`（0–1）只用于验证；实测与自算周频全历史分位接近（2026-12-15 沪深300：蛋卷 PE 分位 0.5928 vs 自算周频 0.5919；PB 0.2936 vs 0.2901），不直接作为接口字段。
- 时间尺度：`as_of` = 各源最新交易日（当前 2026-12-15）；PE/PB/股息率/ROE 为日更快照；分位窗口为近 10 年（不足 10 年用可得全部）；ERP 及分位随 PE 与 Y10 更新。

**状态**

- `status`：`ok`（PE 与 ERP 可用，且 PB/股息率至少一项可用）｜`partial`（部分字段可用）｜`unavailable`（PE、PB、股息率均无，或指数无覆盖 → 页面显示「暂无估值」）。
- 每个字段独立 `null` + `missing[]` 列表；一个字段缺失不影响其他字段和页面其他模块。

**实测样本（2026-12-15，供核对实现）**

| 指数 | 代码 | PE(TTM) | 来源 | PE 近10年分位 | PB | 来源 | PB 分位 | 股息率% | ROE% | 10Y% | ERP pp | ERP 分位 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 沪深300 | 000300 | 13.16 | 中证 | 50.3%（n=2569，日频） | 1.367 | 蛋卷 | 29.0%（n=517，周频） | 2.96 | 10.37 | 1.501 | 6.10 | 84.4%（n=2569，日频） |
| 中证500 | 000905 | 21.52 | 中证 | 56.3%（n=2569） | 1.9203 | 蛋卷 | 50.7%（n=517） | 1.81 | 7.36 | 1.501 | 3.15 | 84.2%（n=2569） |
| 中证1000 | 000852 | 25.02 | 中证 | 42.2%（n=2569） | 1.9442 | 蛋卷 | 11.8%（n=517） | 1.33 | 5.40 | 1.501 | 2.50 | 93.3%（n=2569） |
| 科创50 | 000688 | 33.55 | 中证 | 19.7%（n=1681，2020-07-06 起） | 7.6471 | 蛋卷 | 90.8%（n=360） | 0.16 | 17.37 | 1.501 | 1.48 | 96.3%（n=1681） |
| 创业板指 | 399006 | 26.9567 | 蛋卷 | 5.4%（n=517，周频） | 3.8641 | 蛋卷 | 17.6%（n=517） | 1.32 | 14.33 | 1.501 | 2.21 | 99.0%（周频 n=517） |
| 创业板50 | 399673 | null | — | null | null | — | null | null | null | 1.501 | null | null |

> 说明：上表 PE 分位与 ERP 分位按窗口含端点 `2016-12-15` 计算；PB 分位同。分位会随窗口边界/新交易日小幅变化，以接口返回的 `*_percentile_window` 为准。中证指数官网 `indexValuation` 快照仅 8 只指数（上证指数、上证180、上证50、沪深300、上证380、红利指数、中证红利、中证500），其中本表涉及的 PB/股息率与蛋卷同时可用；**PB/股息率实际覆盖依赖蛋卷的 8 个指数**（沪深300、上证50、中证500、中证1000、科创50、创业板指、上证180、深证100）。中证1000、科创50 等 PE(TTM) 来自 `indexCsiDsPe` 最后一点（与官网快照同日）。`000510`、`000698`、`000018`、`000906`：PE 与 ERP 可由中证官网得到，PB/股息率暂无 → `partial`。

### 2.4 ③ 回撤与风险

**数据来源与时间尺度**：本地 `index_daily`（只读）；实测库内 14 个指数代码（13 个跟踪指数 + 上证综指 000001）均覆盖 2023-10-09 至 2026-12-15，各 775 个交易日；收盘点位为价格指数，不含分红（非全收益）。所有窗口均以 `as_of`（本地最新交易日）为终点。

| 指标 | 公式 | 说明 / 边界 |
| --- | --- | --- |
| 距 1 年高点回撤 `drawdown_1y_pct` | `(P_t / max_{τ∈[t−365d, t]} P_τ − 1) × 100`（≤0，%） | 窗口按自然日 365 天；`drawdown_1y_peak_date` 为窗口内最高收盘日；至少 2 个观测才计算 |
| 距 3 年高点回撤 `drawdown_3y_pct` | `(P_t / max_{τ∈[t−1095d, t]} P_τ − 1) × 100` | 若本地历史短于窗口（`t < 数据起点+3年`），用可得全部并 `drawdown_3y_full_window=false` + warning；当前 as_of 覆盖完整 3 年（725 个交易日） |
| 全样本最大回撤 `max_drawdown_pct` | `min_{τ∈[起点,t]} (P_τ / max_{σ≤τ} P_σ − 1) × 100` | 起点 2023-10-09；返回 `max_drawdown_peak_date`（水下前高，取达到该高点的最后一日）、`max_drawdown_trough_date`（谷底）；`max_drawdown_recovery_date` = 谷底后首个 `P ≥ 前高` 的交易日，未收复为 `null` |
| 200 日均线偏离 `ma200_deviation_pct` | `MA200_t = mean(P_{t−199..t})`；`(P_t / MA200_t − 1) × 100` | 需 ≥200 个交易日，否则 `null` + warning；返回 `ma200` 点位 |
| 已实现波动率 `vol_20_pct` / `vol_60_pct` / `vol_250_pct` | `r_τ = ln(P_τ/P_{τ−1})`；`vol_N = stdev(r` 最近 N 个 `)×√252 × 100%` | 样本标准差（ddof=1）；N=20/60/250 个日收益；观测不足 N 时该字段 null；年化按 252 个交易日 |
| 组合指数代理回撤 `portfolio_proxy` | 见下 | 仅当可解析指数至少 1 个且本地有日线时计算；否则 `status: "unavailable"` |

**组合指数代理（合成指数）**

- 输入：示例/用户配置的实际权重（归一化 `a_i`，按指数合并为 `w_k`；与暴露口径一致；不使用目标权重，除非未来扩展）；取各指数 `index_daily` 收盘价。仅纳入有本地日线的已解析指数；若有配置指数缺日线：从代理中剔除并对剩余权重重新归一化，`status = "partial"`，返回 `excluded_index_codes` 与 warning，不假装完整。
- 交易日历：以 `index_daily` 的交易日并集为候选；起始日 `t0` 取所有纳入指数都有收盘价的第一天（当前 2023-10-09），对个别中间缺失按「前值填充」直到下一条记录；`t0` 前不补。
- 水平值：`L_{t0} = 1000`；对 `t > t0`：`R_t = Σ_k w_k × (P_{k,t}/P_{k,t−1} − 1)`；`L_t = L_{t−1} × (1 + R_t)`（**恒定权重、每日再平衡**的指数代理）。
- 对 `L_t` 套用与单指数相同的公式：距 1 年/3 年高点回撤、全样本最大回撤（含峰谷日、是否收复）、200 日均线偏离、250 日已实现波动率；另给 `return_since_start_pct = (L_t/L_{t0} − 1)×100` 与 `series[{trade_date, level}]`（供前端画图，775 点可接受）。
- **假设与局限（页面必须展示）**：① 用跟踪指数价格收益代理基金净值，不含管理费/托管费/交易成本/跟踪误差/折溢价；② 不含分红再投资（价格指数）；③ 恒定权重每日再平衡，非用户真实账户的买入持有路径，也不是实盘再平衡；④ 权重来自配置的相对权重，不是用户持仓市值或成本；⑤ 历史仅自 2023-10-09 起，未覆盖更早周期。
- 时间尺度：日频；`as_of` 为本地最新交易日。

**实测样本（2026-12-15）**

| 指数 | 距1年高点回撤 | 1年高点日 | 距3年高点回撤 | 最大回撤（全样本） | 峰→谷 | 收复日 | MA200偏离 | 年化波动 20/60/250 日 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 沪深300 | -21.11% | 2026-06-22 | -21.11% | -22.95% | 2026-06-22 → 2026-11-25 | 未收复 | -12.13% | 18.43% / 16.41% / 18.00% |
| 中证500 | -27.40% | 2026-06-30 | -27.40% | -35.08% | 2026-06-30 → 2026-11-26 | 未收复 | -15.22% | 40.84% / 33.67% / 29.28% |
| 中证1000 | -30.82% | 2026-05-13 | -30.82% | -38.23% | 2026-05-13 → 2026-11-26 | 未收复 | -18.66% | 48.28% / 38.22% / 30.62% |
| 科创50 | -39.14% | 2026-06-30 | -39.14% | -47.86% | 2026-06-30 → 2026-11-03 | 未收复 | -13.72% | 65.00% / 54.49% / 46.72% |
| 创业板指 | -46.73% | 2026-06-25 | -46.73% | -50.06% | 2026-06-25 → 2026-11-25 | 未收复 | -30.20% | 54.14% / 46.20% / 38.43% |

示例配置的组合指数代理：`start_date=2023-10-09`，`trading_days=775`，`last_level=1184.92`，`return_since_start_pct=18.49%`，距 1 年/3 年高点回撤均 `-29.49%`（高点 2026-06-30），全样本最大回撤 `-34.52%`（2026-06-30 → 2026-11-26，未收复），MA200 偏离 `-16.03%`，250 日年化波动 `27.30%`。以上为 6 只示例基金按 000300:40%、000905:20%、000688:15%、399006:15%、000852:10% 的代理结果，不是任何真实账户收益。

### 2.5 ④ 阶段资金面（周度参考；样本极短，强制标注）

**样本边界（实测本地库 2026-12-15）**

- `etf_share` 共 387 行：2026-11-16 至 2026-12-14 为 `skill_snapshot`（每日 24 只），2026-12-15 为 `tencent_close`（27 只）。快照日共 16 个：11-16、11-20、11-26、11-27、11-30、12-01、12-02、12-03、12-04、12-07、12-08、12-09、12-10、12-11、12-14、12-15。
- 相邻单日区间只有 13 个（11-27、11-30、12-01、12-02、12-03、12-04、12-07、12-08、12-09、12-10、12-11、12-14、12-15）；11-16→11-20、11-20→11-26 跨 4 个交易日，属缺口，只能做 `bridged` 累计差额展示，**不能**当单日流量、不能计入累计窗口或托底日。
- 2026-12-15 当日有 4 只基金（159352、159949、563360、588220）此前没有快照，只有当日值无法算差额；另 `etf_share` 中残留 159339 的 15 行历史快照但已不在 `etf_basic`（孤儿数据），不得计入任何配置基金口径。
- 因此当前 **5 日累计在示例配置上可得，20 日累计必然不足**（只有 13 个单日样本）。页面与 API 必须在顶部和资金面区块显著标注：「份额快照样本仅自 2026-11-16 至 2026-12-15（16 个快照日、13 个相邻单日区间）；20 日累计样本不足；净申赎为份额变动×收盘价估算，非官方申赎确认。」

**口径与公式**

- 范围：仅配置基金（`scope = "configured_funds"`）；排除 unsupported 与未识别基金；若配置基金在本地 `etf_share` 无数据，列入 `coverage.missing`，其权重不参与净申赎加总，且当日合计标记不完整。不使用其他 ETF 补缺口。
- 估值：`net_flow_i,t = (S_{i,t} − S_{i,prev}) × C_{i,t}`（元，展示 `/1e8` 为亿元，2 位小数）；`C_{i,t}` 用 `etf_daily.close` 近似净值（`valuation = "close"`；折溢价与费用未计，必须标注「估算」）。
- 交易日历与跨度：`span_days(prev, day) = #{d ∈ index_daily 交易日 : prev < d ≤ day}`（以基准指数交易日为准）。`span_days = 1` 才是单日区间；`> 1` 归入 `bridged`。
- 份额可信度（对每个快照区间逐区间检查，沿用 70% 规则）：对最近两个快照日 `prev→day`，按市场（沪市代码以 `5` 开头，其余深市）统计同时在两日有快照、且在 `etf_basic` 中的标的，若「份额变化绝对值 < 1000 份」的占比 ≥ 70% → 该市场 `stale`；无样本 → `unknown`；否则 `ok`。实测 15 个区间沪/深均为 `ok`（12-15 区间沪 0/15、深 0/8 未变）。`stale` 市场下该区间不产生有效单日净申赎，页面显示「份额源未日更」，不得当 0。
- 单日有效估算 `F_t`：`span_days = 1`，且所有配置基金（supported/已解析）中在 `etf_basic`/份额覆盖的标的在该区间份额与收盘价齐全，且所属市场 `ok`。若覆盖不全：`F_t = null`，`status = "partial"`，`covered_funds/total_funds` 如实返回；**不完整合计不进入累计、托底判定与广度**（但可在日柱图中以空心/缺口碑标出）。若全部覆盖且可信 → 有效 `F_t = Σ_i (S_{i,t}−S_{i,prev}) × C_{i,t} / 1e8`（亿元）。
- 5 日 / 20 日累计净申赎：`Cum_N(t) = Σ_{d ∈ 最近 N 个交易日} F_d`。仅当最近 N 个交易日**每一天**都有有效完整单日估算时才返回数值（`status = "ok"`）；否则 `net_flow_yi = null`，`status = "insufficient_history"`（或含 stale 日时 `"stale"`），给出 `required_days = N`、`covered_days =` 窗口内有效天数、`observed_total_days =` 全样本有效单日天数；**不得把已有天数简单相加冒充 20 日累计**。当前截至 2026-12-15：5 日 = 12-09、12-10、12-11、12-14、12-15，示例配置合计 **+78.34 亿元**；20 日 `status=insufficient_history`，`covered_days=13`。
- 连续净申购天数 `net_subscription_streak`：从最新有效完整单日 `F_t` 起向前逐日检查，`F_d > 0` 则计数 +1，遇到 `F_d ≤ 0`、缺口或无效日即停（缺失日不跳过）。`F_d = 0` 不计为净申购。返回 `days`、`from_date`、`to_date`；最新日无有效值 → `status = "unavailable"`, `days = null`。示例：12-15 +17.33、12-14 +95.26、12-11 +20.51 连续 3 日，12-10 为 -70.29 → `days=3`，`from_date=2026-12-11`。
- 净申购广度 `breadth`：在最新有效完整单日 t，对有效覆盖的配置基金统计 `S_{i,t} > S_{i,prev}` 的只数 `net_subscribe_funds`，`breadth_pct = net_subscribe_funds / valid_funds × 100`。示例 2026-12-15：510300 +、159919 −、510500 −、588000 +、159915 +、512100 − → 3/6 = **50.0%**。最新区间 stale → null + `stale`。
- 托底日时间线 `topup`：沿用主看板量化标签，阈值 `τ` 读取 `quant/config.json` 的 `topup_threshold`（实测 100.0 亿元），剔除区间读 `topup_excluded_periods`（实测 `[]`）。`is_topup = (span_days = 1) ∧ 单日有效完整 ∧ net_flow_yi > τ ∧ not excluded`。命中日期列入 `topup.days`，并给 `sample_count`。跨期 `bridged` 永不作为托底日。**明确**：这是「配置基金单日估算净申赎超过自设阈值的观察标签」，沿用看板叫法，不代表对任何机构行为、托底资金或未来走势的确认；因 scope 为配置基金而非主看板 core 池，同一天结果可能与 `/api/topup` 不同，两处互不替代。示例配置命中 4 日：2026-11-27 +110.63、2026-11-30 +271.22、2026-12-07 +108.57、2026-12-08 +100.39（均 >100）。`bridged` 示例：11-16→11-20 +624.37（跨4日）、11-20→11-26 +835.04（跨4日），仅展示为区间累计差额。
- 按指数资金流 `by_index`：同一单日有效口径下，将跟踪同一指数的基金净申赎相加：`F_{k,t} = Σ_{i∈k} F_{i,t}/1e8`；返回最新有效日 `latest_net_flow_yi`、`net_flow_5d_yi`（仅当该指数覆盖基金连续 5 个有效日齐全，否则 null + status）。示例最新日沪深300（510300 +1.43、159919 −0.99）= **+0.43 亿元**，5 日（12-09 至 12-15）合计 **+4.00 亿元**。
- 风格相对强弱 `flows.style_strength`（价格口径，基于 `index_daily`）：对每个风格组 s（指数集合同 §2.2 B，仅取配置中已解析且本地有日线的指数），窗口 `N ∈ {5, 20, 60}` 个交易日：单指数区间收益 `R_k(N) = (P_{k,t}/P_{k,t−N} − 1) × 100%`；组收益 `R_s(N)` = 组内可得指数的等权平均；基准 `R_bench(N)` = 上证综指 `000001` 同窗口收益；相对强弱 `rel_s(N) = R_s(N) − R_bench(N)`（pp）。另给组内 `indices[]` 明细与 `rank_N`（按相对强弱降序，1 为最强）。若组内无指数 → `null` + `empty`；若基准缺数据 → `relative_* = null` 并 warning。此模块只用价格，不是资金流强弱，不写「应超配」。时间尺度：日频，窗口以 `as_of` 为终点（不按周五重采样）；页面建议周度查看，但每次访问按最新交易日实时计算。示例配置实测（2026-12-15，基准上证综指 5/20/60 日收益 −0.33% / +1.20% / −6.63%）：大盘（仅沪深300）−0.56% / +0.37% / −10.91%，相对基准 −0.23 / −0.83 / −4.28pp；中小盘（中证500、中证1000 等权）+0.42% / +3.03% / −15.22%，相对 +0.75 / +1.83 / −8.59pp；成长（科创50、创业板指等权）−0.96% / +5.83% / −20.59%，相对 −0.63 / +4.63 / −13.96pp；20 日相对强弱排名：成长（第1）> 中小盘（第2）> 大盘（第3）。
- 数据来源标签：`local_db.etf_share` + `local_db.etf_daily`（净申赎）、`local_db.index_daily`（风格强弱、交易日历）、`quant/config.json`（阈值）。

#### 2.5.1 场内 ETF 指数代理口径 `flows.etf_proxy`（t8 新增；与直接口径并列，不覆盖 `configured_funds` 字段）

**为什么需要**：用户主要持有场外相关基金（ETF 联接/普通指数/指数增强/LOF/主动基金），场外基金没有日度份额（F10 仅季度披露），本地 `etf_share`/`etf_daily` 只覆盖场内 ETF，导致直接口径 `configured_funds` 的 5/20 日累计、连续净申购、广度、托底日、按指数资金流全部不可用（如实降级为 `partial`/`insufficient_history`/`null`）。为让场外为主的配置下「阶段资金面」仍有一整块可用参考，新增**明确标注的场内 ETF 指数代理口径**：只使用本地监测池中对应指数场内 ETF 的真实份额变化，不伪造场外基金每日份额。

**强制标注（API 字段 + 页面显著展示）**：
- `label = "场内 ETF 指数代理口径"`；
- `basis`：口径说明（按持有基金跟踪的指数，用本地监测池中跟踪该指数的场内 ETF 的真实份额变化×当日收盘估算；优先核心池 `grp=core`，该指数没有核心池标的时用观察池全部；每只 ETF 只计一次）；
- `notice`：「场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。」；
- 顶层 warnings 与 `etf_proxy.warnings` 给 `ETF_PROXY_CALIBER`（info），页面资金面区块必须在代理数据旁显著显示上述标签与说明，不得与直接口径混排或让读者误以为是场外基金真实申赎。

**跟踪指数集合**：取 supported 基金映射到的 distinct 指数（`tracked_index` 与 `manual_proxy` 均计入；`unsupported`/未识别不计），与 `exposure.by_index` 同序（暴露权重降序、同权重指数代码升序）。每个指数附 `weight_pct`（该指数暴露权重，仅作展示/参考，不参与代理合计加权）。

**代理 ETF 选择（逐指数）**：
- 在本地 `etf_basic`（监测池）中取 `index_name` 归一后等于该指数的标的；
- 优先 `grp = "core"` 的全部标的；若该指数没有任何 core 标的，再用其余（`grp = "watch"`，即观察池）全部标的；`pool` 字段为 `"core"`｜`"watch_only"`｜`"none"`（监测池无跟踪该指数的 ETF）；
- 代码去重；跨指数取并集 `etf_codes`（每只 ETF 只计一次；同一 ETF 只跟踪一个指数，不会跨指数重复）；`etf_count = len(etf_codes)`。

**逐指数覆盖表 `indices[]`**：`{index, index_code, style, weight_pct, pool, etf_codes, etfs:[{code, name, grp, share_rows, share_start, share_end, status}], total, covered, with_share_series, missing, insufficient_history, status}`。
- `share_rows` = 该 ETF 在 `etf_share` 中的快照行数；`covered` = 行数 ≥2（可形成至少一个份额变化区间）的代理 ETF 数；`with_share_series` = 行数 ≥1 的只数；
- `missing` = 完全无份额快照的代码；`insufficient_history` = 有份额但仅 1 行（如新纳入 ETF 当日才有快照）的代码；
- `status`：`ok`（`total>0` 且 `covered==total`）｜`partial`（有部分份额数据但覆盖不全）｜`unavailable`（无任何份额数据，或 `pool="none"` 无代理 ETF）。

**计算规则（与直接口径同一套口径）**：
- 净申赎估算：`net_flow = Σ_e (S_{e,day} − S_{e,prev}) × C_{e,day} / 1e8`（亿元，2 位小数；`C` 用 `etf_daily.close` 近似净值，非官方申赎确认）；代理 ETF 均来自本地监测池（`etf_basic`），`etf_share` 中已不在 `etf_basic` 的孤儿数据不计入。
- 快照日/区间/跨度：与直接口径相同（相邻快照日、`span_days` 按基准指数交易日历）；`span_days=1` 进 `daily`，其余进 `bridged`（仅区间累计差额，不进入累计/托底/广度/连续天数）。
- 份额可信度：沿用同一 70% 规则（`_trust_for_pair` 对全监测池 `etf_basic` 计算）；代理 ETF 所属市场全部 `ok` 才 `trusted=true`；`trust` 为最新区间市场标记与 `latest_pair`。
- **合计单日有效样本**：`complete = (covered == total)` 且 `total>0`（covered 为代理 ETF 并集在该区间份额与收盘齐全的只数）；`valid = complete ∧ trusted`。仅 `valid` 时 `daily[].net_flow_yi` 有数值；否则 `null`，`status`：`ok`（valid）｜`stale`（完整但市场不可信）｜`partial`（覆盖不全）。`daily[]` 字段与直接口径对称：`{trade_date, net_flow_yi, span_days:1, covered_funds, total_funds, complete, trusted, is_topup, status}`，其中 `covered_funds/total_funds` 为**代理 ETF 只数**。
- **不完整不冒充完整**：合计 `daily/累计/托底/广度/连续净申购` 仅基于 `valid` 单日样本；覆盖不全（任一跟踪指数 `status != "ok"` 或并集有缺失）时合计单日全部为 `null`/`partial`，累计 `insufficient_history`/`null`，托底 0 条，广度/连续不可用；**不得用覆盖完整的个别 ETF（如 A500 的 159338）单独数据冒充该指数或合计的完整代理值**。
- **按指数不互相阻塞**：`by_index[]` 每指数只取决于该指数自己的代理 ETF 是否齐全且市场可信，不因其它指数缺数据而被阻塞。`by_index[]`：`{index, index_code, etf_codes, pool, status, coverage_status, covered, total, missing, insufficient_history, latest_trade_date, latest_net_flow_yi, net_flow_5d_yi, cumulative_5d_status, net_flow_20d_yi, cumulative_20d_status}`；`status`：`ok`｜`partial`（覆盖不全，数值 null）｜`unavailable`｜`stale`。最新日为「该指数自己最近一个有效单日」；5/20 日累计要求该指数代理 ETF 在窗口每个交易日均有效齐全，否则 `null` + `insufficient_history`/`stale`。
- `cumulative`、`net_subscription_streak`、`breadth`、`topup` 字段形状与直接口径一致：
  - `breadth`：`{status, trade_date, basis:"proxy_etfs", net_subscribe_funds, valid_funds, breadth_pct, net_subscribe_indices, valid_indices}`——ETF 层面统计最新有效日代理 ETF 中份额增加只数/有效只数；指数层面统计「有完整有效代理数据（`status=ok`）的跟踪指数」中当日代理 ETF 合计净申购的指数数/有效指数数（即「注明 n」）。
  - `topup`：沿用 `quant/config.json` 的 `topup_threshold` 与 `topup_excluded_periods`，按**全部代理 ETF 合计单日估算净申赎**与阈值比较（`is_topup = valid ∧ net_flow_yi > τ ∧ not excluded`）；`note` 明确「代理 ETF 合计超过阈值的观察标签，不代表机构行为确认，也不代表你持有的场外基金真实申赎」；scope 与 `/api/topup`（核心池）、直接口径（配置基金）均不同，结果不可互相替代。
- `sample`：`{start, end, snapshot_dates, valid_single_day_days, required_for_20d:20, short_sample, notice}`（`valid_single_day_days` 为合计有效完整单日数）；`notice` 含样本区间/快照日数/单日区间数/20 日样本不足提示/估算口径/代理免责。
- `coverage`：`{tracked_indices, indices_ok, indices_partial, indices_unavailable, proxy_etfs, with_share_series, with_history, with_latest_interval, missing, insufficient_history}`。
- `status`（合计）：`ok`（全部跟踪指数 `ok` 且至少一个合计有效单日）｜`partial`（有代理份额历史但覆盖不全，或无有效完整单日样本如仅跨期/stale）｜`unavailable`（无跟踪指数、无代理 ETF 或无任何代理 ETF 具备 ≥2 行份额历史）。`unavailable` 时 `daily/bridged/by_index/indices` 为空数组、累计 `insufficient_history`/null、不报错；直接口径照常返回。
- warnings：`ETF_PROXY_CALIBER`（info，口径与免责）、`ETF_PROXY_COVERAGE_PARTIAL`（warn，列明覆盖不全的指数/缺失与历史不足代码）、`ETF_PROXY_UNAVAILABLE`（warn）、`ETF_PROXY_SAMPLE_SHORT`（info）、`ETF_PROXY_STALE`（warn）。
- 实测（示例场外配置，2026-12-15）：跟踪指数 000300/000016/000905；代理 ETF 并集 8 只：沪深300 core 4 只（159919、510300、510310、510330）、上证50 core 1 只（510050）、中证500 core 3 只（159922、510500、512500）；13 个单日有效样本（11-27 +32.23、11-30 +192.65、12-01 −143.89、12-02 −5.98、12-03 −17.95、12-04 +8.09、12-07 +173.74、12-08 +81.93、12-09 −15.49、12-10 +13.31、12-11 +22.74、12-14 +31.03、12-15 −15.54 亿元）；bridged 2 条（11-16→11-20 +699.97、11-20→11-26 +1097.36，跨 4 日）；5 日累计 **+36.05 亿元**（12-09 至 12-15），20 日 `insufficient_history`（covered_days=13）；连续净申购 0 日（最新日 −15.54 ≤ 0）；广度 ETF 层面 3/8 = 37.5%、指数层面 1/3；托底 2 日（11-30 +192.65、12-07 +173.74 > 100）；按指数最新/5 日：沪深300 +1.39/−1.94、上证50 −1.95/−5.98、中证500 −14.98/+43.97 亿元；直接口径同时保持 `partial`/全 `null`。

### 2.6 ⑤ 纪律提醒（只陈述事实与用户自设规则）

**两类规则**

1. 再平衡偏离（按指数，`kind = "deviation"`, `scope = "index"`）：
   - `deviation_pp = actual_pct − target_pct`，`actual_pct = E_k`，`target_pct` 为 `policy.targets` 按指数归一后的目标（小数→% 保留 2 位）。
   - 触发条件：`|deviation_pp| ≥ deviation_pp_threshold`（含等于）。`status`：`triggered` ｜ `ok`（未达阈值）｜ `not_evaluated`（该指数没有目标）｜ `not_configured`（未设 targets 或未设 deviation_pp）。容忍度缺失时仍可显示偏离数值，但不判定。
   - 按每个已解析且被持有的指数各一条。
2. 回撤复核（`kind = "drawdown_review"`）：
   - `scope = "holding"`：每只 supported 且指数已解析、1 年回撤可得的基金一条；`drawdown_pct = drawdown_1y_pct`（负值，%），触发条件 `−drawdown_pct ≥ drawdown_review_pct`（即幅度达到阈值，含等于）。
   - `scope = "portfolio_proxy"`：若组代理可得，追加一条，用 `portfolio_proxy.drawdown_1y_pct` 与同一阈值比较。
   - `status`：`triggered` ｜ `ok` ｜ `not_configured`（未配置阈值）｜ `not_evaluated`（缺回撤读数）。
   - 说明：未接入个人成本价与实际持仓市值，**不计算个人账户的持有收益回撤**；本项以跟踪指数（或组合指数代理）距 1 年高点回撤作为代理，仅是用户自设的复核提醒规则，不是止损指令。

**措辞规范（硬约束，后端生成文案与前端展示都必须通过）**

- 每条 `message` 结构固定为：「对象 + 事实读数 + 用户自设规则阈值 + 当前状态 +（用户自设规则，不构成投资建议）」。
- 允许的句式示例：
  - 「指数暴露『沪深300』实际 40.0%，自设目标 40.0%，偏离 0.0pp；用户规则：偏离绝对值达到 5.0pp 时复核。当前状态：未触发（用户自设规则）。」
  - 「510300 跟踪的沪深300 距 1 年高点回撤 21.11%，达到用户自设复核阈值 15.0%。当前状态：触发（用户自设规则，仅陈述事实，不构成投资建议）。」
  - 「组合指数代理距 1 年高点回撤 29.49%，达到用户自设复核阈值 15.0%。当前状态：触发（用户自设规则）。」
- **禁止出现**：带「建议」的买入/卖出/加仓/减仓/调仓/持有类祈使句，以及「目标价」「仓位建议」「抄底」「逃顶」「必涨」「稳赚」等预测/指令性措辞。允许中性的状态名「未触发」「触发」「未配置」与用户规则标签「再平衡提醒 / 回撤复核」；「再平衡偏离」只描述偏离事实与用户自定容忍度，不输出「应买入/应卖出某基金」。
- 全局固定免责声明（页头/页脚同时出现）：「本页仅基于公开数据做事实监测与用户自设规则提示，不构成投资建议，也不代表任何机构持仓或交易确认。」
- 验收时对 API `discipline[].message` 与页面静态文案做禁用词扫描（至少覆盖：建议买入、建议卖出、买入建议、卖出建议、建议加仓、建议减仓、目标价、仓位建议、抄底、逃顶），命中即失败。

### 2.7 ⑥ 判断支持 `judgment`（REVIEW_FIX_SPEC §1；纯新增，不改 exposure/valuation/discipline 旧字段口径）

`state="ready"` 时顶层恒有对象 `judgment`，`state="empty_config"` 时为 `null`。合规边界：三块判断均为「公开数据档位归纳」或「按用户自设阈值与固定规则是否命中复核条件」，不预测收益、不输出交易动作，不构成投资建议。`judgment.disclaimer` 固定为「以下档位、集中度结论与复核提示仅由公开数据与用户自设阈值按固定规则计算，是事实归纳与规则触发结果，不构成投资建议。」；`judgment.method` 给出三块的方法固定说明；`judgment.thresholds` 给出五个阈值的生效值与来源 `{value, source: "default"|"policy"}`（默认 30/70/50/50/80）。

#### 2.7.1 估值档位 `judgment.valuation[]`

- 范围/顺序：与 `exposure.by_index` 相同的已纳入持有指数（`mapping_mode` 非 null），顺序一致；无已纳入指数时为 `[]`。只读现有 `valuation[]` 的 `pe_percentile_pct`/`pb_percentile_pct`（已按 10 年窗口严格小于法保留 1 位小数）、`pe_ttm`/`pb`、`pe_source`/`pb_source`、`pe_as_of`/`pb_as_of`、`pe_percentile_window`/`pb_percentile_window`，不重算分位、不使用蛋卷自带分位。
- 单指标（PE/PB 各算一次）：当前值与其历史分位均非 null 时，`pct ≤ low → low/偏低`、`pct ≥ high → high/偏高`、其余 `neutral/中性`（含等号）；当前值缺失 → `insufficient/数据不足`、`reason="value_missing"`；当前值有但历史分位 null → `insufficient`、`reason="percentile_missing"`。缺失绝不按 0、50 或任何默认值代入。指标字段：`{available, percentile_pct, tier, tier_label, reason, current, source, as_of, window}`。
- 综合（`method="pe_pb_score_sum"`）：仅对可得指标计分（偏低=-1、中性=0、偏高=+1），`score=Σ`；`score ≤ -1 → low`、`score=0 → neutral`、`score ≥ 1 → high`；无任何可得指标 → `score=null`、`tier="insufficient"`、`tier_label="数据不足"`。`basis` 为可得指标（保持 `["pe","pb"]` 顺序），`missing` 为不可得指标，二者互斥且并集恒为 `["pe","pb"]`；PE/PB 均为可得且档位一低一高时 `message` 注明方向分歧（综合取中性）。
- 每项字段：`{index, index_code, tier, tier_label, score, method, basis, missing, pe, pb, thresholds:{low_pct:{value,source},high_pct:{value,source}}, as_of, message}`；`as_of` 取可得指标 `as_of` 最大值，全不可得为 null。`message` 由后端模板统一生成，含指数名、综合档位、各可得指标分位与档位、不可得指标「数据不足」与原因、阈值及来源（默认或 `policy.<字段>`）、固定免责短语。

#### 2.7.2 重叠/集中度结论 `judgment.concentration`

- 只读 `exposure.by_index`、`duplicates`、`concentration` 与 `duplicate_exposure_pct`（指标口径不变）；未识别/未纳入权重只在 `unresolved_weight_pct` 与风格残差中，不进入 `by_index` 或分母。`metrics`：`duplicate_exposure_pct`（所有 `fund_count≥2` 的指数暴露之和，仅展示）、`max_duplicate_index_pct`（重复指数中最大单项暴露，无则 null）、`top1_index_pct`/`top3_index_pct`/`top3_indices`/`index_hhi`/`effective_n`/`coverage_pct`（直接复用 `exposure.concentration` 同名字段）。
- 判定（比较取暴露 2 位小数结果，含等号，容差 `1e-9`）：`exposure.concentration.status=="unavailable"`（`resolved_weight_pct=0`）→ `status="unevaluated"`、`status_label="未评估"`、`reason="no_resolved_exposure"`，metrics 数值 null、`top3_indices=[]`、`coverage_pct=0.0`、`triggers=[]`、`partial_coverage=false`、`message` 含「暂无可解析的指数暴露（已解析权重 0.0%）」。否则按顺序判：① 对每个 `fund_count≥2` 且 `weight_pct ≥ duplicate_exposure_review_pct` 的指数各出一条 `duplicate_index`（按暴露降序、代码升序）——**重复按单指数判断，不用合计值代替**；② `top1_index_pct ≥ top1_review_pct` → `top1`（带 Top1 指数）；③ `top3_index_pct ≥ top3_review_pct` → `top3`（index/index_code null）。`triggers` 非空 → `elevated/偏高`，否则 `normal/正常`，`reason=null`。
- 字段：`{status, status_label, reason, metrics, partial_coverage, thresholds:{duplicate_exposure_review_pct, top1_review_pct, top3_review_pct}, triggers, message}`；`triggers[]` 元素 `{rule, index, index_code, value_pct, threshold_pct, threshold_source, message}`。`message` 列出全部触发规则、实际值、阈值与来源（默认或 `policy.<字段>`）、`coverage_pct`；无触发写「未达到任何复核阈值」。`coverage_pct < 100` 时 `partial_coverage=true`，仍按已解析指数暴露判定，`message` 明写「仅基于已解析指数暴露（覆盖 X%），未解析权重不计入分子与分母，结论不代表整体组合」，并在顶层追加 warning `JUDGMENT_COVERAGE_PARTIAL`（warn，scope `judgment:concentration`）；未评估时不附该 warning。

#### 2.7.3 增减仓复核 `judgment.rebalance_review`

- 范围：对 `exposure.by_index` 每个已纳入持有指数各一条 `items[]`（顺序一致），不汇总为单一组合方向；`summary` 恒含 `{total, increase_review, decrease_review, none, not_configured_target, insufficient_data}` 且各状态计数之和 = total；`note` 固定为「各指数条目相互独立，不汇总为单一组合方向；同一组合可能同时出现触发增加敞口复核与触发降低敞口复核的条目。」。
- 输入：`actual_pct=exposure.by_index[].weight_pct`、`target_pct=exposure.by_index[].target_weight_pct`（policy.targets 归一后）、`D=deviation_pp`、`T_dev=policy.deviation_pp`、`V=judgment.valuation` 同指数综合档位、`C=judgment.concentration.status`。
- 状态判定顺序（先到先得）：
  1. `policy.targets` 为空或该指数无目标 → `status="not_configured_target"`、`status_label="未配置目标"`（即使 V/C 缺失也归此；`target_pct`/`deviation_pp` 为 null，`matched_rules=[]`、`missing=[]`，不做个性化方向判定）。
  2. 目标存在但任一必需输入不可得 → `status="insufficient_data"`、`status_label="数据不足"`；`missing[]` 按序列出全部缺失项：`deviation_pp`（`T_dev` 未配置）→ 文案「未配置偏离容忍度 policy.deviation_pp」；`valuation`（综合档位 `insufficient`）→「估值档位数据不足」；`concentration`（`unevaluated`）→「集中度结论未评估」。不输出方向性复核提示。
  3. 输入齐全（`T_dev > 0`）按固定规则（含等号，容差 `1e-9`）：**R1** `D ≥ +T_dev` 且 `V=high` → `overweight_and_high_valuation`；**R2** `D ≥ +T_dev` 且 `C=elevated` → `overweight_and_elevated_concentration`；**R3** `D ≤ −T_dev` 且 `V=low` 且 `C=normal` → `underweight_low_valuation_normal_concentration`。命中 R1 或 R2 → `decrease_review`/「触发降低敞口复核」；否则命中 R3 → `increase_review`/「触发增加敞口复核」；否则 `none`/「无规则触发」、`matched_rules=[]`。`matched_rules` 按 R1、R2、R3 顺序列出全部命中项。

真值表（目标、`T_dev`、`V`、`C` 均可且 `T_dev>0` 时）：

| 偏离 D | 估值 V | 集中度 C | status | matched_rules |
| --- | --- | --- | --- | --- |
| D ≥ +T_dev | 偏高 | 正常 | decrease_review | R1 |
| D ≥ +T_dev | 偏高 | 偏高 | decrease_review | R1, R2 |
| D ≥ +T_dev | 中性或偏低 | 偏高 | decrease_review | R2 |
| D ≥ +T_dev | 中性或偏低 | 正常 | none | — |
| −T_dev < D < +T_dev | 任意可得 | 正常或偏高 | none | — |
| D ≤ −T_dev | 偏低 | 正常 | increase_review | R3 |
| D ≤ −T_dev | 偏低 | 偏高 | none | — |
| D ≤ −T_dev | 中性或偏高 | 正常或偏高 | none | — |

- 每项字段：`{index, index_code, status, status_label, actual_pct, target_pct, deviation_pp, deviation_threshold_pp, valuation_tier, valuation_tier_label, concentration_status, concentration_status_label, coverage_pct, thresholds:{deviation_pp, valuation_low_pct, valuation_high_pct, duplicate_exposure_review_pct, top1_review_pct, top3_review_pct}, matched_rules, missing, message}`。`deviation_pp` 无默认值：未配置时 `deviation_threshold_pp=null`、`thresholds.deviation_pp={"value":null,"source":null}`；其余五项来源同 §1.2（default/policy）。`target_pct`/`deviation_pp` 在未配置目标时为 null；`valuation_tier` 取综合档位（不可得为 `insufficient`）；`concentration_status` 取 §2.7.2 的 `status`；`coverage_pct` 取集中度 metrics。
- `message` 由后端统一模板生成，必须与 status、matched_rules 一致并含实际值、目标、偏离、V、C、阈值与来源、命中规则与固定免责短语（仅按用户自设规则生成的复核提示，不构成投资建议）；对 `partial_coverage=true` 的 increase/decrease 条目在「覆盖 X%」后加注「集中度仅基于已解析指数暴露」。未配置目标文案使用「不进行增减规则复核」（避免禁用词子串「减仓」）。
- **禁用词硬约束**：对 `judgment` 下所有面向用户字符串（disclaimer 除外处理规则见下、method、note、tier_label/status_label、message、triggers[].message 等）先删除固定短语「不构成投资建议」，剩余文本去空白、大小写不敏感后不得包含：建议买入、建议卖出、买入建议、卖出建议、建议加仓、建议减仓、建议调仓、建议持有、加仓、减仓、买入、卖出、推荐、应买、应卖、目标价、仓位建议、抄底、逃顶、必涨、稳赚、看多、看空。命中即失败。

---

## 3. 外部数据源实测（截至 2026-12-16 上午，Asia/Shanghai）

**网络环境**：本机系统代理为 `127.0.0.1:7890`（Windows IE 代理开关为关但端口在监听）；以下实测统一用 Python `urllib` 经 `ProxyHandler({"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})` 发出，浏览器 UA，按源带 `Referer`。所有用到的源均**无需 token / 账号**。延迟为单次实测波动范围，仅供超时设置参考；部署环境必须显式配置 `HTTPS_PROXY`/`HTTP_PROXY`（urllib 默认读取环境变量），并允许缓存刷新失败时保留旧缓存降级。

### 3.1 中证指数官网 · 指数估值快照

- 请求：`GET https://www.csindex.com.cn/csindex-home/data-service/indexValuation`；Headers：浏览器 UA、`Referer: https://www.csindex.com.cn/`。实测 200，约 0.13–0.35 s。
- 响应：`{"code":"200","msg":"Success","data":{"tradeDate":"20261215","indexValuations":[{"tradeDate":"20261215","indexName":"上证指数","indexNameEn":"SSE Index","pe":15.68,"peg":14.52,"pb":1.36,"dp":2.48,"peLastYear":16.21,"pegLastYear":15.49,"pbLastYear":1.46}, ...]}}`；共 8 条：上证指数、上证180、上证50、沪深300、上证380、红利指数、中证红利、中证500。
- 字段映射（已从官网页面脚本核对：`peList`：静态市盈率 `pe`、滚动市盈率 `peg`、市净率 `pb`、股息率 `dp`）：`pe` = 静态市盈率（倍）；`peg` = **滚动市盈率 PE(TTM)（倍）**；`pb` = 市净率（倍）；`dp` = 股息率（%，如 2.92 即 2.92%）。
- 样本：`tradeDate=20261215`；沪深300 `pe=14.07, peg=13.16, pb=1.31, dp=2.92, peLastYear=15.19, pegLastYear=14.31, pbLastYear=1.45`；中证500 `pe=23.79, peg=21.52, pb=1.82, dp=1.79`；上证50 `pe=12.32, peg=11.90, pb=1.20, dp=3.52`；上证180 `pe=12.60, peg=12.18, pb=1.15, dp=3.21`；上证指数 `pe=15.68, peg=14.52, pb=1.36, dp=2.48`。
- 覆盖：本页 13 个候选指数中仅 000001（基准）、000010、000016、000300、000905 在快照清单；其余 8 个不在。**用途**：PE(TTM) 最新值（清单内）；PB/股息率仅作蛋卷未覆盖时的回退/交叉核对（本轮持仓指数均已被蛋卷覆盖，实际回退只命中基准 000001）。
- 回退与失败判定（REVIEW_FIX_SPEC §4.2）：该源成功须 JSON 对象、`code` 为 `"200"`/`200`、`data` 为对象、`tradeDate` 可归一为日期、`indexValuations` 非空且至少 1 条含 `indexName` 与有限正数 `peg`/`pb`/`dp`；失败（业务码非 200 → `business_code`，`data` 缺失/null/非对象 → `invalid_structure`，空数组/全无效/日期无效 → `invalid_value`，限流/空 body 等）一律抛带 `category` 的 `SourceError`，**绝不返回半成品或把失败当未覆盖**；refresh 沿用旧 `csindex.valuation` 整分区并标 `carried_from=旧 as_of`，无旧值写 `{"as_of":null,"items":[]}` + error `carried=false`。读取侧 PE 最新值仍优先中证快照，失败/缺失时按现有规则改用 `indexCsiDsPe` 最后一点、PB/股息率按 §2.3。

### 3.2 中证指数官网 · 滚动市盈率历史（`indexCsiDsPe`）

- 请求：`GET https://www.csindex.com.cn/csindex-home/perf/indexCsiDsPe?indexCode=000300`；UA + `Referer: https://www.csindex.com.cn/`。实测 200；返回体约 310 KB（000300）；经代理耗时波动大：000300 5.66 s、000905 18.64 s、000852 13.44 s、000688 7.31 s、000510 0.93 s、000698 1.55 s、000010 11.37 s、000018 7.70 s、000906 4.26 s、000016 1.13 s、000001 14.69 s。**超时建议 ≥45 s、重试 1–2 次、仅离线刷新，不在页面请求中调用**。
- 响应：`{"code":"200","msg":"Success","data":[{"tradeDate":"20110628","indexName":"沪深300","indexNameEn":"CSI 300","peg":14.32}, ...]}`；`peg` 为滚动市盈率（倍），按交易日日频。
- 实测覆盖与样本量：
  - 000300：3841 点，2011-06-28 起，最后 2026-12-15 `peg=13.16`；
  - 000905：3839 点，2011-06-28 起，最后 `peg=21.52`；
  - 000852：3653 点，2012-06-29 起，最后 `peg=25.02`；
  - 000688：1681 点，2020-07-06 起，最后 `peg=33.55`；
  - 000510：595 点，2024-09-02 起，最后 `peg=14.44`；
  - 000698：897 点，2023-07-07 起，最后 `peg=40.46`；
  - 000010：3839 点，最后 `12.18`；000018：3839 点，最后 `7.97`；000906：3839 点，最后 `14.31`；000016：3839 点，最后 `11.90`；000001：3837 点，最后 `14.52`。
  - 399006、399673、399330：HTTP 200、`code=200`、`msg=Success`、`data=[]` → 视为**合法未覆盖**（fetcher 返回 `None`，refresh 记 `not_covered`、不沿用旧键、不计成功、不进 errors），读取侧回退蛋卷。
- 用途：PE(TTM) 最新值（清单外中证指数）、PE 近 10 年分位、ERP 历史分位（与 Y10 对齐）。
- 失败判定：`code` 非 200 → `business_code`；`data` 缺失/`null`/非数组 → `invalid_structure`；非空但零有效点 → `invalid_value`；网络/空 body/限流/非 JSON 归对应 category。失败时 refresh 沿用旧 `csindex.pe_history[code]` 键并标 `carried_from=旧 as_of`（无有效旧键不写该键）；读取侧 PE 回退蛋卷（仅 399006、399330 有；399673 无 → 暂无估值），分位 null。

### 3.3 蛋卷基金估值中心（雪球旗下）· 当前估值

- 请求：`GET https://danjuanfunds.com/djapi/index_eva/dj`（列表，63 条）或 `GET https://danjuanfunds.com/djapi/index_eva/detail/SH000300`；Headers 必须带 `Referer: https://danjuanfunds.com/djmodule/value-center` 且用浏览器 UA（实测不带 Referer 的 curl 返回 403；带上后 200，约 0.15–0.20 s）。
- 响应样本（detail/SH000300）：`{"data":{"index_code":"SH000300","name":"沪深300","pe":13.1785,"pb":1.367,"pe_percentile":0.5928,"pb_percentile":0.2936,"roe":0.1037,"yeild":0.0296,"ts":1797264000000,"eva_type":"mid","bond_yeild":0.05,"begin_at":1472486400000,"peg":0.9932,"pb_over_history":0.7064,"pe_over_history":0.4072,"date":"12-15"},"result_code":0}`。
- 字段映射：`pe`=市盈率（倍，按主源规则用于非中证覆盖的 399006/399330 回退）；`pb`=市净率（倍）；`pe_percentile`/`pb_percentile`=数据源自带分位（0–1，仅核对用）；`roe`=净资产收益率（小数，×100 为 %）；`yeild`=股息率（小数，×100 为 %）；`ts`=毫秒时间戳（北京时间 2026-12-15 00:00 对应 `1797264000000`，必须按 Asia/Shanghai 转日期）；`eva_type`=蛋卷估值标签（low/mid/high，**带有平台判断，不展示、不参与规则**）；`bond_yeild=0.05` 为模型固定参数，**不用于 ERP**；`peg=0.9932` 为 PEG 比率，**不当作 PE TTM**；`begin_at` 为历史起点。
- 实测覆盖：列表 63 条中命中本页 8 个指数：`SH000300` 沪深300、`SH000016` 上证50、`SH000905` 中证500、`SH000852` 中证1000、`SH000688` 科创50、`SZ399006` 创业板指（列表名「创业板」）、`SH000010` 上证180、`SZ399330` 深证100。**未覆盖**：`SH000510` 中证A500、`SH000698` 科创100、`SZ399673` 创业板50、`SH000018` 上证180金融、`SH000906` 中证800、`SH000001` 上证综指。
- 实测样本（2026-12-15，全部 63 条中 `ts=1797264000000`）：沪深300 pe 13.1785 / pb 1.367 / roe 0.1037 / yeild 0.0296；上证50 pe 11.8308 / pb 1.2798 / yeild 0.0355；中证500 pe 26.0812 / pb 1.9203 / yeild 0.0181；中证1000 pe 36.0194 / pb 1.9442 / yeild 0.0133；科创50 pe 44.0233 / pb 7.6471 / yeild 0.0016；创业板指 pe 26.9567 / pb 3.8641 / yeild 0.0132；上证180 pe 12.2028 / pb 1.2264 / yeild 0.0326；深证100 pe 17.6334 / pb 2.4327 / yeild 0.0218。
- 用途：PB、股息率、ROE（主源）；399006/399330 的 PE(TTM) 回退；PB 分位与（对 399006/399330）PE 分位的周频历史来源。
- 失败判定（REVIEW_FIX_SPEC §4.2）：响应须为 JSON 对象、`result_code` 为整数 0、`data` 为对象、`items` 为非空数组且至少 1 条可解析出合法 `index_code`（`^(SH|SZ)\d{6}$`）、有效 `ts` 日期与至少一个有限正数估值字段，`as_of` 非空；`result_code` 非 0/缺失（如 `200007 api参数缺少`、`300001 请重新登录`）→ `business_code`，`data` 缺失/null → `invalid_structure`，`items` 为 `[]` 或非空全无效 → `invalid_value`，HTML/限流页 → `rate_limited`/`invalid_json`（均 throws，绝不当未覆盖）。响应整体有效但所需指数代码不在 `current` 中 → 这些代码记 `not_covered`（不写键、不 carry、无 error）；整源失败 → 沿用旧 `danjuan.current`（仅保留所需代码）与旧 `as_of`，`danjuan.carried_from=旧 carried_from or 旧 as_of`。读取侧缺字段时用中证 `indexValuation` 的 pb/dp（仅清单内）→ 否则 null「暂无估值」；不绕过登录、不伪造。

### 3.4 蛋卷基金 · PE / PB 历史（周频）

- 请求：`GET https://danjuanfunds.com/djapi/index_eva/pe_history/{code}?day=all`、`GET https://danjuanfunds.com/djapi/index_eva/pb_history/{code}?day=all`；同一 Referer；约 0.22–0.27 s；响应约 17–18 KB。
- 响应：`{"data":{"index_eva_pe_growths":[{"pe":12.9637,"ts":1481731200000}, ...],"horizontal_lines":...},"result_code":0}`；PB 为 `index_eva_pb_growths:[{"pb":...,"ts":...}]`。
- 实测：沪深300/上证50/中证500/中证1000/创业板指/上证180/深证100 各 517 点，首点 `ts=1481731200000`（北京时间 2016-12-15）→ 末点 `1797264000000`（北京时间 2026-12-15）；科创50 360 点，首点 2019-12-31。索引到最新值完全一致：沪深300 PE 13.1785、PB 1.367；沪深300 PB 末值 1.367。
- 参数规则：必须带 `day=all`（不带 → `result_code 200007 api参数缺少`；`day=10y`/`day=1y` → `999001 参数错误`，均为 `business_code` 失败）；`day=5y` 可用（返回约 5 年）。`roe_history?day=all` 也可用（如沪深300 自 2019-11-19，12.5 KB），但本期不用；`yeild_history`/`yield_history` 返回 `{"result_code":300001,"message":"请重新登录"}` → **股息率历史不可得**，因此不提供股息率历史分位。
- 用途：PB 分位（全部 8 个覆盖指数）、PE 分位与 ERP 分位（仅 399006、399330，因中证无历史）；其余仅交叉核对。
- 失败判定：`result_code` 必须为整数 0（`300001`/`200007`/`999001`/`600001` 等一律 `business_code`，绝不当无数据）；`data` 须为对象且对应键存在（缺失/`null` → `invalid_structure`）；键为 `[]` 才是合法未覆盖（返回 `None`，记 `not_covered`、不沿用旧键、不计成功）；非空但零有效点 → `invalid_value`。失败时 refresh 逐键沿用旧 `danjuan.pe_history[code]`/`pb_history[code]` 并标 `carried_from=旧 as_of`（无有效旧键不写）；读取侧对应分位为 null（PB/股息率当前值仍可显示）。

### 3.5 中证指数官网 · 前十大成分权重（及行业权重）

- 请求：`GET https://www.csindex.com.cn/csindex-home/index/weight/top10new/{indexCode}`；UA + Referer；约 4.4 KB；实测 200。响应：`{"code":"200","msg":"Success","data":{"updateDate":"2026-12-15","top5Sum":13.09,"top10Sum":20.92,"weightList":[{"rowNum":"1","indexCode":"000300","tradeDate":"20261215","securityCode":"600519","securityName":"贵州茅台","csiTypeL1":"主要消费","weight":4.09,"preciseWeight":4.090089545969781}, ...]}}`。
- 字段映射：`updateDate`=权重截止日；`top10Sum`=前十大合计权重（%）；`weightList[].securityCode`=股票代码；`securityName`=股票名称；`weight`=权重（%）；`csiTypeL1`=中证一级行业。
- 实测样本（2026-12-15）：000300 top10Sum 20.92，第一 600519 贵州茅台 4.09；000905 top10Sum 5.88，第一 300666 江丰电子 0.67；000852 top10Sum 3.27，第一 603236 移远通信 0.40；000510 top10Sum 19.33，第一 600519 3.78；000688 top10Sum 58.73，第一 688256 寒武纪 9.69；000698 top10Sum 25.39，第一 688037 芯源微 3.90；000010 top10Sum 25.67，第一 600519 4.97；000018 top10Sum 64.61，第一 601318 中国平安 12.93；000906 top10Sum 15.58，第一 600519 3.05；000016 top10Sum 47.69，第一 600519 10.54；000001 top10Sum 26.19，第一 688825 长鑫科技 4.41。399006、399673、399330 均返回 `updateDate:null, top10Sum:null, weightList:null`（合法未覆盖）；**判据（REVIEW_FIX_SPEC §4.2）**：只有 `code=200`、`data` 为对象、`weightList` 键存在且为 `null` 或 `[]` 时才返回 `None` 并记 `not_covered`（不沿用旧键、不靠代码前缀猜测）；`{"code":"200","data":null}`、`data:{}`、`weightList` 键缺失、`code` 非 200、`updateDate` 无效、非空但零有效条、`top10Sum` 存在但非有限正数 → 抛 `SourceError`（`business_code`/`invalid_structure`/`invalid_value`）；成功时 `top10Sum` 缺失（或 null）按个股合计回退仅限该字段。
- 可选：`GET https://www.csindex.com.cn/csindex-home/index/weight/industry-weight/{indexCode}` 返回 `{"data":{"updateDate":"2026-12-15","industryWeightList":[{"csiTypeL1":"金融","weightPct":"22.12",...}, ...]}}`（实测 000300 200）；本期仅列为可选增强，不作为必需字段。
- 回退：某指数合法未覆盖/失败且无旧值 → 该指数不参与 `index_top10`，状态 `partial`/`unavailable`，`uncovered_index_codes` 列出；失败时有有效旧键则沿用旧 `csindex.top10[code]` 并标 `carried_from=旧 as_of`；不影响基金季报口径重叠与其他模块。

### 3.6 天天基金 F10 · 基金基本概况（代码 → 名称 / 类型 / 跟踪标的）

- 请求：`GET https://fundf10.eastmoney.com/jbgk_{code}.html`；Headers：浏览器 UA、`Referer: https://fundf10.eastmoney.com/`；200，约 43–45 KB，UTF-8。约 0.14 s/只。
- 字段映射（HTML 解析）：
  - 名称：`<title>{基金简称}({code})基金基本概况 _ 基金档案 _ 天天基金网</title>` → 取括号前部分并 `strip()`；
  - 类型：表格行 `基金类型` 后第一个单元格（如 `指数型-股票`）；
  - 跟踪标的：表格行 `跟踪标的` 后第一个单元格（如 `沪深300指数`、`创业板指数(价格)`）；非指数基金为 `该基金无跟踪标的`；
  - 其他可解析但本期不用于指标：业绩比较基准、成立日期、净资产规模、份额规模、管理费率、托管费率（费率体检留待第 5 项，不在本页展示）。
- 实测样本：510300 → 沪深300ETF华泰柏瑞 / 指数型-股票 / 沪深300指数；159915 → 创业板ETF易方达 / 指数型-股票 / 创业板指数(价格)；588000 → 科创50ETF华夏 / 指数型-股票 / 上证科创板50成份指数；159352 → A500ETF南方 / 指数型-股票 / 中证A500指数；512100 → 中证1000ETF南方 / 指数型-股票 / 中证1000指数；159629 → 中证1000ETF富国 / 中证1000指数；510230 → 金融ETF国泰 / 指数型-股票 / 上证180金融股指数；588220 → 科创100ETF鹏华 / 指数型-股票 / 上证科创板100指数；159949 → 创业板50ETF华安 / 创业板50指数；159901 → 深证100ETF易方达 / 深证100指数(价格)；510050 → 上证50ETF华夏 / 上证50指数；510180 → 上证180ETF华安 / 上证180指数；512050 → A500ETF华夏 / 中证A500指数；515800 → 中证800ETF汇添富 / 中证800指数；560010、159845 → 中证1000ETF。
- 反例（必须识别为不支持）：000001 → 华夏成长混合 / 混合型-灵活 / 该基金无跟踪标的；110022 → 易方达消费行业股票A / 股票型 / 该基金无跟踪标的；999999 → 页面标题无基金简称、类型「货币型」 → 视为无效/未知代码（`degraded`/无有效名称），不得当作 ETF。
- 回退与失败（REVIEW_FIX_SPEC §4.2/§4.3）：抓取层要求 HTTP 200 且页面含可识别结构（`基金类型` 行或含 `基金基本概况` 的 title）；空 body → `empty_response`，限流/验证码/登录页 → `rate_limited`，缺可识别结构 → `invalid_structure`，均抛 `SourceError`（不再「字段置 null 不抛异常」）。refresh 采信判据为解析出有效基金简称（非空且不等于代码）与非空非 `unknown` 类型，否则记 `invalid_metadata`（999999 属此类）；F10 失败/无效时仅当旧缓存同时具备有效 `name` 与非空非 `unknown` `type` 才沿用并标 `carried_from=旧 carried_from or fetched_at`，坏旧缓存丢弃且不写该代码，error 说明 `无有效旧缓存可沿用`；**单个失败绝不影响其他基金**。读取侧未纳入元数据时名称/指数仅回退本地 `etf_basic` 展示（`METADATA_FALLBACK_LOCAL`），`status=degraded`、`mapping_mode=null`、不参与任何聚合（见 §1.3）。

### 3.7 天天基金 F10 · 季报前十大重仓股（可选股票级重叠）

- 请求：`GET https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc&code=510300&topline=10&year=2026&month=`；UA + Referer fundf10；200，约 16 KB；返回 JS 字符串 `var apidata={ content:"<div ...>..."}`，HTML 内含多个季度块（最新在前）。实测最新为「2026年3季度股票投资明细」，`截止至：2026-09-30`。
- 解析字段（t9 修复 F2）：**按 `<thead>` 表头列名映射列位置**（`股票代码`/`股票名称`/`占净值比例` 必需，`序号` 可选），兼容旧年度七列（序号、股票代码、股票名称、相关资讯、占净值比例、持股数、持仓市值）与当期九列（多出 最新价、涨跌幅）；**不得按固定下标取第 7 列**（旧年度七列第 7 列是「持仓市值（万元）」，曾导致 588000 被写成 `report_date=2025-12-31`、`top10_weight_pct=4122829.66`、单股 `792367.85` 的脏缓存）。只解析标题含「股票投资明细」的季度块；报告期取「截止至：<font>YYYY-MM-DD</font>」并与标题「YYYY年N季度」交叉校验；权重允许 `%`、千分位逗号与空白；占位行（暂无/无数据）跳过；每块取前 10 行，`weight_pct` 取占净值比例（%），`top10_weight_pct` 为前十大合计（2 位小数）。
- 严格值域校验（t9 修复 F2）：每只 `0 < weight_pct ≤ 100` 的有限数；前十大合计 `0 < sum ≤ 100 + 0.5` 容差；`top10_weight_pct` 与个股合计一致（误差 ≤0.1）；股票代码 6 位且不重复；报告期有效。表头不识别/缺列、行单元格不足、股票代码无效、权重非数字/非有限/越界、合计越界、报告期缺失或与季度标题不一致 → 抛 `HoldingsParseError`（带可诊断原因），本次解析判失败：refresh 写入 `errors[eastmoney_f10_jjcc]`、**不写/不覆盖缓存**、有效旧缓存保留（标 `carried_from`）、坏旧缓存丢弃并说明原因；摘要「基金重仓 x/N」只统计本次真正成功的条数（沿用旧缓存/失败不计成功），并给「失败 N 项」。
- 回退与结构校验（t9 F2 + REVIEW_FIX_SPEC §4.2）：`fetch_fund_holdings` 响应必须是有效 JS 外层 `var apidata={...content:"..."...}`（缺失时限流/登录页归 `rate_limited`、其余 `invalid_structure`，**不得当作无数据**）；仅在「当年页面为合法结构但无股票投资明细数据块（content 为空/仅「暂无数据」占位/仅其它明细块，parse_jjcc 返回 None）」时回退上一年；**任一年份解析失败立即抛错，不静默回退、不返回坏数据**；只有解析成功并通过 `validate_fund_holdings` 才采用；两年都合法为空返回 `None`（合法未覆盖，refresh 记 `not_covered`、**不进 errors**、不写该键、不计成功）。失败时沿用通过值域校验的旧 `fund_holdings[code]` 并标 `carried_from=旧 carried_from or report_date`；坏旧缓存丢弃并在 error 说明原因（`旧缓存同样无效已丢弃（原因）`）。读取旧缓存时同样做值域校验（`validate_fund_holdings`）：异常缓存（如历史错列数据）不展示、不参与 `fund_top10` 重叠，列入 `fund_top10.invalid_fund_codes / invalid_holdings` 并给 `FUND_HOLDINGS_INVALID`（warn），绝不透传异常数值。
- 持久化 fixture：`scripts/fixtures/jjcc_588000_2025.txt`（2025 七列：10.42/9.54/8.90…合计 54.23%）、`jjcc_588000_2026.txt`（2026 九列：寒武纪 9.61…合计 58.92%）、`jjcc_510300_2025.txt`（合计 22.74%）、`jjcc_510300_2026.txt`（合计 22.51%）；确定性测试见 `scripts/test_longterm.py` 的 `test_jjcc_holdings_parsing` / `test_holdings_cache_validation` / `test_refresh_guards`。
- 实测样本（2026-09-30）：510300 第一 300308 中际旭创 3.56%（第二 600519 贵州茅台 3.09%）；159915 第一 300750 宁德时代 13.85%；588000 第一 688256 寒武纪 9.61%；159352 第一 300308 中际旭创 2.96%；512100 第一 603083 剑桥科技 0.65%；588220 第一 688037 芯源微 3.45%。6 只样本均 200 且可解析。
- 注意：报告期滞后（当前为 2026-09-30，而估值/指数权重为 2026-12-15）；仅前十大、仅股票，不含其他持仓；不得称为实时持仓或全部持仓。
- 回退/降级：单只基金无重仓数据（两年页面均为空）→ 该基金不参与基金级重叠并列入 `uncovered_fund_codes`，`fund_top10.status = partial/unavailable`，页面显示「暂无基金持仓披露」；解析失败/值域异常 → 记 `errors`、保留有效旧缓存或丢弃坏缓存（见上），不阻塞其他基金。

### 3.8 天天基金 · 单位净值历史（可选，不用于本期核心指标）

- 请求：`GET https://api.fund.eastmoney.com/f10/lsjz?fundCode=510300&pageIndex=1&pageSize=5`；Headers：UA + `Referer: https://fundf10.eastmoney.com/`；200 JSON；约 0.2 s。
- 样本：`Data.LSJZList[0] = {"FSRQ":"2026-12-15","DWJZ":"4.0666","LJJZ":"1.8349","JZZZL":"-0.17","SGZT":"场内买入","SHZT":"场内卖出"}`。
- 用途：验证「公开净值可取得」，列为后续可选增强（如未来用实际净值替代收盘价近似）。本期净申赎仍用 `etf_daily.close`，回撤/风险用 `index_daily`，不引入净值口径混用；若后续启用需单列 `valuation_method` 与迁移说明。

### 3.9 东方财富数据中心 · 中国 10 年期国债收益率（ERP 无风险利率）

- 请求：`GET https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_TREASURYYIELD&columns=ALL&sortColumns=SOLAR_DATE&sortTypes=-1&pageSize=500&pageNumber={n}`；Headers：UA + `Referer: https://data.eastmoney.com/`；200，约 0.2 s/页。实测 `result.pages=19`、`result.count=9410`；即使 `pageSize=99999` 也只返回 500 条/页，必须翻页 19 次（约 4.5 s 全量）。
- 字段映射（已从东方财富数据页面脚本 `zmgzsyl.js` 核对）：`SOLAR_DATE`=日期；`EMM00588704`=中国国债收益率:2年；`EMM00166462`=5年；**`EMM00166466`=中国国债收益率:10年（单位 %；页面注明数据来自中国债券信息网）**；`EMM00166469`=30年；`EMM01276014`=10年−2年；美国系列为 `EMG*` 前缀；`EMM00000024` 是中国 GDP 年增率，不是收益率。只取 `EMM00166466`。
- 样本：2026-12-15 `SOLAR_DATE=2026-12-15 00:00:00`，`EMM00166466=1.501`；全量有效 10Y 观测 6232 个，范围 2002-01-04（3.2096）至 2026-12-15（1.501）。
- 用途：最新 `Y10` 与历史序列（ERP 历史分位逐点对齐；对齐规则：对每个 PE 历史日期取 ≤ 该日的最近有效 Y10，间隔 >10 个自然日则该点 ERP 丢弃）。
- 回退与失败判定（REVIEW_FIX_SPEC §4.2）：每页须为 JSON 对象且 `success is True`（或等价成功标志且 `result` 存在）、`result` 为对象、`pages` 为正整数、`result.data` 为数组，全部分页成功后有效点（有效日期 + 有限数 `EMM00166466`）非空；任一分页失败即**整源失败**（不返回残缺序列、不分页部分写入）：`success=false` → `business_code`，`result` 缺失/null、`pages` 缺失/非正整数、`data` 非数组 → `invalid_structure`，零有效点 → `invalid_value`，空 body/限流/网络错误归对应 category。failed 时 refresh 沿用旧 `treasury` 整分区并标 `carried_from=旧 carried_from or as_of`；无旧值写 `{"as_of":null,"points":[]}` + error `carried=false`，摘要写「国债沿用旧缓存（未计成功）」或「国债失败」；读取侧无缓存则 `treasury_10y_pct=null`、`erp_pct=null`、ERP 分位 null，PE/PB 等其他字段照常显示。东方财富 token 参数在页面 JS 中存在但实测不传 token 也 200；若未来要求 token，按失败降级处理，不抓取非公开接口。

### 3.10 实测失败 / 未采用的源（避免后端重复踩坑）

| 源 / 接口 | 实测结果 | 结论与降级 |
| --- | --- | --- |
| `push2.eastmoney.com/api/qt/stock/get?...secid=1.000300...`（指数/ETF 实时快照） | 经当前代理用 Python `urllib` 两次均 `RemoteDisconnected`（连接被断开）；curl 直连仅带 `fields=f57,f58,f43` 的简单请求曾返回 200（说明源可达但该路径/代理下不稳定） | 不用于本页；现有看板的腾讯/新浪源保持原样 |
| `push2his.eastmoney.com/api/qt/stock/kline/get?...secid=1.000300...` | 返回 `{"rc":102,...,"data":null}` | 不用于本页；长期页用本地 `index_daily` |
| `fundmobapi.eastmoney.com/FundMNewApi/FundMNDetailInformation`、`FundMNBasicInformation`、`FundMNInverstPosition` | HTTP 200 但 `{"Datas":null,"ErrCode":61136403,"ErrMsg":"网络繁忙，请稍后重试！"}`（多组参数/Referer 均同） | 不使用；基金元数据与持仓改用 F10 HTML 页（§3.6、§3.7） |
| `danjuanfunds.com/djapi/fund/510300` | `{"result_code":600001,"message":"该基金暂不销售,基金代码：510300"}` | 不用于基金元数据；基金元数据只用 F10 |
| `danjuanfunds.com/djapi/index_eva/yeild_history/SH000300?day=all`、`yield_history/...` | `{"result_code":300001,"message":"请重新登录"}` | 股息率历史不可得：不输出股息率历史分位（null + 注「暂无历史分位」），不要求登录、不猜测 |
| `legulegu.com` | HTTP 403 | 不采用（无可靠公开访问）；不因此把缺口改成估计值 |
| 中证 `indexCsiDsPe` 对 399006/399673/399330 | HTTP 200 但 `data=[]` | 视为无覆盖，PE 回退蛋卷（399673 两源都无 → 暂无估值） |
| 中证 `top10new` 对 399006/399673/399330 | 399006 返回 `weightList:null`；其余非中证系列无覆盖 | 指数前十大重叠只覆盖中证系列；其余指数标 `uncovered_index_codes`，不改用其他指数替代 |

### 3.11 超时、重试与回退总表

| 用途 | 主源（超时/重试） | 回退 | 全部失败时页面 |
| --- | --- | --- | --- |
| 基金名称/类型/跟踪标的 | F10 jbgk（15 s，重试 2，指数退避） | 本地 `etf_basic`（名称/指数） → 代码/未识别 | 单条基金 `degraded` + 原因；其余正常 |
| PE(TTM) 最新 + 历史 | 中证 indexValuation（15 s/2 次）+ indexCsiDsPe（45 s/2 次） | 蛋卷 list/detail（15 s/2 次，仅 399006/399330 的 PE；PB/股息率始终蛋卷主源） | 字段 null → 「暂无估值」；保留旧缓存并标 stale |
| PB / 股息率 / ROE | 蛋卷 index_eva/dj（15 s/2 次） | PB/股息率：中证 indexValuation（仅清单内）；ROE 无回退 | 字段 null；部分缺失 `partial`；无 PE/PB/股息率 → 「暂无估值」 |
| PB/PE 历史分位 | 蛋卷 pb_history/pe_history `day=all`（20 s/2 次）；PE 分位中证日频（45 s/2 次） | — | 分位 null，不影响当前值 |
| 10Y 国债 + ERP | 东财数据中心 19 页（20 s/页，每页重试 2） | 无其他源；沿用上次成功缓存 | ERP null；PE/PB 等仍显示 |
| 指数前十大权重 | 中证 top10new（20 s/2 次） | 无 | `index_top10` 部分/不可用，页面「暂无成分披露」 |
| 基金前十大重仓 | F10 jjcc（20 s/2 次） | 无 | `fund_top10` 部分/不可用，页面「暂无基金持仓披露」 |
| 本地日线/份额 | 只读 `dashboard.db`；无数据则 null/状态 | 无（不造数） | 对应指标 null + warning，其他模块正常 |

**刷新与缓存约定（采集侧，按 REVIEW_FIX_SPEC §4 修订）**：`ingest/longterm_refresh.py` 读取配置并仅抓取所需基金代码与 `mapping_mode` 非 null 的基金映射到的注册表内指数；并发 ≤4；全部结果写 `data/longterm_market.json`（原子替换，先写 `.tmp` 再 `os.replace`），保留 `fetched_at`、各分区 `as_of`、顶层 `errors[]` 与 `not_covered[]`；服务端只读该文件，不写它、不在 GET 请求中外呼。

- **fetcher 返回契约**：成功返回解析后的有效数据；**只有**上游明确表达「该指数/该基金/该字段不在覆盖范围」且满足 §4.2 合法信号（中证 PE 历史 `code=200` 且 `data=[]`、中证 top10 `code=200` 且 `weightList` 键存在为 `null`/`[]`、蛋卷历史 `result_code=0` 且对应数组 `[]`、F10 持仓合法 JS 外层下当年与上一年均无「股票投资明细」块）才返回 `None`；其余任何失败（网络/超时/非 2xx、HTTP 200 空 body、业务码非成功、非 JSON/HTML 限流页、缺必需外层字段或类型不符、字段全非法、零有效点、F10 无有效简称/类型）一律抛带 `category` 的 `SourceError`（`HoldingsParseError` 属 `invalid_value`），不得返回 `None` 或半成品。`category` 枚举：`transport`｜`empty_response`｜`invalid_json`｜`rate_limited`｜`business_code`｜`invalid_structure`｜`invalid_value`｜`invalid_metadata`｜`unresolved_index`。
- **合法未覆盖 ≠ 失败**：合法未覆盖不计成功、不标 `carried_from`、不沿用旧键（上游有效响应为权威，原值被移除/不写该键），写入 `not_covered[]`（`{source,target,reason}`），不进 `errors[]`。成功快照未列出的所需指数（中证估值快照/蛋卷当前）也记 `not_covered`。失败不计成功、不能写成空/未覆盖，必须走旧缓存保留：整分区源（中证估值快照、蛋卷当前、国债）按分区，逐键源（中证 PE 历史、top10、蛋卷 PE/PB 历史、F10 基金、F10 持仓）按 key；旧值须与失败键同源同口径，无有效旧值时该分区/键留空，不得用其它指数/基金/上一只的值顶替。
- **`carried_from` 与 `errors[]`**：被沿用的对象上写 `carried_from`（优先沿用既有 `carried_from`，保留最初成功时间，不因多轮失败改写）：市场数据取原始 `as_of`，F10 持仓取原 `report_date`，F10 基金元数据取原 `fetched_at`；本次新鲜成功对象不携带 `carried_from`。`errors[]` 只记录失败，元素 `{source,target,category,message,carried}`，`message` 含上游业务码与消息/缺失字段/校验原因，并追加 `；沿用旧缓存（as_of/report_date/fetched_at <原时间>）` 或 `；无旧缓存可沿用`；`carried` 表示是否实际沿用了旧值。
- **摘要只计本次成功**：`meta_ok` = 本次 F10 成功解析有效简称+非空类型的基金数/N；`val_ok` = 本次新鲜成功源中至少有一个可用估值字段（PE/PB/股息率）的所需指数数/N（沿用或未覆盖不计）；`top10_ok` = 本次新鲜取得 top10 的所需指数数/N；`hold_ok` = 本次成功解析并通过值域校验的基金持仓数/N；国债本次成功写 `国债 {pages} 页`，沿用旧值写 `国债沿用旧缓存（未计成功）`，失败且无旧值写 `国债失败`。全量成功摘要 `已刷新：…`；存在失败项时 `已刷新（部分源失败，旧缓存已保留或缺口已标注）：…；失败 {len(errors)} 项`。
- **刷新结果语义**：`ok` 仅表示「无失败项」，不再表示「进程跑完」；部分失败已原子写缓存时 `ok=false, partial=true, cache_written=true, errors_count=len(errors)`；致命失败（配置非法/空配置/写缓存失败/异常）`ok=false, partial=false, cache_written=false`，`message` 为 `刷新失败：…（旧缓存保留）`。CLI 退出码：`ok=true` 为 0，部分失败或致命失败为 1。
- **逐源判据**：详见 `REVIEW_FIX_SPEC.md` §4.2 表（中证估值快照/PE 历史/top10、蛋卷当前/PE-PB 历史、F10 基本概况/持仓、国债的成功、合法未覆盖、失败信号与旧缓存沿用范围）。特别地：中证 top10 的 `{"code":"200","data":null}`、`data:{}`、`weightList` 键缺失均为失败而非未覆盖；蛋卷 `result_code` 缺失或 `300001`/`200007`/`999001`/`600001` 等一律为 `business_code` 失败；F10 季报持仓缺 `var apidata`/`content` 结构时不得当作「无数据」。

---

## 4. API 契约（前后端并行依据）

### 4.1 通用约定

- 前缀 `/api/longterm`；JSON UTF-8；时间 `YYYY-MM-DD`，时间戳 ISO 8601 带 `+08:00`；时区 Asia/Shanghai。
- 单位：金额「亿元」（2 位小数，库内元）；份额「亿份」（4 位小数，库内份）；权重/暴露/分位/股息率/ROE/回撤幅度/波动率/收益率「%」（数值如 2.96 表示 2.96%，回撤为负值）；偏离与 ERP「pp」（百分点）；PE/PB「倍」；指数点位「点」；`net_flow_yi` 带符号（正=净申购估算，负=净赎回估算）。
- 所有数值字段在没有数据时**返回 `null`，不省略键**，并给 `status`/`missing`/`warnings`；前端不得把 null 显示成 0 或「—」以外的推断值（可按状态显示「暂无估值 / 样本不足 / 份额源未日更 / 未触发」等）。
- 顶层公共字段：`state`（`ready`｜`empty_config`）、`as_of`、`generated_at`、`disclaimer`、`sources[]`、`warnings[]`。`warnings[]` 元素：`{code, level: "info"|"warn"|"error", scope, message}`。`sources[]` 元素：`{id, name, as_of}`。
- 主要 warning code：`CONFIG_MISSING`、`CONFIG_EMPTY`、`METADATA_MISSING`（warn，元数据不可信：缺有效简称或类型缺失/unknown，`mapping_mode=null`、不参与任何聚合）、`METADATA_FALLBACK_LOCAL`（info，本地池仅用于展示、不参与聚合）、`INDEX_UNRESOLVED`（warn，仅元数据可信的指数型基金跟踪标的无法归一）、`INDEX_UNSUPPORTED`（warn，解析/配置的指数代码不在规范注册表内，不纳入聚合、仅展示；替换旧 `PROXY_INDEX_UNSUPPORTED`）、`INDEX_OVERRIDE_IGNORED`（warn，元数据不可信时配置的 `index/index_code` 未生效仅展示）、`FUND_TYPE_UNSUPPORTED`（warn，已知非指数型且未获有效参考指数代理）、`INDEX_FUND_PROXY_CALIBER`（info，场外 ETF 联接/普通指数/指数增强/LOF 按跟踪指数代理的中性口径说明）、`REFERENCE_INDEX_PROXY`（warn，主动基金经配置手动参考指数以 `manual_proxy` 纳入）、`ETF_PROXY_CALIBER`（info，场内 ETF 指数代理口径与免责）、`ETF_PROXY_COVERAGE_PARTIAL`（warn，代理 ETF 覆盖不全/无有效单日样本）、`ETF_PROXY_UNAVAILABLE`（warn，代理口径不可用）、`ETF_PROXY_SAMPLE_SHORT`（info，代理单日有效样本 < 20）、`ETF_PROXY_STALE`（warn，代理口径份额源未日更）、`FUND_HOLDINGS_INVALID`（warn，基金季报前十大重仓缓存值域异常已忽略不参与重叠）、`CACHE_MISSING`、`CACHE_STALE`、`CACHE_CONFIG_MISMATCH`、`CACHE_CARRIED`（warn，scope `cache`，部分数据源上次刷新失败、相关读数沿用旧缓存；message 列明 `partition[键]（carried_from）`）、`JUDGMENT_COVERAGE_PARTIAL`（warn，scope `judgment:concentration`，仅集中度可评估且 `partial_coverage=true` 时：结论仅基于已解析指数暴露，未解析权重不计入分子与分母）、`VALUATION_UNAVAILABLE`、`VALUATION_PARTIAL`、`TREASURY_UNAVAILABLE`、`CONSTITUENTS_UNAVAILABLE`、`FUND_HOLDINGS_UNAVAILABLE`、`POLICY_PARTIAL_TARGETS`、`SHARE_SAMPLE_SHORT`、`SHARE_GAP_BRIDGED`、`SHARE_COVERAGE_PARTIAL`、`SHARE_STALE`、`HISTORY_INSUFFICIENT`、`RISK_HISTORY_SHORT`、`INDEX_DAILY_MISSING`、`PROXY_PARTIAL`。
- 状态枚举（各模块）：`ok` / `partial` / `degraded` / `unavailable` / `insufficient_history` / `stale` / `not_configured` / `not_evaluated` / `triggered`；`judgment` 新增：估值档位 `low|neutral|high|insufficient`、集中度结论 `normal|elevated|unevaluated`、增减仓复核 `increase_review|decrease_review|none|not_configured_target|insufficient_data`。

### 4.2 `GET /api/longterm/overview`

无路径/查询参数（不接受或忽略未知参数）。返回页面全部数据，一次请求；只读本地库与缓存文件，不访问外网。缓存：进程内 30 s TTL，且以 `config/funds.json` mtime、`data/dashboard.db` mtime、`data/longterm_market.json` mtime 变化立即失效；DB/缓存文件不存在或损坏不 5xx（降级返回 + warnings）。

**响应结构（示例为 2026-12-15 数据 + 实测缓存；`…` 表示同类元素省略）**

```jsonc
{
  "state": "ready",
  "as_of": "2026-12-15",
  "generated_at": "2026-12-16T11:20:00+08:00",
  "disclaimer": "本页仅基于公开数据做事实监测与用户自设规则提示，不构成投资建议，也不代表任何机构持仓或交易确认。",
  "sources": [
    {"id": "local_db", "name": "本地 dashboard.db（只读）：index_daily / etf_daily / etf_share", "as_of": "2026-12-15"},
    {"id": "csindex_official", "name": "中证指数官网：估值快照 / 滚动市盈率历史 / 前十大权重", "as_of": "2026-12-15"},
    {"id": "danjuan", "name": "蛋卷基金估值中心：PB / 股息率 / ROE / PE-PB 周频历史", "as_of": "2026-12-15"},
    {"id": "eastmoney_f10", "name": "天天基金 F10：基本概况 / 季报前十大重仓", "as_of": "2026-09-30"},
    {"id": "eastmoney_treasury", "name": "东方财富数据中心：中国 10 年期国债收益率（中国债券信息网）", "as_of": "2026-12-15"}
  ],
  "warnings": [
    {"code": "SHARE_SAMPLE_SHORT", "level": "warn", "scope": "flows", "message": "份额快照仅覆盖 2026-11-16 至 2026-12-15（16 个快照日、13 个相邻单日区间），20 日累计净申赎样本不足；净申赎为份额变动×收盘价估算，非官方申赎确认。"}
  ],
  "config": {
    "path": "config/funds.json",
    "present": true,
    "weight_mode": "explicit",
    "policy": {
      "configured": true,
      "targets": [
        {"key": "000300", "index": "沪深300", "index_code": "000300", "target_weight_pct": 40.0},
        {"key": "000905", "index": "中证500", "index_code": "000905", "target_weight_pct": 20.0},
        {"key": "000688", "index": "科创50", "index_code": "000688", "target_weight_pct": 15.0},
        {"key": "399006", "index": "创业板指", "index_code": "399006", "target_weight_pct": 15.0},
        {"key": "000852", "index": "中证1000", "index_code": "000852", "target_weight_pct": 10.0}
      ],
      "deviation_pp": 5.0,
      "drawdown_review_pct": 15.0,
      "valuation_low_pct": null,
      "valuation_high_pct": null,
      "duplicate_exposure_review_pct": null,
      "top1_review_pct": null,
      "top3_review_pct": null
    }
  },
  "meta": {
    "local_db_latest_trade_date": "2026-12-15",
    "risk_window": {"start": "2023-10-09", "end": "2026-12-15", "trading_days": 775},
    "market_cache": {"present": true, "fetched_at": "2026-12-16T11:15:00+08:00", "age_seconds": 300, "stale": false, "config_match": true,
                     "carried": [{"partition": "csindex.valuation", "key": "-", "carried_from": "2026-11-28"},
                                 {"partition": "fund_holdings", "key": "510300", "carried_from": "2026-06-30"}]},
    "valuation_as_of": "2026-12-15",
    "treasury_as_of": "2026-12-15",
    "share_sample": {"start": "2026-11-16", "end": "2026-12-15", "snapshot_dates": 16, "valid_single_day_days": 13, "required_for_20d": 20, "short_sample": true}
  },
  "funds": [
    {"code": "510300", "name": "沪深300ETF华泰柏瑞", "type": "指数型-股票", "supported": true, "status": "ok", "mapping_mode": "tracked_index",
     "weight_raw": 30.0, "weight_basis": "explicit", "weight_pct": 30.0,
     "index": "沪深300", "index_code": "000300", "style": "大盘",
     "name_source": "eastmoney_f10", "index_source": "auto", "warnings": []},
    {"code": "110020", "name": "易方达沪深300ETF联接A", "type": "指数型-股票", "supported": true, "status": "ok", "mapping_mode": "tracked_index",
     "weight_raw": 10.0, "weight_basis": "explicit", "weight_pct": 10.0,
     "index": "沪深300", "index_code": "000300", "style": "大盘",
     "name_source": "eastmoney_f10", "index_source": "auto",
     "warnings": [{"code": "INDEX_FUND_PROXY_CALIBER", "level": "info", "scope": "fund:110020", "message": "…按跟踪指数代理，非真实持仓穿透，也不代表基金净值。"}]},
    {"code": "110022", "name": "易方达消费行业股票A", "type": "股票型", "supported": true, "status": "ok", "mapping_mode": "manual_proxy",
     "weight_raw": 10.0, "weight_basis": "explicit", "weight_pct": 10.0,
     "index": "沪深300", "index_code": "000300", "style": "大盘",
     "name_source": "eastmoney_f10", "index_source": "config",
     "warnings": [{"code": "REFERENCE_INDEX_PROXY", "level": "warn", "scope": "fund:110022", "message": "…参考指数代理，不代表基金真实持仓穿透或净值。"}]},
  ],
  "exposure": {
    "total_weight_pct": 100.0,
    "resolved_weight_pct": 100.0,
    "unresolved_weight_pct": 0.0,
    "by_index": [
      {"index": "沪深300", "index_code": "000300", "style": "大盘", "weight_pct": 40.0,
       "fund_codes": ["510300", "159919"], "fund_count": 2, "duplicate": true,
       "target_weight_pct": 40.0, "deviation_pp": 0.0},
      {"index": "中证500", "index_code": "000905", "style": "中小盘", "weight_pct": 20.0,
       "fund_codes": ["510500"], "fund_count": 1, "duplicate": false,
       "target_weight_pct": 20.0, "deviation_pp": 0.0},
      {"index": "科创50", "index_code": "000688", "style": "成长", "weight_pct": 15.0,
       "fund_codes": ["588000"], "fund_count": 1, "duplicate": false,
       "target_weight_pct": 15.0, "deviation_pp": 0.0},
      {"index": "创业板指", "index_code": "399006", "style": "成长", "weight_pct": 15.0,
       "fund_codes": ["159915"], "fund_count": 1, "duplicate": false,
       "target_weight_pct": 15.0, "deviation_pp": 0.0},
      {"index": "中证1000", "index_code": "000852", "style": "中小盘", "weight_pct": 10.0,
       "fund_codes": ["512100"], "fund_count": 1, "duplicate": false,
       "target_weight_pct": 10.0, "deviation_pp": 0.0}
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
    "concentration": {
      "basis": "resolved_index_exposure", "status": "ok",
      "index_hhi": 0.255, "effective_n": 3.92,
      "top1_index_pct": 40.0, "top3_index_pct": 75.0, "top3_indices": ["沪深300", "中证500", "科创50"],
      "fund_hhi": 0.195, "coverage_pct": 100.0
    }
  },
  "overlap": {
    "stock_level": {
      "index_top10": {
        "source": "csindex_official_top10", "as_of": "2026-12-15", "status": "partial",
        "indices": [
          {"index": "沪深300", "index_code": "000300", "as_of": "2026-12-15", "top10_weight_pct": 20.92,
           "stocks": [{"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 4.09, "industry": "主要消费"}]}
        ],
        "pairs": [
          {"a_index_code": "000300", "b_index_code": "000905", "a_index": "沪深300", "b_index": "中证500",
           "common_count": 0, "common_stocks": [], "weighted_overlap_pct": 0.0}
        ],
        "uncovered_index_codes": ["399006"]
      },
      "fund_top10": {
        "source": "eastmoney_f10_jjcc", "status": "ok",
        "funds": [
          {"fund_code": "510300", "report_date": "2026-09-30", "top10_weight_pct": 22.51,
           "stocks": [{"rank": 1, "code": "300308", "name": "中际旭创", "weight_pct": 3.56}]},
          {"fund_code": "159919", "report_date": "2026-09-30", "top10_weight_pct": 22.63,
           "stocks": [{"rank": 1, "code": "300308", "name": "中际旭创", "weight_pct": 3.58}]}
        ],
        "pairs": [
          {"a_fund_code": "510300", "b_fund_code": "159919", "common_count": 10,
           "common_stocks": [{"code": "300308", "name": "中际旭创", "a_weight_pct": 3.56, "b_weight_pct": 3.58}],
           "weighted_overlap_nav_pct": 22.51}
        ]
      }
    }
  },
  "valuation": [
    {"index": "沪深300", "index_code": "000300", "style": "大盘", "status": "ok", "as_of": "2026-12-15",
     "pe_ttm": 13.16, "pe_source": "csindex_official", "pe_as_of": "2026-12-15",
     "pe_percentile_pct": 50.3, "pe_percentile_window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 2569, "frequency": "daily"},
     "pb": 1.367, "pb_source": "danjuan", "pb_as_of": "2026-12-15",
     "pb_percentile_pct": 29.0, "pb_percentile_window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 517, "frequency": "weekly"},
     "dividend_yield_pct": 2.96, "dividend_yield_source": "danjuan", "dividend_yield_as_of": "2026-12-15", "dividend_yield_percentile_pct": null,
     "roe_pct": 10.37, "roe_source": "danjuan",
     "earnings_yield_pct": 7.60, "treasury_10y_pct": 1.501, "treasury_as_of": "2026-12-15",
     "erp_pct": 6.10, "erp_source": "computed_csindex_daily_pe_minus_treasury_10y",
     "erp_percentile_pct": 84.4, "erp_percentile_window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 2569, "frequency": "daily"},
     "missing": [], "warnings": []},
    {"index": "创业板指", "index_code": "399006", "style": "成长", "status": "ok", "as_of": "2026-12-15",
     "pe_ttm": 26.9567, "pe_source": "danjuan", "pe_as_of": "2026-12-15",
     "pe_percentile_pct": 5.4, "pe_percentile_window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 517, "frequency": "weekly"},
     "pb": 3.8641, "pb_source": "danjuan", "pb_as_of": "2026-12-15",
     "pb_percentile_pct": 17.6, "pb_percentile_window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 517, "frequency": "weekly"},
     "dividend_yield_pct": 1.32, "dividend_yield_source": "danjuan", "dividend_yield_as_of": "2026-12-15", "dividend_yield_percentile_pct": null,
     "roe_pct": 14.33, "roe_source": "danjuan",
     "earnings_yield_pct": 3.71, "treasury_10y_pct": 1.501, "treasury_as_of": "2026-12-15",
     "erp_pct": 2.21, "erp_source": "computed_danjuan_weekly_pe_minus_treasury_10y",
     "erp_percentile_pct": 99.0, "erp_percentile_window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 517, "frequency": "weekly"},
     "missing": [], "warnings": [{"code": "DIVIDEND_PERCENTILE_UNAVAILABLE", "level": "info", "scope": "valuation:399006", "message": "股息率历史分位暂无可靠公开源，仅展示当前股息率。"}]},
    {"index": "创业板50", "index_code": "399673", "style": "成长", "status": "unavailable", "as_of": null,
     "pe_ttm": null, "pe_source": null, "pe_as_of": null, "pe_percentile_pct": null, "pe_percentile_window": null,
     "pb": null, "pb_source": null, "pb_as_of": null, "pb_percentile_pct": null, "pb_percentile_window": null,
     "dividend_yield_pct": null, "dividend_yield_source": null, "dividend_yield_as_of": null, "dividend_yield_percentile_pct": null,
     "roe_pct": null, "roe_source": null, "earnings_yield_pct": null, "treasury_10y_pct": 1.501, "treasury_as_of": "2026-12-15",
     "erp_pct": null, "erp_source": null, "erp_percentile_pct": null, "erp_percentile_window": null,
     "missing": ["pe_ttm", "pb", "dividend_yield_pct", "erp_pct"], "warnings": [{"code": "VALUATION_UNAVAILABLE", "level": "info", "scope": "valuation:399673", "message": "暂无估值：公开数据源未覆盖该指数。"}]}
  ],
  "risk": {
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
      "weights": [{"index_code": "000300", "index": "沪深300", "weight_pct": 40.0}, {"index_code": "000905", "index": "中证500", "weight_pct": 20.0},
                  {"index_code": "000688", "index": "科创50", "weight_pct": 15.0}, {"index_code": "399006", "index": "创业板指", "weight_pct": 15.0},
                  {"index_code": "000852", "index": "中证1000", "weight_pct": 10.0}],
      "excluded_index_codes": [], "start_date": "2023-10-09", "as_of": "2026-12-15", "trading_days": 775, "base_level": 1000.0,
      "last_level": 1184.92, "return_since_start_pct": 18.49,
      "drawdown_1y_pct": -29.49, "drawdown_1y_peak_date": "2026-06-30",
      "drawdown_3y_pct": -29.49, "drawdown_3y_peak_date": "2026-06-30", "drawdown_3y_full_window": true,
      "max_drawdown_pct": -34.52, "max_drawdown_peak_date": "2026-06-30", "max_drawdown_trough_date": "2026-11-26", "max_drawdown_recovery_date": null,
      "ma200_deviation_pct": -16.03, "vol_250_pct": 27.3,
      "assumptions": [
        "用跟踪指数日收盘价（价格指数，不含分红再投资）代理基金净值，不含管理费、托管费、交易成本、跟踪误差与折溢价。",
        "权重取自配置的相对权重并按指数合并归一化，不是真实持仓市值或成本。",
        "恒定权重、每日再平衡，不是用户真实账户的买入持有路径，也不是实盘再平衡。",
        "历史自 2023-10-09 起，未覆盖更早周期。"
      ],
      "series": [{"trade_date": "2023-10-09", "level": 1000.0}],
      "warnings": []
    }
  },
  "flows": {
    "scope": "configured_funds", "valuation": "close",
    "valuation_label": "按估算日 ETF 收盘价近似净值（未扣费用；折溢价未计）",
    "as_of": "2026-12-15",
    "sample": {"start": "2026-11-16", "end": "2026-12-15", "snapshot_dates": 16, "valid_single_day_days": 13, "required_for_20d": 20, "short_sample": true,
               "notice": "份额快照样本仅自 2026-11-16 至 2026-12-15（16 个快照日、13 个相邻单日区间）；20 日累计样本不足；净申赎为估算值，非官方申赎确认。"},
    "trust": {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": {"sh": "ok", "sz": "ok"}, "latest_pair": ["2026-12-14", "2026-12-15"]},
    "coverage": {"configured": 6, "with_share_series": 6, "with_latest_interval": 6, "missing": []},
    "daily": [
      {"trade_date": "2026-12-09", "net_flow_yi": 15.53, "span_days": 1, "covered_funds": 6, "total_funds": 6, "complete": true, "trusted": true, "is_topup": false},
      {"trade_date": "2026-12-10", "net_flow_yi": -70.29, "span_days": 1, "covered_funds": 6, "total_funds": 6, "complete": true, "trusted": true, "is_topup": false},
      {"trade_date": "2026-12-11", "net_flow_yi": 20.51, "span_days": 1, "covered_funds": 6, "total_funds": 6, "complete": true, "trusted": true, "is_topup": false},
      {"trade_date": "2026-12-14", "net_flow_yi": 95.26, "span_days": 1, "covered_funds": 6, "total_funds": 6, "complete": true, "trusted": true, "is_topup": false},
      {"trade_date": "2026-12-15", "net_flow_yi": 17.33, "span_days": 1, "covered_funds": 6, "total_funds": 6, "complete": true, "trusted": true, "is_topup": false}
    ],
    "bridged": [
      {"from_date": "2026-11-16", "trade_date": "2026-11-20", "net_flow_yi": 624.37, "span_days": 4, "covered_funds": 6, "total_funds": 6, "complete": true,
       "note": "跨 4 个交易日的累计差额，不是单日流量，不参与单日/累计/托底判定。"},
      {"from_date": "2026-11-20", "trade_date": "2026-11-26", "net_flow_yi": 835.04, "span_days": 4, "covered_funds": 6, "total_funds": 6, "complete": true,
       "note": "跨 4 个交易日的累计差额，不是单日流量，不参与单日/累计/托底判定。"}
    ],
    "cumulative": {
      "5d": {"status": "ok", "net_flow_yi": 78.34, "window_start": "2026-12-09", "window_end": "2026-12-15", "required_days": 5, "covered_days": 5},
      "20d": {"status": "insufficient_history", "net_flow_yi": null, "window_start": null, "window_end": "2026-12-15", "required_days": 20, "covered_days": 13, "observed_total_days": 13}
    },
    "net_subscription_streak": {"status": "ok", "days": 3, "from_date": "2026-12-11", "to_date": "2026-12-15"},
    "breadth": {"status": "ok", "trade_date": "2026-12-15", "net_subscribe_funds": 3, "valid_funds": 6, "breadth_pct": 50.0},
    "topup": {"threshold_yi": 100.0, "threshold_source": "quant/config.json:topup_threshold", "excluded_periods": [], "sample_count": 4,
              "days": [{"trade_date": "2026-11-27", "net_flow_yi": 110.63}, {"trade_date": "2026-11-30", "net_flow_yi": 271.22},
                       {"trade_date": "2026-12-07", "net_flow_yi": 108.57}, {"trade_date": "2026-12-08", "net_flow_yi": 100.39}],
              "note": "托底日沿用主看板阈值口径的观察标签：配置基金单日份额净申购估算额超过阈值，不代表任何机构行为确认。"},
    "by_index": [
      {"index": "沪深300", "index_code": "000300", "fund_codes": ["510300", "159919"], "status": "ok", "latest_trade_date": "2026-12-15", "latest_net_flow_yi": 0.43, "net_flow_5d_yi": 4.0, "cumulative_5d_status": "ok"}
    ],
    "style_strength": {
      "benchmark": {"index_code": "000001", "index_name": "上证综指"}, "windows": [5, 20, 60],
      "groups": [
        {"style": "大盘", "index_codes": ["000300"], "return_5d_pct": -0.56, "relative_5d_pp": -0.23, "return_20d_pct": 0.37, "relative_20d_pp": -0.83, "return_60d_pct": -10.91, "relative_60d_pp": -4.28, "rank_20d": 3, "indices": [{"index_code": "000300", "index": "沪深300", "return_5d_pct": -0.56, "return_20d_pct": 0.37, "return_60d_pct": -10.91}], "status": "ok"},
        {"style": "中小盘", "index_codes": ["000905", "000852"], "return_5d_pct": 0.42, "relative_5d_pp": 0.75, "return_20d_pct": 3.03, "relative_20d_pp": 1.83, "return_60d_pct": -15.22, "relative_60d_pp": -8.59, "rank_20d": 2, "indices": [{"index_code": "000905", "index": "中证500", "return_5d_pct": 0.51, "return_20d_pct": 4.36, "return_60d_pct": -13.4}, {"index_code": "000852", "index": "中证1000", "return_5d_pct": 0.33, "return_20d_pct": 1.69, "return_60d_pct": -17.04}], "status": "ok"},
        {"style": "成长", "index_codes": ["000688", "399006"], "return_5d_pct": -0.96, "relative_5d_pp": -0.63, "return_20d_pct": 5.83, "relative_20d_pp": 4.63, "return_60d_pct": -20.59, "relative_60d_pp": -13.96, "rank_20d": 1, "indices": [{"index_code": "000688", "index": "科创50", "return_5d_pct": -1.64, "return_20d_pct": 10.04, "return_60d_pct": -12.07}, {"index_code": "399006", "index": "创业板指", "return_5d_pct": -0.29, "return_20d_pct": 1.61, "return_60d_pct": -29.11}], "status": "ok"}
      ]
    },
    "etf_proxy": {
      "scope": "tracked_index_etf_proxy", "label": "场内 ETF 指数代理口径",
      "basis": "按你持有基金跟踪的指数（含主动基金手动指定的参考指数），用本地监测池中跟踪该指数的场内 ETF 的真实份额变化×当日收盘估算净申赎；优先核心池（grp=core），该指数没有核心池标的时用观察池全部；每只 ETF 只计一次。",
      "notice": "场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。",
      "status": "ok", "as_of": "2026-12-15", "valuation": "close",
      "indices": [
        {"index": "沪深300", "index_code": "000300", "style": "大盘", "weight_pct": 55.0, "pool": "core",
         "etf_codes": ["159919", "510300", "510310", "510330"], "total": 4, "covered": 4, "with_share_series": 4,
         "missing": [], "insufficient_history": [], "status": "ok"}
      ],
      "etf_codes": ["159919", "159922", "510050", "510300", "510310", "510330", "510500", "512500"], "etf_count": 8,
      "sample": {"start": "2026-11-16", "end": "2026-12-15", "snapshot_dates": 16, "valid_single_day_days": 13, "required_for_20d": 20, "short_sample": true, "notice": "…仅反映所跟踪指数的场内 ETF，不代表你持有的场外基金真实申赎。"},
      "trust": {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": {"sh": "ok", "sz": "ok"}, "latest_pair": ["2026-12-14", "2026-12-15"]},
      "coverage": {"tracked_indices": 3, "indices_ok": 3, "indices_partial": 0, "indices_unavailable": 0, "proxy_etfs": 8, "with_share_series": 8, "with_history": 8, "with_latest_interval": 8, "missing": [], "insufficient_history": []},
      "daily": [{"trade_date": "2026-12-15", "net_flow_yi": -15.54, "span_days": 1, "covered_funds": 8, "total_funds": 8, "complete": true, "trusted": true, "is_topup": false, "status": "ok"}],
      "bridged": [{"from_date": "2026-11-16", "trade_date": "2026-11-20", "net_flow_yi": 699.97, "span_days": 4, "covered_funds": 8, "total_funds": 8, "complete": true, "status": "ok", "note": "…"}],
      "cumulative": {"5d": {"status": "ok", "net_flow_yi": 36.05, "window_start": "2026-12-09", "window_end": "2026-12-15", "required_days": 5, "covered_days": 5},
                     "20d": {"status": "insufficient_history", "net_flow_yi": null, "window_start": null, "window_end": "2026-12-15", "required_days": 20, "covered_days": 13, "observed_total_days": 13}},
      "net_subscription_streak": {"status": "ok", "days": 0, "from_date": null, "to_date": "2026-12-15"},
      "breadth": {"status": "ok", "trade_date": "2026-12-15", "basis": "proxy_etfs", "net_subscribe_funds": 3, "valid_funds": 8, "breadth_pct": 37.5, "net_subscribe_indices": 1, "valid_indices": 3},
      "topup": {"threshold_yi": 100.0, "threshold_source": "quant/config.json:topup_threshold", "excluded_periods": [], "sample_count": 2, "days": [{"trade_date": "2026-11-30", "net_flow_yi": 192.65}, {"trade_date": "2026-12-07", "net_flow_yi": 173.74}], "note": "…"},
      "by_index": [{"index": "沪深300", "index_code": "000300", "etf_codes": ["159919", "510300", "510310", "510330"], "pool": "core", "status": "ok", "coverage_status": "ok", "covered": 4, "total": 4, "missing": [], "insufficient_history": [], "latest_trade_date": "2026-12-15", "latest_net_flow_yi": 1.39, "net_flow_5d_yi": -1.94, "cumulative_5d_status": "ok", "net_flow_20d_yi": null, "cumulative_20d_status": "insufficient_history"}],
      "warnings": [{"code": "ETF_PROXY_CALIBER", "level": "info", "scope": "flows:etf_proxy", "message": "…"}]
    }
  },
  "discipline": [
    {"kind": "deviation", "scope": "index", "index": "沪深300", "index_code": "000300", "status": "ok",
     "actual_pct": 40.0, "target_pct": 40.0, "deviation_pp": 0.0, "threshold_pp": 5.0,
     "message": "指数暴露「沪深300」实际 40.0%，自设目标 40.0%，偏离 0.00pp；用户规则：偏离绝对值达到 5.0pp 时复核。当前状态：未触发（用户自设规则）。"},
    {"kind": "deviation", "scope": "index", "index": "创业板指", "index_code": "399006", "status": "ok",
     "actual_pct": 15.0, "target_pct": 15.0, "deviation_pp": 0.0, "threshold_pp": 5.0,
     "message": "指数暴露「创业板指」实际 15.0%，自设目标 15.0%，偏离 0.00pp；用户规则：偏离绝对值达到 5.0pp 时复核。当前状态：未触发（用户自设规则）。"},
    {"kind": "drawdown_review", "scope": "holding", "fund_code": "510300", "index": "沪深300", "index_code": "000300", "status": "triggered",
     "metric": "drawdown_from_1y_high", "drawdown_pct": -21.11, "threshold_pct": 15.0,
     "message": "510300 跟踪的沪深300 距 1 年高点回撤 21.11%，达到用户自设复核阈值 15.0%。当前状态：触发（用户自设规则，仅陈述事实，不构成投资建议）。"},
    {"kind": "drawdown_review", "scope": "portfolio_proxy", "index": null, "index_code": null, "status": "triggered",
     "metric": "drawdown_from_1y_high", "drawdown_pct": -29.49, "threshold_pct": 15.0,
     "message": "组合指数代理距 1 年高点回撤 29.49%，达到用户自设复核阈值 15.0%。当前状态：触发（用户自设规则，仅陈述事实，不构成投资建议）。"}
  ]
}
```

`judgment` 为 `ready` 响应新增的顶层对象（结构示例，字段完整定义见 §2.7；`state="empty_config"` 时为 `null`）：

```jsonc
"judgment": {
  "disclaimer": "以下档位、集中度结论与复核提示仅由公开数据与用户自设阈值按固定规则计算，是事实归纳与规则触发结果，不构成投资建议。",
  "method": {
    "valuation": "单指标：分位 ≤ low_pct → 偏低；分位 ≥ high_pct → 偏高；其余中性。综合：可得指标按 偏低=-1、中性=0、偏高=+1 求和；和 ≤ -1 偏低，和 = 0 中性，和 ≥ +1 偏高；无任何可得指标 → 数据不足。缺失指标不参与、不按 0 计。",
    "concentration": "在已解析指数暴露上计算：任一 fund_count≥2 的指数 weight_pct ≥ duplicate_exposure_review_pct，或 top1_index_pct ≥ top1_review_pct，或 top3_index_pct ≥ top3_review_pct → 偏高；否则正常；resolved_weight_pct=0 → 未评估。coverage_pct<100 时结论仅代表已解析部分。",
    "rebalance_review": "高于目标达阈值且（估值偏高或集中度偏高）→ 触发降低敞口复核；低于目标达阈值且估值偏低且集中度正常 → 触发增加敞口复核；其余无规则触发。"
  },
  "thresholds": {
    "valuation_low_pct": {"value": 30.0, "source": "default"},
    "valuation_high_pct": {"value": 70.0, "source": "default"},
    "duplicate_exposure_review_pct": {"value": 50.0, "source": "default"},
    "top1_review_pct": {"value": 50.0, "source": "default"},
    "top3_review_pct": {"value": 80.0, "source": "default"}
  },
  "valuation": [
    {"index": "沪深300", "index_code": "000300", "tier": "neutral", "tier_label": "中性", "score": 0, "method": "pe_pb_score_sum",
     "basis": ["pe", "pb"], "missing": [],
     "pe": {"available": true, "percentile_pct": 33.3, "tier": "neutral", "tier_label": "中性", "reason": null, "current": 10.0, "source": "csindex_official", "as_of": "2026-12-15", "window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 3, "frequency": "daily"}},
     "pb": {"available": true, "percentile_pct": 50.0, "tier": "neutral", "tier_label": "中性", "reason": null, "current": 1.5, "source": "danjuan", "as_of": "2026-12-15", "window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 2, "frequency": "weekly"}},
     "thresholds": {"low_pct": {"value": 30.0, "source": "default"}, "high_pct": {"value": 70.0, "source": "default"}},
     "as_of": "2026-12-15",
     "message": "「沪深300」综合估值档位：中性。PE 分位 33.3%（中性）、PB 分位 50.0%（中性）；按可得指标打分求和为 0。阈值：偏低 ≤30.0%（默认）、偏高 ≥70.0%（默认）。分位为近 10 年可得历史的公开数据归纳，不构成投资建议。"}
  ],
  "concentration": {
    "status": "elevated", "status_label": "偏高", "reason": null,
    "metrics": {"duplicate_exposure_pct": 0.0, "max_duplicate_index_pct": null, "top1_index_pct": 60.0, "top3_index_pct": 100.0, "top3_indices": ["沪深300", "中证500"], "index_hhi": 0.52, "effective_n": 1.92, "coverage_pct": 100.0},
    "partial_coverage": false,
    "thresholds": {"duplicate_exposure_review_pct": {"value": 50.0, "source": "default"}, "top1_review_pct": {"value": 50.0, "source": "default"}, "top3_review_pct": {"value": 80.0, "source": "default"}},
    "triggers": [
      {"rule": "top1", "index": "沪深300", "index_code": "000300", "value_pct": 60.0, "threshold_pct": 50.0, "threshold_source": "default", "message": "第一大指数「沪深300」暴露 60.0%，达到复核阈值 50.0%（默认）。"},
      {"rule": "top3", "index": null, "index_code": null, "value_pct": 100.0, "threshold_pct": 80.0, "threshold_source": "default", "message": "前三大指数合计暴露 100.0%，达到复核阈值 80.0%（默认）。"}
    ],
    "message": "集中度结论：偏高。触发原因：第一大指数暴露（沪深300 60.0% ≥ 50.0%，默认）；前三大指数合计 100.0% ≥ 80.0%（默认）。基于已解析指数暴露，覆盖 100.0%。"
  },
  "rebalance_review": {
    "note": "各指数条目相互独立，不汇总为单一组合方向；同一组合可能同时出现触发增加敞口复核与触发降低敞口复核的条目。",
    "items": [
      {"index": "沪深300", "index_code": "000300", "status": "decrease_review", "status_label": "触发降低敞口复核", "actual_pct": 60.0, "target_pct": 50.0, "deviation_pp": 10.0, "deviation_threshold_pp": 5.0,
       "valuation_tier": "neutral", "valuation_tier_label": "中性", "concentration_status": "elevated", "concentration_status_label": "偏高", "coverage_pct": 100.0,
       "thresholds": {"deviation_pp": {"value": 5.0, "source": "policy"}, "valuation_low_pct": {"value": 30.0, "source": "default"}, "valuation_high_pct": {"value": 70.0, "source": "default"}, "duplicate_exposure_review_pct": {"value": 50.0, "source": "default"}, "top1_review_pct": {"value": 50.0, "source": "default"}, "top3_review_pct": {"value": 80.0, "source": "default"}},
       "matched_rules": ["overweight_and_elevated_concentration"], "missing": [],
       "message": "指数「沪深300」实际暴露 60.0%，自设目标 50.0%，偏离 +10.00pp（偏离阈值 ±5.0pp，来源：policy.deviation_pp）；综合估值档位「中性」；集中度结论「偏高」（Top1 60.0%、Top3 100.0%、同指数重复暴露 0.0%，覆盖 100.0%）。按用户自设规则：高于目标达到偏离阈值且集中度偏高 → 触发降低敞口复核。当前状态：触发降低敞口复核（仅按用户自设规则生成的复核提示，不构成投资建议）。"},
      {"index": "中证500", "index_code": "000905", "status": "none", "status_label": "无规则触发", "actual_pct": 40.0, "target_pct": 50.0, "deviation_pp": -10.0, "deviation_threshold_pp": 5.0,
       "valuation_tier": "low", "valuation_tier_label": "偏低", "concentration_status": "elevated", "concentration_status_label": "偏高", "coverage_pct": 100.0,
       "thresholds": {"deviation_pp": {"value": 5.0, "source": "policy"}, "valuation_low_pct": {"value": 30.0, "source": "default"}, "valuation_high_pct": {"value": 70.0, "source": "default"}, "duplicate_exposure_review_pct": {"value": 50.0, "source": "default"}, "top1_review_pct": {"value": 50.0, "source": "default"}, "top3_review_pct": {"value": 80.0, "source": "default"}},
       "matched_rules": [], "missing": [],
       "message": "指数「中证500」实际暴露 40.0%，自设目标 50.0%，偏离 -10.00pp（偏离阈值 ±5.0pp，来源：policy.deviation_pp）；综合估值档位「偏低」；集中度结论「偏高」（Top1 60.0%、Top3 100.0%、同指数重复暴露 0.0%，覆盖 100.0%）。按用户自设规则未命中任何复核条件。当前状态：无规则触发（仅按用户自设规则生成的复核提示，不构成投资建议）。"}
    ],
    "summary": {"total": 2, "increase_review": 0, "decrease_review": 1, "none": 1, "not_configured_target": 0, "insufficient_data": 0}
  }
}
```

> 说明：`funds[]` 仅列 2 只、`risk.indices` 仅列 000300 作结构示例，实现须为全部配置基金/已解析且被持有的指数返回；`flows.daily`、`topup.days`、`discipline`、`risk.portfolio_proxy.series` 与 `overlap` 内 `stocks[]`/`common_stocks[]` 为节选（`common_stocks` 示例仅列 1 只，510300 与 159919 实际公共股票为 10 只），实现须返回完整数组。`overlap.index_top10.pairs` 的 000300 vs 000905 实测无公共股票（`common_count=0`、重叠 0.0）；`fund_top10.pairs` 的 510300 vs 159919 实测 10 只公共、加权 NAV 重叠下界 22.51%。示例数值为 2026-12-15 实测，基金重仓报告期为 2026-09-30（2026 年 3 季度），仅作对账参考；日期和数值随刷新变化。

**空配置响应（`state = "empty_config"`）**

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
  "config": {"path": "config/funds.json", "present": false, "weight_mode": null, "policy": {"configured": false, "targets": [], "deviation_pp": null, "drawdown_review_pct": null, "valuation_low_pct": null, "valuation_high_pct": null, "duplicate_exposure_review_pct": null, "top1_review_pct": null, "top3_review_pct": null}},
  "meta": {"local_db_latest_trade_date": "2026-12-15"},
  "funds": [],
  "exposure": null,
  "overlap": null,
  "valuation": [],
  "risk": null,
  "flows": null,
  "discipline": [],
  "judgment": null
}
```

### 4.3 刷新接口

- `POST /api/longterm/refresh`：无请求体。启动后台刷新任务（与 `ingest.longterm_refresh` 同一实现，文件锁避免并发刷新/采集冲突）。返回 200：
  ```json
  {"ok": true, "started": true, "message": "正在刷新长期持有数据（基金元数据 / 估值 / 成分 / 持仓）…", "status_url": "/api/longterm/refresh/status"}
  ```
  若已有刷新在跑：`{"ok": true, "started": false, "message": "已有刷新任务在运行", "status_url": "/api/longterm/refresh/status"}`。启动失败：500 `{"detail": "刷新任务启动失败：…"}`。不修改生产数据库；只写 `data/longterm_market.json`（临时文件 + 原子替换）。
- `GET /api/longterm/refresh/status`：返回（字段按 REVIEW_FIX_SPEC §4.4 补齐；进程内状态与状态文件合并时补齐，旧状态文件缺 `partial`/`cache_written`/`errors_count` 按 `false`/`0` 容错）
  ```json
  {"running": false, "started_at": "2026-12-16T11:15:00+08:00", "finished_at": "2026-12-16T11:15:12+08:00", "ok": true, "partial": false, "cache_written": true, "errors_count": 0, "message": "已刷新：基金元数据 6/6；估值 5/5；成分权重 4/5；基金重仓 6/6；国债 19 页", "cache_mtime": "2026-12-16T11:15:12+08:00"}
  ```
  语义：全量成功 `ok=true, partial=false, cache_written=true, errors_count=0`；部分失败但缓存已原子写入 `ok=false, partial=true, cache_written=true, errors_count=len(errors)`，`message` 为 `已刷新（部分源失败，旧缓存已保留或缺口已标注）：…；失败 N 项`；致命失败 `ok=false, partial=false, cache_written=false, errors_count=0`，`message="刷新失败：…（旧缓存保留）"`。`ok` 不再表示「进程跑完」，只表示无失败项。有效映射计划为空时不请求指数级数据、不请求基金重仓、不沿用旧重仓、不写这些未发起来源的 `errors`/`not_covered`；摘要分母仍按配置基金数展示。页面刷新按钮：点击后禁用并每 2 s 轮询；先显示刷新任务终态，再独立重读 `/api/longterm/overview`，失败时保留旧画面并明确是页面重览失败，不冒充轮询失败。编辑抽屉可见时跳过自动重读并提示手动重试；渲染抛错时按 `vm.pending.prior` 回滚，不留下半更新页面。180 s 为单次状态请求超时（服务端超时自控）。
- 刷新脚本 CLI（服务器/cron/容器 collector 用）：`python -m ingest.longterm_refresh`——`ok=true` 退出码 0；部分失败或致命失败退出码 1（stdout 仍打印摘要，errors 写入缓存，见 REVIEW_FIX_SPEC §4.4）。建议每日收盘后（≥16:30）或至少每周一次运行；页面不自动盘中轮询，只在用户打开/手动刷新时更新。

### 4.4 缓存文件 `data/longterm_market.json`（采集侧写入，服务端只读）

建议结构（后端可增字段，但不得改变语义；服务端对缺失字段按 null 处理）：

```jsonc
{
  "schema_version": 2,
  "fetched_at": "2026-12-16T11:15:00+08:00",
  "config_fingerprint": "lm-config-v3:<64 位小写 sha256>",
  "funds": {
    "510300": {"name": "沪深300ETF华泰柏瑞", "type": "指数型-股票", "tracked_index_raw": "沪深300指数", "index": "沪深300", "index_code": "000300", "fetched_at": "…", "source_url": "https://fundf10.eastmoney.com/jbgk_510300.html"}
  },
  "csindex": {
    "valuation": {"as_of": "2026-12-15", "items": [{"indexName": "沪深300", "pe": 14.07, "peg": 13.16, "pb": 1.31, "dp": 2.92}]},
    "pe_history": {"000300": {"as_of": "2026-12-15", "points": [["2011-06-28", 14.32]]}},
    "top10": {"000300": {"as_of": "2026-12-15", "top10_sum_pct": 20.92, "stocks": [{"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 4.09, "industry": "主要消费"}]}}
  },
  "danjuan": {
    "as_of": "2026-12-15",
    "current": {"000300": {"pe": 13.1785, "pb": 1.367, "yeild": 0.0296, "roe": 0.1037, "pe_percentile": 0.5928, "pb_percentile": 0.2936}},
    "pe_history": {"399006": {"points": [["2016-12-15", 42.4901]]}},
    "pb_history": {"000300": {"points": [["2016-12-15", 1.4714]]}}
  },
  "treasury": {"as_of": "2026-12-15", "points": [["2002-01-04", 3.2096], ["2026-12-15", 1.501]]},
  "fund_holdings": {"510300": {"report_date": "2026-09-30", "top10_weight_pct": 22.51, "stocks": [{"rank": 1, "code": "300308", "name": "中际旭创", "weight_pct": 3.56}]}},
  "errors": [{"source": "danjuan_current", "target": "-", "category": "business_code",
              "message": "蛋卷当前估值业务码异常：result_code=300001 message='请重新登录'；沿用旧缓存（as_of 2026-11-28）", "carried": true}],
  "not_covered": [{"source": "csindex_pe_history", "target": "399006", "reason": "code=200 且 data=[]（数据源明确未覆盖）"},
                  {"source": "csindex_top10", "target": "399006", "reason": "code=200 且 weightList 为 null/空（数据源明确未覆盖）"}]
}
```

- 只缓存配置涉及的基金代码与其跟踪指数，减少外呼；`treasury` 全量历史一次缓存（6232 点，体积小）。
- **errors / not_covered / carried_from（REVIEW_FIX_SPEC §4.3）**：`errors[]` 只记录失败，元素 `{source,target,category,message,carried}`；`category` 枚举见 §3.11；`carried` 表示该失败项是否实际沿用了旧值；`message` 追加 `；沿用旧缓存（as_of/report_date/fetched_at <原时间>）` 或 `；无旧缓存可沿用`。`not_covered[]` 记录合法未覆盖 `{source,target,reason}`，不进 `errors`、不影响 `ok`（旧缓存缺 `not_covered` 按空数组兼容）。`carried_from` 位置：`csindex.valuation.carried_from`、`csindex.pe_history[code].carried_from`、`csindex.top10[code].carried_from`、`danjuan.carried_from`（仅当前值/整块 as_of 沿用）、`danjuan.pe_history[code].carried_from`、`danjuan.pb_history[code].carried_from`、`funds[code].carried_from`、`fund_holdings[code].carried_from`、`treasury.carried_from`；旧缓存缺这些字段按「无沿用」兼容读取。沿用值的 `as_of`/`report_date`/`fetched_at` 保持原始值，`meta.market_cache.fetched_at` 仍是缓存本次刷新开始时刻。
- **读取侧沿用呈现**：`overview.meta.market_cache.carried` 为数组，元素 `{"partition","key","carried_from"}`，`partition` 取值 `funds`、`csindex.valuation`、`csindex.pe_history`、`csindex.top10`、`danjuan.current`、`danjuan.pe_history`、`danjuan.pb_history`、`fund_holdings`、`treasury`；整分区沿用（估值快照/蛋卷当前/国债）`key="-"`；无沿用为 `[]`。非空时顶层追加 `CACHE_CARRIED`（warn，scope `cache`）：`部分数据源上次刷新失败，相关读数沿用旧缓存：{partition[:key]（carried_from）…}；其余读数不受影响。`
- 缓存新鲜度：`age_seconds = now − fetched_at`；`stale = age_seconds > 3×86400` 或 `valuation_as_of < local_db_latest_trade_date`（后者在 `meta`/warning 中标 `CACHE_STALE`）；`config_fingerprint` 与当前解析结果不一致时 `config_match=false` + warning `CACHE_CONFIG_MISMATCH`（新增代码/指数暂显示暂无，提示点击刷新）。
- 服务端读取缓存失败/损坏/不存在：`CACHE_MISSING` warning；`valuation` 中每个已纳入指数 `status="unavailable"`、`missing` 全字段；`overlap` 两套 `status="unavailable"`；`funds` 名称/指数按展示优先级回退本地 `etf_basic` 或代码，但元数据不可信 → `degraded`/`mapping_mode=null`、不参与任何聚合（权重只进 `unresolved_weight_pct`/未分类残差）；其余基于本地库的模块在存在已纳入基金时正常工作。

### 4.5 错误与降级

| 场景 | HTTP / 行为 |
| --- | --- |
| `config/funds.json` 不存在或 `funds=[]` | 200，`state="empty_config"`，引导卡片 |
| JSON 语法错误 / code 非 6 位 / 重复 / weight 部分提供 / policy 非法 / `version` 出现但非整数 1（含 `null`、`true`、`1.0`、`"1"`、`0`、`2`） | 422，`{"detail": "config/funds.json 校验失败：<中文原因>"}`；`version` 非法时 detail 以 `config/funds.json 校验失败：version 若出现必须为整数 1…` 开头；页面错误态并保留原配置说明，不返回半成品 |
| 单条基金元数据不可信或未知代码（无有效简称/类型缺失或 `unknown`，含 999999） | 200，该基金 `type="unknown"`、`status="degraded"`、`supported=false`、`mapping_mode=null`（权重进未识别、不参与任何聚合、不伪造）+ `METADATA_MISSING`；缓存缺失或缓存条目不可信但本地 `etf_basic` 有该代码时加 `METADATA_FALLBACK_LOCAL`（仅展示）；配置了 `index`/`index_code` 时加 `INDEX_OVERRIDE_IGNORED`（仅展示）；解析代码不在注册表再加 `INDEX_UNSUPPORTED`；不得输出 `FUND_TYPE_UNSUPPORTED`/`INDEX_UNRESOLVED`/`INDEX_FUND_PROXY_CALIBER`/`REFERENCE_INDEX_PROXY`，也不得标成 `ok`/`tracked_index`；其余正常 |
| 单条基金非指数型且未手动指定参考指数 | 200，该条 `status="unsupported"`、`mapping_mode=null`、`index/index_code=null`，不计入聚合（权重进未识别）；其余正常；提示可配置 `index`/`index_code` 作为参考指数代理（有有效基金简称的真实非指数基金且元数据可信才走此分支） |
| 基金重仓缓存值域异常（如旧版错列数据 `top10_weight_pct=4122829.66`） | 200，该基金不进入 `fund_top10.funds`、不参与重叠，列入 `uncovered_fund_codes` 与 `invalid_fund_codes`/`invalid_holdings`（含原因）+ `FUND_HOLDINGS_INVALID`（warn）；异常数值不作为权重输出；其余基金照常 |
| 主动基金手动指定参考指数（已支持映射内） | 200，该条 `supported=true`、`status="ok"`、`mapping_mode="manual_proxy"` + `REFERENCE_INDEX_PROXY`（warn），按参考指数参与暴露/估值/回撤/纪律；基金重仓仍按实际季报披露参与 `fund_top10` |
| 主动基金手动参考指数不在规范注册表内（如 `index_code:"999999"`） | 200，仍 `status="unsupported"`、`mapping_mode=null` + `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`（均 warn；旧 `PROXY_INDEX_UNSUPPORTED` 已废弃），`index_code` 仅作展示；不进入任何聚合 |
| 指数型基金（含场外 ETF 联接/普通指数/指数增强/LOF）元数据可信且指数在注册表内 | 200，`supported=true`、`status="ok"`、`mapping_mode="tracked_index"`；场外/联接/增强/LOF 附 `INDEX_FUND_PROXY_CALIBER`（info）口径说明 |
| 指数型基金元数据可信但配置/解析 `index_code` 不在注册表（如 `index_code:"999999"`，且未与可解析 `index` 冲突） | 200，`supported=false`、`status="unsupported"`、`mapping_mode=null` + `INDEX_UNSUPPORTED`（warn），`index/index_code` 原值仅作展示；不进入任何聚合，权重进 `unresolved_weight_pct` |
| 指数型基金元数据可信、跟踪标的文本无法归一 | 200，`supported=false`、`status="degraded"`、`mapping_mode=null`、`index_code=null` + `INDEX_UNRESOLVED`（warn），不进入聚合 |
| 配置 `index:"沪深300"` + `index_code:"999999"`（可解析 index 与代码不一致）；或仅填无法解析的 `index` 且无 `index_code` | 422 `ConfigError`（前者 detail 含 `INDEX_OVERRIDE_CONFLICT`） |
| 配置 `policy.targets` key 为非注册表名称/代码（如 `"999999"`） | 422 `ConfigError` |
| 缓存缺失/部分源失败/刷新失败沿用旧值 | 200，对应字段 null/`unavailable`/`partial`/旧缓存值 + warning，不 5xx；缓存含 `carried_from` 时 `meta.market_cache.carried` 列出并在顶层给 `CACHE_CARRIED`（warn）；刷新接口语义见 §4.3 |
| 本地库缺失 | 服务启动即失败（沿用现有 `server/db.py` 行为）；不新增特殊处理 |
| 未知路由/未知方法 | 404/405（FastAPI 默认）；刷新并发由 `started=false` 表示，不报错 |

---

## 5. 页面信息架构与状态

### 5.1 页面与入口

- 新页面：`/static/longterm.html`（静态资源 `/static/longterm.js`、`/static/longterm.css`，可复用 `/static/styles.css` 的 CSS 变量与主题机制）。无需构建链，沿用 ECharts 本地 `web/vendor/echarts.min.js`（仅缓存字段时/或纯 CSS 条也可；若用图表必须离线本地引入）。
- 主看板入口：`web/index.html` 顶部 `.topbar-tools` 增加链接「长期持有」，位于「自选管理 / 面板说明」旁，`href="/static/longterm.html?v=<新版本号>"`、`target="_blank" rel="noopener"`（或同页跳转，移动端新窗口体验更好）；样式复用 `.btn-theme`。
- 长期页顶部：品牌「长期持有参考台」、数据截止徽标「数据截至 2026-12-15」、刷新按钮（调用 `POST /api/longterm/refresh`）、返回「盘中看板」链接（`/`）、主题切换（跟随系统/浅/深，可复用 `ntd-theme` 约定，非必需）。
- 版本查询串：改动 `web/` 后同步递增 `index.html`/`glossary.html`/`longterm.html` 中静态资源的 `?v=`（当前 0.2.2，建议新功能版本 0.3.0），并在 CHANGELOG 记录；服务端 `/static/*` 已为 `no-cache, must-revalidate`。

### 5.2 信息架构（自下而上，按用户优先级）

1. **顶部事实条 / 合规声明**：as_of、更新时间、基金数、规则触发计数（纯事实计数）、固定免责声明。
2. **空配置引导**（仅 `state=empty_config`）：三步卡片：① 复制 `config/funds.example.json` → `config/funds.json`；② 修改 `code`（可只填 6 位代码，自动解析名称/类型/跟踪指数）与可选 `weight`/`policy`；③ 运行 `python -m ingest.longterm_refresh`（或点击页面刷新按钮）后刷新本页。附「查看示例配置」折叠块（只读展示示例 JSON）。
3. **持仓穿透与重叠**：
   - 3.1 基金解析表：代码、名称、类型、跟踪指数（来源标记）、风格、实际权重%、映射模式徽标（`mapping_mode`：`tracked_index` 按跟踪指数；`manual_proxy` 参考指数代理，需显著标注「参考指数代理，非真实持仓穿透」）；场外 ETF 联接/普通指数/指数增强/LOF 正常参与统计并附中性口径说明（`INDEX_FUND_PROXY_CALIBER`）；`degraded/unsupported` 行内提示原因与手动覆盖方法（主动基金可提示填写 `index`/`index_code` 作为参考指数代理）。等权缺省时显示「等权（未配置 weight）」徽标。
   - 3.2 按指数暴露：横向条/表（指数、风格、暴露%、目标%、偏离 pp、基金数、重复标记），`by_style` 四类占比条，重复暴露卡片，集中度三读数（HHI、有效指数数、Top1/Top3）。未识别权重 >0 时单独提示。
   - 3.3 股票级重叠（增强）：两张卡：指数前十大成分重叠、基金前十大重仓重叠；展示 `as_of/report_date`、覆盖/未覆盖指数或基金、公共股票数量与加权重叠下界，附口径说明「仅披露前十大，非全持仓」；无数据显示「暂无成分披露 / 暂无基金持仓披露」。
4. **估值与赔率**：主指标卡（PE TTM、PE 近10年分位、PB、PB 分位、股息率、ERP、ERP 分位；10Y 国债统一标注）按持有指数逐行/卡展示；每格旁标来源与 as_of（如「中证官网 · 12-15」「蛋卷 · 12-15」）；缺失单元格显示「暂无估值」不可留空或 0；附公式说明「ERP = 100/PE(TTM) − 10年期国债收益率」；注明股息率历史分位暂无、估值分位窗口随接口返回。来源切换时提示「不同指数 PE 来源不同：中证官网优先，非覆盖指数（创业板指/深证100）用蛋卷」。
5. **回撤与风险**：每指数一行/卡：距1年/3年高点回撤（含高点日）、全样本最大回撤（峰→谷→是否收复）、MA200 偏离、20/60/250 日波动率；组合指数代理卡：代理水平小图（1000 起）、1/3年回撤、最大回撤、MA200 偏离、250日波动率、权重构成、假设列表与「非真实账户收益」提示；`threshold` 仅以自设规则徽标存在。
6. **阶段资金面（周度参考）**：
   - **场内 ETF 指数代理口径块（`flows.etf_proxy`，t8 新增；场外基金配置下资金面的主要可读区块）**：区块顶部必须显著显示 `etf_proxy.label`（「场内 ETF 指数代理口径」）、`etf_proxy.notice`（「场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。」）与 `basis` 口径说明；`status=ok` 时展示：跟踪指数/代理 ETF 覆盖表（`indices[]`：指数、暴露权重、代理 ETF 代码及名称、core/watch_only、covered/total、missing/insufficient_history、status）、关键指标（5 日累计、20 日累计或「样本不足 · n/20 日」、连续净申购天数、广度 `net_subscribe_funds/valid_funds` 与 `net_subscribe_indices/valid_indices`、托底日计数与阈值）、日度净申赎柱状时间线（`daily[]`，托底日事实标记、`bridged` 灰/虚线「跨 N 日累计，非单日」、缺失日不画 0 值柱）、按指数小表（`by_index[]`：最新单日、5 日/20 日累计、状态、覆盖）；`status=partial` 时显示覆盖缺口与「合计不完整/样本不足」原因（`warnings[ETF_PROXY_COVERAGE_PARTIAL]`），仍可展示覆盖完整指数的 `by_index` 数值；`status=unavailable` 时显示「暂无场内 ETF 指数代理数据」+ 原因。**严禁**把代理数值标成配置基金/场外基金的真实净申赎，严禁与直接口径合计混加；直接口径 `configured_funds` 区块（下方）保持独立并如实显示覆盖缺口/降级。
   - 直接口径区块（`configured_funds`）顶部**醒目样本提示**（`SHARE_SAMPLE_SHORT`）：快照区间、16 个快照日、13 个单日、20 日样本不足、估算口径；不得折叠隐藏。覆盖不全时显示「已覆盖 n/m 只；缺：…」与「合计不完整/样本不足」，不显示 0。
   - 直接口径关键指标条：5 日累计净申赎（亿元；当前可得）、20 日累计（显示「样本不足 · 13/20 日」而非数字）、连续净申购天数、净申购广度（如 3/6 = 50.0%）、托底日计数与阈值。
   - 日度净申赎柱状时间线：单日有效柱（红/绿区分正负，按主题语义色，不写买卖含义）；托底日加事实标记（沿用主看板的「托底日」标注并注明口径）；`bridged` 区间用灰/虚线标注为「跨 N 日累计，非单日」；缺失日不画 0 值柱。`stale` 时显示「份额源未日更」。
   - 按指数净申赎小表（可选，来自 `flows.by_index`）：最新单日、5 日累计。
   - 风格相对强弱：三组（大盘/中小盘/成长）对基准（上证综指）的 5/20/60 日相对强弱条形/表，注明「基于指数收盘价的等权组收益，非资金流」；若组内无指数显示「未配置该风格」。
7. **纪律提醒（用户自设规则）**：
   - 再平衡偏离列表：指数、实际暴露%、目标%、偏离 pp、容忍度、状态徽标（未触发/触发/未评估/未配置）与完整 message。
   - 回撤复核列表：对象（基金/指数或组合指数代理）、距1年高点回撤幅度%、阈值%、状态、message。
   - 未配置 `policy` 时显示引导「尚未配置用户规则；当前仅展示事实读数」，不擅自填入默认阈值。
   - 视觉上使用中性提示色而非「买入/卖出」指令；按钮/文案不得出现投资建议类词。
8. **页脚**：固定免责声明、数据来源与 as_of 列表、口径链接/折叠说明；注明「公开数据可能延迟或调整，以数据源为准」。

### 5.3 状态矩阵（前端必须实现）

| 状态 | 触发 | 页面表现 |
| --- | --- | --- |
| 首次加载 | 请求未回 | 顶部「加载中…」，各区块骨架/占位；按钮禁用 |
| 接口失败/网络错误 | fetch 非 2xx/异常 | 顶部错误条 + 重试按钮；若上次已有数据可保留旧渲染并标「加载失败，显示上次数据」 |
| 空配置 | `state=empty_config` | 仅渲染顶部 + 空配置引导卡 + 免责声明 |
| 配置非法 | 422 `detail` | 错误卡片展示中文原因 + 修复指引（不展示误导性默认组合） |
| 单个基金解析失败/降级 | `funds[].status=degraded` | 该行正常占位：名称=代码或部分解析，指数显示「未识别」/原始值，标签「已降级」，原因 + 「可配置 index/index_code」提示；其他基金、暴露（未识别权重单独成块）、估值/风险/资金面照常 |
| 单个基金不支持 | `status=unsupported`、`mapping_mode=null` | 行内灰色 + 「非指数型基金，默认不纳入统计；可在配置中填写 index/index_code 作为参考指数代理」；不影响其他 |
| 主动基金参考指数代理 | `status=ok`、`mapping_mode=manual_proxy` + `REFERENCE_INDEX_PROXY` | 正常参与暴露/估值/回撤/纪律，但必须显示「参考指数代理（manual_proxy），不代表真实持仓穿透或净值」；基金重仓卡按实际季报披露展示 |
| 场外指数基金（ETF联接/指数/增强/LOF） | `status=ok`、`mapping_mode=tracked_index` + `INDEX_FUND_PROXY_CALIBER`(info) | 正常参与全部聚合；附中性说明「按跟踪指数代理，非真实持仓穿透，也不代表基金净值」；无本地 `etf_share` 时资金面在 `coverage.missing` 列出并按覆盖不全降级（合计 null），不得显示为 0 |
| 缓存缺失 | `CACHE_MISSING` | 估值区与股票级重叠区显示「暂无估值 / 暂无成分披露」+ 刷新按钮提示；暴露/风险/资金面照常 |
| 缓存过期/不匹配 | `CACHE_STALE` / `CACHE_CONFIG_MISMATCH` | 顶部黄色提示条「估值缓存截至 X，可能不是最新交易日」/「配置已变更，部分新代码暂无缓存，点击刷新」；仍展示旧值并标 as_of |
| 某指数无估值 | valuation.status=unavailable | 该指数显示「暂无估值（数据源未覆盖）」；其他指数照常 |
| 估值部分字段缺失 | valuation.status=partial | 缺失单元格显示「暂无估值」/「暂无历史分位」；已得字段正常显示 |
| 某指数无本地日线 | risk.indices 对应 status=unavailable / warning | 回撤卡显示「本地无该指数日线，无法计算」；组合代理若被剔除则显示 partial + 剔除原因 |
| 份额样本不足 | `SHARE_SAMPLE_SHORT` / cumulative 5d/20d `insufficient_history` | 显著横幅；20 日卡显示「样本不足（已有 13/20 个单日估算）」；不得用 0 或已有天数合计冒充 |
| 份额覆盖不全 | `SHARE_COVERAGE_PARTIAL` / `coverage.missing` | 显示「已覆盖 n/m 只；缺：…」，相关合计标「不完整」或 null；缺份额的基金在解析表与资金面均有提示 |
| 份额源未日更 | trust 市场 `stale` 或区间 flagged | 显示「份额源未日更」，最新净申赎/广度/连续天数/累计等对应值 null，不显示数字 |
| 场内 ETF 指数代理（t8） | `flows.etf_proxy.status`：`ok`｜`partial`｜`unavailable` | `ok`：展示代理口径块（标签/notice 显著、覆盖表、指标、日柱、按指数表）；`partial`：显示覆盖缺口（`ETF_PROXY_COVERAGE_PARTIAL`、`indices[].missing/insufficient_history`）与「合计不完整」，只展示 `by_index` 中状态 ok 的指数数值，其余 null；`unavailable`：显示「暂无场内 ETF 指数代理数据」+ 原因（`ETF_PROXY_UNAVAILABLE`），不显示 0、不报错；任何情况下都不得把代理数值写成场外基金真实申赎或账户数据 |
| 判断支持·估值档位 | `judgment.valuation[].tier`：`low`｜`neutral`｜`high`｜`insufficient` | 逐指数展示综合档位与 PE/PB 单指标档位/分位/来源/窗口；缺失指标显示「数据不足」+原因（当前值缺失/历史分位缺失），不得显示 0/50；展示阈值与来源（默认或 `policy.<字段>`）与统一生成的 message；`judgment.valuation=[]` 时显示空态说明 |
| 判断支持·集中度结论 | `judgment.concentration.status`：`normal`｜`elevated`｜`unevaluated`；`partial_coverage`、`JUDGMENT_COVERAGE_PARTIAL` | 展示状态、metrics（Top1/Top3/重复暴露/HHI/有效 N/覆盖）、全部 triggers 与阈值来源；`unevaluated` 显示「未评估：暂无可解析的指数暴露（已解析权重 0.0%）」；`partial_coverage=true` 必须显著标注「仅基于已解析指数暴露（覆盖 X%），未解析权重不计入分子与分母，结论不代表整体组合」，不得把部分覆盖当整体组合 |
| 判断支持·增减仓复核 | `judgment.rebalance_review.items[].status`：`increase_review`｜`decrease_review`｜`none`｜`not_configured_target`｜`insufficient_data` | 逐指数独立展示（不汇总单一方向），展示中文状态标签、matched_rules、missing、实际/目标/偏离、V/C、阈值来源与 message；`not_configured_target` 显示「未配置目标」且不显示方向；`insufficient_data` 显示缺失输入说明、不显示方向；`note` 固定提示条目相互独立；展示 `summary` 计数；不得渲染成买卖指令或预测 |
| 刷新部分失败 | refresh status `ok=false, partial=true, cache_written=true, errors_count>0` 或 `CACHE_CARRIED` | 提示「部分源失败，旧缓存已保留或缺口已标注」，展示沿用分区/键与原始时间（`meta.market_cache.carried`/`CACHE_CARRIED`）；不得把沿用旧值显示为本次新鲜成功 |
| 证据缺口/跨期 | `bridged` 非空 | 单独灰显区块列出区间与累计差额，不混入日柱与托底计数 |
| 刷新中/失败 | status running / ok=false | 按钮显示进度/禁用；失败 toast + 保留旧数据与旧缓存 as_of；成功后重拉 overview |
| 移动端 | viewport ≤ 720px | 见 5.4 |

### 5.4 移动端与可访问性

- 断点：`≤ 720px` 单列；`721–1100px` 两列；`> 1100px` 与主看板一致的最大宽度容器。顶部工具条允许换行，徽标与按钮不溢出；字体最小 12px，正文 13–14px，关键读数 20–28px。
- 表格：外层 `.table-wrap { overflow-x: auto; -webkit-overflow-scrolling: touch; }`，首列 sticky；或宽表（估值、风险）在窄屏转卡片列表（每指数一卡，字段 dl 形式）。触控目标 ≥ 40×40 px；按钮不使用仅 hover 可见的操作；折叠/刷新按钮可键盘聚焦并有 `aria-label`。
- 图表：ECharts 容器显式高度（min 220px），监听 `resize` 重算；窄屏减少坐标轴标签（`axisLabel.interval: 'auto'` / `hideOverlap`），保留 tooltip 数值与单位；无图表时用 CSS 条形亦可，不依赖 CDN。
- 色彩：沿用现有主题变量（`--panel/--text/--muted/--line/--accent` 等），触发状态不能仅靠红绿区分，需配文字/图标（色盲友好）；深色模式/跟随系统与现有切换逻辑一致。
- 语义：`<main>`、`<section aria-labelledby>`、按钮 `type="button"`；数值与单位在同一声明内（如 `+78.34 亿元`），屏幕阅读器可读；正文中文标点与现有页面一致。
- 前端文件（HTML/JS/CSS/模板）**不得出现任何中文注释**；用户可见中文文案集中可控，方便禁用词扫描。

### 5.5 文件归属划分（并行协作）

| 归属 | 文件 | 可改内容 |
| --- | --- | --- |
| 需求/规格（本轮已完成） | `docs/LONGTERM_SPEC.md`、`config/funds.example.json` | 本文与示例；不改应用代码 |
| 后端 | `server/longterm.py`（新建，FastAPI `APIRouter`） | 配置读取/校验、指标计算、缓存读取、overview/refresh 路由 |
| 后端 | `ingest/longterm_refresh.py`（新建；可加 `ingest/longterm_sources.py`） | 外网抓取、字段解析、分部容错、原子写 `data/longterm_market.json`、CLI |
| 后端 | `server/app.py` | **仅** `from server import longterm` + `app.include_router(longterm.router)` 的最小接入；不移动/不改既有路由、缓存、自选逻辑 |
| 后端/运维 | `.gitignore`、`deploy/Dockerfile`、`deploy/entrypoint.sh` 等（如需） | 忽略 `data/longterm_market.json`、`config/funds.json`；保证新 `ingest` 模块随镜像复制（Dockerfile 已 `COPY ingest`）与缓存目录可写；不破坏现有采集 |
| 前端 | `web/longterm.html`、`web/longterm.js`、`web/longterm.css`（新建） | 页面结构、请求/渲染、空/错误/降级态、图表/条形、移动端 |
| 前端 | `web/index.html` | 仅在 `.topbar-tools` 加「长期持有」入口与版本串更新 |
| 前端 | `web/glossary.html` | 追加「长期持有参考台」术语说明与版本串更新 |
| 前端 | `web/styles.css`、`web/app.js` | 尽量不改；若需共享样式变量只做追加、不改既有选择器；`app.js` 原则上无需改动 |
| 文档/集成（队长或指定成员） | `README.md`、`docs/API_CONTRACT.md`、`docs/DATA_SOURCE.md`、`docs/ALGORITHM.md`、`CHANGELOG.md` | 按 §5.6 清单更新；合并前检查不覆盖其他未提交改动 |

约束：后端不要改 `web/`；前端不要改 `server/`/`ingest/`；双方不要动 `data/dashboard.db`、`assets/`、`config/watchlist.json`、既有 `web/app.js` 业务逻辑。并行期间若工作区存在其他人的未提交改动，只做最小插入；集成前运行只读自检与相关接口冒烟。

### 5.6 需要更新的文档 / 入口清单

- [ ] `README.md`：项目简介加入「长期持有参考台」；功能说明新增第 9 项（入口、四类读数、配置方式、刷新命令、样本限制、不构成投资建议）；环境要求/网络补充外部源域名与 `HTTPS_PROXY` 说明；采集与自检命令表新增 `python -m ingest.longterm_refresh`；目录结构加入 `config/funds.example.json`、`ingest/longterm_refresh.py`、`server/longterm.py`、`web/longterm.*`；已知问题补充：份额样本仅十余天、20 日不足、估值覆盖不均/可能缺失、持仓为季报前十大滞后、指数代理非真实账户、PE 来源差异、公开源可能限流；合规说明扩展。
- [ ] `docs/API_CONTRACT.md`：新增「13. 长期持有 `GET /api/longterm/overview` / `POST /api/longterm/refresh` / `GET /api/longterm/refresh/status`」章节（从本文 §4 搬运/维护，注明以本文件为前后端唯一依据；更新文件头适用范围）。
- [ ] `docs/DATA_SOURCE.md`：新增外部源表与样本/覆盖/回退（中证官网、蛋卷、天天基金 F10、东财数据中心国债），记录代理/headers/超时与未采用源；说明页面请求不打外网、缓存由离线刷新写入 `data/longterm_market.json`。
- [ ] `docs/ALGORITHM.md`：补充长期持有指标公式（或引用本文 §2），特别是 ERP、分位窗口、组合代理假设、净申赎样本规则。
- [ ] `docs/LONGTERM_SPEC.md`（本文）：后续若实现偏离，先修订本文并记录版本；本轮已交付。
- [ ] `CHANGELOG.md`：`## [未发布]` 下新增 `### 新增` 条目：长期持有参考台页面/配置/刷新脚本/接口/文档，说明影响面（新文件、`web/index.html` 入口、`server/app.py` 仅注册路由、无破坏性变更、无需迁移）；不要改历史条目。
- [ ] `web/glossary.html`：新增「长期持有参考台」章节与状态表（配置解析、指数暴露/同指数重复/HHI/有效指数数、PE(TTM)/PB/分位/股息率/ERP、回撤/最大回撤/MA200/波动率、组合指数代理假设、份额样本/单日估算/跨期 bridged/托底日/连续净申购/广度、风格相对强弱、自设规则状态与禁用措辞说明），版本串递增。
- [ ] `config/funds.example.json`：已交付；若 schema 变更同步更新示例与本文 §1。
- [ ] `.gitignore`：追加 `config/funds.json`、`data/longterm_market.json`（避免运行期个人配置与外源缓存被提交）。
- [ ] `web/index.html`：新增入口链接与 `?v=` 版本递增（属于前端改动，列入发布检查）。
- [ ] 可选：`scripts/smoke_api.py` 扩展或新增只读冒烟命令，覆盖 `/api/longterm/overview` 的 empty/ready 两态、`/api/longterm/refresh/status`；不写生产库。

---

## 6. 非目标与明确不做

1. **不做基金费率/跟踪误差体检**（管理费、托管费、销售服务费、跟踪误差/偏离度、规模/流动性打分等）：F10 基本概况虽含费率字段，本期不采集、不展示、不进入任何指标或规则；留待后续第 5 项需求，避免范围蔓延。
2. **不做买入推荐或自动交易**：不输出买入/卖出建议、目标价、仓位建议、加仓/减仓指令、择时信号、收益预测；不产生或发送任何交易指令；不把「触发」表述为应当采取某交易动作。纪律提示只复述用户自设规则与事实读数。
3. **不声称知道基金实时持仓或「国家队」当前持仓**：基金重仓来自季报（当前 2026-09-30，滞后）；指数权重来自中证官网披露日（当前 2026-12-15），不是基金实际持仓；份额为公开行情源 T+1 快照估算，非官方申赎确认；不推断任何机构身份、护盘意图或未来行为。沿用主看板「托底日」只是阈值观察标签，须加注。
4. **不改/不破坏现有功能**：盘中总览、分指数异动、收盘复盘、自动刷新倒计时、自选管理（watchlist）、静态资源 no-cache/版本串修复等保持原行为；本轮只新增页面/路由/脚本与最小接入。若并行工作区已有其他未提交改动，不覆盖、不回退；不做 git 提交。
5. **不直接写生产数据库**：`data/dashboard.db` 仅 `mode=ro` 只读；缓存只写 `data/` 下独立文件 `data/longterm_market.json`（原子替换）；不改 `assets/share_history`、`assets/huijin_pool.json`、`config/watchlist.json`。
6. **不还原个人账户盈亏/成本/税费**，不做持仓收益归因，不接入券商账户。
7. **不做实时估值/盘中刷新**：长期台为日频/周度参考；页面加载/手动刷新才更新，不在盘中自动轮询外网；估值/持仓缓存允许过期并显式标注。
8. 不引入付费或需登录源（Tushare 高积分、理杏仁、韭圈儿登录接口等）作为必需依赖；已验证免费公开源覆盖不足处一律显式降级「暂无」，不猜、不编。

---

## 7. 验收清单与残留风险

### 7.1 规格验收对照

- [x] `docs/LONGTERM_SPEC.md` 中文完成；`config/funds.example.json` 提供，字段与 schema 直接可照抄实现（§1、§4.2）。
- [x] 每项指标有公式、来源、时间尺度：穿透/重叠 §2.2；估值 §2.3；回撤风险 §2.4；资金面 §2.5；纪律 §2.6（阈值与状态枚举）。
- [x] 外部源逐项记录请求 URL、Headers、字段映射、实测样本值、覆盖缺口、耗时/失败与回退（§3.1–§3.11）；未获得的数据明确降级：股息率历史分位（蛋卷需登录）→ null；PB/股息率覆盖不足的指数 → null；创业板50 无估值源 → 「暂无估值」；创业板系无中证前十大 → 不计算指数前十大重叠，基金季报口径仍可用。
- [x] API 契约：路由、参数、响应 JSON 示例、单位、`as_of/source/warnings`、缺省与错误状态、缓存 TTL/失效/刷新方式（§4）；独立模块与文件归属（§5.5）。
- [x] 页面信息架构、入口、空配置、单基金解析失败、缓存缺失、样本不足、stale、移动端与文档更新清单（§5）。
- [x] 非目标明确（§6）。
- [x] 本轮只读调研：未修改应用代码、未写数据库、未执行 git 提交；新增文件仅 `config/funds.example.json` 与 `docs/LONGTERM_SPEC.md`。

### 7.2 残留风险与注意事项

1. **样本极短**：份额历史仅 2026-11-16 起 16 个快照日/13 个单日区间；20 日累计当前不可得，托底日/连续天数/广度/5 日累计都应视为早期读数，随采集累积才具参考性；不得做统计显著性宣称。
2. **净值近似**：净申赎用收盘价近似净值（未扣费用/折溢价），不是官方申赎或真实资金流；份额源有 `stale` 风险（沪市历史上曾整片不更新），已有 70% 规则但阈值本身是启发式，`stale` 时宁可不给数字。
3. **估值覆盖碎片化**：PE 主要覆盖 10 个中证系指数；PB/股息率仅蛋卷 8 个指数；创业板50（399673）无任何估值源；股息率历史分位不可得；PE 两源定义有差异（中证 TTM vs 蛋卷），已固定主源并在每个字段返回 `*_source/*_as_of`，但跨源切换的指数之间读数严格可比性有限。
4. **外部源不稳定/非正式**：中证 `indexCsiDsPe` 单只耗时可达 18.6 s；蛋卷接口需要特定 Referer 且可能变更/限流；天天基金 F10 为 HTML 页面，改版会使字段解析为 null；东财数据中心每页最多 500 条需 19 页；东方财富 push2/fundmobapi 在当前代理下失败，部署环境代理可能不同；必须坚持离线刷新、分部容错、保留旧缓存、绝不编造。
5. **分位口径**：PE 官方日频与 PB/非中证 PE 的蛋卷周频频率不同；10 年窗口边界/新股上市/指数编制调整会影响分位；窗口与样本量随字段返回，页面应展示以可复核；蛋卷历史仅约 10 年（2016-12 起），科创50 等更短，不能声称覆盖更长周期。
6. **股票级重叠仅为下界**：指数前十大只覆盖披露的 10 只（如沪深300 合计仅 20.92%）；基金季报前十大滞后（2026-09-30）且不含非股票持仓；真实全持仓重叠不可得，页面必须写明「披露前十大口径下界」，不得当作完整穿透。中证前十大不覆盖深证系（399006 等）。
7. **组合代理假设偏差**：指数价格收益不含分红、不含费率/跟踪误差、恒定权重每日再平衡、权重为用户相对权重；与真实账户收益和回撤路径可能显著不同；仅作「组合指数代理」，不得宣传为账户表现。
8. **自设规则不是投资建议**：阈值由用户自行填写，缺省不判；页面「触发」只代表规则条件成立；实现/文案验收须做禁用词扫描，防止把「触发」写成交易建议。
9. **并行改动风险**：本轮调研基线工作区干净，但其他成员可能同时改动 `web/index.html`、`web/styles.css`、`server/app.py`、`README/CHANGELOG` 等；集成时必须人工审查合并 diff，确保仅最小插入，不覆盖现有未提交的看板/自选/缓存修复；不执行 git 提交。
10. **网络环境**：本机实测通过本地代理 `127.0.0.1:7890`；生产容器/服务器可能无外网或需不同代理/超时；刷新失败必须只影响缓存更新，不阻塞页面只读接口。

### 7.1 阶段资金面 presentation（t8 修订：basis 枚举与混合分支）

- `flows.presentation` 是只读派生块（`primary/proxy_role/direct_role/basis/summary_key/reason_codes/reason/message/templates`），不改 `flows.coverage/daily/etf_proxy` 的原数值与状态。
- `basis` 枚举：`offsite`（仅可信场外配置）、`onsite`（仅可信场内配置）、`mixed`（同时存在场内与场外可信证据；**不得再归为 offsite**）、`unknown`（无可信证据）。场内/场外分别以既有可信 ETF 名称/类型（联接/LOF/增强/主动=场外证据；明确 ETF 且非联接=场内证据）判定，`metadata_valid=false` 不用于判定。
- `basis=offsite`：`primary=etf_proxy`（场外代理主要参考块；即使直接口径有一笔完整单日仍以代理为主），`proxy_role=primary`，`direct_role=supplementary`；代理可读 `summary_key=offsite_proxy_primary`；代理不可读 `summary_key=no_flow_data` + `proxy_not_readable` + `reason`（仍 `primary=etf_proxy` 标主要入口但无数据原因，不显示金额）。
- `basis=onsite`：直接可读时 `primary=direct/proxy_role=supplementary/direct_role=primary/summary_key=onsite_direct_primary`；直接不可读但代理可读 `primary=etf_proxy/proxy_role=supplementary/direct_role=unavailable/summary_key=proxy_only_unknown`（不建立新的主要结论）；均无 `none/no_flow_data`。
- `basis=mixed`：`primary=mixed`、`proxy_role=mixed_reference`、`direct_role=independent`，`reason_codes` 含 `config_role_mixed`、`config_role_offsite`、`config_role_onsite`；代理可读且直接可读或不 `summary_key=mixed_proxy_reference`（直接不可读时附 `direct_not_readable`）；代理不可读时 `summary_key=no_flow_data` + `proxy_not_readable` + `reason`，直接不可读再加 `direct_not_readable`；即使直接可读也不升格为整体主读数（场内直接独立可见、不可相加）。
- `basis=unknown`：不硬称场外；仅代理可读 `primary=etf_proxy/proxy_role=supplementary/direct_role=unavailable/summary_key=proxy_only_unknown`；直接可读时 `primary=direct`、`summary_key=onsite_direct_primary` 并列；均无 `none/no_flow_data`。回归：`scripts/test_longterm.py::test_flow_presentation_and_judgment_method` 覆盖 onsite/offsite/mixed（双可读、无代理、无直接、双无）/unknown。

---

## 附录 A：本次实测命令/环境摘要

- 本地库只读核验（`sqlite3` `file:data/dashboard.db?mode=ro`）：表 10 张；`etf_basic` 27 行；`etf_daily` 19917 行；`index_daily` 10850 行（14 个指数各 775 行，2023-10-09 至 2026-12-15）；`etf_share` 387 行（16 个快照日）；`meta.generated_at = 2026-12-15T15:41:24+08:00`、`meta.trade_date = 2026-12-15`；`quant/config.json` 的 `topup_threshold = 100.0`、`topup_excluded_periods = []`。
- 外部探针时间：2026-12-16 上午（Asia/Shanghai）；代理 `http://127.0.0.1:7890`；浏览器 UA `Mozilla/5.0 ... Chrome/126.0 Safari/537.36`。
- 已实测成功：中证指数官网 `indexValuation`、`indexCsiDsPe`、`top10new`、`industry-weight`、`index-basic-info`；蛋卷 `index_eva/dj`、`index_eva/detail`、`pe_history?day=all`、`pb_history?day=all`、`roe_history?day=all`；天天基金 F10 `jbgk_{code}.html`、`FundArchivesDatas.aspx?type=jjcc`、`api.fund.eastmoney.com/f10/lsjz`；东财数据中心 `RPTA_WEB_TREASURYYIELD`（19 页全量）。
- 已实测失败/不可用：东财 `push2`（RemoteDisconnected）、`push2his`（rc=102）、`fundmobapi`（61136403 网络繁忙）、蛋卷 `djapi/fund/510300`（600001 暂不销售）、蛋卷 `yeild_history`/`yield_history`（300001 需登录）、`legulegu.com`（403）。
- 原始响应、样本数值与覆盖率已在 §2、§3 各表记录；未在本文出现的数值/接口均未被验证，不应在实现中假定。
