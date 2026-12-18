# 全量 code review 修复独立复验报告（t7）

- 复验角色：verifier（独立复验与回归，只读产品代码；仅写本报告与 `.playwright/review-fix/t7/` 测试产物）。
- 复验时间：2026-12-16（Asia/Shanghai）。
- 结论：**PASS（全部阻断项关闭，可放行）**；独立后端 212/212、独立 UI 41/41、文档/部署静态 23/23、t9 重跑 184/184、t8 回归 39/39、t10 补充回归 36/36、前端既有回归 75/75、`test_longterm.py` 29 组、`verify_deploy_ops.py` 63/63、只读 API smoke 全 200；console/pageerror 全 0。
- 非阻断低级别文案备注 1 条（不影响功能、安全与 0.3.1 记录，见 §7 与 `docs-verify.json`）。
- 未修改任何产品代码（`web/`、`server/`、`ingest/`、`quant/`、`scripts/`、`deploy/`、`config/`、`data/`），未执行 git 提交，未写数据库/运行期配置/缓存，未启动或测试 8770；历史复验文档 `docs/REVIEW_FIX_HEADER_SYNC.md` 结论保留为 FAIL，未改写。

## 1. 复验对象、只读约束与证据索引

最终独立复验时源码快照（SHA-256 前 16 位；`hashes-before.json` 与 `hashes-after.json` 全部一致）：

| 文件/数据 | SHA-256 前 16 位 | 说明 |
| --- | --- | --- |
| `web/app.js` | `d568bf6ff598d0f6` | 含 t8/t10 头部状态与启动跨边界修复；t7 未改 |
| `web/longterm.js` / `web/theme.js` / `web/longterm.html` / `web/longterm.css` / `web/glossary.html` | 见 `hashes-before.json` | t5 前端判断支持、主题去重、说明页；只读执行 |
| `server/longterm.py` | `717ba7c32d48bb4b` | 判断/元数据/未知指数/刷新读取侧 |
| `server/app.py` | `029dfb00f41e3ae9` | t4 注册表统一、嵌套 build docstring、缓存/meta |
| `ingest/longterm_refresh.py` / `ingest/longterm_sources.py` / `ingest/indices.py` | `ce450376f6f8828a` / `fb004903ee739591` / `4c65527a42c7fe7f` | 刷新保留、fetcher 契约、canonical 注册表 |
| `README.md` / `CHANGELOG.md` | `3dc213bb0c117aea` / `20603c5f8fb9f0d7` | 文档/部署说明 |
| `data/dashboard.db` | `002a15eaa9cb5fa9` | 复验前后哈希一致，未写入 |
| `config/funds.json` | `296d7d5e06d84fd8` | 用户运行期配置，复验前后一致，未改写 |
| `deploy/.env` | `f6a6d7273eb7fd5b` | 用户部署密钥文件，复验前后一致，未改写、未输出内容 |

主要产物（均位于 `.playwright/review-fix/t7/`，除非另注）：

- `backend_verify.py` → `backend-verify.json` / `backend-verify.log`：独立后端 212 项断言。
- `ui_verify.js` → `ui-verify.json` / `ui-verify.log`、`api-longterm-overview.json`、`api-meta.json`、`shots/` 9 张截图。
- `docs_verify.py` → `docs-verify.json` / `docs-verify.log`：文档/部署静态核对。
- `test-longterm.log`、`syntax-compile.log`、`verify-deploy-ops.log`、`smoke-api.log`、`frontend-tests-rerun.log`、`t9-rerun.log`、`t9-report.json`、`t9-contract.json`、`t8-rerun.log`、`t10-rerun.log`、`t10-report.json`、`hashes-before.json` / `hashes-after.json`。
- 原始历史报告（保留）：`docs/REVIEW_FIX_HEADER_SYNC.md`（t9 历史 FAIL 说明）、`docs/REVIEW_FIX_SPEC.md`（口径裁定）。t9 报告由 t10 修复后的重跑刷新为 PASS；t7 再次独立重跑并另存 `t7/t9-report.json` 与 `t7/t9-contract.json`，未改 `REVIEW_FIX_HEADER_SYNC.md` 与历史 `docs/VERIFICATION_LONGTERM.md`。

### 1.1 实际执行的独立/回归命令

| 命令 | 结果 | 退出码 | 证据 |
| --- | --- | --- | --- |
| 内存逐文件 `compile()` 产品 `.py`（20 文件，不落 `.pyc`） | 20 文件 0 失败 | 0 | `syntax-compile.log` |
| `python scripts/test_longterm.py` | 全部通过 **29 组**（日志含 2 条 SKIP：运行期 `etf_share` 快照日与规格样例不一致按只读跳过；1 条 NOTE：已有用户配置未读写） | 0 | `test-longterm.log` |
| `python -X utf8 scripts/verify_deploy_ops.py` | **63 通过 / 0 失败 / 0 跳过** | 0 | `verify-deploy-ops.log` |
| `python -X utf8 .playwright/review-fix/t7/backend_verify.py` | **212/212** | 0 | `backend-verify.json` |
| `python -X utf8 .playwright/review-fix/t7/docs_verify.py` | **23/23**，1 条低级别非阻断备注 | 0 | `docs-verify.json` |
| `node .playwright/review-fix/t9/header-sync.verify.js` | **PASS 184/184**，console error groups=0（原 4 个 BOOT-RACE 失败断言全部转 PASS） | 0 | `t9-rerun.log`、`t9-report.json` |
| `python .playwright/review-fix/t9/server_boundaries.py` + `node .playwright/review-fix/t9/contract-check.js` | 前后端边界口径 18/18 一致 | 0 | `t9-contract.log`、`t9-contract.json` |
| `node .playwright/review-fix/t8/session-boundary.test.js` | **39/39** | 0 | `t8-rerun.log` |
| `node .playwright/review-fix/t10/boot-race.test.js` | **36/36** | 0 | `t10-rerun.log`、`t10-report.json` |
| `node .playwright/review-fix/frontend/run-tests.js` | **75/75** | 0 | `frontend-tests-rerun.log` |
| `node .playwright/review-fix/t7/ui_verify.js` | **41/41**，consoleGroups=0 | 0 | `ui-verify.json`、`shots/` |
| `python -X utf8 scripts/smoke_api.py --base http://127.0.0.1:19078`（自启临时只读 uvicorn） | 既有 10 业务接口 + `longterm` overview/status 全 200 | 0 | `smoke-api.log` |

只读核对：`hashes-before.json` 与 `hashes-after.json` 中 18 项（含 `data/dashboard.db`、`config/funds.json`、`deploy/.env`、全部修改的 web/backend/docs 文件）`ALL_SAME=True`；临时端口进程均已停止（`smoke-server` 19078、UI 真实服务端、前置 t9/t10 测试均只绑随机临时端口），未监听 8770。

## 2. 规格高项：元数据可信、未知指数与纳入不变量（PASS）

独立断言（`backend_verify.py` §2、§4，共覆盖 E1–E11/F1–F9 关键分支与 API 200/422；全部通过）：

- **元数据不可信一律不纳入**：
  - 缓存缺失、无本地池/配置 → `type="unknown"`、`status="degraded"`、`supported=false`、`mapping_mode=null`、`METADATA_MISSING`。
  - 缓存缺失但本地 `etf_basic` 有名称/指数 → 仅展示（`name_source` 回退、`index_code=000300` 可用于解释），但 `degraded`/`mapping_mode=null`、`METADATA_MISSING` + `METADATA_FALLBACK_LOCAL`（info，文案「仅用于展示，不参与聚合」），无 `FUND_TYPE_UNSUPPORTED`/`INDEX_UNRESOLVED`/`REFERENCE_INDEX_PROXY`；`exposure.resolved_weight_pct=0, unresolved=100, by_index=[]`。
  - 缓存 999999 只有 `{"type":"货币型"}` 无有效简称 → `type="unknown"`、degraded/null、`METADATA_MISSING`，**不是** `unsupported`/`FUND_TYPE_UNSUPPORTED`；不进入 exposure 与 `judgment.valuation`。
  - name 为代码本身/空白、type 缺失/`unknown`、仅配置 `name` → 均不可信，`mapping_mode=null`；有效 F10 name+type 时配置 `name` 只改变展示名。
  - 不可信 + 配置 `index:"沪深300"` 或 `index_code:"000300"` → 仍 degraded/null、保留仅展示 `index_code`、`INDEX_OVERRIDE_IGNORED`；不进 exposure。
- **合法场外/联接/LOF 正常**：可信 `指数型-股票` 的 `510300`（场内 ETF）/`110020`（ETF 联接）/`163407`（LOF）均 `status=ok/supported=true/mapping_mode=tracked_index/index_code=000300`，联接与 LOF 带 `INDEX_FUND_PROXY_CALIBER`，合并暴露 000300=100%（3 只）正常纳入。`000198` 货币基金（有真实简称/类型）仍 `unsupported + FUND_TYPE_UNSUPPORTED`、无 `METADATA_MISSING`；主动 `110022` 无参考指数 → unsupported，配置 `index:"中证500"` 或 `index_code:"000905"` → `ok/manual_proxy` 纳入 + `REFERENCE_INDEX_PROXY`。
- **未知/未支持指数**：
  - 可信指数型 `510300` + `index_code:"999999"` → 逐基金 HTTP 200、`status="unsupported"`、`supported=false`、`mapping_mode=null`、`index_code="999999"` 仅展示、`INDEX_UNSUPPORTED`；不进 exposure/valuation。
  - 可信主动基金 `110022` + `index_code:"999999"` → HTTP 200 `unsupported`/null、`FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`，无旧 `PROXY_INDEX_UNSUPPORTED`，不进聚合。
  - 可信指数型给无法解析的跟踪原文（无代码）→ `degraded`/null/`INDEX_UNRESOLVED`、不进聚合。
  - HTTP 422：`index:"沪深300"` + `index_code:"999999"`（`INDEX_OVERRIDE_CONFLICT`）、只填无法解析的 `index`、`policy.targets` 未知 key `999999`。
- **混合配置全聚合排除**（真实 API 集成，临时 config/cache + 只读本地库）：
  - 60% 正常 000300（2 只基金）+ 40% 不可信 999999：`exposure.resolved_weight_pct=60, unresolved=40`，`by_index` 仅 000300=60（2 只，`fund_codes` 仅纳入基金）；`judgment.concentration` `partial_coverage=true`、`coverage_pct=60`、状态 elevated（单指数重复 60≥50、Top1 60≥50；Top3 60<80 不触发），`JUDGMENT_COVERAGE_PARTIAL` 为 warn/scope `judgment:concentration` 且 message 写明覆盖 60.0% 不代表整体；`rebalance_review` 该指数 `insufficient_data`（含 `valuation` 缺失）。
  - 对 API 的 `exposure/valuation/risk/flows/discipline/judgment/overlap` 序列化扫描 999999 **0 命中**（不可信基金即使缓存有有效持仓也不进 `overlap.stock_level.fund_top10`；仅在 `funds[]` 展示及 unresolved 残差 40 体现）。
  - 全不可信配置：API 200、`judgment.concentration` `unevaluated/未评估`、`reason=no_resolved_exposure`、metrics 数值 null、triggers=[]、`partial_coverage=false`、无 `JUDGMENT_COVERAGE_PARTIAL`、`resolved=0`、`judgment.valuation=[]`。
- 代码审查确认统一纳入条件 `INCLUDED_MAPPING_MODES=("tracked_index","manual_proxy")` 被 `_held_indices`、`_build_exposure`（含 fund_hhi）、`_build_overlap`、`_build_flows`、`_build_etf_proxy` 引用；`server/app.py`、`watchlist`、`build_db`、`longterm` 均引用 canonical 注册表。

## 3. 刷新缓存保留与 fetcher 契约（PASS）

独立验证（`backend_verify.py` §5、§6；实际 fetcher + mock 装配，不联网、不写运行期路径）：

### 3.1 真实 fetcher 对 HTTP 200 异常载荷的分类（§5）

- HTTP 200 空/全空白 body（patch `_http_get` 返回空白）→ `empty_response`（估值快照/蛋卷当前/文本层）。
- HTTP 200 限流/验证码页 HTML → `rate_limited`。
- HTTP 200 `{"code":"500","msg":"系统繁忙","data":null}` → 估值快照 `business_code`。
- HTTP 200 `data:null`/`{}`、PE 历史 `data` 缺失/非数组、top10 `weightList` 键缺失/data 缺失 → `invalid_structure`；蛋卷当前 `result_code:300001` / 历史 `result_code` 非整数 0 → `business_code`；蛋卷当前 `items:[]` → `invalid_value`（整源失败，不当空）。
- 合法未覆盖返回 `None`：中证 PE 历史 `code:200,data:[]`（399006/399330）、中证 top10 `weightList` 键存在为 null/[]、蛋卷历史对应键为 `[]`；均不进 errors、不沿用旧键。

### 3.2 场景 A：旧缓存有效 + 本次部分失败/合法未覆盖（§6 A）

- 旧缓存含 `510300→000300`、`159915→399006` 全部旧值；本次模拟：估值快照新鲜（12.72/1.27/1.9）、中证 PE 历史 000300 失败（invalid_structure）、399006 合法空；top10 000300 新鲜、399006 合法空；蛋卷当前失败（business_code 300001 请重新登录）；蛋卷 PE 历史 000300 新鲜、399006 合法空；蛋卷 PB 历史 000300 失败（business_code 600001）、399006 合法空；F10 持仓 510300 失败（invalid_structure）、159915 新鲜；F10 元数据 2 只新鲜；国债 19 页新鲜。
- 状态：`ok=false, partial=true, cache_written=true, errors_count=4`；摘要逐字为 `已刷新（部分源失败，旧缓存已保留或缺口已标注）：基金元数据 2/2；估值 1/2；成分权重 1/2；基金重仓 1/2；国债 2 页；失败 4 项`（成功计数只计本次）。
- `errors[]`：4 条均为失败且 `carried=true`：
  - `csindex_pe_history/000300` invalid_structure；
  - `danjuan_current/-` business_code（message 含 `result_code=300001`）；
  - `danjuan_pb_history/000300` business_code；
  - `eastmoney_f10_jjcc/510300` invalid_structure。
- 沿用旧值并标 `carried_from`：
  - `csindex.pe_history["000300"].points` 保留旧值、`carried_from=2026-12-10`（原 as_of）；
  - `danjuan.current` 只保留所需两代码旧值、`danjuan.as_of` 与 `danjuan.carried_from` 保持旧 `2026-12-09`；
  - `danjuan.pb_history["000300"]` 保留旧值、`carried_from=2026-12-09`；
  - `fund_holdings["510300"]` 保留旧 report_date，且旧对象已有 `carried_from=2026-03-31` 被保留（不改成 report_date），；`159915` 新鲜不带标记；
  - 本次新鲜成功的快照/估值/PE 历史/新持仓/国债不带 `carried_from`。
- 合法未覆盖：`not_covered[]` 含 `csindex_pe_history/399006`、`csindex_top10/399006`、`danjuan_pe_history/399006`、`danjuan_pb_history/399006`、`csindex_valuation/399006`；旧 `pe_history/399006`、`top10/399006` 键被移除、无 error、无 carry。
- 原子写：目录无 `.tmp` 残留；缓存为合法 JSON。
- 读取侧：`meta.market_cache.carried` 精确包含 `(csindex.pe_history,000300,2026-12-10)`、`(danjuan.current,-,2026-12-09)`、`(danjuan.pb_history,000300,2026-12-09)`、`(fund_holdings,510300,2026-03-31)`；不含本次新鲜分区或合法空分区；`CACHE_CARRIED` 为 warn/scope cache，message 列出各沿用项与原始时间；`/api/longterm/overview` HTTP 200 且 warnings/carried 对应。`test_longterm.py` 29 组内 R1–R18 全部通过作为交叉回归。

### 3.3 场景 B：首次刷新全失败、无旧缓存（§6 B）

- 旧缓存文件不存在，F10 元数据 2/2 新鲜、其余源全部抛错（空响应/业务码/缺结构/transport）。
- `ok=false, partial=true, cache_written=true, errors_count=9`；摘要 `已刷新（部分源失败，旧缓存已保留或缺口已标注）：基金元数据 2/2；估值 0/2；成分权重 0/2；基金重仓 0/2；国债失败；失败 9 项`。
- 所有 `errors[].carried=false`、message 含「无旧缓存可沿用」；缓存原子写入空结构（估值 `{"as_of":null,"items":[]}`、pe_history/top10/current/holdings `{}`、treasury `{"as_of":null,"points":[]}`），无任何 `carried_from`、不编造数据；errors 保留分类 `empty_response/business_code/invalid_structure/transport`。

### 3.4 场景 C：本次全量成功 + 未知指数不触发抓取（F9）

- `ok=true, partial=false, cache_written=true, errors_count=0, errors=[]`；全缓存 JSON 无 `carried_from`；摘要 `已刷新：基金元数据 2/2；估值 1/1；成分权重 1/1；基金重仓 2/2；国债 19 页`。
- `510300→000300` 正常需抓取；`510999` 配置 `index_code:"999999"` 为 unsupported/null，**不进入 needed_codes**：实际只调用 `fetch_csindex_pe_history("000300")` 一次、`fetch_csindex_top10("000300")` 一次；缓存仅写 000300 键；`funds["510999"]` 为仅展示的 unsupported/null。

## 4. 判断支持：独立手算、API/UI 一致与合规模板（PASS）

### 4.1 估值档位（`backend-verify.json` §3，B1–B11）

独立按 `REVIEW_FIX_SPEC.md §1.3` 手算并断言实际 `_build_judgment_valuation` 输出：

- 打分表：B1 偏低+偏低→`low/-2`；B2 偏低+中性→`low/-1`；B3 偏低+偏高→`neutral/0`（message 注明「方向分歧」）；B4 中性+中性→`neutral/0`；B5 中性+偏高→`high/+1`；B6 偏高+偏高→`high/+2`。
- 缺失：B7 PE 可分、PB 有当前值但分位 null → `low/-1/basis["pe"]/missing["pb"]`，`pb.reason=percentile_missing`、`pb.available=false`、`current` 保留 1.2；B8 PB 当前值缺失 → `reason=value_missing`；B9 PE/PB 均无当前值与分位 → `insufficient/score=null/basis=[]/missing=["pe","pb"]`、`as_of=null`，不出现 0/50 代入；B9b 有当前值但分位皆缺失 → 两指标 `percentile_missing`。
- 边界与来源：B10 `pct=30.0→偏低`、`70.0→偏高`、`30.1 / 69.9→中性`（含等号语义）；B11 policy `low=20,high=80` 时 `25/75` 均中性、score 0，`thresholds.{low_pct,high_pct}.source="policy"` 且 message 含 `policy.valuation_low_pct/policy.valuation_high_pct`；默认阈值 30/70 来源 `default`；message 含阈值、档位、固定免责短语；全字符串去免责短语后禁用词 0 命中。

### 4.2 重叠/集中度（C1–C8 及缺权重/未识别）

独立构造多基金配置并手算：

- **主配置 C1**（5 只基金：`510301 30%`+`510311 25%`→000300；`510303 15%`+`510313 10%`→000016；`510304 20%`→000905）：独立验算 `by_index` 为 `000300=55.00%(2只)、000016=25.00%(2只)、000905=20.00%(1只)`；`duplicate_exposure_pct=80.00`、`max_duplicate_index_pct=55.00`、`top1=55.00`、`top3=100.00`（Top3 指数沪深300/上证50/中证500）、`HHI=0.405`、`effective_n=2.47`、`coverage=100.00`；`judgment.concentration` 为 `elevated/偏高`，triggers 顺序 `duplicate_index(000300,55≥50) → top1(000300,55≥50) → top3(null,100≥80)`，来源均 default，message 与数值一致。
- **C2 合计不误触发**：另一组 8 只基金（000300 两只各12.5=25；000016 两只各12.5=25；000905 20；其余三指数各10）：`duplicate_exposure_pct=50` 仅展示；`max_duplicate_index_pct=25`、`top1=25`、`top3=70`、`HHI=0.195`、`effective_n=5.13` → `normal/正常`、triggers=[]，证明不按合计重复暴露代替单指数。
- **C3 等号边界**：构造 `max_dup=50.0、top1=50.0、top3=80.0` → 三项全触发（duplicate_index、top1、top3），`elevated`。
- **C4 policy 来源**：policy `duplicate=60, top1=40, top3=90`，实际 `max_dup=55、top1=55、top3=85` → 仅 `top1` 触发，`threshold_source="policy"`，三项 thresholds source 均 policy。
- **C5 部分覆盖**：2 只可信 000300 各30% + 不可信 999999 40% → 已解析暴露 60%，`partial_coverage=true`、coverage 60%；triggers `[duplicate_index, top1]`（60≥50；Top3 60<80 不触发）；message 写明「仅基于已解析指数暴露（覆盖 60.0%）…不代表整体组合」；不可信基金不出现在 by_index/duplicates/valuation/judgment.valuation（仅 funds 展示/residual）。
- **C6 全不可信**：`resolved=0` → `unevaluated/未评估`、`reason=no_resolved_exposure`、metrics 数值全 null、top3_indices=[]、coverage=0.0、triggers=[]、`partial_coverage=false`、无 `JUDGMENT_COVERAGE_PARTIAL`。
- **缺权重/未识别**：全部省略 weight → `equal_default` 等权各 1/3；3 基金缺权重时 000300=66.67%(2只)、000016=33.33%、`duplicate_exposure=66.67`、HHI=0.5556、effective_n=1.8，触发 duplicate_index/top1/top3；部分提供 weight 仍 422；跟踪原文无法归一 → `INDEX_UNRESOLVED` 不进聚合（§2）。
- C1–C6 所有集中度 judgment 字符串禁用词 0 命中。

### 4.3 增减仓复核（R1/R2/R3 + 五状态 + 缺失优先级）

- **真值表 17 组**（独立按 §1.5 手算并断言）：D=+10/+5、−10/−5、±2、±4.99、0 等与 V∈{high,neutral,low}、C∈{normal,elevated} 的组合全部命中预期 `status/status_label/matched_rules`：
  - R1：D≥+T 且 V=high（C normal）→ `decrease_review` `[overweight_and_high_valuation]`；
  - R1+R2：D=+10/V=high/C=elevated → `[overweight_and_high_valuation, overweight_and_elevated_concentration]`（顺序 R1,R2）；
  - R2：D=+10/V=neutral/C=elevated → `[overweight_and_elevated_concentration]`；
  - R3：D=−10或−5、V=low、C=normal → `increase_review` `[underweight_low_valuation_normal_concentration]`；D=−10/V=low/C=elevated → none（集中度偏高阻断）；
  - 其余「D 在容忍带内 / 方向不匹配 / V=neutral/high 且低配」→ `none`、matched=[]；
  - `status_label` 严格为 `触发降低敞口复核 / 触发增加敞口复核 / 无规则触发 / 未配置目标 / 数据不足`。
- **独立集成多基金**：主配置加 policy targets `{000300:45, 000016:25, 000905:30}` 归一化 45/25/30、deviation_pp=5；实际 55/25/20 → 偏离 `+10.00/0.00/−10.00pp`；估值手算 000300 偏高(+2)、000016 中性(0)、000905 偏低(−2，PE/PB 均偏低)；集中度 elevated。复核结果：000300 `decrease_review`、matched R1+R2；000016 `none`；000905 `none`（R3 被集中度偏高阻断）；summary `{total:3,increase_review:0,decrease_review:1,none:2,not_configured_target:0,insufficient_data:0}`；`thresholds.deviation_pp={5.0,"policy"}`，实际值/目标/档位/集中度/覆盖一致。
- **缺失与空态**：
  - 无目标（target 不存在，即使 V/C 可得）→ `not_configured_target/未配置目标`，`target_pct/deviation_pp/deviation_threshold_pp=null`，matched=[]，文案不做方向性复核；
  - 有目标但未配置 `deviation_pp` → `insufficient_data`，missing `["deviation_pp"]`，threshold `{value:null,source:null}`，message 含「未配置偏离容忍度 policy.deviation_pp」；
  - 估值不足 → missing `["valuation"]`；集中度未评估 → missing `["concentration"]`；三者全缺 → missing 顺序 `["deviation_pp","valuation","concentration"]`；
  - 有 targets 仅覆盖部分持有指数 → 覆盖者照常判定、未覆盖者 `not_configured_target`，未持有 target 不生成 item；summary 六键齐全且守恒；D11 无 policy/无 targets 场景由 `test_longterm.py` 及前端 no-policy 用例覆盖通过。
  - 全部 item 与顶层 judgment 字符串禁用词 0 命中；固定 `disclaimer` 与 `rebalance_review.note` 与规格逐字一致；文案只陈述固定规则触发/自设阈值复核，不预测收益、不输出交易指令或投资建议；`status_label` 不出现「加仓/减仓/买入/卖出」等禁用表述。

### 4.4 真实 API / UI 数值与文字逐字比对（PASS）

通过临时只读真实 FastAPI（随机端口）+ Chromium 真实页面 `/static/longterm.html?v=0.3.1`，读取 `/api/longterm/overview` 实测数据并与渲染 DOM 比对（`ui-verify.json`、截图 `shots/ui-*.png`）：

- 实测 API：`state=ready`；`judgment.valuation` 3 张（沪深300 偏高 +2、上证50 中性 0、中证500 偏低 −2）；`concentration.status=elevated`，message `集中度结论：偏高。触发原因：同一指数重复暴露（沪深300 55.0% ≥ 50.0%，默认）；第一大指数暴露（沪深300 55.0% ≥ 50.0%，默认）；前三大指数合计 100.0% ≥ 80.0%（默认）。基于已解析指数暴露，覆盖 100.0%。`；`rebalance_review.summary {total:3,decrease_review:1,none:2,...}`；thresholds 5 项均 `{30/70/50/50/80, default}`。
- UI 断言（全部通过）：`judgmentSec` 可见且 disclaimer 与 API 一致；3 张 `.lt-judge-val` 的 aria-label（指数+档位）与完整 message（档位/分位/得分/阈值来源/免责）逐字出现在对应卡；阈值条显示 5 项生效值及「默认」；`#judgmentConcentration` 含 API status_label 与完整 message，触发列表 3 条逐条与 API trigger.message 一致；复核 summary chips 计数与 API summary 一致；3 张 `.lt-judge-review` 的 status_label 与完整 item.message 逐字一致；disclaimer 保留「不构成投资建议」；judgment 区块去固定免责短语后禁用词 0 命中。
- API 侧禁用词扫描（后端独立对全部 judgment 与多组合场景）0 命中；前端既有 75 项测试的整页扫描仅保留既有否定语境「不是用户真实账户的买入持有路径」，非新增建议文案。

## 5. 前端独立复验（PASS）

独立 `ui_verify.js` 使用临时只读真实服务 + 真实 Chromium（非 team 前端测试脚本）；另有既有前端脚本重跑 75/75：

- **真实页面与 API 一致**：见 §4.4，41/41 断言通过，console/pageerror 0。
- **响应式/深浅主题无横向溢出**：longterm 判断区在 **1440 浅/深、820 浅/深、390 浅/深** 六组合下：`documentElement.scrollWidth ≤ innerWidth+1`、`body.scrollWidth ≤ innerWidth+1`、无不可由滚动容器容纳的越界元素、`#judgmentSec.scrollWidth ≤ clientWidth+1`；`data-theme` 与点击切换（auto→light→dark…）一致。证据 `shots/ui-1440-light-judgment.png`、`ui-1440-dark-judgment.png`、`ui-820-light/dark-judgment.png`、`ui-390-light/dark-judgment.png`、`ui-1440-light-top.png`。
- **主题持久化/跨页一致**：longterm 切到 dark 后同源 index 加载读取 `ntd-theme=dark`（`data-theme=dark`、label 含「主题：深色」）；index 点击切换更新存储为 `auto`（浅色系统回 light）。真实页面 console/pageerror 0。
- **坏值容错**：预置 `ntd-theme=sepia` + 系统 dark → 两端回退「跟随系统」，longterm `data-theme=dark`、label 跟随系统、判断区正常；无错误。
- **localStorage 抛错/隐私模式**：重定义 `window.localStorage` getter 抛 `SecurityError`：longterm 初始按系统 dark 渲染、判断卡数正常，点击可在内存中切到 light/更新 label；index 可 ready、按系统 dark 渲染且有 badge；两页 console/pageerror 0。
- **版本串与缓存头**：实际请求 `longterm.html`、`index`、`glossary.html` 共 13 处 `?v=` **全部 0.3.1**，三个 HTML 均加载 `/static/theme.js?v=0.3.1`；`/static/longterm.html`、`/static/longterm.js`、`/` 的 `Cache-Control` 均含 `no-cache`/`must-revalidate`（静态资源还带 ETag/Last-Modified 供 304 回源校验）。既有静态扫描另确认全 `web/` 无 `?v=0.3.0`。
- **空/缺失/错误态**：独立验证真实 overview HTTP 500 时显示 `#errorSec` 加载失败/原因/重试可用且主体隐藏不白屏；mock `judgment:null` 时 `#judgmentBody` 显示「暂无判断支持数据…」且事实区仍显示、console 0；既有前端回归覆盖空数组、单指标/全缺失、unconfigured/insufficient、loading 骨架、重试、保留旧数据、刷新 partial/CACHE_CARRIED/致命失败，75/75。
- **glossary**：真实页面可打开，`判断支持`、`judgment.valuation`、`judgment.concentration`、`rebalance_review`、五个阈值字段、`JUDGMENT_COVERAGE_PARTIAL`、`CACHE_CARRIED`、`触发增加敞口复核`、`触发降低敞口复核`、`未评估`、`数据不足` 全部存在且 console 0 错；截图 `shots/glossary-real-1200.png`。

## 6. 规范、重构与代码质量（PASS）

- **后端注释/docstring**：静态 AST/源码扫描（`backend_verify.py` §7）确认：
  - `server/app.py`：10 个嵌套 `build()` 全部有 docstring；`meta_value`、`_iso_now`、`_start_rebuild`、`profile`、`in_excluded`、`get_response` 全部有中文 docstring。
  - `scripts/backup_db.py:main`、`scripts/smoke_api.py:main` 有 docstring；`server/longterm.py` 全部顶层函数缺 docstring 数 = 0。
- **长期资金 flows 重复逻辑收敛**：`server/longterm.py` 中 `_flow_intervals / _flow_cumulative / _flow_streak / _latest_trust / _topup_summary / _with_latest_interval / _flow_sum_on / _window_flow_sum / _breadth_counts` 每个仅 1 处定义且多处引用；`_build_flows` 与 `_build_etf_proxy` 共用；`test_longterm.py` 29 组回归（含 flows/etf_proxy 覆盖边界、真实示例场外口径）全部通过。
- **指数注册表统一**：`ingest/indices.py` canonical：`INDEX_MAP` 13 个监测指数、`INDEX_REGISTRY` 含基准 000001 共 14、`CODE_TO_NAME` 反向 14 唯一；`server/longterm.py` 的 `CODE_TO_NAME/NAME_TO_CODE/INDEX_STYLE/INDEX_REGISTRY` 与 `resolve_index_text/_resolve_target_key` 与 canonical 同一对象/引用；`ingest/watchlist.py`、`ingest/build_db.py` 的 `INDEX_MAP` 为同一对象；`server/app.py` 的指数解析/猜测使用 `indices_mod.INDEX_REGISTRY`/`guess_index_name`；`test_longterm.py` 的「指数注册表一致性」用例通过。
- **前端中文注释 0**：扫描 `web/app.js`、`web/theme.js`、`web/longterm.js`、`web/longterm.html`、`web/longterm.css`、`web/index.html`、`web/glossary.html` 的 JS/HTML/CSS 注释，中文命中 0；既有前端测试独立确认。新增 `web/theme.js` 为唯一主题状态读写/应用/切换实现，`app.js`/`longterm.js` 仅 `NTDTheme.create(...)`，无重复 `localStorage/prefers-color-scheme/THEME_KEY` 逻辑。
- **旧字段与接口回归**：`test_longterm.py` 29 组全过；临时真实 API smoke（`scripts/smoke_api.py --base` 临时 19078 端口）全部 200，既有 `/api/meta,/api/overview,/api/indices,/api/series/000300,/api/topup,/api/daily,/api/categories,/api/session-compare,/api/backtest,/api/review` 与长期台 `/api/longterm/overview`、`refresh/status` 均正常；`/api/meta` 当前运行期返回 `mode=live, trade_date=2026-12-16, core=20, 指数类=13`。

## 7. 部署安全与文档（PASS，含 1 条非阻断备注）

- **独立静态核对**（`docs_verify.py` 23/23）：
  - 两份 compose `BASIC_AUTH_PASSWORD` 默认均空（`${BASIC_AUTH_PASSWORD:-}`）；caddy 启动守卫对未设置/空、旧公开默认 `etf-dashboard`、长度 <8 全部 `exit 1` 并打印指引；哈希用 `caddy hash-password` 现算并 export，不回显口令/不写镜像日志；Caddyfile 无明文/硬编码 bcrypt 哈希，仅环境变量占位符；`deploy/.env.example` 口令留空；`up.sh`/`up.ps1` 首次生成随机口令（`etf-` + 随机）、已有 `.env` 先校验拒空/短/旧默认且不改写，`up.sh` 使用 `umask 077`。
  - Docker：`deploy/Dockerfile` `COPY config/funds.example.json` 到镜像 `./config/funds.example.json` 与 `./deploy/funds.example.json`；`.dockerignore` `config/*` + `!config/funds.example.json`；不复制 `config/funds.json`；`entrypoint.sh` 仅向空 config 挂载目录补示例、不覆盖已有、不创建 `funds.json`，只读目录仅告警。
  - 端口：deploy compose 默认只映射 `8080`；standalone `18880:8080`；README 明确区分并给出 `http://localhost:8080` / `http://<主机>:18880`；版本查询串统一 `0.3.1`、29 组测试、刷新/迁移/判断/元数据/version 说明与现状一致。
  - CHANGELOG：0.3.1 分类顺序严格 `新增/变更/修复/移除/安全` 且不重复，覆盖判断支持、主题模块、注册表、刷新状态/carry、部署示例、弱口令 BREAKING、元数据/未知指数/version、文档修正；0.3.0 已无重复 `### 变更`，分类唯一；不再出现过时 `16/17/21 组` 或「仅两处接入」。
  - 独立重跑 `scripts/verify_deploy_ops.py`：63/63（含真实镜像内容两处示例一致且无用户 `funds.json`、entrypoint 空卷 seed/只读/不覆盖、compose config、caddy validate、两份 compose 启动守卫缺省/空/旧默认/过短/强口令、up.sh/up.ps1 五场景、用户 `deploy/.env` 与运行期数据库保留）。
- **非阻断低级别备注**：`CHANGELOG.md:69`（0.3.0 历史条目）写「各页面及静态资源的版本查询串由 0.3.1 统一为 `?v=0.3.1`」，版本号表述自指，宜为「由旧值统一为 `?v=0.3.1`」。仅历史条目文案瑕疵，不影响当前版本/功能/安全/部署，也不属于原 review 阻断项，未作为 FAIL；已在 `docs-verify.json.nonBlockingNotes` 记录。

## 8. 原 review 两轴发现关闭汇总与 t9→t10 关闭链

| 原发现/规格项 | 独立复验结果 |
| --- | --- |
| 只有事实输入、缺判断支持（F1 / Spec 高项） | **PASS**：估值档位、重叠/集中度结论、增减仓复核三块 API+UI 完整，独立手算与 API/UI 逐字一致，缺失/未评估/未配置/数据不足空态、阈值来源、合规模板/禁用词 0 命中。 |
| 元数据不可信仍按解析指数纳入聚合（F2） | **PASS**：仅有效 F10 name+可信 type 可映射；无缓存/无简称/本地回退/配置覆盖/999999 均 degraded/null/排除全聚合；合法场外联接/LOF/主动代理正常。 |
| 任意 `index_code=999999` 被当 tracked_index（F3） | **PASS**：仅 canonical 注册表代码可纳入；999999 逐基金 200 unsupported/null + INDEX_UNSUPPORTED，不进任何聚合及刷新 needed_codes；冲突/未知 targets 422。 |
| 刷新业务失败当成未覆盖、旧缓存被覆盖（F4） | **PASS**：真实 fetcher 对 HTTP200 业务错误/空响应/错结构/限流全抛 SourceError 分类；失败按分区/键保留带 carried_from，合法未覆盖记 not_covered 并移除旧键；摘要只计本次成功；首次全失败写空结构不伪造；读取侧 CACHE_CARRIED/carried 精确。 |
| `version:null` 被放行（F5） | **PASS**：version 缺省允许归一 1；null/bool/1.0/"1"/0/2 等均 ConfigError + HTTP 422；整数 1 允许。 |
| 规格、实现、测试、文档不一致（F6） | **PASS**：`test_longterm.py` 29 组全过、独立 212 项后端断言全过、README/CHANGELOG/长期台四份文档/glossary 与实现一致；1 条历史文案 nit 见 §7。 |
| 后端缺失注释/docstring（Standards） | **PASS**：§6 AST 扫描 `app.py` 10 个 build+6 helper、`longterm.py` 顶层全函数、两个 scripts main 等 0 缺失。 |
| 重复长期资金口径计算 | **PASS**：9 个共享助手单一定义并复用，flows/exposures/valuation/risk/judgment 回归与真实 API smoke 无回归。 |
| 重复指数注册表/猜测表 | **PASS**：canonical `ingest/indices.py`（13+基准=14）为唯一源，5 处消费者引用同一对象；一致性用例通过。 |
| 主题切换重复逻辑 / localStorage 异常 | **PASS**：唯一 `web/theme.js`；坏值/抛错/隐私模式两页正常、切换一致、持久化一致、console 0。 |
| README/部署文档/CHANGELOG 失真 | **PASS**：端口 18880/8080、版本 0.3.1、no-cache、示例配置 seed、口令迁移、29 组、CHANGELOG 0.3.0 重复分类/计数/0.3.1 结构准确；63/63 部署脚本重跑全过；仅 §7 低级别历史文案备注。 |
| 弱默认口令（Standards 安全阻断） | **PASS**：无公开默认口令回退，空/旧默认/短口令拒绝启动（含 compose 启动守卫与 up 脚本），随机强口令生成方案有效。 |
| 新发现：收盘/午休头栏「盘中 + 休市暂停」不同步（t8） | **PASS**：t8 39/39；t9 历史 FAIL 后由 t10 修复，t7 独立重跑 t9 **184/184 PASS**（原 BOOT-RACE 4 失败转 PASS）；t10 36/36 补充回归（启动跨 11:31、15:01、09:30、TTL 旧 meta、12:59:59.5→13:00 恢复并续整分 13:01、无跨边界不多刷）全过；前后端边界口径 18/18 一致。 |
| 只读/不提交/不碰 8770 与运行期数据 | **PASS**：前后哈希全同（含 dashboard.db、config/funds.json、deploy/.env）；t7 仅新增本报告与 t7 测试产物；临时端口全部停止；无 git 提交。 |

**最终结论：t7 PASS（所有原 review 硬违规、Spec 高/中/低项、判断支持与部署安全项均已独立关闭；t9→t10 关闭链复核通过；仅有 1 条不影响放行的低级别历史文案备注）。**
