# 头部状态与倒计时同步专项复验（t9）

- 复验对象：t8「跨午休 / 收盘时顶部市场状态与休市暂停不同步」修复，产品侧主要涉及 `web/app.js` 的 `renderStatus` / `renderCountdown` / `refreshData` / `handleSessionTick` / `startRefreshTicker`。
- 复验时间：2026-12-16 15:35（Asia/Shanghai）。
- **结论：FAIL（阻断项 1 个）**。常规路径、服务端缓存滞后、隐藏/长跳唤醒、刷新在途跨边界均通过；但**初次页面加载过程本身跨过会话边界**时仍可确定复现原症状「顶部 盘中快照 / 市场状态 盘中」与「下次刷新 休市暂停」并存，且之后静置不会自愈、也没有发起边界后的最终刷新。
- 复验过程中未修改 `web/`、`server/`、`ingest/`、`quant/`、`scripts/` 等产品代码，未 git 提交，未写入数据库或运行期配置；只新增了本说明和 `.playwright/review-fix/t9/` 下的测试脚本、报告、截图。临时端口真实只读服务（18769）已停止并确认端口释放；未接触 8770。

## 1. 验证对象与快照

最终一次稳定运行期间产品文件未再变化（脚本运行前后 SHA-256 一致；见 `.playwright/review-fix/t9/source-hashes.json`）：

| 文件 | SHA-256（前 16 位） | 最后写入 |
| --- | --- | --- |
| `web/app.js` | `437a21e0c6988dbe` | 15:30:55 |
| `web/index.html` | `99e1fe5bf910503f` | 15:32:33 |
| `web/theme.js` | `4ebe832f14a45056` | 15:30:33 |
| `server/app.py` | `029dfb00f41e3ae9` | 15:31:54 |

说明：复验期间其他任务并行改动过主题模块（`web/theme.js`、`web/index.html`、`web/app.js` 的 `bindTheme`）。首轮在 `index.html` 尚未引用 `theme.js` 的中间落盘窗口加载到 `NTDTheme is not defined`，属于并行编辑时序，不作为产品结论；待文件稳定后重跑，下表与结论均来自最终稳定运行（`report.json`、`run.log`，SHA-256 分别为 `1c156c53e6620f29…`、`f93a2b2cf4c4a365…`）。

## 2. 前后端边界口径核对（通过）

`localMarketState()`（`web/app.js`）与 `market_state_now()`（`server/app.py`）均按本地/北京时间的「整分钟」判定，不按秒：

| 北京时间（2026-12-16 周三） | 服务端实现采样 | 前端实现采样 | 结论 |
| --- | --- | --- | --- |
| 09:29:59 | pre | pre | 一致 |
| 09:30:00 | open | open | 一致 |
| 11:30:00 / 11:30:59 | open | open | 一致，11:30 分钟段仍算盘中 |
| 11:31:00 / 11:31:59 | lunch | lunch | 一致，11:31 起午休 |
| 12:59:59 | lunch | lunch | 一致 |
| 13:00:00 | open | open | 一致，13:00 恢复 |
| 14:59:59 / 15:00:00 / 15:00:59 | open | open | 一致，15:00 分钟段仍算盘中 |
| 15:01:00 | closed | closed | 一致，15:01 起收盘 |
| 15:30:00 | closed | closed | 一致 |
| 周六 10:30 / 周日 14:00 | closed | closed | 一致 |
| 工作日 00:00 / 09:00 | pre | pre | 一致 |

- 核对方式：`server_boundaries.py` 用 AST 从真实 `server/app.py` 抽取 `market_state_now` / `mode_label_now` 源码并在可控 `datetime.now()` 下采样（未导入应用、未连库）；`contract-check.js` 在 Chromium 中用暂停时钟固定到同一时刻，执行从真实 `web/app.js` 抽取的 `localMarketState()` 原函数体。17 个采样点 + 1 条总规则全部通过，结果见 `server-boundaries.json`、`contract.json`、`contract.log`。
- 服务端 `/api/meta` 使用 20 秒 TTL 缓存（`TTL_SECONDS = 20`，`cached("meta", build)`）；边界后首次刷新在 TTL 内可能拿到旧 `market_state` / `mode_label`，专项中单独用 mock 模拟了这种滞后（见 3.2）。
- 前端修复后的 `renderStatus` 在 `meta` 状态与本地北京时间会话态不一致时，用本地态作为显示态并标「（推断）」，不会把旧 `meta.mode_label` 的「盘中快照」显示出来。

## 3. 浏览器动态验证

运行环境：Playwright Chromium（headless，时区 `Asia/Shanghai`，locale `zh-CN`），`page.clock.install + pauseAt` 冻结并手动推进北京时间；临时随机端口静态服务只提供 `web/`，所有 `/api/*` 由路由 mock（基线数据取自 `.playwright/api/` 的只读 fixture；`/api/meta`、`/api/review` 按请求时冻结的北京时间动态返回状态与标签）。不依赖真实时间、真实后端或数据库。主脚本 `header-sync.verify.js` 共 **184 项断言，通过 180 项，失败 4 项（全部属于同一阻断问题 BOOT-RACE），各场景 console.error / pageerror / API requestfailed 均为 0**。

完整断言与每项明细见 `report.json`，控制台日志见 `run.log`，截图见 `shots/`。

### 3.1 核心常规路径（通过）

场景 `coreFresh`：11:29:50 盘中加载 → 11:30:00 整分刷新 → 11:31:00 午休 → 13:00:00 恢复 → 13:01/13:02/13:03 连续整分 → 跳到 15:00:30 → 15:01:00 收盘。关键结果：

- 初始加载：1 轮 9 个接口（`/api/meta`、`/api/review`、`/api/overview`、`/api/session-compare`、`/api/indices`、`/api/topup`、`/api/daily`、`/api/categories`、`/api/series/000300` 各 1 次），头部 `盘中快照 / 盘中 / 盘中`，倒计时为数字。
- 11:30:00：恰好 1 轮整分刷新，仍为开盘，数字倒计时。
- 11:31:00 边界：人为挂起边界后的 `/api/meta` 期间，顶部立即变为 `午间休市 / badge-idle / pulse is-idle`，`#factState=午休（推断）`，`#modeSub=数据截至 11:30`，`#factRefresh=刷新中`（无「盘中」残留）；放行后恰好 1 轮最终刷新，终态 `午间休市 / 午休 / 数据截至 11:30 / 休市暂停`，复盘块隐藏。证据：`shots/02-1131-refresh-inflight.png`、`shots/03-1131-final-lunch.png`。
- 午休稳定期：时钟继续推进触发 20 次 250ms tick（+5s）及再推进一整分钟（+65s），**0 个新 API 请求**，头部与倒计时不变。
- 13:00:00 恢复：放行前为 `盘中快照 / 盘中（推断） / 盘中 / 刷新中`（badge-live）；放行后恰好 1 轮刷新，终态 `盘中快照 / 盘中 / 盘中 / 01:00`，复盘块隐藏。证据：`shots/04-1300-resume-inflight.png`、`shots/05-1300-resume-final-open.png`。
- 13:01:00、13:02:00、13:03:00：每个整分恰好 1 轮（每个接口 +1，无多余/缺失接口），保持盘中且倒计时对齐。
- 13:03 → 15:00:30 长跳（时钟快进、定时器只补触发一次）：只产生 1 轮补刷新，仍为开盘，`00:30`；没有按跳过的分钟重复请求。15:00 分钟段仍算盘中，与服务端采样一致。
- 15:01:00 边界：挂起 `/api/meta` 期间顶部立即变为 `收盘复盘 / badge-review / pulse is-idle`，`#factState=收盘（推断）`，`#modeSub=数据截至 15:00`，`#factRefresh=刷新中`（无「盘中」）；放行后恰好 1 轮最终刷新，终态 `收盘复盘 / 收盘 / 数据截至 15:00 / 休市暂停`，`#reviewBlock` 显示，`#reviewTag=收盘复盘 · 2026-12-16`。证据：`shots/06-1501-refresh-inflight.png`、`shots/07-1501-final-closed.png`。
- 收盘稳定期：+5s、再 +65s 均 0 个新 API 请求，头部/倒计时/复盘块不变。
- 以上全部场景 `console.error/pageerror/requestfailed = 0`。

### 3.2 服务端 TTL 缓存滞后（通过）

模拟 `/api/meta` 的 20 秒缓存：缓存于边界前生成，边界后首次刷新仍返回旧的开盘载荷（`market_state=open`、`mode_label=盘中快照`）。

- `staleLunchCache`：11:30:55 加载（open，缓存建立），11:31:00 边界刷新命中旧缓存。终态仍正确显示 `午间休市 / 午休（推断） / 数据截至 11:30 / 休市暂停`，`#factState.title` 为推断说明；`#factGen` 仍显示旧快照的 `2026-12-16 11:30`（该字段为 UI 对 `generated_at` 的分钟级截断，mock 的旧 `generated_at` 为 11:30:55），**badge / 状态 / modeSub 均无「盘中」**。随后 +65s 无任何新请求，页面仍稳定显示推断的午休态（不会因缓存旧载荷回退成盘中）。13:00:00 恢复时缓存已过期，拉取新 `meta`（`#factGen=13:00`），终态 `盘中快照 / 盘中 / 01:00`，恰好 1 轮刷新。证据：`shots/08-stale-server-cache-lunch.png`。
- `staleCloseCache`：15:00:50 加载（open，缓存建立），15:01:00 边界刷新仍拿到旧开盘载荷。终态 `收盘复盘 / 收盘（推断） / 数据截至 15:00 / 休市暂停`，复盘块可见（`/api/review` 已是收盘复盘）；`#factGen=15:00`（旧 `generated_at` 15:00:50 的截断），头部无「盘中」。+65s 0 个新请求且状态不变。证据：`shots/09-stale-server-cache-close.png`。

### 3.3 页面隐藏 / 长时间挂起后唤醒（通过）

场景 `hiddenWake`：10:00:00 盘中加载；在页面内将 `document.hidden/visibilityState` 置为隐藏并触发 `visibilitychange`，用 `page.clock.fastForward` 模拟合盖休眠时钟大跳（唤醒后 250ms ticker 只补触发一次）。

- 10:00 → 12:00:00：只产生 **1 轮**最终刷新（每个接口恰好 +1，不是按跳过分钟重复），终态 `午间休市 / 午休 / 数据截至 11:30 / 休市暂停`，复盘块隐藏。隐藏午休稳定 +5s 0 个新请求。
- 12:00:05 → 13:00:00：只 1 轮刷新，恢复为 `盘中快照 / 盘中 / 盘中 / 01:00`；恢复显示后截图 `shots/10-wake-1300-resume.png`。
- 13:00 → 15:01:30（再次隐藏大跳跨收盘）：只 1 轮最终刷新，终态 `收盘复盘 / 收盘 / 数据截至 15:00 / 休市暂停`，复盘块可见。证据：`shots/11-wake-1501-closed.png`。
- 唤醒后收盘稳定 +70s：0 个新请求且状态不变。console/pageerror 0。
- 说明：用 `fastForward` 模拟的是挂起期间定时器被挂起、恢复后只触发一次的语义；生产代码没有 `visibilitychange` 监听，唤醒依赖恢复后的下一次 `setInterval` tick，上述验证覆盖了该路径。

### 3.4 整分刷新在途时跨边界（通过）

场景 `inflightMinuteAcrossBoundary`：11:29:50 盘中加载；11:30:00 的整分刷新被挂起（`/api/meta` 未返回），在途期间把时钟推进到 11:31:00。

- 11:31:00 边界 tick 到达时：旧轮仍挂起，DOM 为 `午间休市 / 午休（推断） / 数据截至 11:29 / 刷新中`（无「盘中」），此时只发出了被挂起的 `/api/meta`，其它接口尚未发起。截图 `shots/12-inflight-1131-pending.png`。
- 放行旧轮后：旧轮 9 个接口补齐 + 由 `sessionRefreshPending` 补发的边界最终轮 9 个接口，合计**每个接口恰好 +2**（共 2 轮，无第三轮、无丢失），终态 `午间休市 / 午休 / 数据截至 11:30 / 休市暂停`。截图 `shots/13-inflight-1131-final.png`。
- 之后 +65s：0 个新请求且状态不变。console/pageerror 0。

### 3.5 初次加载即休市 / 午休、盘前跨开盘（通过）

- `initialClosed`：15:30:00 加载，初始 1 轮 9 接口；`收盘复盘 / 收盘 / 数据截至 15:00 / 休市暂停`，复盘块可见。+15s 与再 +65s 均 0 个额外请求。证据：`shots/14-initial-closed.png`。
- `initialLunch`：12:10:00 加载，初始 1 轮 9 接口；`午间休市 / 午休 / 数据截至 11:30 / 休市暂停`，复盘块隐藏。+80s 内 0 个额外请求。证据：`shots/15-initial-lunch.png`。
- `preOpenToOpen`：09:20:00 盘前加载（mock 按 API 约定返回 `pre / 盘前`），`盘前 / 盘前 / 数据截至 15:00 / 休市暂停`；+10s 0 个额外请求；`fastForward` 到 09:30:00 恰好 1 轮刷新，终态 `盘中快照 / 盘中 / 盘中 / 01:00`。证据：`shots/16-0930-open.png`。

### 3.6 阻断项 BOOT-RACE：初次加载过程跨边界仍残留「盘中 + 休市暂停」（失败）

场景 `bootRace`，可确定性复现，4 个失败断言全部属于它：

1. 页面尚未开始加载时冻结时钟在 `2026-12-16 11:30:59.500 +08:00`（周三盘中）；mock 的 `/api/meta` 此时返回 `market_state=open`、`mode_label=盘中快照`。
2. 仅挂起首次 `/api/indices` 响应；`/api/meta`、`/api/review`、`/api/overview` 等正常返回。等待 `/api/overview` 已渲染（`#factTotal=324.86 亿`）且首屏已由 `renderStatus()` 画成 `盘中快照 / 盘中 / 盘中`，此时 `__dshReady` 尚非 true、`/api/indices` 仍待返回。
3. `page.clock.runFor(700)` 把页面时钟推进到 `11:31:00.200`（仍处于启动加载中，`startRefreshTicker` 尚未执行），然后放行 `/api/indices`。
4. 等待 `__dshReady === true` 并稳定后实测头部（`shots/17-boot-race-crossed-boundary.png`）：

| 字段 | 期望（边界后） | 实测 |
| --- | --- | --- |
| `#modeBadge` / class | 午间休市 / `badge badge-idle` | **盘中快照 / `badge badge-live`** |
| `#pulse` | `pulse is-idle` | `pulse`（仍在闪） |
| `#modeSub` | 数据截至 11:30 | **盘中** |
| `#factState` / title | 午休 / 午休（推断）或来自新 meta | **盘中 / 来自 /api/meta 的 market_state** |
| `#factDate` / `#factGen` | 2026-12-16 / 边界刷新后的时间 | 2026-12-16 / 2026-12-16 11:30 |
| `#factRefresh` | 休市暂停（稳定后） | **休市暂停** |
| `#reviewBlock` | 隐藏 | 隐藏（但标签仍为旧快照语义） |

5. 请求计数：放行后到稳定，以及再推进 `runFor(5000)` 后，**始终只有初始那 1 轮**（9 个接口各 1 次，`/api/meta` 没有第二次请求）；头部在整个 5 秒内持续同时出现「盘中快照 / 盘中 / 盘中」与「休市暂停」。截图 `shots/17-boot-race-crossed-boundary.png` 可见顶部 `盘中快照`、`市场状态 盘中`、`下次刷新 休市暂停` 并存。

**直接原因（基于本次验证的 `web/app.js`）**：

- `boot()` 在 `await Promise.all([...])` 之后没有再次 `renderStatus()`；`renderStatus()` 只在 `loadMeta` 之后首屏、`loadOverview` 成功、`loadReview` 成功时调用。上述时序里这两次较晚的 `renderStatus` 都发生在 11:30:59.500（盘中），之后没有状态渲染。
- `startRefreshTicker()`（约 1697–1702 行）在启动时直接把 `tickerSession = localMarketState()` 设为**当前**的 `lunch`，只调用了 `renderCountdown()`，既未调用 `renderStatus()` 让旧头部按本地时钟收敛，也未在 `meta` 状态（open）与当前本地态（lunch）不一致时发起一次边界最终刷新，也没有设置 `tickerSession` 为上次渲染所依据的状态。
- 之后 `handleSessionTick()` 每次看到 `st === tickerSession === 'lunch'`，只走非开盘分支 `renderCountdown()`，永远不会把它当作一次状态切换，所以不会自愈直到下一次状态变化（13:00）或手动刷新。

**影响**：任何一次页面加载的耗时区间跨过会话边界（11:31:00 / 15:01:00 等），且最后一次会调用 `renderStatus` 的接口（`/api/overview`、`/api/review`）在边界前返回、而任意其它接口（`/api/indices`、`/api/topup`、`/api/daily`、`/api/categories`、`/api/session-compare`、慢的系列接口等）在边界后返回，都会留下这个不一致；慢网络/慢查询会放大窗口。用户看到的正是原缺陷现象，且刷新后数据仍停留在边界前的 `meta`（无最终刷新）。修复前不能放行。

**建议修复方向（只读复验，未改动代码）**：在 `startRefreshTicker()` 启动时先按当前本地会话态调用 `renderStatus()`（确保首屏头部与倒计时同源）；同时记录/比较启动时 `meta` 的 `marketState` 与当前本地态（或与启动期间最后一次渲染依据的状态比较），不一致时复用 `requestSessionRefresh()` 做一次边界最终刷新，而不是把当前态直接当成「已处理」。也可在 `boot()` 完成装载后、启动 ticker 前补一次 `renderStatus()` 并处理同样的跨状态刷新。

## 4. 实现审查要点

- **不是每 tick 重复刷新**：`handleSessionTick()` 仅在 `st !== tickerSession` 的切换拍请求一次；稳定非开盘态只做 `renderCountdown()`；开盘态仍由 `nextRefreshAt` 控制每分钟一次。实测午休/收盘/初始休市稳定期推进 5–80 秒均为 0 请求；13:01/13:02/13:03 每整分恰好 1 轮；刷新在途跨边界为旧轮 + 1 轮补发（共 2 轮）。
- **未回退北京时间整分对齐**：`nextMinuteBoundary` 仍按 UTC 毫秒整分钟取整（北京时间整分与之重合）；边界口径与服务端一致，未改变 11:31 / 15:01 的暂停语义与 13:00 / 09:30 的恢复语义；`renderCountdown` 的 title 补充了「11:31 起午休、15:01 起休市、11:30/15:00 分钟段仍为盘中」的说明。实测 13:01–13:03 正常整分刷新，以及 15:00:30 长跳后补刷新一次且倒计时 00:30。
- **状态推断与缓存滞后处理正确（ticker 已启动之后）**：`renderStatus` 用 `metaState.value === localState` 判断一致；不一致时 badge / `#factState` / `#modeSub` / `#factDate` / `#factGen` 均来自 `meta` 的旧快照或本地推断，不再让旧 `mode_label` 的「盘中快照」盖过午休/收盘；对 TTL 缓存导致的旧 `open` 载荷，页面稳定显示推断的午休/收盘态，且不会每 tick 重试。
- **`sessionRefreshPending` 逻辑正确**：旧轮 `finally` 中补发一次边界轮，实测无丢失、无重复。
- **缺口**：`startRefreshTicker` 初始化路径（首次加载跨边界）不在上述保护内，即 3.6 的阻断项。

## 5. 真实只读服务与真实时钟冒烟（辅助证据）

- 在临时端口 18769 启动真实 `python -m uvicorn server.app:app --host 127.0.0.1 --port 18769`（只读 SQLite 连接；未占用/干扰 8770），`GET /api/meta` 实测：`mode=live`、`market_state=closed`、`mode_label=收盘复盘`、`trade_date=2026-12-16`、`generated_at=2026-12-16T15:35:01+08:00`、`last_data_time=13:04`、`core_etf_count=20`（`real-meta.json`）。
- 用真实时钟、真实后端（非 mock）在浏览器加载该临时端口首页：`#modeBadge=收盘复盘`、`#factState=收盘`（title 为来自 `/api/meta` 的 `market_state`）、`#modeSub=数据截至 13:04`、`#factRefresh=休市暂停`、复盘块可见，四项断言通过；无「盘中」残留。结果 `real-server-smoke.json`、`real-server-smoke.log`，截图 `shots/18-real-server-temp-port.png`。
- 验证后已 `Stop-Process` 该临时进程并确认 18769 不再监听（`real-server.pid` 仅作记录）。

## 6. 复验清单与证据索引

| 项目 | 结果 | 证据 |
| --- | --- | --- |
| 前后端边界口径一致（11:31 / 15:01 / 13:00 / 09:30 / 周末等） | 通过 | `contract.json`、`contract.log`、`server-boundaries.json` |
| 常规盘中→午休→恢复→收盘，边界后头部/倒计时/meta 派生字段一致 | 通过 | `report.json#scenarios.coreFresh`、`shots/01`–`07` |
| 边界最终刷新恰好 1 轮、盘中每整分恰好 1 轮、休市稳定期 0 请求 | 通过 | `report.json` checks（CORE、INFLIGHT、INITIAL-*、PRE） |
| 刷新在途跨边界：立即推断 + 排队最终刷新，不丢不重 | 通过 | `report.json#scenarios.inflightMinuteAcrossBoundary`、`shots/12`、`13` |
| 服务端 20s TTL 缓存滞后不显示「盘中」且不自愈为旧态 | 通过 | `report.json#scenarios.staleLunchCache` / `staleCloseCache`、`shots/08`、`09` |
| 隐藏/长时间挂起跨边界唤醒仅 1 轮最终刷新、恢复正确、稳定期 0 请求 | 通过 | `report.json#scenarios.hiddenWake`、`shots/10`、`11` |
| 初次休市/午休加载不轮询；盘前→09:30 开盘恢复 | 通过 | `report.json#scenarios.initialClosed` / `initialLunch` / `preOpenToOpen`、`shots/14`–`16` |
| 初次加载过程跨边界（11:31）后头部收敛、最终刷新 | **失败（阻断）** | `report.json#scenarios.bootRace`、`shots/17-boot-race-crossed-boundary.png` |
| console.error / pageerror / API requestfailed | 全部 0 | `report.json.consoleErrors=[]`、各场景 `errs=[]` |
| 真实只读服务 + 真实时钟收盘冒烟 | 通过 | `real-server-smoke.json`、`shots/18-real-server-temp-port.png` |

主测试脚本：`.playwright/review-fix/t9/header-sync.verify.js`。复现命令（工作目录 `D:\Tools\deepseek-harness\etf-dashboard`）：

```powershell
python .playwright\review-fix\t9\server_boundaries.py
node .playwright\review-fix\t9\contract-check.js      # 退出码 0，18/18
node .playwright\review-fix\t9\header-sync.verify.js  # 退出码 1：180/184，仅 BOOT-RACE 4 项失败（阻断）
```

（`header-sync.verify.js` 的退出码 1 是阻断项导致的预期失败，不是测试环境错误；测试环境本身 console/pageerror 为 0、其余 180 项全部通过。）

## 7. 结论

- t8 修复覆盖的**已启动 ticker 之后的常规边界、缓存滞后、隐藏唤醒、刷新在途**均验证通过，未发现每 tick 重复刷新、状态抖动或整分对齐回退。
- 但**初次加载跨边界**仍确定复现「市场状态 盘中 / 下次刷新 休市暂停」的原始症状，且无最终刷新、不会自行恢复。按「任一阻断 FAIL 必须列明、不能放行」的要求，t9 专项复验结论为 **FAIL**，需修复 `startRefreshTicker` / 初载跨边界路径后重新复验。
