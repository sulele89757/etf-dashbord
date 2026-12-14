"""东方财富公开 K 线源（免费、无需 token）。

用途：
1. klt=5  → 近 20 个交易日、每日 48 桶的 5 分钟成交额（建「同一时点」基线）；
2. klt=1  → 当日 1 分钟成交额（画分钟柱、算异动）；
3. klt=101→ 日线，资金全景回溯到 2023-10（实测可回溯到 2018 年）。

注意：东财返回的 klines 是 CSV 字符串数组，字段顺序由 fields2 决定：
时间,开,收,高,低,成交量(手),成交额(元)
"""

from __future__ import annotations

import json
import random
import time
import urllib.request

KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
FIELDS1 = "f1,f2,f3,f4,f5,f6"
FIELDS2 = "f51,f52,f53,f54,f55,f56,f57"  # 时间,开,收,高,低,量,额

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
}


def http_get(url: str, timeout: int = 20, retries: int = 3) -> bytes:
    """带 Referer 的 GET，失败时指数退避重试。

    东财在短时间高并发时经常直接断连（RemoteDisconnected），不加退避会导致
    整批采集失败；这里最多重试 3 次，间隔 1s / 2s / 4s 并带随机抖动。
    """
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt < retries - 1:
                time.sleep((2 ** attempt) + random.uniform(0, 0.5))
    raise last_error  # type: ignore[misc]


def market_of(code: str) -> int:
    """判断证券所属市场：1=沪市，0=深市。

    沪市：5xxxxx（ETF）、6xxxxx（股票）、000xxx 指数（上证综指用 1.000001 特例）
    深市：0/1/3 开头（0xxxxx 股票、15xxxx/16xxxx 基金、399xxx 指数）
    """
    if code.startswith(("5", "6")):
        return 1
    return 0


def secid(code: str, index: bool = False) -> str:
    """拼出东财 secid。

    指数代码是 6 位纯数字（000001 上证综指 / 000300 沪深300 / 399006 创业板指），
    必须由调用方显式传 index=True，否则 000001 会被当成深市股票。
    """
    if index:
        # 399xxx 是深证系列，其余（000xxx/000001/000905/932000 等）走沪市
        market = 0 if code.startswith("399") else 1
        return f"{market}.{code}"
    return f"{market_of(code)}.{code}"


def fetch_kline(code: str, klt: int, lmt: int = 1000, index: bool = False) -> list[dict]:
    """抓 K 线。

    klt: 1=1 分钟, 5=5 分钟, 101=日线
    返回：[{time, open, close, high, low, volume_hand, amount}]，
    amount 单位为元；time 为 "YYYY-MM-DD HH:MM" 或 "YYYY-MM-DD"。
    """
    url = (
        f"{KLINE_URL}?secid={secid(code, index)}&fields1={FIELDS1}&fields2={FIELDS2}"
        f"&klt={klt}&fqt=0&end=20500101&lmt={lmt}"
    )
    payload = json.loads(http_get(url).decode("utf-8", "ignore"))
    data = payload.get("data") or {}
    out: list[dict] = []
    for line in data.get("klines") or []:
        parts = line.split(",")
        if len(parts) < 7:
            continue
        out.append({
            "time": parts[0],
            "open": float(parts[1]),
            "close": float(parts[2]),
            "high": float(parts[3]),
            "low": float(parts[4]),
            "volume_hand": float(parts[5]),
            "amount": float(parts[6]),
        })
    return out


def fetch_daily(code: str, lmt: int = 2000, index: bool = False) -> list[dict]:
    """日线快捷方式。"""
    return fetch_kline(code, klt=101, lmt=lmt, index=index)


def fetch_minute1(code: str, index: bool = False) -> list[dict]:
    """当日 1 分钟线。"""
    return fetch_kline(code, klt=1, lmt=300, index=index)


def fetch_minute5(code: str, lmt: int = 1000, index: bool = False) -> list[dict]:
    """5 分钟线（1000 根约 20 个交易日）。"""
    return fetch_kline(code, klt=5, lmt=lmt, index=index)
