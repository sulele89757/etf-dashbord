# REVIEW_FIX2 独立验收报告（复验后最终版）

- 验收日期：2026-12-17
- 验收范围：第二轮 review 修复的 Standards + Spec 两轴独立复核；不重复 T9 的真实隔离 HTTP `trusted_proxy` 浏览器 integration，不与其争用端口或文件。
- 约束遵守：未执行 `git commit` / `git push`；未修改产品代码、真实 `config/funds.json`、真实 `data/dashboard.db`、真实 `data/longterm_market.json`、真实 `quant/config.json`、`deploy/.env`；未触发真实外部 refresh。仅修改了本报告及 `README.md`、`docs/API_CONTRACT.md` 中低风险且已确认失真的 Caddy 头说明；其余新增文件均在 `.playwright/review-fix2/t6-audit/`。

## 总结论

**PASS（本独立验收范围内；T9 真实浏览器 `trusted_proxy` integration 未由本报告验证，不宣称通过）**

| 轴 | 结论 | 说明 |
| --- | --- | --- |
| Standards | PASS | 初始发现的 F1/F2/F3 均已由实现者修复并独立复验；复验中新发现的 F4 已修复，真实 Caddy 2.8 头探针确认注入/透传/剥离行为正确；文档已与现状对齐。 |
| Spec | PASS（本报告覆盖的 §1–§8 复核项） | §3 carried 读取不再 `KeyError` 且只列实际使用旧值；§2.2 直接口径覆盖计数改为全部配置基金 `D` 的份额序列存在数 `|A|`；§7 应用层写矩阵与 Caddy 头链路均与规格一致。 |
| 文档一致性 | PASS | `README.md`、`CHANGELOG.md`、`docs/API_CONTRACT.md`、`docs/ACCEPTANCE.md` 与当前实现/测试一致；本次修正了 README/API 中仍写“剥掉三组头”的旧表述。 |
| 既有自动化测试 | PASS | 最终复跑 `test_longterm.py` 30 组通过（真实库样例 1 项 `SKIP`）、`test_longterm_editor.py` 114 passed、`test_share_history.py` 7 OK、`verify_deploy_ops.py` 78 通过。 |
| T9 真实隔离 HTTP `trusted_proxy` 浏览器 integration | 未验证 | 由另一独立子任务负责；本报告不宣称 T9 通过，也不把 T9 结果计入本报告。 |

## 一、复验过程与结论变化

1. **首轮独立验收**：本报告初版结论为 FAIL，独立复现了 F1（沿用旧缓存读取路径 `KeyError`）、F2（直接口径覆盖字段语义不符 Spec/API）、F3（Caddy 剥离写口令/写会话头导致经自带 Caddy 的 `trusted_proxy` 写流程不可用）。
2. **实现者第一轮修复后复验**：F1、F2 确认关闭；F3 的写头剥离问题已关闭（写口令/写会话头可透传）。但复验中通过真实 Caddy 2.8 探针发现新缺陷 **F4**：长期台路径同时存在 `header_up -X-Longterm-Proxy-Token` 与 `header_up X-Longterm-Proxy-Token "..."`，Caddy 的 delete 抵消了 set，上游完全收不到内部令牌，`trusted_proxy` 写授权仍不可用。当时结论仍为 FAIL，并已把具体复现和行号反馈给 lead。
3. **实现者第二轮修复后复验**：F4 已修复（长期台路径只保留 `header_up X-Longterm-Proxy-Token "{$LONGTERM_PROXY_TOKEN}"`，公共路径继续剥离三组头）。最终复跑全部必要测试与真实 Caddy 探针均通过，报告更新为 PASS。

## 二、已执行测试（独立运行，最终结果）

工作目录：`D:\Tools\deepseek-harness\etf-dashboard`。

| 命令 | 退出码 | 实际结果 | 最终日志 |
| --- | --- | --- | --- |
| `python scripts/test_longterm.py` | 0 | 30 组全部通过；其中真实库样例 1 项 `SKIP`（现有 `etf_share` 最新为 `2026-12-16` 共 16 行，与 `2026-12-15/16` 口径不一致，按脚本设计跳过） | `.playwright/review-fix2/t6-audit/test_longterm_final.log` |
| `python scripts/test_longterm_editor.py` | 0 | `114 passed, 0 failed` | `.playwright/review-fix2/t6-audit/test_longterm_editor_final.log` |
| `python scripts/test_share_history.py` | 0 | `Ran 7 tests ... OK`；有未关闭文件 `ResourceWarning`，非断言失败 | `.playwright/review-fix2/t6-audit/test_share_history_final.log` |
| `python scripts/verify_deploy_ops.py` | 0 | `通过 78 项，失败 0 项，跳过 0 项`；修改 README/API 后再次运行仍 78/78 通过 | `.playwright/review-fix2/t6-audit/verify_deploy_ops_final2.log` |
| `node --check web/longterm.js`、`node --check web/carried.js` | 0 | 语法检查通过（前端未受本轮 Caddy 修复影响） | 终端输出 |
| `docker run --rm ... caddy:2.8 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile` | 0 | `Valid configuration`（使用本地缓存镜像 `caddy:2.8`，只校验部署用 `deploy/Caddyfile`） | `.playwright/review-fix2/t6-audit/caddy_validate_deploy_final.log` |
| `docker run --rm ... caddy:2.8 caddy validate --config /audit/standalone_final.Caddyfile --adapter caddyfile` | 0 | `Valid configuration`（校验从 `docker-compose.standalone.yml` 内联提取的 Caddyfile） | `.playwright/review-fix2/t6-audit/caddy_validate_standalone_final.log` |

说明：这些脚本自身均在临时目录、临时端口或 stub 源下运行；未执行真实外部 refresh。部署脚本的静态测试通过之外，本报告另行用真实 Caddy 2.8 做了头行为探针（见 F4 复验），但没有启动完整 app 与真实 Caddy 的端到端浏览器流程。

真实运行期文件完整性：验收前后对 `config/funds.json`、`data/dashboard.db`、`data/longterm_market.json`、`quant/config.json` 计算 SHA-256，四个文件全部与基线一致。基线见 `.playwright/review-fix2/t6-audit/hashes-before.json`，最终复算见 `hashes-final.json`。

## 三、缺陷与修复复验

### F1（P0，Spec §3）沿用旧缓存读取路径 `KeyError`：已关闭

- 修复后 `server/longterm.py:1321` 的 `_build_valuation` 返回 `out, summary`，保留带下划线的内部字段；`build_overview` 在 `server/longterm.py:3273` 调用 `_carried_used_for` 后，才在 `:3281` 剥离以下划线开头的内部字段再对外输出。
- 独立复现命令与最终结果：
  - `python .playwright\review-fix2\t6-audit\repro_carried.py`：`danjuan.pe_history["000905"]` 与 `danjuan.pb_history["000300"]` 带 `carried_from` 时均 `NO_ERROR`，`used_for` 分别为 `valuation[000905].pe_percentile_pct`、`valuation[000300].pb_percentile_pct`。
  - `python .playwright\review-fix2\t6-audit\repro_treasury.py`：`treasury` 带 `carried_from` 时 `NO_ERROR`，`used_for` 为 `valuation[].erp_pct`。
  - `python .playwright\review-fix2\t6-audit\repro_api_valuation_keys.py`：总览返回 `valuation_count=2`、`underscore_keys=[]`，且 `meta.market_cache.carried` 列出上述三个实际使用分区，`CACHE_CARRIED` 告警存在。
- 日志：`repro_carried_after.log`、`repro_treasury_after.log`、`repro_api_valuation_keys.log`。
- 结论：原 F1 已关闭；`test_longterm.py` 的 R18c 回归随 30 组通过。

### F2（P1，Spec §2.2）直接资金面覆盖计数语义：已关闭

- 修复后 `server/longterm.py:2301`：`with_share = sum(1 for f in funds if shares.get(f["code"]))`，遍历全部配置基金 `D`；`:2302` `with_latest = with_share`；`:2312` `covered = with_share`。`missing` 仍只列 `S\A`，`not_in_direct_scope` 列 `D\S`。
- 独立复现命令与最终结果：
  - `python .playwright\review-fix2\t6-audit\repro_coverage.py`：两只直接口径基金中一只只有旧快照份额、缺最近两日，输出 `configured=2, total=2, covered=2, eligible=2, with_share_series=2, with_latest_interval=2, missing=[]`，符合 `|A|=2`。
  - `python .playwright\review-fix2\t6-audit\repro_coverage_out_of_scope.py`：三只配置基金中 `588000` 有本地份额序列但缺可信元数据、不在直接口径 `S`，输出 `configured=3, total=3, covered=3, eligible=2, with_share_series=3, with_latest_interval=3, missing=[], not_in_direct_scope=[{"code":"588000","reason":"METADATA_MISSING"}]`。
  - 上述场景的 `message` 以 UTF-8 读取为：`配置基金已覆盖 3/3 只；直接资金口径适用基金为 2/3 只`（见 `out_of_scope_message.txt`）。
- 日志：`repro_coverage_after.log`、`repro_coverage_out_of_scope_after.log`、`out_of_scope_message.txt`。
- 结论：原 F2 已关闭；现有 `test_longterm.py` 30 组通过。

### F3（P0，部署）Caddy 剥离写口令/写会话头：已关闭（但复验发现同路径 F4）

- 修复后 `deploy/Caddyfile:31-38` 与 `docker-compose.standalone.yml` 的 `@longterm` 块不再剥离 `X-Longterm-Write-Password` / `X-Longterm-Write-Session`；公共路径仍在 `deploy/Caddyfile:43-45`、`docker-compose.standalone.yml:167-169` 剥离三组头。
- 真实 Caddy 2.8 头探针确认长期台上游收到 `X-Longterm-Write-Password=audit-password`、`X-Longterm-Write-Session=audit-session`；公共路径 `/api/other` 收不到任何 `X-Longterm-*` 头。
- 结论：原 F3 的写头剥离问题已关闭；但复验同时发现内部令牌注入被抵消的 F4，故 F3 关闭不代表 `trusted_proxy` 写授权通过，最终以 F4 修复后的探针结果为准。

### F4（P0，部署/集成）长期台 `header_up` delete 抵消内部令牌 set：复验发现，已修复并关闭

**发现时的证据**

- 修复前 `deploy/Caddyfile:35-36` 与 `docker-compose.standalone.yml:160-161` 为：
  - `header_up -X-Longterm-Proxy-Token`
  - `header_up X-Longterm-Proxy-Token "{$LONGTERM_PROXY_TOKEN}"`
- 真实 Caddy 2.8 探针（使用本地缓存镜像 `caddy:2.8`；只把配置中的上游地址 `app:8770` 改为临时 stub 的 `host.docker.internal:18997`，其他指令原样保留；临时端口 18996/18997；不启动真实 app、不读取真实 config/data/.env）发送带伪造 `X-Longterm-Proxy-Token: forged-token` 的请求到 `/api/longterm/overview`：
  - 上游收到的头只有 `X-Longterm-Write-Password=audit-password`、`X-Longterm-Write-Session=audit-session`，**完全没有 `X-Longterm-Proxy-Token`**。
  - 同一探针请求 `/api/other`，三个 `X-Longterm-*` 头均被剥离。
- 对照探针：仅去掉该 delete 行、保留 set 行后，长期台上游收到 `X-Longterm-Proxy-Token=t6-audit-internal-token`（客户端伪造值被覆盖），写头仍透传。
- `caddy adapt` 的 JSON 也显示同一 header 同时位于 `request.delete` 与 `request.set`（见 `probe_adapted.json`）。
- 影响：`trusted_proxy` 模式下应用 `_proxy_verified` / `_proxy_token_ok`（`server/longterm.py` 写闸门）收不到内部令牌，`POST /api/longterm/write_session` 与长期台写点必 403 `WRITE_FORBIDDEN`；即使 BasicAuth 正确、写口令/写会话头已透传也无法取得租约或保存/刷新。

**修复后最终复验**

- 当前 `deploy/Caddyfile:36` 只有 `header_up X-Longterm-Proxy-Token "{$LONGTERM_PROXY_TOKEN}"`；`docker-compose.standalone.yml:160` 同样只保留 set；公共路径 `deploy/Caddyfile:45`、`docker-compose.standalone.yml:169` 仍剥离三组头。`scripts/verify_deploy_ops.py:148-153` 已改为断言长期台块不得出现同名 delete，并检查只 set 一次、公共路径剥离三组头。
- 最终真实 Caddy 2.8 探针（两份配置分别验证）：
  - `deploy/Caddyfile`：长期台上游收到 `X-Longterm-Proxy-Token=t6-audit-internal-token`、`X-Longterm-Write-Password=audit-password`、`X-Longterm-Write-Session=audit-session`；`/api/other` 无任何 `X-Longterm-*` 头。结果见 `caddy_header_probe_final_deploy.json`、`caddy_header_probe_final_deploy.log`。
  - `docker-compose.standalone.yml` 内联 Caddyfile（提取为 `standalone_final.Caddyfile`）：结果同上。见 `caddy_header_probe_final_standalone.json`、`caddy_header_probe_final_standalone.log`。
- 两份最终 Caddyfile 均通过 `caddy validate`（`Valid configuration`）。
- 结论：F4 已关闭；当前 Caddy 路径能透传合法写头并用受信值覆盖客户端伪造的内部令牌。

## 四、文档与现状一致性检查

| 文档/声明 | 复验结果 | 结论 |
| --- | --- | --- |
| `README.md:228`：Caddy 头处理 | 原句“从外部请求剥掉三组 `X-Longterm-*` 头”已不符合“长期台透传写口令/写会话头”的修复后行为；本次改为“非 `/api/longterm` 前缀路径剥离三组头；长期台前缀路径由 Caddy 用受信值覆盖客户端自带内部令牌，同时透传写口令/写会话头供应用校验”。 | 已修正，一致 |
| `docs/API_CONTRACT.md:867`：应用配置段末尾 Caddy 头处理 | 原句“Caddy 负责剥掉外部同名写/代理头，仅长期台前缀注入真实内部令牌”已过时；本次改为“非长期台路径剥离三组同名头，长期台前缀路径用受信内部令牌覆盖客户端自带的 `X-Longterm-Proxy-Token`，并透传写口令/写会话头供应用校验”。 | 已修正，一致 |
| `CHANGELOG.md:19、:25、:35`：Caddy 只 set 注入、写头透传、其他路径剥三组头 | 与修复后两份配置和真实 Caddy 探针一致；`0.3.3` 修复条目准确记录了 F4 的 delete 抵消注入问题。 | 一致 |
| `README.md` 中 `test_longterm.py` 30 组、编辑器、份额历史、部署测试命令与说明 | 最终独立复跑结果 30（1 SKIP）/114/7/78 与 README 描述一致；无旧测试计数残留（`verify_deploy_ops` 检查通过）。 | 一致 |
| `docs/ACCEPTANCE.md` 顶部历史声明与当前状态补充 | 明确 §一–§六为 0.1.0 历史记录，当前策略以 API/REVIEW_FIX2_SPEC 为准，并声明“本轮修改的独立通过结论由 T6 复验报告给出，本文不替它签字”；未把旧记录或 T9 当作通过证据。 | 一致 |
| `docs/API_CONTRACT.md:632`：`covered=with_share_series=|A|`、`with_latest_interval` 为序列存在性 | 独立复现 `repro_coverage.py` / `repro_coverage_out_of_scope.py` 输出符合；直接口径 `with_latest_interval` 与 `with_share_series` 均为 `|A|`。 | 一致 |
| `docs/API_CONTRACT.md:426、:857` 等：沿用旧缓存仍 200、不 5xx | 独立复现 `repro_carried.py`、`repro_treasury.py`、`repro_api_valuation_keys.py` 无异常，`meta.market_cache.carried` 与 `CACHE_CARRIED` 正常返回；内部下划线字段未泄露到 API。 | 一致 |
| `docs/REVIEW_FIX2_SPEC.md` §2.2、§3、§7 | F1/F2/F3/F4 修复后均与规格一致（T9 浏览器集成除外，见未验证项）。 | 一致 |

**非阻塞低风险备注**：`server/longterm.py` 的 `_with_latest_interval` 辅助函数现仅供代理口径使用，但其 docstring 仍写“直接口径=配置基金”；不影响直接口径实际计数（直接口径已改为 `with_latest = with_share`）。本报告未修改产品代码，仅记录供后续清理。

## 五、通过/已检查但未发现新问题的部分

- 后端配置保存的锁内重读、修订号摘要比较、409 分支与原子替换路径已走查；`test_longterm_editor.py` 114 项全部通过；未发现可独立复现的额外并发缺陷。
- 基金层 `fund_hhi` / 指数层 `index_hhi`、`fund_hhi_basis` 等计算路径已走查；现有测试通过；未发现可独立复现的额外计算缺陷。
- 判断支持后端 `method`/`method_ids`/`notes` 与前端 `JUDGMENT_TIER_TONE` 的 `tier-low` / `tier-high` / `tier-neutral` / `tier-insufficient` 映射、方法默认展开渲染已静态走查；`node --check` 通过。未由本报告独立重跑浏览器 UI 测试。
- 写权限矩阵的应用层 `local` / `trusted_proxy` / `off`、独立写口令短期内存租约、409 与 403 区分在 `test_longterm_editor.py` 的测试桩下通过；Caddy 头链路经真实 Caddy 2.8 探针验证。完整浏览器 + 真实 app 的 T9 集成仍由另一子任务验证。
- `test_share_history.py` 7 项通过；存在测试内未关闭文件的 `ResourceWarning`，不影响断言结果，可作为测试卫生问题记录。

## 六、未验证项与限制

1. **T9 真实隔离 HTTP `trusted_proxy` 浏览器 integration 未由本报告验证**：按要求不重复另一子任务工作、不争用端口/文件；本报告不对 T9 作 PASS/FAIL 结论，也不宣称 T6 全部通过。
2. **未启动完整真实 app + 真实 Caddy + 真实部署 `.env` 的端到端链路**：真实 Caddy 2.8 探针只验证了头转发/注入/剥离行为（上游为临时 stub，临时端口 18996/18997，Caddyfile 仅把上游地址改为 stub，其余指令原样）；未在本报告内验证 `BasicAuth → POST write_session → lease → PUT config/refresh` 的完整浏览器流程，该部分属于 T9。
3. **未触发真实外部 refresh**：未验证真实上游网络与真实缓存写入；`test_longterm.py` 的真实库样例按脚本设计 `SKIP`，不能用其宣称真实库口径全部通过。
4. **未独立重跑 `.playwright/review-fix2` 下的浏览器 UI 测试**：未使用/不采信前成员自报通过；前端仅做静态语法和源码检查。若需要 T6 的完整 UI 结论，应由对应独立子任务给出。
5. **Caddy 镜像来源**：本机 PATH 无 `caddy` 可执行文件，探针/校验使用本地已缓存的 Docker 镜像 `caddy:2.8`，未拉取外部镜像或访问外部网络。

## 七、复现与证据文件清单

以下文件仅位于项目根 `.playwright/review-fix2/t6-audit/`，不修改产品运行期数据：

- F1 复现：`repro_carried.py` / `repro_carried_after.log`；`repro_treasury.py` / `repro_treasury_after.log`；`repro_api_valuation_keys.py` / `repro_api_valuation_keys.log`。
- F2 复现：`repro_coverage.py` / `repro_coverage_after.log`；`repro_coverage_out_of_scope.py` / `repro_coverage_out_of_scope_after.log`；`out_of_scope_message.txt`。
- 最终测试日志：`test_longterm_final.log`、`test_longterm_editor_final.log`、`test_share_history_final.log`、`verify_deploy_ops_final2.log`。
- Caddy 真实探针：`caddy_header_probe.ps1`、`caddy_header_probe_upstream.py`、`caddy_header_probe_final_deploy.json`、`caddy_header_probe_final_deploy.log`、`caddy_header_probe_final_standalone.json`、`caddy_header_probe_final_standalone.log`、`standalone_final.Caddyfile`；F4 发现阶段证据：`caddy_header_probe_result.json`、`caddy_header_probe_set_only_result.json`、`probe_adapted.json`、`caddy_validate_deploy.log`、`caddy_validate_standalone.log`。
- 最终 Caddy 校验：`caddy_validate_deploy_final.log`、`caddy_validate_standalone_final.log`。
- 真实运行期文件哈希：`hashes-before.json`、`hashes-final.json`。

**最终结论：本报告所复核的 F1、F2、F3 及复验中新发现的 F4 均已关闭；现有测试与真实 Caddy 2.8 头探针通过；文档已对齐。除明确未由本报告验证的 T9 浏览器 `trusted_proxy` integration 外，本独立验收范围内结论为 PASS。**

---

## 附：verifier 最终独立复验（T6 收口，2026-12-17）

> 本节由 `verifier` 追加，不修改上方 `t6-independent-auditor` 原文。上方报告为输入材料；本节记录当前工作区在修复后的独立重跑与逐项证据。测试产物均位于 `.playwright/review-fix2/verifier-t6/`（下称 `verifier-t6`），临时端口/目录已清理，未执行真实网络刷新、未写真实数据库/配置、未 git 提交。

### 一、最终结论

**PASS（T6 范围，无阻断项）。** 第二轮 review 的 Standards 4 项、Spec 5 项以及复验中发现的 F4 均关闭；HHI 文案阻断项已由 frontend-dev 修复并由 verifier 以真实 Chromium 复验关闭。T9 真实隔离 HTTP/Chromium 回归另行通过（见 `docs/REVIEW_FIX2_T9.md`）。非阻断观察保留在 T9 报告，不在通过后临时改产品代码。

### 二、最终复验计数

| 项目 | 命令/对象 | 结果 | 证据 |
| --- | --- | --- | --- |
| 后端契约 | `python scripts/test_longterm.py` | 退出码 0，**30 组通过，1 项真实库样例 SKIP**（`etf_share` 最新 12-16 共 16 行，与样例 12-15/16 不一致，只读跳过） | `verifier-t6/final/test_longterm_rerun.log` |
| 编辑器/写权限/数值 | `python scripts/test_longterm_editor.py` | 退出码 0，**114 passed, 0 failed** | `verifier-t6/final/test_longterm_editor_rerun.log` |
| 份额回灌 | `python scripts/test_share_history.py` | 退出码 0，**Ran 7 tests ... OK**（有非断言 `ResourceWarning`） | `verifier-t6/final/test_share_history_rerun.log` |
| 部署/文档 | `python scripts/verify_deploy_ops.py` | 退出码 0，**78 项通过，0 失败，0 跳过** | `verifier-t6/final/verify_deploy_ops_rerun.log` |
| 语法 | `python -m compileall -q server ingest scripts`、`node --check web/longterm.js`、`node --check web/carried.js`、`node --check web/app.js` | 全部退出码 0 | 终端记录 |
| 隔离 API 矩阵 | `verifier-t6/api_matrix.py`（四服务 8776–8779） | **36/36 PASS** | `verifier-t6/api-matrix-report.json` |
| 真实 Chromium UI | `verifier-t6/browser_matrix.py`（1440/390，四服务） | **78/78 PASS**，pageerror 0，console 仅故意 401×2/403×1/409×1 网络层日志 | `verifier-t6/browser-matrix-report.json`、`verifier-t6/final/browser-matrix-rerun.log`、`verifier-t6/shots/` 18 张截图 |
| 临时 smoke | `isolated_server.py` 8785，7 条路径 `/`、`/api/meta`、`/api/overview`、`/api/longterm/overview`、`/api/longterm/write_policy`、`/static/longterm.html`、`/api/longterm/refresh/status` | 全部 HTTP 200 | `verifier-t6/final/smoke-8785.json` |
| HHI 文案阻断项 | 真实 Chromium 1440/390/320 读取 `.lt-conc` 最后一项 | 标题「基金层 HHI（配置权重，含全部基金）」；副文「Σ 配置权重²；未纳入基金也参与」；值 0.520；320/390 无横向溢出 | `verifier-t6/final/label_probe_after.log`、`label_probe_responsive.log`、`fund-hhi-label-1440-after.png` |

### 三、逐项关闭状态（Standards 4 + Spec 5）

| 发现 | 轴 | 最终状态 | 独立证据/说明 |
| --- | --- | --- | --- |
| 配置写接口权限过宽；写挂载/安全文档 | Standards | **关闭** | API 矩阵 36/36：`trusted_proxy` 需真实 peer+内部令牌+独立写口令会话，401/403 细分，缺/错/过期租约不触发 refresh/不写配置，未知写路由 fail-closed；`local` 仅回环可用，`off` 全部写（含 watchlist）403。真实 Chromium 验证 401/403/过期重认证、off 隐藏编辑/禁用刷新。两份 compose 的 `config` 目录均 RW，`verify_deploy_ops` 78/78，`deploy/.env.example` 无公开默认值，README 迁移与挂载一致。 |
| README/CHANGELOG/API/ACCEPTANCE 与现状失真 | Standards | **关闭** | 资源串全 `?v=0.3.3`（HTML 扫描无其它版本）；README 端口/挂载/写权限/迁移/测试说明与实现一致；CHANGELOG `[0.3.3]` 分类齐全；`docs/API_CONTRACT.md` 含 `config`/`fund_lookup`/`write_policy`/`write_session`/`config_revision`；`docs/ACCEPTANCE.md` 顶部明确历史口径，现行表不再宣称默认弱口令通过。`verify_deploy_ops` 文档静态断言通过。 |
| 编辑器悄悄固化自动指数与并发覆盖 | Spec §1 | **关闭** | `test_longterm_editor` 114/114：自动基金保存后不写 `index`/`index_code`；手动覆盖保留；恢复自动删除两字段；GET 返回 `config_revision`/`ETag`；PUT 缺/旧/双头不一致 409 且磁盘不变、422 不覆盖、损坏旧文件不盲覆盖；真实 Chromium 编辑保存、取消、409 保草稿不自动刷新、更新修订号。 |
| 基金层 HHI 与直接口径 coverage 分母错算 | Spec §2 | **关闭**（含文案阻断项修复） | 手算 B1：50/30/20 且 20% 无映射 → `fund_hhi=0.38`、`index_hhi=0.5312`、`effective_n=1.88`、指数覆盖 80%，`fund_hhi_basis=configured_weight_funds`、`fund_hhi_coverage_pct=100`、`fund_count=3`、`resolved_fund_count=2`；B2 首只不可信 → 指数 HHI=1、覆盖 30%、基金 HHI 仍 0.38；B3 全无映射 r=0 → 指数层 null/unavailable、基金层 0.38；50/50+不可信 50（权重 1/4、1/4、1/2）→ 不同指数 `fund_hhi=0.375`/`index_hhi=0.5`，同指数 `index_hhi=1`；仅一只不可信 → `fund_hhi=1`、覆盖 100%。coverage：A 50/30/20 无份额 → configured=3/covered=0/eligible=1/missing=[000478]/排除两只（不可信+主动未设参考）；独立复算 `repro_coverage.py` 两只均缺序列 → configured=2/covered=2/eligible=2/missing=[]；`repro_coverage_out_of_scope.py` 三只均存序列但一只不可信 → configured=3/covered=3/eligible=2/missing=[]/not_in_direct_scope=[588000 METADATA_MISSING]。**阻断项关闭**：`web/longterm.js:935` 修复前副文「Σ 基金权重²（含未识别）」违反 §2.1；修复后真实 Chromium 读取到标题「基金层 HHI（配置权重，含全部基金）」与副文「Σ 配置权重²；未纳入基金也参与」，值 0.520，证据见上表。 |
| 刷新指纹失配时未报 CACHE_CARRIED | Spec §3 | **关闭** | 独立复现 `repro_carried.py`：`danjuan.pe_history[000905]`、`danjuan.pb_history[000300]` 在用旧值不再 KeyError，返回规范 `{partition,key,carried_from,reason,used_for}`；`repro_treasury.py` 整块 `key="-"` 正常；`repro_api_valuation_keys.py` 估值对象无内部下划线字段，三条 carried 同时进入 `meta.market_cache.carried` 与 `CACHE_CARRIED` 消息。`test_longterm` R1–R18 覆盖失败沿用/配置失配并存/过期/未使用键不误报。 |
| 阶段资金面主次/摘要错误 | Spec §4 | **关闭** | `test_longterm` 30 组覆盖 onsite/offsite/mixed/unknown 与混合双可读/无代理/无直接/双无；T8 修复后 `flows.presentation.basis="mixed"`、`primary="mixed"`、`proxy_role="mixed_reference"`、`direct_role="independent"`、`summary_key="mixed_proxy_reference"`（代理不可读 `no_flow_data`+原因），原始 `coverage`/`etf_proxy` 保留独立；前端摘要区分总快照/有效完整单日/20 日有效数，缺省 policy 与 judgment 默认阈值来源分列（`test_longterm` policy 状态与 presentation 用例通过）。 |
| 判断颜色与 method 展示 | Spec §5 | **关闭** | 静态检查 `JUDGMENT_TIER_TONE` 映射 `low/neutral/high/insufficient` 到 `tier-low/tier-neutral/tier-high/tier-insufficient`；CSS 使用独立中性色变量 `--lt-judge-low/#245b78`、`--lt-judge-high/#633f88`（暗色 `#a6cee4`/`#ddc9f0`），不借用涨跌红绿；`method` 在各卡可见、`details` 默认 `open`，缺失显示「方法未返回」；API `judgment.method`/`method_ids`/子块 `method` 齐全且无颜色/买卖字段（`test_longterm` 断言）。 |
| 资金/刷新键格式重复 | Spec §6 | **关闭** | 后端 `format_carried_key` 为唯一格式化器，前端 `web/carried.js` 暴露 `window.NTDCarried` 并被 `web/longterm.js` 顶部解构，通知/摘要/复制共用 `carriedLine`；`test_longterm_editor` 断言整块 `csindex.valuation`、子项 `csindex.pe_history[000300]`/`funds[510300]`、非法/旧格式 `source_error`。 |
| 编辑器测试依赖真实运行期缓存 | Standards | **关闭** | `scripts/test_longterm_editor.py` 顶部声明全部数据为临时目录合成夹具；代码将 `CONFIG_PATH`/`MARKET_CACHE_PATH`/`QUANT_CONFIG_PATH`/`DB_PATH` 指向临时路径，刷新用桩；本轮在无真实运行期缓存参与下 114/114 通过，`test_longterm` 只读守卫通过。 |
| F4（复验新发现）Caddy 长期台 `header_up` delete 抵消内部令牌 set | 部署/集成 | **关闭** | 本轮独立重跑真实 Caddy 2.8 探针（当前 `deploy/Caddyfile` 与 standalone 内联 Caddyfile 提取副本）：长期台上游收到 `X-Longterm-Proxy-Token=t6-audit-internal-token`（客户端伪造 `forged-token` 被覆盖）、写口令/写会话头透传；公共路径无任何 `X-Longterm-*`。证据 `verifier-t6/final/caddy-probe/{deploy-current,standalone-current}.{log,json}`。 |
| 合规与前端注释 | Spec/AGENTS | **通过** | `test_longterm` 对 `judgment`/`discipline` 禁用词 0 命中；前端 JS/CSS/HTML 注释扫描中文注释 0。 |

### 四、真实运行基线（最终复验后，未变）

- `data/longterm_market.json`：456036 bytes，mtime `2026-12-16 17:16:02.917`，SHA-256 `6064AA27370F7B9C4D4057A19367BB15CE7706C54222D0F3D18115D654AF8866`；`fetched_at=2026-12-16T16:28:16+08:00`，`config_fingerprint=638fecdafb37e5edda113aec3c0d732a69259e3863849c9c14a7e2e9986cd74e`，funds=7、errors=[]、not_covered=[]。
- `data/longterm_refresh_status.json` 不存在；`data/`、`config/` 无 `.lock`/`.tmp`/`.building`。
- `data/dashboard.db`：7704576 bytes，mtime `2026-12-16 13:03:51.619`，SHA-256 `002A15EAA9CB5FA9C71A13D06571BECD2EFA59766F6BB570F29A05895E8E00E4`。
- `data/dashboard.db-wal`：7766232 bytes，mtime `2026-12-16 16:28:15.983`，SHA-256 `3BEFB651049C9457433FB29075C2CB1F93DB4003C7AEBDC1CC9AD21BF463E1CD`。
- `data/dashboard.db-shm`：32768 bytes，SHA-256 `435D947FB7209843594EDE6702A03894314BE562AEAAB7E1843ED34513DC9344`（哈希一致；仅 mtime 因只读打开变化）。
- `config/funds.json`：470 bytes，mtime `2026-12-16 17:16:02.916`，SHA-256 `296D7D5E06D84FD8ED3AE8EB63C6DA9D8608CA3502BB7696332A0C3DDEEA4EDD`。
- `deploy/.env`：185 bytes，mtime `2026-12-15 10:53:43.401`，SHA-256 `F6A6D7273EB7FD5B163BC2876F81BFD3D76CA4C431493707754749D057A81300`（未打印内容）；项目根无 `.env`。
- 部署文件：`deploy/docker-compose.yml` SHA-256 `CF7B2D2A62422999AA54E756E7AF143591709914EB1CC2C40D536581B9DB22D1`；`docker-compose.standalone.yml` SHA-256 `5396F8727650F393A7C8AD45F79C1DEB0294F5D28D8B75E48DF7F3982CDB98B9`；`deploy/Caddyfile` SHA-256 `1ED4B5B2CAB0582B53C176E59A73FA9A5DA98672D35A7AE3FBBF2EEAA20C2370`（1922 bytes，占位符无硬编码哈希）。
- `web/longterm.js`（含文案修复）：224274 bytes，mtime `2026-12-17 18:17:17.716`，SHA-256 `C1E77F50B3BC73E874F42895EFEDD066AF9E6216B1CF6F05BF4A71B6868BD3D5`。
- 证据：`verifier-t6/final/baseline-final-rerun.json`。

### 五、清理与隔离

- 四服务已停止（本轮 PID 41556/67456/50308/68944）；8776–8779、8785/8786、18996/18997 无监听；无 python 进程、无本 harness chromium 残留；`runtime-*` 无 lock/tmp/status。
- 隔离夹具 `isolated_server.py` 将 `CONFIG_PATH`/`MARKET_CACHE_PATH`/`QUANT_CONFIG_PATH`/`DB_PATH` 等全部重定向到临时 `runtime-*`，刷新替换为仅写日志的 `fake_run_refresh` 桩，无外呼；Caddy 探针只连临时 stub 上游。全程未读取或改写真实 `.env` 内容，未修改 `data/dashboard.db` 或真实配置/缓存。
- 非阻断观察（保留，不在通过后改产品）：`web/longterm.js` writeFailure 重复 401/403 分支导致 `WRITE_DISABLED`/`WRITE_AUTH_FAILED` 细分文案不可达（通用提示仍正确）；顶部刷新取消时抽屉关闭无可见 toast。见 `docs/REVIEW_FIX2_T9.md` §6。

### 六、未验证/限制

- 未触发真实外部 refresh，未验证真实上游网络与真实缓存写入；`test_longterm` 真实库样例按设计 SKIP。
- 未启动完整真实 app + 真实 Caddy + 真实 `.env` 的端到端部署；真实 Caddy 2.8 仅做头注入/透传/剥离探针，应用层与页面链路在隔离 HTTP/Chromium 夹具中验证。
