# 变更记录

格式参考 Keep a Changelog；分类固定为 新增 / 变更 / 修复 / 移除 / 安全。

## [未发布]

### 新增

- **运行期间的历史快照**：主看板和长期台各增「历史快照」入口和四条只读查询接口（见 `docs/API_CONTRACT.md` §14）。默认读取成功后保存当时的持仓、规则、原结论、数据时点、来源及缺口；结果变化才追加，失败不覆盖。选择历史后关闭列表仍可查看原读数，顶部保留只读条和保存时间；返回当前才恢复实时轮询及编辑。仅保留当前运行期，不承诺停服或重启后恢复，现有配置和行情库无需迁移。

### 修复

- **长期台只读入口与修订标签**：`off` 或尚未确认写权限时，轮询中的刷新按钮更新不再覆盖 `web/longterm.js` 对「编辑持仓」的隐藏控制，按钮保持不可见且不可点击；本机/可信入口恢复可用时仍由实际权限决定。保存成功后立即同步显示的 `config_revision` 再刷新列表，避免抽屉先重绘时用户读到旧修订号；授权失败仍保留草稿与原版本。静态版本串为 `?v=0.4.0`，配套只读页面回归不访问运行期数据。
- **隔离排序与运行文件校验**：部署静态断言随 0.4.0 的引用更新；`scripts/test_longterm_readonly.py` 提供首读之后和手机视口的不可用状态回归，与真实数据无写入关联。历史验收中的旧版本快照和运行数据保护基线不改写，不表示当前缓存摘要与原保护快照相同。
- **桌面与手机排版**：主看板的图表列允许收缩并在重绘后同步画布尺寸，让窄窗折线和柱图留在各自卡片内，不再把页面横向撑开；面板说明的目录自动换行，复盘指标允许换行，宽数据表只在自身容器内滚动。长期台的代理走势图随宿主宽度缩放并限制画布宽度，保留报告表格内部的横向滚动；空态正常渲染，不误报 `saved is not defined`，也不沿用上一份数据的风险曲线。保留既有主题、图表高度和卡片布局，不涉及数据接口或历史结论。

### 变更

- **从旧版首次启动缺少历史目录**：挂载的数据卷可能只有旧版数据而没有 `data/history/`；首次采集或读取时自动创建快照目录，再建立本次运行的独立索引。无需手工建目录、放宽挂载权限或迁移旧数据；原有重启后不承诺保留历史的行为不变。
- **历史回看的读取入口与界面状态**：主看板显示历史时点的顶部读数，长期台隐藏普通编辑并在只读历史模式显示禁用的「只读回看」按钮。空配置与另一份快照之间切换、返回实时后，保留对应的只读条和原始数据；恢复当前时显示重读后的持仓与规则。只读查看不清空当前持仓或启动刷新；重启后的留存范围仍不承诺恢复。
- **部署启动与环境文件**：`deploy/up.ps1`、`deploy/up.sh` 生成的入口、写口令与代理令牌只用于所选部署；带 `deploy/` 的留存项目读取 `deploy/.env`，项目根独立 Compose 读取同目录 `.env` 并显式传 `--env-file`。启动及健康检查反馈与实际部署地址一致：留存项目 `8080`，独立 Compose `18880`；容器内 `SITE_ADDRESS=:8080` 不变。无需修改旧口令或把独立部署搬回 `deploy/`。
- **缓存指纹与刷新计划**：长期台由同一次可信基金解析生成有效映射、缓存指纹和刷新索引清单；未纳入的基金或旧展示值不再改变匹配判断。指纹前缀升为 `lm-config-v3:`，`schema_version` 仍为 2；指纹同时反映权重语义（空白等权与显式等权、同比例缩放）与生效的规则目标／阈值，仅改这类内容也会提示配置已变；不判断用户真实持仓金额。旧 `lm-config-v2`/更早缓存仍可展示，但配置失配，升级后第一次配置匹配需刷新；详见 `docs/API_CONTRACT.md` §13.5。

### 修复

- **配置冲突原因可判定**：`PUT /api/longterm/config` 的 409 统一返回 `reason`（`missing` / `stale` / `mismatch`）、最新 `config_revision`、最新可读 `config` 与 `indexes`；非法外部编辑只给 `config=null`，不自动写回草稿或把过期 token 当成功。`docs/API_CONTRACT.md` §13.6 已同步契约。
- **交付自检一致性**：清除 `web/longterm.js`、`scripts/test_longterm_reload.cjs` 中残留的中文注释，去除 `scripts/verify_deploy_ops.py` 重复导入。历史验收报告中的 30 组为当时快照；当前 `test_longterm.py` 为 31 组，以 README 与脚本为准，不改写历史记录。
- **刷新后重载反馈**：长期台先报告本次刷新任务的结果，再分开报告页面重读是否成功；总览响应、结构校验、渲染失败时不吞掉错误，不覆盖旧摘要，也不能保留上一条「刷新完成」提示误导本次重读。未保存到新缓存的刷新失败仍不显示成功；重试不会自动重复写入或刷新。
- **同比例权重的指纹等价**：长期台配置归一化改为按十进制原值约分，`0.2:0.3` 与 `0.02:0.03` 等不同小数位的等价权重、目标权重归一后产生相同指纹；配置校验与未哈希输出不变，极端跨度以限定精度处理。
- **自动部署与历史份额测试隔离**：部署脚本回归在临时副本中实际执行原脚本，以假 Docker 记录调用并用只读 `compose config` 验证所选变量；不再只检查替代回显。份额测试只用合成夹具并自动清理临时数据库；编辑器自选接口用例共用桩上下文，不访问真实运行数据。
- **写授权反馈**：长期台 `web/longterm.js` 移除 `writeFailure` 中重复的 401/403 早退分支，恢复 `WRITE_DISABLED`、`WRITE_AUTH_FAILED` 与其他写会话失效原因的独立提示；顶部刷新被取消时，在抽屉关闭的情况下也显示可见 toast，明确未执行刷新。401/403 重新验证、取消后不自动续行及草稿保留行为不变，无配置迁移。
- **未纳入有效计划的基金不再制造假刷新记录**：`ingest/longterm_refresh.py` 对不在本次可信映射清单内的基金直接跳过，不请求 F10 重仓、不沿用其旧重仓、不写 `errors`/`not_covered`；无有效映射时不请求指数级数据，摘要「基金重仓」分母仍按配置基金数展示。这是刷新范围收窄，不把未抓取伪造成成功。
- **重载回滚与草稿保护**：修复 `web/longterm.js` 的 `vm.abort` 从不含 `prior` 的失败记录解构导致回滚抛错、旧数据无法恢复的问题；现在从 `vm.pending.prior` 取回滚基线。编辑抽屉可见时刷新完成不自动重读旧数据覆盖草稿，toast 明确「旧读数仍保留，关闭编辑或等待加载后手动重试」，不再说「正在重新加载」。

## [0.3.3] - 2026-12-17

### 新增

- **长期台应用层写闸门与短期会话**：`LONGTERM_WRITE_POLICY` 支持 `local`（缺省、仅真实回环 peer + loopback Host）、`trusted_proxy`（固定 Caddy 对端 + 内部令牌 + 独立写口令会话）和 `off`（只读）。新增 `GET /api/longterm/write_policy`、`POST /api/longterm/write_session`；后者返回仅存本页面/进程内存的 `lease`、`expires_in`（300 秒）和头名。长期台配置保存与刷新统一过闸门；`401 WRITE_AUTH_FAILED`、`403 WRITE_DISABLED / WRITE_FORBIDDEN / WRITE_SESSION_INVALID` 与配置修订冲突的 409 分开。部署需独立 `LONGTERM_WRITE_PASSWORD`、随机 `LONGTERM_PROXY_TOKEN` 和明确的实际 `LONGTERM_TRUSTED_PROXY_IPS`。
- **编辑器自动/手动分存与修订协议**：`GET /config` 返回稳定 `config_revision`（文件摘要，不是 `version:1`）、`ETag` 和只读 `resolution[]`；`PUT` 要带当前 `config_revision` 或兼容的 `If-Match`，锁内比较后原子替换，写失败不产生半份配置或已保存的假象。乱填/缺/旧版本或缺两者、正文和头不一致为 409，非法数据 422。手动 `index`/`index_code` 不因改权重被删除，显式恢复自动才移除该条字段；失败保留页面草稿供核对差异或导出，不自动拿最新修订号盲写。
- **可追溯读口径与摘要**：重叠沿用记录统一保留 `partition` + `key`（整块 `key="-"`，子项保持原始键），用于 `meta.market_cache.carried[]`、通知与共享复制摘要；不把 `csindex.valuation` 拆成子项或改写原缓存。`meta.market_cache.carried[]` 只回答实际使用的旧值（`reason`、`used_for`、原 `carried_from`），`CACHE_CARRIED` 独立于指纹失配、范围过滤和过期提示。`flows.presentation` 提供按配置角色区分的主次/复核模板，`judgment.method_ids` / `notes` 及每卡 `method` 便于追溯实际规则方法。
- **部署验证**：`scripts/verify_deploy_ops.py` 覆盖双部署、启动守卫、只读权限探针和临时输入生成；独立的 `scripts/test_share_history.py` 覆盖份额回灌，`scripts/test_longterm_editor.py` 使用临时合成数据回归写权限与配置冲突。运行期数据、真实配置与 `/api/longterm/refresh` 不用于自动回归测试。

### 变更

- 前端静态资源版本查询串统一 `?v=0.3.3`。编辑器显式区分「配置：自动/手动参考指数/待解析」和当前展示来源，恢复自动是主动清除动作；会话过期/409 只改会话或保存状态，不清空草稿。保存成功才更新修订号，刷新按钮与保存都走能力判断；不再标成「上次刷新成功」来掩盖旧缓存。
- `flows.coverage.configured/total` 始终为已配置基金全集；`covered` / `with_share_series` / `eligible` 分开，无份额与不在直接范围各有原因。直接资金面呈现（`onsite`/`offsite`/`mixed`/`unknown`）不改原始读数或让两口径相加；混合持仓 `basis="mixed"`，`primary="mixed"` 或 `proxy_role="supplementary"` 等按冻结枚举，代理不可读如实标 `no_flow_data` 与原因，不宣称标量胜者。有效完整单日、日历快照、最近窗口实际可用日分别标注，合计不完整时不补 0。
- 判断卡与 chip 用独立的中性判断配色/文字，不再借用涨跌红绿；默认展开方法和实际 `v.method`，缺失不借用固定方法名。摘要按实际自设字段与默认阈值来源分别描述，缺省判断阈值不等于有自设规则；托底阈值仍来自 `quant/config.json`，不与纪律 policy 混为一个设置。
- Docker 部署以 Caddy 固定内网地址连接应用；只有长期台路径用 `header_up` set 覆盖并注入受信内部令牌（不先 delete 同名头，否则会抵消注入），同时透传写口令/写会话头供应用校验；其他路径剥离三组 `X-Longterm-*` 头。入口口令、长期台写口令与网关令牌相互独立。Compose 默认对未填写的应用写策略保持只读的缺省，新的启动脚本使用可信代理；旧模型不接受无配置升级为可写。

### 修复

- **基金 HHI 与直接口径覆盖分母**：`exposure.concentration.fund_hhi` 覆盖全部配置基金权重（即使指数未解析也参与），`fund_hhi_coverage_pct=100` 与 `fund_hhi_basis="configured_weight_funds"` 明示，`fund_count` / `resolved_fund_count` 分列；`index_hhi=Σp²` 只对已解析权重归一，`effective_n` 也按该层定义，r=0 只让指数层 unavailable，不抹去基金层。直接口径的 `configured/total` 用配置全集，`missing` 仅列在范围且有映射但缺份额者；不在范围及 `SHARE_COVERAGE_PARTIAL` 的归因不再混淆。
- **沿用旧缓存读取与覆盖计数**：修复 `_build_valuation` 提前剥离内部沿用标记导致 `danjuan.pe_history`/`pb_history` 与 `treasury` 实际沿用旧值时 `KeyError`，内部标记改为沿用判定后再剥离、不进入 API；直接口径 `covered`/`with_share_series`/`with_latest_interval` 改为全部配置基金中本地份额序列存在数 `|A|`，`missing` 仍仅列 `S\A`，`not_in_direct_scope` 与覆盖文案按实际缺份额分层。
- **Caddy 长期台写授权头**：`deploy/Caddyfile` 与 `docker-compose.standalone.yml` 的 `/api/longterm*` 不再剥离 `X-Longterm-Write-Password`/`X-Longterm-Write-Session`，内部 `X-Longterm-Proxy-Token` 只 set（覆盖客户端伪造值，不再同块 delete 抵消注入）；其他路径仍剥离三组头。`scripts/verify_deploy_ops.py` 分别校验两份配置，防止再次固化错误的剥头/注入行为。
- **刷新实际沿用与配置失配并存**：读取时确认用于当前结果中的旧值才标 `CACHE_CARRIED`，未使用键、已移除基金/指数与新键缺失不误报；旧值保持原时点，过期可同时报 `CACHE_STALE`。键展示统一由二字段的共享格式化器生成，在通知、UI 与摘录不重复拼接或把旧显示串回解。
- **阶段资金面主次、摘要**：纯场外以 ETF 指数代理为主要可读参考，纯场内以直接为主，混合分别显示（`basis="mixed"`），无场外证据只标未知/代理参考；独立直接明细不被代理空值盖住。摘要/直接覆盖用自身分母和有效单日计数，不写默认阈值而称「用户已设」，判断命中仅陈述规则状态，不构成投资建议。
- **重建保留已累计份额**：`ingest/build_db.py` 写入新库的顺序改为静态份额优先 → 从旧库只读回灌 `etf_share`（`INSERT OR IGNORE`）→ 收盘快照追加（仍跳过当日 15:05 前写收盘份额）。`--offline` 同样回灌；旧库缺失/空/无表兼容，旧库不可读抛出 `ShareCarryError` 并中止替换以保护旧库。`meta` 增加 `share_carried_rows` 与 `share_carry_skipped_rows`，保留静态/收盘计数；避免交易日重建后既有净申赎退回旧快照。
- **移动端排版溢出**：主看板复盘卡片在窄屏下「今日亮点」改为两行自适应网格，方向标签（同向 / 方向相反）与净买入不再被卡片右边界裁切；触发指数多值、分项说明与图表图注在窄屏自动换行，320px 下页面不再横向溢出（`web/styles.css`）。
- **写授权弹层与自动续行**：修复 `trusted_proxy` 下顶部「刷新长期数据」或编辑持仓首次保存时授权提示不可见、刚输入口令被清空、非重试路径移除输入导致失焦报错、`sessionPromise` 永久卡住、授权成功不续行、关闭弹层访问不存在节点等问题；错误口令留弹层提示且不落盘不刷新，正确口令仅存页面内存换取短期租约后自动继续原操作，保存 401/403 或非授权失败后恢复可重试草稿状态（`web/longterm.js`）。
- README、API_CONTRACT、ACCEPTANCE 同步版本号、编辑接口、写权限、金额口径、`flows.presentation` 与 `judgment` 方法、口径变化和部署限制，移除无依据的默认口令/离线只读/虚构构建说明。

### 安全

- **长期台写入不再凭入口 BasicAuth 放行**。默认本机策略不向外网或代理来源授予写权；代理模式的直接 8770 也不能按来源自报头冒充 Caddy。Caddy 反代在长期台路径只 set 覆盖客户端伪造的内部令牌，长期台写口令/写会话头透传应用校验；应用核对实际 TCP peer 与令牌。缺失独立写口令或 `off` 时拒绝长期台写入，不回退到 BasicAuth；只读与写失败不抹掉旧草稿和已确认的最新修订，409/422 等非授权错误不会降级成可写。普通自选保存兼容沿用入口 BasicAuth，**不并入长期台独立写会话**（残余风险，后续独立审查）；`off` 明确是整站只读，拒绝包括自选在内的所有非只读请求。
- **部署校验脚本不再改写源 Caddyfile**：`scripts/verify_deploy_ops.py` 的 `test_caddyfile()` 改为只读 `deploy/Caddyfile`、把替换哈希后的校验文本写入临时副本，并断言源文件校验前后字节不变；源文件保持 `{$BASIC_AUTH_USER} {$BASIC_AUTH_HASH}` 占位符，禁止硬编码测试口令哈希。
- 上线前按 README 的“写入权限与部署迁移”保留旧入口及配置，为原部署增配秘密、确认固定 Docker 对端并保证 config 挂载 RW（`../config:/app/config` / `./config:/app/config`，不是 `:ro`）。脚本新建 env 分角色生成随机凭据、不回显；先前强入口口令兼容保留，已有 env 不改、不覆盖，缺项提示手动补约定变量。HTTP 明文口令仅作角色隔离，跨网应使用 HTTPS。
- **已丢失的历史份额不会因升级恢复**：本地 2026-12-17 缺陷修复前的运行库有 387 条份额历史（到 12-14 的静态快照 360 条与 12-16 的收盘快照 27 条），12-15 缺损需真实备份或源端重新采集确认，不能伪造。0.3.3 起仅保证后续重建保留旧已累计历史；继续在收盘后使用 `backup_db.py` 保留备份。

## [0.3.2] - 2026-12-16

### 新增

- **长期持有台页面内「编辑持仓」抽屉**：在 `web/longterm.html` 顶部新增「编辑持仓」按钮；可添加/移除基金、修改相对权重、为自动识别不了或主动基金选择跟踪/参考指数；输入 6 位代码「查询」调用天天基金 F10 返回名称/类型/跟踪指数；保存后写回 `config/funds.json` 并自动刷新长期数据。无需手动改 JSON。
- 后端接口（`server/longterm.py`）：`GET/PUT /api/longterm/config`（校验后原子写配置，只保留声明字段，清 overview 缓存）、`GET /api/longterm/fund_lookup?code=`（F10 查询，主动基金返回 active，无有效简称/类型 404，上游失败 502）；新增 `scripts/test_longterm_editor.py`（28 项，临时目录，不触碰运行期配置/数据库）。
- 静态资源版本查询串统一升至 `?v=0.3.2`（`index.html`、`glossary.html`、`longterm.html`）。

### 修复

- 长期台空态引导更新：第 1 步优先提示用「编辑持仓」直接添加基金，不再要求复制/手改 JSON；同步更新 README、glossary 与 `web/longterm.css` 编辑抽屉样式。

## [0.3.1] - 2026-12-16

### 新增

- **长期持有参考台「判断支持」`judgment`**（`server/longterm.py`、`web/longterm.js`、`web/longterm.html`、`web/longterm.css`、`docs/LONGTERM_SPEC.md`、`docs/API_CONTRACT.md` §13.2、`scripts/test_longterm.py`；纯新增，无破坏性变更）：
  - `GET /api/longterm/overview`（别名 `GET /api/longterm`）新增顶层 `judgment`：`disclaimer`、`method`（valuation / concentration / rebalance_review 的固定算法说明）、`thresholds`（5 个阈值生效值与 `source: default|policy`）、`valuation[]`（逐指数按 PE/PB 历史分位：≤ low 偏低、≥ high 偏高、其余中性；按 偏低 −1 / 中性 0 / 偏高 +1 求和，和 ≤ −1 偏低、0 中性、≥ +1 偏高，全缺 `insufficient`；缺失指标不参与、不按 0 或 50 代入）、`concentration`（`normal` / `elevated` / `unevaluated`；按单指数重复暴露、Top1、Top3 阈值触发并给 `triggers`；部分覆盖标 `partial_coverage` 并给 `JUDGMENT_COVERAGE_PARTIAL`）、`rebalance_review`（逐指数五状态 `increase_review` / `decrease_review` / `none` / `not_configured_target` / `insufficient_data`：R1 高于自设目标达 `deviation_pp` 且估值偏高 → 降低敞口复核；R2 高于目标达阈值且集中度偏高 → 降低敞口复核；R3 低于目标达阈值、估值偏低且集中度正常 → 增加敞口复核；其余不触发；含 `note`、`items[]`、`summary`）。`state="empty_config"` 时 `judgment=null`。
  - `policy` 新增 5 个可选阈值：`valuation_low_pct` / `valuation_high_pct`（默认 30 / 70，取值 0–100 且 low < high）、`duplicate_exposure_review_pct` / `top1_review_pct` / `top3_review_pct`（默认 50 / 50 / 80，取值 0 < v ≤ 100）。缺省或 `null` 按默认值并标 `source="default"`，显式合法值标 `source="policy"`；非数、布尔、NaN/Infinity、越界或交叉非法 → HTTP 422。`config.policy` 原样回显用户输入（未设置为 `null`，不注入默认值）；`policy.configured` 在 `targets` 非空或任一字段非 null 时为 `true`。
  - 前端新增「06 判断支持」区块（`#judgmentSec`）：展示三块结论、阈值条与来源、缺失/未评估/未配置/数据不足空态、固定 `disclaimer` 与方法说明；轮询刷新对 `ok=false, partial=true, cache_written=true` 提示「部分源失败，旧缓存已保留或缺口已标注」并重载总览，致命失败不重复拼接错误前缀；通知区按 `meta.market_cache.carried` 显示「沿用旧缓存明细」。
- **公共主题模块 `web/theme.js`**（经典脚本，`window.NTDTheme`）：`web/app.js`、`web/glossary.html`、`web/longterm.js` / `web/longterm.html` 复用同一套主题模式读写、应用与切换逻辑；`localStorage` 不可用或被拒绝时回退内存态与跟随系统，不因存储异常报错。
- **规范指数注册表 `ingest/indices.py`**：集中 13 个监测指数 + 上证综指 `000001` 基准（共 14 个）的代码、名称、别名、风格、解析与猜测；`ingest/watchlist.py`、`ingest/build_db.py`、`server/app.py`、`server/longterm.py` 统一引用，删除各处重复的映射/猜测表。

### 变更

- **长期台刷新状态、元数据与错误结构修订**（`server/longterm.py`、`ingest/longterm_sources.py`、`ingest/longterm_refresh.py`、`docs/LONGTERM_SPEC.md`、`docs/API_CONTRACT.md`、`docs/DATA_SOURCE.md`、`docs/ALGORITHM.md`、新增 `docs/REVIEW_FIX_SPEC.md`）：
  - 刷新状态对象 `{ok, partial, cache_written, errors_count, message, ...}` 语义：`ok` 表示无失败项。全量成功 `ok=true, partial=false, cache_written=true, errors_count=0`；部分失败但缓存已原子写入 `ok=false, partial=true, cache_written=true, errors_count=N`；致命失败 `ok=false, partial=false, cache_written=false`（提示「刷新失败：…（旧缓存保留）」）。摘要各项成功计数只计本次真正成功的条数（沿用旧缓存、失败、合法未覆盖均不计）；CLI `python -m ingest.longterm_refresh` 有任一处失败即退出码 1（stdout 仍打印摘要）。
  - 缓存 `errors[]` 元素新增 `category`（`transport` / `empty_response` / `invalid_json` / `rate_limited` / `business_code` / `invalid_structure` / `invalid_value` / `invalid_metadata` / `unresolved_index`）与 `carried`；新增缓存 `not_covered[]`（合法未覆盖：不沿用旧键、不写 `errors`、不影响 `ok`）；`carried_from` 保留最初成功时间（市场数据取原 `as_of`、F10 持仓取原 `report_date`、F10 元数据取原 `fetched_at`）。
  - 读取侧 `meta.market_cache.carried[]`（`{partition, key, carried_from}`）非空时顶层新增 `CACHE_CARRIED`（warn）；沿用值的 `as_of`/`report_date`/`fetched_at` 保持原始时间。
  - 前端主看板头栏会话状态收敛：跨午休/收盘/恢复边界时顶部市场状态与「休市暂停」同源（`/api/meta` 状态滞后时按本地北京时间会话态推断并标注）；初次加载跨会话边界时在 ticker 启动前按本地态重渲染头部，旧会话 `meta` 触发一次补刷新；整分刷新、隐藏唤醒、刷新在途跨边界行为保持。
  - 后端规范：`server/longterm.py`、`server/app.py`、`scripts/backup_db.py`、`scripts/smoke_api.py` 等补齐中文 docstring/关键注释；`server/longterm.py` 抽出共享资金面助手（`_flow_intervals` / `_flow_cumulative` / `_flow_streak` / `_latest_trust` / `_topup_summary` / `_with_latest_interval` / `_flow_sum_on` / `_window_flow_sum` / `_breadth_counts`）供直接口径与 ETF 代理口径共用，输出不变。
  - 静态资源版本查询串统一为 `0.3.1`（`web/index.html`、`web/glossary.html`、`web/longterm.html`）；`web/glossary.html` 同步判断支持、沿用旧缓存与主题说明；`README.md` 同步判断支持、配置字段、刷新语义、部署口令与端口；`scripts/test_longterm.py` 当前默认离线 **29 组**用例全部通过（`--live` 另加 1 组在线 F10 实测）。
- **部署示例配置与文档**：`deploy/Dockerfile` 将 `config/funds.example.json` 打入镜像 `config/` 并以 `deploy/funds.example.json` 作为种子模板；`.dockerignore` 改为 `config/*` + `!config/funds.example.json` 放行示例；`deploy/entrypoint.sh` 首次启动把示例补齐到空的 `/app/config` 挂载目录（不覆盖已有文件，不自动创建 `config/funds.json`）。`README.md` 修正单文件部署端口为 18880、前端版本查询串为 `0.3.1` 并删除与无构建链现状不符的表述。

### 修复

- 修复前端主题切换在 `app.js` / `glossary.html` / `longterm.js` 三处重复维护、`localStorage` 抛错时主题初始化失败的问题（统一 `web/theme.js`）。
- 修复主看板顶部市场状态/倒计时在午休、收盘、恢复及初次加载跨会话边界时不同步的问题。
- 修复 `deploy/Dockerfile` 未包含 `config/funds.example.json`、用 compose 挂载空 `config/` 目录时页面空态指引无法直接复制示例的问题。
- 修正 `README.md` 与 `CHANGELOG.md` 失真：README 单文件部署端口（8080 → 18880）、静态资源版本（`?v=0.2.2` → `0.3.1`）、无构建链却要求「重新构建/这两处」递增以及默认口令说明；CHANGELOG 0.3.0 重复 `### 变更`、分类顺序与测试组数/接入描述。

### 移除

- 移除 compose / Caddy 启动链中的公开固定默认口令回退 `etf-dashboard`（含 `deploy/.env.example` 示例值），改为缺失、过短或仍为旧默认口令时拒绝启动。
- 移除 `server/app.py` 的指数猜测表及 `server/longterm.py`、`ingest/watchlist.py`、`ingest/build_db.py` 中重复的指数映射/别名表（统一引用 `ingest/indices.py`）；移除 `_build_flows` 与 `_build_etf_proxy` 重复的资金面计算代码（改为共享助手，输出精确一致）。

### 安全

- **BREAKING（部署，需迁移）**：`deploy/docker-compose.yml`、`docker-compose.standalone.yml` 的 caddy 不再以公开已知口令 `etf-dashboard` 作为 `BASIC_AUTH_PASSWORD` 默认值。未设置、少于 8 位或仍为旧默认口令时容器拒绝启动并打印指引；`deploy/up.ps1`、`deploy/up.sh` 首次运行生成随机口令（`etf-` + 10 位随机字母数字）写入 `deploy/.env`（`up.sh` 以 `umask 077` 创建），已有 `.env` 时只校验、不改写；caddy 启动命令只导出哈希环境变量，不回显口令、不写入镜像或日志。迁移：升级前在 `deploy/.env`（单文件部署为同目录 `.env`）设置至少 8 位随机强口令后重启；开发时直接 `uvicorn` 的本地 8770 无鉴权用法不受影响。
- 修复元数据不可信仍被纳入聚合：仅 F10 缓存 `name` 有效且 `type` 可信才可得到 `mapping_mode`；否则 `mapping_mode=null`、`supported=false`、`status="degraded"`，不参与任何聚合，给 `METADATA_MISSING`（本地池回退 `METADATA_FALLBACK_LOCAL`，配置覆盖被忽略 `INDEX_OVERRIDE_IGNORED`）；无有效简称/类型的 F10 元数据不写入缓存。
- 修复未知指数误入聚合：仅规范指数注册表内代码可纳入；`index_code=999999` 等非注册表代码逐基金 HTTP 200 `unsupported` + `INDEX_UNSUPPORTED` + `mapping_mode=null`，不进入任何聚合与刷新 `needed_codes`；别名冲突（`INDEX_OVERRIDE_CONFLICT`）、只填无法解析的 `index`、`policy.targets` 未知 key 仍为 HTTP 422。
- 修复刷新业务失败被当成「未覆盖」并覆盖旧缓存：fetcher 仅在规范合法空时返回 `None`（记 `not_covered`），其余失败抛错；按分区/键保留有效旧值并标 `carried_from`，无有效旧值才留空；坏旧缓存（F10 无有效简称/类型、季报持仓值域异常）不沿用；本次成功的新数据不携带旧 `carried_from`；摘要只计本次成功。
- 修复 `version:null`（及字符串、浮点、布尔、其它值）被放行：`version` 缺省允许（归一化输出 1），出现时必须是整数 `1`，否则 HTTP 422。
- 判断支持保持合规边界：固定 `disclaimer`/`method`，文本经禁用词扫描（去固定免责短语「不构成投资建议」后 0 命中），只做公开数据事实归纳与用户自设阈值的规则触发，不预测收益、不输出交易指令。

## [0.3.0] - 2026-12-16

### 新增

- **长期持有参考台后端与数据层**（无破坏性变更，无需迁移；既有 `/api/*` 字段语义不变，`server/app.py` 接入 `longterm` 路由，其余对 `app.py` 的调整见 0.3.1 的统一注册表与注释补齐）：
  - 配置：`config/funds.json` 为用户运行期配置（已 gitignore；示例 `config/funds.example.json`）。支持只填 6 位基金代码自动解析名称/类型/跟踪指数（F10 缓存 → 本地 `etf_basic` + `meta.index_map` → 代码回退），支持手动 `name` / `index` / `index_code` 覆盖、可选 `weight`（全有或全无：全缺省等权、部分提供 422）、可选 `policy`（`targets` 归一化到 100%、`deviation_pp`、`drawdown_review_pct`；0.3.1 新增的 5 个判断阈值与 `judgment` 见 0.3.1）。JSON 语法或 schema 错误返回 422 中文原因；文件不存在或 `funds=[]` 返回 200 `state="empty_config"` 空态；单条元数据缺失/类型不支持按条降级为 `degraded`/`unsupported`，不阻塞其他条目。`config/watchlist.json` 全部行为保持不变。
  - 持仓穿透（`server/longterm.py`）：基金 → 指数/风格映射、指数暴露、风格分组（大盘/中小盘/成长/未分类，和为 100%）、同指数重复暴露、集中度（指数 HHI / 有效指数数 / Top1 / Top3 / 基金 HHI，部分覆盖标 `partial`）；股票级重叠分两套披露口径：指数前十大成分重叠（中证官网 `top10new`，未覆盖指数列 `uncovered_index_codes`）与基金季报前十大重仓重叠（天天基金 F10，占净值口径），均只给披露前十大口径的加权重叠下界。
  - 估值与赔率：PE(TTM) 中证官网优先（快照 `peg` / `indexCsiDsPe` 日频）→ 蛋卷 `pe` 回退；PB/股息率/ROE 蛋卷为主、PB/股息率可回退中证快照；ERP = 100/PE − 10 年期国债收益率（东财数据中心 `EMM00166466`，距 as_of 超 10 自然日视为缺失）；PE/PB/ERP 历史分位按近 10 日历年窗口自算并返回 `*_percentile_window`（start/end/sample_n/frequency）；股息率历史分位恒为 `null`；缺失字段返回 `null` + `missing[]` + 状态 `ok/partial/unavailable`，来源与 `*_as_of` 随字段返回。
  - 回撤与风险：只读 `index_daily` 计算各持有指数距 1/3 年高点回撤、全样本最大回撤（峰/谷/收复日）、200 日均线偏离、20/60/250 日已实现波动率；组合「指数代理」按实际权重合并指数、恒定权重每日再平衡、1000 起点，缺日线指数剔除并重新归一化（`partial` + `PROXY_PARTIAL`）；明确标注为指数代理、非用户真实基金账户收益。
  - 阶段资金面：只读 `etf_share` / `etf_daily` / `index_daily` 与现有 70% 份额可信度规则，输出 5/20 日累计净申赎（窗口内每个交易日都有效完整才给数值，否则 `null` + `insufficient_history`/`stale`，不拿已有天数相加冒充）、连续净申购天数、净申购广度、托底日时间线（阈值读 `quant/config.json:topup_threshold`，跨期 `bridged` 永不参与）、按指数资金流、风格相对强弱（价格口径等权组收益 vs 上证综指，5/20/60 日与排名），以及样本起止日、快照日数、单日区间数、覆盖缺口与 `SHARE_SAMPLE_SHORT` / `SHARE_GAP_BRIDGED` / `SHARE_COVERAGE_PARTIAL` / `SHARE_STALE` / `HISTORY_INSUFFICIENT` 等提示。
  - 纪律/再平衡提醒：按 `policy` 输出各持有指数偏离（pp）与容忍带触发状态（`triggered/ok/not_evaluated/not_configured`）、每只基金与组合代理距 1 年高点回撤是否触及自设复核阈值；未配置 `policy` 时全部为未配置状态；`message` 只陈述事实与用户自设规则状态，不生成买卖建议，并通过禁用词扫描。
  - 接口：`GET /api/longterm/overview`（别名 `GET /api/longterm`）、`POST /api/longterm/refresh`（后台刷新，文件锁互斥，返回 `started=false` 表示已有任务）、`GET /api/longterm/refresh/status`；总览进程内 30 秒 TTL，按 `config/funds.json`、`data/dashboard.db`（含 `-wal`）、`data/longterm_market.json` 的 mtime 立即失效；GET 请求不外呼。
  - 离线刷新：新增 `ingest/longterm_refresh.py`（`python -m ingest.longterm_refresh`，并发 ≤4、逐键容错、单源失败沿用旧缓存同一键并标 `carried_from` 与 `errors[]`、原子写 `data/longterm_market.json`、写刷新状态 `data/longterm_refresh_status.json`、文件锁 `data/longterm_market.json.lock`）与 `ingest/longterm_sources.py`（中证估值/PE 历史/前十大、蛋卷当前估值/PE-PB 周频历史、天天基金 F10 基本概况/季报重仓、东财 10Y 国债分页解析）。不写 `data/dashboard.db`。
  - 测试：新增只读测试脚本 `scripts/test_longterm.py`（初始 13 组用例：配置校验、别名/解析器、空配置、坏配置 422、仅代码解析与等权、目标偏离四状态与阈值边界、估值来源/分位/ERP/陈旧/不匹配/部分缺失、阶段资金样本短/stale/bridged/覆盖不全、刷新锁、真实库样例数值对账、生产库 sha256 前后一致与禁用词扫描；随后补充场外基金/主动基金代理、ETF 代理、F10 表头解析与值域校验、元数据可信、未知指数、刷新失败保留与判断支持用例，**当前共 29 组离线用例**全部通过，`--live` 另加 1 组在线 F10 实测）；`scripts/smoke_api.py` 增加长期台 overview 与 refresh status 只读冒烟。
  - 文档与忽略：`docs/API_CONTRACT.md` 新增 §13 长期持有参考台接口契约；`README.md` 补充长期台功能、配置说明（`config/funds.json`）、刷新命令、外部源域名/代理、已知问题与合规声明；`.gitignore` 追加 `config/funds.json`、`data/longterm_market.json`（及 `.tmp`/`.lock`、刷新状态文件）。


- **长期持有参考台前端页面与入口**（新增 `web/longterm.html`、`web/longterm.css`、`web/longterm.js`；更新 `web/index.html`、`web/glossary.html`；无破坏性变更，无需迁移）：
  - 新增「长期持有参考台」独立页面（`/static/longterm.html`，离线本地 ECharts）：① 我的持仓（基金配置清单与映射模式徽标、指数暴露、风格占比、同指数重复暴露、集中度、指数前十大与基金季报前十大重叠）；② 估值与赔率（PE/PB/股息率/ROE/ERP 与历史分位、来源与截止日、暂无估值降级）；③ 回撤与位置（距 1/3 年高点回撤、最大回撤、MA200 偏离、波动率与组合指数代理图）；④ 阶段资金面（直接口径配置基金 + 场内 ETF 指数代理口径 `flows.etf_proxy`：指数覆盖表、5/20 日累计、连续净申购、广度、托底日、日度柱与跨期桥接、按指数表、风格相对强弱、确定性摘要与复制）；⑤ 纪律与再平衡（自设规则状态、目标 vs 实际暴露、偏离与回撤复核或未配置引导）。所有代理读数显著标注「场内 ETF 份额代理，不代表场外基金真实申赎、非账户收益」与「参考指数代理，非真实持仓穿透或净值」。（0.3.1 新增 06 判断支持区块与公共主题模块 `web/theme.js`。）
  - 场外基金文案与状态：解析表新增「映射模式」列（`tracked_index` 按跟踪指数 / `manual_proxy` 参考指数代理 / 不参与聚合 / 未映射），场外 ETF 联接、普通场外指数、LOF、指数增强不再显示为不支持；主动基金未配置参考指数时保留原因与填写 `index` / `index_code` 的建议；单条降级只影响该条。空配置三步引导与「查看示例配置」同步为场外为主示例，并新增场外基金 / 主动基金 / 参考指数代理 FAQ（页内常驻与空态各一处）。
  - 状态与可用性：loading 骨架、空配置、422 配置校验失败、500 / 网络错误与重试、保留上次数据的重载失败提示、刷新成功 / 失败 / 轮询、部分降级与 `invalid_holdings` 值域校验忽略提示；深浅色主题（跟随系统 / 浅 / 深）、键盘可达与语义标签、1440 / 820 / 390 响应式无横向溢出、统一亿元 / 百分比 / 分位格式。
  - 入口与说明：主看板顶栏 `web/index.html` 在保留「自选管理」「面板说明」的同时新增「长期持有」入口（新标签打开 `/static/longterm.html`）；`web/glossary.html` 新增长期指标说明章节（配置与场外基金、映射模式、直接口径与场内 ETF 指数代理口径、纪律状态与禁用措辞说明）；各页面及静态资源的版本查询串统一为当前版本（0.3.0 发版时为 `?v=0.3.0`，0.3.1 起为 `?v=0.3.1`）。

### 变更

- **长期持有参考台支持场外相关基金与主动基金参考指数代理**（`server/longterm.py`、`config/funds.example.json`、`docs/LONGTERM_SPEC.md` v1.1、`docs/API_CONTRACT.md` §13、`README.md`、`scripts/test_longterm.py`、`scripts/fixtures/f10_jbgk_real.json`；无破坏性变更，既有 `/api/*` 不变）：
  - 类型口径：`type` 含「指数型-股票」的场内 ETF、场外 ETF 联接、普通场外指数、LOF、指数增强一律 `supported=true`、`mapping_mode="tracked_index"`，按跟踪指数口径参与暴露/重叠/估值/回撤/资金面/纪律聚合，不再因名称含「联接/LOF/增强」或非 ETF 而排除；场外/联接/增强/LOF 附 `INDEX_FUND_PROXY_CALIBER`（info）中性说明「按跟踪指数代理，非真实持仓穿透，也不代表基金净值」。
  - 主动基金：默认仍 `unsupported`、`mapping_mode=null`（`FUND_TYPE_UNSUPPORTED` 提示可手动填写参考指数）；若配置显式填写 `index`/`index_code` 且归一为已支持指数，则 `supported=true`、`mapping_mode="manual_proxy"`、`REFERENCE_INDEX_PROXY`（warn），按参考指数参与暴露/估值/回撤/目标偏离/组合代理，实际季报前十大重仓仍参与 `fund_top10` 重叠参考但不进入指数成分口径；手动参考指数不在已支持映射内 → 仍 `unsupported`（0.3.1 起改为 `FUND_TYPE_UNSUPPORTED` + `INDEX_UNSUPPORTED`，不再使用 `PROXY_INDEX_UNSUPPORTED`，见 0.3.1）。
  - `funds[]` 新增 `mapping_mode` 字段（`tracked_index`｜`manual_proxy`｜`null`）；新增 warning code：`INDEX_FUND_PROXY_CALIBER`、`REFERENCE_INDEX_PROXY`（`PROXY_INDEX_UNSUPPORTED` 已在 0.3.1 移除，见 0.3.1）。
  - 示例 `config/funds.example.json` 改为以场外相关基金为主：110020（易方达沪深300ETF联接A）、000961（天弘沪深300ETF联接A）、163407（兴全沪深300指数(LOF)A）、001548（天弘上证50ETF联接A）、110003（易方达上证50增强A）、000478（建信中证500指数增强A），保留 510300（场内 ETF）作对照；实测解析暴露 沪深300 55% / 上证50 25% / 中证500 20%，重复暴露 80%；policy 目标 45/25/30 → 偏离 +10/0/−10pp（触发/未触发/触发）。
  - 资金面覆盖提示：本地 `etf_share`/`etf_daily` 仅覆盖场内 ETF，场外基金会列入 `flows.coverage.missing`，按既有口径合计标记不完整（`net_flow_yi=null`）且不进入累计/托底/广度/连续天数；示例配置（场外为主）下资金面为「覆盖不全/样本不足」降级状态，页面需如实展示覆盖缺口而非 0。
  - 测试：补充场外指数基金映射与聚合、主动基金 `manual_proxy` 四种状态、真实库 + 示例配置检查；新增 `--live` 在线 F10 校验（当前用例总数见「新增」测试条）。F10 用真实响应摘录 fixture `scripts/fixtures/f10_jbgk_real.json`（110020/000961/163407/510300/001548/110003/000478/110022）。
- **长期持有参考台阶段资金面新增「场内 ETF 指数代理口径」`flows.etf_proxy`**（`server/longterm.py`、`docs/LONGTERM_SPEC.md` v1.2 §2.5.1/§4、`docs/API_CONTRACT.md` §13.2、`README.md`、`scripts/test_longterm.py`；无破坏性变更，直接口径 `flows` 字段与降级行为保持不变）：
  - 背景：场外基金（ETF 联接/普通指数/LOF/指数增强/主动基金）无日度份额，直接口径 `configured_funds` 在纯场外配置下必然 `partial`/全 `null`；为让阶段资金面仍可用，并列追加代理口径，不伪造场外基金份额、不覆盖直接口径。
  - 规则：取 supported 基金映射到的 distinct 指数（`tracked_index` 与 `manual_proxy` 均计入）；每个指数从本地 `etf_basic` 监测池选跟踪它的场内 ETF——优先 `grp=core`，无 core 时用 watch 全部；跨指数并集去重、每只只算一次；用代理 ETF 的真实 `etf_share` 份额变化×`etf_daily.close` 估算净申赎，沿用 70% 份额可信度规则、`span_days=1` 才进累计/托底/广度/连续天数、跨期进 `bridged`、样本短照实。合计只对「全部代理 ETF 份额与收盘齐全且市场可信」的单日有效样本给数值，覆盖不全/无数据返回 `null` + `partial`/`unavailable`（不用个别 ETF 数据冒充完整）；`by_index[]` 每指数只取决于自己的代理 ETF，不因其它指数缺数据被阻塞。
  - 强制标注：`etf_proxy.label="场内 ETF 指数代理口径"`、`basis`（选样/计算口径）、`notice`（「场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。」）；新增 warning code：`ETF_PROXY_CALIBER`（info）、`ETF_PROXY_COVERAGE_PARTIAL`（warn）、`ETF_PROXY_UNAVAILABLE`（warn）、`ETF_PROXY_SAMPLE_SHORT`（info）、`ETF_PROXY_STALE`（warn）。
  - 字段：`scope="tracked_index_etf_proxy"`、`label`、`basis`、`notice`、`status`（ok/partial/unavailable）、`as_of`、`valuation`、`valuation_label`、`indices[]`（index/index_code/style/weight_pct/pool/etf_codes/etfs[{code,name,grp,share_rows,share_start,share_end,status}]/total/covered/with_share_series/missing/insufficient_history/status）、`etf_codes`、`etf_count`、`sample`、`trust`、`coverage`、`daily[]`、`bridged[]`、`cumulative`（5d/20d）、`net_subscription_streak`、`breadth`（`basis="proxy_etfs"`，含 `net_subscribe_indices/valid_indices`）、`topup`（沿用 `quant/config.json` 阈值，按代理 ETF 合计判断，口径写入 note/文档）、`by_index[]`（每指数最新单日/5 日/20 日/状态/覆盖）、`warnings[]`。
  - 实测（示例场外为主配置，2026-12-15）：跟踪 沪深300/上证50/中证500 → 代理 ETF 8 只（159919、510300、510310、510330、510050、159922、510500、512500）；13 个单日有效样本（与直接读 sqlite 的手算逐项一致）；5 日累计 +36.05 亿元（12-09 至 12-15）、20 日 `insufficient_history`（covered_days=13）；连续净申购 0 日（最新日 −15.54 ≤ 0）；广度 3/8=37.5%（指数层面 1/3）；托底 2 日（11-30 +192.65、12-07 +173.74 > 100）；bridged 2 条（699.97 / 1097.36）；按指数最新/5 日：沪深300 +1.39/−1.94、上证50 −1.95/−5.98、中证500 −14.98/+43.97 亿元；直接口径仍为 `partial`/全 `null`。
  - 测试：示例配置真实库对账补充 etf_proxy 全套断言与手算对账；新增 `test_etf_proxy_coverage_scenarios` 覆盖 core 优先/watch 回退、新纳入 ETF 缺历史→partial 不伪造、无份额指数 unavailable 不阻塞其它指数、仅未支持基金→unavailable、stale 不产数字、manual_proxy 计入、排除区间生效（当前用例总数见「新增」测试条）。
- **长期持有参考台文档补齐（验收 F3，t9）**：`docs/DATA_SOURCE.md` 新增「长期持有参考台（0.3.0 新增）数据源」章节（数据链路、外部源一览与口径、F10 季报按表头解析与值域校验、来源/降级/已知限制）；`docs/ALGORITHM.md` 新增「9. 长期持有参考台指标口径」（配置解析/暴露与重叠/估值 ERP 与分位/回撤波动与组合指数代理/阶段资金面直接口径与场内 ETF 指数代理口径/纪律状态/F10 重仓解析/已知限制）；`docs/LONGTERM_SPEC.md` 升至 v1.3（§1.3 元数据可信度、§2.2 fund_top10 值域校验、§3.7 表头解析与错误上报、§4.1 `FUND_HOLDINGS_INVALID`、§4.5 降级表）；`docs/API_CONTRACT.md` §13 同步 `fund_top10.invalid_fund_codes/invalid_holdings`、`FUND_HOLDINGS_INVALID`、未知代码 `degraded` 规则与降级表；`README.md` 已知问题新增 16/17 并同步配置说明；`scripts/test_longterm.py` 补充表头解析/值域校验/未知代码状态用例（当前用例总数见「新增」测试条）。

### 修复

- **长期持有参考台：修复季报前十大重仓解析错列与脏缓存污染（验收 F2，t9）**（`ingest/longterm_sources.py`、`ingest/longterm_refresh.py`、`server/longterm.py`、`scripts/test_longterm.py`、`scripts/fixtures/jjcc_*.txt`）：
  - 根因：`parse_jjcc` 把 `cells[6]` 固定当「占净值比例」，旧年度七列表格第 7 列实际是「持仓市值（万元）」，曾把 588000 缓存写成 `report_date=2025-12-31`、`top10_weight_pct=4122829.66`、单股 `792367.85`，且 `errors` 为空、摘要仍显示成功。
  - 解析改为按 `<thead>` 表头列名映射（`股票代码`/`股票名称`/`占净值比例` 必需、`序号` 可选），兼容旧年度七列与当期九列、空白/换行/百分比/千分位；只解析标题含「股票投资明细」的块；报告期取「截止至」并与标题「YYYY年N季度」交叉校验；前 10 行取「占净值比例」并合计。
  - 严格值域校验（`validate_fund_holdings`，解析与读取旧缓存共用）：每只 `0 < weight_pct ≤ 100` 有限数；前十大合计 `0 < sum ≤ 100+0.5` 容差；`top10_weight_pct` 与个股合计一致（误差 ≤0.1）；代码 6 位不重复；报告期有效。表头不识别/缺列、单元格不足、代码无效、权重非数字/负值/零/越界、合计越界、报告期异常 → 抛 `HoldingsParseError`（带可诊断原因）。
  - 刷新防护：解析失败/异常值不写该代码、`errors[eastmoney_f10_jjcc]` 记录原因；有效旧缓存保留并标 `carried_from`，坏旧缓存丢弃并说明；摘要「基金重仓 x/N」只统计本次真正成功的条数（不再把失败/沿用旧缓存算成功），并给「失败 N 项」；`fetch_fund_holdings` 仅在当年页面为空时回退上一年，任一年解析失败立即抛错不静默回退。
  - 读取侧：旧缓存值域异常不展示、不参与 `fund_top10` 重叠，列入 `overlap.stock_level.fund_top10.invalid_fund_codes / invalid_holdings` 并给 `FUND_HOLDINGS_INVALID`（warn），不透传异常数值。
  - 真实页面 fixture 持久化：`scripts/fixtures/jjcc_588000_2025.txt`（七列 10.42/9.54/8.90…合计 54.23%）、`jjcc_588000_2026.txt`（九列 寒武纪 9.61…合计 58.92%）、`jjcc_510300_2025.txt`（22.74%）、`jjcc_510300_2026.txt`（22.51%）；新增确定性测试 `test_jjcc_holdings_parsing` / `test_holdings_cache_validation` / `test_refresh_guards`。真实刷新复测（临时目录、干净缓存）：588000 `report_date=2026-09-30`、`top10_weight_pct=58.92`、寒武纪 9.61%，`errors=[]`，摘要 8/8 全部成功；旧年度七列页在线解析亦为 54.23%（10.42/9.54/8.90）。
- **长期持有参考台：未知基金代码状态修正（验收 F4，t9）**（`server/longterm.py`、`ingest/longterm_refresh.py`、文档/测试）：F10 缓存必须有有效基金简称才采信其类型；无简称或元数据缺失（如无效代码 `999999` 的 F10 页面返回「货币型」但无简称）按 `type="unknown"`、`status="degraded"`、`mapping_mode=null` 处理（名称回退代码、权重进未识别、不参与聚合、不伪造），给 `METADATA_MISSING`，不再标成确定类型的 `unsupported`；有有效简称的真实非指数基金（货币基金 `000198`、主动基金 `110022` 等）仍为 `unsupported`+`FUND_TYPE_UNSUPPORTED`。刷新侧 F10 无有效简称的元数据不写入 `funds` 缓存、记 `errors[eastmoney_f10_jbgk]`、摘要「基金元数据」不计成功；新增测试 `test_unknown_code_state`。（0.3.1 进一步收紧为仅 F10 `name` 有效且 `type` 可信才可映射，并细化 `METADATA_FALLBACK_LOCAL`/`INDEX_OVERRIDE_IGNORED`，见 0.3.1。）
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
