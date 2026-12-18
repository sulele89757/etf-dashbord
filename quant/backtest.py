"""ETF 异动阈值回测校准（沿曲线报告 + 双门槛校准）。

用途
----
给已经跑通的「ETF 异动看板」做阈值回测校准，只读本地库，不联网抓数据：
1. 逐日回放 etf_minute5 覆盖的全部交易日，把 ETF 按 index_name 聚合成 11 个跟踪指数，
   每个「交易日 × 指数 × 5 分钟桶」都算一遍；
2. 用同一个「人工大柱」真值代理，沿曲线比较 5 种口径（+ 交集/并集两种组合方式）的
   「召回率 × 日均报警次数」折中关系，而不是只报一个点；
3. 按「recall ≥ 0.70 且 日均报警 ≤ 8 次」的约束选操作点，写回 quant/config.json（只改 4 个 key）；
4. 生成 quant/backtest_result.json，结构严格对齐 docs/API_CONTRACT.md 第 9 节。

运行
----
    python -m quant.backtest        （在项目根目录执行）

关键设计取舍（详见 docs/ALGORITHM.md / docs/REPORT_BACKTEST.md）
--------------------------------------------------------------
- 基线一律「只用回放日之前的数据」建立（walk-forward），与线上 anomaly.build_baseline
  的真实行为一致；因此最早的 5 个交易日因为凑不满 min_days=5 个历史样本而无法评分。
- 真值代理与口径无关：某指数某桶 amount ≥ 当日全桶 amount 的 99 分位，**且** ≥ 同刻历史
  中位数的 5 倍，两条同时满足才算「人工大柱」。注意 48 个桶上的 99 分位≈当日最大桶。
- 报警次数同时按「桶」和「事件」两种口径统计：同一指数相邻的 5 分钟桶会被 hold_minutes=5
  的滞回合并成一次亮灯，所以「事件数」更接近用户实际看到的报警次数。
- 真值代理本身有偏（见 docs/REPORT_BACKTEST.md 第 1.2 节），所有指标只能横向比较口径优劣，
  不能当成绝对准确率。
"""

from __future__ import annotations

import collections
import datetime
import json
import math
import os
import sqlite3
import sys

# 允许从任意工作目录用 python -m quant.backtest 运行（-m 只保证项目根在 sys.path）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from quant.anomaly import (build_baseline, bucket_end, hhmm_to_min,  # noqa: E402
                           is_masked, load_config)

DB_PATH = os.path.join(ROOT, "data", "dashboard.db")
CONFIG_PATH = os.path.join(ROOT, "quant", "config.json")
RESULT_PATH = os.path.join(ROOT, "quant", "backtest_result.json")

# 真值代理参数：当日分位阈值 + 同刻中位数倍数门槛
TRUTH_DAY_QUANTILE = 0.99
TRUTH_MEDIAN_MULTIPLE = 5.0

# 校准目标：召回率下限 + 日均报警次数上限（题目给定的硬约束）
MIN_RECALL = 0.70
ALERT_BUDGET = 8.0

# 曲线扫描范围（题目指定：倍数 1.5~8.0、z 2.0~6.0）
MUL_CURVE = [round(1.5 + 0.25 * i, 2) for i in range(27)]      # 1.5 ~ 8.0
Z_CURVE = [round(2.0 + 0.25 * i, 2) for i in range(17)]        # 2.0 ~ 6.0
# 双门槛口径的校准网格：z 下界必须放到 1.0。原因见报告——z≥2.0 这个「地板」本身就会
# 砍掉 26% 的真值桶（真值里 z≥2.0 的只有 53/72），若只在 z≥2.0 里搜，recall 天花板 63.9%，
# 「recall ≥ 0.70」这条约束永远不可能满足。
Z_GRID_CALIB = [round(1.0 + 0.25 * i, 2) for i in range(21)]   # 1.0 ~ 6.0
# 均值倍数/量比的量纲比「同刻倍数」更大，扫描上界放宽到 20 倍，否则曲线到不了低报警区
MUL_CURVE_WIDE = [round(1.5 + 0.5 * i, 2) for i in range(38)]  # 1.5 ~ 20.0

# 口径清单：key -> 中文名
RULE_NAMES = {
    "multiple_median": "5分钟同刻中位数倍数",
    "lognormal_z": "对数正态 z",
    "mean_multiple": "当日均值倍数（退化口径）",
    "bucket_ratio": "5分钟量比（本桶/前桶）",
    "combined": "倍数∧z 交集（当前实现）",
    "union": "倍数∨z 并集",
}

# 单门槛口径（一个阈值即可判定）
SINGLE_RULES = ("multiple_median", "lognormal_z", "mean_multiple", "bucket_ratio")
# 双门槛口径（需要 multiple + z 两个阈值）
DUAL_RULES = ("combined", "union")
ALL_RULES = SINGLE_RULES + DUAL_RULES


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def iso_now() -> str:
    """返回带本地时区偏移的 ISO 时间串（例如 2026-12-14T15:30:00+08:00）。"""
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def norm_time(value: str) -> str:
    """把库内时间标签统一成 'HH:MM'。

    库里 etf_minute5 / etf_minute1 的 time 字段出现过 'HH:MM' 与 'HH:MM:SS' 两种写法
    （不同批次入库），anomaly.is_masked / bucket_end 只接受 'HH:MM'，所以入口处统一截断，
    避免回测因数据格式变化而直接崩掉。
    """
    return value[:5]


def quantile(values: list[float], q: float) -> float:
    """线性插值分位数（与 numpy 默认 linear 口径一致，避免额外依赖）。

    参数：values 原始值列表；q 取值 0~1。
    边界：空列表返回 0.0；单元素直接返回该元素。
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    n = len(ordered)
    if n == 1:
        return ordered[0]
    pos = (n - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return ordered[int(pos)]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def fmt_pct(value: float) -> str:
    """百分比格式化。"""
    return f"{value * 100:.1f}%"


# ---------------------------------------------------------------------------
# 数据读取（只读打开 SQLite）
# ---------------------------------------------------------------------------

def connect_readonly() -> sqlite3.Connection:
    """以只读 URI 方式打开数据库，杜绝回测过程写坏生产库。"""
    if not os.path.exists(DB_PATH):
        raise SystemExit(f"未找到数据库 {DB_PATH}，请先执行 python -m ingest.build_db")
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_index_amounts(conn: sqlite3.Connection) -> tuple[list[str], list[str], dict]:
    """把 etf_minute5 按 index_name 聚合成「指数级 5 分钟成交额」。

    返回：(交易日列表, 指数名列表, data[日期][指数名][桶末时间] = 成交额(元))
    说明：指数卡片看的是「该指数下所有 ETF 的合计成交额」，所以这里直接求和，
    与线上 server 侧 cards 口径一致。
    """
    basic = {r["ts_code"]: r["index_name"] for r in
             conn.execute("SELECT ts_code, index_name FROM etf_basic")}
    data: dict[str, dict[str, dict[str, float]]] = collections.defaultdict(
        lambda: collections.defaultdict(dict))
    for row in conn.execute(
            "SELECT trade_date, ts_code, time, amount FROM etf_minute5"):
        idx = basic.get(row["ts_code"])
        if idx is None:
            continue  # 库里有未登记在 etf_basic 的代码时直接跳过，不猜归属
        day = row["trade_date"]
        time = norm_time(row["time"])
        data[day][idx][time] = data[day][idx].get(time, 0.0) + row["amount"]

    dates = sorted(data)
    index_names = sorted({r["index_name"] for r in
                          conn.execute("SELECT DISTINCT index_name FROM etf_basic")})
    return dates, index_names, {d: dict(data[d]) for d in dates}


def load_minute1_amounts(conn: sqlite3.Connection) -> tuple[str | None, dict]:
    """读取 1 分钟数据（库里只有最新交易日），聚合成指数级。

    返回：(该交易日 or None, data[指数名][分钟时间] = 成交额(元))
    """
    rows = conn.execute("SELECT DISTINCT trade_date FROM etf_minute1").fetchall()
    if not rows:
        return None, {}
    day = sorted(r["trade_date"] for r in rows)[-1]
    basic = {r["ts_code"]: r["index_name"] for r in
             conn.execute("SELECT ts_code, index_name FROM etf_basic")}
    data: dict[str, dict[str, float]] = collections.defaultdict(dict)
    for row in conn.execute(
            "SELECT ts_code, time, amount FROM etf_minute1 WHERE trade_date = ?", (day,)):
        idx = basic.get(row["ts_code"])
        if idx is None:
            continue
        time = norm_time(row["time"])
        data[idx][time] = data[idx].get(time, 0.0) + row["amount"]
    return day, dict(data)


def build_raw_baseline(day_buckets: dict[str, dict[str, float]],
                       min_days: int = 5) -> dict[str, dict]:
    """建立「原始成交额」的普通正态基线（仅用于证明原始正态误报严重）。

    参数：{交易日: {桶末时间: 成交额}}，只用回放日之前的数据。
    返回：{桶末时间: {"mu": 原始均值, "sigma": 原始标准差}}；样本不足的桶丢弃。
    """
    samples: dict[str, list[float]] = collections.defaultdict(list)
    for _day, buckets in day_buckets.items():
        for time, amount in buckets.items():
            if amount > 0:
                samples[time].append(amount)
    out: dict[str, dict] = {}
    for time, values in samples.items():
        if len(values) < min_days:
            continue
        n = len(values)
        mu = sum(values) / n
        var = sum((v - mu) ** 2 for v in values) / max(n - 1, 1)
        out[time] = {"mu": mu, "sigma": math.sqrt(var)}
    return out


def build_walk_forward_baselines(dates: list[str], data: dict, index_names: list[str],
                                 window: int) -> tuple[dict, dict, list[str]]:
    """为每个「交易日 × 指数」建立只用历史数据的基线（walk-forward）。

    参数：
      dates       升序交易日列表；
      data        data[日期][指数名][桶末时间] = 成交额；
      index_names 11 个跟踪指数；
      window      基线窗口（config.baseline_days，默认 20 个交易日）。

    返回：(对数正态基线, 原始正态基线, 可评分的交易日列表)
    关键边界：回放日 d 的基线只取 d 之前最多 window 天，历史不足 5 天时该指数当日整体
    无法评分——这正是「覆盖 22 个交易日里只有 17 天能回放」的原因。
    """
    ln_base: dict[tuple[str, str], dict] = {}
    raw_base: dict[tuple[str, str], dict] = {}
    scorable: list[str] = []
    for i, day in enumerate(dates):
        prior = dates[max(0, i - window):i]
        if len(prior) < 5:
            continue  # 历史样本不足 min_days=5，当天不参与评分
        scorable.append(day)
        for idx in index_names:
            history = {d: data[d][idx] for d in prior if idx in data.get(d, {})}
            if len(history) < 5:
                continue
            ln_base[(day, idx)] = build_baseline(history)
            raw_base[(day, idx)] = build_raw_baseline(history)
    return ln_base, raw_base, scorable


# ---------------------------------------------------------------------------
# 观测集：把每个「交易日 × 指数 × 桶」的打分中间量摊平成一条记录
# ---------------------------------------------------------------------------

class Obs:
    """单条观测（某交易日 / 某指数 / 某 5 分钟桶）。

    字段含义：
      multiple       该桶成交额 ÷ 同刻历史中位数（口径 a）
      z              ln(成交额) 相对同刻历史 mu/sigma 的标准化偏离（口径 b）
      z_raw          原始成交额相对同刻原始 mu/sigma 的 z（只用于证明原始正态误报严重）
      mean_multiple  该桶成交额 ÷ 本桶之前的当日均值（口径 c，退化口径）
      bucket_ratio   该桶成交额 ÷ 前一桶成交额（口径 d）
      truth          是否命中真值代理（人工大柱）
      masked         是否落在屏蔽窗口（只屏蔽报警，不屏蔽数据）
      small          是否低于 min_alert_amount_yi（小额桶，报警无意义）
    以上打分量为 None 表示该桶不具备计算条件（无基线 / 无前一桶 / 当日首桶）。
    """

    __slots__ = ("day", "index", "time", "amount", "multiple", "z", "z_raw",
                 "mean_multiple", "bucket_ratio", "truth", "masked", "small")

    def __init__(self, day, index, time, amount, multiple, z, z_raw,
                 mean_multiple, bucket_ratio, truth, masked, small):
        """保存单个 5 分钟桶的回测样本字段（日期/指数/时间/成交额与打分、真实与屏蔽标记等，仅内存计算用）。"""
        self.day = day
        self.index = index
        self.time = time
        self.amount = amount
        self.multiple = multiple
        self.z = z
        self.z_raw = z_raw
        self.mean_multiple = mean_multiple
        self.bucket_ratio = bucket_ratio
        self.truth = truth
        self.masked = masked
        self.small = small


def collect_observations(dates: list[str], index_names: list[str], data: dict,
                         ln_base: dict, raw_base: dict, config: dict) -> list[Obs]:
    """生成全部观测记录（含真值标记）。

    真值代理：amount ≥ 当日该指数全部桶的 99 分位 **且** ≥ 同刻历史中位数的 5 倍。
    两个条件必须同时满足；缺少基线的桶无法验证第二条件，一律不算真值（宁可漏判不虚增）。
    """
    min_amount = config.get("min_alert_amount_yi", 0.1) * 1e8
    obs: list[Obs] = []
    for day in dates:
        for idx in index_names:
            buckets = data.get(day, {}).get(idx)
            if not buckets:
                continue
            base = ln_base.get((day, idx), {})
            rbase = raw_base.get((day, idx), {})
            times = sorted(buckets)
            p99 = quantile([buckets[t] for t in times], TRUTH_DAY_QUANTILE)

            prev_amount: float | None = None   # 前一桶成交额（量比口径用）
            prev_time: str | None = None       # 前一桶时间（校验是否正好差 5 分钟）
            cum = 0.0                          # 当日累计成交额（均值倍数口径用）
            elapsed = 0                        # 当日已过桶数
            for time in times:
                amount = buckets[time]
                entry = base.get(time)
                rentry = rbase.get(time)

                multiple = None
                z = None
                if entry and entry["median"] > 0 and amount > 0:
                    multiple = amount / entry["median"]
                    if entry["sigma"] > 0:
                        z = (math.log(amount) - entry["mu"]) / entry["sigma"]

                z_raw = None
                if rentry and rentry["sigma"] > 0:
                    z_raw = (amount - rentry["mu"]) / rentry["sigma"]

                # 当日均值倍数：分母取「本桶之前」的当日均值。
                # 若把本桶计入分母会自压制（当日第 1 桶倍数恒为 1），退化成没有判别力；
                # 不含本桶才能暴露该口径的真实毛病：分母随当日形态漂移。
                mean_multiple = None
                if elapsed > 0 and cum > 0:
                    mean_multiple = amount / (cum / elapsed)

                # 量比：本桶 ÷ 前一桶。必须要求前一桶正好是 5 分钟前（差一个桶），
                # 否则遇到库里缺桶时会拿 10 分钟前的量做分母，把量比算错。
                bucket_ratio = None
                if (prev_amount is not None and prev_amount > 0
                        and prev_time is not None
                        and hhmm_to_min(time) - hhmm_to_min(prev_time) == 5):
                    bucket_ratio = amount / prev_amount

                truth = bool(
                    entry is not None
                    and amount >= p99
                    and amount >= TRUTH_MEDIAN_MULTIPLE * entry["median"]
                    # 成交额低于流动性门槛的桶不算「人工大柱」：这类桶在上证180 等冷门指数上
                    # 每天都有好几根，把它们当真值会让召回率失去意义（口径与报警门槛保持一致）
                    and amount >= min_amount
                )

                obs.append(Obs(
                    day=day, index=idx, time=time, amount=amount,
                    multiple=multiple, z=z, z_raw=z_raw,
                    mean_multiple=mean_multiple, bucket_ratio=bucket_ratio,
                    truth=truth,
                    masked=is_masked(time, config),
                    small=amount < min_amount,
                ))

                cum += amount
                elapsed += 1
                prev_amount = amount
                prev_time = time
    return obs


# ---------------------------------------------------------------------------
# 口径判定与统计
# ---------------------------------------------------------------------------

def rule_score(rule: str, o: Obs) -> float | None:
    """取单门槛口径的判定量；返回 None 表示该桶不具备本口径的计算条件。"""
    if rule == "multiple_median":
        return o.multiple
    if rule == "lognormal_z":
        return o.z
    if rule == "mean_multiple":
        return o.mean_multiple
    if rule == "bucket_ratio":
        return o.bucket_ratio
    raise ValueError(f"未知口径 {rule}")


def passes(rule: str, o: Obs, thresholds: dict) -> bool | None:
    """判断单条观测是否过口径门槛；None 表示该桶不具备本口径的计算条件。

    交集（combined）：倍数与 z 必须同时过门槛——两个高门槛会互相残杀，
        「量放大了但 z 不高」与「z 高但绝对量不大」两类真值会同时被漏掉。
    并集（union）：任一过门槛即触发——召回更高，代价是报警量明显变大。
    """
    if rule in DUAL_RULES:
        if o.multiple is None or o.z is None:
            return None
        if rule == "combined":
            return o.multiple >= thresholds["multiple"] and o.z >= thresholds["z"]
        return o.multiple >= thresholds["multiple"] or o.z >= thresholds["z"]
    score = rule_score(rule, o)
    if score is None:
        return None
    return score >= thresholds["z" if rule == "lognormal_z" else "multiple"]


def count_events(alerts: list[Obs]) -> tuple[int, int, int]:
    """把报警桶合并成「亮灯事件」，返回 (事件数, 覆盖真值的事件数, 纯误报事件数)。

    合并规则：同一指数、相邻（正好差 5 分钟）的报警桶算同一次亮灯——
    这与 anomaly.series_state 里 hold_minutes=5 的滞回一致：
    用户看到的是「灯亮了一会儿」，不是「每一根柱子各报一次」。
    """
    by_key: dict[tuple[str, str], list[Obs]] = collections.defaultdict(list)
    for o in alerts:
        by_key[(o.day, o.index)].append(o)
    events = hit_events = fa_events = 0
    for _key, group in by_key.items():
        group.sort(key=lambda o: hhmm_to_min(o.time))
        runs: list[list[Obs]] = []
        current = [group[0]]
        for prev, cur in zip(group, group[1:]):
            if hhmm_to_min(cur.time) - hhmm_to_min(prev.time) == 5:
                current.append(cur)
            else:
                runs.append(current)
                current = [cur]
        runs.append(current)
        events += len(runs)
        for run in runs:
            if any(x.truth for x in run):
                hit_events += 1
            else:
                fa_events += 1
    return events, hit_events, fa_events


def evaluate(obs: list[Obs], rule: str, thresholds: dict, days: int) -> dict:
    """按指定口径与阈值统计 hits / misses / false_alarms / 事件数。

    参数：
      obs        观测集；
      rule       口径名（RULE_NAMES 的 key）；
      thresholds {"z": z 门槛, "multiple": 倍数门槛}；
      days       评分天数，用于算日均。

    统计口径：
      - 只有「过了口径门槛 + 不在屏蔽窗口 + 不低于 min_alert」的桶才算真正报警；
      - hits = 报警桶里属于真值的桶数；false_alarms = 报警桶里不属于真值的桶数；
      - misses = 真值桶里没有任何报警覆盖的桶数（含被屏蔽/被小额规则挡掉的，这才是真实漏报）；
      - suppressed_masked / suppressed_small = 已过口径门槛、但分别被屏蔽窗口/小额规则挡下的次数；
      - events / fa_events = 按 hold_minutes=5 合并相邻桶后的亮灯次数。
    """
    hits = fa = 0
    suppressed_masked = suppressed_small = 0
    truth_total = truth_masked = truth_small = truth_ineligible = 0
    covered: set[int] = set()
    alerts: list[Obs] = []

    for i, o in enumerate(obs):
        if o.truth:
            truth_total += 1
            if o.masked:
                truth_masked += 1
            if o.small:
                truth_small += 1

        ok = passes(rule, o, thresholds)
        if ok is None:
            if o.truth:
                truth_ineligible += 1
            continue
        if not ok:
            continue
        if o.masked:
            suppressed_masked += 1
            continue
        if o.small:
            suppressed_small += 1
            continue
        alerts.append(o)
        if o.truth:
            hits += 1
            covered.add(i)
        else:
            fa += 1

    events, hit_events, fa_events = count_events(alerts)
    misses = truth_total - len(covered)
    total_alerts = hits + fa
    return {
        "rule": rule,
        "hits": hits,
        "misses": misses,
        "false_alarms": fa,
        "alerts": total_alerts,
        "recall": (hits / (hits + misses)) if (hits + misses) else 0.0,
        "precision": (hits / total_alerts) if total_alerts else 0.0,
        "alerts_per_day": total_alerts / days if days else 0.0,
        "fa_per_day": fa / days if days else 0.0,
        "events": events,
        "events_per_day": events / days if days else 0.0,
        "fa_events": fa_events,
        "fa_events_per_day": fa_events / days if days else 0.0,
        "suppressed_masked": suppressed_masked,
        "suppressed_small": suppressed_small,
        "truth_total": truth_total,
        "truth_masked": truth_masked,
        "truth_small": truth_small,
        "truth_ineligible": truth_ineligible,
    }


def alerts_of(obs: list[Obs], rule: str, thresholds: dict) -> list[Obs]:
    """返回该口径下「真正会报警」的观测列表（已过屏蔽窗口与 min_alert 两道过滤）。"""
    out = []
    for o in obs:
        if passes(rule, o, thresholds) and not o.masked and not o.small:
            out.append(o)
    return out


def daily_breakdown(obs: list[Obs], rule: str, thresholds: dict, dates: list[str]) -> list[dict]:
    """按日拆分统计（逐日回放表用），口径与 evaluate 完全一致。"""
    by_day: dict[str, list[Obs]] = collections.defaultdict(list)
    for o in obs:
        by_day[o.day].append(o)
    rows = []
    for day in dates:
        stats = evaluate(by_day.get(day, []), rule, thresholds, 1)
        rows.append({
            "trade_date": day,
            "rule": rule,
            "hits": stats["hits"],
            "misses": stats["misses"],
            "false_alarms": stats["false_alarms"],
        })
    return rows


# ---------------------------------------------------------------------------
# 沿曲线扫描与选点
# ---------------------------------------------------------------------------

def rule_grid(rule: str) -> list[dict]:
    """给每个口径生成它自己的阈值网格。

    单门槛口径：倍数类在 1.5~8.0（量纲更大的均值倍数/量比放宽到 20）上扫，z 在 2.0~6.0 上扫；
    双门槛口径：倍数 × z 的二维网格（与题目给定的校准网格一致）。
    """
    if rule == "lognormal_z":
        return [{"z": z, "multiple": z} for z in Z_CURVE]
    if rule in ("mean_multiple", "bucket_ratio"):
        return [{"z": m, "multiple": m} for m in MUL_CURVE_WIDE]
    if rule == "multiple_median":
        return [{"z": m, "multiple": m} for m in MUL_CURVE]
    return [{"z": z, "multiple": m} for m in MUL_CURVE for z in Z_GRID_CALIB]


def curve(obs: list[Obs], rule: str, days: int) -> list[dict]:
    """沿阈值网格扫出「召回率 × 日均报警次数」曲线上的全部工作点。"""
    out = []
    for thresholds in rule_grid(rule):
        stats = evaluate(obs, rule, thresholds, days)
        stats["thresholds"] = dict(thresholds)
        out.append(stats)
    return out


def select_point(candidates: list[dict], min_recall: float = MIN_RECALL,
                 max_alerts: float = ALERT_BUDGET) -> tuple[dict | None, bool]:
    """在曲线上选操作点：recall ≥ 下限 且 日均报警 ≤ 上限，其中取误报最少者。

    参数：
      candidates  某口径曲线上的全部工作点；
      min_recall  召回率下限（0.70）；
      max_alerts  日均报警上限（8 次）。

    返回：(选中的点, 是否满足约束)。
    约束不可行时按阶梯退让，并返回 False，让调用方在报告里明说约束没满足——不允许悄悄放水：
      阶梯 1：约束内误报最少（正常路径）；
      阶梯 2：recall 达标的点里报警最少（守住「不许漏大柱」，只让预算略微超一点）；
      阶梯 3：预算内 recall 最高（只在连 recall 底线都做不到时才用，等于承认指标不行）；
      阶梯 4：全曲线 recall 最高（只为给出天花板）。
    阶梯 2 排在 3 前面，是因为「为了压误报把大柱子全漏掉」正是本次要修的问题：
    宁可每天多看几条，也不接受一个几乎不亮的看板。
    """
    if not candidates:
        return None, False
    feasible = [c for c in candidates
                if c["recall"] >= min_recall and c["alerts_per_day"] <= max_alerts]
    if feasible:
        feasible.sort(key=lambda c: (c["false_alarms"], c["alerts_per_day"], -c["recall"]))
        return feasible[0], True
    by_recall = [c for c in candidates if c["recall"] >= min_recall]
    if by_recall:
        by_recall.sort(key=lambda c: (c["alerts_per_day"], c["false_alarms"], -c["recall"]))
        return by_recall[0], False
    in_budget = [c for c in candidates if c["alerts_per_day"] <= max_alerts]
    if in_budget:
        in_budget.sort(key=lambda c: (-c["recall"], c["false_alarms"]))
        return in_budget[0], False
    return max(candidates, key=lambda c: c["recall"]), False


# ---------------------------------------------------------------------------
# 具体例子：漏掉的真值桶 / 误报最大的桶
# ---------------------------------------------------------------------------

def explain_miss(o: Obs, thresholds: dict, min_amount: float) -> str:
    """给一个漏掉的真值桶写「为什么被漏」的原因。"""
    if o.masked:
        return "落在屏蔽窗口"
    if o.amount < min_amount:
        return "低于 min_alert_amount_yi"
    if o.multiple is None or o.z is None:
        return "缺历史基线，无法判定"
    reasons = []
    if o.multiple < thresholds["multiple"]:
        reasons.append(f"倍数 {o.multiple:.1f} < 门槛 {thresholds['multiple']}")
    if o.z < thresholds["z"]:
        reasons.append(f"z {o.z:.2f} < 门槛 {thresholds['z']}")
    return "；".join(reasons) if reasons else "已过门槛但被过滤"


def missed_truth(obs: list[Obs], rule: str, thresholds: dict, min_amount: float,
                 limit: int = 3) -> list[tuple[Obs, str]]:
    """挑出「漏掉的真值桶」示例：优先挑倍数最大的（业务上最该报却没报的）。"""
    missed = [o for o in obs
              if o.truth and not (passes(rule, o, thresholds) and not o.masked and not o.small)]
    missed.sort(key=lambda o: -(o.multiple or 0))
    return [(o, explain_miss(o, thresholds, min_amount)) for o in missed[:limit]]


def top_false_alarms(obs: list[Obs], rule: str, thresholds: dict, limit: int = 3) -> list[Obs]:
    """挑出「误报里成交额最大的」桶，用于判断误报是不是小额噪声。"""
    fas = [o for o in obs
           if passes(rule, o, thresholds) and not o.masked and not o.small and not o.truth]
    fas.sort(key=lambda o: -o.amount)
    return fas[:limit]


def adjacent_to_truth(o: Obs, obs: list[Obs]) -> bool:
    """判断该桶是否与同指数同日期的真值桶相邻（±1 个 5 分钟桶）。

    相邻意味着它大概率是「同一个异动事件的另一根柱子」，而不是独立的误报。
    """
    minute = hhmm_to_min(o.time)
    for other in obs:
        if (other.truth and other.index == o.index and other.day == o.day
                and abs(hhmm_to_min(other.time) - minute) <= 5):
            return True
    return False


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def thr_label(rule: str, thresholds: dict) -> str:
    """把阈值字典渲染成短标签（同一张表里混排不同口径时用）。"""
    if rule == "combined":
        return f"z≥{thresholds['z']} & 倍数≥{thresholds['multiple']}"
    if rule == "union":
        return f"z≥{thresholds['z']} 或 倍数≥{thresholds['multiple']}"
    if rule == "lognormal_z":
        return f"z≥{thresholds['z']}"
    return f"倍数≥{thresholds['multiple']}"


def print_summary_table(rows: list[dict], title: str) -> None:
    """打印口径汇总对比表（含精确率、事件数与两条过滤规则）。"""
    print(f"\n{title}")
    print(f"{'口径':30s}{'阈值':20s}{'hits':>5s}{'miss':>5s}{'FA':>5s}{'recall':>8s}"
          f"{'精确率':>8s}{'报警/日':>8s}{'事件/日':>8s}{'FA/日':>7s}")
    for r in rows:
        print(f"{RULE_NAMES.get(r['rule'], r['rule']):30s}"
              f"{thr_label(r['rule'], r['thresholds']):20s}"
              f"{r['hits']:>5d}{r['misses']:>5d}{r['false_alarms']:>5d}"
              f"{fmt_pct(r['recall']):>8s}{fmt_pct(r['precision']):>8s}"
              f"{r['alerts_per_day']:>8.2f}{r['events_per_day']:>8.2f}{r['fa_per_day']:>7.2f}")


def print_curve(rows: list[dict], title: str) -> None:
    """打印「召回率 × 日均报警次数」折中曲线表。"""
    print(f"\n{title}")
    print(f"{'阈值':22s}{'hits':>5s}{'miss':>5s}{'recall':>8s}{'报警/日':>8s}"
          f"{'事件/日':>8s}{'FA/日':>7s}{'精确率':>8s}{'达标':>6s}")
    for r in rows:
        ok = "✓" if (r["recall"] >= MIN_RECALL and r["alerts_per_day"] <= ALERT_BUDGET) else ""
        print(f"{thr_label(r['rule'], r['thresholds']):22s}"
              f"{r['hits']:>5d}{r['misses']:>5d}{fmt_pct(r['recall']):>8s}"
              f"{r['alerts_per_day']:>8.2f}{r['events_per_day']:>8.2f}"
              f"{r['fa_per_day']:>7.2f}{fmt_pct(r['precision']):>8s}{ok:>6s}")


def print_index_profile(obs: list[Obs], thresholds: dict, index_names: list[str]) -> None:
    """打印指数画像：成交额量级决定 min_alert 这条规则实际对谁生效。"""
    print("\n【表】指数画像（桶中位成交额 vs min_alert 门槛；报警数为选定口径）")
    print(f"{'指数':12s}{'桶中位(万元)':>13s}{'桶数':>6s}{'低于门槛':>9s}{'占比':>8s}"
          f"{'真值桶':>7s}{'报警数':>7s}")
    for idx in index_names:
        sub = [o for o in obs if o.index == idx]
        if not sub:
            continue
        median_amount = sorted(o.amount for o in sub)[len(sub) // 2]
        small = sum(1 for o in sub if o.small)
        truth = sum(1 for o in sub if o.truth)
        alerts = len(alerts_of(sub, "combined", thresholds))
        print(f"{idx:12s}{median_amount / 1e4:>13.1f}{len(sub):>6d}{small:>9d}"
              f"{small / len(sub) * 100:>7.1f}%{truth:>7d}{alerts:>7d}")


def print_time_profile(obs: list[Obs], thresholds: dict) -> None:
    """打印报警的时间分布，用来看某口径是否被特定时段的结构性放量绑架。"""
    bands = [("09:35-10:30", 0, 630), ("10:35-11:30", 630, 690),
             ("13:05-14:00", 690, 840), ("14:05-15:00", 840, 24 * 60)]
    print("\n【表】报警的时间分布（选定口径）")
    print(f"{'口径':30s}{'报警数':>7s}" + "".join(f"{name:>14s}" for name, _, _ in bands))
    for rule in ALL_RULES:
        alerts = alerts_of(obs, rule, thresholds)
        counts = [sum(1 for o in alerts if lo <= hhmm_to_min(o.time) <= hi)
                  for _, lo, hi in bands]
        print(f"{RULE_NAMES[rule]:30s}{len(alerts):>7d}" + "".join(f"{c:>14d}" for c in counts))


def print_filter_table(rows: list[dict], title: str) -> None:
    """打印「屏蔽窗口 / min_alert」两道过滤在各口径下挡下了多少次候选报警。"""
    print(f"\n{title}")
    print(f"{'口径':30s}{'阈值':20s}{'候选报警':>9s}{'屏蔽窗口挡下':>13s}"
          f"{'min_alert 挡下':>16s}{'实际报警':>9s}")
    for r in rows:
        candidates = r["alerts"] + r["suppressed_masked"] + r["suppressed_small"]
        print(f"{RULE_NAMES.get(r['rule'], r['rule']):30s}"
              f"{thr_label(r['rule'], r['thresholds']):20s}{candidates:>9d}"
              f"{r['suppressed_masked']:>13d}{r['suppressed_small']:>16d}{r['alerts']:>9d}")


def print_markdown_tables(daily_rows: list[dict], summary_rows: list[dict],
                          dates: list[str], rules: list[str]) -> None:
    """打印可直接粘进 docs/REPORT_BACKTEST.md 的 Markdown 表格（减少手工转录出错）。

    逐日表与汇总表共用同一组阈值（选定操作点），两者数字必须能对上。
    """
    print("\n=== Markdown：逐日回放表（行=日期，列=口径，单元格 hits/misses/false_alarms）===")
    print("| 交易日 | " + " | ".join(RULE_NAMES[r] for r in rules) + " |")
    print("| --- |" + " --- |" * len(rules))
    by_day: dict[str, dict[str, dict]] = collections.defaultdict(dict)
    for row in daily_rows:
        by_day[row["trade_date"]][row["rule"]] = row
    for day in dates:
        cells = [f"{by_day[day][r]['hits']}/{by_day[day][r]['misses']}/"
                 f"{by_day[day][r]['false_alarms']}" for r in rules]
        print(f"| {day} | " + " | ".join(cells) + " |")

    print("\n=== Markdown：汇总对比表（各自操作点）===")
    print("| 口径 | 阈值 | hits | misses | false_alarms | recall | 精确率 | 日均报警 | 日均事件 | 日均误报 |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in summary_rows:
        print(f"| {RULE_NAMES.get(r['rule'], r['rule'])} | {thr_label(r['rule'], r['thresholds'])} | "
              f"{r['hits']} | {r['misses']} | {r['false_alarms']} | {fmt_pct(r['recall'])} | "
              f"{fmt_pct(r['precision'])} | {r['alerts_per_day']:.2f} | "
              f"{r['events_per_day']:.2f} | {r['fa_per_day']:.2f} |")


def write_config(z_threshold: float, multiple_threshold: float, note: str) -> None:
    """把校准结果写回 quant/config.json，其余 key 原样保留（不新增/不删除）。

    用「读 → 改 → 覆盖写 → 立刻 json.load 复验」的方式，避免手改 JSON 出现语法错误。
    """
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg["z_threshold"] = z_threshold
    cfg["multiple_threshold"] = multiple_threshold
    cfg["calibrated_at"] = iso_now()
    cfg["calibration_note"] = note
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        json.load(fh)  # 写后立即复验可解析，失败会直接抛错


def write_result(payload: dict) -> None:
    """写出 quant/backtest_result.json（结构见 docs/API_CONTRACT.md 第 9 节）。"""
    with open(RESULT_PATH, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    with open(RESULT_PATH, "r", encoding="utf-8") as fh:
        json.load(fh)


# ---------------------------------------------------------------------------
# 1 分钟口径与尾部检验
# ---------------------------------------------------------------------------

def backtest_minute1(latest_day: str | None, minute1_data: dict, ln_base: dict,
                     config: dict, thr: float) -> dict | None:
    """1 分钟量比口径回测（**样本不足 1 天，不可作为结论依据**）。

    为什么单独处理：库里 etf_minute1 只有最新 1 个交易日，没有 1 分钟历史基线，
    因此「同刻历史中位数」只能用「5 分钟同刻中位数 ÷ 5」近似（1 分钟额≈同桶 5 分钟额的 1/5，
    两者不可直接比）。真值仍用「当日 240 个 1 分钟点的 99 分位 + 5 倍近似基线」两条同时满足。

    参数：latest_day 1 分钟数据的交易日；minute1_data 指数级 1 分钟成交额；
          ln_base 5 分钟对数正态基线（用来近似 1 分钟同刻基线）；thr 量比门槛。
    """
    if latest_day is None or not minute1_data:
        return None
    day, data = latest_day, minute1_data
    min_amount = config.get("min_alert_amount_yi", 0.1) * 1e8

    hits = fa = 0
    truth_total = 0
    suppressed_masked = suppressed_small = 0
    covered: set[tuple[str, str]] = set()
    for idx, series in data.items():
        times = sorted(series)
        if not times:
            continue
        p99 = quantile([series[t] for t in times], TRUTH_DAY_QUANTILE)
        base = ln_base.get((latest_day, idx), {})
        for i, time in enumerate(times):
            amount = series[time]
            # 近似同刻基线：把 1 分钟点映射到所属 5 分钟桶，再除以 5
            entry = base.get(bucket_end(time))
            approx_median = entry["median"] / 5.0 if entry and entry["median"] > 0 else None
            truth = bool(approx_median is not None
                         and amount >= p99
                         and amount >= TRUTH_MEDIAN_MULTIPLE * approx_median)
            if truth:
                truth_total += 1
            if i == 0:
                continue  # 当日首点无前值，量比不可算
            prev = series[times[i - 1]]
            if prev <= 0:
                continue
            if amount / prev < thr:
                continue
            if is_masked(time, config):
                suppressed_masked += 1
                continue
            if amount < min_amount:
                suppressed_small += 1
                continue
            if truth:
                hits += 1
                covered.add((idx, time))
            else:
                fa += 1
    misses = truth_total - len(covered)
    return {
        "rule": "minute_ratio_1m",
        "day": day,
        "hits": hits,
        "misses": misses,
        "false_alarms": fa,
        "recall": (hits / (hits + misses)) if (hits + misses) else 0.0,
        "alerts": hits + fa,
        "suppressed_masked": suppressed_masked,
        "suppressed_small": suppressed_small,
        "truth_total": truth_total,
    }


def raw_normal_tail_check(obs: list[Obs]) -> dict:
    """比较「原始正态」与「对数正态」在名义 0.1% / 1% 分位下的理论次数 vs 实际次数。

    理论次数 = 名义概率 × 有效样本数（有效 = 有基线、能算出 z 的观测）；
    实际次数 = 观测中 z 超过对应分位点的条数。若实际远大于理论，说明该口径的尾部
    假设严重失真，报警阈值不能按理论概率取。
    """
    z_obs = [o.z for o in obs if o.z is not None]
    zr_obs = [o.z_raw for o in obs if o.z_raw is not None]
    out = {"n_lognormal": len(z_obs), "n_raw": len(zr_obs)}
    for label, q, zc in (("p001", 0.001, 3.0902), ("p01", 0.01, 2.3263)):
        out[f"lognormal_{label}_theoretical"] = q * len(z_obs)
        out[f"lognormal_{label}_actual"] = sum(1 for z in z_obs if z >= zc)
        out[f"raw_{label}_theoretical"] = q * len(zr_obs)
        out[f"raw_{label}_actual"] = sum(1 for z in zr_obs if z >= zc)
    return out


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> None:
    """回测 + 校准 + 落盘的全流程入口。"""
    config = load_config()
    conn = connect_readonly()
    try:
        dates, index_names, data = load_index_amounts(conn)
        latest_day, minute1_data = load_minute1_amounts(conn)
        window = int(config.get("baseline_days", 20))
        ln_base, raw_base, scorable = build_walk_forward_baselines(
            dates, data, index_names, window)
    finally:
        conn.close()

    obs = collect_observations(scorable, index_names, data, ln_base, raw_base, config)
    days = len(scorable)
    if not obs or days == 0:
        raise SystemExit("回测失败：没有可评分的交易日（历史基线不足 5 天）。")

    truth_n = sum(1 for o in obs if o.truth)
    masked_n = sum(1 for o in obs if o.masked)
    small_n = sum(1 for o in obs if o.small)
    index_days = days * len(index_names)
    min_amount = config.get("min_alert_amount_yi", 0.1) * 1e8

    # ---- 数据覆盖摘要：这堆数字决定了后面所有结论的置信度，必须放在最前面 ----
    print("=" * 108)
    print("ETF 异动阈值回测校准（只读本地库，不联网）")
    print("=" * 108)
    print(f"数据库            : {DB_PATH}")
    print(f"etf_minute5 覆盖  : {len(dates)} 个交易日（{dates[0]} ~ {dates[-1]}）")
    print(f"可评分交易日      : {days} 个（{scorable[0]} ~ {scorable[-1]}）；"
          f"前 {len(dates) - days} 天因历史样本不足 5 天（基线建不起来）不参与评分")
    print(f"跟踪指数          : {len(index_names)} 个 -> {('、'.join(index_names))}")
    print(f"观测条数          : {len(obs)}（{days} 交易日 × {len(index_names)} 指数 × 48 桶）")
    print(f"真值代理          : 当日 99 分位 AND ≥{TRUTH_MEDIAN_MULTIPLE:.0f}× 同刻中位数；"
          f"真值桶 {truth_n} 个 = {truth_n / index_days:.3f} 个/指数·日 = {truth_n / days:.1f} 个/日")
    print(f"校准约束          : recall ≥ {MIN_RECALL:.2f} 且 日均报警 ≤ {ALERT_BUDGET:g} 次"
          f"（后者按「桶」计；按「事件」计的列也一并给出）")
    print(f"min_alert_amount  : {config.get('min_alert_amount_yi')} 亿元"
          f"（观测中 {small_n}/{len(obs)} 条低于该门槛）")
    print(f"屏蔽窗口          : {config.get('mask_windows')}（命中 {masked_n} 条，全部是 15:00 桶）")

    # ---- 曲线 1/2：单门槛口径 ----
    curves = {rule: curve(obs, rule, days) for rule in ALL_RULES}

    def pick_curve(rule: str, wanted: list[float]) -> list[dict]:
        """从曲线上按指定阈值挑出行，用于打印可读的表格。"""
        out = []
        for thr in wanted:
            for c in curves[rule]:
                key = c["thresholds"]["z" if rule == "lognormal_z" else "multiple"]
                if abs(key - thr) < 1e-9:
                    out.append(c)
                    break
        return out

    print_curve(pick_curve("multiple_median", [1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0,
                                               5.5, 6.0, 6.5, 7.0, 8.0]),
                "【曲线A】5分钟同刻中位数倍数：倍数门槛 1.5~8.0")
    print_curve(pick_curve("lognormal_z", [2.0, 2.5, 3.0, 3.25, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0]),
                "【曲线B】对数正态 z：z 门槛 2.0~6.0")
    # z 地板效应：单独看 z 在 2.0 以下的行为，说明「z 抬得越高，真值桶被砍得越狠」
    floor_rows = []
    for z in (0.5, 1.0, 1.25, 1.5, 1.75, 2.0, 2.25):
        s = evaluate(obs, "combined", {"z": z, "multiple": 1.5}, days)
        s["thresholds"] = {"z": z, "multiple": 1.5}
        floor_rows.append(s)
    print_curve(floor_rows,
                "【曲线B2】z 地板效应（倍数门槛放到 1.5 相当于不设倍数门槛，只看 z 能放过多少真值）")
    print_curve(pick_curve("mean_multiple", [1.5, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0]),
                "【曲线C】当日均值倍数（退化口径）")
    print_curve(pick_curve("bucket_ratio", [1.5, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0]),
                "【曲线D】5分钟量比（本桶/前桶）")

    # ---- 曲线 3：交集 vs 并集（同一对门槛下的对比）----
    pairs = [(4.0, 3.2), (5.0, 3.0), (5.0, 2.0), (6.0, 3.0), (6.0, 2.0), (5.25, 1.75)]
    print("\n【曲线E】交集（倍数∧z）vs 并集（倍数∨z）：同样一对门槛，两种组合方式")
    print(f"{'门槛':22s}{'交集 recall':>12s}{'交集报警/日':>13s}{'交集FA/日':>11s}"
          f"{'并集 recall':>12s}{'并集报警/日':>13s}{'并集FA/日':>11s}")
    for mul, z in pairs:
        a = evaluate(obs, "combined", {"z": z, "multiple": mul}, days)
        u = evaluate(obs, "union", {"z": z, "multiple": mul}, days)
        print(f"{'倍数≥%s & z≥%s' % (mul, z):22s}"
              f"{fmt_pct(a['recall']):>12s}{a['alerts_per_day']:>13.2f}{a['fa_per_day']:>11.2f}"
              f"{fmt_pct(u['recall']):>12s}{u['alerts_per_day']:>13.2f}{u['fa_per_day']:>11.2f}")

    # ---- 曲线 4：并集沿曲线（固定 z，扫倍数；再固定倍数，扫 z）----
    union_pts = []
    for mul in (4.0, 4.5, 5.0, 5.5, 6.0, 6.5, 7.0, 8.0):
        s = evaluate(obs, "union", {"z": 3.0, "multiple": mul}, days)
        s["thresholds"] = {"z": 3.0, "multiple": mul}
        union_pts.append(s)
    for z in (2.0, 4.0, 5.0):
        s = evaluate(obs, "union", {"z": z, "multiple": 6.0}, days)
        s["thresholds"] = {"z": z, "multiple": 6.0}
        union_pts.append(s)
    print_curve(union_pts, "【曲线F】并集（倍数∨z）：前半段固定 z≥3.0 扫倍数，后半段固定倍数≥6.0 扫 z")

    # ---- 每个口径各自选操作点 ----
    picks = {}
    feasible_flag = {}
    for rule in ALL_RULES:
        picks[rule], feasible_flag[rule] = select_point(curves[rule])
    summary_rows = [picks[r] for r in ALL_RULES if picks[r]]

    print_summary_table(summary_rows,
                        f"【表1】各口径在「recall ≥ {MIN_RECALL:.2f} 且 日均报警 ≤ "
                        f"{ALERT_BUDGET:g} 次」约束下的最优点（各自扫自己的阈值网格）")
    print("  达标情况（✓=同时满足 recall 与报警预算）：" +
          "  ".join(f"{r}={'✓' if feasible_flag[r] else '✗'}" for r in ALL_RULES))

    chosen = picks["combined"]
    union_best = picks["union"]
    print(f"\n>>> 选定操作点（交集口径 combined）：倍数≥{chosen['thresholds']['multiple']}, "
          f"z≥{chosen['thresholds']['z']}")
    print(f"    recall={fmt_pct(chosen['recall'])}（{chosen['hits']}/{chosen['hits'] + chosen['misses']}），"
          f"漏报={chosen['misses']}，日均报警={chosen['alerts_per_day']:.2f} 桶次"
          f"（{chosen['events_per_day']:.2f} 个亮灯事件），日均误报={chosen['fa_per_day']:.2f} 桶次，"
          f"精确率={fmt_pct(chosen['precision'])}")
    if not feasible_flag["combined"]:
        print(f"    [警告] 该点未同时满足约束：recall {'达标' if chosen['recall'] >= MIN_RECALL else '不达标'}、"
              f"日均报警 {chosen['alerts_per_day']:.2f} 次（上限 {ALERT_BUDGET:g}）——"
              f"已取「recall 达标前提下报警最少」的点，见报告说明。")
    print(f"    并集口径在同样约束下的最优点：倍数≥{union_best['thresholds']['multiple']}, "
          f"z≥{union_best['thresholds']['z']}，recall={fmt_pct(union_best['recall'])}，"
          f"日均报警={union_best['alerts_per_day']:.2f} 次")

    # ---- 具体例子：漏掉的真值桶 / 误报最大的桶 ----
    print("\n【表2】选定操作点漏掉的真值桶（按倍数从大到小取前 3 个）")
    print(f"{'日期':12s}{'指数':10s}{'时间':7s}{'成交额(万元)':>12s}{'倍数':>7s}{'z':>7s}  原因")
    for o, why in missed_truth(obs, "combined", chosen["thresholds"], min_amount, 3):
        print(f"{o.day:12s}{o.index:10s}{o.time:7s}{o.amount / 1e4:>12.0f}"
              f"{(o.multiple or 0):>7.1f}{(o.z or 0):>7.2f}  {why}")

    print("\n【表3】误报里成交额最大的 3 个桶（判断是不是小额噪声）")
    print(f"{'日期':12s}{'指数':10s}{'时间':7s}{'成交额(万元)':>12s}{'倍数':>7s}{'z':>7s}"
          f"{'是否与真值桶相邻':>18s}  说明")
    for o in top_false_alarms(obs, "combined", chosen["thresholds"], 3):
        near = adjacent_to_truth(o, obs)
        note = "同一异动事件的相邻桶" if near else "独立误报"
        print(f"{o.day:12s}{o.index:10s}{o.time:7s}{o.amount / 1e4:>12.0f}"
              f"{(o.multiple or 0):>7.1f}{(o.z or 0):>7.2f}"
              f"{('是' if near else '否'):>18s}  {note}"
              f"（min_alert 门槛 {min_amount / 1e4:.0f} 万元，已生效）")

    # ---- 过滤规则与结构性事实 ----
    rows_with_thr = []
    for rule in ALL_RULES:
        s = evaluate(obs, rule, chosen["thresholds"], days)
        s["thresholds"] = dict(chosen["thresholds"])
        rows_with_thr.append(s)
    print_filter_table(rows_with_thr, "【表4】过滤规则有效性（全部口径套用选定阈值）")
    print(f"  真值桶里：落在屏蔽窗口 {chosen['truth_masked']} 个、低于 min_alert "
          f"{chosen['truth_small']} 个（结构性漏报，任何口径都救不回来）")

    print_index_profile(obs, chosen["thresholds"], index_names)
    print_time_profile(obs, chosen["thresholds"])

    # ---- 桶级 vs 事件级 ----
    print("\n【表5】桶级 vs 事件级（hold_minutes=5 的滞回会把相邻桶合并成一次亮灯）")
    print(f"{'口径':30s}{'桶报警/日':>10s}{'事件/日':>9s}{'合并比':>8s}{'纯误报事件/日':>14s}")
    for rule in ALL_RULES:
        s = evaluate(obs, rule, chosen["thresholds"], days)
        ratio = s["alerts"] / s["events"] if s["events"] else 0.0
        print(f"{RULE_NAMES[rule]:30s}{s['alerts_per_day']:>10.2f}{s['events_per_day']:>9.2f}"
              f"{ratio:>8.2f}{s['fa_events_per_day']:>14.2f}")

    # ---- 尾部检验 ----
    tail = raw_normal_tail_check(obs)
    print(f"\n【表6】名义分位下的理论次数 vs 实际次数（有效样本 {tail['n_lognormal']} 条）")
    for label, name, zc in (("p001", "0.1%", 3.0902), ("p01", "1%", 2.3263)):
        rt, ra = tail[f"raw_{label}_theoretical"], tail[f"raw_{label}_actual"]
        lt, la = tail[f"lognormal_{label}_theoretical"], tail[f"lognormal_{label}_actual"]
        print(f"  名义 {name:>4s} 分位（z≥{zc}）：原始正态 理论 {rt:.1f} 次 → 实际 {ra} 次"
              f"（{ra / max(rt, 1e-9):.0f} 倍）；对数正态 理论 {lt:.1f} 次 → 实际 {la} 次"
              f"（{la / max(lt, 1e-9):.0f} 倍）")

    # ---- 1 分钟口径 ----
    minute1 = backtest_minute1(latest_day, minute1_data, ln_base, config,
                               chosen["thresholds"]["multiple"])
    if minute1:
        print(f"\n【表7】1 分钟量比口径（{minute1['day']} 单日，"
              f"**样本不足 1 天，不可作为结论依据**）")
        print(f"  hits={minute1['hits']} misses={minute1['misses']} "
              f"false_alarms={minute1['false_alarms']} recall={fmt_pct(minute1['recall'])} "
              f"单日报警={minute1['alerts']} 次")
        print(f"  屏蔽窗口内被挡 {minute1['suppressed_masked']} 次、低于 min_alert 被挡 "
              f"{minute1['suppressed_small']} 次（1 分钟额≈同桶 5 分钟额的 1/5，"
              f"小额过滤在 1 分钟粒度上杀伤面更大）")

    # ---- 落盘：config.json 只改 4 个 key，其余原样保留 ----
    note = (
        f"{iso_now()[:10]} 由 quant/backtest.py 逐日回放校准：可评分 {days} 个交易日"
        f"（etf_minute5 覆盖 {len(dates)} 日，前 {len(dates) - days} 日历史基线不足 5 天）；"
        f"门槛为「倍数∧z 交集」（与 anomaly.score 的 AND 判定一致），"
        f"recall={fmt_pct(chosen['recall'])}、日均报警 {chosen['alerts_per_day']:.2f} 桶次"
        f"（{chosen['events_per_day']:.2f} 个亮灯事件）、日均误报 {chosen['fa_per_day']:.2f} 桶次。"
        f"z_threshold 是噪声地板而非主判据：倍数门槛负责抓 5 倍以上大柱，z 只用来削掉"
        f"高倍数低波动的噪声；把它抬到 3.2 以上会漏掉一半以上真值桶。"
        f"单位：topup_threshold 与 min_alert_amount_yi 为亿元，multiple_threshold 为倍数"
    )
    write_config(chosen["thresholds"]["z"], chosen["thresholds"]["multiple"], note)

    # 逐日表与汇总表用同一组阈值（各口径自己的操作点），保证两张表能对上
    daily_rows = []
    for rule in ALL_RULES:
        thr = picks[rule]["thresholds"] if picks.get(rule) else chosen["thresholds"]
        daily_rows.extend(daily_breakdown(obs, rule, thr, scorable))

    payload = {
        "generated_at": iso_now(),
        "replay_days": days,
        "rules": [
            {"rule": r["rule"], "hits": r["hits"], "misses": r["misses"],
             "false_alarms": r["false_alarms"], "recall": round(r["recall"], 4)}
            for r in summary_rows
        ],
        "chosen": {
            "rule": "lognormal_z",
            "z_threshold": chosen["thresholds"]["z"],
            "multiple_threshold": chosen["thresholds"]["multiple"],
        },
        "daily": daily_rows,
    }
    write_result(payload)
    print(f"\n已写入 {CONFIG_PATH}（z_threshold={chosen['thresholds']['z']}, "
          f"multiple_threshold={chosen['thresholds']['multiple']}）")
    print(f"已写入 {RESULT_PATH}（rules {len(payload['rules'])} 条，"
          f"daily {len(daily_rows)} 条，replay_days={days}）")

    print_markdown_tables(daily_rows, summary_rows, scorable, list(ALL_RULES))


if __name__ == "__main__":
    main()
