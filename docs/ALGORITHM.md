# 异动打分算法说明（ALGORITHM）

> 本文说明 ETF 异动看板「亮灯」背后的口径、参数与误差来源，结论全部来自
> `python -m quant.backtest` 的逐日回放（17 个可评分交易日、8 973 条观测、72 个真值桶）。
> 回测细节与完整曲线见 [REPORT_BACKTEST.md](REPORT_BACKTEST.md)。

---

## 1. 最终口径

### 1.1 判定链（`quant/anomaly.py: score()`）

```
对「指数 × 交易日 × 5 分钟桶」逐个判断：
  1) 屏蔽窗口内           → 不报警（柱子照画）
  2) 成交额 < min_alert   → 不报警（小额桶波动大，报了也是噪声）
  3) 倍数 = 成交额 / 同刻历史中位数
     z    = (ln 成交额 − 同刻 ln 均值) / 同刻 ln 标准差
     倍数 ≥ multiple_threshold 且 z ≥ z_threshold  → 报警
```

三个「同刻」都是指**过去 N 个交易日的同一个 5 分钟桶**，不是全天均值。

### 1.2 当前参数（`quant/config.json`）

| 参数 | 值 | 含义 |
| --- | --- | --- |
| `multiple_threshold` | **5.25** | 同刻中位数倍数门槛（主判据） |
| `z_threshold` | **1.75** | 对数正态 z 门槛（**噪声地板**，不是主判据） |
| `threshold_mode` | `"and"` | 两个门槛的合成方式：`and` 交集 / `or` 并集 |

回测表现：**recall 70.8%（51/72）、日均报警 12.12 桶次 = 8.47 个亮灯事件、
日均误报 9.12 桶次、精确率 24.8%**。

### 1.3 为什么是「倍数为主、z 当地板」

- **倍数门槛负责业务语义**：「现在是平时同刻的 5 倍以上」这句话业务方看得懂，
  而且它直接对应「人工大柱」的定义（真值代理就是「当日最大桶 ≥ 5 倍同刻中位数」）。
- **z 只负责削噪声**：z 按每个桶自己的 σ 标准化，σ 大的桶（小成交额指数）会被系统性放过。
  实测真值桶的 z 中位数只有 2.51、p25 只有 1.99；**z 一旦抬到 2.0 以上，就砍掉 26% 的真值桶**
  （真值里 z ≥ 2.0 的只有 53/72）。
- **上一版的教训**：`z = 4.75` 在 σ=0.72 的桶上等价于要求 **30 倍**同刻中位数（σ=1.0 时是 115 倍），
  于是 recall 只有 12.5%——看板几乎不亮。这正是「为了压误报把大柱子全漏掉」的典型失败。

### 1.4 为什么是交集（and）而不是并集（or）

- **在同一对门槛下，并集永远优于交集**：上一版配置（倍数≥4.0 & z≥3.2）交集只有 29.2% 召回，
  并集有 81.9%。交集会同时漏掉「量放大了但 z 不高」与「z 高但绝对量不大」两类真值。
- **但在最优操作点上，交集略优**：一旦倍数门槛降到 5~6 倍，z 侧能额外贡献的命中接近 0，
  并集只剩「多报」的部分（并集最优点 12.94 报警/日、167 误报；交集 12.12 报警/日、155 误报）。
- **结论**：并集是「救回被高 z 门槛残杀的那一半召回」的工具；
  当 z 已经降到地板位（1.75）时，交集更划算，且与 `anomaly.score()` 的默认语义一致。

---

## 2. 为什么用「同一时点」基线

ETF 的 5 分钟成交额有极强的**日内 U 形结构**：开盘 5 分钟与尾盘 5 分钟的成交额可以是
午间平静时段的 10 倍以上。若用「全天均值」做分母：

- 早盘永远「放量」——分母还没长起来；
- 午盘永远「缩量」——分母已经被早盘撑大；
- 阈值只能靠不断调高来压误报，最后把真正的异动也压掉了。

所以基线按「过去 N 个交易日的同一个 5 分钟桶」分别估计（`build_baseline`），
每个桶有自己的中位数、ln 均值与 ln 标准差。这样比较的是**同一时点的相对异常**，
天然扣掉了 U 形结构。

**代价**：每个桶只有 ~20 个样本，σ 的估计噪声很大（见 3.5 节的「σ 漂移」）。
这是本口径最主要的统计弱点，无法用调参解决，只能靠延长 `baseline_days` 缓解。

---

## 3. 五种口径的误差来源（结合本次回测数据）

### 3.1 5 分钟同刻中位数倍数（当前主判据）

- **优点**：可解释性最强；召回最高（倍数≥5.0 时 81.9%，已接近理论上限 81.9%）。
- **误差来源：完全不考虑波动率。** 同样是「5 倍」，在 σ=0.5 的桶上是 4σ 级别的事件，
  在 σ=2.0 的小指数桶上只是日常噪声。实测：倍数≥5.0 时精确率只有 22.0%，
  误报 12.29 次/日；2026-11-27 单日贡献 39~44 次误报（各口径）。
- **什么时候会坑**：小成交额指数（上证180 桶中位 80 万元、中证800 157 万元）的
  「当日最大桶 ≥ 5 倍中位数」几乎天天成立，这些桶大量进入候选，靠 `min_alert` 才挡住一部分。
- **结论**：适合做主判据，但必须配 `min_alert` 与一个低 z 地板。

### 3.2 对数正态 z

- **优点**：自带波动率归一，跨指数可比。精确率随门槛单调上升：z≥2.0 时 11.0%、z≥5.0 时 22.6%，
  但那是靠「几乎不报警」换来的（z≥5.0 时只有 1.82 次/日、召回 9.7%）。
- **误差来源：σ 是逐桶估计的，而 σ 大的桶恰好是倍数最容易被放大的桶。**
  全样本 σ 中位数 0.72、p75 1.00、p90 1.33；真值桶的 σ 中位数 0.99。
  同一个 z 门槛在不同桶上对应的倍数差一个数量级：
  `z=1.75` 在 σ=0.72 处是 **3.5 倍**，在 σ=2.0 处是 33 倍；
  `z=4.75` 在 σ=0.72 处是 **30 倍**，在 σ=1.0 处是 115 倍。
- **实证**：72 个真值桶的 z 分布为 p25=1.99、p50=2.51、p75=3.45。
  也就是说**一半以上的真值桶 z < 2.5**。把 z 当主判据必然大量漏报。
- **具体例子**：2026-11-24 中证800 14:35 的桶是 **28.2 倍**同刻中位数，z 却只有 **1.30**
  （该桶 σ≈2.56）。业务上最该看的大柱，统计上被判为「很正常」。
- **结论**：z 只能当地板用（≤1.75），不能当主判据。

### 3.3 当日均值倍数（退化口径）

定义：`本桶成交额 ÷ (本桶之前当日已过桶的均值)`。注意分母**不含本桶**——
若含本桶会自压制（当日第 1 桶倍数恒为 1），退化成没有判别力。

- **误差来源一：分母随当日形态漂移。** 它衡量的其实是「当日形态」而不是「同刻异常」：
  全天温和放量时分母变大、倍数集体失灵；全天缩量时分母变小、倍数集体爆表。
- **误差来源二：结构性放量直接打爆它。** 13:05 的分母是「上午的桶均值」，
  14:55 的分母是「全天的桶均值」，午盘开盘补单与尾盘调仓会把倍数推到极端：
  实测 13:05 桶的当日均值倍数最大值 38.79、14:55 桶 54.98。
- **误差来源三：早盘反而被压制。** 09:35 是开盘 5 分钟桶、几乎永远是上午最大的桶，
  分母天然很大，所以早盘倍数上不去（09:40 最大值仅 6.19）。**「会被早盘拉高」这个假设
  被数据否掉了**：它的报警只有 3.4% 落在 09:35-10:30，却有 **53.8% 挤在 14:05-15:00**。
- **数据**：达到 75% 召回要 15.18 次报警/日（交集方案 70.8% 召回只要 12.12 次/日）。
- **结论**：不适合做报警口径；可作为「当日形态」的辅助展示。

### 3.4 5 分钟量比（本桶 ÷ 前一桶）

- **误差来源一：分母是单个桶，噪声极大。** 实测量比 p50=0.94、p90=2.56、p99=17.92、max=1139。
- **误差来源二：它测「变化率」而不是「水平」。** 一根已经很高的柱子只要与前一桶持平就不报警；
  一根低位小柱突然翻 5 倍就报警——与「人工大柱」的业务含义错位。
- **误差来源三：小额桶占绝对多数。** 量比≥5.25 时 `min_alert` 一口气挡掉 245/387 次候选（63%）。
- **数据**：整条曲线 recall 最高只有 63.9%（在 67.71 次/日的报警量下），**摸不到 70% 底线**。
- **结论**：不适合做报警口径；可作「瞬时脉冲」辅助展示。

### 3.5 1 分钟量比（样本不足，不下结论）

- 库里 `etf_minute1` 只有 **1 个交易日**（2026-12-14），没有 1 分钟历史基线，
  只能用「5 分钟同刻中位数 ÷ 5」近似（1 分钟额 ≈ 同桶 5 分钟额的 1/5，两者不可直接比）。
- 单日结果：hits 4 / misses 11 / false_alarms **55**，recall 26.7%，一天报 59 次。
- **明确结论：样本不足 1 天，不可作为结论依据。** 方向上看，1 分钟粒度噪声占比更高，
  且 `min_alert` 的杀伤面更大（挡下 184 次候选）。

### 3.6 补充：σ 的估计噪声（所有口径共同的弱点）

每个桶的 σ 只由 ~20 个历史样本估出来，误差很大。σ 每低估 10%，z 就高估 10%，
在一个 σ=0.7 的桶上相当于把 3.5 倍的桶看成 3.8 倍。
这是「z 门槛必须留在地板位」的另一个理由：地板位对 σ 的估计误差不敏感。

---

## 4. 对数正态为何优于原始正态

### 4.1 直观原因

5 分钟成交额是**严重右偏的厚尾分布**（正数、下界接近 0、上界可以几十亿）。
原始正态假设「均值 ± 若干倍标准差」对称，在这种分布上会做两件错事：

- 下尾：成交额不可能为负，正态会给负值分配概率，等于把下尾的概率挤到上尾；
- 上尾：厚尾让「3σ 以上」的真实频率远高于正态的 0.1%。

先取 `ln` 再套正态，把「倍数关系」变成「加法关系」，右偏被拉直，尾部假设才勉强成立。

### 4.2 实测：名义 0.1% 分位下的理论次数 vs 实际次数

对全部 8 618 条有基线的观测，分别用「原始正态 z」与「对数正态 z」统计上尾超过名义分位点的条数：

| 口径 | 名义分位 | 理论次数 | 实际次数 | 实际/理论 |
| --- | --- | --- | --- | --- |
| 原始正态（对原始成交额标准化） | 0.1%（z≥3.09） | 8.6 | **486** | **56 倍** |
| 对数正态（对 ln 成交额标准化） | 0.1%（z≥3.09） | 8.6 | **166** | **19 倍** |
| 原始正态 | 1%（z≥2.33） | 86.2 | **693** | **8 倍** |
| 对数正态 | 1%（z≥2.33） | 86.2 | **334** | **4 倍** |

**读法**：

1. 原始正态在 0.1% 分位上**理论上该出 8.6 次，实际出了 486 次**——差 56 倍。
   如果按「0.1% 分位」去设阈值，会得到每天几十次误报，完全不可用。
2. 对数正态把误差从 56 倍压到 19 倍，**方向正确但仍然远未达标**：
   19 倍说明「ln 之后仍然厚尾」，而且 σ 是样本估计的（20 个样本），
   样本内标准化天然低估尾部概率。
3. **所以阈值绝不能按理论分位取，必须由回测校准**——
   这正是 `anomaly.py` 文件头写「输出不是概率而是异常程度」的原因，
   也是本次校准把 z 定在 1.75（而非 3.09）这种「看起来不显著」的位置的原因：
   **z 在实务里只是一个排序刻度，不是一个可以换算成概率的统计量。**

### 4.3 为什么仍保留对数正态而不是换成经验分位

经验分位（例如「超过历史 99 分位就报警」）在每桶只有 20 个样本时不可行——
99 分位需要至少 100 个样本才有意义，20 个样本的 99 分位就是最大值本身，会退化成「永远不报」。
对数正态 + σ 估计是在「样本极少」与「尾部失真」之间的折中。

---

## 5. 屏蔽窗口与 5 分钟状态保持的业务含义

### 5.1 屏蔽窗口（`mask_windows`）

配置：`[["09:30","09:34"], ["14:56","15:00"]]`。

**业务含义**：开盘集合竞价后的前几分钟与尾盘调仓时段，成交额天然是全天最大的，
在这两段报警没有任何信息量（每天都亮）。所以「屏蔽报警、不屏蔽数据」——
柱子照画，红标照留（`markers` 全天保留），只是不点亮灯。

**实测发现两个问题**：

1. **`09:30-09:34` 对 5 分钟口径完全无效**。5 分钟桶的标签是桶末（09:35、09:40…），
   永远落不进 09:30-09:34。实测 187 次屏蔽命中**全部**来自 15:00 桶。
   这条配置目前只对 1 分钟数据（09:31~09:34）有意义。
2. **尾盘屏蔽会造成「漏报 + 误报」双输**。15:00 桶被屏蔽 → 若它是真值，就是一次漏报；
   而它的邻居 14:55 桶（同一根尾盘巨量被拆成的另一根柱子）不在屏蔽窗口内，
   会被当成一次独立报警 → 记一次误报。
   实例：2026-11-20 上证50 的 15:00 桶是真值（被屏蔽，不能报警），14:55 桶报了警（50.2 亿元）却被记为误报。

**建议**：要么把窗口改成 `["09:35","09:40"]`（覆盖 5 分钟的第一个桶），
要么在文档与前端注明「仅对 1 分钟口径生效」，并考虑把尾盘窗口扩到 `14:50-15:00` 以免出现邻居误报。

### 5.2 5 分钟状态保持（`hold_minutes`）

配置：`hold_minutes = 5`。

**业务含义**：亮灯后保持 5 分钟再熄灭。盯盘的人不可能每秒盯着看，
一次异动如果只亮 1 秒，低头回个消息就错过了。5 分钟 ≈ 一个 5 分钟桶的长度，
所以「一次异动 = 一次连续亮灯」在体感上是对的。

**回测里的体现**：回测把「同一指数相邻（正好差 5 分钟）的报警桶」合并成一个**事件**，
合并比实测为 **1.43**（选定口径：12.12 桶次/日 → 8.47 事件/日）。
也就是说：**用户实际看到的报警次数比桶次少约 30%**，
报告里两个数都给（桶次用于预算考核，事件用于体验评估）。

**注意**：`hold_minutes` 只影响「灯亮多久」，不影响「报几次」——
`alert_count` 仍然按桶计。如果要让前端计数也按事件算，需要改 `series_state`，属于遗留问题。

---

## 6. 参数含义与调参建议

### 6.1 参数表

| 参数 | 当前值 | 含义 | 调它会发生什么 |
| --- | --- | --- | --- |
| `multiple_threshold` | 5.25 | 同刻中位数倍数门槛（主判据） | 升 → 报警少、召回降；5.0~6.5 是曲线最陡段，每 0.5 倍约换 2~3 个百分点召回 |
| `z_threshold` | 1.75 | 对数正态 z 门槛（噪声地板） | 升到 2.0 就掉 6.9 个百分点召回（70.8%→63.9%）；升到 3.0 以上只剩不到四成。**不要超过 2.0** |
| `threshold_mode` | `"and"` | 门槛合成方式 | `or` 召回更高但报警量翻倍（同一对门槛下 6.00→23.71 次/日） |
| `baseline_days` | 20 | 建基线的交易日窗口 | 越大越稳、但对市场风格变化越迟钝；低于 10 时 σ 估计噪声显著变大 |
| `hold_minutes` | 5 | 亮灯保持时长（分钟） | 只影响灯的持续，不影响报警次数；设 0 会导致灯一闪而过 |
| `mask_windows` | 09:30-09:34 / 14:56-15:00 | 屏蔽报警的时间窗 | 见 5.1；第一段对 5 分钟口径无效 |
| `topup_threshold` | 100.0 | 托底信号日净流入门槛（亿元） | 与异动报警无关，属于另一个功能（`/api/topup`） |
| `min_alert_amount_yi` | 0.1 | 单桶最小成交额（亿元） | 升 → 小指数被彻底静音、误报降但漏报升；降 → 小指数噪声涌入。**这是最该改成「分指数自适应」的参数** |
| `calibrated_at` | 时间戳 | 校准时间 | 由 `backtest.py` 自动写入，不要手改 |
| `calibration_note` | 说明文本 | 校准口径与结果摘要 | 由 `backtest.py` 自动写入 |

### 6.2 调参流程（可复现）

```bash
python -m quant.backtest      # 只读数据库，重跑回测 → 自动回填 config.json 与 backtest_result.json
```

脚本会打印 6 张曲线表（倍数 / z / z 地板 / 均值倍数 / 量比 / 交集并集对比），
选点规则写在 `select_point()`：先满足 `recall ≥ 0.70` 与 `报警 ≤ 8 次/日`，再取误报最少；
约束不可行时**守住召回、让预算略微超标，并明确标记「未达标」**。

### 6.3 调参建议（按优先级）

1. **不要为了压误报而抬高 `z_threshold`**。这是上一版翻车的根因：
   z 从 1.75 抬到 2.0（倍数门槛不动），召回立刻从 70.8% 掉到 63.9%；
   抬到 3.0 以上只剩不到四成（曲线 E：倍数≥5.0 且 z≥3.0 → 38.9%），
   而看板的价值就在于「亮得出来」。
   判断标准应该是「召回能不能守住 70%」，而不是「误报是不是降到了 0」。
2. **`min_alert_amount_yi` 改为分指数自适应**。现在 0.1 亿元的全局绝对值让
   上证180（桶中位 80 万元）、上证180金融（104 万元）永久静音，而这两个指数贡献了
   22/72 的真值桶。建议改成「该指数近 20 日桶中位数的 8~10 倍」之类，
   既保留小额过滤，又不至于把整个指数关掉。**这需要改 `anomaly.py`，不在本次授权范围内。**
3. **`mask_windows` 的第一段应改到 `09:35-09:40`**，否则对 5 分钟口径是死配置（5.1 节）。
4. **想看更多大柱就降倍数门槛，不要动 z**。倍数 5.0 → 6.0 之间召回从 81.9% 掉到 73.6%、
   报警从 15.76 次/日降到 12.76 次/日，是一个相对平滑的滑杆；
   z 则是断崖式的（2.0 一过就掉 7 个百分点）。
5. **样本外验证**：当前只有 17 个可评分交易日、72 个真值桶，所有阈值都必然过拟合。
   建议数据积累到 60 个交易日以上后重跑，并留出最后 20 天做样本外检验。
6. **不要用 `topup_threshold` 的逻辑来理解异动阈值**：前者是「日度净流入 > 100 亿」的资金口径，
   后者是「5 分钟活跃度突变」的统计口径，两者的误报结构完全不同。

---

## 7. 已知偏差与改进方向

| 偏差 | 影响 | 改进方向 |
| --- | --- | --- |
| 真值代理只认「当日最大桶」 | 第二、第三根真实放量柱被记成误报，报警量下限被抬高（155 次/17 天） | 改用「事件级真值」（一次放量事件内的所有桶都算命中），或按分位数（如当日前 3 桶）定义 |
| 真值代理含「当日相对」成分 | 偏袒当日相对口径（均值倍数、量比） | 补一个「纯同刻相对」的真值定义做交叉验证 |
| σ 由 20 个样本估计 | z 的尾部概率严重失真（理论 8.6 次 vs 实际 166 次） | 拉长 `baseline_days`，或用收缩估计（shrinkage）向全样本 σ 收缩 |
| `min_alert` 是全局绝对值 | 小成交额指数被永久静音 | 分指数自适应门槛 |
| 屏蔽窗口与 5 分钟桶错位 | 09:30-09:34 无效；尾盘真值漏报 + 邻居误报 | 窗口对齐桶末标签 |
| 1 分钟数据只有 1 天 | 1 分钟口径无法评估 | 积累 10~20 个交易日后再做 |

---

## 8. 免责声明

分钟成交额放量**只代表交易活跃度突变**，无法识别买方身份（主动买卖方向、席位、账户归属都不在数据里）；
份额数据为 T+1 披露；本算法的一切输出都是统计现象，不构成任何投资建议。

---

## 8.1 份额历史累积（build_db 重建保留，t7）

- `etf_share` 含义：收盘总份额（份）。构建顺序固定为：① 新临时库导入静态 `assets/share_history`（`skill_snapshot`，优先）；② 从旧正式库只读回灌既有 `etf_share`（`INSERT OR IGNORE`，静态已覆盖的日期/代码不覆盖）；③ `persist_close_snapshot` 在最新快照日已收盘时写当日 `tencent_close`（`INSERT OR REPLACE`）；④ 合并完成再 `publish` 到正式库。盘中（当日 15:05 前）跳过第③步，不把未收盘份额写入历史，但第②步仍保留旧历史行。
- 旧库不存在/空库：首次运行正常空；旧库损坏/只读打开或 SQL 读取失败：抛出 `ShareCarryError` 并中止本次替换（退出码 1，旧正式库不改写），不静默丢历史；旧 schema 无 `etf_share` 表的兼容场景视为无历史。逐行校验失败或未来日期（> 北京今天+1 日）的行跳过并在 `meta.share_carry_skipped_rows` 与日志计数，不污染新库。
- 可观察：`meta.share_history_rows`（静态导入）、`meta.share_carried_rows`（旧库实际回灌）、`meta.share_carry_skipped_rows`（坏/未来跳过）、`meta.share_close_rows`（本轮收盘追加）；日志分三类打印。多次重建幂等：同样旧库与静态重复构建不增不减，缺的日期（如本机 12-15）不会凭空补造。
- 回归测试：`python scripts/test_share_history.py`（7 个离线 unittest 用例：静态优先/额外行保留、多次幂等、盘中保留、收盘追加、旧库缺失/空库、损坏中止保留旧库、真实库只读副本重建保留 12-16）。

## 8.1 阶段资金面 presentation 主次口径（t3/t8）

- `flows.presentation` 由 `_build_flow_presentation(funds, flows, etf_proxy)` 派生，只读配置角色与各口径是否有有效完整单日读数（`daily[]` 有效：`net_flow_yi` 有限、`complete=true`、`trusted=true`、`span_days=1`、`status in ok/valid`），不修改旧金额/状态字段。
- `basis` 按可信配置基金角色（`metadata_valid` + 类型/名称：主动/联接/LOF/增强等为场外证据；名称明确 ETF 且非联接为场内证据；其余 unknown）：仅场外→`offsite`；仅场内→`onsite`；两者都有→`mixed`（**先判 mixed，不归 offsite**）；无可信证据→`unknown`。
- 分支：`offsite` 场外代理主要参考（`primary=etf_proxy`，即使直接有一笔完整单日仍以代理为主；代理不可读 `summary_key=no_flow_data` 且 `proxy_not_readable`）；`onsite` 直接为主（`primary=direct`，代理 `supplementary` 对照；直接不可读但代理可读则 `proxy_only_unknown` 不建主要结论）；`mixed` 返回 `primary=mixed`、`proxy_role=mixed_reference`、`direct_role=independent`、`summary_key=mixed_proxy_reference`（代理可读，直接不可读附 `direct_not_readable`；代理不可读时 `summary_key=no_flow_data`、`reason_codes` 含 `proxy_not_readable` 及直接不可读时的 `direct_not_readable`，`reason` 给原因，不把直接升格为整体）；`unknown` 代理只作补充参考，不硬称场外。`reason_codes` 另含 `config_role_*`；均无读数 `summary_key=no_flow_data`。旧字段 `flows.coverage/etf_proxy/daily/sample` 保持兼容。

## 9. 长期持有参考台指标口径（0.3.0 新增）

实现：`server/longterm.py`（计算/接口）、`ingest/longterm_sources.py`（外部源抓取解析）、`ingest/longterm_refresh.py`（缓存刷新）。
完整需求、数据源实测与 API 字段见 [`LONGTERM_SPEC.md`](LONGTERM_SPEC.md)、[`API_CONTRACT.md`](API_CONTRACT.md) §13。合规底线：只输出公开数据事实与用户自设规则状态，不生成买入/卖出建议、不做自动交易。

### 9.1 配置与基金解析（`config/funds.json` → `funds[]`）

- 校验：`funds[].code` 必填 6 位数字字符串且不重复；`weight` 可选、有限正数，**全有或全无**（全缺省 → 等权 `equal_default`；部分提供 → 422）；`index`/`index_code` 可选手动覆盖（冲突 → 422）；`policy.targets` 按 key 归一化到 100%（key 无法识别 → 422）、`deviation_pp` 正数（pp）、`drawdown_review_pct` 正数且 ≤100（%）。文件不存在或 `funds=[]` → 200 `state="empty_config"`；JSON/结构错误 → 422 中文原因。
- 名称优先级：配置 `name` → F10 缓存简称 → 本地 `etf_basic.name` → 代码本身（`name_source`）。
- 跟踪指数优先级：配置 `index_code`/`index`（`index_source="config"`）→ F10 缓存 `tracked_index_raw` 经别名表归一（`auto`）→ 本地 `etf_basic.index_name` + `meta.index_map`（`local_db`）→ 未识别（`unresolved`）。F10 原始跟踪标的先查精确别名，再按关键词最长优先包含匹配（如「上证180金融」先于「上证180」），仍不命中保留原文、`index_code=null`、`status="degraded"` + `INDEX_UNRESOLVED`，不硬套代码。
- 类型兼容（`mapping_mode`）：
  - `type` 含「指数型-股票」（场内 ETF、场外 ETF 联接、普通场外指数、LOF、指数增强）且解析出指数 → `supported=true`、`status="ok"`、`mapping_mode="tracked_index"`，按跟踪指数口径参与全部聚合；非场内 ETF 的指数基金附 `INDEX_FUND_PROXY_CALIBER`（info，「按跟踪指数代理，非真实持仓穿透，也不代表基金净值」）。
  - 已知非指数型（股票型/混合型/债券型/货币型等主动基金）：默认 `supported=false`、`status="unsupported"`、`mapping_mode=null`、`FUND_TYPE_UNSUPPORTED`（权重进 `unresolved_weight_pct`）；配置显式填 `index`/`index_code` 且归一为已支持指数 → `supported=true`、`status="ok"`、`mapping_mode="manual_proxy"` + `REFERENCE_INDEX_PROXY`（warn），按参考指数参与暴露/估值/回撤/纪律，实际季报重仓仍参与 `fund_top10`；手动参考指数不在映射内 → 仍 `unsupported` + `PROXY_INDEX_UNSUPPORTED`。
  - 元数据可信度（t9 F4）：F10 缓存必须有**有效基金简称**才采信其类型；只有类型、无简称的条目（如无效代码 999999 页面返回「货币型」）按类型未知（`unknown`）处理 → 指数未识别时 `status="degraded"`、`supported=true` 但 `mapping_mode=null`、权重进未识别，附 `METADATA_MISSING` + `INDEX_UNRESOLVED`，不标成确定类型的 `unsupported`。有简称的真实货币基金/主动基金仍按已知类型判断为 `unsupported`。
- 权重归一化：`weight_raw` 显式取配置值、等权缺省取 1；`a_i = weight_raw_i / Σ weight_raw_j`，`weight_pct_i = 100 × a_i`（4 位小数）；权重是用户自设相对仓位，不是金额/市值/份额。

### 9.2 持仓穿透与重叠（配置快照口径）

- 指数暴露：对 `supported` 且 `index_code` 非空的基金按指数合并 `E_k = 100 × Σ_{i∈k} a_i`；`resolved_weight_pct = Σ E_k`，`unresolved_weight_pct = 100 − resolved_weight_pct`（含未识别与 unsupported 权重）。`by_index` 按暴露权重降序、同权重指数代码升序。
- 风格分组（静态展示分组，非官方分类）：大盘 = 沪深300、上证50、上证180、上证180金融、中证800、中证A500、深证100；中小盘 = 中证500、中证1000；成长 = 科创50、科创100、创业板指、创业板50；其余/未识别 = 未分类。`by_style` 固定四项顺序，未分类 = 100 − 前三项（含未识别权重），权重之和恒为 100%。
- 同指数重复暴露：`fund_count ≥ 2` → `duplicate=true`，`duplicates[]` 列出基金与权重；`duplicate_exposure_pct = Σ_{n_k≥2} E_k`。仅陈述事实，不写「应合并/建议更换」。
- 集中度（在已解析指数间归一 `p_k = E_k / resolved_weight_pct`）：`HHI_index = Σ p_k²`、`N_eff = 1/HHI_index`、`top1_index_pct = max(E_k)`、`top3_index_pct` = 前三大合计（并列按代码升序）、`HHI_fund = Σ a_i²`；`resolved_weight_pct < 100` 时 `status="partial"`，无已解析指数时 `unavailable` 且数值 null。
- 股票级重叠（两套披露口径分开返回，不混用；均为「披露前十大口径的加权重叠下界」）：
  - 指数前十大成分（中证官网，仅中证/上证系列覆盖）：对每对已覆盖指数，`common_count = |top10(k) ∩ top10(l)|`（6 位股票代码对齐），`weighted_overlap_pct = Σ_{s∈C} min(w_{k,s}, w_{l,s})`；未覆盖指数列 `uncovered_index_codes`。
  - 基金季报前十大重仓（天天基金 F10，报告期最新季报）：对每对基金，`weighted_overlap_nav_pct = Σ_{s∈C} min(w_{i,s}, w_{j,s})`（占净值百分比下界）；`stocks[].weight_pct` 取「占净值比例」。
  - 读取缓存前先做值域校验（见 9.6）；异常缓存不展示、不参与重叠，列入 `invalid_fund_codes/invalid_holdings` 并给 `FUND_HOLDINGS_INVALID`（warn）。

### 9.3 估值、ERP 与历史分位

- PE(TTM)：中证官网优先——快照 `indexValuation.peg`（字段名 `peg` 实为滚动市盈率）→ 该指数 `indexCsiDsPe` 历史最后一点；未覆盖/失败回退蛋卷 `pe`。`pe_source` 标 `csindex_official`（分位日频 `daily`）或 `danjuan`（分位周频 `weekly`）。蛋卷 `peg` 是 PEG 比率、`bond_yeild` 是模型常数，均不使用。
- PB：蛋卷 `pb` 为主，缺失回退中证快照 `pb`；PB 分位由蛋卷 `pb_history`（周频）自算。
- 股息率：蛋卷 `yeild`（小数 ×100 → %）为主，缺失回退中证快照 `dp`（已是 %）；股息率历史分位恒为 `null`（无可靠免费历史源，附 `DIVIDEND_PERCENTILE_UNAVAILABLE`）。ROE：蛋卷 `roe`（小数 ×100 → %）。
- 盈利收益率 `EY = 100 / PE_TTM`（%）；股权风险溢价 `ERP = 100 / PE_TTM − Y10`（pp，可为负）。`Y10` 取东方财富数据中心中国 10 年期国债收益率 `EMM00166466` 中 ≤ as_of 的最新有效值，距 as_of 超过 10 个自然日视为缺失（ERP 及分位 null + `TREASURY_UNAVAILABLE`）。
- 历史分位：窗口 `W = [as_of 往前 10 个日历年, as_of]`（含端点；序列起始晚于窗口起点时用可得全部样本，`window.start` 取窗口起点与序列首点的较大者）。`pct = #{τ∈W : v_τ < v_as_of} / sample_n × 100`（严格小于，含当前观测在分母；用未舍入的原始值比较），保留 1 位小数；`*_percentile_window = {start, end, sample_n, frequency}`。PE 分位与 PE 同源（中证日频 / 蛋卷周频）；ERP 历史分位对每个 PE 历史点取 ≤ 该日的最近有效 Y10（间隔 >10 自然日丢弃该点）生成 ERP 序列后按同法计算。
- 状态：`ok`（PE 与 ERP 可用且 PB/股息率至少一项可用）｜`partial`（部分字段可用）｜`unavailable`（PE/PB/股息率均无）。缺失字段为 `null` 并列入 `missing[]`；各字段带 `*_source`/`*_as_of`，跨源 PE 定义不同、可比性有限。

### 9.4 回撤、波动率与组合指数代理（只读 `index_daily`）

- 全部以各自序列最后一日 `t`（本地最新交易日 `as_of`）为终点，价格为收盘点位（价格指数，不含分红）：
  - 距 1 年高点回撤：`(P_t / max_{τ∈[t−365d, t]} P_τ − 1) × 100`（≤0，%），`drawdown_1y_peak_date` 为窗口内最高收盘日（并列取最后一日）；至少 2 个观测。
  - 距 3 年高点回撤：窗口 1095 个自然日；若 `t < 数据起点+3 年` 用可得全部并 `drawdown_3y_full_window=false` + `RISK_HISTORY_SHORT`。
  - 全样本最大回撤：`min_τ (P_τ / max_{σ≤τ} P_σ − 1)`；`max_drawdown_peak_date` 为水下前高（达到该高点的最后一日）、`max_drawdown_trough_date` 为谷底（最深回撤首次出现日）、`max_drawdown_recovery_date` 为谷底后首个 `P ≥ 前高` 的交易日（未收复 null）。
  - MA200 偏离：`MA200_t = mean(P_{t−199..t})`，`(P_t/MA200_t − 1) × 100`；需 ≥200 个交易日，否则 null + `RISK_HISTORY_SHORT`。
  - 已实现波动率：`r_τ = ln(P_τ/P_{τ−1})`，`vol_N = stdev(最近 N 个 r, ddof=1) × √252 × 100%`，N = 20/60/250 个日收益；不足 N 个返回 null。
- 组合指数代理 `risk.portfolio_proxy`：按实际权重合并到指数（仅纳入有本地日线的指数；缺日线者剔除并对其余权重重新归一化，`status="partial"` + `excluded_index_codes` + `PROXY_PARTIAL`）。交易日历为纳入指数日期并集；`t0` 为全部纳入指数都有收盘价的第一天（中间缺失按前值填充，`t0` 前不补）；`L_{t0}=1000`，`R_t = Σ w_k (P_{k,t}/P_{k,t−1} − 1)`，`L_t = L_{t−1}(1+R_t)`（**恒定权重、每日再平衡**）。对 `L_t` 套用上述回撤/MA200/250 日波动公式，另给 `return_since_start_pct` 与 `series[{trade_date, level}]`。假设：指数价格收益代理净值（不含管理费/托管费/交易成本/跟踪误差/折溢价/分红再投资）、权重为配置相对权重非真实市值、每日再平衡非真实持有路径、历史自本地数据起点（2023-10-09）起——**非用户真实账户收益**。

### 9.5 阶段资金面：直接口径 + 场内 ETF 指数代理口径

**直接口径 `flows`（`scope="configured_funds"`，字段与降级保持原状）**：
- 范围：`supported` 且 `index_code` 非空的配置基金。快照日取 `etf_share` 中仍在 `etf_basic` 的标的（孤儿数据不计）。相邻快照日按基准指数交易日历算 `span_days = #{d: prev < d ≤ day}`；`span_days=1` 进 `daily`，其余进 `bridged`（仅区间累计差额，永不进入累计/托底/广度/连续天数）。
- 净申赎估算：`net_flow_i,t = (S_i,t − S_i,prev) × C_i,t / 1e8`（亿元，2 位小数；`C` 用 `etf_daily.close` 近似净值，折溢价/费用未计，非官方申赎确认）。
- 份额可信度（逐区间 70% 规则）：同市场（代码以 `5` 开头为沪市，其余深市）两日都有快照且在 `etf_basic` 中的标的，`|Δ份额| < 1000` 份占比 ≥70% → 该市场 `stale`；无样本 `unknown`；否则 `ok`。`stale` 市场下该区间不产生有效单日净申赎。
- 单日有效估算 `F_t`：`span_days=1`、全部配置基金份额与收盘齐全（`complete`）且所属市场全部 `ok`（`trusted`）。覆盖不全/不可信时 `net_flow_yi=null`，`status` 为 `partial`/`stale`，如实返回 `covered_funds/total_funds`；**不完整合计不进入累计、托底判定与广度**。
- 5/20 日累计：窗口为最近 N 个交易日；仅当窗口内每个交易日都有有效完整单日估算才给数值（`status="ok"`），否则 `net_flow_yi=null`、`window_start=null`、`status="insufficient_history"`（窗口内含 stale 日为 `"stale"`），返回 `required_days/covered_days/observed_total_days`。不得把已有天数相加冒充 20 日累计。
- 连续净申购天数：最新交易日有效时向前逐日检查 `F_d > 0`，遇 `≤0`/缺口/无效日即停（缺失日不跳过）；最新日无效 → `status="unavailable", days=null`；连续 0 日 → `days=0, from_date=null`。
- 净申购广度：最新有效完整单日有效覆盖基金中 `S_t > S_prev` 的只数占比（1 位小数）；最新区间 stale → `status="stale"`、数值 null。
- 托底日：`is_topup = span_days=1 ∧ 有效完整 ∧ net_flow_yi > topup_threshold ∧ 日期不在 topup_excluded_periods`（阈值与剔除区间读 `quant/config.json`）；仅为「配置基金单日估算净申赎超过阈值」的观察标签，不代表机构行为确认，与 `/api/topup`（核心池）scope 不同。
- 按指数资金流：同一单日有效口径下按指数汇总；`net_flow_5d_yi` 要求该指数覆盖基金连续 5 个有效日齐全，否则 null + 状态。
- 风格相对强弱（价格口径，非资金流）：组为大盘/中小盘/成长（无持仓指数时 `status="empty"`）；单指数 `R_k(N) = (P_{k,t}/P_{k,t−N} − 1)×100`（N∈{5,20,60}，以 as_of 为终点）；组收益 = 组内可得指数等权平均（原始收益求均值后再四舍五入）；基准上证综指 `000001`；`relative_Nd_pp = 组收益 − 基准收益`；`rank_5d/20d/60d` 按相对强弱降序（null 不参与排名）。
- 场外基金没有本地 `etf_share`/`etf_daily` 数据：直接口径会列入 `coverage.missing`，含场外基金时合计如实 `partial`/全 null、累计 `insufficient_history`、托底 0、广度/连续 `unavailable`——这是如实暴露覆盖缺口，不伪造。

**场内 ETF 指数代理口径 `flows.etf_proxy`（t8 新增，`scope="tracked_index_etf_proxy"`，与直接口径并列、不覆盖）**：
- 直接口径 `_build_flows` 与代理口径 `_build_etf_proxy` 共用同一组 `server/longterm.py` 助手（`_flow_intervals` 逐区间日度/跨期与可信度、`_flow_cumulative` 5/20 日累计、`_flow_streak` 连续天数、`_latest_trust` 最新区间 trust、`_topup_summary` 托底日、`_window_flow_sum`/`_flow_sum_on`/`_breadth_counts`/`_with_latest_interval` 明细持有口径），保证 span/可信度/累计/连续/托底/bridged 只维护一套实现、数值与旧版逐字段一致；指数注册表与别名统一由 `ingest/indices.py` 提供。
- 跟踪指数：`supported` 基金映射的 distinct 指数（`tracked_index` 与 `manual_proxy` 均计入；unsupported/未识别不计），顺序同 `exposure.by_index`。
- 代理 ETF：在本地 `etf_basic` 监测池中取 `index_name` 归一等于该指数的标的；优先 `grp="core"` 全部；该指数无 core 时用其余（watch）全部（`pool="watch_only"`）；都没有则 `pool="none"`、该指数 `unavailable`（不阻塞其它指数）。跨指数并集去重 `etf_codes`，每只只算一次。
- 计算：用代理 ETF 的真实 `etf_share` 份额变化 × 当日 `etf_daily.close` 估算（同直接口径公式与 70% 可信度规则；`span_days=1` 才进累计/托底/广度/连续，跨期进 `bridged`）。
- 合计完整规则：`complete = covered==total ∧ total>0`（并集代理 ETF 份额与收盘齐全），`trusted` = 代理 ETF 所属市场全部 `ok`；仅 `valid = complete ∧ trusted` 的单日 `net_flow_yi` 有数值，否则 `null` + `status=partial/stale`。合计累计/托底/广度/连续只基于合计有效单日；覆盖不全时合计全 null、累计 `insufficient_history`、托底 0、广度/连续 `unavailable`，**不得用覆盖完整的个别 ETF（如中证A500 的 159338）单独数据冒充该指数或合计的完整代理值**。
- `by_index[]` 每指数只取决于自己的代理 ETF 是否齐全且市场可信（不因其它指数缺数据被阻塞）；`status`：`ok/partial/unavailable/stale`；`latest_trade_date/latest_net_flow_yi` 取该指数自己最近有效单日；`net_flow_5d_yi/net_flow_20d_yi` 仅当窗口内该指数代理 ETF 每天有效齐全时给数值。
- 广度：ETF 层面 `net_subscribe_funds/valid_funds/breadth_pct`；指数层面 `net_subscribe_indices/valid_indices`（有完整有效代理数据的跟踪指数中当日代理 ETF 合计净申购的指数数/有效指数数）。
- 托底日：阈值/剔除区间沿用 `quant/config.json`，但按**全部代理 ETF 合计单日估算净申赎**比较；scope 与 `/api/topup`（核心池）、直接口径均不可互替。
- 状态：`ok`（全部跟踪指数 ok 且至少一个合计有效单日）｜`partial`（有代理份额历史但覆盖不全，或仅跨期/stale 无有效单日）｜`unavailable`（无跟踪指数、无代理 ETF 或代理 ETF 均无 ≥2 行份额历史）。`unavailable` 时各数组为空、累计 `insufficient_history`/null，不报错。
- 强制标注：`label="场内 ETF 指数代理口径"`、`basis`（选样/计算口径）、`notice`（「场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。」）与 `ETF_PROXY_CALIBER`（info）等 warning；页面必须显著展示，严禁把代理数值写成场外基金真实申赎或账户收益。
- 样本短：`sample.valid_single_day_days` 为合计有效完整单日数，`short_sample = valid < 20`；`notice` 含区间/快照日数/单日区间数/20 日样本不足/估算口径/代理免责。当前实测（2026-12-15，示例场外配置）：8 只代理 ETF（沪深300 core 4、上证50 core 1、中证500 core 3）、13 个单日有效样本、5 日 +36.05 亿元、20 日 `insufficient_history`（covered_days=13）、连续净申购 0 日（最新日 −15.54）、广度 3/8=37.5%（指数层面 1/3）、托底 2 日（11-30 +192.65、12-07 +173.74 > 100）。

### 9.6 纪律 / 再平衡状态（只陈述事实与用户自设规则）

- 再平衡偏离（`kind="deviation"`, `scope="index"`，每个已解析且被持有指数一条）：`deviation_pp = actual_pct − target_pct`（actual = `E_k`，target 为 `policy.targets` 归一后的 %）。触发条件 `|deviation_pp| ≥ deviation_pp_threshold`（含等于）。状态优先级：未设 `targets` 或未设 `deviation_pp` → `not_configured`（容忍度缺失时仍返回 `deviation_pp` 数值但不判定）；已设容忍度但该指数无目标 → `not_evaluated`（`target_pct/deviation_pp=null`）；否则 `triggered` / `ok`。部分目标未覆盖持有指数时给 `POLICY_PARTIAL_TARGETS`。
- 回撤复核（`kind="drawdown_review"`）：`scope="holding"` 对每只 supported 且指数已解析、1 年回撤可得的基金一条（`drawdown_pct = drawdown_1y_pct`，负值）；`scope="portfolio_proxy"` 追加一条（代理不可得时 `status="not_evaluated"`）。触发条件 `−drawdown_pct ≥ drawdown_review_pct`（含等于）；未设阈值 → `not_configured`。以跟踪指数/组合代理回撤为代理，**未接入个人成本价与持仓市值，不计算个人账户持有收益回撤**，不是止损指令。
- `message` 固定结构：「对象 + 事实读数 + 用户自设规则阈值 + 当前状态 +（用户自设规则，不构成投资建议）」；禁用词扫描：建议买入/建议卖出/买入建议/卖出建议/建议加仓/建议减仓/目标价/仓位建议/抄底/逃顶/必涨/稳赚 等，命中即失败（测试覆盖）。未配置 `policy` 时全部为未配置状态，不填默认阈值。

### 9.7 判断支持 `judgment`（REVIEW_FIX_SPEC §1；纯新增，不改旧模块公式）

三块判断只做公开数据档位归纳与「用户自设阈值 + 固定规则」的复核状态，不预测收益、不输出交易指令，不构成投资建议。`judgment.disclaimer`、`judgment.method`、`judgment.rebalance_review.note` 为固定文案；阈值 `T` 来自 `policy`（缺省/null 用默认，`source="default"|"policy"`，默认 30/70/50/50/80 依次为估值低/高、重复暴露、Top1、Top3）。

**9.7.1 估值档位（`judgment.valuation[]`）**：输入为既有 `valuation[]` 的 `pe_percentile_pct`/`pb_percentile_pct`（1 位小数）、`pe_ttm`/`pb` 及来源/日/窗口，不重算分位。单指标 `tier`：当前值与分位均非 null 时 `pct ≤ low → low(-1)`、`pct ≥ high → high(+1)`、否则 `neutral(0)`（含等号）；当前值缺 → `insufficient`、`reason="value_missing"`；仅分位缺 → `insufficient`、`reason="percentile_missing"`。综合 `score = Σ 可得指标得分`（整数，缺失不参与、不按 0 计）；`score ≤ -1 → low`、`score = 0 → neutral`、`score ≥ 1 → high`、无任何可得指标 → `score=null`、`tier="insufficient"`。`basis` 为可得指标（PE 在前），`missing` 为不可得指标，二者并集恒为 `["pe","pb"]`；`as_of = max(可得指标 as_of)`，全缺为 null；`message` 由统一模板生成（含各指标分位/档位或数据不足原因、阈值来源、方向分歧提示、固定免责短语）。

**9.7.2 集中度结论（`judgment.concentration`）**：输入为 `exposure.by_index`、`exposure.duplicate_exposure_pct`、`exposure.concentration`（未识别权重不进分母；`index_hhi`/`effective_n`/`top1_index_pct`/`top3_index_pct`/`top3_indices`/`coverage_pct` 直接复用）。`resolved_weight_pct=0`（`exposure.concentration.status=="unavailable"`）→ `status="unevaluated"`、`reason="no_resolved_exposure"`、数值全 null、`top3_indices=[]`、`coverage_pct=0.0`、`triggers=[]`、`partial_coverage=false`。否则（比较取 2 位小数暴露，含等号，容差 `1e-9`，按顺序）：

1. 对每个 `fund_count ≥ 2` 且单指数 `weight_pct ≥ duplicate_exposure_review_pct` 的指数生成一条 `duplicate_index`（按暴露降序、代码升序）——**按单指数判定，不用 `duplicate_exposure_pct` 合计值代替**；
2. `top1_index_pct ≥ top1_review_pct` → 一条 `top1`（带 Top1 指数）；
3. `top3_index_pct ≥ top3_review_pct` → 一条 `top3`（index/index_code=null）。

`triggers` 非空 → `elevated/偏高`，否则 `normal/正常`；`metrics.max_duplicate_index_pct = max(重复指数单指数暴露)`（无则 null）。`coverage_pct < 100` 时 `partial_coverage=true`、`message` 明写「仅基于已解析指数暴露（覆盖 X%），未解析权重不计入分子与分母，结论不代表整体组合」，顶层附 `JUDGMENT_COVERAGE_PARTIAL`（warn，scope `judgment:concentration`）；`coverage_pct=100` 或 `unevaluated` 时为 false。

**9.7.3 增减仓复核（`judgment.rebalance_review`）**：对每个已纳入持有指数一条 `items[]`（顺序同 `exposure.by_index`），条目相互独立不汇总方向。输入 `actual_pct=E_k`、`target_pct=policy.targets` 归一后、`D=deviation_pp=round(E_k−target,2)`、`T_dev=policy.deviation_pp`、`V=judgment.valuation` 综合档位、`C=judgment.concentration.status`。状态判定顺序（先到先得）：

1. 无 `targets` 或该指数无目标 → `not_configured_target`/未配置目标（`target_pct/deviation_pp=null`、`missing=[]`、`matched_rules=[]`，即使 V/C 缺失也归此，不做个性化方向判定）；
2. 目标存在但缺任一必需输入 → `insufficient_data`/数据不足，`missing[]` 依序包含：`deviation_pp`（T_dev 未配置）、`valuation`（V=insufficient）、`concentration`（C=unevaluated），列出全部缺失项，不输出方向提示；
3. 输入齐全（`T_dev>0`）按固定规则（含等号）：
   - R1：`D ≥ +T_dev` 且 `V=high` → `overweight_and_high_valuation`
   - R2：`D ≥ +T_dev` 且 `C=elevated` → `overweight_and_elevated_concentration`
   - R3：`D ≤ −T_dev` 且 `V=low` 且 `C=normal` → `underweight_low_valuation_normal_concentration`
   - 命中 R1 或 R2 → `decrease_review`/「触发降低敞口复核」；否则命中 R3 → `increase_review`/「触发增加敞口复核」；否则 `none`/「无规则触发」（`matched_rules=[]`）。`matched_rules` 按 R1、R2、R3 顺序；`T_dev>0` 使 R1/R2 与 R3 不可能同时命中。

| D | V | C | status | matched_rules |
| --- | --- | --- | --- | --- |
| D ≥ +T_dev | 偏高 | 正常 | decrease_review | R1 |
| D ≥ +T_dev | 偏高 | 偏高 | decrease_review | R1, R2 |
| D ≥ +T_dev | 中性或偏低 | 偏高 | decrease_review | R2 |
| D ≥ +T_dev | 中性或偏低 | 正常 | none | — |
| −T_dev < D < +T_dev | 任意可得 | 正常或偏高 | none | — |
| D ≤ −T_dev | 偏低 | 正常 | increase_review | R3 |
| D ≤ −T_dev | 偏低 | 偏高 | none | — |
| D ≤ −T_dev | 中性或偏高 | 正常或偏高 | none | — |

每项 `thresholds` 含 `deviation_pp`（值/来源：未配置 `{null,null}`，配置为 `{"policy"}`）与五个判断阈值（default/policy）；`deviation_threshold_pp` 即 T_dev（未配置 null）；`coverage_pct` 取集中度 metrics；`partial_coverage=true` 的 increase/decrease 文案在「覆盖 X%」后加注「集中度仅基于已解析指数暴露」。`summary` 恒含 `{total, increase_review, decrease_review, none, not_configured_target, insufficient_data}`，各状态计数之和=total。`message` 由模板生成；禁用词（去固定短语「不构成投资建议」、去空白、大小写不敏感）：建议买入/建议卖出/买入建议/卖出建议/建议加仓/建议减仓/建议调仓/建议持有/加仓/减仓/买入/卖出/推荐/应买/应卖/目标价/仓位建议/抄底/逃顶/必涨/稳赚/看多/看空，命中即失败（单测对 judgment 全部可见字符串扫描）。

### 9.8 F10 季报重仓解析（t9 修复 F2）

- 旧实现按固定下标 `cells[6]` 取「占净值比例」，在旧年度七列表格里取到的是第 7 列「持仓市值（万元）」（如 792,367.85），导致 588000 出现 `report_date=2025-12-31`、`top10_weight_pct=4122829.66` 的脏缓存且摘要仍显示成功。
- 现实现（`parse_jjcc`）：只解析标题含「股票投资明细」的块；报告期取「截止至：<font>YYYY-MM-DD</font>」并与标题「YYYY年N季度」交叉校验；按 `<thead>` 表头列名映射列位置（`股票代码`/`股票名称`/`占净值比例` 必需，`序号` 可选；兼容旧年度七列与当期九列、空白/换行/百分比/千分位），不按固定下标猜列。
- 值域校验（`validate_fund_holdings`，解析与读取旧缓存共用）：每只 `0 < weight_pct ≤ 100` 有限数；前十大合计 `0 < sum ≤ 100+0.5` 容差；`top10_weight_pct` 与个股合计一致（误差 ≤0.1）；股票代码 6 位不重复；报告期有效。出现异常巨值/负值/零值/非数字/列缺失/表头不识别/行单元格不足/报告期不一致 → 抛 `HoldingsParseError`（带原因），本次判失败：refresh 记入 `errors[]`、不写/不覆盖缓存、有效旧缓存保留（标 `carried_from`）、坏旧缓存丢弃；摘要成功计数只统计本次成功条数（不把失败/沿用旧缓存算成功）。当年页面为空不是错误，回退上一年仅在当年为空且上一年解析成功时采用；任一年解析失败立即抛错，不静默回退。读取侧发现旧缓存异常值 → 不展示、不参与重叠，列入 `invalid_fund_codes/invalid_holdings` + `FUND_HOLDINGS_INVALID` warning。
- 真实页面实测：588000 2025 七列 → 10.42/9.54/8.90…合计 54.23%（2025-12-31）；2026 九列 → 寒武纪 9.61、合计 58.92%（2026-09-30）；510300 2025 → 22.74%、2026 → 22.51%。fixture 持久化在 `scripts/fixtures/jjcc_*.txt`，确定性测试见 `scripts/test_longterm.py`。

### 9.9 已知限制（长期台）

- 场外基金无日度份额：直接资金面口径如实降级；`etf_proxy` 只是所跟踪指数场内 ETF 的份额代理，不代表场外基金真实申赎或账户。
- 估值覆盖碎片化、跨源 PE 定义不同；股息率历史分位不可得；部分指数暂无估值。
- 股票级重叠仅为披露前十大口径下界：指数前十大仅覆盖中证/上证系列；基金重仓来自最新季报（滞后一个季度、仅股票）；均不代表实时或全部持仓。
- 组合指数代理为价格指数恒定权重每日再平衡，不含分红/费用/跟踪误差/折溢价，非真实账户收益。
- 份额快照样本极短（当前 16 个快照日 / 13 个单日区间，20 日累计必然不足）；`stale` 时不产数字。
- 外部公开源可能限流/改版（中证 PE 历史单只可达十余秒、蛋卷需 Referer、F10 为 HTML、国债需 19 页）；失败沿用旧缓存并标 `carried_from`/`errors`，旧缓存也没有则返回 null，不编造。
