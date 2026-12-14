"""腾讯公开行情源（免费、无需 token）。

用途：
1. 批量快照：一次请求拿 24 只 ETF 的现价、成交额、外盘/内盘、规模、总份额；
2. 当日分时：拿每只 ETF 当日「时间 + 累计成交量 + 累计成交额」，差分后得到每分钟成交额。

编码注意：qt.gtimg.cn 返回 GBK，必须显式解码，否则中文名会乱码。
字段索引见 docs/DATA_SOURCE.md（0 起，按 ~ 切分）。
"""

from __future__ import annotations

import random
import time
import urllib.request

QUOTE_URL = "https://qt.gtimg.cn/q="

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Referer": "https://gu.qq.com/",
}


def http_get(url: str, timeout: int = 15, retries: int = 3) -> bytes:
    """带浏览器 UA 的 GET，失败时指数退避重试；返回原始字节（调用方决定编码）。"""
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


def _num(fields: list[str], idx: int, default: float = 0.0) -> float:
    """安全取数值字段：腾讯在停牌/无成交时会返回空串。"""
    if idx >= len(fields):
        return default
    raw = fields[idx].strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def fetch_snapshot(tcodes: list[str]) -> dict[str, dict]:
    """批量抓取快照。

    参数：tcodes 形如 ["sh510300", "sz159919"]
    返回：{tcode: {name, price, pre_close, volume_hand, outer_hand, inner_hand,
                   amount_yuan, market_cap_yi, share_fen, quote_time}}

    amount_yuan：腾讯 37 号字段是「万元」，这里统一换成元。
    share_fen：72 号字段是总份额（份），整数无噪声。
    """
    url = QUOTE_URL + ",".join(tcodes)
    raw = http_get(url).decode("gbk", "ignore")
    out: dict[str, dict] = {}
    for line in raw.split(";"):
        line = line.strip()
        if not line.startswith("v_"):
            continue
        head, _, payload = line.partition("=")
        tcode = head[2:]
        fields = payload.strip().strip('"').split("~")
        if len(fields) < 40:
            continue
        out[tcode] = {
            "name": fields[1],
            "code": fields[2],
            "price": _num(fields, 3),
            "pre_close": _num(fields, 4),
            "open": _num(fields, 5),
            "volume_hand": _num(fields, 6),
            "outer_hand": _num(fields, 7),
            "inner_hand": _num(fields, 8),
            "quote_time": fields[30],
            "pct": _num(fields, 32),
            "amount_yuan": _num(fields, 37) * 1e4,
            "market_cap_yi": _num(fields, 45),
            "share_fen": _num(fields, 72),
        }
    return out
