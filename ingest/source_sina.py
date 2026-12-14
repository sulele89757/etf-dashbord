"""新浪 K 线源（免费、无需 token），本项目的**主数据源**。

为什么用它当主源：5 分钟与 1 分钟 K 的每一条都直接带 `amount`（真实成交额，元），
不需要用「成交量 × 价格」估算；1023 根 5 分钟 K 正好覆盖约 21 个交易日，
满足「过去 20 个交易日同一时点」的基线需求。

已知限制：日线接口只给 volume（股），不快 amount，因此日成交额按 volume × close 近似，
误差约 1–2%（与原始页面的估算口径一致）。
"""

from __future__ import annotations

import json
import random
import time
import urllib.request

BASE = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
        "?symbol={symbol}&scale={scale}&ma=no&datalen={datalen}")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Referer": "https://finance.sina.com.cn",
}


def http_get(url: str, timeout: int = 25, retries: int = 3) -> bytes:
    """带 Referer 的 GET，失败指数退避重试。"""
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


def index_symbol(code: str) -> str:
    """指数代码 → 新浪 symbol：399 开头走深市，其余走沪市。"""
    return ("sz" if code.startswith("399") else "sh") + code


def fetch_kline(symbol: str, scale: int, datalen: int = 1023) -> list[dict]:
    """抓 K 线。

    scale: 1=1 分钟, 5=5 分钟, 240=日线
    返回 [{time, open, close, high, low, volume, amount}]，
    amount 可能为 None（日线接口不给），由调用方按 volume × close 近似。
    """
    raw = http_get(BASE.format(symbol=symbol, scale=scale, datalen=datalen))
    payload = json.loads(raw.decode("utf-8", "ignore"))
    if not isinstance(payload, list):
        raise RuntimeError(f"新浪返回非列表：{str(payload)[:120]}")
    out: list[dict] = []
    for row in payload:
        amount = row.get("amount")
        out.append({
            "time": row["day"],
            "open": float(row["open"]),
            "close": float(row["close"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "volume": float(row["volume"]),
            "amount": float(amount) if amount not in (None, "", "0") else None,
        })
    return out


def bar_amount(bar: dict) -> float:
    """取成交额；日线缺失时用 volume × close 近似（误差 1–2%）。"""
    if bar.get("amount"):
        return float(bar["amount"])
    return float(bar["volume"]) * float(bar["close"])
