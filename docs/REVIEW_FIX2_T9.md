# 第二轮复验 T9：写权限 UI 真实隔离回归

- 复验人：verifier（独立于实现者与 Captain 自验）
- 复验时间：2026-12-17 18:03–18:10 +08:00
- 结论：**PASS**（API 写闸门 36/36；真实 Chromium 页面回归 78/78；已有隔离后端回归 114/114；无阻断发现）
- 说明：本报告只采用本轮 verifier 自建隔离夹具产生的证据；T4 旧报告、Captain 自验、DOM mock 的 `permission_dom` 统计均不作为本结论依据。

## 1. 复验对象与源码指纹

复验时产品源码未被 verifier 修改，实际提供页面与接口的源码指纹如下：

| 文件 | 字节 | mtime（+08:00） | SHA-256 |
| --- | ---: | --- | --- |
| `web/longterm.js` | 224233 | 2026-12-17 17:24:50.861 | `38611E91A1D5F1B525E1502E9DDBCEFCDDF7DBC4ED17A94447AC6947A52F959B` |
| `web/longterm.html` | 18600 | 2026-12-17 16:56:51.255 | `51E5F71FE7E14C9AF605AD7D33018A06C0D06759BF0F161A925C2B1345295DC1` |
| `web/longterm.css` | 59879 | 2026-12-17 17:24:21.587 | `314D26B88D3809DBB94B4A30916C98975B5F60CFBBA39C4AC84AB84906414314` |
| `web/carried.js` | 1779 | 2026-12-17 14:30:11.775 | `BC3100DC7AB3776CE4B026C59B8EE6E380B2C986A98A00DBE849FBEDC0FA3ADD` |
| `server/longterm.py` | 209196 | 2026-12-17 17:51:47.359 | `00F80AB0105DA402C5770C90F9A2877398B597EF172D170E4F6D770B747D2DC7` |
| `server/app.py` | 63304 | 2026-12-17 10:12:23.883 | `2E058F7D405AD855C22408585A4B02DF0FCF0AE6EFB4DB5C5DD98E265B569B37` |

## 2. 独立隔离环境与安全边界

自建夹具位于 `.playwright/review-fix2/verifier-t6/`，不修改产品源码：

- `isolated_server.py`：启动真实 FastAPI/uvicorn 实例，把 `lt.CONFIG_PATH`、`lt.MARKET_CACHE_PATH`、`lt.QUANT_CONFIG_PATH`、`lt.DB_PATH`、`dbm.DB_PATH`、`appmod.ROOT/DB_PATH`、`refresh_mod.CACHE_PATH/STATUS_PATH/LOCK_PATH/DB_PATH` 全部重定向到一次性临时目录 `runtime-<mode>-<port>/`。
- 临时库来自此前只读复制件 `.playwright/verify-t6-inputs/`；临时 `funds.json`、`market.json` 为合成夹具；未打开真实 `data/`、`config/funds.json`、`deploy/.env` 进行写入。
- 四个隔离实例：`8776 local`、`8777 trusted_proxy(TTL=60s, delay=0.6s)`、`8778 off`、`8779 trusted_proxy(TTL=3s, delay=0.1s)`；写口令与网关内部令牌均为本轮测试专用合成值，不是真实部署凭据。
- `refresh_mod.run_refresh` 被替换为进程内合成桩：只向临时 `refresh_calls.log` 记一行并释放临时锁，不发任何网络请求、不写真实缓存/状态/数据库。
- 真实 Chromium（Playwright Python，headless）访问 `http://127.0.0.1:<port>/static/longterm.html`；仅对非本机请求做 route abort，全部页面 `blocked_external` 为空。`trusted_proxy` 场景由浏览器上下文注入网关内部令牌头模拟 Caddy 入口；写口令由测试在页面可见表单中输入，产品代码未做任何替身替换。

## 3. 证据 A：API 写闸门矩阵 36/36 PASS

命令：`python .playwright/review-fix2/verifier-t6/api_matrix.py`
报告：`.playwright/review-fix2/verifier-t6/api-matrix-report.json`

覆盖并全部通过：

- `trusted_proxy`：无网关令牌时 `write_policy` 不可写、写请求 403 `WRITE_FORBIDDEN`；带网关令牌后 `write_policy` 可写；缺口令/错口令 401 `WRITE_AUTH_FAILED`；正确口令签发租约（`Cache-Control: no-store`），响应不含明文口令；失败鉴权无配置/刷新副作用。
- `trusted_proxy` 写点：缺租约 403 `WRITE_SESSION_INVALID` 且不触发桩；伪造 `X-Forwarded-For`/`X-Real-IP`/`Origin` 与错误网关令牌仍 403；带令牌+租约 `POST /refresh` 返回 `started=true` 并触发桩；`PUT /config` 缺修订号 409 `CONFIG_REVISION_REQUIRED`、无租约 403、正确修订号 200 并更新临时配置、旧修订号 409 `CONFIG_REVISION_CONFLICT` 且磁盘不变；未知写路由 fail-closed。
- `local`：无口令 `write_policy` 可写、`POST /refresh` 200 并触发桩、`PUT /config` 当前修订号 200、旧修订号 409；常规本机路径未退步。
- `off`：`write_policy` 只读；`GET overview` 正常；`POST /refresh`、`PUT /config`、`POST /api/watchlist` 全部 403 `WRITE_DISABLED`，无配置/刷新副作用。
- 短 TTL（3s）：租约签发后等待过期，再 `POST /refresh` 返回 403 `WRITE_SESSION_INVALID`，未触发刷新桩。

## 4. 证据 B：真实页面 Playwright 回归 78/78 PASS

命令：`python .playwright/review-fix2/verifier-t6/browser_matrix.py`
报告：`.playwright/review-fix2/verifier-t6/browser-matrix-report.json`
截图目录：`.playwright/review-fix2/verifier-t6/shots/`（18 张）

| 场景 | 通过/检查 | 关键证据 |
| --- | ---: | --- |
| `local` 常规路径 | 10/10 | 徽标“本机直写”，无授权弹窗；刷新中按钮禁用显示“刷新中…”，完成后恢复并 toast“刷新完成”；编辑器改权重 63 保存成功、临时配置落盘、修订号更新、不自动刷新；`POST /refresh` 与 `PUT /config` 均无口令/租约头；1440 无横向溢出。 |
| `trusted_proxy` 顶部刷新 | 25/25 | 抽屉关闭时点刷新出现可见 `#writeAuth`，在视口内并显示 `trusted_proxy` 策略；输入框 `type=password` 且提交后清空；错口令 401 显示“独立写口令错误”且不刷新/不写配置；正确口令签发租约后自动续行，`POST /refresh` 带 session 头、不带 password 头，恰好一次；刷新中按钮禁用、防重入；完成后 toast、按钮恢复、徽标“写会话已开启 · 仅此页内存”。 |
| `trusted_proxy` 编辑器保存 | 10/10 | 未认证点保存显示授权框，草稿 64 与修订号保留、未发 PUT；错口令 401 仍保留草稿/版本/文件且无 PUT；正确口令自动续行 PUT 成功，权重 64 落盘、修订号更新、状态明确“刷新长期数据是独立操作，不会自动触发”，刷新日志计数不变。 |
| 取消授权 | 3/3 | 编辑器取消后授权框隐藏、无 PUT、无 `write_session`、草稿 67 与修订号保留、状态提示“已取消验证”；再次保存重新要求口令，不静默续行。顶部刷新取消后也不继续刷新，再次点击重新提示。 |
| 409 并发冲突 | 8/8 | 页面打开后外部把临时 `funds.json` 权重改为 66；保存收到 409 后进入冲突视图，服务端文件仍为 66 不被覆盖；`#draftPreserved` 保留本地草稿权重 65；保留原修订号并显示“最新响应”；不自动刷新、不自动重发 PUT；重新读取需确认，取消保留草稿 65，确认后读到最新权重 66 与新修订号。 |
| 短 TTL 过期重认证 | 9/9 | 3s TTL 实例授权刷新成功后等待过期；再保存时 PUT 携带旧租约收到 403，重新弹出授权框并提示“写会话已失效或被拒绝”，草稿 71 与原修订号保留、文件未变、徽标回“写会话锁定”；重新输入正确口令后自动续行保存成功，临时配置权重 71、新租约与旧租约不同，未自动刷新。 |
| `off` 只读 | 8/8 | 徽标“只读模式”；`#editFundsBtn` 隐藏、`#refreshBtn` 禁用且文本“只读”；`#writeAuth` 隐藏；GET overview 200 且持仓区有内容；DOM 点击两个按钮后无任何写请求、无 `write_session`；1440 与 390 均无横向溢出。 |
| 响应式 390（trusted） | 5/5 | 390 宽度下主页面、可见授权框、打开编辑器抽屉均无横向溢出；无 pageerror/意外 console 错误/凭据泄漏。 |
| 全局汇总 | 1/1 | 全部页面未捕获 `pageerror` 为 0。 |

安全约束核对：

- 在 `trusted_proxy` 刷新、编辑器保存、取消、短 TTL 各场景中，口令、错误口令、租约、网关内部令牌均未出现在 `localStorage`、`sessionStorage`、`location.href`、`document.cookie`、页面 DOM、console 与 pageerror 中。
- 口令头只出现在 `POST /api/longterm/write_session`；`POST /refresh`、`PUT /config` 只带 session 头，不带口令头。
- 刷新页面后写会话不保留，徽标回到“写会话锁定”，再次点刷新必须重新输入口令。
- 浏览器 console 仅有故意触发拒绝时的网络层日志：401 两条（错口令刷新、错口令保存）、403 一条（过期租约保存）、409 一条（并发冲突）；均属于预期被拒响应，无脚本异常或额外错误。`pageerror` 全部为 0。

截图索引（均位于 `.playwright/review-fix2/verifier-t6/shots/`）：

- 本地：`local-refresh-done-1440.png`、`local-editor-saved-1440.png`
- trusted 刷新：`trusted-refresh-auth-1440.png`、`trusted-refresh-wrong-1440.png`、`trusted-refresh-done-1440.png`
- trusted 编辑器：`trusted-editor-auth-1440.png`、`trusted-editor-wrong-1440.png`、`trusted-editor-saved-1440.png`、`trusted-editor-cancelled-1440.png`
- 409：`trusted-409-conflict-1440.png`、`trusted-409-reloaded-1440.png`
- 短 TTL：`short-ttl-expired-1440.png`、`short-ttl-reauth-saved-1440.png`
- 只读与响应式：`off-1440.png`、`off-390.png`、`trusted-390.png`、`trusted-auth-390.png`、`trusted-editor-390.png`

## 5. 证据 C：已有隔离后端回归

命令：`python scripts/test_longterm_editor.py`
日志：`.playwright/review-fix2/verifier-t6/logs/test_longterm_editor.log`

结果：**114 passed, 0 failed**（退出码 0）。该脚本只使用临时目录合成夹具与刷新桩，覆盖编辑器并发/409/修订号/写策略与写闸门等既有契约，未触碰真实配置/缓存/数据库。

## 6. 非阻断观察（不影响 T9 通过，建议后续清理）

1. `web/longterm.js:3029` 的 `if (err.status === 401 || err.status === 403)` 与上一行 `web/longterm.js:3028` 重复，第二段针对 `WRITE_DISABLED`/`WRITE_AUTH_FAILED` 的细分文案不可达；当前通用提示仍正确显示且草稿/安全行为不受影响。属文案可达性小问题，不是 T9 阻断项。
2. 顶部刷新在抽屉关闭时点击“取消”，处理函数只写隐藏的编辑器状态区，没有可见 toast；已验证取消后不续行、不刷新、按钮恢复且再次点击会重新提示，仅反馈文案不显眼。属低优先级 UX 观察。

## 7. 测试服务清理与真实基线核对

- 已停止本夹具四个服务 PID：`65296`(8776)、`68188`(8777)、`32772`(8778)、`14296`(8779)；复查 8776–8779 无监听、无本 harness 的 chromium 残留；四个 `runtime-*` 下无 `.lock`、`.tmp`、`status.json` 残留。
- 桩刷新日志：8776 两次、8777 两次、8779 一次（全部为测试内合成桩调用，无外呼）；8778 无刷新调用。
- 临时配置最终权重：8776=63、8777=66、8778=60、8779=71，均只存在于 `.playwright/review-fix2/verifier-t6/runtime-*`。

真实运行文件复核（测试后）：

| 文件 | 大小 | mtime（+08:00） | SHA-256 | 与基线 |
| --- | ---: | --- | --- | --- |
| `data/longterm_market.json` | 456036 | 2026-12-16 17:16:02.917 | `6064AA27370F7B9C4D4057A19367BB15CE7706C54222D0F3D18115D654AF8866` | 一致 |
| `data/longterm_refresh_status.json` | 不存在 | — | — | 一致 |
| `data/dashboard.db` | 7704576 | 2026-12-16 13:03:51.619 | `002A15EAA9CB5FA9C71A13D06571BECD2EFA59766F6BB570F29A05895E8E00E4` | 一致 |
| `data/dashboard.db-wal` | 7766232 | 2026-12-16 16:28:15.983 | `3BEFB651049C9457433FB29075C2CB1F93DB4003C7AEBDC1CC9AD21BF463E1CD` | 一致 |
| `data/dashboard.db-shm` | 32768 | 2026-12-17 18:08:59.730 | `435D947FB7209843594EDE6702A03894314BE562AEAAB7E1843ED34513DC9344` | 哈希一致；仅 mtime 因只读访问变化 |
| `config/funds.json` | 470 | 2026-12-16 17:16:02.916 | `296D7D5E06D84FD8ED3AE8EB63C6DA9D8608CA3502BB7696332A0C3DDEEA4EDD` | 一致 |
| `deploy/.env` | 185 | 2026-12-15 10:53:43.401 | `F6A6D7273EB7FD5B163BC2876F81BFD3D76CA4C431493707754749D057A81300` | 一致（未打印内容） |

- 项目根无 `.env`；`data/` 下无 `longterm_refresh_status.json`、无 `.lock`/`.tmp`。
- 真实缓存 `funds`、`errors`、`not_covered` 与 `fetched_at` 未受本轮测试影响（哈希一致已覆盖）；未执行任何真实网络刷新或 git 提交。

## 8. 结论

T9 写权限 UI 修复在真实隔离 HTTP 与真实 Chromium 页面下通过全部验收场景：正确口令授权→租约→保存/刷新、错误口令/缺租约/过期租约拒绝且不写不刷新、409 保草稿且不自动刷新、取消不续行、`off` 全站只读、`local` 常规路径不退步、口令与租约不落持久存储/URL/日志。**T9 PASS，无阻断项。**
