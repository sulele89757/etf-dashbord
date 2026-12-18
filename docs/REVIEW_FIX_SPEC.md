# REVIEW_FIX_SPEC · code review 修复口径与规格补丁

> 版本：2026-12-16（analyst）｜状态：下游实现与验收的唯一增补口径
> 适用范围：长期持有参考台（`server/longterm.py`、`ingest/longterm_sources.py`、`ingest/longterm_refresh.py`、`web/`、测试与相关文档）
> 效力：本文件只对本次 review 修复点作出裁定；与 `docs/LONGTERM_SPEC.md` 旧文冲突处，以本文件为准。其余未涉及口径（暴露/风险/资金面/既有纪律条目）不变。
> 合规红线：所有判断支持只做**公开数据的事实归纳 + 固定规则的阈值复核 + 用户自设阈值复核**，不预测收益、不输出交易指令、不构成投资建议；不得把缺失值当 0，不得编造数据。

## 0. 裁定摘要

| 编号 | review 发现 | 裁定 | 主责 |
| --- | --- | --- | --- |
| F1 | 只有事实输入，没有判断支持 | 新增顶层 `judgment`：估值档位、重叠/集中度结论、增减仓复核规则三块；固定算法 + 可覆盖阈值，见 §1 | 后端 + 前端 |
| F2 | 元数据不可信仍按解析指数纳入聚合 | 只有 F10 `name` 有效且 `type` 可信才可得到 `mapping_mode`；否则 `mapping_mode=null`、`supported=false`、`status="degraded"`，任何解析结果都不参与聚合，见 §2 | 后端 |
| F3 | 任意 `index_code=999999` 被当 tracked_index | 只有规范指数注册表中的代码可纳入；非注册表代码一律不纳入，逐基金 200 + `unsupported` + `INDEX_UNSUPPORTED`，见 §3 | 后端 |
| F4 | 刷新业务失败被当成「未覆盖」，旧缓存被空值覆盖 | fetcher 契约收紧：合法未覆盖才返回 `None`，其余失败一律抛错；失败逐分区/逐键沿用旧值并标 `carried_from`，成功计数只计本次，见 §4 | 后端 |
| F5 | `version:null` 被放行 | 缺省允许；出现时必须是 JSON 整数 `1`，`null`/`"1"`/`1.0`/`true`/其它值一律 422，见 §5 | 后端 |
| F6 | 规格、实现、测试不一致 | 按 §6 验收用例与文档分工同步；历史验证报告不篡改 | 全员 |

## 1. 判断支持（`judgment`）

### 1.1 合规边界与措辞硬约束

- 三块判断都是「公开数据的档位/结论」或「按用户自设阈值与固定规则是否命中复核条件」，**不是**买卖建议、目标价、仓位建议或对未来的预测。
- 状态名固定为下文枚举；方向状态只允许「触发增加敞口复核 / 触发降低敞口复核」，不得改成「建议加仓/减仓/买入/卖出」。
- **禁用词扫描**：对 `judgment` 下所有面向用户的字符串（`message`、`status_label`、`tier_label`、`note` 等）先删除固定免责短语 `不构成投资建议`，剩余文本不得包含以下任一子串（大小写不敏感、去空白后匹配）：
  `建议买入`、`建议卖出`、`买入建议`、`卖出建议`、`建议加仓`、`建议减仓`、`建议调仓`、`建议持有`、`加仓`、`减仓`、`买入`、`卖出`、`推荐`、`应买`、`应卖`、`目标价`、`仓位建议`、`抄底`、`逃顶`、`必涨`、`稳赚`、`看多`、`看空`。
  验收时 API 返回与页面渲染文本同时扫描，命中即失败。
- `judgment.disclaimer` 固定为：`以下档位、集中度结论与复核提示仅由公开数据与用户自设阈值按固定规则计算，是事实归纳与规则触发结果，不构成投资建议。`
- `judgment.rebalance_review.note` 固定为：`各指数条目相互独立，不汇总为单一组合方向；同一组合可能同时出现触发增加敞口复核与触发降低敞口复核的条目。`

### 1.2 `policy` 扩展字段、默认值、校验

在 `policy` 下新增 5 个可选、扁平的阈值字段（与现有 `deviation_pp`、`drawdown_review_pct` 同级）：

```jsonc
"policy": {
  "targets": {"000300": 45, "000016": 25, "000905": 30},   // 既有，不变
  "deviation_pp": 5,                                        // 既有，不变
  "drawdown_review_pct": 15,                                // 既有，不变
  "valuation_low_pct": 25,                 // 可选；估值分位「偏低」上界，默认 30
  "valuation_high_pct": 70,                // 可选；估值分位「偏高」下界，默认 70
  "duplicate_exposure_review_pct": 50,     // 可选；单一指数重复暴露复核阈值，默认 50
  "top1_review_pct": 50,                   // 可选；Top1 指数暴露复核阈值，默认 50
  "top3_review_pct": 80                    // 可选；Top3 指数暴露复核阈值，默认 80
}
```

| 字段 | 缺省 | 合法值 | 非法值处理 |
| --- | --- | --- | --- |
| `valuation_low_pct` | 30 | 有限数（非 bool）且 `0 ≤ v ≤ 100` | 422 `ConfigError` |
| `valuation_high_pct` | 70 | 有限数（非 bool）且 `0 ≤ v ≤ 100` | 422 `ConfigError` |
| `duplicate_exposure_review_pct` | 50 | 有限数（非 bool）且 `0 < v ≤ 100` | 422 `ConfigError` |
| `top1_review_pct` | 50 | 有限数（非 bool）且 `0 < v ≤ 100` | 422 `ConfigError` |
| `top3_review_pct` | 80 | 有限数（非 bool）且 `0 < v ≤ 100` | 422 `ConfigError` |

规则：

1. 字段缺省或值为 `null`：按缺省默认值生效，`source="default"`。字段显式提供非 null 合法值：以用户值为准，`source="policy"`（即使用户值等于默认值，也标 `policy`）。
2. `valuation_low_pct` 与 `valuation_high_pct` 先各自补默认值，再做交叉校验：必须 `low < high`，否则 422（例：只填 `valuation_low_pct: 80` 时与默认 high=70 冲突 → 422；只填 `valuation_high_pct: 100` → low=30 生效）。
3. `NaN`/`Infinity`/字符串/布尔/负数/越界 → 422，中文原因指明字段与期望范围；不得静默回落默认值。
4. `policy` 内未知字段继续保持现行 §1.2「未知字段忽略」；`targets`/`deviation_pp`/`drawdown_review_pct` 校验不变。
5. `policy.configured` 语义扩展为：`targets` 非空，或 `deviation_pp`、`drawdown_review_pct`、上述 5 个阈值任一非 null。仅设置判断阈值时 `configured=true`。
6. `config.policy`（API）原样回显用户输入值（未设置为 `null`，不注入默认值），并新增上述 5 个键；空配置响应的 `config.policy` 同样带 5 个 `null` 键。**生效值**只放在 `judgment.thresholds`。

### 1.3 估值档位（`judgment.valuation`）

**输入**：现有 `valuation[]` 每项的 `pe_percentile_pct`、`pb_percentile_pct`（已按 10 年窗口、严格小于法计算并保留 1 位小数）及其对应 `pe_source`/`pb_source`、`pe_as_of`/`pb_as_of`、`pe_percentile_window`/`pb_percentile_window`。不新增数据源、不重算分位、不使用蛋卷自带 `pe_percentile/pb_percentile`。

**单指标档位**（PE、PB 各算一次；比较使用对外返回的已舍入 1 位小数分位值）：

| 条件 | `tier` | `tier_label` |
| --- | --- | --- |
| 该指标当前值与其历史分位均非 null | `pct ≤ valuation_low_pct` → `low`；`pct ≥ valuation_high_pct` → `high`；否则 `neutral` | 偏低 / 偏高 / 中性 |
| 当前值缺失，或当前值有但对应历史分位为 null | `insufficient` | 数据不足 |

边界含等号：默认阈值下 `pct=30.0→偏低`、`pct=70.0→偏高`、`30.1…69.9→中性`。缺失绝不按 0、50 或任何默认值代入。

**综合规则**（固定，`method="pe_pb_score_sum"`）：只对档位可得的指标计分：`偏低=-1`、`中性=0`、`偏高=+1`。`score = Σ 可得指标得分`（整数）；`basis` 为可得指标列表（保持 `["pe","pb"]` 顺序）。综合档位：

- `score ≤ -1` → `low`（偏低）；`score = 0` → `neutral`（中性）；`score ≥ 1` → `high`（偏高）。
- 无任何可得指标 → `score=null`、`tier="insufficient"`、`tier_label="数据不足"`。
- 等价展开：双可得时 低+低→低；低+中→低；低+高→中（方向分歧，message 注明）；中+中→中；中+高→高；高+高→高。仅单指标可得时综合档位等于该指标档位，`basis` 只列该指标，`missing` 列另一指标。

**范围与顺序**：与 `exposure.by_index` 相同的已纳入持有指数（`mapping_mode` 非 null），顺序一致。无已纳入指数时 `judgment.valuation=[]`。

**字段**（示意，非实测结论）：

```jsonc
{
  "index": "沪深300", "index_code": "000300",
  "tier": "neutral", "tier_label": "中性",
  "score": 0, "method": "pe_pb_score_sum", "basis": ["pe", "pb"], "missing": [],
  "pe": {
    "available": true, "percentile_pct": 50.3, "tier": "neutral", "tier_label": "中性",
    "reason": null, "current": 13.16, "source": "csindex_official", "as_of": "2026-12-15",
    "window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 2569, "frequency": "daily"}
  },
  "pb": {
    "available": true, "percentile_pct": 29.0, "tier": "low", "tier_label": "偏低",
    "reason": null, "current": 1.367, "source": "danjuan", "as_of": "2026-12-15",
    "window": {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 517, "frequency": "weekly"}
  },
  "thresholds": {
    "low_pct": {"value": 30.0, "source": "default"},
    "high_pct": {"value": 70.0, "source": "default"}
  },
  "as_of": "2026-12-15",
  "message": "「沪深300」综合估值档位：中性。PE 分位 50.3%（中性）、PB 分位 29.0%（偏低）；按可得指标打分求和为 0。阈值：偏低 ≤30.0%（默认）、偏高 ≥70.0%（默认）。分位为近 10 年可得历史的公开数据归纳，不构成投资建议。"
}
```

- 指标对象字段：`available`（该指标档位可得）；`percentile_pct`（同 `valuation[].pe_percentile_pct`/`pb_percentile_pct`，不可得为 null）；`tier`/`tier_label`（不可得为 `insufficient`/`数据不足`）；`reason`：不可得时为 `"value_missing"` 或 `"percentile_missing"`（当前值与分位均缺时取 `"value_missing"`），可得为 null；`current`（对应 `pe_ttm`/`pb`，可仅有值无分位）；`source`、`as_of`、`window` 取现有估值字段（无则 null）。
- `missing`：档位不可得的指标名列表，如 `["pb"]`；`missing` 与 `basis` 互斥且并集恒为 `["pe","pb"]`（全不可得时 basis=[]、missing=["pe","pb"]）。
- `thresholds.low_pct/high_pct` 各自 `{value, source}`，来源可为 `default` 或 `policy`。
- `as_of`：可得指标 `as_of` 的最大值，全不可得为 null。
- `message` 必须含：指数名、综合档位、每个可得指标的分位与单指标档位、不可得指标的「数据不足」与原因、所用阈值及来源、固定免责短语。模板由后端统一生成，禁止手拼方向词。

### 1.4 重叠/集中度结论（`judgment.concentration`）

**输入**：现有 `exposure.by_index`、`exposure.duplicates`、`exposure.concentration`、`exposure.resolved_weight_pct`/`unresolved_weight_pct`（这些口径本身不变；未纳入基金只存在于 `unresolved_weight_pct` 与 `by_style.未分类` 残差，不进入 `by_index`）。HHI 直接复用 `exposure.concentration.index_hhi`（在已解析指数暴露上归一 `p_k = E_k / resolved`），不另算一套。

**指标**：

- `duplicate_exposure_pct`：所有 `fund_count ≥ 2` 的指数暴露之和（同现有，仅展示）。
- `max_duplicate_index_pct`：`fund_count ≥ 2` 的指数中最大的 `weight_pct`，无则 null。**重复触发按单个指数判断**，不用合计值代替。
- `top1_index_pct`、`top3_index_pct`、`top3_indices`、`index_hhi`、`effective_n`、`coverage_pct`：同 `exposure.concentration`。

**阈值与来源**：`duplicate_exposure_review_pct`、`top1_review_pct`、`top3_review_pct`，各为 `{value, source}`。

**判定**（比较值取暴露的 2 位小数结果，含等号；差值容差 `1e-9`）：

1. `exposure.concentration.status == "unavailable"`（`resolved_weight_pct = 0`）→ `status="unevaluated"`、`status_label="未评估"`、`reason="no_resolved_exposure"`，`metrics` 数值字段全 null、`top3_indices=[]`、`coverage_pct=0.0`、`triggers=[]`。
2. 否则按顺序生成触发原因：
   - `duplicate_index`：对每个 `fund_count ≥ 2` 且 `weight_pct ≥ duplicate_exposure_review_pct` 的指数各一条（按暴露权重降序、代码升序）。
   - `top1`：`top1_index_pct ≥ top1_review_pct` 一条，带 Top1 指数。
   - `top3`：`top3_index_pct ≥ top3_review_pct` 一条。
3. `triggers` 非空 → `status="elevated"`、`status_label="偏高"`；否则 `status="normal"`、`status_label="正常"`；`reason=null`。
4. `coverage_pct < 100`（即 `exposure.concentration.status=="partial"`）时仍按已解析指数暴露判定，但必须 `partial_coverage=true`，并在 `message` 写明「仅基于已解析指数暴露（覆盖 X%），未解析权重不计入分子与分母，结论不代表整体组合」；同时顶层附 `JUDGMENT_COVERAGE_PARTIAL`（warn，scope `judgment:concentration`）。`coverage_pct=100` 时 `partial_coverage=false`。

**字段**：

```jsonc
{
  "status": "elevated", "status_label": "偏高", "reason": null,
  "metrics": {
    "duplicate_exposure_pct": 80.0, "max_duplicate_index_pct": 55.0,
    "top1_index_pct": 55.0, "top3_index_pct": 100.0,
    "top3_indices": ["沪深300", "上证50", "中证500"],
    "index_hhi": 0.405, "effective_n": 2.47, "coverage_pct": 100.0
  },
  "partial_coverage": false,
  "thresholds": {
    "duplicate_exposure_review_pct": {"value": 50.0, "source": "default"},
    "top1_review_pct": {"value": 50.0, "source": "default"},
    "top3_review_pct": {"value": 80.0, "source": "default"}
  },
  "triggers": [
    {"rule": "duplicate_index", "index": "沪深300", "index_code": "000300", "value_pct": 55.0,
     "threshold_pct": 50.0, "threshold_source": "default",
     "message": "同一指数重复暴露：沪深300 合计暴露 55.0%（4 只基金），达到复核阈值 50.0%（默认）。"},
    {"rule": "top3", "index": null, "index_code": null, "value_pct": 100.0,
     "threshold_pct": 80.0, "threshold_source": "default",
     "message": "前三大指数合计暴露 100.0%，达到复核阈值 80.0%（默认）。"}
  ],
  "message": "集中度结论：偏高。触发原因：同一指数重复暴露（沪深300 55.0% ≥ 50.0%，默认）；前三大指数合计 100.0% ≥ 80.0%（默认）。基于已解析指数暴露，覆盖 100.0%。"
}
```

- `triggers[].rule` 枚举：`duplicate_index`｜`top1`｜`top3`；`top1` 的 `index/index_code` 为 Top1 指数，`top3` 两者为 null。
- `message` 必须列出所有触发规则、实际值、阈值与来源、`coverage_pct`；无触发时写「未达到任何复核阈值」；未评估时写「暂无可解析的指数暴露（已解析权重 0.0%）」。
- 既有 `exposure` 字段不改；`judgment.concentration` 是新增结论层。

### 1.5 增减仓复核规则（`judgment.rebalance_review`）

**范围**：对每个已纳入的持有指数（同 `exposure.by_index` 顺序）生成一条 `items[]`；不对未持有指数生成条目（`policy.targets` 中未持有的指数仍只走既有 `POLICY_PARTIAL_TARGETS` info 提示）。`items` 相互独立，**不**汇总为单一组合方向，只给计数 `summary`。

**每条输入**：`actual_pct`（`exposure.by_index[].weight_pct`）、`target_pct`（`policy.targets` 归一后的 `target_weight_pct`）、`D = deviation_pp`（`exposure.by_index[].deviation_pp`，2 位小数，含符号）、`T_dev = policy.deviation_pp`、`V = judgment.valuation` 同指数的综合档位、`C = judgment.concentration.status`。

**状态判定顺序**（先到先得）：

1. `policy.targets` 为空，或该指数无目标 → `status="not_configured_target"`、`status_label="未配置目标"`。即使估值/集中度缺失也归此状态（目标不存在时不做个性化方向判定）。
2. 目标存在，但以下任一必需输入不可得 → `status="insufficient_data"`、`status_label="数据不足"`，`missing[]` 列出全部缺失项：`deviation_pp`（`T_dev` 未配置）、`valuation`（综合档位为 `insufficient`）、`concentration`（集中度为 `unevaluated`）。
3. 输入齐全时按固定规则判定（`T_dev > 0`）：
   - **R1**：`D ≥ +T_dev` 且 `V=high` → `matched_rules` 加 `overweight_and_high_valuation`。
   - **R2**：`D ≥ +T_dev` 且 `C=elevated` → `matched_rules` 加 `overweight_and_elevated_concentration`。
   - **R3**：`D ≤ −T_dev` 且 `V=low` 且 `C=normal` → `matched_rules` 加 `underweight_low_valuation_normal_concentration`。
   - 命中 R1 或 R2 → `status="decrease_review"`、`status_label="触发降低敞口复核"`；否则命中 R3 → `status="increase_review"`、`status_label="触发增加敞口复核"`；否则 `status="none"`、`status_label="无规则触发"`、`matched_rules=[]`。
   - `T_dev > 0` 使 R1/R2 与 R3 不可能同时命中；`matched_rules` 按 R1、R2、R3 顺序列出全部命中项。

**真值表**（目标、`T_dev` 存在且 `V`/`C` 可得）：

| 偏离 `D` | 估值 `V` | 集中度 `C` | `status` | `matched_rules` |
| --- | --- | --- | --- | --- |
| `D ≥ +T_dev` | 偏高 | 正常 | `decrease_review` | R1 |
| `D ≥ +T_dev` | 偏高 | 偏高 | `decrease_review` | R1, R2 |
| `D ≥ +T_dev` | 中性或偏低 | 偏高 | `decrease_review` | R2 |
| `D ≥ +T_dev` | 中性或偏低 | 正常 | `none` | — |
| `−T_dev < D < +T_dev` | 任意可得 | 正常或偏高 | `none` | — |
| `D ≤ −T_dev` | 偏低 | 正常 | `increase_review` | R3 |
| `D ≤ −T_dev` | 偏低 | 偏高 | `none` | — |
| `D ≤ −T_dev` | 中性或偏高 | 正常或偏高 | `none` | — |

边界：`D = +T_dev` 视为达到超配阈值；`D = −T_dev` 视为达到低配阈值（与既有 `discipline` 偏离条目同口径）。

**字段**（示意）：

```jsonc
{
  "index": "沪深300", "index_code": "000300",
  "status": "decrease_review", "status_label": "触发降低敞口复核",
  "actual_pct": 55.0, "target_pct": 45.0, "deviation_pp": 10.0, "deviation_threshold_pp": 5.0,
  "valuation_tier": "high", "valuation_tier_label": "偏高",
  "concentration_status": "elevated", "concentration_status_label": "偏高",
  "coverage_pct": 100.0,
  "thresholds": {
    "deviation_pp": {"value": 5.0, "source": "policy"},
    "valuation_low_pct": {"value": 30.0, "source": "default"},
    "valuation_high_pct": {"value": 70.0, "source": "default"},
    "duplicate_exposure_review_pct": {"value": 50.0, "source": "default"},
    "top1_review_pct": {"value": 50.0, "source": "default"},
    "top3_review_pct": {"value": 80.0, "source": "default"}
  },
  "matched_rules": ["overweight_and_high_valuation"],
  "missing": [],
  "message": "指数「沪深300」实际暴露 55.0%，自设目标 45.0%，偏离 +10.00pp（偏离复核阈值 ±5.0pp，来源：policy.deviation_pp）；综合估值档位「偏高」（PE 分位 82.0%、PB 分位 75.0%）；集中度结论「偏高」（Top1 55.0%、Top3 100.0%、同指数重复暴露 80.0%，阈值来源见 judgment.thresholds）。按用户自设规则：高于目标达到偏离阈值且估值档位偏高 → 触发降低敞口复核。当前状态：触发降低敞口复核（仅按用户自设规则生成的复核提示，不构成投资建议）。"
}
```

- `deviation_pp` 无默认值：未配置时 `deviation_threshold_pp=null`，`thresholds.deviation_pp={"value":null,"source":null}`。其余 5 项来源同 §1.2。
- `target_pct`、`deviation_pp` 在未配置目标时为 null；`valuation_tier` 取综合档位（不可得为 `insufficient`）；`concentration_status` 取 §1.4 的 `status`。
- `summary` 恒含：`{total, increase_review, decrease_review, none, not_configured_target, insufficient_data}`，`total = items.length`。
- **文案模板**（后端统一生成；文案必须与 `status`、`matched_rules` 一致）：
  - `not_configured_target`：`指数「{index}」实际暴露 {actual:.1f}%；未配置该指数的自设目标权重（policy.targets），不进行增减仓规则复核。当前状态：未配置目标（仅按用户自设规则生成的复核提示，不构成投资建议）。`
  - `insufficient_data`：`指数「{index}」实际暴露 {actual:.1f}%，自设目标 {target:.1f}%，偏离 {signed}pp；判定所需输入不足：{missing 的中文说明}。当前状态：数据不足，不输出方向性复核提示（仅按用户自设规则生成的复核提示，不构成投资建议）。` 其中 missing 映射：`deviation_pp`→`未配置偏离容忍度 policy.deviation_pp`；`valuation`→`估值档位数据不足`；`concentration`→`集中度结论未评估`。
  - `increase_review`：`指数「{index}」实际暴露 {actual:.1f}%，自设目标 {target:.1f}%，偏离 {signed}pp（偏离阈值 ±{T_dev:.1f}pp，来源：policy.deviation_pp）；综合估值档位「偏低」；集中度结论「正常」（Top1 {top1:.1f}%、Top3 {top3:.1f}%、同指数重复暴露 {dup:.1f}%，覆盖 {cov:.1f}%）。按用户自设规则：低于目标达到偏离阈值、估值档位偏低且集中度正常 → 触发增加敞口复核。当前状态：触发增加敞口复核（仅按用户自设规则生成的复核提示，不构成投资建议）。`
  - `decrease_review`：模板同上，把判据替换为实际命中的 R1/R2 描述（偏高估值和/或集中度偏高），结尾 `当前状态：触发降低敞口复核（仅按用户自设规则生成的复核提示，不构成投资建议）。`
  - `none`：`指数「{index}」实际暴露 {actual:.1f}%，自设目标 {target:.1f}%，偏离 {signed}pp（偏离阈值 ±{T_dev:.1f}pp，来源：policy.deviation_pp）；综合估值档位「{V_label}」；集中度结论「{C_label}」（Top1 {top1:.1f}%、Top3 {top3:.1f}%、同指数重复暴露 {dup:.1f}%，覆盖 {cov:.1f}%）。按用户自设规则未命中任何复核条件。当前状态：无规则触发（仅按用户自设规则生成的复核提示，不构成投资建议）。`
  - 所有阈值在 `message` 中首次出现时必须带来源（`默认` 或 `policy.<字段名>`）；`thresholds` 对象是机器可读的权威来源。
- 对 `partial_coverage=true` 的指数，`decrease_review`/`increase_review` 的文案中 `覆盖 {cov:.1f}%` 后加注「集中度仅基于已解析指数暴露」。

### 1.6 `judgment` 顶层结构与空态

```jsonc
"judgment": {
  "disclaimer": "……",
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
  "valuation": [],
  "concentration": {},
  "rebalance_review": {"note": "……", "items": [], "summary": {"total": 0, "increase_review": 0, "decrease_review": 0, "none": 0, "not_configured_target": 0, "insufficient_data": 0}}
}
```

- `state="ready"` 时 `judgment` 恒为对象且各键齐全；`state="empty_config"` 时 `judgment=null`。
- 新增 warning：`JUDGMENT_COVERAGE_PARTIAL`（warn，scope `judgment:concentration`，仅 `partial_coverage=true` 且可评估时）。不因数据不足而新增 error；缺失通过 `tier=insufficient`、`missing[]`、`reason` 表达。
- 既有 `valuation[]`、`exposure`、`discipline` 结构保持不变；`judgment` 为纯新增。

## 2. 元数据可信度（修订 LONGTERM_SPEC §1.3）

### 2.1 可信判定与纳入不变量

**可信元数据**（两个条件同时满足）：

1. `cache.funds[code].name` 是字符串，`strip()` 后非空，且不等于 6 位基金代码本身；来源必须是 F10 缓存字段（配置 `name`、本地 `etf_basic.name` 或代码回退都**不能**让元数据变可信）。
2. `cache.funds[code].type` 是字符串，`strip()` 后非空且不等于 `"unknown"`。

**纳入规则**：

- 元数据可信 + `type` 含 `指数型-股票`：解析出的 `index_code` 在已支持指数集合内 → `mapping_mode="tracked_index"`；无法解析 → 不纳入。
- 元数据可信 + 其它已知类型（股票型/混合型/债券型/货币型等）：默认不纳入；仅当配置显式给了 `index` 或 `index_code` 且解析结果在已支持指数集合内 → `mapping_mode="manual_proxy"`。
- 元数据不可信（缓存无该代码条目、无有效简称、或类型缺失/unknown）：不论本地池或配置能否解析指数，`mapping_mode=null`，不纳入。

**新不变量（实现与测试都按此断言）**：

`status == "ok"` ⇔ `supported == true` ⇔ `mapping_mode ∈ {"tracked_index","manual_proxy"}` ⇔ `index_code ∈ 已支持指数集合`。

`supported` 的语义修订为「当前是否以有效映射参与聚合」，不再表示「类型是否为指数型」（类型原因看 `type` 与 warnings）。所有消费点（`_held_indices`、暴露、`duplicates`、`concentration`、估值、风险、`portfolio_proxy`、`overlap.stock_level.index_top10` 与 `fund_top10`、`_build_flows`、`_build_etf_proxy`、`_build_discipline`、`judgment`、刷新 `needed_codes`）统一以 `mapping_mode in ("tracked_index","manual_proxy")` 为唯一纳入条件，不得只判 `supported` 或 `index_code`。

### 2.2 逐情形结果

| 情形 | `supported` | `status` | `mapping_mode` | `index`/`index_code` 输出 | 聚合 | warnings（基金级） |
| --- | --- | --- | --- | --- | --- | --- |
| 元数据可信 + 指数型 + 解析到已支持指数 | true | `ok` | `tracked_index` | 解析结果 | 全部纳入 | 场外/联接/增强/LOF 仍给 `INDEX_FUND_PROXY_CALIBER`（info） |
| 元数据可信 + 指数型 + 跟踪标的无法归一（`index_code=null`） | false | `degraded` | null | 原文, null | 不纳入；权重入 `unresolved_weight_pct` | `INDEX_UNRESOLVED`（warn） |
| 元数据可信 + 指数型 + 解析/配置代码不在支持集合（如 999999） | false | `unsupported` | null | 解析结果（仅展示/诊断） | 不纳入 | `INDEX_UNSUPPORTED`（warn） |
| 元数据可信 + 已知非指数型，未配置参考指数 | false | `unsupported` | null | null, null | 不纳入 | `FUND_TYPE_UNSUPPORTED`（warn） |
| 元数据可信 + 已知非指数型 + 配置参考指数在支持集合 | true | `ok` | `manual_proxy` | 参考指数 | 纳入（参考指数代理口径） | `REFERENCE_INDEX_PROXY`（warn） |
| 元数据可信 + 已知非指数型 + 配置参考指数不在支持集合 | false | `unsupported` | null | 解析结果（仅展示） | 不纳入 | `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`（均 warn） |
| **元数据不可信**（无缓存条目 / 无有效简称 / 类型缺失或 unknown），无论本地池或配置能否解析指数 | **false** | **`degraded`** | **null** | 若有解析结果则保留（仅展示/诊断，可为 null） | **不纳入任何聚合** | `METADATA_MISSING`（warn）；本地池参与回退时加 `METADATA_FALLBACK_LOCAL`（info）；配置了 `index`/`index_code` 时加 `INDEX_OVERRIDE_IGNORED`（warn）；若解析出的代码不在支持集合再加 `INDEX_UNSUPPORTED`（warn） |

补充：

- 元数据不可信时**不输出** `FUND_TYPE_UNSUPPORTED`、`INDEX_UNRESOLVED`、`INDEX_FUND_PROXY_CALIBER`、`REFERENCE_INDEX_PROXY`（这些都属于「类型/代理已获采信」的分支）。
- 不可信条目仍出现在 `funds[]` 中（展示配置的基金代码、展示名、权重、状态与 warnings），但不进入 `exposure.by_index`、`duplicates`、`concentration`、`valuation`、`risk.indices`、`portfolio_proxy`、`overlap.index_top10`、`overlap.fund_top10`、`flows.configured_funds`、`flows.etf_proxy`、`discipline`、`judgment`；其权重只体现在 `exposure.unresolved_weight_pct` 与 `by_style` 的「未分类」残差。
- `name` 展示优先级不变（配置 `name` → F10 缓存 `name` → 本地 `etf_basic.name` → 代码）；`name_source` 照旧；`index`/`index_code`/`index_source` 保留解析结果用于解释，不代表纳入。
- `METADATA_MISSING` message 必须写明：缺少有效基金简称或类型、不可信、`mapping_mode=null`、不参与任何聚合、配置/本地解析的指数不生效。`METADATA_FALLBACK_LOCAL` 的旧文案（「已回退本地监测池」暗示参与）改为「仅用于展示，不参与聚合」。`INDEX_OVERRIDE_IGNORED` message：`配置的 index/index_code 因 F10 元数据不可信未生效，仅作展示；该基金 mapping_mode=null，不参与任何聚合。`
- **999999**：F10 页面只有类型无有效简称（或缓存缺失）→ 永远落入「元数据不可信」行：`name` 为配置/本地/代码回退、`type="unknown"`、`supported=false`、`status="degraded"`、`mapping_mode=null`，即使配置 `index:"沪深300"` 也仍是 `degraded`/null 并给 `INDEX_OVERRIDE_IGNORED`。不得输出 `unsupported` + `FUND_TYPE_UNSUPPORTED`（旧行为），也不得输出 `ok`/`tracked_index`。
- **本地池回退**：缓存无该代码或缓存条目不可信，但 `etf_basic` 有该代码 → 名称/`index_name`+`meta.index_map` 只用于展示与诊断；`type` 仍为 `"unknown"`、`supported=false`、`status="degraded"`、`mapping_mode=null`，附 `METADATA_MISSING` + `METADATA_FALLBACK_LOCAL`，不参与任何聚合。
- **手动配置**：仅对元数据可信的主动基金生效（`manual_proxy`）；对元数据不可信条目（含 999999）不生效，仅触发 `INDEX_OVERRIDE_IGNORED`。元数据可信的指数型基金配置 `index/index_code` 为手动覆盖跟踪指数，走 `tracked_index`。
- 真实非指数基金（如 000198 天弘余额宝货币，有 F10 有效简称与类型）仍为 `unsupported` + `FUND_TYPE_UNSUPPORTED`，不带 `METADATA_MISSING`。
- 刷新侧：只有本次 F10 成功解析到有效简称且类型非空的元数据才写入 `funds`、计入摘要；F10 抓取失败/结构不符/无有效简称或类型时，旧缓存仅当同时具备有效 `name` 与非空 `type`（且非 unknown）才可沿用并标 `carried_from`；否则不写该代码并记 `errors`（见 §4）。

## 3. 未知/未支持指数（修订 LONGTERM_SPEC §1.3、§4.5）

### 3.1 已支持指数集合

- 已支持指数集合 = 后端唯一规范指数注册表（由 t4 收敛到单一 canonical 模块；现有 14 个代码：000300、000016、000905、000852、000510、000688、399006、000698、399673、000010、000018、399330、000906、000001）。`index` 别名解析、`index_code` 校验、`resolve_tracking`、`_resolve_target_key`、估值名称映射与所有 `CODE_TO_NAME` 判断必须引用同一集合，不得各自维护副本。
- 指数基金的 `tracked_index`（含手动覆盖的跟踪指数）与主动基金 `manual_proxy` 的参考指数，其最终 `index_code` 必须属于该集合；不属于即不纳入（状态见下）。

### 3.2 状态与 HTTP

| 情形 | HTTP | `supported` | `status` | `mapping_mode` | `index_code` 输出 | warnings |
| --- | --- | --- | --- | --- | --- | --- |
| 元数据可信指数型，解析到注册表内代码 | 200 | true | `ok` | `tracked_index` | 注册表代码 | 场外等口径提示照旧 |
| 元数据可信指数型，跟踪标的文本无法解析（无代码） | 200 | false | `degraded` | null | null | `INDEX_UNRESOLVED` |
| 元数据可信指数型，`index_code` 为非注册表 6 位代码（如 `999999`），只填 `index_code` 或 `index` 为不可解析标签 | 200 | false | `unsupported` | null | 原值（仅展示/诊断） | `INDEX_UNSUPPORTED`（warn） |
| 元数据可信指数型，`index` 可解析且与 `index_code` 不一致（如 `index:"沪深300"` + `index_code:"999999"`） | **422** | — | — | — | — | `ConfigError`，原因含 `INDEX_OVERRIDE_CONFLICT` |
| 元数据可信指数型，只填无法解析的 `index` 且无 `index_code` | **422** | — | — | — | — | `ConfigError`（配置校验） |
| 元数据可信主动基金，参考指数不在注册表 | 200 | false | `unsupported` | null | 原值（仅展示） | `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED` |
| `policy.targets` 的 key 为非注册表名称/代码（如 `"999999"`） | **422** | — | — | — | — | `ConfigError`（既有） |
| 元数据不可信（含 999999 作为基金代码） | 200 | false | `degraded` | null | 若有解析则保留展示 | 按 §2.2；不因指数超界改变主状态 |

- 裁定：**不将「基金条目填了非注册表 `index_code`」升级为 422**。原因是格式合法的单个未知代码不应阻塞其他条目与配置快照展示；它与格式错误/别名冲突（仍 422）区分。但该条必须得到 `unsupported`、`mapping_mode=null`，**不得**得到 `ok`/`tracked_index`/`manual_proxy`，且不得进入任何聚合（与 §2.1 不变量一致）。
- 刷新侧：`needed_codes` 只包含 `mapping_mode` 非 null 的基金映射到的注册表内指数；未知代码不抓取中证/蛋卷指数数据。`funds` 元数据里若保留了手动配置的非注册表 `index_code`，读取侧仍按本节拒绝。

## 4. 刷新失败保留旧缓存（修订 LONGTERM_SPEC §3、§4.3、§4.4）

### 4.1 通用契约

1. **fetcher 返回契约**：成功返回解析后的有效数据；**只有**上游明确表达「该指数/该基金/该字段不在覆盖范围」且满足 §4.2 的合法信号时才返回 `None`；其余任何失败（网络/超时/非 2xx、HTTP 200 但空 body、HTTP 200 的业务错误码、非 JSON/HTML 限流页/登录页/验证码页、缺必需外层字段或类型不符、字段全非法、值域/一致性校验失败、F10 无有效简称/类型）一律抛 `SourceError`（或子类），不得返回 `None` 或半成品数据。
2. **合法未覆盖 ≠ 失败**：合法未覆盖不计成功、不标 `carried_from`、不沿用旧键（上游有效响应为权威，原值被移除），写入 `not_covered[]`，不进 `errors[]`。失败不计成功、不能写成空/未覆盖，必须走旧缓存保留，写入 `errors[]`。
3. **旧缓存保留粒度**：整分区源（中证估值快照、蛋卷当前、国债）按分区；逐键源（中证 PE 历史、中证 top10、蛋卷 PE/PB 历史、F10 基金、F10 持仓）按 key。旧值必须与失败键同源同口径；无有效旧值时该分区/键留空（`items:[]`、`points:[]`、`current:{}` 或不写该键），不得用其它指数/基金/上一只的值顶替。
4. **`carried_from` 标记**：被沿用的对象上写 `carried_from`。沿用既有标记优先（`old.carried_from or old 的原始时间`），保留最初的成功时间，不因多轮失败改写成最近一次失败时间。
5. **本次成功不携带 `carried_from`**：成功返回的新数据不得残留旧标记。
6. **原子写**：仅在所有分区组装完成后写 `.tmp` + `os.replace`；任何未捕获致命异常不替换旧缓存文件。

### 4.2 各类源的成功/合法未覆盖/失败判据

统一 HTTP 层：非 2xx、超时、连接/DNS/TLS 错误 → `transport`；HTTP 200 且 body 为空或全空白 → `empty_response`；期望 JSON 但解析失败（HTML 截断/非 JSON）→ 若含验证码/频繁/稍后再试/登录/系统繁忙等标记归 `rate_limited`，否则 `invalid_json`。

| 源（`source`） | 成功判据（缺一即失败） | 合法未覆盖（返回 `None`，无 error、无 carry） | 失败信号示例（抛 `SourceError`） | 沿用旧缓存范围与 `carried_from` |
| --- | --- | --- | --- | --- |
| 中证估值快照 `csindex_valuation` | JSON 对象；`code` 为 `"200"` 或 `200`；`data` 为对象；`tradeDate` 可归一为日期；`indexValuations` 为非空数组且至少 1 条含 `indexName` 与至少一个有限正数估值字段（`peg`/`pb`/`dp`）的有效条目 | 无整源未覆盖；成功快照中未列出某指数属于该指数的覆盖缺口（记入 `not_covered[]`，不算失败） | `code` 缺失/非 200；`data` 缺失/null/非对象；`indexValuations` 缺失/null/空数组/全无效；HTML/限流页 | 整个 `csindex.valuation`；`carried_from = old.carried_from or old.as_of` |
| 中证 PE 历史 `csindex_pe_history` | `code` 200；`data` 为数组；非空且至少 1 条 `tradeDate` 有效、`peg` 为有限正数的点 | `code` 200 且 `data == []`（实测 399006/399673/399330） | `code` 非 200；`data` 缺失/null/非数组；非空但零有效点；HTML/限流页 | `csindex.pe_history[code]`；`carried_from = old.carried_from or old.as_of` |
| 中证前十大 `csindex_top10` | `code` 200；`data` 为对象；`weightList` 为**非空**数组；至少 1 条含 6 位 `securityCode` 与有限正数 `weight`（或 `preciseWeight`）；`updateDate` 可归一为日期；`top10Sum` 为有限正数（缺失时按个股合计回退仅限此字段，不改变覆盖判定） | `code` 200、`data` 为对象且 `weightList` 键存在且为 `null` 或 `[]`（实测 399006/399673/399330 的 `weightList:null`） | `code` 非 200；`data` 缺失/null；`weightList` 键缺失；非空但零有效条；`updateDate` 无效；HTML/限流页 | `csindex.top10[code]`；`carried_from = old.carried_from or old.as_of` |
| 蛋卷当前 `danjuan_current` | JSON 对象；`result_code == 0`（整数 0）；`data` 为对象；`items` 为非空数组；至少 1 条能解析出合法 `index_code`（`^(SH\|SZ)\d{6}$`）、有效 `ts` 日期与至少一个有限正数估值字段；`as_of` 非空 | 响应整体有效（`result_code==0`、`items` 非空且至少 1 条可解析、`as_of` 可得）但所需基金对应代码不在 `current` 中 → 这些代码未覆盖（不写键、不 carry、记 `not_covered`） | 非 JSON/HTML 限流页；`result_code != 0` 或缺失（如 `200007 api参数缺少`）；`data` 缺失/null；`items` 缺失/null/空；全无有效条；`as_of` 无法确定 | 整个 `danjuan.current`（仅保留所需代码）；`danjuan.as_of` 用旧值；`danjuan.carried_from = old.carried_from or old.as_of` |
| 蛋卷历史 `danjuan_pe_history` / `danjuan_pb_history` | `result_code == 0`；`data` 为对象；对应键 `index_eva_pe_growths` / `index_eva_pb_growths` 存在且为非空数组；至少 1 条有效日期与有限正数点 | `result_code == 0` 且上述键存在且为 `[]` | `result_code != 0` 或缺失（如 `300001 请重新登录`、`200007`、`999001`、`600001` 等一律是失败，不得当无数据）；`data` 缺失/null；键缺失或为 `null`；非空但零有效点；HTML/限流页 | `danjuan.pe_history[code]` / `pb_history[code]`；`carried_from = old.carried_from or old.as_of` |
| F10 基金基本概况 `eastmoney_f10_jbgk` | 抓取层：HTTP 200 且 HTML 含 F10 基本概况可识别结构（`基金类型` 行或含 `基金基本概况` 的 title）即返回解析对象；refresh 侧采信判据：解析出有效基金简称与非空类型 | 无合法未覆盖（每个有效基金代码都应有基本概况）；无有效简称属于失效/无效代码，归失败 `invalid_metadata` | 空 body；限流/验证码/登录页；缺可识别结构（`invalid_structure`/`rate_limited`）；有效结构但 `name` 无效或 `type` 缺失/空（refresh 记 `invalid_metadata`）；网络错误 | `funds[code]` 仅当旧缓存同时有有效 name 与非空非 unknown type；`carried_from = old.carried_from or old.fetched_at`；坏旧缓存不沿用 |
| F10 季报持仓 `eastmoney_f10_jjcc` | HTTP 200 且为 `var apidata={...content:"..."...}` 结构；任一年含「股票投资明细」块时按表头解析，且通过 `validate_fund_holdings` | 有效 JS 外层结构下，当年与上一年均无「股票投资明细」数据块（content 为空、仅「暂无数据」占位或仅其它明细块）→ 返回 `None`；当年为空继续查上一年；两年均空为合法未覆盖 | 缺 `var apidata`/`content`（限流页/改版）；带块但表头/报告期/单元格/值域/一致性校验失败（`HoldingsParseError`）；当年为空而上一年抓取或解析失败；非 JSON 类限流页 | `fund_holdings[code]` 仅当旧缓存通过 `validate_fund_holdings`；`carried_from = old.carried_from or old.report_date`；坏旧缓存丢弃并在 error 说明 |
| 国债 `treasury` | 每页 JSON 对象 `success is True`（或等价成功标志且 `result` 存在）、`result` 为对象、`pages` 为正整数、`result.data` 为数组；全部分页成功后解析出的有效点（有效日期 + 有限数 `EMM00166466`）非空 | 无合法未覆盖；空数据一律失败 | 任一分页失败即整源失败（不返回残缺序列，不分页部分写入）；`success=false`；`result` 缺失/null；`pages` 缺失/非正整数；`data` 非数组；空 body；零有效点 | 整个 `treasury`；`carried_from = old.carried_from or old.as_of`；无旧值写 `{"as_of":null,"points":[]}` |

补充判据：

- 中证 `top10new` 合法未覆盖必须以 `weightList` 键存在为前提；`{"code":"200","msg":"Success","data":null}`、`{"code":"200","data":{}}`、`{"code":"500",...}` 都是失败，不得当未覆盖。
- 蛋卷当前接口若返回 `result_code==0` 且 `items==[]`，整源失败（该接口常态返回数十条，空列表视为异常）；若响应整体有效（`result_code==0`、`items` 非空且至少 1 条可解析、`as_of` 可得）但所需代码不全，仅缺的代码按未覆盖处理。
- 中证快照/蛋卷当前等「整表」源成功时，逐指数缺失是覆盖缺口；历史/top10 等「逐键」源成功返回空（合法未覆盖）时，该键旧值不保留。
- 解析器不得把「外层结构缺失」与「合法空」混为一谈：`data` 缺失/`null`、键缺失/`null`、空 body 一律失败；只有规范明确列出的空数组/`null weightList` 才是合法未覆盖。
- F10 基金基本概况的 `tracked_index_raw=None` 对非指数基金是合法值，不是失败；有效性只由 `name` 与 `type` 判定。

### 4.3 `errors[]`、`not_covered[]` 与 `carried_from`

- 缓存顶层 `errors` 只记录**失败**，元素：
  `{"source": "<上表 source>", "target": "<指数/基金代码或 ->", "category": "<枚举>", "message": "<可诊断中文原因>", "carried": true|false}`。
  `category` 枚举：`transport`｜`empty_response`｜`invalid_json`｜`rate_limited`｜`business_code`｜`invalid_structure`｜`invalid_value`｜`invalid_metadata`｜`unresolved_index`。
  `message` 必须带可诊断事实：上游业务码与消息（如 `result_code=300001 请重新登录`）、缺失的字段/期望类型、校验失败原因；沿用旧值时追加 `；沿用旧缓存（as_of/report_date/fetched_at <原时间>）`；无旧值可沿用写 `；无旧缓存可沿用`。`carried` 表示该失败项是否实际沿用了旧值。
- 缓存顶层 `not_covered` 记录合法未覆盖：`{"source","target","reason"}`，例如 `{"source":"csindex_pe_history","target":"399006","reason":"code=200 且 data=[]（数据源明确未覆盖）"}`。不进 `errors`，不影响 `ok`。
- `carried_from` 的值：市场数据取原始 `as_of`（日期字符串）；F10 持仓取原 `report_date`；F10 基金元数据取原 `fetched_at`（ISO 时间戳）；若旧对象已有 `carried_from` 则原样保留。位置：`csindex.valuation.carried_from`、`csindex.pe_history[code].carried_from`、`csindex.top10[code].carried_from`、`danjuan.carried_from`（仅当前值/整块蛋卷 as_of 沿用）、`danjuan.pe_history[code].carried_from`、`danjuan.pb_history[code].carried_from`、`funds[code].carried_from`、`fund_holdings[code].carried_from`、`treasury.carried_from`。

### 4.4 刷新状态、摘要与退出码

- `run_refresh` 返回并写入状态文件的对象：
  `{running, started_at, finished_at, ok, partial, cache_written, errors_count, message, cache_mtime}`（锁冲突另有 `busy: true`）。
  - 全量成功（`errors` 为空且缓存已写）：`ok=true, partial=false, cache_written=true, errors_count=0`。
  - 部分失败但缓存已原子写入（失败键沿用旧值或标注缺口）：`ok=false, partial=true, cache_written=true, errors_count=len(errors)`。
  - 致命失败（配置非法/空配置/写缓存失败/异常）：`ok=false, partial=false, cache_written=false`，`message` 以 `刷新失败：…（旧缓存保留）` 形式给出原因。
  - `ok` 不再表示「进程跑完」，而表示「无失败项」；部分失败绝不当成功。
- 摘要 `message` 的成功计数**只计本次成功**，沿用旧缓存、失败、合法未覆盖均不计：
  - `meta_ok` = 本次 F10 成功解析出有效简称与非空类型的基金数 / 配置基金数。
  - `val_ok` = 本次新鲜成功源中至少有一个可用估值字段（PE/PB/股息率）的已纳入所需指数数 / 所需指数数（沿用旧值或未覆盖的不计）。
  - `top10_ok` = 本次新鲜成功取得 top10 的指数数 / 所需指数数。
  - `hold_ok` = 本次成功解析并通过值域校验的基金持仓数 / 配置基金数。
  - 国债：本次新鲜成功写 `国债 {pages} 页`；沿用旧值写 `国债沿用旧缓存（未计成功）`；失败且无旧值写 `国债失败`。
  - 全量成功格式：`已刷新：基金元数据 x/N；估值 x/N；成分权重 x/N；基金重仓 x/N；国债 …`。
  - 部分失败格式：`已刷新（部分源失败，旧缓存已保留或缺口已标注）：基金元数据 x/N；估值 x/N；成分权重 x/N；基金重仓 x/N；国债 …；失败 {len(errors)} 项`。
- CLI `python -m ingest.longterm_refresh`：`ok=true` 退出码 0；部分失败或致命失败退出码 1（stdout 仍打印摘要，errors 写入缓存）。
- `GET /api/longterm/refresh/status` 原样返回上述字段（进程内状态与状态文件合并时补齐 `partial`、`cache_written`、`errors_count`；旧状态文件缺字段按 `false/0` 容错）。`POST /api/longterm/refresh` 的 200 启动响应不变。

### 4.5 读取侧对 `carried_from` 的呈现

- `overview.meta.market_cache` 新增 `carried` 数组，元素 `{"partition","key","carried_from"}`；`partition` 取值：`funds`、`csindex.valuation`、`csindex.pe_history`、`csindex.top10`、`danjuan.current`、`danjuan.pe_history`、`danjuan.pb_history`、`fund_holdings`、`treasury`；整分区沿用（估值快照/蛋卷当前/国债）`key="-"`。无沿用为 `[]`。旧缓存缺该信息时按空处理。
- `meta.market_cache.carried` 非空时，顶层追加 `CACHE_CARRIED`（warn，scope `cache`），message：`部分数据源上次刷新失败，相关读数沿用旧缓存：{partition[:key]（carried_from）…}；其余读数不受影响。`
- 沿用值的 `as_of`/`report_date`/`fetched_at` 保持原始值，不得改成刷新时刻；`meta.market_cache.fetched_at` 仍是本次刷新开始时刻。
- 首次刷新全失败且无旧缓存：缓存分区为空、`carried` 为空，`errors` 有逐项失败原因；页面按既有 `VALUATION_UNAVAILABLE`/`TREASURY_UNAVAILABLE`/`FUND_HOLDINGS_UNAVAILABLE`/`METADATA_MISSING` 等显示「暂无…」，不出现编造值，刷新状态 `ok=false, partial=true, cache_written=true, errors_count>0`。

### 4.6 mock 用例（刷新源头单测/集成测试必须覆盖）

所有用例在临时目录、临时缓存路径、mock `http_get_json`/`http_get_text` 或 mock fetcher 下执行，不联网、不写运行期文件。

| ID | 源 | mock 输入/注入 | 预期 |
| --- | --- | --- | --- |
| R1 | 中证估值快照 | HTTP 200 `{"code":"500","msg":"系统繁忙","data":null}`；旧 `csindex.valuation` 有有效 items（as_of=旧日） | 抛 `business_code`；新缓存 `csindex.valuation` 等于旧 items 且 `carried_from=旧 as_of`；`errors` 含 source/target/category/message、`carried=true`；估值摘要不计本次成功；`not_covered` 无此项 |
| R2 | 中证估值快照 | HTTP 200 空 body；另测 HTML 验证码页/缺 `data` | 分别 `empty_response` / `rate_limited` / `invalid_structure`；保留旧分区并标 `carried_from`；无旧值时 `{"as_of":null,"items":[]}` + `carried=false` |
| R3 | 中证 PE 历史 | `{"code":"200","msg":"Success","data":[]}`（399006），存在旧键 `pe_history["399006"]` | 合法未覆盖：新缓存无该键（不沿用、无 `carried_from`）、`errors` 无、`not_covered` 有该项；摘要不计成功 |
| R4 | 中证 PE 历史 | `{"code":"200","msg":"Success"}`（缺 data）/`data:null`/`data` 非数组；另测 `code:"200"` 但 `data:[{tradeDate:"bad"}]` 或零有效点 | 抛 `invalid_structure`/`invalid_value`；有有效旧键则沿用并标 `carried_from`，无则无键；`errors.carried` 相应为 true/false |
| R5 | 中证 top10 | `{"code":"200","msg":"Success","data":{"indexName":"创业板指","updateDate":null,"top10Sum":null,"weightList":null}}`（399006） | 合法未覆盖（无 error、无键、无 carry）；`{"code":"200","data":null}`、`data:{}`、`weightList` 键缺失、非空全无效 → 失败并沿用旧键 |
| R6 | 蛋卷当前 | `{"result_code":200007,"message":"api参数缺少"}`；另测 `result_code:0,data:{items:[...]}` 全无所需代码 | 前者整源失败：旧 current（仅所需代码）保留、`danjuan.as_of` 旧值、`danjuan.carried_from=旧 as_of`、`errors` 一条且 `carried=true`、摘要不计；后者按代码未覆盖：无 error、无 carry、不写这些键 |
| R7 | 蛋卷当前 | HTTP 200 `{"result_code":300001,"message":"请重新登录"}`；`items:[]`；HTML 限流页 | 均为失败（`business_code`/`invalid_value`/`rate_limited`），不得当未覆盖；旧 current 保留并标 `carried_from`；无旧值 current 为空且不写 `carried_from` |
| R8 | 蛋卷历史 | `{"result_code":300001,"message":"请重新登录"}`（PE 某代码），旧 `pe_history[code]` 有效 | 失败 `business_code`，沿用旧键并 `carried_from=旧 as_of`；当前值仍为本次新鲜；摘要不计该历史；error `carried=true` |
| R9 | 蛋卷历史 | `{"result_code":0,"data":{"index_eva_pe_growths":[]}}`；另测 `{"result_code":0,"data":{}}` | `[]` 为合法未覆盖（无 error、无键、无 carry、记 `not_covered`）；缺键/`null` 为失败并沿用旧键或无键 |
| R10 | F10 基本概况 | HTTP 200 空 body；含「访问过于频繁」的 HTML；缺 `基金类型` 行的 HTML；另测 HTTP 200 有效结构但 `name=None,type="货币型"`（999999） | 前三者失败 `empty_response`/`rate_limited`/`invalid_structure`；第四者 `invalid_metadata`。旧有效元数据（name+type 齐全）沿用并 `carried_from=旧 fetched_at`；无旧值不写 `funds[code]`；摘要 `基金元数据` 不计成功；`errors.carried` 正确 |
| R11 | F10 基本概况 | 旧缓存 entry 只有 type 无 name（坏旧缓存）+ 本次失败 | 不沿用旧缓存；不写 `funds[code]`；error 说明无有效旧缓存 |
| R12 | F10 持仓 | 合法 JS 外层，当年与上一年均无「股票投资明细」块（content 空/仅暂无）；另测缺 `var apidata` 的限流 HTML | 前者合法未覆盖：不写该键、无 error、记 `not_covered`、摘要不计成功；后者失败：成功旧持仓沿用并 `carried_from=旧 report_date`，坏旧持仓丢弃并在 error 说明原因 |
| R13 | F10 持仓 | 有效块但表头缺列/权重 4122829.66/报告期错配（现有 fixture 改坏） | `HoldingsParseError` 失败 `invalid_value`；不写坏数据；有效旧缓存沿用并标 `carried_from`；摘要 `基金重仓` 不计成功 |
| R14 | 国债 | 第一页 `{"success":true,"result":{"pages":2,"data":[...]}}`、第二页 `{"success":false,"message":"系统繁忙","result":null}`；另测首卷 `result:null`/`pages` 缺失/零有效点 | 整源失败（不写残缺序列）；旧 treasury 保留并 `carried_from=旧 as_of`；无旧值写 `{"as_of":null,"points":[]}` 且 `carried=false`；摘要写「国债沿用旧缓存（未计成功）」或「国债失败」 |
| R15 | 混合部分失败 | 中证估值本次新鲜成功；蛋卷当前失败但旧 current 有效；中证 PE 历史某指数失败旧值有效、另一指数合法空；F10 基金/持仓/国债均成功 | 只有失败分区/键出现 `carried_from`；新鲜成功对象不含 `carried_from`；合法空键无 key；errors 仅失败项且数量/摘要「失败 N 项」一致；`ok=false, partial=true, cache_written=true, errors_count=N` |
| R16 | 首次全失败 | 旧缓存文件不存在；所有 fetcher 抛 `SourceError`/返回失败 | 缓存仍原子写入（各分区为空/空数组/空对象、无 carried_from、`errors` 齐全、`not_covered` 齐全）；状态 `ok=false, partial=true, cache_written=true`，摘要各项 0/N 与「失败 N 项」；读取 overview 不 5xx，对应字段 null + 既有缺口 warnings |
| R17 | 全量成功 | 所有源返回有效数据 | `errors=[]`、`not_covered` 仅合法空源、所有对象无 `carried_from`、`ok=true, partial=false, cache_written=true, errors_count=0`，摘要各计数为本次真实成功数 |
| R18 | 读取侧 `carried_from` | 缓存含 `csindex.valuation.carried_from` 与 `fund_holdings["510300"].carried_from` | `meta.market_cache.carried` 精确列出两项（分区、key、原始时间）；顶层有 `CACHE_CARRIED`（warn）；沿用值 as_of/report_date 为原始日期 |

## 5. `version:null` 的裁定

- `version` 键**缺省**：允许（向后兼容早期只写 `funds` 的配置），归一化输出 `version: 1`。
- `version` 键**出现**：值必须是 JSON 整数 `1`（Python 中 `type(v) is int and v == 1`，先排除 bool）。`null`、`true`、`false`、`1.0`、`"1"`、`0`、`2` 及其它任何值 → HTTP 422，`detail` 以 `config/funds.json 校验失败：version 若出现必须为整数 1…` 开头。
- 不需要为「可选」辩护：`version:null` 是显式写了非法值，不是缺省；放行会让「未声明」与「显式 null」不可区分且与 422 校验口径不一致。规格、实现、测试三处统一为本裁定。

## 6. 验收用例清单与文档分工

### 6.1 验收用例（除注明外均针对临时配置/临时缓存副本，不写运行期数据）

**A. 配置与 `policy`**

| ID | 用例 | 预期 |
| --- | --- | --- |
| A1 | 配置无 `version` 键 | 校验通过，归一化 `version=1` |
| A2 | `version: null` | 422，detail 含 `version` 与非法原因 |
| A3 | `version: true` / `1.0` / `"1"` / `0` / `2` | 均 422 |
| A4 | `version: 1` | 通过 |
| A5 | 不写 `policy` | `judgment.thresholds` 五项 `value` 为 30/70/50/50/80、`source="default"`；`config.policy` 五个新键为 null；`configured=false` |
| A6 | `policy` 仅设 `valuation_low_pct: 25` | `low={25,policy}`、`high={70,default}`；`configured=true`；`config.policy.valuation_low_pct=25.0`，其余 null |
| A7 | `valuation_low_pct: 0`、`valuation_high_pct: 100` | 合法；pct=0 判偏低、pct=100 判偏高 |
| A8 | `valuation_low_pct: 80`（high 默认 70）；`low=70,high=70`；`low>high` | 422 |
| A9 | 任一阈值填 `-1`、`0`（对重复/Top1/Top3）、`101`、`"30"`、`true` 等非数/越界值；另测显式 `null` | 非数/越界值 422；`null` 视为未配置按默认（`source="default"`）；`top3_review_pct:100` 合法 |
| A10 | `policy` 含未知键 `foo` | 忽略，不报错（既有规则） |
| A11 | 仅设 `top1_review_pct: 40` | `configured=true`；仅该项 `source="policy"`，其余默认 |
| A12 | 空配置响应 | `config.policy` 五新键为 null；`judgment=null` |

**B. 估值档位**

| ID | 输入（PE 档位/PB 档位或缺失） | 预期综合 `tier` / `score` / `basis` / `missing` |
| --- | --- | --- |
| B1 | 偏低 + 偏低 | `low` / -2 / ["pe","pb"] / [] |
| B2 | 偏低 + 中性 | `low` / -1 / ["pe","pb"] / [] |
| B3 | 偏低 + 偏高 | `neutral` / 0 / ["pe","pb"] / []，message 注明方向分歧 |
| B4 | 中性 + 中性 | `neutral` / 0 |
| B5 | 中性 + 偏高 | `high` / +1 |
| B6 | 偏高 + 偏高 | `high` / +2 |
| B7 | 仅 PE 偏低，PB 值缺失 | `low` / -1 / ["pe"] / ["pb"]；`pb.reason="value_missing"`、`pb.tier="insufficient"` |
| B8 | 仅 PE 中性，PB 有当前值但分位为 null | `neutral` / 0 / ["pe"] / ["pb"]；`pb.reason="percentile_missing"`、`pb.available=false` |
| B9 | PE/PB 均无分位（含指数 `valuation.status=unavailable`） | `insufficient` / null / [] / ["pe","pb"]；不得出现 score=0 或中性 |
| B10 | 默认阈值边界：PE pct=30.0 / 70.0 / 30.1 / 69.9 | 单指标依次 `low` / `high` / `neutral` / `neutral` |
| B11 | policy `low=20,high=80`，pct=25 与 75 | 单指标 `neutral`/`neutral`，阈值 `source="policy"`；综合按新档位计算 |
| B12 | 元数据不可信/未知指数的基金未纳入 | `judgment.valuation` 不出现该指数 |
| B13 | 多指数 | 每指数一条，顺序同 `exposure.by_index`；message 含依据、方法、阈值来源与固定免责短语；禁用词扫描 0 命中 |

**C. 重叠/集中度结论**

| ID | 场景 | 预期 |
| --- | --- | --- |
| C1 | 两只基金同跟踪 000300，合计 55%；另有其它指数使 top1=55、top3=90、max_duplicate=55 | `status="elevated"`；triggers 含 `duplicate_index`(000300,55≥50)、`top1`(55≥50)、`top3`(90≥80)，顺序 duplicate→top1→top3；`max_duplicate_index_pct=55` |
| C2 | 两个指数各由 2 只基金持有、各 25%（duplicate_exposure_pct=50），另有 1 个指数 20% 与 3 个指数各 10%（合计 100%）；top1=25、top3=70 | 合计重复 50 仅展示；无单指数 ≥50、Top1<50、Top3<80 → `normal`，triggers=[]（证明不按合计值触发） |
| C3 | 边界：max_duplicate=50.0、top1=50.0、top3=80.0 | 三项均触发（含等号），`elevated` |
| C4 | policy `duplicate=60, top1=40, top3=90`，实际 max_dup=55/top1=55/top3=85 | 仅 top1 触发，其 `threshold_source="policy"`；其余阈值 `source` 正确 |
| C5 | 配置含 1 只元数据不可信基金 40% + 正常基金 60%（指数暴露 60%） | 不可信基金不在 `by_index`/`duplicates`；结论基于已解析暴露（coverage=60、`partial_coverage=true`、`duplicate_exposure_pct`/`top3` 等按已解析部分计算），顶层 `JUDGMENT_COVERAGE_PARTIAL`（warn），message 写明覆盖 60% 不代表整体组合 |
| C6 | 全部基金不可信/未支持 → resolved=0 | `status="unevaluated"`、`status_label="未评估"`、`reason="no_resolved_exposure"`、metrics 数值 null、无 `JUDGMENT_COVERAGE_PARTIAL`（partial_coverage=false） |
| C7 | 正常配置与 `exposure.concentration` 对照 | `index_hhi`、`effective_n`、`top1_index_pct`、`top3_index_pct`、`coverage_pct` 与 exposure 一致；不把未识别权重计入分母 |
| C8 | message/status_label 扫描 | 无禁用词；未评估/正常/偏高文案符合 §1.4 |

**D. 增减仓复核**

| ID | 场景 | 预期 |
| --- | --- | --- |
| D1 | 目标存在、T_dev=5；D=+10、V=偏高、C=正常 | `decrease_review`/触发降低敞口复核；matched=["overweight_and_high_valuation"] |
| D2 | D=+10、V=偏高、C=偏高 | `decrease_review`；matched 含 R1 与 R2（顺序 R1,R2） |
| D3 | D=+10、V=中性、C=偏高 | `decrease_review`；matched=["overweight_and_elevated_concentration"] |
| D4 | D=+10、V=偏低、C=正常；以及 D=+10、V=中性、C=正常 | `none`/无规则触发；matched=[] |
| D5 | D=+5（等于阈值）、V=偏高、C=正常 | `decrease_review`（含等号） |
| D6 | D=−10、V=偏低、C=正常 | `increase_review`/触发增加敞口复核；matched=["underweight_low_valuation_normal_concentration"] |
| D7 | D=−10、V=偏低、C=偏高 | `none`（集中度偏高阻断 R3） |
| D8 | D=−10、V=中性或偏高、C=正常/偏高 | `none` |
| D9 | D=−5（等于阈值）、V=偏低、C=正常 | `increase_review` |
| D10 | −5<D<+5，任意可得 V/C | `none` |
| D11 | 无 `policy` 或 `targets` 为空 | 每个持有指数 `not_configured_target`/未配置目标；summary 对应计数=total |
| D12 | 有 targets 但未覆盖某持有指数 | 该指数 `not_configured_target`；其余指数照常判定；既有 `POLICY_PARTIAL_TARGETS` 仍输出 |
| D13 | 目标存在、`deviation_pp` 未配置 | `insufficient_data`，missing 含 `deviation_pp`；`deviation_threshold_pp=null`；不输出方向 |
| D14 | 目标存在、T_dev 存在、V=insufficient（PE、PB 均无分位），C=正常；另测仅单指标可分类 | 前者 `insufficient_data`，missing 含 `valuation`；后者综合档位取可得指标档位，不属于缺失 |
| D15 | 目标存在、C=unevaluated（resolved=0） | `insufficient_data`，missing 含 `concentration`（以及其他同时缺失项） |
| D16 | 同时缺 T_dev、V、C | missing 顺序 `["deviation_pp","valuation","concentration"]`（按此顺序列出全部缺失） |
| D17 | targets 含未持有指数 | 不为其生成 item；summary.total=持有指数数 |
| D18 | 任一 item 的 message/status_label/thresholds | 文案包含实际、目标、偏离、V、C、阈值与来源、命中规则；状态标签严格为五种中文；禁用词 0 命中；`thresholds.deviation_pp.source="policy"` |
| D19 | summary | total/increase_review/decrease_review/none/not_configured_target/insufficient_data 各键齐全且之和=total |

**E. 元数据可信**

| ID | 场景 | 预期 |
| --- | --- | --- |
| E1 | 缓存无该代码、无本地池、无配置覆盖 | `name=code`、`type="unknown"`、`supported=false`、`status="degraded"`、`mapping_mode=null`、warnings 含 `METADATA_MISSING` |
| E2 | 缓存无该代码，但本地 `etf_basic` 有（如 510300 示例） | 展示名/指数可回退；`supported=false`、`status="degraded"`、`mapping_mode=null`；`METADATA_MISSING` + `METADATA_FALLBACK_LOCAL`（info，文案仅展示）；不在任何聚合 |
| E3 | 缓存 `999999` entry `{"type":"货币型"}` 无 name | `type="unknown"`、`supported=false`、`status="degraded"`、`mapping_mode=null`、`METADATA_MISSING`；无 `FUND_TYPE_UNSUPPORTED`；不在任何聚合 |
| E4 | 缓存有有效 name 但缺 type（或 type="unknown"） | 同 E1 不可信（`METADATA_MISSING`） |
| E5 | 缓存有效 name+type，但配置给了 `name` 覆盖 | 展示名取配置；可信判定仍按缓存 name/type，不被配置赐信 |
| E6 | 不可信 + 配置 `index:"沪深300"` 或 `index_code:"000300"` | 仍 `supported=false`/`degraded`/`mapping_mode=null`；`index/index_code` 保留展示；另有 `INDEX_OVERRIDE_IGNORED`；不进入聚合 |
| E7 | 可信指数型 510300、场外 110020、LOF 163407 等（示例配置 7 只） | 全部 `ok`/`supported=true`/`tracked_index`，既有暴露/估值/风险/资金面/纪律数值与旧正常缓存一致（回归） |
| E8 | 可信货币基金 000198 | `unsupported` + `FUND_TYPE_UNSUPPORTED`；无 `METADATA_MISSING` |
| E9 | 可信主动基金 110022 + 配置参考指数 | `ok`/manual_proxy + `REFERENCE_INDEX_PROXY`；无参考指数则 `unsupported` + `FUND_TYPE_UNSUPPORTED` |
| E10 | 不可信基金 + 其余正常基金混配 | 仅该基金被排除：`resolved_weight_pct` 不含它、`unresolved_weight_pct` 含它；`valuation`/`risk.indices`/`portfolio_proxy`/`overlap` 两口径/`flows.configured_funds`/`flows.etf_proxy.indices`/`discipline`/`judgment` 均无其踪迹 |
| E11 | 不可信基金在缓存里恰有有效持仓 | 不进入 `overlap.stock_level.fund_top10`（不纳入任何聚合） |

**F. 未知/未支持指数**

| ID | 场景 | 预期 |
| --- | --- | --- |
| F1 | 可信指数型 510300 配置 `index_code:"999999"` | HTTP 200；`supported=false`、`status="unsupported"`、`mapping_mode=null`、`index_code="999999"`（仅展示）、warnings 含 `INDEX_UNSUPPORTED`；不在任何聚合；权重入 unresolved |
| F2 | 同上且同时给 `index:"沪深300"` + `index_code:"999999"` | HTTP 422，detail 含 `INDEX_OVERRIDE_CONFLICT` |
| F3 | 可信指数型给无法解析的 `index` 且无 `index_code` | HTTP 422 |
| F4 | 可信主动基金 110022 给 `index_code:"999999"` | HTTP 200；`supported=false`、`unsupported`、null；warnings 含 `FUND_TYPE_UNSUPPORTED` 与 `INDEX_UNSUPPORTED`；不出现旧 `PROXY_INDEX_UNSUPPORTED` |
| F5 | `policy.targets:{"999999":10}` | HTTP 422 |
| F6 | 元数据可信的主动基金参考指数 `"中证500"` 或 `"000905"` | `manual_proxy`/`ok`，纳入 |
| F7 | 指数型 F10 跟踪标的文本无法归一 | `supported=false`、`degraded`、null、`index_code=null`、`INDEX_UNRESOLVED`；不进聚合 |
| F8 | 任意未知/不支持条目混配 | 从 exposure.by_index、duplicates、concentration、valuation、risk.indices、portfolio_proxy、overlap.index_top10/fund_top10、flows.configured_funds、flows.etf_proxy.indices/by_index、discipline、judgment 全部消失；`resolved_weight_pct` 不计其权重 |
| F9 | 刷新配置含 999999 | `needed_codes` 不含 999999；不发起该指数的中证/蛋卷请求；F10 无有效简称则记 `errors`、摘要元数据不计成功 |

**G. 刷新**：执行 §4.6 R1–R18，并断言 `errors[].category/message/carried`、`not_covered[]`、`carried_from` 位置与原始时间、摘要各计数、`ok/partial/cache_written/errors_count`、CLI 退出码、状态接口字段、读取侧 `CACHE_CARRIED` 与 `meta.market_cache.carried`。

**H. 回归与规范**

| ID | 用例 | 预期 |
| --- | --- | --- |
| H1 | 既有正常缓存/示例配置 | 暴露、风险、资金面（含 etf_proxy）、既有 `discipline` 输出不变（判断层为纯新增；`config.policy` 只增键） |
| H2 | 既有测试全套 | 按本规格更新的预期后全部通过；`compileall` 通过；临时端口 smoke 通过；不触碰运行期 8770 与 `data/dashboard.db` |
| H3 | 禁用词 | `judgment` 全部字符串及页面渲染文本去固定短语后禁用词 0 命中 |
| H4 | 前端（frontend-dev 负责执行） | 估值档位/集中度结论/增减仓复核三区正常、缺失、无 policy、边界、覆盖不全、错误/loading 态齐全；阈值来源可见；无中文注释；1440/820/390 深浅色无溢出；glossary 同步；console 0 错 |
| H5 | 文档 | 后端/前端/运维按 §6.2 同步；示例与当前实现一致；历史验证报告不改 |

### 6.2 文档分工

| 角色 | 负责改动 | 必须同步的内容 |
| --- | --- | --- |
| analyst | `docs/REVIEW_FIX_SPEC.md`（本文件） | 口径裁定、字段/状态/阈值/验收用例；不改产品代码 |
| backend-dev | `server/longterm.py`、`ingest/longterm_sources.py`、`ingest/longterm_refresh.py`、相关测试；`docs/LONGTERM_SPEC.md`、`docs/API_CONTRACT.md`、`docs/ALGORITHM.md`、`docs/DATA_SOURCE.md` | §1–§5 全部实现与后端文档：LONGTERM_SPEC 按 §6.3 修订；API_CONTRACT 增补 `judgment`、`config.policy`、刷新状态字段、`meta.market_cache.carried`、warnings/状态枚举、422 矩阵；ALGORITHM 增收估值档位/集中度结论/复核规则公式与真值表；DATA_SOURCE 改 fetcher 成功/未覆盖/失败判据与 carried_from/errors/not_covered |
| frontend-dev | `web/`（longterm.html/js/css、index.html、glossary.html 等） | 展示 `judgment` 三块与阈值来源、缺失/未评估/未配置/数据不足空态；渲染刷新 `partial` 状态与 `CACHE_CARRIED`；前端文案禁用词自检；不出现中文注释；静态资源版本串按 t5 统一 0.3.1 |
| devops-docs | `README.md`、`CHANGELOG.md`、`deploy/`、根 compose 等（按 t6） | 文档现状与实现一致；记录 0.3.1 的口径变更/新增字段/刷新状态语义；不改本文件与后端四份文档 |
| verifier | `docs/REVIEW_FIX_VERIFICATION.md`、`.playwright/review-fix/` | 按 §6.1 A–H 与 §4.6 R1–R18 独立复验，逐项 PASS/FAIL 与证据；不修改产品代码与历史报告 |

### 6.3 `docs/LONGTERM_SPEC.md` 修订清单（供 backend-dev 执行）

1. §1.2：schema 与字段表加入 5 个 `policy` 字段、默认值/范围/`null` 语义/`low<high`/`configured` 新语义；`version` 行改为「缺省允许；出现必须为整数 1，`null` 及其它值 422」；§4.5 错误表同步。
2. §1.3：删除「类型未知仍按解析指数参与/still supported」等旧表述；按本文件 §2 重写可信度、`supported` 语义、`mapping_mode`、warnings 与不变量；按 §3 重写未知/不支持指数表；修正旧 `PROXY_INDEX_UNSUPPORTED` 为 `INDEX_UNSUPPORTED`（并注明废弃）；删除「降级时仍可用本地名称与指数解析并参与」的表述，改为仅展示。
3. §2.2(C)(D)：补「只对 `mapping_mode` 非 null 的基金计入」；保留既有 `exposure.concentration` 口径，新增 `judgment.concentration` 的重复触发按单指数、Top1/Top3 阈值、`partial_coverage`/`JUDGMENT_COVERAGE_PARTIAL`；写清未分类残差与未识别权重不计入 `by_index`/分母。
4. §2.3：新增「估值档位」小节（单指标边界、综合打分规则、缺失不按 0、字段、阈值来源、文案）。
5. §2.6 后新增「判断支持：增减仓复核规则」小节（三规则、五状态、真值表、缺失优先级、summary、文案模板、禁用词含「加仓/减仓/买入/卖出/推荐」等；保留既有 `discipline` 两类规则不变）。
6. §3.1–§3.9 与 §3.11：按本文件 §4.2 重写每源成功/合法未覆盖/失败判据（特别修正 §3.6「HTML 结构变化字段置 null 不抛异常」→ 结构不符抛 `SourceError`；§3.2/§3.5 的 `data=[]`/`weightList:null` 才是合法未覆盖；§3.3/§3.4 业务码非 0 是失败）；§3.11 刷新约定补「失败不得当未覆盖/成功、合法未覆盖不进 errors、carried_from 保留最初时间、摘要只计本次、部分失败不再 ok=true」。
7. §4.1：warning code 增 `INDEX_UNSUPPORTED`、`INDEX_OVERRIDE_IGNORED`、`JUDGMENT_COVERAGE_PARTIAL`、`CACHE_CARRIED`，删除 `PROXY_INDEX_UNSUPPORTED`；更新 `METADATA_MISSING`/`METADATA_FALLBACK_LOCAL`/`FUND_TYPE_UNSUPPORTED` 含义；状态枚举补 `low|neutral|high|insufficient`（档位）、`normal|elevated|unevaluated`（集中度）、`increase_review|decrease_review|none|not_configured_target|insufficient_data`（复核）；其余模块状态枚举不变。
8. §4.2：响应示例加 `config.policy` 五新键、`judgment`（§1.6 结构）、`meta.market_cache.carried`；空配置示例加 `judgment:null` 与 policy 新键；warning 示例补 `CACHE_CARRIED`/`JUDGMENT_COVERAGE_PARTIAL`；示例中的 `funds[]` 状态与新不变量一致。
9. §4.3：刷新状态返回字段与 `ok/partial/cache_written/errors_count` 语义、CLI 退出码、摘要格式按 §4.4；补「部分失败 ok=false、缓存已写、旧值保留/缺口标注」。
10. §4.4：缓存 schema 加 `errors[]` 新字段（category/carried）、`not_covered[]` 与各 `carried_from` 位置；示例中把 `data.weightList 为空（数据源未覆盖）` 从 `errors` 移到 `not_covered`；写明旧缓存缺 `not_covered`/`carried_from` 的兼容读取。
11. §4.5：错误/降级矩阵更新 version:null、policy 阈值非法、不可信元数据（含 999999/本地回退/手动配置）、未知指数（200 unsupported 与 422 冲突）、刷新部分失败各行为。
12. §5.3/§5.6：前端状态矩阵加入档位/集中度/复核状态与 `partial` 刷新状态；文档与入口清单同步；README/CHANGELOG/deploy 由 devops 处理，本文件不改历史 `docs/VERIFICATION_LONGTERM.md`。

### 6.4 明确不做

- 不新增外部数据源、不预测收益、不输出买卖指令、不做个人账户收益或成本计算。
- 不改变风险/资金面/既有 `discipline` 的公式与字段；不重算历史分位口径。
- 不为判断阈值新增「无阈值即全量触发」或自动推荐替代标的。
- 不修改生产/运行期数据库与用户运行中的 8770 进程；不执行 git 提交。
