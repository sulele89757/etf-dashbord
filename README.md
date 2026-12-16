# 国家队 ETF 资金监测看板

复刻两篇公众号文章里的「国家队/重点宽基 ETF 资金看板」，并补上分指数颗粒度与异动亮灯。

核心问题：**今天大资金有没有动作，动的是哪一层。**

数据全部来自免费公开行情接口（腾讯 / 新浪），**不需要 Tushare 积分或 token**，
原因见 [`docs/DATA_SOURCE.md`](docs/DATA_SOURCE.md)。

0.3.0 起新增「**长期持有参考台**」：在 `config/funds.json` 里只填基金代码（可选权重、跟踪指数覆盖、
组合纪律规则），页面给出①持仓穿透与重叠、②估值/赔率与历史分位、③回撤与风险、④阶段资金面四类事实读数，
以及⑤用户自设规则（偏离容忍带 / 回撤复核阈值）的触发状态。只做事实监测与用户自设规则提示，
**不构成投资建议、不做自动交易**；完整口径见 [`docs/LONGTERM_SPEC.md`](docs/LONGTERM_SPEC.md)。

## 技术栈

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 采集 | Python 3.12 标准库（`urllib`） | 无第三方依赖；新浪 K 线 + 腾讯快照 |
| 存储 | SQLite（WAL） | 单机只读查询，原子替换实现热更新 |
| 接口 | FastAPI + uvicorn | 只读查询 + 20 秒 TTL 缓存；长期台 `/api/longterm*` 为 30 秒 TTL 缓存，外部数据只读离线刷新写入的 `data/longterm_market.json` |
| 页面 | 原生 ES module + ECharts（本地内置） | 无构建链、无 CDN，断网可用 |
| 部署 | Docker Compose + Caddy | HTTPS + HTTP BasicAuth 口令 |

## 环境要求

- Python 3.10+（开发用 3.12.10 验证）
- 依赖：`fastapi==0.108.0`、`uvicorn==0.34.2`（见 `requirements.txt`）
- 网络：需要能访问 `quotes.sina.cn`、`qt.gtimg.cn`、`web.ifzq.gtimg.cn`
  （若本机需要代理，设置 `HTTPS_PROXY` / `HTTP_PROXY`）
- 长期持有参考台刷新（`python -m ingest.longterm_refresh` 或页面「刷新」按钮）另需能访问：
  `www.csindex.com.cn`（中证指数官网估值/PE 历史/前十大权重）、`danjuanfunds.com`（蛋卷估值与周频历史）、
  `fundf10.eastmoney.com`（天天基金 F10 基本概况/季报重仓）、`datacenter-web.eastmoney.com`（东财数据中心 10 年期国债）。
  同样遵循 `HTTPS_PROXY` / `HTTP_PROXY`；页面 GET 请求不访问外网，外源失败只影响缓存更新（沿用旧缓存并标 `stale`）
- 部署另需：Docker 24+ 与 Docker Compose v2

## 安装与启动

```powershell
# 1. 装依赖
pip install -r requirements.txt

# 2. 抓数落库（约 60–90 秒，默认 27 只 ETF + 14 个指数含上证综指）
python -m ingest.build_db

# 3. 起服务
python -m uvicorn server.app:app --host 127.0.0.1 --port 8770
# 或
pwsh scripts/run.ps1

# 4.（可选）启用长期持有参考台：复制示例配置 → 只改基金代码 → 离线刷新外部数据缓存
Copy-Item config/funds.example.json config/funds.json
python -m ingest.longterm_refresh
```

打开 <http://127.0.0.1:8770/>；长期持有参考台页面为 <http://127.0.0.1:8770/static/longterm.html>。
`config/funds.json` 是用户运行期配置（已 gitignore，仓库只带示例）；不存在或 `funds` 为空时接口返回
`state="empty_config"` 空态引导，不会 500。

### 采集与自检命令

| 命令 | 用途 |
| --- | --- |
| `python -m ingest.build_db` | 全量采集并原子替换数据库（失败标的 > 3 时保留旧库） |
| `python -m ingest.build_db --offline` | 只重建空表结构，不抓数据 |
| `python -m quant.backtest` | 跑 20 交易日回放，校准阈值并生成 `quant/backtest_result.json` |
| `python -m ingest.longterm_refresh` | 刷新长期持有参考台外部缓存 `data/longterm_market.json`（基金元数据/估值/分位/前十大/季报重仓/10Y 国债）；失败沿用旧缓存并记 `errors`，不写数据库 |
| `python scripts/test_longterm.py` | 长期台后端只读测试（空配置、坏配置 422、等权、目标偏离、估值降级、样本短/stale/覆盖不全、真实库样例对账与禁用词扫描） |
| `python scripts/smoke_api.py` | 既有业务接口 + 长期台接口逐条冒烟（只发 GET，打印关键读数；`--base` 可指向临时端口） |
| `python scripts/backup_db.py` | 在线备份数据库，保留最近 7 份 |

## 功能说明

1. **盘中总览** — 20 只核心 ETF 的 1 分钟成交额合计柱 + 上证综指分时线（双轴）；
   三条累计曲线（今日 / 上一交易日 / 过去 20 日同时点均值）；两张 15 分钟分桶对照
   （历史放量日 vs 常态日）。
2. **分指数异动** — 13 张跟踪指数卡片，显示放量倍数、对数正态 z、**主动净买入（方向）**、
   三态亮灯（正在放量 / 今日曾触发 / 常态）、当日净申赎；点击卡片联动切换中间的分钟柱
   与分时线，红标保留全天。卡片核心池优先，没有核心池标的的指数（中证A500）标 `watch_only`。
3. **托底信号** — 核心池日度净申赎红绿柱（>100 亿标记托底日）+ 单只产品明细表；
   份额源未按日更新时明确标注「未日更」而不是显示 0。
4. **日度资金全景** — 2023-10 以来核心池成交额与上证综指；13 类指数的逐日净申赎矩阵。
5. **收盘复盘** — 收盘后顶部切换为「收盘复盘」，给出结论（全面护盘 / 局部护盘 /
   守指数放个股 / 放量方向不对 / 有买盘没护盘 / 没人上班）+ 关键读数 + 明日可证伪条件。
6. **自动刷新 + 倒计时** — **只在交易时段（盘中）**按北京时间整分钟对齐刷新：每到整分 `:00` 重拉全部接口，
   头部「下次刷新」显示距下一个整分 `:00` 的 `mm:ss`（如北京时间 09:45:04 显示 `00:56`）；刷新页面或一轮刷新结束都重新对齐下一个整分，不会重置成 `01:00`；刷新中显示「刷新中」。盘前 / 午休 / 收盘显示「**休市暂停**」并停止请求，开盘自动恢复倒计时（收盘后开着的页面到下一个交易日 09:30 会自动恢复）。徽标文案统一由 `meta.mode_label` 给出：盘中快照 / 午间休市 / 盘前 / 收盘复盘。
7. **面板说明** — 顶部右上角「面板说明」按钮打开 `web/glossary.html`（状态与名词解释），
   逐项解释徽标状态、亮灯三态、方向 chip、托底日、跨期样本、份额源未日更、各指标口径与局限。
8. **自选管理** — 顶部「自选管理」按钮打开抽屉：按指数分组查看当前监测池，点标签在核心 / 观察间切换，
   输入 6 位代码查询后加入（实时行情取名称、自动猜跟踪指数），可移除、可恢复默认名单；保存即写
   `config/watchlist.json` 并在后台重新采集（约 45–60 秒，完成后页面自动刷新）。
   核心池计入总览合计 / 复盘结论 / 托底信号，观察池只做对照。
9. **长期持有参考台**（`/static/longterm.html`，接口 `/api/longterm/*`）— 面向长期持有的事实监测页（**支持场外相关基金**：ETF 联接、普通场外指数、LOF、指数增强按跟踪指数口径纳入；主动基金可手动填写参考指数作为 `manual_proxy` 代理纳入，见下文配置说明）：
   - **持仓穿透与重叠**：基金 → 跟踪指数/风格映射、按指数与按风格的暴露、同指数重复暴露、集中度（指数 HHI / 有效指数数 / Top1 / Top3 / 基金 HHI）；增强项为「指数前十大成分重叠」与「基金季报前十大重仓重叠」两套披露口径（仅前十大口径下的下界，不混用）。场外指数基金按其跟踪指数代理（`mapping_mode="tracked_index"` + `INDEX_FUND_PROXY_CALIBER` 说明）；主动基金参考指数代理（`mapping_mode="manual_proxy"` + `REFERENCE_INDEX_PROXY` 警告），不代表真实持仓穿透或净值。
   - **估值与赔率**：逐持有指数 PE(TTM)、PB、股息率、ROE、盈利收益率、ERP = 100/PE − 10 年期国债收益率，以及 PE/PB/ERP 历史分位（窗口、样本数、频率、来源与 as_of 随响应返回；缺失字段为 `null` + `missing`，页面显示「暂无估值」）。
   - **回撤与风险**：各持有指数距 1/3 年高点回撤、全样本最大回撤（峰/谷/收复日）、200 日均线偏离、20/60/250 日已实现波动率；组合「指数代理」曲线（1000 起、恒定权重每日再平衡）——用指数价格收益代理基金净值，**不是用户真实账户收益**。
   - **阶段资金面（周度参考）**：配置基金直接口径（`configured_funds`）的 5/20 日累计净申赎估算、连续净申购天数、净申购广度、托底日时间线、按指数资金流、风格相对强弱（价格口径，非资金流）；样本起止日、快照日数、单日区间数与覆盖缺口随响应返回，当前样本极短、20 日累计必然不足，页面必须显著标注。另提供**场内 ETF 指数代理口径**（`flows.etf_proxy`，见下文配置说明与 `docs/API_CONTRACT.md` §13）：场外基金为主的配置下，按持有基金跟踪的指数用本地监测池中对应指数场内 ETF 的真实份额变化给出代理读数（示例配置：8 只代理 ETF、5 日 +36.05 亿元、20 日样本不足、托底 2 日、广度 3/8），并强制标注「场内 ETF 份额代理，仅反映对应指数场内 ETF，不代表你持有的场外基金真实申赎，也不是你的账户」。
   - **纪律/再平衡提醒**：按 `policy` 输出实际暴露相对自设目标的偏离（pp）与容忍带、距 1 年高点回撤是否触及自设复核阈值；未配置 `policy` 时全部为「未配置」状态，不填默认阈值。只陈述事实与用户自设规则状态，不生成买卖建议。
   - 数据来源：本地 `data/dashboard.db`（只读）+ 外部缓存 `data/longterm_market.json`（由 `python -m ingest.longterm_refresh` 或页面刷新按钮离线抓取，只写 `data/` 下独立文件）；页面 GET 请求不打外网。

### 长期持有参考台配置（`config/funds.json`）

- 仓库示例：[`config/funds.example.json`](config/funds.example.json)（**以场外相关基金为主**：易方达沪深300ETF联接A 110020、天弘沪深300ETF联接A 000961、兴全沪深300指数(LOF)A 163407、天弘上证50ETF联接A 001548、易方达上证50增强A 110003、建信中证500指数增强A 000478，另保留 510300 场内 ETF 作对照）；用户复制为 `config/funds.json`（已 gitignore）后修改，服务端每次请求按文件 mtime 自动读取最新配置。
- 最小可用配置只需基金代码（名称/类型/跟踪指数由 F10 元数据缓存自动解析，缓存缺失时回退本地 `etf_basic`，再回退代码本身并标 `degraded`）：

  ```json
  {
    "version": 1,
    "funds": [
      { "code": "110020", "weight": 40 },
      { "code": "000961", "weight": 20 },
      { "code": "110003", "weight": 20 },
      { "code": "000478", "weight": 20 }
    ]
  }
  ```

- `funds[]` 字段：`code`（必填，6 位数字字符串，不可重复）；`name`（可选，手动名称覆盖）；`index` / `index_code`（可选，手动覆盖跟踪指数；两者冲突报 422；仅填 `index` 时必须能按内置别名解析。对主动基金，表示用户显式指定的**参考指数**）；`weight`（可选，相对仓位权重，**全有或全无**：全部省略 → 等权 `equal_default`，只给一部分 → 422；全部给出 → 按相对值归一化，不是金额/市值/份额）。
- **支持哪些基金**（`funds[].mapping_mode` 标明口径）：
  - **指数基金**：`type` 含「指数型-股票」的场内 ETF、场外 ETF 联接（含「联接」）、普通场外指数、LOF、指数增强，只要自动解析出的跟踪指数在已支持指数映射内，一律 `supported=true`、`mapping_mode="tracked_index"`，正常参与暴露/重叠/估值/回撤/资金面/纪律全部聚合；不再因名称含「联接/LOF/增强」或非 ETF 而排除。场外/联接/增强/LOF 附 `INDEX_FUND_PROXY_CALIBER`（info）中性说明：「按跟踪指数代理，非真实持仓穿透，也不代表基金净值」。
  - **主动基金**（股票型/混合型/债券型/货币型等非指数型）：默认 `unsupported`（`mapping_mode=null`，权重进未识别，不参与聚合，提示可手动填写参考指数）。若在配置中显式填写 `index` 或 `index_code` 且能归一为已支持指数，则作为「参考指数代理」纳入：`supported=true`、`mapping_mode="manual_proxy"`、`REFERENCE_INDEX_PROXY`（warn）警告——估值/回撤/暴露/目标偏离/组合指数代理按该参考指数代理；基金季报前十大重仓仍按其实际披露持仓参与 `fund_top10` 重叠参考，但不进入指数成分口径，也不代表真实持仓穿透。手动参考指数不在已支持映射内 → 仍 `unsupported` + `PROXY_INDEX_UNSUPPORTED`。
  - 指数无法解析（`index_code=null`）保持 `degraded` + `INDEX_UNRESOLVED`，可手动 `index`/`index_code`；未识别与 unsupported 权重计入 `exposure.unresolved_weight_pct`。
  - **未知代码/元数据不可信**：F10 缓存必须有有效基金简称才采信其类型；无简称或元数据缺失（如无效代码 `999999`）按 `type="unknown"`、`status="degraded"`、`mapping_mode=null` 处理（名称回退代码、权重进未识别、不参与聚合、不伪造），给 `METADATA_MISSING`+`INDEX_UNRESOLVED`；有有效简称的真实非指数基金（货币基金、主动基金）才走 `unsupported`。刷新时 F10 无有效简称的元数据不写入缓存并记 `errors[eastmoney_f10_jbgk]`。
- `policy`（可选，组合级用户自设规则）：`targets`（按指数代码或内置规范指数名的目标权重，归一化到合计 100%；未覆盖的持有指数偏离为 `not_evaluated`）、`deviation_pp`（偏离容忍度，正数，单位 pp）、`drawdown_review_pct`（回撤复核阈值，正数且 ≤100，单位 %）。未配置的规则返回 `not_configured`。
- 校验失败（JSON 语法错误、`code` 非 6 位、重复代码、`weight` 部分提供、`index` 冲突、`policy` 非法等）→ HTTP 422 中文原因；`funds` 为空或文件不存在 → HTTP 200 `state="empty_config"` 空态。
- **资金面与场外基金**：本地 `etf_share` / `etf_daily` 只覆盖场内 ETF，场外基金（ETF 联接/普通指数/LOF/指数增强/主动基金）没有份额快照与收盘价序列，直接口径会列入 `flows.coverage.missing`；按口径「不完整合计不进入累计、托底判定与广度」，当配置含场外基金时直接口径 `flows.daily[].net_flow_yi` 为 `null`（`status="partial"`）、5/20 日累计为 `insufficient_history`、连续净申购/广度为 `unavailable`、托底 0 条，页面应如实展示「已覆盖 n/m 只；缺：…」而非显示 0（示例配置即为此状态，仅 510300 有份额序列）。
- **场内 ETF 指数代理口径（`flows.etf_proxy`，0.3.0 t8 新增）**：为让场外为主的配置下阶段资金面仍可用，在 `flows` 下追加 `etf_proxy`，**不覆盖**直接口径字段。规则：取 supported 基金映射到的 distinct 指数（`tracked_index` 与 `manual_proxy` 均计入）；每个指数从本地 `etf_basic` 监测池选跟踪它的场内 ETF——优先 `grp=core`，该指数没有 core 时用 watch 全部；跨指数并集去重、每只只算一次；用这些 ETF 的真实份额变化×当日收盘估算净申赎，沿用 70% 份额可信度规则、`span_days=1` 才进累计/托底/广度、跨期进 `bridged`、样本短照实。合计只对「全部代理 ETF 齐全且市场可信」的单日给数值，覆盖不全/无数据返回 `null` + `partial`/`unavailable`，不拿个别 ETF 数据冒充完整；`by_index[]` 每指数只取决于自己的代理 ETF，不因其它指数缺数据被阻塞。`label`/`basis`/`notice` 与 warning `ETF_PROXY_CALIBER` 必须显著展示：**「场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。」** 示例配置实测：跟踪 沪深300/上证50/中证500 → 代理 ETF 8 只（159919、510300、510310、510330、510050、159922、510500、512500），13 个单日有效样本，5 日 +36.05 亿元、20 日 `insufficient_history`（13/20）、连续净申购 0 日、广度 3/8=37.5%（指数层面 1/3）、托底 2 日（11-30 +192.65、12-07 +173.74 > 100 亿），按指数最新/5 日：沪深300 +1.39/−1.94、上证50 −1.95/−5.98、中证500 −14.98/+43.97 亿元。`topup` 阈值仍读 `quant/config.json`，但 scope 为「代理 ETF 合计」，与 `/api/topup`（核心池）和直接口径均不可互相替代。字段详见 `docs/API_CONTRACT.md` §13.2 `flows.etf_proxy`。
- 外部缓存 `data/longterm_market.json` 过期（`fetched_at` 超 3 天或估值日早于本地最新交易日）→ 旧值照常展示并标 `stale` + `CACHE_STALE`；配置新增代码/指数而缓存指纹不匹配 → `CACHE_CONFIG_MISMATCH`，新指数暂显示「暂无」，点击刷新或运行 `python -m ingest.longterm_refresh` 即可。
- 字段、单位、状态与错误码详见 [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) §13；公式与口径详见 [`docs/LONGTERM_SPEC.md`](docs/LONGTERM_SPEC.md)。

方向校验是贯穿全页的一条规则：放量必须配主动净买入同向才更像护盘。2026-12-14 的实例是
科创50 峰值 13.95× 且主动净买入 +24.66 亿，而沪深300 为 −4.19 亿、中证1000 −7.93 亿——
这类分歧正是看板要看的东西。

### 口径要点（错一条结论就废）

- **同时点对齐**：不能拿半天成交额去除以全天均额。基线用「过去 20 个交易日同一时刻已走完全天的比例」，分子分母都代表「到此刻为止」。
- **5 分钟桶打分**：1 分钟成交额约是 5 分钟桶的 1/5，直接比会系统性低估 5 倍；且 1 分钟过灵敏。
- **对数正态**：分钟成交额严重右偏厚尾，直接套正态会疯狂误报；先取 ln 再套正态，阈值由回测校准，不硬卡理论概率。
- **屏蔽窗口**：按 5 分钟桶标签对齐——开盘桶 `09:35`（含 09:30–09:35 竞价与开盘脉冲）与收盘桶 `15:00`（含尾盘竞价）不报警，柱子照画。
- **亮灯保留**：触发后保留 5 分钟，分钟图红标保留全天。
- **亮灯三态**：`alert_state`（此刻仍在保持期）/ `alert_today`（今日曾触发，收盘复盘用）/ 常态。
- **校准阈值**：`倍数 ≥ 5.25 且 z ≥ 2.25`（默认名单下 17 个交易日回放：召回 71.6%、日均亮灯事件 7.06 次），阈值为回测产物，不手工改；**改名单后应重跑 `python -m quant.backtest`**。
- **自选与历史池分离**：`assets/huijin_pool.json` 是只读的 2025 年报汇金历史持仓池（给老成员标 `huijin_yi`）；`assets/watchlist.default.json` 是默认监测池（核心 20 + 观察 7）；运行期实际名单在 `config/watchlist.json`（首次运行自动从默认生成，已 gitignore，由面板写入）。新增的 ETF 没有历史标注，显示「—」，不代表汇金持有。
- **份额可信度**：同市场 ≥70% 标的两日份额不变 → 该市场份额源未日更，不给数字。
- **主动净买入** ≠ 资金净流入，也 ≠ 基金申赎；只用来看方向。

完整的接口字段见 [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md)，
算法与回测结论见 `docs/ALGORITHM.md`、`docs/REPORT_BACKTEST.md`。

## 部署（一条命令启动）

前置：Docker 24+ 与 Docker Compose v2（Docker Desktop 自带）。

```bash
cd deploy
docker compose up -d --build
```

就这一步，打开 <http://localhost:8080> 即可，默认口令 `viewer / etf-dashboard`
（**公网部署前务必改掉**）。

首次启动会自动完成：构建镜像 → app 容器发现没有数据库、自动采集一次（约 45 秒）
→ caddy 用明文口令现算哈希并启动 → 健康检查通过后对外服务。全程不需要手工生成
口令哈希，也不需要预先准备数据库。

Windows 上想连随机口令一起自动生成：

```powershell
pwsh deploy/up.ps1     # 首次运行生成随机口令的 deploy/.env，然后启动
```

Linux VPS 用 `sh deploy/up.sh`，行为一致。

### 三个容器

| 容器 | 作用 | 说明 |
| --- | --- | --- |
| `etf-app` | FastAPI + 静态页面 | 首次启动自动采集；健康检查为 `/api/meta` |
| `etf-collector` | 定时采集 | 只在**交易时段 08:55–11:32、12:58–16:10** 每 5 分钟跑一次（午休 11:33–12:57 跳过），夜间不打扰数据源；失败保留旧库 |
| `etf-caddy` | 反代 + BasicAuth | 启动时用 `BASIC_AUTH_PASSWORD` 现算哈希；默认只暴露 8080 |

### 换成域名 + 自动 HTTPS

1. `deploy/.env` 里写 `SITE_ADDRESS=dashboard.example.com`
2. 取消 `docker-compose.yml` 中 caddy 的 `80:80` / `443:443` 端口注释
3. `docker compose up -d`

域名解析到本机且 80/443 可达时，Caddy 自动签发证书；境内服务器需先完成 ICP 备案。
默认只映射 8080，就是为了避开「本机已有站点占用 80/443」这个最常见的启动失败原因。

### 常用运维命令

```bash
docker compose ps                                        # 状态
docker compose logs -f app                               # 服务日志
docker compose down                                      # 停止（保留 data/ 与证书卷）
docker compose up -d --build                             # 改代码后重建
rm ../data/dashboard.db && docker compose restart app     # 强制重新采集
```

数据落在宿主机 `../data`（容器重建不丢），备份用 `python scripts/backup_db.py` 挂定时任务。

### 发布镜像（GitHub Actions → GHCR）

工作流文件：`.github/workflows/docker-publish.yml`，只需 push 即可触发，无需任何额外配置。

| 触发 | 产物 |
| --- | --- |
| push 到 `main` | `ghcr.io/<owner>/<repo>:latest` |
| push 任意 tag（如 `v0.1.0`） | `ghcr.io/<owner>/<repo>:v0.1.0`（tag 名原样作镜像标签，**不会移动 latest**） |

```bash
# 发版：主分支更新 → latest
git push origin main

# 发版：打 tag → 同名镜像标签
git tag v0.1.0 && git push origin v0.1.0
```

镜像同时构建 `linux/amd64` 与 `linux/arm64`。首次发布后到仓库的 Packages 页面确认包可见性
（默认私有：要么改成 Public，要么使用者先 `docker login ghcr.io`）。

使用已发布的镜像（不本地构建）：

```bash
cd deploy
ET_IMAGE=ghcr.io/<owner>/<repo> ET_TAG=latest docker compose pull app collector
ET_IMAGE=ghcr.io/<owner>/<repo> ET_TAG=latest docker compose up -d --no-build
```

说明：本仓库 origin 为 `sulele89757/etf-dashbord`，对应镜像名 `ghcr.io/sulele89757/etf-dashbord`。
若在 GitHub 上把仓库改名，工作流里的 `github.repository` 会自动跟随，无需改文件。

### 独立单文件部署（只用已发布镜像）

不想带源码或 `deploy/` 目录，只需拷走仓库根目录的 `docker-compose.standalone.yml` 一个文件：

```bash
# 私有包先登录（公开包可跳过）
echo <带 read:packages 的 GitHub PAT> | docker login ghcr.io -u <GitHub 用户名> --password-stdin

docker compose -f docker-compose.standalone.yml up -d
# 打开 http://<主机>:8080，默认口令 viewer / etf-dashboard
```

- 镜像默认 `ghcr.io/sulele89757/etf-dashbord:latest`，用 `ET_IMAGE` / `ET_TAG` 可换仓库或换版本（如 `ET_TAG=v0.1.0`）。
- 同一个文件完整带齐 app / collector / caddy 三件套，Caddyfile 内联在 `configs.caddyfile.content` 里，无需额外文件；要求 Docker Compose ≥ 2.23。
- 数据库落在 compose 文件同级的 `./data/`；`SITE_ADDRESS`、`BASIC_AUTH_USER`、`BASIC_AUTH_PASSWORD` 等变量与 `deploy/.env.example` 同名同义。
- 前端缓存：`web/index.html`、`web/glossary.html` 中的静态资源带 `?v=0.2.2` 版本查询串，首页与 `/static/*` 返回 `Cache-Control: no-cache, must-revalidate`（ETag 命中仍 304）。发版改过 `web/` 后请把这两处 `v` 递增并重新构建；用户普通刷新即可拿到新前端，升级部署后若仍见旧界面先确认镜像 tag 已更新。

## 已知问题与注意事项

1. **名单不等于当前持仓。** 默认核心池（20 只、7 类主流宽基）是按规模/流动性推荐的监测池，可自定义；只有历史池 24 只曾在 2025 年报中实名披露为汇金重仓（`huijin_yi` 仅作历史标签）。2026 年起已无实名持仓披露，真实持仓不可验证；新加入的 ETF 更不代表汇金持有。
2. **日成交额误差 1–2%。** 新浪日线接口不给 `amount`，按 `volume × close` 近似；近 20 个交易日因有 5 分钟真实额，误差为 0。
3. **份额只有 13–14 天历史。** 初始份额快照来自第三方回填，之后靠每日收盘快照累积；托底日样本数会随天数增长。
4. **日线源当日数据要收盘后才更新**，`/api/daily` 已用当日分钟数据补最后一根，但收盘前该值不完整。
5. **公开行情源的份额字段不稳定**：沪市曾整片不更新，遇到 `trust.markets = stale` 时页面会隐藏数字。
6. **东财接口可能限流**（`RemoteDisconnected`），因此新浪是主源、东财是兜底；采集失败超过 3 个标的会放弃本次替换。
7. **`--offline` 会清空数据**（只建空表），不要在正式库上误用。
8. **长期台份额样本极短**：`etf_share` 当前仅自 2026-11-16 起 16 个快照日、13 个相邻单日区间，20 日累计净申赎样本不足（接口返回 `net_flow_yi=null`、`status="insufficient_history"`，不拿已有天数相加冒充）；随每日收盘快照累积。净申赎为「份额变动 × 收盘价」估算，不是官方申赎确认；份额源未日更（70% 规则判 `stale`）时不给数字。
9. **长期台估值覆盖不均**：PE(TTM) 以中证官网为主源（快照 `peg` 或 `indexCsiDsPe` 日频历史），未覆盖/失败回退蛋卷 `pe`（周频）；PB/股息率/ROE 仅蛋卷覆盖的 8 个指数（缺失时 PB/股息率回退中证快照）；股息率历史分位无可靠免费源（恒为 `null`）；创业板50（399673）无任何估值源 → 显示「暂无估值」。不同指数 PE 来源不同，跨指数读数严格可比性有限；每个字段带 `*_source` / `*_as_of`。
10. **股票级重叠只是披露前十大口径的下界**：指数前十大成分仅覆盖中证/上证系列（深证系 399006 等未覆盖，列入 `uncovered_index_codes`）；基金重仓来自最新季报（当前 2026-09-30，滞后一个季度）。两者都不代表实时或全部持仓，不能当完整穿透。
11. **组合指数代理不是真实账户收益**：用跟踪指数价格收益（不含分红再投资、管理费、托管费、交易成本、跟踪误差与折溢价）按配置相对权重恒定权重每日再平衡合成，权重不是持仓市值或成本，历史仅自 2023-10-09 起；仅作回撤/风险代理读数。
12. **长期台外部公开源可能限流或改版**：中证 `indexCsiDsPe` 单只耗时可达十余秒、蛋卷接口需特定 Referer、天天基金 F10 为 HTML 页面、东财数据中心每页最多 500 条（国债需 19 页）。刷新失败沿用旧缓存同一键并标 `carried_from`、`errors[]` 记录原因；旧缓存也没有的字段返回 `null`「暂无」，绝不编造。缓存缺失/损坏时估值与股票级重叠降级，本地库模块（暴露/风险/资金面/纪律）照常。
13. **长期台只做事实监测与用户自设规则提示**：`discipline[].message` 的「触发」只代表用户自设阈值条件成立，不是交易指令；「托底日」是配置基金单日估算净申赎超过 `quant/config.json` 阈值的观察标签，scope 与主看板 `/api/topup`（核心池口径）不同，同一天结果可能不同，两处互不替代。
14. **长期台场外基金与资金面覆盖**：本地 `etf_share` / `etf_daily` 只覆盖场内 ETF；场外 ETF 联接/普通指数/LOF/指数增强/主动基金没有份额快照与收盘价序列，直接口径 `flows`（`configured_funds`）会将其列入 `flows.coverage.missing`，按口径单日合计为 `null`（不完整合计不进入累计/托底/广度/连续天数），不是 0——示例配置（场外为主）下直接口径即为此「覆盖不全/样本不足」降级状态（仅 510300 有份额序列）。**阶段资金面的可用读数来自并列追加的 `flows.etf_proxy`（场内 ETF 指数代理口径）**：按持有基金跟踪的指数用本地监测池中对应指数场内 ETF 的真实份额变化估算（示例：8 只代理 ETF、5 日 +36.05 亿元、20 日样本不足、托底 2 日、广度 3/8），显著标注为「场内 ETF 份额代理，仅反映对应指数场内 ETF，不代表你持有的场外基金真实申赎，也不是你的账户」；它不覆盖直接口径，也不伪造场外基金每日份额。代理 ETF 覆盖不全（如新纳入 ETF 尚无份额历史）或份额源 stale 时，合计与对应指数如实 `partial`/`null`，不得用个别 ETF 数据冒充完整。场外基金的估值/回撤/暴露/重叠/纪律不受影响。
15. **场外指数基金按跟踪指数代理**：ETF 联接、普通场外指数、指数增强、LOF 的暴露/估值/回撤均按其跟踪指数口径计算（`mapping_mode="tracked_index"`），不是基金真实持仓穿透，也不代表基金净值；指数增强的主动偏离、联接基金的现金仓位/费用与跟踪误差未建模。主动基金仅在用户显式填写 `index`/`index_code` 时以参考指数代理（`manual_proxy`）纳入，其季报前十大重仓仍按实际披露参与 `fund_top10` 重叠参考，不代表全部持仓。
16. **长期台季报前十大重仓按表头解析并做值域校验（t9 修复 F2）**：天天基金 F10 旧年度页面为七列表格（第 7 列是「持仓市值（万元）」）、当期页面为九列；解析按 `<thead>` 表头列名定位「占净值比例」列（兼容空白/百分比/千分位），不再按固定下标取列，报告期取「截止至」并与标题季度交叉校验。每只权重须在 `(0,100]`、前十大合计须在 `(0,100.5]`、`top10_weight_pct` 与个股合计一致，否则本次解析判失败：刷新记入 `errors`（`eastmoney_f10_jjcc`，带原因）、不写/不覆盖缓存、有效旧缓存保留并标 `carried_from`、坏旧缓存丢弃；摘要「基金重仓 x/N」只统计本次真正成功的条数并给「失败 N 项」。读取旧缓存时同样校验：异常值（如历史错列产生的 `4122829.66` / `792367.85`）不展示、不参与 `fund_top10` 重叠，列入 `fund_top10.invalid_fund_codes/invalid_holdings` 并给 `FUND_HOLDINGS_INVALID`（warn）。当年页面为空才回退上一年，任一年解析失败立即抛错不静默回退；真实页面 fixture 见 `scripts/fixtures/jjcc_*.txt`。
17. **长期台未知基金代码状态（t9 修复 F4）**：F10 缓存必须有有效基金简称才采信其类型；无简称/元数据缺失（如无效代码 `999999`，其 F10 页面返回「货币型」但无简称）按 `type="unknown"`、`status="degraded"`、`mapping_mode=null` 处理，权重进未识别、不参与聚合、不伪造，并给 `METADATA_MISSING`+`INDEX_UNRESOLVED`；有有效简称的真实非指数基金（货币基金 `000198`、主动基金 `110022` 等）才按 `unsupported` + `FUND_TYPE_UNSUPPORTED` 处理。刷新侧 F10 无有效简称的元数据不写入缓存并记 `errors[eastmoney_f10_jbgk]`。

## 目录结构

```
etf-dashboard/
├── assets/huijin_pool.json   # 2025 年报汇金历史持仓池（只读，24 只，仅作历史标注）
├── assets/watchlist.default.json  # 默认监测池：核心 20 + 观察 7
├── config/funds.example.json # 长期持有参考台配置示例（复制为 config/funds.json 后修改，后者已 gitignore）
├── config/watchlist.json     # 运行期自选名单（首次运行自动生成，面板「自选管理」维护）
├── data/dashboard.db         # SQLite（采集生成，已 gitignore）
├── data/longterm_market.json # 长期台外部数据缓存（刷新脚本生成，已 gitignore；只读服务端）
├── deploy/                   # Dockerfile / compose / Caddyfile / .env 示例
├── docs/                     # 接口契约、数据源、算法、回测报告、验收报告、长期台规格（LONGTERM_SPEC.md）
├── ingest/                   # 免费源采集（新浪 / 腾讯 / 东财兜底）与落库；longterm_refresh.py / longterm_sources.py 为长期台离线刷新
├── quant/                    # 异动打分与回测校准
├── scripts/                  # 启动、冒烟、备份、长期台只读测试（test_longterm.py）
├── server/                   # FastAPI 接口层 + SQLite 访问层；longterm.py 为长期台路由与计算
└── web/                      # 静态看板（ECharts 本地内置）
```

## 合规说明

本看板输出的是**量价推测**，不是投资建议，也不是对任何机构当日交易的确认。
分钟放量只代表交易活跃度突变，公开行情无法识别买方身份；份额数据为 T+1 披露。

长期持有参考台的固定免责声明：「本页仅基于公开数据做事实监测与用户自设规则提示，不构成投资建议，也不代表任何机构持仓或交易确认。」
其估值/分位/成分/重仓/国债为公开数据缓存，可能延迟或调整，以数据源为准；纪律提醒只复述用户自设规则与事实读数，
不输出买入/卖出/加仓/减仓建议、目标价或仓位建议，也不产生任何交易指令。
