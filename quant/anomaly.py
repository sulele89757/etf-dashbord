"""分钟级异动打分（对数正态口径）。

为什么用「同一时点」而不是全天均值：
ETF 分钟成交额在开盘、尾盘天然放量，用全天均值做分母会让早盘永远「放量」、
午盘永远「缩量」。因此基线按「过去 N 个交易日的同一个 5 分钟桶」分别估计。

为什么取对数：
分钟成交额是严重右偏厚尾分布，直接套正态算上尾概率会疯狂误报
（原文实测：0.1% 理论上该出 4 次，实际出了 182 次）。先取 ln 再套正态后，
日常报警次数回落到每天 1-2 次。

输出不是「概率」而是「异常程度」：z 与分位用于排序，阈值必须由回测校准，
不能死卡理论概率。
"""

from __future__ import annotations

import json
import math
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "quant", "config.json")

DEFAULT_CONFIG = {
    "z_threshold": 3.2,
    "multiple_threshold": 4.0,
    "threshold_mode": "and",
    "baseline_days": 20,
    "hold_minutes": 5,
    "mask_windows": [["09:30", "09:34"], ["14:56", "15:00"]],
    "topup_threshold": 100.0,
    "topup_excluded_periods": [],
    "min_alert_amount_yi": 0.1,
}


def load_config() -> dict:
    """读取校准配置；文件缺失或损坏时回退默认值，不让服务起不来。"""
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    except (OSError, ValueError):
        pass
    return cfg


def hhmm_to_min(value: str) -> int:
    """HH:MM → 当日分钟数。"""
    hh, _, mm = value.partition(":")
    return int(hh) * 60 + int(mm)


def bucket_end(time: str) -> str:
    """把 1 分钟时间点映射到所属 5 分钟桶的桶末标签。

    东财 5 分钟 K 的时间戳是桶末（09:35、11:30、13:05 …），所以 1 分钟点
    必须向上取整到下一个 5 分钟刻度；跨越午休时 13:00 归到 13:05。
    """
    minute = hhmm_to_min(time)
    if minute >= 13 * 60:
        base = 13 * 60
    else:
        base = 9 * 60 + 30
    offset = minute - base
    idx = max(1, math.ceil(offset / 5))
    end = base + idx * 5
    return f"{end // 60:02d}:{end % 60:02d}"


def is_masked(time: str, config: dict) -> bool:
    """判断是否落在屏蔽窗口（开盘 5 分钟 / 尾盘 5 分钟）。

    这两个窗口是集合竞价与尾盘调仓的天然巨量，报警无意义；
    但柱子照画，所以只屏蔽「报警」，不屏蔽数据。
    """
    minute = hhmm_to_min(time)
    for start, end in config.get("mask_windows", []):
        if hhmm_to_min(start) <= minute <= hhmm_to_min(end):
            return True
    return False


def build_baseline(day_buckets: dict[str, dict[str, float]], min_days: int = 5) -> dict[str, dict]:
    """按「同一个 5 分钟桶」建立对数正态基线。

    参数：{交易日: {桶末时间: 该桶成交额}}，来自近 20 个交易日的 5 分钟数据。
    返回：{桶末时间: {mu, sigma, median, n}}；样本不足的桶直接丢弃，
    避免用 1-2 天数据算出假基线。
    """
    samples: dict[str, list[float]] = {}
    for _day, buckets in day_buckets.items():
        for time, amount in buckets.items():
            if amount <= 0:
                continue
            samples.setdefault(time, []).append(math.log(amount))

    baseline: dict[str, dict] = {}
    for time, values in samples.items():
        if len(values) < min_days:
            continue
        n = len(values)
        mu = sum(values) / n
        var = sum((v - mu) ** 2 for v in values) / max(n - 1, 1)
        ordered = sorted(values)
        mid = n // 2
        median = ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2
        baseline[time] = {
            "mu": mu,
            "sigma": math.sqrt(var) if var > 0 else 0.0,
            "median": math.exp(median),
            "n": n,
        }
    return baseline


def normal_cdf(z: float) -> float:
    """标准正态分布函数（用于把 z 换成分位）。"""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def score(amount: float, baseline_entry: dict | None, time: str, config: dict) -> dict:
    """给单个时点打分。

    返回 {amount, multiple, z, pct, alert, masked}：
    - multiple：相对同刻历史中位数的放量倍数；
    - z：ln(成交额) 相对同刻历史的标准化偏离；
    - pct：对数正态上尾分位（保留 2 位，仅作排序参考，不作判定依据）；
    - alert：是否达到报警条件（需同时过倍数与 z 门槛，且不在屏蔽窗口）。
    """
    masked = is_masked(time, config)
    multiple = 0.0
    z = 0.0
    pct = 0.0
    if baseline_entry and baseline_entry["median"] > 0 and amount > 0:
        multiple = amount / baseline_entry["median"]
        sigma = baseline_entry["sigma"]
        z = (math.log(amount) - baseline_entry["mu"]) / sigma if sigma > 0 else 0.0
        pct = round(normal_cdf(z) * 100, 2)
    # 门槛组合方式由回测校准决定：
    # - and：倍数与 z 同时达标（误报最少，但会同时漏掉「量大 z 不高」与「z 高但量不大」两类真值）
    # - or ：任一达标即报警（召回优先，适合看板「宁可多亮一次，不要漏掉大柱」的用途）
    multiple_ok = multiple >= config.get("multiple_threshold", 4.0)
    z_ok = z >= config.get("z_threshold", 3.2)
    hit = ((multiple_ok and z_ok) if config.get("threshold_mode", "and") == "and"
           else (multiple_ok or z_ok))
    alert = (
        not masked
        and amount > 0
        # 成交额过小的桶波动极大，容易产生假报警（原文：成交量本就不大的 ETF 最容易被干扰）
        and amount >= config.get("min_alert_amount_yi", 0.1) * 1e8
        and hit
    )
    return {
        "time": time,
        "amount": amount,
        "multiple": round(multiple, 2),
        "z": round(z, 2),
        "pct": pct,
        "alert": alert,
        "masked": masked,
    }


def series_state(points: list[dict], config: dict, now_time: str | None = None) -> dict:
    """把一天的逐分钟打分聚合成卡片状态。

    两条规则来自原文实测：
    1. 亮灯后保留 hold_minutes 分钟（默认 5），避免盯盘时低头回消息就错过闪灭；
    2. 分钟图红标保留全天，方便盘后复盘。

    now_time 是「当前时刻」：盘中必须传真实时钟，否则数据陈旧时灯会一直不熄。
    收盘后传 "15:00"（或更晚），最后一次触发早就超过保持期，亮灯自然为 False，
    复盘看 `alert_today` 即可。
    """
    hold = int(config.get("hold_minutes", 5))
    markers: list[dict] = []
    last_alert_minute: int | None = None
    max_multiple = 0.0
    max_z = 0.0
    alert_count = 0

    for point in points:
        if point["alert"]:
            alert_count += 1
            markers.append({
                "time": point["time"],
                "multiple": point["multiple"],
                "z": point["z"],
            })
            last_alert_minute = hhmm_to_min(point["time"])
        max_multiple = max(max_multiple, point["multiple"])
        max_z = max(max_z, point["z"])

    # 优先用调用方传入的真实时钟；只有没传时才退回数据末桶（离线脚本场景）
    now_minute = hhmm_to_min(now_time) if now_time else (
        hhmm_to_min(points[-1]["time"]) if points else 0)
    holding = last_alert_minute is not None and now_minute - last_alert_minute <= hold
    return {
        "alert_state": holding,
        # 当日是否曾经触发过：收盘后「5 分钟保持」必然已回落，复盘时需要这个标记
        "alert_today": alert_count > 0,
        "alert_count": alert_count,
        "last_alert_time": (f"{last_alert_minute // 60:02d}:{last_alert_minute % 60:02d}"
                            if last_alert_minute is not None else None),
        "markers": markers,
        "max_multiple": round(max_multiple, 2),
        "max_z": round(max_z, 2),
    }
