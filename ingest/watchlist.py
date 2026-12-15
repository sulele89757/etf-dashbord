"""自选名单（watchlist）的读取、校验与保存。

三份文件的分工：
- assets/huijin_pool.json      2025 年报披露的汇金历史持仓池（只读），只用于给老成员标注 huijin_yi；
- assets/watchlist.default.json 默认监测池（首次运行、或面板点「恢复默认」时使用）；
- config/watchlist.json        运行期实际生效的监测池（用户可手改，或由面板「自选管理」写入）。

名单元素：{code, name, index, group}；tcode 由代码推导，index_code 可由条目显式给出，
否则查 INDEX_MAP。指数名称不在 INDEX_MAP 又没给 index_code 时直接报错，避免「卡片缺指数线」。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HUJIN_POOL_PATH = os.path.join(ROOT, "assets", "huijin_pool.json")
DEFAULT_WATCHLIST_PATH = os.path.join(ROOT, "assets", "watchlist.default.json")
CONFIG_PATH = os.path.join(ROOT, "config", "watchlist.json")

BENCHMARK = ("000001", "上证综指")

# 跟踪指数名称 → 指数代码（新增指数在此登记；条目里也可用 index_code 单独指定）
INDEX_MAP = {
    "沪深300": "000300",
    "上证50": "000016",
    "中证500": "000905",
    "中证1000": "000852",
    "中证A500": "000510",
    "科创50": "000688",
    "创业板指": "399006",
    "科创100": "000698",
    "创业板50": "399673",
    "上证180": "000010",
    "上证180金融": "000018",
    "深证100": "399330",
    "中证800": "000906",
}


def tcode_of(code: str) -> str:
    """6 位 ETF 代码 → 带市场前缀的行情代码（5 开头沪市，其余深市）。"""
    return ("sh" if code[:1] == "5" else "sz") + code


def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _atomic_write(path: str, payload: dict) -> None:
    """先写临时文件再原子替换，避免写到一半被采集器/服务读到。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def load_huijin_pool() -> dict[str, dict]:
    """历史池：{code: {name, index, huijin_yi}}；文件缺失时返回空字典（仅失去历史标注）。"""
    if not os.path.exists(HUJIN_POOL_PATH):
        return {}
    items = _read_json(HUJIN_POOL_PATH).get("items", [])
    return {it["code"]: it for it in items}


def default_items() -> list[dict]:
    """默认监测池（推荐名单）原始条目。"""
    if not os.path.exists(DEFAULT_WATCHLIST_PATH):
        return []
    return _read_json(DEFAULT_WATCHLIST_PATH).get("items", [])


def ensure_config() -> None:
    """首次运行自动把默认名单复制成 config/watchlist.json。"""
    if os.path.exists(CONFIG_PATH):
        return
    items = default_items()
    if not items:
        raise RuntimeError("缺少 assets/watchlist.default.json，无法生成默认自选名单")
    _atomic_write(CONFIG_PATH, {
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "items": [
            {"code": it["code"], "name": it.get("name", ""), "index": it["index"],
             "index_code": it.get("index_code") or INDEX_MAP.get(it["index"], ""),
             "group": it.get("group", "core")}
            for it in items
        ],
    })


def read_config_items() -> list[dict]:
    """读取运行期名单原始条目（不存在则按默认生成）。"""
    ensure_config()
    return _read_json(CONFIG_PATH).get("items", [])


def validate_items(items) -> list[dict]:
    """校验并规范化名单；不合法抛 ValueError（中文原因，直接给前端/日志看）。"""
    if not isinstance(items, list) or not items:
        raise ValueError("名单不能为空")
    out: list[dict] = []
    seen: set[str] = set()
    core = 0
    for pos, raw in enumerate(items, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"第 {pos} 条格式不对")
        code = str(raw.get("code", "")).strip()
        if not re.fullmatch(r"\d{6}", code):
            raise ValueError(f"第 {pos} 条代码不对：{code!r}（需要 6 位数字）")
        if code in seen:
            raise ValueError(f"代码重复：{code}")
        seen.add(code)
        group = str(raw.get("group") or "core").strip()
        if group not in ("core", "watch"):
            raise ValueError(f"{code} 的 group 只能是 core 或 watch，收到 {group!r}")
        index = str(raw.get("index") or "").strip()
        if not index:
            raise ValueError(f"{code} 缺少跟踪指数名称")
        index_code = str(raw.get("index_code") or INDEX_MAP.get(index) or "").strip()
        if not re.fullmatch(r"\d{6}", index_code):
            raise ValueError(
                f"{code} 的跟踪指数「{index}」没有指数代码映射：请换成已知指数，"
                "或在条目里显式提供 6 位 index_code"
            )
        name = str(raw.get("name") or code).strip()
        out.append({"code": code, "tcode": tcode_of(code), "name": name,
                    "index": index, "index_code": index_code, "group": group})
        if group == "core":
            core += 1
    if core == 0:
        raise ValueError("至少保留 1 只核心池 ETF（核心池决定总览合计与复盘结论）")
    if core > 40:
        raise ValueError("核心池最多 40 只，太多会稀释异动信号")
    return out


def load_watchlist_items() -> list[dict]:
    """给采集器用：规范化后的名单 + 从历史池关联 huijin_yi（没有则为 None）。"""
    items = validate_items(read_config_items())
    pool = load_huijin_pool()
    for it in items:
        hit = pool.get(it["code"])
        it["huijin_yi"] = hit.get("huijin_yi") if hit else None
        if it["name"] == it["code"] and hit:
            it["name"] = hit["name"]
    return items


def save_watchlist(items: list[dict]) -> list[dict]:
    """校验、补历史标注、原子写回 config/watchlist.json；返回规范化后的条目。"""
    norm = validate_items(items)
    pool = load_huijin_pool()
    for it in norm:
        hit = pool.get(it["code"])
        it["huijin_yi"] = hit.get("huijin_yi") if hit else None
    _atomic_write(CONFIG_PATH, {
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "items": [{k: it[k] for k in ("code", "name", "index", "index_code", "group")} for it in norm],
    })
    return norm
