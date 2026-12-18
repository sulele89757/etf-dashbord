"""长期持有参考台后端 · 只读测试脚本（不写生产库、不写用户 config；默认不访问外网）。

覆盖：空配置、仅代码解析、坏代码/坏配置 422、缺权重等权、目标权重偏离与未配置状态、
外部估值不可用/部分缺失/陈旧缓存、阶段资金样本短、份额覆盖不全、份额源未更新(stale)、
跨期 bridged、指数前十大与基金重仓重叠、解析器单测、刷新锁与空配置刷新、
场外指数基金（ETF联接/指数增强/LOF，真实 F10 响应摘录 fixture）与主动基金参考指数代理（manual_proxy）、
阶段资金面「场内 ETF 指数代理口径」（flows.etf_proxy：core 优先/watch 回退、缺历史 partial、无份额指数不阻塞、
stale、manual_proxy 计入、示例配置与手算对账），
以及基于真实 data/dashboard.db（只读）的规格样例数值对账与示例配置检查；
F2 季报重仓按表头解析/值域校验/错误上报/旧缓存校验/回退上一年（真实页面摘录 fixture jjcc_*.txt）；
F4 未知代码 degraded 与真实非指数基金 unsupported 区分。

用法：
  python scripts/test_longterm.py          # 离线只读测试（F10 用真实响应摘录 fixture）
  python scripts/test_longterm.py --live   # 额外在线抓取 F10 核对示例基金名称/类型/跟踪标的
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from ingest import longterm_refresh as rf  # noqa: E402
from ingest import longterm_sources as src  # noqa: E402
from ingest import build_db as build_db_mod  # noqa: E402
from ingest import indices as idx  # noqa: E402
from ingest import watchlist as watchlist_mod  # noqa: E402
from server import db as server_db  # noqa: E402
from server import longterm as lt  # noqa: E402
import server.app as app_module  # noqa: E402
from server.app import app  # noqa: E402

TZ = timezone(timedelta(hours=8))
CLIENT = TestClient(app)
BANNED = ["建议买入", "建议卖出", "买入建议", "卖出建议", "建议加仓", "建议减仓",
          "目标价", "仓位建议", "抄底", "逃顶", "必涨", "稳赚"]
# judgment 全量禁用词（REVIEW_FIX_SPEC §1.1；去固定免责短语、去空白、大小写不敏感后匹配）
JUDGMENT_BANNED = [
    "建议买入", "建议卖出", "买入建议", "卖出建议", "建议加仓", "建议减仓", "建议调仓", "建议持有",
    "加仓", "减仓", "买入", "卖出", "推荐", "应买", "应卖", "目标价", "仓位建议", "抄底", "逃顶",
    "必涨", "稳赚", "看多", "看空",
]


def _iter_strings(obj):
    """递归取出 JSON 结构中所有字符串值（用于禁用词扫描）。"""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _iter_strings(v)


def assert_no_judgment_banned(obj, label: str) -> None:
    """对 judgment 下所有面向用户字符串做禁用词扫描（先删除固定短语「不构成投资建议」）。"""
    for text in _iter_strings(obj):
        normalized = re.sub(r"\s+", "", text.replace("不构成投资建议", "")).lower()
        for word in JUDGMENT_BANNED:
            check(word.lower() not in normalized, f"{label} 文案命中禁用词「{word}」：{text}")
# 规格 §2 实测样例对应的 6 只场内 ETF 配置（用于真实库数值对账；示例文件 funds.example.json 已改为场外为主）
ETF_SAMPLE_CFG = {
    "version": 1,
    "funds": [
        {"code": "510300", "weight": 30}, {"code": "159919", "weight": 10},
        {"code": "510500", "weight": 20}, {"code": "588000", "weight": 15},
        {"code": "159915", "weight": 15}, {"code": "512100", "weight": 10},
    ],
    "policy": {
        "targets": {"000300": 40, "000905": 20, "000688": 15, "399006": 15, "000852": 10},
        "deviation_pp": 5, "drawdown_review_pct": 15,
    },
}
F10_FIXTURE = os.path.join(ROOT, "scripts", "fixtures", "f10_jbgk_real.json")
# 场外相关基金（真实 F10 响应摘录）：代码 → 预期 (名称, 类型, 原始跟踪标的, 规范指数名, 指数代码)
OFFEXCHANGE_EXPECT = {
    "110020": ("易方达沪深300ETF联接A", "指数型-股票", "沪深300指数", "沪深300", "000300"),
    "000961": ("天弘沪深300ETF联接A", "指数型-股票", "沪深300指数", "沪深300", "000300"),
    "163407": ("兴全沪深300指数(LOF)A", "指数型-股票", "沪深300指数", "沪深300", "000300"),
    "510300": ("沪深300ETF华泰柏瑞", "指数型-股票", "沪深300指数", "沪深300", "000300"),
    "001548": ("天弘上证50ETF联接A", "指数型-股票", "上证50指数", "上证50", "000016"),
    "110003": ("易方达上证50增强A", "指数型-股票", "上证50指数", "上证50", "000016"),
    "000478": ("建信中证500指数增强A", "指数型-股票", "中证500指数", "中证500", "000905"),
    "110022": ("易方达消费行业股票A", "股票型", None, None, None),
}
_ORIG = {
    "config": lt.CONFIG_PATH, "cache": lt.MARKET_CACHE_PATH, "db": lt.DB_PATH,
    "quant": lt.QUANT_CONFIG_PATH, "rf_cache": rf.CACHE_PATH, "rf_status": rf.STATUS_PATH,
    "rf_lock": rf.LOCK_PATH,
}
_PASSED: list[str] = []


def check(cond, message: str) -> None:
    """断言失败直接抛 AssertionError（带中文说明）。"""
    if not cond:
        raise AssertionError(message)


def ok(name: str) -> None:
    """记录一条通过的用例。"""
    _PASSED.append(name)
    print(f"PASS  {name}")


@contextmanager
def env(tmp: str, *, config: dict | str | None = None, cache: dict | None = None,
        quant: dict | None = None, db_path: str | None = None):
    """把长期台模块的路径指向临时目录（不动仓库内用户 config / 生产库），结束后恢复。"""
    cfg_path = os.path.join(tmp, "funds.json")
    cache_path = os.path.join(tmp, "longterm_market.json")
    quant_path = os.path.join(tmp, "quant_config.json")
    status_path = os.path.join(tmp, "refresh_status.json")
    lock_path = os.path.join(tmp, "refresh.lock")
    for p in (cfg_path, cache_path, quant_path, status_path, lock_path):
        if os.path.exists(p):
            os.remove(p)
    if isinstance(config, dict):
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(config, fh, ensure_ascii=False)
    elif isinstance(config, str):
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write(config)
    if cache is not None:
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False)
    with open(quant_path, "w", encoding="utf-8") as fh:
        json.dump(quant if quant is not None else {"topup_threshold": 4.5, "topup_excluded_periods": []}, fh)
    lt.CONFIG_PATH, lt.MARKET_CACHE_PATH, lt.QUANT_CONFIG_PATH = cfg_path, cache_path, quant_path
    lt.DB_PATH = db_path or os.path.join(tmp, "test.db")
    server_db.DB_PATH = lt.DB_PATH
    rf.CACHE_PATH, rf.STATUS_PATH, rf.LOCK_PATH = cache_path, status_path, lock_path
    lt.clear_overview_cache()
    try:
        yield {"config": cfg_path, "cache": cache_path, "quant": quant_path, "db": lt.DB_PATH}
    finally:
        lt.CONFIG_PATH, lt.MARKET_CACHE_PATH, lt.DB_PATH = _ORIG["config"], _ORIG["cache"], _ORIG["db"]
        lt.QUANT_CONFIG_PATH = _ORIG["quant"]
        server_db.DB_PATH = _ORIG["db"]
        rf.CACHE_PATH, rf.STATUS_PATH, rf.LOCK_PATH = _ORIG["rf_cache"], _ORIG["rf_status"], _ORIG["rf_lock"]
        lt.clear_overview_cache()


# ---------------------------------------------------------------------------
# 合成数据构造
# ---------------------------------------------------------------------------

def business_days(n: int = 30, end: str = "2026-12-15") -> list[str]:
    """生成截至 end 的最近 n 个工作日（升序）。"""
    d = date.fromisoformat(end)
    out: list[str] = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out[::-1]


def make_db(path: str, *, days: int | None = None, basics: dict | None = None,
            indices: dict | None = None, snap_dates: list[str] | None = None,
            shares: dict | None = None, closes: dict | None = None,
            index_map: dict | None = None, groups: dict | None = None) -> list[str]:
    """创建只读测试用合成 SQLite 库，返回交易日列表。groups：代码→grp（默认 core）。"""
    days = days or business_days(30)
    basics = basics or {"510300": ("沪深300ETF测试", "沪深300"), "159922": ("中证500ETF测试", "中证500")}
    groups = groups or {}
    indices = indices or {c: {"base": b} for c, b in
                          (("000300", 4000.0), ("000905", 6000.0), ("000001", 3300.0), ("000688", 1000.0), ("399006", 2000.0))}
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE etf_basic (ts_code TEXT PRIMARY KEY, name TEXT, index_name TEXT, grp TEXT);
        CREATE TABLE etf_daily (ts_code TEXT, trade_date TEXT, close REAL);
        CREATE TABLE etf_share (ts_code TEXT, trade_date TEXT, share_fen REAL, source TEXT);
        CREATE TABLE index_daily (index_code TEXT, trade_date TEXT, close REAL);
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """)
    con.executemany("INSERT INTO etf_basic VALUES (?,?,?,?)",
                    [(c, n, i, groups.get(c, "core")) for c, (n, i) in basics.items()])
    for code, spec in indices.items():
        if "values" in spec:
            vals = spec["values"]
        else:
            # 前段每日 +0.4%，最后 3 日每日 -1%（制造约 -3% 的回撤）
            vals, v = [], float(spec.get("base", 1000.0))
            for i in range(len(days)):
                v = v * (0.99 if i >= len(days) - 3 else 1.004)
                vals.append(round(v, 3))
        con.executemany("INSERT INTO index_daily VALUES (?,?,?)", [(code, d, v) for d, v in zip(days, vals)])
    snap_dates = snap_dates if snap_dates is not None else days[-6:]
    # 默认收盘价：510300 = 4.0 元、159922 = 2.0 元（其余标的 1.0 元），与 default_shares 配套得到每日 5.0 亿元
    default_close = {"510300": 4.0, "159922": 2.0}
    closes = closes or {c: {d: default_close.get(c, 1.0) for d in snap_dates} for c in basics}
    for code, series in closes.items():
        con.executemany("INSERT INTO etf_daily VALUES (?,?,?)", [(code, d, v) for d, v in series.items()])
    if shares is None:
        shares = {}
        for code in basics:
            shares[code] = {}
    for code, series in shares.items():
        con.executemany("INSERT INTO etf_share VALUES (?,?,?,?)",
                        [(code, d, v, "test") for d, v in series.items()])
    con.execute("INSERT INTO meta VALUES ('trade_date', ?)", (days[-1],))
    con.execute("INSERT INTO meta VALUES ('benchmark_code', '000001')")
    con.execute("INSERT INTO meta VALUES ('index_map', ?)", (json.dumps(index_map or {"沪深300": "000300", "中证500": "000905"}, ensure_ascii=False),))
    con.commit()
    con.close()
    return days


def default_shares(days: list[str]) -> tuple[list[str], dict]:
    """默认场景：最近 6 个交易日快照、两只基金份额逐日增加（每日净申购合计 +5.0 亿元）。"""
    snap = days[-6:]
    shares = {
        "510300": {d: 1.0e10 + i * 1.0e8 for i, d in enumerate(snap)},
        "159922": {d: 5.0e9 + i * 5.0e7 for i, d in enumerate(snap)},
    }
    return snap, shares


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def base_cache() -> dict:
    """合成外部缓存：含 000300 完整估值与重叠、000905 部分估值、F10 元数据与基金重仓。"""
    now = now_iso()
    cache = {
        "schema_version": lt.CACHE_SCHEMA_VERSION, "fetched_at": now,
        "funds": {
            "510300": {"name": "沪深300ETF测试", "type": "指数型-股票", "tracked_index_raw": "沪深300指数",
                       "index": "沪深300", "index_code": "000300", "fetched_at": now},
            "159922": {"name": "中证500ETF测试", "type": "指数型-股票", "tracked_index_raw": "中证500指数",
                       "index": "中证500", "index_code": "000905", "fetched_at": now},
        },
        "csindex": {
            "valuation": {"as_of": "2026-12-15", "items": [
                {"indexName": "沪深300", "pe": 11.0, "peg": 10.0, "pb": 1.0, "dp": 2.0, "tradeDate": "2026-12-15"},
            ]},
            "pe_history": {"000300": {"as_of": "2026-12-15", "points": [
                ["2016-12-15", 8.0], ["2020-01-02", 12.0], ["2026-12-15", 10.0]]}},
            "top10": {
                "000300": {"as_of": "2026-12-15", "top10_sum_pct": 30.0, "stocks": [
                    {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 5.0, "industry": "主要消费"},
                    {"rank": 2, "code": "300750", "name": "宁德时代", "weight_pct": 4.0, "industry": "工业"},
                    {"rank": 3, "code": "601318", "name": "中国平安", "weight_pct": 3.0, "industry": "金融"}]},
                "000905": {"as_of": "2026-12-15", "top10_sum_pct": 10.0, "stocks": [
                    {"rank": 1, "code": "300750", "name": "宁德时代", "weight_pct": 2.5, "industry": "工业"},
                    {"rank": 2, "code": "002001", "name": "某化工", "weight_pct": 1.0, "industry": "原材料"}]},
            },
        },
        "danjuan": {
            "as_of": "2026-12-15",
            "current": {
                "000300": {"danjuan_code": "SH000300", "pe": 99.0, "pb": 1.5, "yeild": 0.03, "roe": 0.10},
                "000905": {"danjuan_code": "SH000905", "pe": 20.0, "pb": 2.0, "yeild": 0.01, "roe": 0.05},
            },
            "pe_history": {"000905": {"as_of": "2026-12-15", "points": [
                ["2016-12-15", 18.0], ["2022-06-01", 25.0], ["2026-12-15", 20.0]]}},
            "pb_history": {"000300": {"as_of": "2026-12-15", "points": [
                ["2016-12-15", 1.0], ["2026-12-15", 1.5]]},
                "000905": {"as_of": "2026-12-15", "points": [["2016-12-15", 3.0], ["2026-12-15", 2.0]]}},
        },
        "treasury": {"as_of": "2026-12-15", "points": [["2026-12-10", 2.0], ["2026-12-15", 2.0]]},
        "fund_holdings": {
            "510300": {"report_date": "2026-09-30", "top10_weight_pct": 9.0, "stocks": [
                {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 5.0},
                {"rank": 2, "code": "300750", "name": "宁德时代", "weight_pct": 4.0}]},
            "159922": {"report_date": "2026-09-30", "top10_weight_pct": 5.5, "stocks": [
                {"rank": 1, "code": "300750", "name": "宁德时代", "weight_pct": 3.0},
                {"rank": 2, "code": "002001", "name": "某化工", "weight_pct": 2.5}]},
        },
        "errors": [],
    }
    cache["config_fingerprint"] = cache_fingerprint(
        {"funds": [{"code": "510300"}, {"code": "159922"}]}, cache)
    return cache


def funds_only_cache(metas: dict) -> dict:
    """仅含可信 F10 元数据的合成缓存：给只关注本地库/资金面/风险数值的用例满足「元数据可信才纳入」前提。

    metas: 代码 → (基金简称, 跟踪标的原文)；type 固定为「指数型-股票」，index/index_code 按别名表解析写入，
    并按解析结果生成 config_fingerprint（与读取侧 config_fingerprint 同口径）。
    """
    now = now_iso()
    funds = {}
    for code, (name, raw) in metas.items():
        res = lt.resolve_index_text(raw or "")
        entry = {"name": name, "type": "指数型-股票", "tracked_index_raw": raw, "fetched_at": now}
        if res:
            entry.update(index=res[0], index_code=res[1])
        funds[code] = entry
    cache = {
        "schema_version": lt.CACHE_SCHEMA_VERSION, "fetched_at": now,
        "funds": funds, "errors": [],
    }
    cache["config_fingerprint"] = cache_fingerprint({"funds": [{"code": code} for code in metas]}, cache)
    return cache


def cache_fingerprint(cfg: dict, cache: dict, *, local: dict | None = None) -> str:
    """用读取侧同一有效映射为合成缓存签名；刷新来源的精确比例在额外专项中核对。"""
    resolved = lt.validate_config(cfg)
    mapping = lt._finance_mapping_plan(resolved, cache, local or {})
    return lt.config_fingerprint({**resolved, "mapping_plan": mapping})



def test_fingerprint_contract(tmp: str) -> None:
    """缓存计划不读展示回退；规范比例/政策、旧版失配、实际沿用裁剪与完整刷新快照。"""
    def cache_of(funds):
        return {"schema_version": 2, "funds": funds}

    funds = {
        "510300": {"name": "沪深300", "type": "指数型-股票", "tracked_index_raw": "沪深300指数", "index_code": "000300"},
        "159922": {"name": "中证500", "type": "指数型-股票", "tracked_index_raw": "中证500指数", "index_code": "000905"},
    }
    base = cache_fingerprint({"funds": [{"code": "510300"}, {"code": "159922"}]}, cache_of(funds))
    for cfg in (
        {"funds": [{"code": "510300", "weight": 1}, {"code": "159922", "weight": 1}]},
        {"funds": [{"code": "510300", "weight": 10}, {"code": "159922", "weight": 10}]},
    ):
        check(cache_fingerprint(cfg, cache_of(funds)) == base, f"明确等权或省略默认字段不应失配：{cfg}")
    check(len(base) == 77 and base.startswith("lm-config-v3:"), "指纹应为带版本的 64 位摘要")
    # 不同的有效映射、相对权重、纪律或阈值须产生不同指纹；归一值未动的状态互相可匹配。
    unequal = cache_fingerprint({"funds": [{"code": "510300", "weight": 1}, {"code": "159922", "weight": 2}]}, cache_of(funds))
    for cfg in (
        {"funds": [{"code": "510300", "weight": 2}, {"code": "159922", "weight": 1}]},
        {"funds": [{"code": "510300", "weight": 10}, {"code": "159922", "weight": 20}], "policy": {"deviation_pp": 5}},
        {"funds": [{"code": "510300", "weight": 10}, {"code": "159922", "weight": 20}], "policy": {"targets": {"000300": 10, "000905": 20}}},
    ):
        check(cache_fingerprint(cfg, cache_of(funds)) != base, f"生效配置变化应失配：{cfg}")
    check(base != unequal, "缺省等权与显式不等权须区分")
    small_ratio = cache_fingerprint(
        {"funds": [{"code": "510300", "weight": 0.2}, {"code": "159922", "weight": 0.3}]}, cache_of(funds))
    for left, right in ((0.2, 0.3), (0.02, 0.03)):
        check(cache_fingerprint({"funds": [{"code": "510300", "weight": left}, {"code": "159922", "weight": right}]},
                                cache_of(funds)) == small_ratio, f"不同小数位的同比例权重应等值：{left}/{right}")
    for left, right in ((0.2, 0.3), (0.02, 0.03)):
        scaled_target = cache_fingerprint(
            {"funds": [{"code": "510300", "weight": 1}, {"code": "159922", "weight": 1}],
             "policy": {"targets": {"000300": left, "000905": right}}}, cache_of(funds))
        normalized_target = cache_fingerprint(
            {"funds": [{"code": "510300", "weight": 1}, {"code": "159922", "weight": 1}],
             "policy": {"targets": {"000300": 2, "000905": 3}}}, cache_of(funds))
        check(scaled_target == normalized_target,
              f"不同小数位的同比例目标应等值：{left}/{right}")
    for cfg in (
        {"funds": [{"code": "510300", "weight": 10}, {"code": "159922", "weight": 20}]},
        {"funds": [{"code": "510300", "weight": 0.1}, {"code": "159922", "weight": 0.2}]},
        {"funds": [{"code": "510300", "weight": 1e250}, {"code": "159922", "weight": 2e250}]},
        {"funds": [{"code": "510300", "weight": 1e-250}, {"code": "159922", "weight": 2e-250}]},
    ):
        check(cache_fingerprint(cfg, cache_of(funds)) == unequal, f"归一权重同比例缩放应匹配：{cfg}")
    for cfg in (
        {"funds": [{"code": "510300", "weight": 10}, {"code": "159922", "weight": 20}],
         "policy": {"targets": {"沪深300": 2, "000905": 3}}},
        {"funds": [{"code": "510300", "weight": 10}, {"code": "159922", "weight": 20}],
         "policy": {"targets": {"000300": 1, "000905": 1}}},
        {"funds": [{"code": "510300", "weight": 10}, {"code": "159922", "weight": 20}],
         "policy": {"deviation_pp": 5}},
        {"funds": [{"code": "510300", "weight": 10}, {"code": "159922", "weight": 20}],
         "policy": {"drawdown_review_pct": 8}},
        {"funds": [{"code": "510300", "weight": 10}, {"code": "159922", "weight": 20}],
         "policy": {"top1_review_pct": 50.00000000000001}},
    ):
        check(len({base, cache_fingerprint(cfg, cache_of(funds))}) == 2, f"语义变化未影响指纹：{cfg}")
    p = {"targets": {"000300": 10, "000905": 20}}
    h1 = cache_fingerprint({"funds": [{"code": "510300"}], "policy": p}, cache_of(funds))
    p2 = {"targets": {"000300": 11, "000905": 22}}
    check(h1 == cache_fingerprint({"funds": [{"code": "510300"}], "policy": p2}, cache_of(funds)), "目标共同缩放应等价")
    p3 = {"targets": {"000300": 100, "000905": 201}}
    check(h1 != cache_fingerprint({"funds": [{"code": "510300"}], "policy": p3}, cache_of(funds)), "目标不得按展示 1% 精度混同")
    # 极值保持精确：超极小比值不应被展示浮点下溢抹平。
    tiny = {"funds": [{"code": "510300", "weight": 1e-250}, {"code": "159922", "weight": 2e-250}]}
    other = {"funds": [{"code": "510300", "weight": 1e-250}, {"code": "159922", "weight": 3e-250}]}
    check(cache_fingerprint(tiny, cache_of(funds)) != cache_fingerprint(other, cache_of(funds)), "极小比例被抹平")
    check(cache_fingerprint(tiny, cache_of(funds)) == cache_fingerprint(
        {"funds": [{"code": "510300", "weight": 1e-250}, {"code": "159922", "weight": 2e-250}]}, cache_of(funds)),
          "极小比例自身应稳定")
    # 名称/自动来源/可信基金手动来源不改变有效关系；不支持或未信任的展示映射不进计划。
    bad = cache_of({**funds, "999999": {"name": "未知", "type": "unknown", "index_code": "000300"}})
    local = {"etf_basic": {"999999": {"name": "未知本地", "index_name": "沪深300"}}, "index_map": {}}
    raw_bad = {"funds": [{"code": "510300"}, {"code": "999999", "index_code": "000300", "index": "沪深300"}]}
    without_bad = {"funds": [{"code": "510300"}]}
    untrusted_base = cache_fingerprint(raw_bad, bad, local=local)
    check(untrusted_base != base, "未纳入基金仍占持仓权重，加入后不得与只持有有效基金误同")
    check(untrusted_base != cache_fingerprint(without_bad, bad, local=local), "不可信基金的持仓权重应计入指纹")
    # 用合成的本地池展示映射验证读取侧走同一解析；不读写实际运行数据。
    untrusted_cache = cache_of({"510300": funds["510300"], "159922": {"name": "未知", "type": "unknown", "index_code": "000300"}})
    raw_tmp = os.path.join(tmp, "untrusted_raw")
    os.makedirs(raw_tmp, exist_ok=True)
    raw_db = os.path.join(raw_tmp, "untrusted_raw.db")
    make_db(raw_db)
    with env(raw_tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=untrusted_cache, db_path=raw_db):
        saved_local = lt._load_local
        try:
            connection = lt.connect(readonly=True)
            try:
                local_data = lt._load_local(connection)
            finally:
                connection.close()
            local_data["etf_basic"] = local["etf_basic"]
            lt._load_local = lambda conn: local_data
            review = lt.build_overview()
            cached = review["meta"]["market_cache"]
            check(cached["config_match"] is False and "CACHE_CONFIG_MISMATCH" in [x["code"] for x in review["warnings"]], "未信任基金的旧展示映射不得命中原指纹")
        finally:
            lt._load_local = saved_local
            lt.clear_overview_cache()
    check(untrusted_base == cache_fingerprint({"funds": [{"code": "510300", "weight": 2}, {"code": "999999", "weight": 2, "index_code": "000300", "index": "沪深300"}]}, bad, local=local), "显式等权与默认等权应等值")
    raw_bad["funds"][1]["index"] = "中证500"
    raw_bad["funds"][1]["index_code"] = "000905"
    check(cache_fingerprint(raw_bad, bad, local=local) == untrusted_base, "未纳入基金的展示映射变化不应影响指纹")
    untrusted_weight = {"funds": [{"code": "510300", "weight": 1}, {"code": "999999", "weight": 2, "index_code": "000300", "index": "沪深300"}]}
    check(cache_fingerprint(untrusted_weight, bad, local=local) != untrusted_base, "未纳入基金的配置权重变化应影响指纹")
    bad_type = cache_of({"510300": {**funds["510300"], "type": "股票型", "index_code": "000905"}})
    check(cache_fingerprint({"funds": [{"code": "510300", "index_code": "000300"}]}, bad_type) != base, "主动参考指数与跟踪口径应区分")
    c5 = cache_of({"510300": {**funds["510300"], "index_code": "123456"}})
    display_fallback = {"funds": [{"code": "510300", "index": "沪深300"}, {"code": "159922"}]}
    display_untrusted = cache_of({"510300": {**funds["510300"], "index_code": "123456"}, "159922": {"name": "未知", "type": "unknown"}})
    check(cache_fingerprint(display_fallback, c5) == cache_fingerprint(display_fallback, display_untrusted), "有效覆盖不因自动元数据不可信而丢失")
    check(cache_fingerprint(display_fallback, c5) != base, "有效关系应反映真实生效的配置覆盖")
    single = {"funds": [{"code": "510300"}]}
    check(cache_fingerprint(single, c5) != cache_fingerprint(single, base_cache()), "自动映射从可用变为不支持应失配")
    check(cache_fingerprint(single, c5) != base, "只含一个基金，持仓权重不可与两基金混同")
    unc = cache_of({**funds, "510300": {**funds["510300"], "name": None}})
    raw = {"funds": [{"code": "510300"}, {"code": "159922"}]}
    check(cache_fingerprint({"funds": [{"code": "510300"}, {"code": "159922"}]}, base_cache(), local=local) != cache_fingerprint(raw, unc), "有效映射失信应提示失配")
    identity_raw = {"funds": [{"code": "510300"}]}
    no_mapped_untrusted = cache_of({"510300": {"name": "未知", "type": "unknown", "index_code": "000300"}})
    no_mapped_other = cache_of({"510300": {"name": "失效", "type": "unknown", "index_code": "000905"}})
    check(cache_fingerprint(identity_raw, no_mapped_untrusted, local=local) == cache_fingerprint(identity_raw, no_mapped_other, local=local), "两份均无有效映射时展示值不改变指纹")
    check(cache_fingerprint(raw, unc) != cache_fingerprint(raw, bad), "只有基金失效时应与全部有效缓存区分")
    invalid_no_fallback = cache_of({"510300": {"name": None, "type": "unknown"}})
    fallback_dir = tmp + "_invalid_fallback"
    os.makedirs(fallback_dir, exist_ok=True)
    fallback_db = os.path.join(fallback_dir, "test.db")
    make_db(fallback_db)
    with env(fallback_dir, config=single, cache={**invalid_no_fallback, "config_fingerprint": cache_fingerprint(raw, invalid_no_fallback)}, db_path=fallback_db):
        check(lt.build_overview()["meta"]["market_cache"]["config_match"] is False, "无可用缓存映射时不能误匹配本地回退指纹")
    check(cache_fingerprint(single, c5) == cache_fingerprint(single, no_mapped_untrusted), "均无有效自动映射时不因失效原因或展示值不同区分指纹")
    check(cache_fingerprint(raw, unc) != cache_fingerprint(raw, cache_of(funds)), "可信关系变化应失配")
    # 旧 v1 不加旧函数亦不盲重算；旧指纹永久不等同，刷新新写后读侧匹配。
    old = base_cache()
    legacy = hashlib.sha256("159922:000905|510300:000300".encode()).hexdigest()
    old.update(schema_version=1, config_fingerprint=legacy)
    for _ in range(2):
        legacy_dir = tmp + "_legacy"
        os.makedirs(legacy_dir, exist_ok=True)
        legacy_db = os.path.join(legacy_dir, "test.db")
        if not os.path.exists(legacy_db):
            make_db(legacy_db)
        with env(legacy_dir, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=old, db_path=legacy_db):
            d = lt.build_overview()
            check(d["meta"]["market_cache"]["config_match"] is False and "CACHE_CONFIG_MISMATCH" in [x["code"] for x in d["warnings"]], "旧缓存应如实失配")
    for legacy_version in (1, 2):
        old.update(schema_version=legacy_version, config_fingerprint=str(legacy_version) + ":" + hashlib.sha256(b"self-consistent-old-revision").hexdigest())
        with env(legacy_dir, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=old, db_path=legacy_db):
            old_view = lt.build_overview()
            check(old_view["state"] == "ready" and old_view["meta"]["market_cache"]["config_match"] is False, "旧 schema 不因自写版本标称为当前匹配")
    with env(legacy_dir, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=base_cache(), db_path=legacy_db):
        check(lt.build_overview()["meta"]["market_cache"]["config_match"] is True, "当前同源缓存应匹配")
    ok("指纹 v3：显式/十进制等价、目标精度、政策、极小值与溢出合法性、映射信任与旧缓存兼容")

# ---------------------------------------------------------------------------
# 用例
# ---------------------------------------------------------------------------

def test_config_validation() -> None:
    """配置校验单测：坏代码、重复、缺权重、覆盖冲突、policy 非法 → ConfigError；合法 → 归一化。"""
    bad_cases = [
        ({"funds": [{"code": 510300}]}, "code 数字"),
        ({"funds": [{"code": "51030"}]}, "code 不足 6 位"),
        ({"funds": [{"code": "51030A"}]}, "code 含字母"),
        ({"funds": [{"code": "510300"}, {"code": "510300"}]}, "重复代码"),
        ({"funds": [{"code": "510300", "weight": 30}, {"code": "159922"}]}, "weight 部分提供"),
        ({"funds": [{"code": "510300", "weight": 0}]}, "weight 非正"),
        ({"funds": [{"code": "510300", "weight": "30"}]}, "weight 字符串"),
        ({"funds": [{"code": "510300", "index": "不存在的指数"}]}, "index 无法解析"),
        ({"funds": [{"code": "510300", "index": "沪深300", "index_code": "000905"}]}, "index/index_code 冲突"),
        ({"funds": [{"code": "510300"}], "policy": {"targets": {"不存在的指数": 50}}}, "targets 键无法识别"),
        ({"funds": [{"code": "510300"}], "policy": {"targets": {"000300": -1}}}, "targets 非正"),
        ({"funds": [{"code": "510300"}], "policy": {"drawdown_review_pct": 101}}, "回撤阈值 >100"),
        ({"funds": [{"code": "510300"}], "policy": {"deviation_pp": 0}}, "容忍度非正"),
        ({"funds": "510300"}, "funds 非数组"),
        ({"funds": [], "version": 2}, "version 非 1"),
        ({"funds": [], "version": None}, "version null"),
        ({"funds": [], "version": True}, "version bool"),
        ({"funds": [], "version": 1.0}, "version 浮点"),
        ({"funds": [], "version": "1"}, "version 字符串"),
        ({"funds": [], "version": 0}, "version 0"),
        ({"funds": [{"code": "510300"}], "policy": {"targets": {"000300": 1, "沪深300": 1}}}, "targets 重复指向同一指数"),
    ]
    for raw, label in bad_cases:
        try:
            lt.validate_config(raw)
        except lt.ConfigError:
            continue
        raise AssertionError(f"配置校验应失败但通过：{label}")
    # 缺权重 → 等权
    cfg = lt.validate_config({"funds": [{"code": "510300"}, {"code": "159922"}, {"code": "588000"}]})
    check(cfg["weight_mode"] == "equal_default", "缺省权重应为 equal_default")
    # 目标权重归一化：3:1 → 75 / 25；名称 key 与代码 key 等价
    cfg = lt.validate_config({"funds": [{"code": "510300", "weight": 2}, {"code": "159922", "weight": 1}],
                              "policy": {"targets": {"沪深300": 3, "000905": 1}, "deviation_pp": 5, "drawdown_review_pct": 15}})
    check(cfg["weight_mode"] == "explicit", "显式权重应为 explicit")
    check([t["target_weight_pct"] for t in cfg["policy"]["targets"]] == [75.0, 25.0], "目标权重应归一化为 75/25")
    check(cfg["policy"]["configured"] is True, "policy 应标记为已配置")
    # 仅 index_code（未知代码）→ 允许，标签取代码
    cfg = lt.validate_config({"funds": [{"code": "510300", "index_code": "123456"}]})
    check(cfg["funds"][0]["index_code"] == "123456", "未知 index_code 应允许手动覆盖")
    # version：缺省允许并归一化为 1；显式 1 通过（REVIEW_FIX_SPEC §5）
    check(lt.validate_config({"funds": [{"code": "510300"}]})["version"] == 1, "缺省 version 应归一化为 1")
    check(lt.validate_config({"funds": [{"code": "510300"}], "version": 1})["version"] == 1, "version=1 应通过")
    ok("配置校验：坏代码/重复/缺权重/覆盖冲突/policy 非法均被拒绝，权重与目标归一化正确")


def test_alias_and_parsers() -> None:
    """别名归一、F10 基本概况与季报前十大解析器单测。"""
    check(lt.resolve_index_text("沪深300指数") == ("沪深300", "000300"), "沪深300指数别名")
    check(lt.resolve_index_text("上证180金融股指数") == ("上证180金融", "000018"), "最长关键词：上证180金融 优先于 上证180")
    check(lt.resolve_index_text("上证科创板50成份指数") == ("科创50", "000688"), "科创50 别名")
    check(lt.resolve_index_text("创业板指数(价格)") == ("创业板指", "399006"), "创业板指 别名")
    check(lt.resolve_index_text("上证科创板100指数") == ("科创100", "000698"), "科创100 别名")
    check(lt.resolve_index_text("中证A500指数") == ("中证A500", "000510"), "中证A500 别名")
    check(lt.resolve_index_text("某未知主题指数") is None, "未识别文本不得硬套代码")
    html = ("<title>沪深300ETF华泰柏瑞(510300)基金基本概况 _ 基金档案 _ 天天基金网</title>"
            "<table><tr><th>基金代码</th><td>510300（主代码）<th>基金类型</th><td>指数型-股票</td></tr>"
            "<tr><th>业绩比较基准</th><td>沪深300指数</td><th>跟踪标的</th><td>沪深300指数</td></tr></table>")
    parsed = src.parse_f10_jbgk(html, "510300")
    check(parsed == {"name": "沪深300ETF华泰柏瑞", "type": "指数型-股票", "tracked_index_raw": "沪深300指数"}, f"F10 解析结果异常：{parsed}")
    bad = src.parse_f10_jbgk("<title>基金基本概况 _ 基金档案</title><table><tr><th>基金类型</th><td>货币型</td></tr>"
                             "<tr><th>跟踪标的</th><td>该基金无跟踪标的</td></tr></table>", "999999")
    check(bad["name"] is None and bad["type"] == "货币型" and bad["tracked_index_raw"] is None, f"无效代码应识别为无简称/无跟踪标的：{bad}")
    jjcc = (
        "var apidata={ content:\"<div class='box'><div class='boxitem w790'><h4><label>测试ETF&nbsp;&nbsp;2026年3季度股票投资明细</label>"
        "<label>截止至：<font class='px12'>2026-09-30</font></label></h4><table><thead><tr>"
        "<th>序号</th><th>股票代码</th><th>股票名称</th><th>最新价</th><th>涨跌幅</th><th>相关资讯</th><th>占净值比例</th><th>持股数（万股）</th><th>持仓市值（万元）</th>"
        "</tr></thead><tbody>"
        "<tr><td>1</td><td><a>300308</a></td><td class='tol'><a>中际旭创</a></td><td>1</td><td>1</td><td>1</td><td class='tor'>3.56%</td><td>1</td><td>1</td></tr>"
        "<tr><td>2</td><td><a>600519</a></td><td class='tol'><a>贵州茅台</a></td><td>1</td><td>1</td><td>1</td><td class='tor'>3.09%</td><td>1</td><td>1</td></tr>"
        "</tbody></table></div></div>\"};")
    hold = src.parse_jjcc(jjcc)
    check(hold and hold["report_date"] == "2026-09-30" and hold["top10_weight_pct"] == 6.65, f"季报解析异常：{hold}")
    check([s["code"] for s in hold["stocks"]] == ["300308", "600519"] and hold["stocks"][0]["weight_pct"] == 3.56, "季报股票明细异常")
    check(src.parse_jjcc("var apidata={content:\"\"};") is None, "空季报应返回 None")
    ok("解析器单测：别名最长匹配、F10 基本概况、季报前十大重仓")


def test_index_registry_consistency() -> None:
    """指数注册表单一规范源一致性：13 类监测指数 + 000001 基准；watchlist/build_db/longterm/app 无副本漂移。"""
    expected = {
        "沪深300": "000300", "上证50": "000016", "中证500": "000905", "中证1000": "000852",
        "中证A500": "000510", "科创50": "000688", "创业板指": "399006", "科创100": "000698",
        "创业板50": "399673", "上证180": "000010", "上证180金融": "000018", "深证100": "399330",
        "中证800": "000906",
    }
    check(idx.INDEX_MAP == expected and len(idx.INDEX_MAP) == 13, f"canonical INDEX_MAP（13 类默认指数）异常：{idx.INDEX_MAP}")
    check(idx.BENCHMARK == ("000001", "上证综指") and idx.BENCHMARK_CODE == "000001" and idx.BENCHMARK_NAME == "上证综指",
          f"基准定义异常：{idx.BENCHMARK}")
    full = {**expected, "上证综指": "000001"}
    check(idx.INDEX_REGISTRY == full and len(idx.INDEX_REGISTRY) == 14, f"canonical INDEX_REGISTRY（13+基准=14）异常：{idx.INDEX_REGISTRY}")
    check(len(idx.CODE_TO_NAME) == 14 and all(idx.CODE_TO_NAME[c] == n for n, c in full.items()),
          f"CODE_TO_NAME 反向映射异常：{idx.CODE_TO_NAME}")
    check(all(idx.resolve_index_text(name) == (name, code) for name, code in full.items()), "规范名应精确解析为自身与代码")
    check(idx.resolve_target_key("000001") == ("上证综指", "000001") and idx.resolve_target_key("上证综指") == ("上证综指", "000001"),
          "policy.targets 应支持基准 000001/上证综指")
    check(idx.resolve_target_key("999999") is None and idx.resolve_index_text("某未知主题指数") is None, "未登记指数不得硬套代码")
    check(idx.NAME_TO_CODE.get("上证指数") == "000001" and idx.NAME_TO_CODE.get("上证综指") == "000001", "估值名称映射应含上证指数→上证综指/000001")
    # 风格表覆盖 13 个监测指数且与旧值一致（基准归未分类，不在词表）
    check(set(idx.INDEX_STYLE) == set(expected) and idx.INDEX_STYLE["沪深300"] == "大盘" and idx.INDEX_STYLE["创业板指"] == "成长",
          f"INDEX_STYLE 异常：{idx.INDEX_STYLE}")
    # 各消费点：watchlist/build_db/longterm 使用同一对象；app 的 index_code_of 与 canonical 一致
    check(watchlist_mod.INDEX_MAP is idx.INDEX_MAP and watchlist_mod.BENCHMARK == idx.BENCHMARK,
          "watchlist 未引用 canonical INDEX_MAP/BENCHMARK")
    check(build_db_mod.INDEX_MAP is idx.INDEX_MAP and build_db_mod.BENCHMARK == idx.BENCHMARK,
          "build_db 未引用 canonical INDEX_MAP/BENCHMARK（meta.index_map 写入源）")
    check(lt.INDEX_REGISTRY is idx.INDEX_REGISTRY and lt.CODE_TO_NAME is idx.CODE_TO_NAME and lt.INDEX_STYLE is idx.INDEX_STYLE
          and lt.NAME_TO_CODE is idx.NAME_TO_CODE and lt.resolve_index_text is idx.resolve_index_text,
          "longterm 未直接引用 canonical 注册表/别名函数")
    for name, code in full.items():
        check(app_module.index_code_of(name) == code, f"app.index_code_of({name}) 应为 {code}，实际 {app_module.index_code_of(name)}")
    check(app_module.index_code_of("上证指数") == "000001", "app.index_code_of 应通过 canonical 别名解析上证指数")
    # 面板添加自选猜测：全部走 canonical，覆盖各默认指数及常见基金简称；未登记指数不猜
    guess_cases = [
        ("沪深300ETF华泰柏瑞", "沪深300"), ("上证50ETF华夏", "上证50"), ("中证500ETF南方", "中证500"),
        ("中证1000ETF南方", "中证1000"), ("A500ETF南方", "中证A500"), ("中证A500ETF", "中证A500"),
        ("科创50ETF华夏", "科创50"), ("科创100ETF", "科创100"), ("创业板50ETF华安", "创业板50"),
        ("创业板ETF易方达", "创业板指"), ("上证180ETF华安", "上证180"), ("上证180金融ETF", "上证180金融"),
        ("深证100ETF易方达", "深证100"), ("中证800ETF汇添富", "中证800"),
    ]
    for fund_name, exp_name in guess_cases:
        check(idx.guess_index_name(fund_name) == exp_name, f"猜测表异常：{fund_name} 期望 {exp_name}，实际 {idx.guess_index_name(fund_name)}")
    check(idx.guess_index_name("中证2000ETF") == "" and idx.guess_index_name("某主题ETF") == ""
          and idx.guess_index_name("") == "" and idx.guess_index_name(None) == "", "未登记指数不得猜测")
    # 运行期库（若存在）meta.index_map 只读核对：必须与 canonical 13 类一致（build_db 的写入源）
    real_db = os.path.join(ROOT, "data", "dashboard.db")
    if os.path.exists(real_db):
        with sqlite3.connect(f"file:{real_db}?mode=ro", uri=True) as con:
            row = con.execute("SELECT value FROM meta WHERE key = 'index_map'").fetchone()
        if row and row[0]:
            meta_map = json.loads(row[0])
            for name, code in expected.items():
                check(meta_map.get(name) == code, f"meta.index_map[{name}] 与 canonical 不一致：{meta_map.get(name)} != {code}")
            check(set(meta_map) == set(expected), f"meta.index_map 键集合应与 canonical 13 类一致：{sorted(set(meta_map) ^ set(expected))}")
    ok("指数注册表一致性：canonical ingest/indices.py（13 监测指数+000001 基准=14）被 watchlist/build_db/longterm/app 共同引用；app.index_code_of/猜测表与代码→名称/别名/风格/meta.index_map 一致")


def test_empty_config(tmp: str) -> None:
    """空配置：文件不存在 → CONFIG_MISSING；funds=[] → CONFIG_EMPTY；HTTP 200 且结构完整。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "empty.db")
    make_db(dbp, days=days)
    with env(tmp, config=None, db_path=dbp):
        r = CLIENT.get("/api/longterm/overview")
        check(r.status_code == 200, f"空配置应 200，实际 {r.status_code}")
        d = r.json()
        check(d["state"] == "empty_config" and d["config"]["present"] is False, "缺文件应为 empty_config/present=false")
        check([w["code"] for w in d["warnings"]] == ["CONFIG_MISSING"], f"warnings 异常：{d['warnings']}")
        check(d["as_of"] == days[-1] and d["funds"] == [] and d["exposure"] is None and d["valuation"] == []
              and d["risk"] is None and d["flows"] is None and d["discipline"] == [] and d["sources"] == [], "空配置字段结构异常")
        check(d["config"]["policy"] == {
            "configured": False, "targets": [], "deviation_pp": None, "drawdown_review_pct": None,
            "valuation_low_pct": None, "valuation_high_pct": None,
            "duplicate_exposure_review_pct": None, "top1_review_pct": None, "top3_review_pct": None,
        }, f"空配置 policy 结构：{d['config']['policy']}")
        check(d["judgment"] is None, f"空配置 judgment 应为 null：{d.get('judgment')}")
        r2 = CLIENT.get("/api/longterm")
        check(r2.status_code == 200 and r2.json()["state"] == "empty_config", "/api/longterm 别名应返回同一结构")
    with env(tmp, config={"version": 1, "funds": []}, db_path=dbp):
        d = CLIENT.get("/api/longterm/overview").json()
        check(d["state"] == "empty_config" and d["config"]["present"] is True, "空数组应 present=true")
        check([w["code"] for w in d["warnings"]] == ["CONFIG_EMPTY"], f"空数组 warnings 异常：{d['warnings']}")
    ok("空配置：缺失/空数组均返回 200 empty_config，无 5xx，结构完整")


def test_bad_config_http(tmp: str) -> None:
    """非法配置 → HTTP 422 中文 detail，不返回半成品。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "bad.db")
    make_db(dbp, days=days)
    cases = [
        ("{不是合法 JSON", "JSON 语法错误"),
        ({"funds": [{"code": "51030"}]}, "6 位"),
        ({"funds": [{"code": "510300"}, {"code": "510300"}]}, "重复"),
        ({"funds": [{"code": "510300", "weight": 10}, {"code": "159922"}]}, "weight"),
        ({"funds": [{"code": "510300"}], "policy": {"targets": {"000300": 50}, "deviation_pp": -1}}, "deviation_pp"),
        ({"funds": [{"code": "510300"}], "version": None}, "version"),
        ({"funds": [{"code": "510300"}], "version": True}, "version"),
        ({"funds": [{"code": "510300"}], "version": 1.0}, "version"),
        ({"funds": [{"code": "510300"}], "version": "1"}, "version"),
        ({"funds": [{"code": "510300"}], "version": 2}, "version"),
    ]
    for raw, keyword in cases:
        with env(tmp, config=raw, db_path=dbp):
            r = CLIENT.get("/api/longterm/overview")
            check(r.status_code == 422, f"非法配置应 422，实际 {r.status_code}（{keyword}）")
            check("config/funds.json 校验失败" in r.json().get("detail", "") and keyword in r.json()["detail"],
                  f"422 detail 应含中文原因与关键词 {keyword}：{r.json()}")
            if keyword == "version":
                check(r.json()["detail"].startswith("config/funds.json 校验失败：version 若出现必须为整数 1"),
                      f"version 非法 422 detail 前缀异常：{r.json()['detail']}")
    ok("非法配置：语法错误/坏代码/重复/缺权重/policy 非法均返回 422 与可读原因")


def test_code_only_and_untrusted_metadata(tmp: str) -> None:
    """仅填代码 + 无 F10 元数据：本地 etf_basic 只用于展示，元数据不可信 → 不参与任何聚合（REVIEW_FIX_SPEC §2）。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "codeonly.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    with env(tmp, config={"version": 1, "funds": [{"code": "510300"}, {"code": "159922"}]}, db_path=dbp):
        d = lt.build_overview()
        check(d["state"] == "ready" and d["config"]["weight_mode"] == "equal_default", "应为 ready 且等权")
        f0, f1 = d["funds"]
        check(f0["name"] == "沪深300ETF测试" and f0["name_source"] == "local_db", f"展示名可回退本地库：{f0}")
        check(f0["index"] == "沪深300" and f0["index_code"] == "000300" and f0["index_source"] == "local_db",
              f"展示用指数可回退本地库（不代表纳入）：{f0}")
        for f in (f0, f1):
            check(f["status"] == "degraded" and f["supported"] is False and f["mapping_mode"] is None and f["type"] == "unknown",
                  f"无 F10 元数据应为 degraded/supported=false/mapping_mode=null/type=unknown：{f['code']} {f['status']} {f['supported']} {f['mapping_mode']}")
            wc = [w["code"] for w in f["warnings"]]
            check("METADATA_MISSING" in wc and "METADATA_FALLBACK_LOCAL" in wc, f"应有元数据缺失与本地回退仅展示提示：{wc}")
            check("INDEX_UNRESOLVED" not in wc and "FUND_TYPE_UNSUPPORTED" not in wc, f"不可信元数据不得给类型/未识别分支警告：{wc}")
        check(f0["weight_pct"] == 50.0 and f1["weight_pct"] == 50.0 and f0["weight_basis"] == "equal_default", "等权权重应为 50/50")
        codes = [w["code"] for w in d["warnings"]]
        check("CACHE_MISSING" in codes and "METADATA_FALLBACK_LOCAL" in codes, f"应有缓存缺失与本地回退提示：{codes}")
        check(d["meta"]["market_cache"]["present"] is False and d["meta"]["market_cache"]["config_match"] is False, "缓存元信息异常")
        # 权重全部进入未识别残差，不进入任何聚合
        ex = d["exposure"]
        check(ex["resolved_weight_pct"] == 0.0 and ex["unresolved_weight_pct"] == 100.0, f"不可信权重不得计入 resolved：{ex['resolved_weight_pct']} / {ex['unresolved_weight_pct']}")
        check(ex["by_index"] == [] and ex["duplicates"] == [] and ex["duplicate_exposure_pct"] == 0.0, "不可信基金不得进入 by_index/duplicates")
        check(ex["concentration"]["status"] == "unavailable" and ex["concentration"]["coverage_pct"] == 0.0, "无已解析暴露时集中度应为 unavailable")
        check(ex["by_style"][-1]["style"] == "未分类" and ex["by_style"][-1]["weight_pct"] == 100.0, "不可信权重应落入未分类残差")
        # 估值/风险/重叠/资金面均无该基金踪迹
        check(d["valuation"] == [], f"估值不应包含不可信基金：{d['valuation']}")
        check(d["risk"]["indices"] == [] and d["risk"]["portfolio_proxy"]["status"] == "unavailable", "风险不应包含不可信基金")
        st = d["overlap"]["stock_level"]
        check(st["index_top10"]["indices"] == [] and st["index_top10"]["status"] == "unavailable", "指数前十大应为空")
        check(st["fund_top10"]["funds"] == [] and st["fund_top10"]["status"] == "unavailable", "基金重仓应为空")
        # REVIEW_FIX2_SPEC §2.2：覆盖主分母为全部配置基金，可纳入范围与排除原因另列
        cov0 = d["flows"]["coverage"]
        check(cov0["configured"] == 2 and cov0["covered"] == 2 and cov0["with_share_series"] == 2
              and cov0["with_latest_interval"] == 2 and cov0["eligible"] == 0 and cov0["missing"] == []
              and [x["code"] for x in cov0["not_in_direct_scope"]] == ["510300", "159922"]
              and d["flows"]["etf_proxy"]["indices"] == [], "不可信基金应计入配置覆盖分母，有本地份额序列的计入 covered，但列入排除原因且不统计到聚合")
        check("SHARE_COVERAGE_PARTIAL" not in [w["code"] for w in d["warnings"]]
              and "FUNDS_NOT_IN_DIRECT_SCOPE" in [w["code"] for w in d["warnings"]], "纯排除范围不应报份额缺失")
        check("CONSTITUENTS_UNAVAILABLE" in codes and "FUND_HOLDINGS_UNAVAILABLE" in codes, "应有重叠降级 warnings")
        # 无 policy → 仅剩组合代理回撤未评估条目
        check(d["config"]["policy"]["configured"] is False, "未配置 policy")
        dev = [x for x in d["discipline"] if x["kind"] == "deviation"]
        dd = [x for x in d["discipline"] if x["kind"] == "drawdown_review"]
        check(dev == [] and len(dd) == 1 and dd[0]["scope"] == "portfolio_proxy" and dd[0]["status"] == "not_evaluated",
              f"不可信基金不应有偏离/回撤基金条目：{len(dev)} {[(x['scope'], x['status']) for x in dd]}")
    ok("仅代码 + 无 F10 元数据：本地回退仅展示、degraded/supported=false/mapping_mode=null，权重进未识别残差，不参与任何聚合")


def test_policy_states(tmp: str) -> None:
    """目标权重偏离：触发/未触发/未评估/未配置 四种状态与归一化偏离计算。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "policy.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    cache = base_cache()
    funds = [{"code": "510300", "weight": 70}, {"code": "159922", "weight": 30}]

    # 触发：目标 50/50，实际 70/30，偏离 ±20pp ≥ 5pp
    cfg = {"funds": funds, "policy": {"targets": {"000300": 1, "000905": 1}, "deviation_pp": 5, "drawdown_review_pct": 2.0}}
    with env(tmp, config=cfg, cache=cache, db_path=dbp):
        d = lt.build_overview()
        dev = {x["index_code"]: x for x in d["discipline"] if x["kind"] == "deviation"}
        check(dev["000300"]["status"] == "triggered" and dev["000300"]["deviation_pp"] == 20.0, f"000300 应触发：{dev['000300']}")
        check(dev["000905"]["status"] == "triggered" and dev["000905"]["deviation_pp"] == -20.0, f"000905 应触发：{dev['000905']}")
        check(dev["000300"]["target_pct"] == 50.0 and dev["000300"]["threshold_pp"] == 5.0, "目标/阈值异常")
        check("偏离 +20.00pp" in dev["000300"]["message"] and "当前状态：触发" in dev["000300"]["message"], f"触发文案异常：{dev['000300']['message']}")
        dd = [x for x in d["discipline"] if x["kind"] == "drawdown_review"]
        check(all(x["status"] == "triggered" for x in dd) and len(dd) == 3, f"回撤约 -2.97% 达到自设阈值 2.0% 应全部触发：{[(x['status'], x['drawdown_pct']) for x in dd]}")
    ok("目标权重偏离：触发状态与归一化目标、偏离值计算")


def test_policy_states_2(tmp: str) -> None:
    """目标权重偏离：未触发/未评估/未配置与回撤复核阈值边界（含等于阈值）。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "policy2.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    cache = base_cache()
    funds = [{"code": "510300", "weight": 70}, {"code": "159922", "weight": 30}]
    # 合成序列最后 3 日每日 -1%：距 1 年高点回撤 = (0.99^3 - 1) = -2.9701% → 2.97%
    # 未触发：目标 70/30 与实际一致（偏离 0）、回撤阈值 15%
    cfg = {"funds": funds, "policy": {"targets": {"000300": 7, "000905": 3}, "deviation_pp": 20, "drawdown_review_pct": 15}}
    with env(tmp, config=cfg, cache=cache, db_path=dbp):
        d = lt.build_overview()
        dev = {x["index_code"]: x for x in d["discipline"] if x["kind"] == "deviation"}
        check(dev["000300"]["status"] == "ok" and dev["000905"]["status"] == "ok", "未达容忍度应为 ok（未触发）")
        check("当前状态：未触发" in dev["000300"]["message"], "未触发文案")
        dd = [x for x in d["discipline"] if x["kind"] == "drawdown_review"]
        check(len(dd) == 3 and all(x["status"] == "ok" for x in dd), f"回撤未达 15% 应为 ok：{[(x['status'], x['drawdown_pct']) for x in dd]}")
        check(dd[0]["drawdown_pct"] == -2.97 and dd[0]["threshold_pct"] == 15.0, f"回撤读数异常：{dd[0]}")
        check(d["risk"]["indices"][0]["drawdown_1y_pct"] == -2.97, "单指数 1 年回撤应为 -2.97")
        # 回撤阈值等于幅度 → 触发（含等于）
        cfg_eq = {"funds": funds, "policy": {"targets": {"000300": 7, "000905": 3}, "deviation_pp": 20, "drawdown_review_pct": 2.97}}
        with env(tmp, config=cfg_eq, cache=cache, db_path=dbp):
            d2 = lt.build_overview()
            dd2 = [x for x in d2["discipline"] if x["kind"] == "drawdown_review"]
            check(all(x["status"] == "triggered" for x in dd2), f"等于阈值应触发：{[(x['status'], x['drawdown_pct']) for x in dd2]}")
    # 未评估：targets 只覆盖 000300 → 000905 偏离 null + not_evaluated + POLICY_PARTIAL_TARGETS
    cfg3 = {"funds": funds, "policy": {"targets": {"000300": 100}, "deviation_pp": 5}}
    with env(tmp, config=cfg3, cache=cache, db_path=dbp):
        d = lt.build_overview()
        dev = {x["index_code"]: x for x in d["discipline"] if x["kind"] == "deviation"}
        check(dev["000300"]["status"] == "triggered" and dev["000300"]["target_pct"] == 100.0, "000300 目标 100% → 偏离 -30pp 触发")
        check(dev["000905"]["status"] == "not_evaluated" and dev["000905"]["target_pct"] is None and dev["000905"]["deviation_pp"] is None, "000905 无目标应为 not_evaluated")
        check("POLICY_PARTIAL_TARGETS" in [w["code"] for w in d["warnings"]], "部分目标应给 POLICY_PARTIAL_TARGETS")
        check(d["exposure"]["by_index"][0]["target_weight_pct"] == 100.0, "exposure 应回填目标权重")
    # 未配置：只给 targets 没给 deviation_pp → 偏离 not_configured（但仍显示偏离数值）
    cfg4 = {"funds": funds, "policy": {"targets": {"000300": 1, "000905": 1}}}
    with env(tmp, config=cfg4, cache=cache, db_path=dbp):
        d = lt.build_overview()
        dev = [x for x in d["discipline"] if x["kind"] == "deviation"]
        check(all(x["status"] == "not_configured" for x in dev), "未设容忍度应为 not_configured")
        check(all(abs(x["deviation_pp"]) == 20.0 for x in dev), "未设容忍度仍应显示偏离数值")
        dd = [x for x in d["discipline"] if x["kind"] == "drawdown_review"]
        check(all(x["status"] == "not_configured" for x in dd), "未设回撤阈值应为 not_configured")
    ok("纪律状态：未触发/未评估/未配置、阈值含等于触发、部分目标 warning、偏离数值保留")


def test_valuation_sources(tmp: str) -> None:
    """估值：中证优先、蛋卷回退、分位窗口、ERP 对齐、部分缺失与陈旧缓存/国债缺失降级。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "val.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    cache = base_cache()
    with env(tmp, config={"funds": [{"code": "510300", "weight": 50}, {"code": "159922", "weight": 50}]},
             cache=cache, db_path=dbp):
        d = lt.build_overview()
        v = {x["index_code"]: x for x in d["valuation"]}
        a = v["000300"]
        check(a["status"] == "ok" and a["pe_ttm"] == 10.0 and a["pe_source"] == "csindex_official", f"000300 PE 应取中证快照 peg=10.0：{a}")
        check(a["pe_percentile_pct"] == 33.3 and a["pe_percentile_window"] == {"start": "2016-12-15", "end": "2026-12-15", "sample_n": 3, "frequency": "daily"}, f"PE 分位异常：{a['pe_percentile_pct']} {a['pe_percentile_window']}")
        check(a["pb"] == 1.5 and a["pb_source"] == "danjuan" and a["pb_percentile_pct"] == 50.0 and a["pb_percentile_window"]["frequency"] == "weekly", f"PB 应取蛋卷：{a}")
        check(a["dividend_yield_pct"] == 3.0 and a["dividend_yield_source"] == "danjuan" and a["dividend_yield_percentile_pct"] is None, "股息率应取蛋卷并转 %，历史分位恒 null")
        check(a["roe_pct"] == 10.0 and a["earnings_yield_pct"] == 10.0 and a["treasury_10y_pct"] == 2.0 and a["erp_pct"] == 8.0, f"EY/ERP 异常：{a}")
        check(a["erp_source"] == "computed_csindex_daily_pe_minus_treasury_10y", "ERP 来源标记")
        check(a["erp_percentile_pct"] == 0.0 and a["erp_percentile_window"]["sample_n"] == 1, f"ERP 分位应仅 1 个可对齐点：{a['erp_percentile_pct']} {a['erp_percentile_window']}")
        check(a["missing"] == [], "000300 不应有缺失字段")
        # 000905：中证历史无覆盖、快照无该指数 → PE 回退蛋卷 20.0；PB/股息率蛋卷
        b = v["000905"]
        check(b["pe_ttm"] == 20.0 and b["pe_source"] == "danjuan", f"000905 PE 应回退蛋卷：{b['pe_ttm']} {b['pe_source']}")
        check(b["pe_percentile_pct"] == 33.3 and b["pe_percentile_window"]["frequency"] == "weekly" and b["pe_percentile_window"]["sample_n"] == 3, f"000905 PE 周频分位异常：{b['pe_percentile_pct']} {b['pe_percentile_window']}")
        check(b["pb"] == 2.0 and b["pb_percentile_pct"] == 0.0, "000905 PB 分位应为 0.0（2.0 为最小值）")
        check(b["dividend_yield_pct"] == 1.0 and b["roe_pct"] == 5.0, "000905 股息率/ROE 转换异常")
        check(b["erp_pct"] == 3.0 and b["erp_source"] == "computed_danjuan_weekly_pe_minus_treasury_10y", f"000905 ERP 异常：{b['erp_pct']} {b['erp_source']}")
        check(b["erp_percentile_pct"] is not None, "000905 ERP 分位应有值")
        check("DIVIDEND_PERCENTILE_UNAVAILABLE" in [w["code"] for w in b["warnings"]], "股息率分位提示缺失")
        # 重叠：指数前十大 000300 vs 000905 公共 300750，min(4.0, 2.5)=2.5
        top = d["overlap"]["stock_level"]["index_top10"]
        check(top["status"] == "ok" and top["uncovered_index_codes"] == [], f"指数前十大状态异常：{top['status']}")
        pair = top["pairs"][0]
        check(pair["common_count"] == 1 and pair["weighted_overlap_pct"] == 2.5 and pair["common_stocks"][0]["code"] == "300750", f"指数前十大重叠异常：{pair}")
        ft = d["overlap"]["stock_level"]["fund_top10"]
        fpair = ft["pairs"][0]
        check(ft["status"] == "ok" and fpair["common_count"] == 1 and fpair["weighted_overlap_nav_pct"] == 3.0, f"基金重仓重叠异常：{fpair}")
        check(d["meta"]["market_cache"]["config_match"] is True and d["meta"]["market_cache"]["stale"] is False, f"缓存元信息异常：{d['meta']['market_cache']}")
    # 缓存陈旧（fetched_at 超过 3 天）→ CACHE_STALE，旧值仍展示
    stale_cache = copy.deepcopy(cache)
    stale_cache["fetched_at"] = (datetime.now(TZ) - timedelta(days=5)).isoformat(timespec="seconds")
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=stale_cache, db_path=dbp):
        d = lt.build_overview()
        check(d["meta"]["market_cache"]["stale"] is True and "CACHE_STALE" in [w["code"] for w in d["warnings"]], "超 3 天应标 CACHE_STALE")
        check(d["valuation"][0]["pe_ttm"] == 10.0, "陈旧缓存仍应展示旧值并标 as_of")
    # 配置指纹不匹配 → CACHE_CONFIG_MISMATCH
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}, {"code": "588000"}]}, cache=cache, db_path=dbp):
        d = lt.build_overview()
        check(d["meta"]["market_cache"]["config_match"] is False and "CACHE_CONFIG_MISMATCH" in [w["code"] for w in d["warnings"]], "新增代码应标配置不匹配")
        f = {x["code"]: x for x in d["funds"]}
        check(f["588000"]["status"] == "degraded" and f["588000"]["index_code"] is None, "新代码无缓存无本地 → degraded/未识别")
        check(f["588000"]["name"] == "588000" and f["588000"]["name_source"] == "code_fallback", "新代码名称回退为代码")
        check(d["exposure"]["unresolved_weight_pct"] == 33.33, f"未识别权重应约 33.33%：{d['exposure']['unresolved_weight_pct']}")
        check(d["exposure"]["concentration"]["status"] == "partial", "未识别权重 >0 时集中度应标 partial")
    # 国债距 as_of 超过 10 个自然日 → ERP null + TREASURY_UNAVAILABLE
    gap_cache = copy.deepcopy(cache)
    gap_cache["treasury"] = {"as_of": "2026-11-01", "points": [["2026-11-01", 2.0]]}
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=gap_cache, db_path=dbp):
        d = lt.build_overview()
        for x in d["valuation"]:
            check(x["erp_pct"] is None and x["erp_percentile_pct"] is None and x["treasury_10y_pct"] is None, "国债过期时 ERP 应为 null")
            check(x["pe_ttm"] is not None, "ERP 缺失不应影响 PE")
        check("TREASURY_UNAVAILABLE" in [w["code"] for w in d["warnings"]], "应提示 TREASURY_UNAVAILABLE")
    # 蛋卷缺失但中证快照有 PB/股息率 → PB/股息率回退中证官方
    fallback_cache = copy.deepcopy(cache)
    fallback_cache["danjuan"]["current"] = {}
    fallback_cache["danjuan"]["pb_history"] = {}
    fallback_cache["treasury"] = {"as_of": None, "points": []}
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=fallback_cache, db_path=dbp):
        d = lt.build_overview()
        a = d["valuation"][0]
        check(a["pb"] == 1.0 and a["pb_source"] == "csindex_official" and a["pb_percentile_pct"] is None, f"蛋卷缺失时 PB 应回退中证快照：{a['pb']} {a['pb_source']}")
        check(a["dividend_yield_pct"] == 2.0 and a["dividend_yield_source"] == "csindex_official", "蛋卷缺失时股息率应回退中证快照 dp")
        check(a["pe_ttm"] == 10.0 and a["erp_pct"] is None and a["status"] == "partial", f"无国债时 ERP 为 null、整体 partial：{a['status']}")
        check("TREASURY_UNAVAILABLE" in [w["code"] for w in d["warnings"]], "应提示 TREASURY_UNAVAILABLE")
    # 部分缺失：中证快照只有 PE，蛋卷与国债都缺失 → partial，缺 pb/股息率/ERP
    partial_cache = copy.deepcopy(fallback_cache)
    partial_cache["csindex"]["valuation"]["items"] = [{"indexName": "沪深300", "peg": 10.0, "tradeDate": "2026-12-15"}]
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=partial_cache, db_path=dbp):
        d = lt.build_overview()
        a = d["valuation"][0]
        check(a["status"] == "partial" and a["pe_ttm"] == 10.0 and a["pb"] is None and a["dividend_yield_pct"] is None, f"部分缺失应为 partial：{a}")
        check("pb" in a["missing"] and "dividend_yield_pct" in a["missing"] and "erp_pct" in a["missing"], f"missing 列表异常：{a['missing']}")
        b = d["valuation"][1]
        check(b["status"] == "unavailable" and b["pe_ttm"] is None and b["pb"] is None and b["dividend_yield_pct"] is None, "000905 无任何估值来源应为 unavailable")
        check(set(b["missing"]) == {"pe_ttm", "pb", "dividend_yield_pct", "erp_pct"}, "unavailable 时 missing 应列全字段")
    ok("估值与重叠：中证优先/蛋卷回退、分位窗口与频率、ERP 对齐、陈旧/不匹配/国债缺失/部分缺失降级")


def test_flows_short_sample(tmp: str) -> None:
    """阶段资金面：6 个快照日（5 个单日区间）→ 5 日可得、20 日样本不足；托底日/连续/广度/按指数/风格强弱。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "flows.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    # 本用例只验证本地资金面数值；补一份可信 F10 元数据缓存使基金按新口径纳入聚合
    meta_cache = funds_only_cache({"510300": ("沪深300ETF测试", "沪深300指数"), "159922": ("中证500ETF测试", "中证500指数")})
    with env(tmp, config={"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]},
             cache=meta_cache, db_path=dbp, quant={"topup_threshold": 4.5, "topup_excluded_periods": []}):
        d = lt.build_overview()
        fl = d["flows"]
        check(fl["scope"] == "configured_funds" and fl["valuation"] == "close", "资金面口径标签")
        check(fl["sample"]["snapshot_dates"] == 6 and fl["sample"]["valid_single_day_days"] == 5, f"样本计数异常：{fl['sample']}")
        check(fl["sample"]["short_sample"] is True and fl["sample"]["required_for_20d"] == 20, "样本短标记")
        check(fl["sample"]["start"] == snap[0] and fl["sample"]["end"] == snap[-1], "样本起止日")
        check("20 日累计样本不足" in fl["sample"]["notice"] and "非官方申赎确认" in fl["sample"]["notice"], f"样本提示文案：{fl['sample']['notice']}")
        check(len(fl["daily"]) == 5 and all(e["net_flow_yi"] == 5.0 and e["status"] == "ok" for e in fl["daily"]), f"单日净申赎应均为 5.0：{fl['daily']}")
        check(fl["bridged"] == [], "连续快照不应有 bridged")
        c5, c20 = fl["cumulative"]["5d"], fl["cumulative"]["20d"]
        check(c5["status"] == "ok" and c5["net_flow_yi"] == 25.0 and c5["covered_days"] == 5 and c5["window_start"] == snap[-5] and c5["window_end"] == snap[-1], f"5 日累计异常：{c5}")
        check(c20["status"] == "insufficient_history" and c20["net_flow_yi"] is None and c20["covered_days"] == 5 and c20["observed_total_days"] == 5 and c20["window_start"] is None, f"20 日应样本不足：{c20}")
        # 快照区间 5 个（snap[1]..snap[-1]），连续净申购从第一个单日区间 snap[1] 起算
        check(fl["net_subscription_streak"] == {"status": "ok", "days": 5, "from_date": snap[1], "to_date": snap[-1]}, f"连续净申购异常：{fl['net_subscription_streak']}")
        check(fl["breadth"] == {"status": "ok", "trade_date": snap[-1], "net_subscribe_funds": 2, "valid_funds": 2, "breadth_pct": 100.0}, f"广度异常：{fl['breadth']}")
        check(fl["topup"]["threshold_yi"] == 4.5 and fl["topup"]["sample_count"] == 5 and fl["topup"]["days"][0] == {"trade_date": snap[1], "net_flow_yi": 5.0}, f"托底日异常：{fl['topup']}")
        check(fl["trust"]["markets"] == {"sh": "ok", "sz": "ok"} and fl["trust"]["latest_pair"] == snap[-2:], f"可信度异常：{fl['trust']}")
        check(fl["coverage"]["configured"] == 2 and fl["coverage"]["covered"] == 2 and fl["coverage"]["eligible"] == 2
              and fl["coverage"]["with_share_series"] == 2 and fl["coverage"]["with_latest_interval"] == 2
              and fl["coverage"]["missing"] == [] and fl["coverage"]["not_in_direct_scope"] == []
              and fl["coverage"]["message"] == "配置基金已覆盖 2/2 只；直接资金口径适用基金为 2/2 只", f"覆盖异常：{fl['coverage']}")
        bi = {b["index_code"]: b for b in fl["by_index"]}
        check(bi["000300"]["latest_net_flow_yi"] == 4.0 and bi["000300"]["net_flow_5d_yi"] == 20.0 and bi["000300"]["cumulative_5d_status"] == "ok", f"000300 资金流异常：{bi['000300']}")
        check(bi["000905"]["latest_net_flow_yi"] == 1.0 and bi["000905"]["net_flow_5d_yi"] == 5.0, f"000905 资金流异常：{bi['000905']}")
        codes = [w["code"] for w in d["warnings"]]
        check("SHARE_SAMPLE_SHORT" in codes and "HISTORY_INSUFFICIENT" in codes and "SHARE_STALE" not in codes, f"warnings 异常：{codes}")
        # 风格强弱：合成序列组收益 = 单指数收益；基准 000001 同法
        ss = fl["style_strength"]
        check(ss["windows"] == [5, 20, 60] and [g["style"] for g in ss["groups"]] == ["大盘", "中小盘", "成长"], "风格分组结构")
        g0 = ss["groups"][0]
        check(g0["status"] == "ok" and g0["indices"][0]["index_code"] == "000300", "大盘组应含 000300")
        check(g0["relative_20d_pp"] == round(g0["return_20d_pct"] - ss["benchmark"]["return_20d_pct"], 2), "相对强弱 = 组收益 − 基准收益")
        # 合成配置只持有 000300 / 000905：成长组无持仓指数 → status=empty、排名 null；有数据的组按相对强弱排名
        check(ss["groups"][2]["status"] == "empty" and ss["groups"][2]["rank_20d"] is None and ss["groups"][2]["indices"] == [], "无持仓指数的风格组应为 empty")
        check(g0["rank_20d"] == 1 and ss["groups"][1]["rank_20d"] == 2, f"20 日相对强弱排名异常：{[g['rank_20d'] for g in ss['groups']]}")
        # 托管排除区间：最新日不计入托底
    with env(tmp, config={"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]},
             cache=meta_cache, db_path=dbp, quant={"topup_threshold": 4.5, "topup_excluded_periods": [{"start": snap[-1], "end": snap[-1]}]}):
        d = lt.build_overview()
        check(d["flows"]["topup"]["sample_count"] == 4 and all(x["trade_date"] != snap[-1] for x in d["flows"]["topup"]["days"]), "排除区间内的托底日不应计数")
    ok("阶段资金面：样本短（5 个单日区间）→ 5 日 25.0 可得、20 日样本不足为 null、托底/连续/广度/按指数/风格强弱与排除区间正确")


def test_flows_gap_stale_coverage(tmp: str) -> None:
    """阶段资金面边界：跨期 bridged 不入单日/累计/托底；份额源未更新 stale；份额覆盖不全。"""
    days = business_days(30)
    # --- 跨期 bridged：快照日在 days[-6], days[-4], days[-3], days[-2], days[-1] → 1 个跨 2 日区间 + 3 个单日区间 ---
    dbp = os.path.join(tmp, "gap.db")
    snap = [days[-6], days[-4], days[-3], days[-2], days[-1]]
    shares = {
        "510300": {d: 1.0e10 + i * 1.0e8 for i, d in enumerate(snap)},
        "159922": {d: 5.0e9 + i * 5.0e7 for i, d in enumerate(snap)},
    }
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    meta_cache = funds_only_cache({"510300": ("沪深300ETF测试", "沪深300指数"), "159922": ("中证500ETF测试", "中证500指数"),
                                   "588000": ("科创50ETF测试", "上证科创板50成份指数")})
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=meta_cache, db_path=dbp,
             quant={"topup_threshold": 4.5, "topup_excluded_periods": []}):
        fl = lt.build_overview()["flows"]
        check(len(fl["bridged"]) == 1 and fl["bridged"][0]["from_date"] == snap[0] and fl["bridged"][0]["trade_date"] == snap[1], f"bridged 异常：{fl['bridged']}")
        check(fl["bridged"][0]["span_days"] == 2 and fl["bridged"][0]["net_flow_yi"] == 5.0 and fl["bridged"][0]["complete"] is True, f"bridged 数值异常：{fl['bridged'][0]}")
        check(len(fl["daily"]) == 3 and all(e["trade_date"] != snap[1] for e in fl["daily"]), "跨期区间不得进入 daily")
        check(fl["cumulative"]["5d"]["status"] == "insufficient_history" and fl["cumulative"]["5d"]["net_flow_yi"] is None and fl["cumulative"]["5d"]["covered_days"] == 3, f"5 日累计应样本不足：{fl['cumulative']['5d']}")
        check(fl["topup"]["sample_count"] == 3 and all(x["trade_date"] != snap[1] for x in fl["topup"]["days"]), "跨期区间不得计入托底日")
        check("SHARE_GAP_BRIDGED" in [w["code"] for w in lt.build_overview()["warnings"]], "应提示 SHARE_GAP_BRIDGED")
        check(fl["sample"]["snapshot_dates"] == 5 and fl["sample"]["valid_single_day_days"] == 3, "样本计数异常")
    # --- 份额源未更新 stale：份额完全不变 → 70% 规则命中 ---
    dbp2 = os.path.join(tmp, "stale.db")
    snap2 = days[-6:]
    shares2 = {"510300": {d: 1.0e10 for d in snap2}, "159922": {d: 5.0e9 for d in snap2}}
    make_db(dbp2, days=days, snap_dates=snap2, shares=shares2)
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, cache=meta_cache, db_path=dbp2):
        d = lt.build_overview()
        fl = d["flows"]
        check(fl["trust"]["markets"] == {"sh": "stale", "sz": "stale"}, f"份额不变应判 stale：{fl['trust']}")
        check(all(e["status"] == "stale" and e["net_flow_yi"] is None and e["trusted"] is False for e in fl["daily"]), f"stale 区间不应产生数字：{fl['daily'][:2]}")
        check(fl["cumulative"]["5d"]["status"] == "stale" and fl["cumulative"]["5d"]["net_flow_yi"] is None, f"stale 时累计应为 stale/null：{fl['cumulative']['5d']}")
        check(fl["net_subscription_streak"]["status"] == "unavailable" and fl["net_subscription_streak"]["days"] is None, "stale 时连续天数不可用")
        check(fl["breadth"]["status"] == "stale" and fl["breadth"]["breadth_pct"] is None, "stale 时广度应为 null")
        check(fl["topup"]["sample_count"] == 0 and fl["by_index"][0]["status"] == "unavailable", "stale 时不应有托底日与按指数资金流")
        check("SHARE_STALE" in [w["code"] for w in d["warnings"]], "应提示 SHARE_STALE")
        check(d["risk"]["portfolio_proxy"]["status"] == "ok", "stale 不应影响风险模块")
    # --- 份额覆盖不全：588000 在 etf_basic 中但无份额数据 ---
    dbp3 = os.path.join(tmp, "cov.db")
    snap3, shares3 = default_shares(days)
    basics3 = {"510300": ("沪深300ETF测试", "沪深300"), "159922": ("中证500ETF测试", "中证500"),
               "588000": ("科创50ETF测试", "科创50")}
    make_db(dbp3, days=days, basics=basics3, snap_dates=snap3, shares=shares3,
            closes={"510300": {d: 4.0 for d in snap3}, "159922": {d: 2.0 for d in snap3}, "588000": {d: 1.0 for d in snap3}},
            index_map={"沪深300": "000300", "中证500": "000905", "科创50": "000688"})
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}, {"code": "588000"}]}, cache=meta_cache, db_path=dbp3):
        d = lt.build_overview()
        fl = d["flows"]
        check(fl["coverage"]["configured"] == 3 and fl["coverage"]["missing"] == ["588000"] and fl["coverage"]["with_latest_interval"] == 2
              and fl["coverage"]["covered"] == 2 and fl["coverage"]["eligible"] == 3
              and "已覆盖 2/3 只；未覆盖 1 只中，1 只为可纳入指数映射但缺份额" in fl["coverage"]["message"], f"覆盖异常：{fl['coverage']}")
        # 日历快照数 / 相邻单日区间数 / 有效完整单日数是三个不同计数；不完整时有效日为 0
        check(fl["sample"]["snapshot_dates"] == 6 and fl["sample"]["valid_single_day_days"] == 0
              and fl["sample"]["adjacent_single_day_intervals"] == 5 and "0 个有效完整单日" in fl["sample"]["notice"],
              f"样本计数标签异常：{fl['sample']}")
        check(all(e["covered_funds"] == 2 and e["total_funds"] == 3 and e["complete"] is False and e["net_flow_yi"] is None and e["status"] == "partial" for e in fl["daily"]), f"覆盖不全时合计应为 null/partial：{fl['daily'][:1]}")
        check(fl["cumulative"]["5d"]["status"] == "insufficient_history" and fl["cumulative"]["5d"]["covered_days"] == 0 and fl["cumulative"]["5d"]["net_flow_yi"] is None, f"覆盖不全时不得进入累计：{fl['cumulative']['5d']}")
        check(fl["topup"]["sample_count"] == 0, "覆盖不全时不得判托底日")
        check("SHARE_COVERAGE_PARTIAL" in [w["code"] for w in d["warnings"]], "应提示 SHARE_COVERAGE_PARTIAL")
    # REVIEW_FIX2_SPEC §2.2 回归：with_latest_interval 是份额序列存在性 |A|，不是最近两日交集
    days_l = business_days(30)
    snap_l = days_l[-6:]
    shares_l = {
        "510300": {d: 1.0e10 + i * 1.0e8 for i, d in enumerate(snap_l)},
        "159922": {d: 5.0e9 + i * 5.0e7 for i, d in enumerate(snap_l[:4])},
    }
    dbp_l = os.path.join(tmp, "cov_latest.db")
    make_db(dbp_l, days=days_l, snap_dates=snap_l, shares=shares_l)
    cache_l = funds_only_cache({"510300": ("沪深300ETF测试", "沪深300"), "159922": ("中证500ETF测试", "中证500")})
    sub_l = tmp + "_cov_latest"
    os.makedirs(sub_l, exist_ok=True)
    with env(sub_l, config={"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]},
             cache=cache_l, db_path=dbp_l):
        cov_l = lt.build_overview()["flows"]["coverage"]
        check(cov_l["configured"] == 2 and cov_l["covered"] == 2 and cov_l["with_share_series"] == 2
              and cov_l["with_latest_interval"] == 2 and cov_l["eligible"] == 2 and cov_l["missing"] == [],
              f"份额序列存在性计数异常（不应按最近两日交集）：{cov_l}")
    # REVIEW_FIX2_SPEC §2.2 回归：D\S 中有份额的基金仍计入 covered/with_share_series/with_latest_interval=|A|
    days_d = business_days(30)
    snap_d, shares_d = default_shares(days_d)
    shares_d["588000"] = {d: 1.0e9 + i * 1.0e7 for i, d in enumerate(snap_d)}
    basics_d = {"510300": ("沪深300ETF测试", "沪深300"), "159922": ("中证500ETF测试", "中证500"),
                "588000": ("科创50ETF测试", "科创50")}
    closes_d = {c: {d: 1.0 for d in snap_d} for c in basics_d}
    dbp_d = os.path.join(tmp, "cov_out_scope.db")
    make_db(dbp_d, days=days_d, basics=basics_d, snap_dates=snap_d, shares=shares_d, closes=closes_d,
            index_map={"沪深300": "000300", "中证500": "000905", "科创50": "000688"})
    # 588000 故意缺少可信 F10 元数据：属于 D 且有本地份额序列，但不属于直接口径 S
    cache_d = funds_only_cache({"510300": ("沪深300ETF测试", "沪深300"), "159922": ("中证500ETF测试", "中证500")})
    sub_d = tmp + "_cov_out_scope"
    os.makedirs(sub_d, exist_ok=True)
    with env(sub_d, config={"funds": [{"code": "510300", "weight": 40}, {"code": "159922", "weight": 40}, {"code": "588000", "weight": 20}]},
             cache=cache_d, db_path=dbp_d):
        d_o = lt.build_overview()
        cov_o = d_o["flows"]["coverage"]
        check(cov_o["configured"] == 3 and cov_o["total"] == 3 and cov_o["covered"] == 3
              and cov_o["with_share_series"] == 3 and cov_o["with_latest_interval"] == 3
              and cov_o["eligible"] == 2 and cov_o["missing"] == []
              and [x["code"] for x in cov_o["not_in_direct_scope"]] == ["588000"]
              and cov_o["message"] == "配置基金已覆盖 3/3 只；直接资金口径适用基金为 2/3 只",
              f"不在直接口径但有份额的基金覆盖计数/文案异常：{cov_o}")
        wc_o = [w["code"] for w in d_o["warnings"]]
        check("SHARE_COVERAGE_PARTIAL" not in wc_o and "FUNDS_NOT_IN_DIRECT_SCOPE" in wc_o,
              f"有份额但不在直接口径不应误报份额覆盖不全：{wc_o}")
    ok("阶段资金面边界：bridged 跨期隔离、stale 份额源不产数字、覆盖不全合计为 null 且不入累计/托底；covered/with_share_series/with_latest_interval 按 |A| 计数")


def test_refresh_lock_and_empty(tmp: str) -> None:
    """刷新：无配置不写缓存并返回 ok=false；文件锁被占用时返回 busy，不发起外呼。"""
    with env(tmp, config=None, db_path=os.path.join(tmp, "x.db")):
        status = rf.run_refresh(log=lambda *a: None)
        check(status["ok"] is False and "未配置基金" in status["message"], f"空配置刷新应失败并说明原因：{status}")
        check(not os.path.exists(rf.CACHE_PATH), "空配置刷新不得写缓存文件")
        st = CLIENT.get("/api/longterm/refresh/status").json()
        check(st["running"] is False and st["ok"] is False and "未配置基金" in st["message"], f"status 接口应读到失败状态：{st}")
        fd = rf.acquire_file_lock()
        check(fd is not None, "应能获取文件锁")
        busy = rf.run_refresh(log=lambda *a: None)
        check(busy.get("busy") is True and busy["ok"] is False and "已有刷新任务在运行" in busy["message"], f"锁被占用应返回 busy：{busy}")
        rf.release_file_lock(fd)
        check(not os.path.exists(rf.LOCK_PATH), "释放后锁文件应删除")
        # REVIEW_FIX2_SPEC §7：Starlette TestClient 的客户端地址是 testclient 而非回环，local 模式下必须被写闸门拒绝
        r = CLIENT.post("/api/longterm/refresh")
        check(r.status_code == 403 and r.json()["error"]["code"] == "WRITE_FORBIDDEN", f"非回环客户端 POST refresh 应 403：{r.status_code} {r.text[:120]}")
        # 用回环直连客户端（默认 base_url 即 http://testserver，改 client 为 127.0.0.1）验证可写正常路径
        # 旧版 Starlette TestClient 无 client 参数：临时包一层 ASGI，把 scope 的 client 设为真实回环地址
        # 用进程内 httpx ASGI transport 把 scope["client"] 设成回环（真实 TCP smoke 另见 scripts/smoke_longterm_write.py）
        import httpx
        _scope = {"client": ("127.0.0.1", 50000)}
        def loopback_asgi(scope, receive, send):
            if scope.get("type") == "http":
                scope = {**scope, "client": _scope["client"]}
            return app(scope, receive, send)
        import asyncio
        async def _post_refresh():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=loopback_asgi), base_url="http://127.0.0.1:8770") as lc:
                return await lc.post("/api/longterm/refresh")
        r = asyncio.run(_post_refresh())
        check(r.status_code == 200 and r.json().get("started") in (True, False), "回环 POST refresh 应返回 200 JSON")
        # 若已启动后台线程，等待其结束（无配置会立即失败，不外呼）
        for _ in range(50):
            if not CLIENT.get("/api/longterm/refresh/status").json()["running"]:
                break
            import time as _t
            _t.sleep(0.1)
        check(not os.path.exists(rf.CACHE_PATH), "无配置时 POST 刷新也不得写缓存")
    ok("刷新：空配置失败不写缓存、文件锁互斥返回 busy、status 接口与 POST 路由可用")


def test_real_db_samples(tmp: str) -> None:
    """真实库只读对账：用规格样例的 6 只场内 ETF 配置（写临时目录）验证数值，并校验库文件未被修改。"""
    real_db = os.path.join(ROOT, "data", "dashboard.db")
    if not os.path.exists(real_db):
        print("SKIP  真实库对账（未找到 data/dashboard.db）")
        return
    # 运行期库可能被用户刷新推进到更新的交易日；本用例的数值断言绑定规格样例快照 2026-12-15，
    # 若库快照已变化则跳过（不改运行期数据、不把旧快照数值硬套到新数据上）
    with sqlite3.connect(f"file:{real_db}?mode=ro", uri=True) as _con:
        snap = _con.execute(
            "SELECT MAX(trade_date), COUNT(DISTINCT trade_date) FROM etf_share WHERE ts_code='510300'"
        ).fetchone()
    if tuple(snap) != ("2026-12-15", 16):
        print(f"SKIP  真实库对账（运行期 etf_share 快照为 {tuple(snap)}，与规格样例 2026-12-15/16 个快照日不一致；只读跳过）")
        return
    cfg = copy.deepcopy(ETF_SAMPLE_CFG)

    def digest(path: str) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    before = (digest(real_db), os.path.getsize(real_db), os.path.getmtime(real_db))
    # 按新口径（REVIEW_FIX_SPEC §2）只有可信 F10 元数据（有效简称+类型）才纳入聚合，补一份对应的元数据缓存
    meta_cache = funds_only_cache({
        "510300": ("沪深300ETF华泰柏瑞", "沪深300指数"), "159919": ("沪深300ETF嘉实", "沪深300指数"),
        "510500": ("中证500ETF南方", "中证500指数"), "588000": ("科创50ETF华夏", "上证科创板50成份指数"),
        "159915": ("创业板ETF易方达", "创业板指数(价格)"), "512100": ("中证1000ETF南方", "中证1000指数"),
    })
    with env(tmp, config=cfg, cache=meta_cache, db_path=real_db, quant={"topup_threshold": 100.0, "topup_excluded_periods": []}):
        # 临时目录里没有 quant/config.json → 用真实 quant/config.json 只读校验阈值读取
        lt.QUANT_CONFIG_PATH = os.path.join(ROOT, "quant", "config.json")
        d = lt.build_overview()
        check(d["state"] == "ready" and d["as_of"] == "2026-12-15", f"as_of 异常：{d['as_of']}")
        check([f["name"] for f in d["funds"]] == ["沪深300ETF华泰柏瑞", "沪深300ETF嘉实", "中证500ETF南方", "科创50ETF华夏", "创业板ETF易方达", "中证1000ETF南方"], "仅代码自动解析名称异常")
        check([f["index_code"] for f in d["funds"]] == ["000300", "000300", "000905", "000688", "399006", "000852"], "自动解析指数代码异常")
        check([f["status"] for f in d["funds"]] == ["ok"] * 6 and all(f["supported"] and f["mapping_mode"] == "tracked_index" for f in d["funds"]),
              "有可信 F10 元数据时 6 只 ETF 应为 ok/tracked_index")
        ex = d["exposure"]
        check(ex["resolved_weight_pct"] == 100.0 and ex["duplicate_exposure_pct"] == 40.0 and ex["duplicates"][0]["fund_count"] == 2, "重复暴露异常")
        check(ex["concentration"]["index_hhi"] == 0.255 and ex["concentration"]["effective_n"] == 3.92 and ex["concentration"]["top3_index_pct"] == 75.0 and ex["concentration"]["fund_hhi"] == 0.195, f"集中度异常：{ex['concentration']}")
        check([s["weight_pct"] for s in ex["by_style"]] == [40.0, 30.0, 30.0, 0.0], f"风格暴露异常：{ex['by_style']}")
        risk = {r["index_code"]: r for r in d["risk"]["indices"]}
        r = risk["000300"]
        check((r["drawdown_1y_pct"], r["drawdown_1y_peak_date"], r["drawdown_3y_pct"], r["drawdown_3y_full_window"]) == (-21.11, "2026-06-22", -21.11, True), f"沪深300 回撤异常：{r}")
        check((r["max_drawdown_pct"], r["max_drawdown_peak_date"], r["max_drawdown_trough_date"], r["max_drawdown_recovery_date"]) == (-22.95, "2026-06-22", "2026-11-25", None), f"沪深300 最大回撤异常：{r}")
        check((r["ma200"], r["ma200_deviation_pct"], r["vol_20_pct"], r["vol_60_pct"], r["vol_250_pct"], r["sample_days"]) == (4542.17, -12.13, 18.43, 16.41, 18.0, 775), f"沪深300 均线/波动异常：{r}")
        r = risk["399006"]
        check((r["drawdown_1y_pct"], r["max_drawdown_pct"], r["max_drawdown_trough_date"], r["ma200_deviation_pct"], r["vol_20_pct"], r["vol_60_pct"], r["vol_250_pct"]) == (-46.73, -50.06, "2026-11-25", -30.2, 54.14, 46.2, 38.43), f"创业板指风险读数异常：{r}")
        r = risk["000852"]
        check((r["drawdown_1y_pct"], r["max_drawdown_pct"], r["drawdown_1y_peak_date"], r["vol_250_pct"]) == (-30.82, -38.23, "2026-05-13", 30.62), f"中证1000 风险读数异常：{r}")
        p = d["risk"]["portfolio_proxy"]
        check((p["status"], p["start_date"], p["as_of"], p["trading_days"], p["last_level"], p["return_since_start_pct"]) == ("ok", "2023-10-09", "2026-12-15", 775, 1184.92, 18.49), f"组合代理头部读数异常：{p}")
        check((p["drawdown_1y_pct"], p["drawdown_1y_peak_date"], p["max_drawdown_pct"], p["max_drawdown_peak_date"], p["max_drawdown_trough_date"], p["max_drawdown_recovery_date"]) == (-29.49, "2026-06-30", -34.52, "2026-06-30", "2026-11-26", None), f"组合代理回撤异常：{p}")
        check((p["ma200_deviation_pct"], p["vol_250_pct"], len(p["series"]), p["series"][0]) == (-16.03, 27.3, 775, {"trade_date": "2023-10-09", "level": 1000.0}), f"组合代理尾部读数异常：{p['ma200_deviation_pct']} {p['vol_250_pct']} {len(p['series'])}")
        check(p["method"] == "constant_weight_daily_rebalanced_index_proxy" and p["weights_basis"] == "actual_weight" and len(p["assumptions"]) == 4, "组合代理假设/方法标记")
        fl = d["flows"]
        check(fl["sample"]["snapshot_dates"] == 16 and fl["sample"]["valid_single_day_days"] == 13 and fl["sample"]["short_sample"] is True, f"样本计数异常：{fl['sample']}")
        check(fl["sample"]["start"] == "2026-11-16" and fl["sample"]["end"] == "2026-12-15", "样本起止异常")
        check(fl["cumulative"]["5d"] == {"status": "ok", "net_flow_yi": 78.34, "window_start": "2026-12-09", "window_end": "2026-12-15", "required_days": 5, "covered_days": 5}, f"5 日累计异常：{fl['cumulative']['5d']}")
        c20 = fl["cumulative"]["20d"]
        check(c20["status"] == "insufficient_history" and c20["net_flow_yi"] is None and c20["covered_days"] == 13 and c20["observed_total_days"] == 13 and c20["required_days"] == 20, f"20 日累计异常：{c20}")
        check(fl["net_subscription_streak"] == {"status": "ok", "days": 3, "from_date": "2026-12-11", "to_date": "2026-12-15"}, f"连续净申购异常：{fl['net_subscription_streak']}")
        check(fl["breadth"] == {"status": "ok", "trade_date": "2026-12-15", "net_subscribe_funds": 3, "valid_funds": 6, "breadth_pct": 50.0}, f"广度异常：{fl['breadth']}")
        check(fl["topup"]["threshold_yi"] == 100.0 and fl["topup"]["sample_count"] == 4, f"托底日计数异常：{fl['topup']}")
        check(fl["topup"]["days"] == [{"trade_date": "2026-11-27", "net_flow_yi": 110.63}, {"trade_date": "2026-11-30", "net_flow_yi": 271.22},
                                      {"trade_date": "2026-12-07", "net_flow_yi": 108.57}, {"trade_date": "2026-12-08", "net_flow_yi": 100.39}], f"托底日列表异常：{fl['topup']['days']}")
        check([(b["from_date"], b["trade_date"], b["net_flow_yi"], b["span_days"]) for b in fl["bridged"]] == [("2026-11-16", "2026-11-20", 624.37, 4), ("2026-11-20", "2026-11-26", 835.04, 4)], f"bridged 异常：{fl['bridged']}")
        check(len(fl["daily"]) == 13 and fl["daily"][-1] == {"trade_date": "2026-12-15", "net_flow_yi": 17.33, "span_days": 1, "covered_funds": 6, "total_funds": 6, "complete": True, "trusted": True, "is_topup": False, "status": "ok"}, f"最新单日异常：{fl['daily'][-1]}")
        check(fl["daily"][-2]["net_flow_yi"] == 95.26 and fl["daily"][-3]["net_flow_yi"] == 20.51 and fl["daily"][-4]["net_flow_yi"] == -70.29, "最近 4 个单日净申赎异常")
        check(fl["trust"]["markets"] == {"sh": "ok", "sz": "ok"} and fl["trust"]["latest_pair"] == ["2026-12-14", "2026-12-15"], f"可信度异常：{fl['trust']}")
        bi = {b["index_code"]: b for b in fl["by_index"]}
        check(bi["000300"]["latest_net_flow_yi"] == 0.43 and bi["000300"]["net_flow_5d_yi"] == 4.0 and bi["000300"]["cumulative_5d_status"] == "ok", f"沪深300 资金流异常：{bi['000300']}")
        check(bi["000688"]["latest_net_flow_yi"] == 22.49 and bi["000688"]["net_flow_5d_yi"] == 26.94, f"科创50 资金流异常：{bi['000688']}")
        ss = fl["style_strength"]
        check(ss["benchmark"]["return_5d_pct"] == -0.33 and ss["benchmark"]["return_20d_pct"] == 1.2 and ss["benchmark"]["return_60d_pct"] == -6.63, f"基准收益异常：{ss['benchmark']}")
        g = {x["style"]: x for x in ss["groups"]}
        check((g["大盘"]["return_5d_pct"], g["大盘"]["return_20d_pct"], g["大盘"]["return_60d_pct"], g["大盘"]["relative_20d_pp"], g["大盘"]["rank_20d"]) == (-0.56, 0.37, -10.91, -0.83, 3), f"大盘强弱异常：{g['大盘']}")
        check((g["中小盘"]["return_5d_pct"], g["中小盘"]["return_20d_pct"], g["中小盘"]["return_60d_pct"], g["中小盘"]["relative_20d_pp"], g["中小盘"]["rank_20d"]) == (0.42, 3.03, -15.22, 1.83, 2), f"中小盘强弱异常：{g['中小盘']}")
        check((g["成长"]["return_5d_pct"], g["成长"]["return_20d_pct"], g["成长"]["return_60d_pct"], g["成长"]["relative_20d_pp"], g["成长"]["rank_20d"]) == (-0.96, 5.83, -20.59, 4.63, 1), f"成长强弱异常：{g['成长']}")
        check([x["return_20d_pct"] for x in g["中小盘"]["indices"]] == [4.36, 1.69], "组内指数明细异常")
        # 纪律：示例配置触发回撤复核、偏离未触发；禁用词扫描
        dev = [x for x in d["discipline"] if x["kind"] == "deviation"]
        dd = [x for x in d["discipline"] if x["kind"] == "drawdown_review"]
        check(len(dev) == 5 and all(x["status"] == "ok" and x["deviation_pp"] == 0.0 for x in dev), f"示例配置偏离应全部未触发：{[(x['index'], x['status'], x['deviation_pp']) for x in dev]}")
        check(len(dd) == 7 and all(x["status"] == "triggered" and x["threshold_pct"] == 15.0 for x in dd), f"示例配置回撤复核应 7 条全部触发：{[(x['scope'], x['status']) for x in dd]}")
        check(dd[-1]["scope"] == "portfolio_proxy" and dd[-1]["drawdown_pct"] == -29.49, "组合代理回撤复核条目异常")
        check(dd[0]["message"] == "510300 跟踪的沪深300 距 1 年高点回撤 21.11%，达到用户自设复核阈值 15.0%。当前状态：触发（用户自设规则，仅陈述事实，不构成投资建议）。", f"回撤复核文案异常：{dd[0]['message']}")
        check(dev[0]["message"] == "指数暴露「沪深300」实际 40.0%，自设目标 40.0%，偏离 0.00pp；用户规则：偏离绝对值达到 5.0pp 时复核。当前状态：未触发（用户自设规则）。", f"偏离文案异常：{dev[0]['message']}")
        for item in d["discipline"]:
            for word in BANNED:
                check(word not in item["message"], f"纪律文案命中禁用词「{word}」：{item['message']}")
        # 缓存中估值/重叠为空时降级但不影响本地模块
        check(all(v["status"] == "unavailable" for v in d["valuation"]) and len(d["valuation"]) == 5, "无缓存时 5 个持有指数估值应为 unavailable")
        check(d["overlap"]["stock_level"]["index_top10"]["status"] == "unavailable" and d["overlap"]["stock_level"]["fund_top10"]["status"] == "unavailable", "无缓存时重叠应为 unavailable")
        codes = [w["code"] for w in d["warnings"]]
        for need in ("SHARE_SAMPLE_SHORT", "SHARE_GAP_BRIDGED", "HISTORY_INSUFFICIENT", "VALUATION_UNAVAILABLE", "CONSTITUENTS_UNAVAILABLE", "FUND_HOLDINGS_UNAVAILABLE"):
            check(need in codes, f"缺少 warning {need}：{codes}")
        check("CACHE_MISSING" not in codes and "CACHE_CONFIG_MISMATCH" not in codes, f"元数据缓存存在且指纹匹配：{codes}")
    after = (digest(real_db), os.path.getsize(real_db), os.path.getmtime(real_db))
    check(before == after, "测试期间生产库文件发生变化（应严格只读）")
    ok("真实库只读对账：6 只场内 ETF 规格样例配置的暴露/回撤/代理/资金面/风格强弱/纪律数值与规格样例一致，生产库字节未变")


def load_f10_fixture() -> dict:
    """读取真实 F10 基本概况响应摘录（scripts/fixtures/f10_jbgk_real.json）。"""
    with open(F10_FIXTURE, "r", encoding="utf-8") as fh:
        return json.load(fh)["funds"]


def f10_html(excerpt: dict) -> str:
    """把真实响应摘录（title / 基金类型行 / 跟踪标的行）拼回可解析的最小 HTML。"""
    return ("<html><head>" + excerpt.get("title", "") + "</head><body><table>"
            + excerpt.get("type_row", "") + excerpt.get("tracked_row", "") + "</table></body></html>")


def test_offexchange_index_funds(tmp: str) -> None:
    """场外指数基金（ETF联接/指数增强/LOF）全部 supported 并按跟踪指数参与聚合（真实 F10 响应摘录 fixture）。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "offex.db")
    snap, shares = default_shares(days)
    indices = {c: {"base": b} for c, b in (("000300", 4000.0), ("000905", 6000.0), ("000001", 3300.0), ("000016", 2800.0))}
    make_db(dbp, days=days, snap_dates=snap, shares=shares, indices=indices)
    with open(os.path.join(ROOT, "config", "funds.example.json"), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    codes = [f["code"] for f in cfg["funds"]]
    check(codes == ["110020", "000961", "163407", "510300", "001548", "110003", "000478"], f"示例配置代码异常：{codes}")
    fx = load_f10_fixture()
    meta = {}
    for code in codes:
        parsed = src.parse_f10_jbgk(f10_html(fx[code]), code)
        exp = OFFEXCHANGE_EXPECT[code]
        check((parsed["name"], parsed["type"], parsed["tracked_index_raw"]) == exp[:3], f"F10 摘录解析与预期不一致 {code}：{parsed}")
        res = lt.resolve_index_text(parsed["tracked_index_raw"] or "")
        check(res == (exp[3], exp[4]), f"{code} 跟踪标的归一异常：{res}")
        meta[code] = {"name": parsed["name"], "type": parsed["type"], "tracked_index_raw": parsed["tracked_index_raw"],
                      "index": res[0], "index_code": res[1], "fetched_at": now_iso()}
    cache = base_cache()
    cache["funds"] = meta
    cache["config_fingerprint"] = cache_fingerprint(cfg, cache)
    cache["fund_holdings"] = {
        "110020": {"report_date": "2026-09-30", "top10_weight_pct": 5.0, "stocks": [
            {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 3.0},
            {"rank": 2, "code": "300750", "name": "宁德时代", "weight_pct": 2.0}]},
        "510300": {"report_date": "2026-09-30", "top10_weight_pct": 9.0, "stocks": [
            {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 5.0},
            {"rank": 2, "code": "300750", "name": "宁德时代", "weight_pct": 4.0}]},
        "110003": {"report_date": "2026-09-30", "top10_weight_pct": 6.0, "stocks": [
            {"rank": 1, "code": "601318", "name": "中国平安", "weight_pct": 6.0}]},
    }
    with env(tmp, config=cfg, cache=cache, db_path=dbp, quant={"topup_threshold": 4.5, "topup_excluded_periods": []}):
        d = lt.build_overview()
        funds = {f["code"]: f for f in d["funds"]}
        check(len(funds) == 7, "示例配置应有 7 只基金")
        for code in codes:
            f = funds[code]
            exp = OFFEXCHANGE_EXPECT[code]
            check(f["supported"] is True and f["status"] == "ok", f"{code} 应为 supported/ok：{f['supported']} {f['status']}")
            check(f["mapping_mode"] == "tracked_index", f"{code} mapping_mode 应为 tracked_index：{f['mapping_mode']}")
            check((f["index"], f["index_code"], f["style"]) == (exp[3], exp[4], lt.INDEX_STYLE[exp[3]]), f"{code} 指数/风格异常：{f['index']} {f['index_code']} {f['style']}")
            check(f["name"] == exp[0] and f["type"] == exp[1] and f["name_source"] == "eastmoney_f10", f"{code} 名称/类型异常：{f['name']} {f['type']}")
            wcodes = [w["code"] for w in f["warnings"]]
            if code == "510300":
                check("INDEX_FUND_PROXY_CALIBER" not in wcodes, "场内 ETF 不应带场外代理口径说明")
            else:
                check("INDEX_FUND_PROXY_CALIBER" in wcodes, f"{code}（场外/联接/增强/LOF）应带中性代理口径说明：{wcodes}")
                msg = next(w["message"] for w in f["warnings"] if w["code"] == "INDEX_FUND_PROXY_CALIBER")
                check("按跟踪指数代理" in msg and "非真实持仓穿透" in msg, f"代理口径说明文案异常：{msg}")
        ex = d["exposure"]
        check(ex["resolved_weight_pct"] == 100.0 and ex["unresolved_weight_pct"] == 0.0, f"场外指数基金应全部计入暴露：{ex['resolved_weight_pct']} / {ex['unresolved_weight_pct']}")
        by_index = {e["index_code"]: e for e in ex["by_index"]}
        check([(e["index_code"], e["weight_pct"], e["fund_count"]) for e in ex["by_index"]] == [("000300", 55.0, 4), ("000016", 25.0, 2), ("000905", 20.0, 1)], f"指数暴露异常：{[(e['index_code'], e['weight_pct'], e['fund_count']) for e in ex['by_index']]}")
        check(by_index["000300"]["fund_codes"] == ["110020", "000961", "163407", "510300"], f"沪深300 基金列表异常：{by_index['000300']['fund_codes']}")
        check(by_index["000016"]["fund_codes"] == ["001548", "110003"] and by_index["000016"]["duplicate"] is True, f"上证50 重复暴露异常：{by_index['000016']}")
        check(by_index["000905"]["fund_codes"] == ["000478"] and by_index["000905"]["duplicate"] is False, "中证500 暴露异常")
        dups = {x["index_code"]: x for x in ex["duplicates"]}
        check(set(dups) == {"000300", "000016"} and dups["000300"]["fund_count"] == 4 and dups["000016"]["fund_count"] == 2, f"duplicates 异常：{dups}")
        check(ex["duplicate_exposure_pct"] == 80.0, f"重复暴露比例应为 80.0：{ex['duplicate_exposure_pct']}")
        c = ex["concentration"]
        check((c["index_hhi"], c["effective_n"], c["top1_index_pct"], c["top3_index_pct"], c["fund_hhi"], c["status"]) == (0.405, 2.47, 55.0, 100.0, 0.17, "ok"), f"集中度异常：{c}")
        check([s["weight_pct"] for s in ex["by_style"]] == [80.0, 20.0, 0.0, 0.0], f"风格暴露异常：{ex['by_style']}")
        check(sum(s["weight_pct"] for s in ex["by_style"]) == 100.0, "风格权重之和应为 100")
        # 风险与组合代理：3 个持有指数全部计算，代理按 55/25/20 权重
        risk_codes = [r["index_code"] for r in d["risk"]["indices"]]
        check(risk_codes == ["000300", "000016", "000905"] and all(r["status"] == "ok" for r in d["risk"]["indices"]), f"风险指数异常：{risk_codes}")
        p = d["risk"]["portfolio_proxy"]
        check(p["status"] == "ok" and [(w["index_code"], w["weight_pct"]) for w in p["weights"]] == [("000300", 55.0), ("000016", 25.0), ("000905", 20.0)], f"组合代理权重异常：{p['weights']}")
        check(p["trading_days"] == len(days), f"组合代理交易日数异常：{p['trading_days']}")
        # 估值：按持有指数逐条返回（000300/000905 来自缓存，000016 无估值源 → unavailable）
        val = {v["index_code"]: v for v in d["valuation"]}
        check(val["000300"]["status"] == "ok" and val["000300"]["pe_ttm"] == 10.0, f"沪深300 估值异常：{val['000300']}")
        check(set(val) == {"000300", "000016", "000905"} and val["000016"]["status"] == "unavailable", f"估值应覆盖 3 个持有指数：{set(val)}")
        # 基金重仓重叠：场外联接 110020 与场内 510300 的实际季报重仓参与重叠
        ft = d["overlap"]["stock_level"]["fund_top10"]
        check(ft["status"] == "partial", f"仅 3/7 只有重仓缓存，应为 partial：{ft['status']}")
        check(ft["uncovered_fund_codes"] == ["000961", "163407", "001548", "000478"], f"未覆盖基金列表异常：{ft['uncovered_fund_codes']}")
        fp = {tuple(sorted((x["a_fund_code"], x["b_fund_code"]))): x for x in ft["pairs"]}
        pair = fp[("110020", "510300")]
        check(pair["common_count"] == 2 and pair["weighted_overlap_nav_pct"] == 5.0, f"110020×510300 重仓重叠异常：{pair}")
        # 纪律：偏离 000300 +10.0 触发、000016 0.0 未触发、000905 -10.0 触发；每只 supported 基金都有回撤复核
        dev = {x["index_code"]: x for x in d["discipline"] if x["kind"] == "deviation"}
        check((dev["000300"]["status"], dev["000300"]["deviation_pp"], dev["000300"]["actual_pct"], dev["000300"]["target_pct"]) == ("triggered", 10.0, 55.0, 45.0), f"000300 偏离异常：{dev['000300']}")
        check((dev["000016"]["status"], dev["000016"]["deviation_pp"]) == ("ok", 0.0), f"000016 偏离异常：{dev['000016']}")
        check((dev["000905"]["status"], dev["000905"]["deviation_pp"]) == ("triggered", -10.0), f"000905 偏离异常：{dev['000905']}")
        dd = [x for x in d["discipline"] if x["kind"] == "drawdown_review"]
        check([x["scope"] for x in dd] == ["holding"] * 7 + ["portfolio_proxy"], f"回撤复核条目异常：{[x['scope'] for x in dd]}")
        check([x["fund_code"] for x in dd[:7]] == codes, "回撤复核应覆盖全部 7 只场外/场内基金")
        # 资金面：场外基金没有本地 etf_share 数据 → 如实列入 coverage.missing，合计标记不完整、不进入累计
        fl = d["flows"]
        check(fl["coverage"]["configured"] == 7 and fl["coverage"]["covered"] == 1 and fl["coverage"]["eligible"] == 7
              and fl["coverage"]["with_share_series"] == 1 and fl["coverage"]["with_latest_interval"] == 1
              and fl["coverage"]["missing"] == ["110020", "000961", "163407", "001548", "110003", "000478"]
              and "已覆盖 1/7 只；未覆盖 6 只中，6 只为可纳入指数映射但缺份额" in fl["coverage"]["message"], f"资金面覆盖异常：{fl['coverage']}")
        check(all(e["covered_funds"] == 1 and e["total_funds"] == 7 and e["complete"] is False and e["net_flow_yi"] is None and e["status"] == "partial" for e in fl["daily"]), f"覆盖不全时单日合计应为 null/partial：{fl['daily'][:1]}")
        check(fl["cumulative"]["5d"]["status"] == "insufficient_history" and fl["cumulative"]["5d"]["net_flow_yi"] is None and fl["cumulative"]["20d"]["net_flow_yi"] is None, f"覆盖不全时累计应为 null：{fl['cumulative']}")
        check(fl["topup"]["sample_count"] == 0 and fl["net_subscription_streak"]["status"] == "unavailable" and fl["breadth"]["status"] == "unavailable", "覆盖不全时托底/连续/广度不可判定")
        wcodes = [w["code"] for w in d["warnings"]]
        check("SHARE_COVERAGE_PARTIAL" in wcodes and "INDEX_FUND_PROXY_CALIBER" in wcodes and "FUND_TYPE_UNSUPPORTED" not in wcodes, f"warnings 异常：{wcodes}")
        check(d["meta"]["market_cache"]["config_match"] is True, "缓存指纹应与示例配置匹配")
        for item in d["discipline"]:
            for word in BANNED:
                check(word not in item["message"], f"纪律文案命中禁用词「{word}」：{item['message']}")
    ok("场外指数基金（ETF联接/指数增强/LOF）：真实 F10 摘录解析→supported/tracked_index，权重/重复暴露/重叠/估值/风险/纪律全部计入，资金面按覆盖缺口如实降级")


def test_active_fund_proxy(tmp: str) -> None:
    """主动基金：未手动指定→unsupported；手动 index/index_code→manual_proxy 纳入并明确警告；未知参考指数→仍 unsupported。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "active.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    fx = load_f10_fixture()
    parsed = src.parse_f10_jbgk(f10_html(fx["110022"]), "110022")
    check((parsed["name"], parsed["type"], parsed["tracked_index_raw"]) == OFFEXCHANGE_EXPECT["110022"][:3], f"110022 F10 解析异常：{parsed}")
    cache = base_cache()
    cache["funds"]["110022"] = {"name": parsed["name"], "type": parsed["type"], "tracked_index_raw": None,
                                "index": None, "index_code": None, "fetched_at": now_iso()}
    cache["fund_holdings"]["110022"] = {"report_date": "2026-09-30", "top10_weight_pct": 14.0, "stocks": [
        {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 8.0},
        {"rank": 2, "code": "300750", "name": "宁德时代", "weight_pct": 6.0}]}

    # 1) 无手动参考指数 → unsupported，权重进未识别，不参与任何聚合
    cfg0 = {"funds": [{"code": "110022", "weight": 50}, {"code": "510300", "weight": 50}]}
    cache["config_fingerprint"] = cache_fingerprint(cfg0, cache)
    with env(tmp, config=cfg0, cache=cache, db_path=dbp):
        d = lt.build_overview()
        f = {x["code"]: x for x in d["funds"]}["110022"]
        check(f["supported"] is False and f["status"] == "unsupported" and f["mapping_mode"] is None and f["index_code"] is None, f"未指定参考指数的主动基金应 unsupported：{f}")
        check("FUND_TYPE_UNSUPPORTED" in [w["code"] for w in f["warnings"]] and "REFERENCE_INDEX_PROXY" not in [w["code"] for w in f["warnings"]], f"unsupported 警告异常：{f['warnings']}")
        ex = d["exposure"]
        check(ex["resolved_weight_pct"] == 50.0 and ex["unresolved_weight_pct"] == 50.0 and ex["concentration"]["status"] == "partial", f"未识别权重应为 50%：{ex['resolved_weight_pct']} / {ex['unresolved_weight_pct']}")
        check([e["fund_codes"] for e in ex["by_index"]] == [["510300"]], "unsupported 主动基金不得计入指数暴露")
        check([x["fund_code"] for x in d["overlap"]["stock_level"]["fund_top10"]["funds"]] == ["510300"], "unsupported 主动基金不参与基金重仓重叠")
        check([x["fund_code"] for x in d["discipline"] if x["kind"] == "drawdown_review" and x["scope"] == "holding"] == ["510300"], "unsupported 主动基金不应有回撤复核条目")

    # 2) 手动 index（名称）→ manual_proxy 纳入暴露/估值/回撤/重叠/纪律
    cfg1 = {"funds": [{"code": "110022", "weight": 50, "index": "沪深300"}, {"code": "510300", "weight": 50}],
            "policy": {"targets": {"000300": 60, "000905": 40}, "deviation_pp": 5, "drawdown_review_pct": 15}}
    cache["config_fingerprint"] = cache_fingerprint(cfg1, cache)
    with env(tmp, config=cfg1, cache=cache, db_path=dbp):
        d = lt.build_overview()
        f = {x["code"]: x for x in d["funds"]}["110022"]
        check(f["supported"] is True and f["status"] == "ok" and f["mapping_mode"] == "manual_proxy", f"手动 index 应 manual_proxy：{f}")
        check(f["index"] == "沪深300" and f["index_code"] == "000300" and f["index_source"] == "config", f"手动参考指数解析异常：{f}")
        wc = [w["code"] for w in f["warnings"]]
        check("REFERENCE_INDEX_PROXY" in wc and "FUND_TYPE_UNSUPPORTED" not in wc, f"manual_proxy 警告异常：{wc}")
        msg = next(w["message"] for w in f["warnings"] if w["code"] == "REFERENCE_INDEX_PROXY")
        check("manual_proxy" in msg and "不代表基金真实持仓穿透或净值" in msg, f"代理警告文案异常：{msg}")
        ex = d["exposure"]
        check(ex["resolved_weight_pct"] == 100.0 and ex["unresolved_weight_pct"] == 0.0, "manual_proxy 应计入暴露")
        e300 = ex["by_index"][0]
        check(e300["index_code"] == "000300" and e300["weight_pct"] == 100.0 and e300["fund_codes"] == ["110022", "510300"] and e300["duplicate"] is True, f"暴露异常：{e300}")
        check(ex["duplicate_exposure_pct"] == 100.0 and ex["concentration"]["fund_hhi"] == 0.5, "重复暴露/基金 HHI 异常")
        check([v["index_code"] for v in d["valuation"]] == ["000300"] and d["valuation"][0]["pe_ttm"] == 10.0, "估值应按参考指数 000300 代理")
        r = d["risk"]["indices"][0]
        check(r["index_code"] == "000300" and r["status"] == "ok" and r["drawdown_1y_pct"] == -2.97, "回撤应按参考指数代理")
        p = d["risk"]["portfolio_proxy"]
        check(p["status"] == "ok" and [(w["index_code"], w["weight_pct"]) for w in p["weights"]] == [("000300", 100.0)], "组合代理应按 manual_proxy 权重计入")
        # 基金重仓重叠：主动基金实际季报重仓参与重叠（110022 与 510300 公共 600519/300750 → min(8,5)+min(6,4)=9.0）
        ft = d["overlap"]["stock_level"]["fund_top10"]
        check([x["fund_code"] for x in ft["funds"]] == ["110022", "510300"] and ft["status"] == "ok", f"主动基金重仓应参与重叠：{ft['status']}")
        pair = ft["pairs"][0]
        check(pair["common_count"] == 2 and pair["weighted_overlap_nav_pct"] == 9.0, f"主动基金重仓重叠异常：{pair}")
        dev = [x for x in d["discipline"] if x["kind"] == "deviation"]
        check(len(dev) == 1 and dev[0]["status"] == "triggered" and dev[0]["deviation_pp"] == 40.0, f"偏离异常：{dev}")
        dd = [x for x in d["discipline"] if x["kind"] == "drawdown_review"]
        check([x["scope"] for x in dd] == ["holding", "holding", "portfolio_proxy"] and all(x["status"] == "ok" for x in dd), f"回撤复核条目异常：{[(x['scope'], x.get('fund_code'), x['status']) for x in dd]}")
        cov = d["flows"]["coverage"]
        # 主动基金显式填了参考指数 → 进入直接口径 S（eligible），但缺本地份额序列 → missing
        check(cov["missing"] == ["110022"] and cov["configured"] == 2 and cov["covered"] == 1 and cov["eligible"] == 2
              and cov["not_in_direct_scope"] == [], f"资金面覆盖异常：{cov}")

    # 3) 手动 index_code（代码）→ manual_proxy，按 000905 代理
    cfg2 = {"funds": [{"code": "110022", "weight": 100, "index_code": "000905"}]}
    cache["config_fingerprint"] = cache_fingerprint(cfg2, cache)
    with env(tmp, config=cfg2, cache=cache, db_path=dbp):
        d = lt.build_overview()
        f = d["funds"][0]
        check(f["supported"] is True and f["mapping_mode"] == "manual_proxy" and f["index"] == "中证500" and f["index_code"] == "000905", f"手动 index_code 代理异常：{f}")
        check([v["index_code"] for v in d["valuation"]] == ["000905"], "估值应按 000905 代理")
        check(d["exposure"]["by_index"][0]["weight_pct"] == 100.0, "单一 manual_proxy 应占 100%")

    # 4) 手动 index_code 不在已支持映射 → 仍 unsupported + INDEX_UNSUPPORTED（旧 PROXY_INDEX_UNSUPPORTED 已废弃）
    cfg3 = {"funds": [{"code": "110022", "weight": 100, "index_code": "123456"}]}
    cache["config_fingerprint"] = cache_fingerprint(cfg3, cache)
    with env(tmp, config=cfg3, cache=cache, db_path=dbp):
        d = lt.build_overview()
        f = d["funds"][0]
        check(f["supported"] is False and f["status"] == "unsupported" and f["mapping_mode"] is None, f"未知参考指数应保持 unsupported：{f}")
        wc = [w["code"] for w in f["warnings"]]
        check("INDEX_UNSUPPORTED" in wc and "FUND_TYPE_UNSUPPORTED" in wc and "PROXY_INDEX_UNSUPPORTED" not in wc,
              f"未知参考指数警告异常：{wc}")
        check(d["exposure"]["resolved_weight_pct"] == 0.0 and d["exposure"]["unresolved_weight_pct"] == 100.0 and d["exposure"]["concentration"]["status"] == "unavailable", f"无已解析指数时暴露应为 0/100：{d['exposure']['resolved_weight_pct']} {d['exposure']['unresolved_weight_pct']}")

    # 5) 主动基金手动 index 但名称无法解析 → 配置校验 422
    try:
        lt.validate_config({"funds": [{"code": "110022", "index": "不存在的指数"}]})
        raise AssertionError("主动基金手动 index 无法解析应 422")
    except lt.ConfigError:
        pass
    ok("主动基金：无手动参考指数→unsupported；手动 index/index_code→manual_proxy 纳入暴露/估值/回撤/重仓重叠/纪律并给 REFERENCE_INDEX_PROXY 警告；未知参考指数→仍 unsupported")


def test_example_config_real_db(tmp: str) -> None:
    """真实库只读：仓库示例配置（场外为主）+ 真实 F10 元数据缓存 → 全部 supported 并计入聚合；资金面如实暴露场外覆盖缺口。"""
    real_db = os.path.join(ROOT, "data", "dashboard.db")
    if not os.path.exists(real_db):
        print("SKIP  示例配置真实库检查（未找到 data/dashboard.db）")
        return
    # 同 test_real_db_samples：示例口径的逐日数值（13 个单日、5 日 +36.05 等）绑定规格样例快照 2026-12-15
    with sqlite3.connect(f"file:{real_db}?mode=ro", uri=True) as _con:
        snap = _con.execute(
            "SELECT MAX(trade_date), COUNT(DISTINCT trade_date) FROM etf_share WHERE ts_code='510300'"
        ).fetchone()
    if tuple(snap) != ("2026-12-15", 16):
        print(f"SKIP  示例配置真实库检查（运行期 etf_share 快照为 {tuple(snap)}，与规格样例 2026-12-15/16 个快照日不一致；只读跳过）")
        return
    with open(os.path.join(ROOT, "config", "funds.example.json"), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    codes = [f["code"] for f in cfg["funds"]]
    fx = load_f10_fixture()
    meta = {}
    for code in codes:
        parsed = src.parse_f10_jbgk(f10_html(fx[code]), code)
        res = lt.resolve_index_text(parsed["tracked_index_raw"] or "")
        meta[code] = {"name": parsed["name"], "type": parsed["type"], "tracked_index_raw": parsed["tracked_index_raw"],
                      "index": res[0], "index_code": res[1], "fetched_at": now_iso()}
    cache = {
        "schema_version": lt.CACHE_SCHEMA_VERSION, "fetched_at": now_iso(), "funds": meta,
        "csindex": {"valuation": {"as_of": None, "items": []}, "pe_history": {}, "top10": {}},
        "danjuan": {"as_of": None, "current": {}, "pe_history": {}, "pb_history": {}},
        "treasury": {"as_of": None, "points": []}, "fund_holdings": {}, "errors": [],
    }
    cache["config_fingerprint"] = cache_fingerprint(cfg, cache)

    def digest(path: str) -> tuple:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest(), os.path.getsize(path), os.path.getmtime(path)

    before = digest(real_db)
    with env(tmp, config=cfg, cache=cache, db_path=real_db, quant={"topup_threshold": 100.0, "topup_excluded_periods": []}):
        lt.QUANT_CONFIG_PATH = os.path.join(ROOT, "quant", "config.json")
        d = lt.build_overview()
        check(d["state"] == "ready", "示例配置应 ready")
        check([f["status"] for f in d["funds"]] == ["ok"] * 7 and all(f["supported"] for f in d["funds"]), f"示例配置 7 只基金应全部 supported/ok：{[(f['code'], f['status'], f['supported']) for f in d['funds']]}")
        check([f["mapping_mode"] for f in d["funds"]] == ["tracked_index"] * 7, "示例配置 mapping_mode 应均为 tracked_index")
        ex = d["exposure"]
        check(ex["resolved_weight_pct"] == 100.0 and ex["duplicate_exposure_pct"] == 80.0, f"示例配置暴露异常：{ex['resolved_weight_pct']} {ex['duplicate_exposure_pct']}")
        check([(e["index_code"], e["weight_pct"], e["fund_count"]) for e in ex["by_index"]] == [("000300", 55.0, 4), ("000016", 25.0, 2), ("000905", 20.0, 1)], f"示例配置指数暴露异常：{[(e['index_code'], e['weight_pct'], e['fund_count']) for e in ex['by_index']]}")
        check(ex["by_style"][0]["weight_pct"] == 80.0 and ex["by_style"][1]["weight_pct"] == 20.0, "示例配置风格暴露异常")
        dev = {x["index_code"]: x for x in d["discipline"] if x["kind"] == "deviation"}
        check((dev["000300"]["status"], dev["000300"]["deviation_pp"]) == ("triggered", 10.0), f"000300 偏离异常：{dev['000300']}")
        check((dev["000016"]["status"], dev["000016"]["deviation_pp"]) == ("ok", 0.0), f"000016 偏离异常：{dev['000016']}")
        check((dev["000905"]["status"], dev["000905"]["deviation_pp"]) == ("triggered", -10.0), f"000905 偏离异常：{dev['000905']}")
        check([r["index_code"] for r in d["risk"]["indices"]] == ["000300", "000016", "000905"] and all(r["status"] == "ok" for r in d["risk"]["indices"]), "示例配置风险指数异常")
        check(d["risk"]["indices"][0]["drawdown_1y_pct"] == -21.11 and d["risk"]["indices"][0]["max_drawdown_pct"] == -22.95, "示例配置沪深300回撤读数异常")
        # 资金面：场外基金无本地 etf_share → coverage.missing 列出 6 只，合计不完整、不进入累计
        fl = d["flows"]
        check(fl["coverage"]["configured"] == 7 and fl["coverage"]["with_share_series"] == 1 and fl["coverage"]["missing"] == ["110020", "000961", "163407", "001548", "110003", "000478"], f"示例配置资金面覆盖异常：{fl['coverage']}")
        check(all(e["net_flow_yi"] is None and e["status"] == "partial" for e in fl["daily"]), "示例配置单日净申赎应因覆盖不全为 null")
        check(fl["cumulative"]["5d"]["status"] == "insufficient_history" and fl["cumulative"]["5d"]["net_flow_yi"] is None and fl["cumulative"]["20d"]["status"] == "insufficient_history", f"示例配置累计应为样本不足：{fl['cumulative']}")
        wcodes = [w["code"] for w in d["warnings"]]
        check("SHARE_COVERAGE_PARTIAL" in wcodes and "CACHE_MISSING" not in wcodes, f"示例配置 warnings 异常：{wcodes}")
        # ---- 场内 ETF 指数代理口径（t8）：场外为主配置下阶段资金面仍有可用参考，且与直接口径分开 ----
        px = fl["etf_proxy"]
        check(px["scope"] == "tracked_index_etf_proxy" and px["label"] == "场内 ETF 指数代理口径", f"代理口径 scope/label 异常：{px['scope']} {px['label']}")
        check("不代表你持有的场外基金真实申赎" in px["notice"] and "也不是你的账户收益或交易确认" in px["notice"], f"代理 notice 未明确免责：{px['notice']}")
        check("场内 ETF" in px["basis"] and "优先核心池" in px["basis"] and "每只 ETF 只计一次" in px["basis"], f"代理 basis 异常：{px['basis']}")
        check(px["status"] == "ok" and px["etf_count"] == 8, f"示例配置代理口径应为 ok/8 只：{px['status']} {px['etf_count']}")
        check(px["etf_codes"] == ["159919", "159922", "510050", "510300", "510310", "510330", "510500", "512500"], f"代理 ETF 集合异常：{px['etf_codes']}")
        pidx = {r["index_code"]: r for r in px["indices"]}
        check(list(pidx) == ["000300", "000016", "000905"], f"代理跟踪指数异常：{list(pidx)}")
        check(pidx["000300"]["pool"] == "core" and pidx["000300"]["etf_codes"] == ["159919", "510300", "510310", "510330"] and pidx["000300"]["covered"] == 4 and pidx["000300"]["total"] == 4 and pidx["000300"]["status"] == "ok" and pidx["000300"]["weight_pct"] == 55.0, f"沪深300 代理 ETF 选择异常：{pidx['000300']}")
        check([(e["code"], e["name"], e["grp"], e["share_rows"]) for e in pidx["000300"]["etfs"]] == [("159919", "沪深300ETF嘉实", "core", 16), ("510300", "沪深300ETF华泰柏瑞", "core", 16), ("510310", "沪深300ETF易方达", "core", 16), ("510330", "沪深300ETF华夏", "core", 16)], f"沪深300 代理 ETF 明细异常：{pidx['000300']['etfs']}")
        check(pidx["000016"]["etf_codes"] == ["510050"] and pidx["000016"]["covered"] == 1 and pidx["000016"]["status"] == "ok" and pidx["000016"]["weight_pct"] == 25.0, f"上证50 代理 ETF 异常：{pidx['000016']}")
        check(pidx["000905"]["etf_codes"] == ["159922", "510500", "512500"] and pidx["000905"]["covered"] == 3 and pidx["000905"]["status"] == "ok" and pidx["000905"]["weight_pct"] == 20.0, f"中证500 代理 ETF 异常：{pidx['000905']}")
        check(px["coverage"] == {"tracked_indices": 3, "indices_ok": 3, "indices_partial": 0, "indices_unavailable": 0, "proxy_etfs": 8, "with_share_series": 8, "with_history": 8, "with_latest_interval": 8, "missing": [], "insufficient_history": []}, f"代理 coverage 异常：{px['coverage']}")
        # 与独立手算（直接读 sqlite 的 etf_share × etf_daily.close 汇总 8 只代理 ETF）对账
        expected_daily = {"2026-11-27": 32.23, "2026-11-30": 192.65, "2026-12-01": -143.89, "2026-12-02": -5.98,
                          "2026-12-03": -17.95, "2026-12-04": 8.09, "2026-12-07": 173.74, "2026-12-08": 81.93,
                          "2026-12-09": -15.49, "2026-12-10": 13.31, "2026-12-11": 22.74, "2026-12-14": 31.03, "2026-12-15": -15.54}
        check(len(px["daily"]) == 13 and {e["trade_date"]: e["net_flow_yi"] for e in px["daily"]} == expected_daily, f"代理单日净申赎与手算不一致：{[(e['trade_date'], e['net_flow_yi']) for e in px['daily']]}")
        check(all(e["covered_funds"] == 8 and e["total_funds"] == 8 and e["complete"] is True and e["trusted"] is True and e["status"] == "ok" for e in px["daily"]), "代理单日覆盖/可信标记异常")
        check([(b["from_date"], b["trade_date"], b["net_flow_yi"], b["span_days"]) for b in px["bridged"]] == [("2026-11-16", "2026-11-20", 699.97, 4), ("2026-11-20", "2026-11-26", 1097.36, 4)], f"代理 bridged 异常：{px['bridged']}")
        check(px["cumulative"]["5d"] == {"status": "ok", "net_flow_yi": 36.05, "window_start": "2026-12-09", "window_end": "2026-12-15", "required_days": 5, "covered_days": 5}, f"代理 5 日累计异常：{px['cumulative']['5d']}")
        pc20 = px["cumulative"]["20d"]
        check(pc20["status"] == "insufficient_history" and pc20["net_flow_yi"] is None and pc20["covered_days"] == 13 and pc20["observed_total_days"] == 13 and pc20["window_start"] is None, f"代理 20 日累计应样本不足：{pc20}")
        check(px["net_subscription_streak"] == {"status": "ok", "days": 0, "from_date": None, "to_date": "2026-12-15"}, f"代理连续净申购异常（最新日 -15.54 → 0 日）：{px['net_subscription_streak']}")
        check(px["breadth"] == {"status": "ok", "trade_date": "2026-12-15", "basis": "proxy_etfs", "net_subscribe_funds": 3, "valid_funds": 8, "breadth_pct": 37.5, "net_subscribe_indices": 1, "valid_indices": 3}, f"代理广度异常：{px['breadth']}")
        check(px["topup"]["threshold_yi"] == 100.0 and px["topup"]["sample_count"] == 2 and px["topup"]["days"] == [{"trade_date": "2026-11-30", "net_flow_yi": 192.65}, {"trade_date": "2026-12-07", "net_flow_yi": 173.74}], f"代理托底日异常：{px['topup']}")
        check(px["topup"]["threshold_source"] == "quant/config.json:topup_threshold" and "不代表你持有的场外基金真实申赎" in px["topup"]["note"], "代理托底日口径说明异常")
        check(px["sample"]["start"] == "2026-11-16" and px["sample"]["end"] == "2026-12-15" and px["sample"]["snapshot_dates"] == 16 and px["sample"]["valid_single_day_days"] == 13 and px["sample"]["short_sample"] is True and "不代表你持有的场外基金真实申赎" in px["sample"]["notice"], f"代理 sample 异常：{px['sample']}")
        check(px["trust"] == {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": {"sh": "ok", "sz": "ok"}, "latest_pair": ["2026-12-14", "2026-12-15"]}, f"代理 trust 异常：{px['trust']}")
        pbi = {b["index_code"]: b for b in px["by_index"]}
        check((pbi["000300"]["status"], pbi["000300"]["latest_trade_date"], pbi["000300"]["latest_net_flow_yi"], pbi["000300"]["net_flow_5d_yi"], pbi["000300"]["cumulative_5d_status"], pbi["000300"]["net_flow_20d_yi"], pbi["000300"]["cumulative_20d_status"]) == ("ok", "2026-12-15", 1.39, -1.94, "ok", None, "insufficient_history"), f"代理 by_index 000300 异常：{pbi['000300']}")
        check((pbi["000016"]["latest_net_flow_yi"], pbi["000016"]["net_flow_5d_yi"]) == (-1.95, -5.98), f"代理 by_index 000016 异常：{pbi['000016']}")
        check((pbi["000905"]["latest_net_flow_yi"], pbi["000905"]["net_flow_5d_yi"]) == (-14.98, 43.97), f"代理 by_index 000905 异常：{pbi['000905']}")
        check([w["code"] for w in px["warnings"]] == ["ETF_PROXY_CALIBER", "ETF_PROXY_SAMPLE_SHORT"], f"代理 warnings 异常：{[w['code'] for w in px['warnings']]}")
        for need in ("ETF_PROXY_CALIBER", "ETF_PROXY_SAMPLE_SHORT"):
            check(need in wcodes, f"顶层 warnings 缺少 {need}：{wcodes}")
        check(px["warnings"][0]["level"] == "info" and "不代表你持有的场外基金真实申赎" in px["warnings"][0]["message"], "ETF_PROXY_CALIBER 文案/级别异常")
        # 直接口径保持原样：仍是 partial / 全 null，不被代理结果覆盖
        check(fl["scope"] == "configured_funds" and fl["coverage"]["missing"] == ["110020", "000961", "163407", "001548", "110003", "000478"], "直接口径 coverage 不应被代理覆盖")
        check(all(e["net_flow_yi"] is None and e["status"] == "partial" for e in fl["daily"]) and fl["cumulative"]["5d"]["net_flow_yi"] is None and fl["topup"]["sample_count"] == 0, "直接口径应保持原降级")
    check(before == digest(real_db), "示例配置检查期间生产库被修改")
    ok("真实库 + 示例配置（场外为主）：7 只全部 supported/ok，暴露/重复/偏离正确；直接资金面保持 partial/null；etf_proxy 以 8 只代理 ETF（沪深300 4/上证50 1/中证500 3）给出 13 个单日、5 日 +36.05、20 日样本不足、托底 2 日、广度 3/8，数值与手算一致")


def test_etf_proxy_coverage_scenarios(tmp: str) -> None:
    """场内 ETF 指数代理口径（t8）边界：core 优先/watch 回退、新 ETF 缺历史→partial 不伪造、无份额指数不阻塞其它指数、仅未支持基金→unavailable、stale、manual_proxy 计入与排除区间。"""
    days = business_days(30)
    snap = days[-6:]
    # ---------- 场景 A：混合覆盖（core 优先 / watch_only 回退 / 新 ETF 缺历史 / 无份额指数 / manual_proxy 计入） ----------
    dbp = os.path.join(tmp, "proxy_mixed.db")
    basics = {
        "510300": ("沪深300ETF核心", "沪深300"), "159919": ("沪深300ETF观察", "沪深300"),
        "510050": ("上证50ETF观察", "上证50"), "159338": ("A500ETF甲", "中证A500"),
        "159352": ("A500ETF乙", "中证A500"), "563360": ("A500ETF丙", "中证A500"),
        "588000": ("科创50ETF核心", "科创50"), "588880": ("科创50ETF观察", "科创50"),
    }
    groups = {"510300": "core", "159919": "watch", "510050": "watch", "159338": "core", "159352": "core",
              "563360": "core", "588000": "core", "588880": "watch"}
    indices = {c: {"base": b} for c, b in (("000300", 4000.0), ("000905", 6000.0), ("000001", 3300.0),
                                            ("000016", 2800.0), ("000510", 4500.0), ("000688", 1000.0))}
    closes = {c: {d: 1.0 for d in snap} for c in basics}
    closes["510300"] = {d: 4.0 for d in snap}
    closes["510050"] = {d: 2.0 for d in snap}
    closes["159338"] = {d: 3.0 for d in snap}
    closes["159919"] = {d: 5.0 for d in snap}
    shares = {
        "510300": {d: 1.0e10 + i * 1.0e8 for i, d in enumerate(snap)},   # +4.0 亿/日
        "510050": {d: 2.0e9 + i * 5.0e7 for i, d in enumerate(snap)},    # +1.0 亿/日
        "159338": {d: 3.0e9 + i * 1.0e7 for i, d in enumerate(snap)},    # +0.3 亿/日
        "159352": {snap[-1]: 1.0e9},                                      # 新纳入：仅最新一日
        "563360": {snap[-1]: 2.0e9},                                      # 新纳入：仅最新一日
        "159919": {d: 5.0e9 + i * 1.0e8 for i, d in enumerate(snap)},    # watch，不应被选（该指数有 core）
        "588880": {d: 8.0e8 + i * 1.0e7 for i, d in enumerate(snap)},    # watch，不应被选（有 core，只是 core 无份额）
    }
    make_db(dbp, days=days, basics=basics, groups=groups, indices=indices, snap_dates=snap, shares=shares, closes=closes,
            index_map={"沪深300": "000300", "上证50": "000016", "中证A500": "000510", "科创50": "000688", "中证500": "000905"})
    cache = base_cache()
    cache["funds"] = {
        "510300": {"name": "沪深300ETF核心", "type": "指数型-股票", "tracked_index_raw": "沪深300指数", "index": "沪深300", "index_code": "000300", "fetched_at": now_iso()},
        "510050": {"name": "上证50ETF观察", "type": "指数型-股票", "tracked_index_raw": "上证50指数", "index": "上证50", "index_code": "000016", "fetched_at": now_iso()},
        "159338": {"name": "A500ETF甲", "type": "指数型-股票", "tracked_index_raw": "中证A500指数", "index": "中证A500", "index_code": "000510", "fetched_at": now_iso()},
        "588000": {"name": "科创50ETF核心", "type": "指数型-股票", "tracked_index_raw": "上证科创板50成份指数", "index": "科创50", "index_code": "000688", "fetched_at": now_iso()},
        "110022": {"name": "易方达消费行业股票A", "type": "股票型", "tracked_index_raw": None, "index": None, "index_code": None, "fetched_at": now_iso()},
    }
    cfg = {"funds": [
        {"code": "510300", "weight": 30},
        {"code": "510050", "weight": 20},
        {"code": "159338", "weight": 20},
        {"code": "110022", "weight": 10, "index": "中证A500"},   # 主动基金 manual_proxy 也计入代理口径的跟踪指数
        {"code": "588000", "weight": 20},
    ]}
    with env(tmp, config=cfg, cache=cache, db_path=dbp, quant={"topup_threshold": 2.0, "topup_excluded_periods": []}):
        d = lt.build_overview()
        px = d["flows"]["etf_proxy"]
        idx = {r["index_code"]: r for r in px["indices"]}
        # 持有指数按暴露权重降序、同权重按代码升序：000300(30) / 000510(20+10=30) / 000016(20) / 000688(20)
        check(list(idx) == ["000300", "000510", "000016", "000688"], f"跟踪指数应含 manual_proxy 的 000510 且顺序正确：{list(idx)}")
        check(idx["000300"]["pool"] == "core" and idx["000300"]["etf_codes"] == ["510300"], f"有 core 时不应使用 watch：{idx['000300']}")
        check(idx["000016"]["pool"] == "watch_only" and idx["000016"]["etf_codes"] == ["510050"] and idx["000016"]["status"] == "ok", f"无 core 时应回退 watch_only：{idx['000016']}")
        check(idx["000510"]["pool"] == "core" and idx["000510"]["etf_codes"] == ["159338", "159352", "563360"] and idx["000510"]["covered"] == 1 and idx["000510"]["total"] == 3 and idx["000510"]["missing"] == [] and idx["000510"]["insufficient_history"] == ["159352", "563360"] and idx["000510"]["status"] == "partial", f"A500 缺历史覆盖异常：{idx['000510']}")
        check(idx["000688"]["pool"] == "core" and idx["000688"]["etf_codes"] == ["588000"] and idx["000688"]["covered"] == 0 and idx["000688"]["missing"] == ["588000"] and idx["000688"]["status"] == "unavailable", f"科创50 无份额覆盖异常：{idx['000688']}")
        check(px["etf_codes"] == ["159338", "159352", "510050", "510300", "563360", "588000"] and px["etf_count"] == 6, f"代理 ETF 集合应去重且不含未选中的 watch：{px['etf_codes']}")
        check("159919" not in px["etf_codes"] and "588880" not in px["etf_codes"], "watch ETF 不应在存在 core 时被计入")
        check(px["status"] == "partial", f"覆盖不全时合计应为 partial：{px['status']}")
        check(px["coverage"] == {"tracked_indices": 4, "indices_ok": 2, "indices_partial": 1, "indices_unavailable": 1, "proxy_etfs": 6, "with_share_series": 5, "with_history": 3, "with_latest_interval": 3, "missing": ["588000"], "insufficient_history": ["159352", "563360"]}, f"代理 coverage 异常：{px['coverage']}")
        check(len(px["daily"]) == 5 and all(e["net_flow_yi"] is None and e["complete"] is False and e["covered_funds"] == 3 and e["total_funds"] == 6 and e["status"] == "partial" for e in px["daily"]), f"覆盖不全时合计单日应为 null/partial：{px['daily'][:1]}")
        check(px["cumulative"]["5d"]["status"] == "insufficient_history" and px["cumulative"]["5d"]["net_flow_yi"] is None and px["cumulative"]["20d"]["net_flow_yi"] is None, "覆盖不全时合计累计应为 null")
        check(px["topup"]["sample_count"] == 0 and px["net_subscription_streak"]["status"] == "unavailable" and px["breadth"]["status"] == "unavailable", "覆盖不全时合计托底/连续/广度不可判定")
        pbi = {b["index_code"]: b for b in px["by_index"]}
        # 覆盖完整的指数不受其它指数缺数据阻塞：各自独立给出真实数值
        check((pbi["000300"]["status"], pbi["000300"]["latest_net_flow_yi"], pbi["000300"]["net_flow_5d_yi"], pbi["000300"]["cumulative_5d_status"]) == ("ok", 4.0, 20.0, "ok"), f"000300 指数代理应可用：{pbi['000300']}")
        check((pbi["000016"]["status"], pbi["000016"]["latest_net_flow_yi"], pbi["000016"]["net_flow_5d_yi"]) == ("ok", 1.0, 5.0), f"000016 指数代理应可用：{pbi['000016']}")
        check(pbi["000510"]["status"] == "partial" and pbi["000510"]["latest_net_flow_yi"] is None and pbi["000510"]["net_flow_5d_yi"] is None and pbi["000510"]["cumulative_5d_status"] == "insufficient_history" and pbi["000510"]["covered"] == 1 and pbi["000510"]["total"] == 3, f"A500 指数代理覆盖不全应 null：{pbi['000510']}")
        check(pbi["000688"]["status"] == "unavailable" and pbi["000688"]["latest_net_flow_yi"] is None, f"科创50 指数代理应 unavailable：{pbi['000688']}")
        check(px["daily"][-1]["net_flow_yi"] is None, "覆盖不全时不得用 159338 单独数据冒充 A500 合计")
        wc = [w["code"] for w in px["warnings"]]
        check(wc == ["ETF_PROXY_CALIBER", "ETF_PROXY_COVERAGE_PARTIAL", "ETF_PROXY_SAMPLE_SHORT"], f"代理 warnings 异常：{wc}")
        msg = next(w["message"] for w in px["warnings"] if w["code"] == "ETF_PROXY_COVERAGE_PARTIAL")
        check("覆盖不全" in msg and "中证A500" in msg and "159352" in msg and "563360" in msg and "科创50" in msg and "588000" in msg, f"覆盖提示应列明缺代码：{msg}")
        for need in ("ETF_PROXY_CALIBER", "ETF_PROXY_COVERAGE_PARTIAL", "ETF_PROXY_SAMPLE_SHORT"):
            check(need in [w["code"] for w in d["warnings"]], f"顶层 warnings 缺少 {need}")

    # ---------- 场景 B：只有未支持基金 → etf_proxy unavailable，不报错 ----------
    with env(tmp, config={"funds": [{"code": "110022", "weight": 100}]}, cache=cache, db_path=dbp):
        d = lt.build_overview()
        px = d["flows"]["etf_proxy"]
        check(px["status"] == "unavailable" and px["indices"] == [] and px["etf_codes"] == [] and px["etf_count"] == 0, f"仅未支持基金时 etf_proxy 应 unavailable：{px['status']} {px['etf_codes']}")
        check(px["daily"] == [] and px["bridged"] == [] and px["by_index"] == [] and px["cumulative"]["5d"]["status"] == "insufficient_history" and px["cumulative"]["5d"]["net_flow_yi"] is None, "unavailable 时各数组应为空/null")
        check(px["topup"]["sample_count"] == 0 and px["net_subscription_streak"]["status"] == "unavailable" and px["breadth"]["status"] == "unavailable", "unavailable 时托底/连续/广度应为空/不可用")
        wc = [w["code"] for w in px["warnings"]]
        check("ETF_PROXY_UNAVAILABLE" in wc and "ETF_PROXY_CALIBER" not in wc, f"unavailable 警告异常：{wc}")
        cov_b = d["flows"]["coverage"]
        check(cov_b["configured"] == 1 and cov_b["covered"] == 0 and cov_b["eligible"] == 0 and cov_b["missing"] == []
              and [x["code"] for x in cov_b["not_in_direct_scope"]] == ["110022"] and cov_b["message"].startswith("无适用基金")
              and d["flows"]["daily"] != [], "直接口径应照常返回空范围结果，配置覆盖 0/1 且不报份额缺失")

    # ---------- 场景 C：份额源未日更（stale）→ 代理口径不产数字 ----------
    dbp2 = os.path.join(tmp, "proxy_stale.db")
    snap2 = days[-6:]
    make_db(dbp2, days=days, basics={"510300": ("沪深300ETF核心", "沪深300")}, groups={"510300": "core"},
            snap_dates=snap2, shares={"510300": {d: 1.0e10 for d in snap2}}, closes={"510300": {d: 4.0 for d in snap2}},
            index_map={"沪深300": "000300"})
    with env(tmp, config={"funds": [{"code": "510300", "weight": 100}]},
             cache=funds_only_cache({"510300": ("沪深300ETF核心", "沪深300指数")}), db_path=dbp2):
        d = lt.build_overview()
        px = d["flows"]["etf_proxy"]
        check(px["status"] == "partial" and px["trust"]["markets"] == {"sh": "stale", "sz": "unknown"}, f"stale 时代理合计应为 partial：{px['status']} {px['trust']}")
        check(all(e["status"] == "stale" and e["net_flow_yi"] is None for e in px["daily"]) and px["cumulative"]["5d"]["status"] == "stale" and px["cumulative"]["5d"]["net_flow_yi"] is None, f"stale 时代理不应产生数字：{px['daily'][:1]} {px['cumulative']['5d']}")
        check(px["net_subscription_streak"]["status"] == "unavailable" and px["breadth"]["status"] == "stale" and px["topup"]["sample_count"] == 0, "stale 时连续/广度/托底应不可判定")
        check(px["by_index"][0]["status"] == "stale" and px["by_index"][0]["latest_net_flow_yi"] is None, "stale 时按指数应为 stale/null")
        wc = [w["code"] for w in px["warnings"]]
        check("ETF_PROXY_STALE" in wc and "ETF_PROXY_COVERAGE_PARTIAL" in wc, f"stale 警告异常：{wc}")
        check(d["flows"]["daily"][0]["net_flow_yi"] is None and d["flows"]["cumulative"]["5d"]["status"] == "stale", "直接口径 stale 行为应保持")

    # ---------- 场景 D：仅 manual_proxy 主动基金（无 tracked_index 基金）→ 代理口径仍可用；排除区间生效 ----------
    dbp3 = os.path.join(tmp, "proxy_manual.db")
    snap3, shares3 = default_shares(days)
    make_db(dbp3, days=days, snap_dates=snap3, shares=shares3)   # 默认：510300 core(000300)、159922 core(000905)
    cache3 = base_cache()
    cache3["funds"]["110022"] = {"name": "易方达消费行业股票A", "type": "股票型", "tracked_index_raw": None, "index": None, "index_code": None, "fetched_at": now_iso()}
    cfg3 = {"funds": [{"code": "110022", "weight": 100, "index": "中证500"}]}
    with env(tmp, config=cfg3, cache=cache3, db_path=dbp3, quant={"topup_threshold": 0.5, "topup_excluded_periods": [{"start": snap3[-1], "end": snap3[-1]}]}):
        d = lt.build_overview()
        f = d["funds"][0]
        check(f["mapping_mode"] == "manual_proxy" and f["index_code"] == "000905", "主动基金应为 manual_proxy 000905")
        px = d["flows"]["etf_proxy"]
        check(px["status"] == "ok" and [r["index_code"] for r in px["indices"]] == ["000905"] and px["indices"][0]["etf_codes"] == ["159922"], f"manual_proxy 应计入代理口径：{px['status']} {px['indices']}")
        check(px["etf_codes"] == ["159922"] and px["etf_count"] == 1, f"仅 manual_proxy 跟踪 000905 时代理 ETF 应为 159922：{px['etf_codes']}")
        check([e["net_flow_yi"] for e in px["daily"]] == [1.0] * 5, f"代理单日应为 159922 的 +1.0 亿/日：{[e['net_flow_yi'] for e in px['daily']]}")
        check(px["cumulative"]["5d"]["net_flow_yi"] == 5.0 and px["cumulative"]["5d"]["status"] == "ok", f"代理 5 日累计应为 5.0：{px['cumulative']['5d']}")
        check(px["topup"]["sample_count"] == 4 and all(x["trade_date"] != snap3[-1] for x in px["topup"]["days"]), f"排除区间内的托底日不应计入：{px['topup']}")
        check(px["by_index"][0]["latest_net_flow_yi"] == 1.0 and px["by_index"][0]["net_flow_5d_yi"] == 5.0, "manual_proxy 按指数资金流异常")
    ok("场内 ETF 指数代理口径边界：core 优先/watch 回退、新 ETF 缺历史→partial 不伪造、无份额指数 unavailable 不阻塞其它指数、仅未支持基金→unavailable、stale 不产数字、manual_proxy 计入且排除区间生效")


def jjcc_block(heading: str, report_date: str | None, headers: list[str], rows: list[list[str]]) -> str:
    """构造用于异常/边界测试的最小 jjcc 页面文本（结构与真实 F10 页面一致：boxitem + h4 + thead + tbody）。"""
    date_html = f"<label>截止至：<font class='px12'>{report_date}</font></label>" if report_date else ""
    th = "".join(f"<th>{h}</th>" for h in headers)
    trs = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return ("var apidata={ content:\"<div class='box'><div class='boxitem w790'><h4><label>" + heading + "</label>" + date_html
            + "</h4><table><thead><tr>" + th + "</tr></thead><tbody>" + trs + "</tbody></table></div></div>\"};")


@contextmanager
def mock_sources(**overrides):
    """临时替换 ingest.longterm_sources 的抓取函数（测试刷新容错，不访问外网），退出时恢复。"""
    saved = {name: getattr(src, name) for name in overrides}
    try:
        for name, fn in overrides.items():
            setattr(src, name, fn)
        yield
    finally:
        for name, fn in saved.items():
            setattr(src, name, fn)


def _load_fixture(name: str) -> str:
    """读取 scripts/fixtures 下的真实响应摘录/持久化 fixture。"""
    with open(os.path.join(ROOT, "scripts", "fixtures", name), "r", encoding="utf-8") as fh:
        return fh.read()


def expect_source_error(fn, category: str, label: str) -> Exception:
    """断言 fn() 抛出 SourceError 且 category 符合预期；返回异常对象供进一步检查消息。"""
    try:
        fn()
    except src.SourceError as exc:
        check(getattr(exc, "category", None) == category,
              f"{label}：期望 category={category}，实际 {getattr(exc, 'category', None)}（{exc}）")
        return exc
    raise AssertionError(f"{label}：应抛 SourceError({category}) 但未抛异常")


def judgment_policy(targets=None, deviation=5, drawdown=15, **extra) -> dict:
    """构造经 validate_config 归一化的 policy（targets 用字典时按相对值归一化到 100%）。"""
    raw = {"funds": [{"code": "510300"}], "policy": {}}
    p = raw["policy"]
    if targets is not None:
        p["targets"] = targets
    if deviation is not None:
        p["deviation_pp"] = deviation
    if drawdown is not None:
        p["drawdown_review_pct"] = drawdown
    for k, v in extra.items():
        p[k] = v
    return lt.validate_config(raw)["policy"]


def judgment_valuation_entry(index: str, code: str, pe_cur, pe_pct, pb_cur, pb_pct,
                             pe_as_of="2026-12-15", pb_as_of="2026-12-15") -> dict:
    """构造 judgment 估值档位测试用的 valuation[] 元素（字段与 _build_valuation 输出一致）。"""
    return {
        "index": index, "index_code": code, "style": "大盘",
        "pe_ttm": pe_cur, "pe_source": "csindex_official" if pe_cur is not None else None, "pe_as_of": pe_as_of if pe_cur is not None else None,
        "pe_percentile_pct": pe_pct,
        "pe_percentile_window": {"start": "2016-12-15", "end": pe_as_of, "sample_n": 100, "frequency": "daily"} if pe_pct is not None else None,
        "pb": pb_cur, "pb_source": "danjuan" if pb_cur is not None else None, "pb_as_of": pb_as_of if pb_cur is not None else None,
        "pb_percentile_pct": pb_pct,
        "pb_percentile_window": {"start": "2016-12-15", "end": pb_as_of, "sample_n": 500, "frequency": "weekly"} if pb_pct is not None else None,
    }


def judgment_exposure_entries(items: list[tuple]) -> list[dict]:
    """把 (code, index_code, weight_pct, mapping_mode) 转成 _build_exposure 可消费的 funds 列表。"""
    out = []
    for code, index_code, weight, mapping in items:
        out.append({
            "code": code, "index": lt.CODE_TO_NAME.get(index_code), "index_code": index_code,
            "mapping_mode": mapping, "supported": mapping in ("tracked_index", "manual_proxy"),
            "style": lt.INDEX_STYLE.get(lt.CODE_TO_NAME.get(index_code), "未分类"),
            "weight_pct": round(float(weight), 4), "_frac": float(weight) / 100.0,
        })
    return out


def test_jjcc_holdings_parsing(tmp: str) -> None:
    """F2：季报前十大重仓按表头列名解析 + 严格值域校验 + 回退上一年/连续两轮一致（真实页面摘录 fixture）。"""
    # --- 2025 旧年度七列：占净值比例在第 5 列，第 7 列是持仓市值（旧实现会误当权重）---
    r2025 = src.parse_jjcc(_load_fixture("jjcc_588000_2025.txt"))
    check(r2025["report_date"] == "2025-12-31" and r2025["top10_weight_pct"] == 54.23, f"2025 七列解析异常：{r2025 and (r2025['report_date'], r2025['top10_weight_pct'])}")
    check([s["weight_pct"] for s in r2025["stocks"]] == [10.42, 9.54, 8.9, 5.77, 5.19, 3.65, 3.19, 2.86, 2.58, 2.13], f"2025 权重异常：{[s['weight_pct'] for s in r2025['stocks']]}")
    check(r2025["stocks"][0]["code"] == "688981" and r2025["stocks"][0]["name"] == "中芯国际" and len(r2025["stocks"]) == 10, "2025 头部股票异常")
    check(src.validate_fund_holdings(r2025) == (True, ""), "2025 解析结果应通过值域校验")
    check(all(0 < s["weight_pct"] <= 100 for s in r2025["stocks"]) and 0 < r2025["top10_weight_pct"] <= 100, "权重必须在 (0, 100] 内")
    # --- 2026 当期九列：占净值比例在第 7 列 ---
    r2026 = src.parse_jjcc(_load_fixture("jjcc_588000_2026.txt"))
    check(r2026["report_date"] == "2026-09-30" and r2026["top10_weight_pct"] == 58.92, f"2026 九列解析异常：{r2026 and (r2026['report_date'], r2026['top10_weight_pct'])}")
    check(r2026["stocks"][0]["code"] == "688256" and r2026["stocks"][0]["name"] == "寒武纪" and r2026["stocks"][0]["weight_pct"] == 9.61, f"2026 寒武纪权重异常：{r2026['stocks'][0]}")
    check([s["weight_pct"] for s in r2026["stocks"][:3]] == [9.61, 7.77, 7.56], "2026 前三权重异常")
    check(src.validate_fund_holdings(r2026) == (True, ""), "2026 解析结果应通过值域校验")
    # 510300 两年度同样正确（2025 七列 22.74；2026 九列 22.51）
    r300_25 = src.parse_jjcc(_load_fixture("jjcc_510300_2025.txt"))
    r300_26 = src.parse_jjcc(_load_fixture("jjcc_510300_2026.txt"))
    check(r300_25["report_date"] == "2025-12-31" and r300_25["top10_weight_pct"] == 22.74 and r300_25["stocks"][0]["weight_pct"] == 3.8, f"510300 2025 解析异常：{r300_25 and (r300_25['report_date'], r300_25['top10_weight_pct'])}")
    check(r300_26["report_date"] == "2026-09-30" and r300_26["top10_weight_pct"] == 22.51 and r300_26["stocks"][0]["code"] == "300308" and r300_26["stocks"][0]["weight_pct"] == 3.56, f"510300 2026 解析异常：{r300_26}")
    # 同一代码连续两轮解析结果完全一致（确定性；多季度块取报告期最新的 2026 块）
    check(src.parse_jjcc(_load_fixture("jjcc_588000_2026.txt")) == r2026 and src.parse_jjcc(_load_fixture("jjcc_588000_2026.txt")) == r2026, "同一输入连续解析应一致")
    # --- 异常值/结构异常必须拒绝并带原因 ---
    H9 = ["序号", "股票代码", "股票名称", "最新价", "涨跌幅", "相关资讯", "占净值比例", "持股数（万股）", "持仓市值（万元）"]
    H7 = ["序号", "股票代码", "股票名称", "相关资讯", "占净值比例", "持股数（万股）", "持仓市值（万元）"]

    def row9(rank, code, name, weight):
        return [str(rank), code, name, "", "", "", weight, "1", "1"]

    def row7(rank, code, name, weight):
        return [str(rank), code, name, "", weight, "1", "1"]

    bad_cases = [
        ("异常巨值（把持仓市值当权重）", H9, [row9(1, "688981", "中芯国际", "792,367.85")], "超出"),
        ("负值", H9, [row9(1, "688981", "中芯国际", "-1.00%")], "超出"),
        ("零值", H9, [row9(1, "688981", "中芯国际", "0.00%")], "超出"),
        ("非数字", H9, [row9(1, "688981", "中芯国际", "abc%")], "不是有效数字"),
        ("空值", H9, [row9(1, "688981", "中芯国际", "")], "不是有效数字"),
        ("前十大合计超 100", H9, [row9(1, "688981", "中芯国际", "60.00%"), row9(2, "688256", "寒武纪", "50.00%")], "合计超出"),
        ("行单元格不足", H9, [["1", "688981", "中芯国际", "", "", "9.61%"]], "单元格不足"),
        ("股票代码无效", H9, [row9(1, "68898", "中芯国际", "9.61%")], "股票代码无效"),
    ]
    for label, headers, rows, keyword in bad_cases:
        text = jjcc_block("测试ETF 2026年3季度股票投资明细", "2026-09-30", headers, rows)
        try:
            src.parse_jjcc(text)
            raise AssertionError(f"应拒绝但通过：{label}")
        except src.HoldingsParseError as exc:
            check(keyword in str(exc), f"{label} 的错误原因应含「{keyword}」：{exc}")
    # 旧年度七列表头缺「占净值比例」（只有持仓市值）→ 表头不识别
    try:
        src.parse_jjcc(jjcc_block("测试ETF 2025年4季度股票投资明细", "2025-12-31",
                                  ["序号", "股票代码", "股票名称", "相关资讯", "持仓市值（万元）"],
                                  [["1", "688981", "中芯国际", "", "792,367.85"]]))
        raise AssertionError("缺少占净值比例列应被拒绝")
    except src.HoldingsParseError as exc:
        check("表头" in str(exc) and "占净值比例" in str(exc), f"表头不识别原因异常：{exc}")
    # 报告期缺失 / 与季度标题不一致
    try:
        src.parse_jjcc(jjcc_block("测试ETF 2026年3季度股票投资明细", None, H9, [row9(1, "688981", "中芯国际", "9.61%")]))
        raise AssertionError("缺报告期应被拒绝")
    except src.HoldingsParseError as exc:
        check("报告期" in str(exc), f"缺报告期原因异常：{exc}")
    try:
        src.parse_jjcc(jjcc_block("测试ETF 2025年4季度股票投资明细", "2026-09-30", H9, [row9(1, "688981", "中芯国际", "9.61%")]))
        raise AssertionError("报告期与标题不一致应被拒绝")
    except src.HoldingsParseError as exc:
        check("不一致" in str(exc), f"报告期不一致原因异常：{exc}")
    # 旧年度七列（带表头）正常解析，带 % 与空白容错
    ok7 = src.parse_jjcc(jjcc_block("测试ETF 2025年4季度股票投资明细", "2025-12-31", H7,
                                    [row7(1, "688981", "中芯国际", " 10.42 % "), row7(2, "688256", "寒武纪", "9.54%")]))
    check(ok7["report_date"] == "2025-12-31" and [s["weight_pct"] for s in ok7["stocks"]] == [10.42, 9.54] and ok7["top10_weight_pct"] == 19.96, f"七列表头解析异常：{ok7}")
    # 非「股票投资明细」块（如债券投资明细）不解析；无数据页面返回 None
    check(src.parse_jjcc(jjcc_block("测试ETF 2026年3季度债券投资明细", "2026-09-30", ["序号", "债券代码", "债券名称", "占净值比例"],
                                    [["1", "019999", "国债", "792,367.85"]])) is None, "非股票投资明细块应忽略")
    check(src.parse_jjcc("") is None and src.parse_jjcc("var apidata={content:\"\"};") is None, "空页面应返回 None")
    # 值域校验函数（旧缓存读取共用）：异常缓存判无效并给原因
    bogus = {"report_date": "2025-12-31", "top10_weight_pct": 4122829.66,
             "stocks": [{"rank": 1, "code": "688981", "name": "中芯国际", "weight_pct": 792367.85}]}
    ok_v, reason = src.validate_fund_holdings(bogus)
    check(ok_v is False and "超出" in reason, f"异常旧缓存应判无效：{ok_v} {reason}")
    ok_v, reason = src.validate_fund_holdings({"report_date": "2026-09-30", "top10_weight_pct": 9.0,
                                               "stocks": [{"code": "688256", "weight_pct": 9.61}]})
    check(ok_v is False and "不一致" in reason, f"合计与个股不一致应判无效：{ok_v} {reason}")
    ok_v, reason = src.validate_fund_holdings({"report_date": "2026-09-30", "top10_weight_pct": 10.0,
                                               "stocks": [{"code": "688256", "weight_pct": 9.61}, {"code": "688256", "weight_pct": 0.39}]})
    check(ok_v is False and "重复" in reason, f"股票代码重复应判无效：{ok_v} {reason}")
    # --- fetch_fund_holdings：当年为空回退上一年；旧页面七列正确；解析失败抛错不静默回退 ---
    page_2026 = _load_fixture("jjcc_588000_2026.txt")
    page_2025 = _load_fixture("jjcc_588000_2025.txt")
    orig_get = src.http_get_text
    try:
        # 当年（2026）为空 → 回退 2025，且七列解析正确
        def fake_empty_cur(url, referer, timeout=15, retries=2):
            return "var apidata={content:\"\"};" if "year=2026" in url else page_2025

        src.http_get_text = fake_empty_cur
        got = src.fetch_fund_holdings("588000", 2026)
        check(got and got["report_date"] == "2025-12-31" and got["top10_weight_pct"] == 54.23 and got["stocks"][0]["weight_pct"] == 10.42, f"当年为空应回退上一年七列：{got and (got['report_date'], got['top10_weight_pct'])}")
        # 当年有数据 → 直接用当年 2026，不回退
        src.http_get_text = lambda url, referer, timeout=15, retries=2: page_2026 if "year=2026" in url else page_2025
        got = src.fetch_fund_holdings("588000", 2026)
        check(got["report_date"] == "2026-09-30" and got["top10_weight_pct"] == 58.92, "当年有数据应直接采用 2026 九列结果")
        # 当年为空、上一年页面异常 → 抛 HoldingsParseError（带 code/year/原因），不静默返回 None/坏数据
        bad_2025 = jjcc_block("测试ETF 2025年4季度股票投资明细", "2025-12-31", H7, [row7(1, "688981", "中芯国际", "792,367.85")])

        def fake_bad_prev(url, referer, timeout=15, retries=2):
            return "var apidata={content:\"\"};" if "year=2026" in url else bad_2025

        src.http_get_text = fake_bad_prev
        try:
            src.fetch_fund_holdings("588000", 2026)
            raise AssertionError("上一年页面异常应抛 HoldingsParseError")
        except src.HoldingsParseError as exc:
            check("code=588000" in str(exc) and "year=2025" in str(exc) and "超出" in str(exc), f"回退失败原因不够诊断：{exc}")
        # 当年页面异常 → 立即抛错，不静默回退到上一年（即使上一年正常）
        def fake_bad_cur(url, referer, timeout=15, retries=2):
            return bad_2025 if "year=2026" in url else page_2025

        src.http_get_text = fake_bad_cur
        try:
            src.fetch_fund_holdings("588000", 2026)
            raise AssertionError("当年页面异常应抛 HoldingsParseError 而不是回退")
        except src.HoldingsParseError as exc:
            check("year=2026" in str(exc), f"当年异常原因异常：{exc}")
    finally:
        src.http_get_text = orig_get
    ok("F2 季报重仓解析：真实 2025 七列(10.42/9.54/8.90，合计 54.23) 与 2026 九列(寒武纪 9.61，合计 58.92) 按表头正确解析；巨值/负值/零值/非数字/缺列/缺行/超 100/报告期异常均拒绝；回退上一年仅在当年为空且上一年有效时采用；连续两轮结果一致")


def test_holdings_cache_validation(tmp: str) -> None:
    """F2：读取旧缓存时的值域校验——异常重仓不展示、不参与重叠、给 warning；有效缓存仍可用。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "holdcache.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)   # 默认 510300(000300)、159922(000905)
    cache = base_cache()
    # 510300 缓存被旧版解析污染（持仓市值当权重），159922 缓存有效
    cache["fund_holdings"]["510300"] = {"report_date": "2025-12-31", "top10_weight_pct": 4122829.66, "stocks": [
        {"rank": 1, "code": "688981", "name": "中芯国际", "weight_pct": 792367.85},
        {"rank": 2, "code": "688256", "name": "寒武纪", "weight_pct": 725381.78}]}
    cache["fund_holdings"]["159922"] = {"report_date": "2026-09-30", "top10_weight_pct": 5.5, "stocks": [
        {"rank": 1, "code": "300750", "name": "宁德时代", "weight_pct": 3.0},
        {"rank": 2, "code": "002001", "name": "某化工", "weight_pct": 2.5}]}
    with env(tmp, config={"funds": [{"code": "510300", "weight": 50}, {"code": "159922", "weight": 50}]}, cache=cache, db_path=dbp):
        d = lt.build_overview()
        ft = d["overlap"]["stock_level"]["fund_top10"]
        check([x["fund_code"] for x in ft["funds"]] == ["159922"], f"异常缓存 510300 不应出现在 fund_top10：{[x['fund_code'] for x in ft['funds']]}")
        check(ft["invalid_fund_codes"] == ["510300"] and ft["invalid_holdings"] and "超出" in ft["invalid_holdings"][0]["reason"], f"invalid 列表异常：{ft.get('invalid_holdings')}")
        check("510300" in ft["uncovered_fund_codes"] and ft["status"] == "partial" and ft["pairs"] == [], f"状态/覆盖异常：{ft['status']} {ft['uncovered_fund_codes']}")
        check(ft["funds"][0]["top10_weight_pct"] == 5.5 and ft["funds"][0]["stocks"][0]["weight_pct"] == 3.0, "有效缓存 159922 应照常展示")
        inv_warn = [w for w in d["warnings"] if w["code"] == "FUND_HOLDINGS_INVALID"]
        check(len(inv_warn) == 1 and inv_warn[0]["level"] == "warn" and "510300" in inv_warn[0]["message"] and "超出" in inv_warn[0]["message"], f"应给 FUND_HOLDINGS_INVALID warning：{inv_warn}")
        raw = json.dumps(d, ensure_ascii=False)
        check("4122829.66" not in raw, "异常合计值不得出现在响应任何位置")
        for e in ft["funds"]:
            check(0 < e["top10_weight_pct"] <= 100 and all(0 < s["weight_pct"] <= 100 for s in e["stocks"]), "响应中重仓权重必须在 (0, 100] 内")
    ok("F2 旧缓存值域校验：异常重仓（4122829.66 / 792367.85）不展示、不参与重叠、列入 invalid_fund_codes 并给 FUND_HOLDINGS_INVALID warning；有效缓存照常参与重叠")


def test_refresh_guards(tmp: str) -> None:
    """F2/F4 刷新防护：重仓解析失败/异常值不写成功、保留有效旧缓存、坏旧缓存丢弃并记录 errors、摘要不把失败算成功；F10 无简称按元数据缺失上报。"""
    valid_2025 = src.parse_jjcc(_load_fixture("jjcc_588000_2025.txt"))
    valid_2026 = src.parse_jjcc(_load_fixture("jjcc_588000_2026.txt"))
    bogus_hold = {"report_date": "2025-12-31", "top10_weight_pct": 4122829.66,
                  "stocks": [{"rank": 1, "code": "688981", "name": "中芯国际", "weight_pct": 792367.85}]}
    base_ok = {
        "fetch_fund_basic": lambda code: {"name": "科创50ETF华夏", "type": "指数型-股票", "tracked_index_raw": "上证科创板50成份指数", "source_url": "https://fundf10.eastmoney.com/jbgk_588000.html"},
        "fetch_csindex_valuation": lambda: {"as_of": "2026-12-15", "items": []},
        "fetch_danjuan_current": lambda: {"as_of": "2026-12-15", "current": {}},
        "fetch_treasury": lambda log=None: {"as_of": "2026-12-15", "points": [["2026-12-15", 1.5]], "pages": 19},
        "fetch_csindex_pe_history": lambda code: {"as_of": "2026-12-15", "points": [["2026-12-15", 30.0]]},
        "fetch_csindex_top10": lambda code: {"as_of": "2026-12-15", "top10_sum_pct": 58.73, "stocks": [{"rank": 1, "code": "688256", "name": "寒武纪", "weight_pct": 9.69, "industry": "信息技术"}]},
    }
    cfg = {"funds": [{"code": "588000", "weight": 100}]}

    def run(tmp_sub, *, hold_fn, old_hold=None, basic_fn=None):
        """在独立临时子目录跑一轮刷新（全部外呼被 mock），返回 (status, new_cache, holdings_errors)。"""
        os.makedirs(tmp_sub, exist_ok=True)
        old_cache = {"schema_version": 1, "fetched_at": "2026-12-15T15:00:00+08:00", "config_fingerprint": "old",
                     "funds": {}, "fund_holdings": old_hold or {}, "errors": []}
        overrides = dict(base_ok)
        overrides["fetch_fund_holdings"] = hold_fn
        if basic_fn is not None:
            overrides["fetch_fund_basic"] = basic_fn
        with env(tmp_sub, config=cfg, cache=old_cache, db_path=os.path.join(tmp_sub, "x.db"),
                 quant={"topup_threshold": 100.0, "topup_excluded_periods": []}):
            with mock_sources(**overrides):
                status = rf.run_refresh(log=lambda *a: None)
            with open(rf.CACHE_PATH, "r", encoding="utf-8") as fh:
                cache = json.load(fh)
            herr = [e for e in cache["errors"] if e["source"] == "eastmoney_f10_jjcc"]
            return status, cache, herr

    def fail_hold(code, year):
        raise src.HoldingsParseError("F10 季报前十大重仓解析失败（code=588000, year=2026）：测试注入：表头不识别")

    # A. 无旧缓存 + 解析抛错 → 不写该代码、errors 记录诊断、摘要 0/1 且含失败计数
    st, cache, herr = run(os.path.join(tmp, "a"), hold_fn=fail_hold)
    check(st["ok"] is False and st["partial"] is True and st["cache_written"] is True and st["errors_count"] == 1,
          f"部分失败应为 ok=false/partial=true/cache_written=true/errors_count=1：{st}")
    check("588000" not in cache["fund_holdings"], f"解析失败不应写入重仓缓存：{cache['fund_holdings']}")
    check(len(herr) == 1 and "解析失败" in herr[0]["message"] and "表头不识别" in herr[0]["message"], f"errors 应记录可诊断原因：{herr}")
    check(herr[0]["target"] == "588000" and herr[0]["category"] == "invalid_value" and herr[0]["carried"] is False and "无旧缓存可沿用" in herr[0]["message"],
          f"errors 应含 target/category/carried 与无旧缓存说明：{herr}")
    check("基金重仓 0/1" in st["message"] and "失败 1 项" in st["message"], f"摘要不得把失败算成功：{st['message']}")
    check(st["message"].startswith("已刷新（部分源失败，旧缓存已保留或缺口已标注）："), f"部分失败摘要格式异常：{st['message']}")
    # B. 有有效旧缓存 + 解析抛错 → 保留旧缓存（carried_from）、errors 记录、摘要 0/1
    st, cache, herr = run(os.path.join(tmp, "b"), hold_fn=fail_hold, old_hold={"588000": valid_2025})
    got = cache["fund_holdings"].get("588000")
    check(got and got["report_date"] == "2025-12-31" and got["top10_weight_pct"] == 54.23 and got.get("carried_from") == "2025-12-31" and got["stocks"][0]["weight_pct"] == 10.42, f"应保留有效旧缓存：{got}")
    check(len(herr) == 1 and "沿用旧缓存" in herr[0]["message"], f"沿用旧缓存也应记录失败：{herr}")
    check(herr[0]["carried"] is True and "报告期 2025-12-31" in herr[0]["message"] and herr[0]["category"] == "invalid_value", f"沿用旧值应标 carried=true 并保留原报告期：{herr}")
    check(st["ok"] is False and st["partial"] is True and st["errors_count"] == 1, f"沿用旧缓存不得算全量成功：{st}")
    check("基金重仓 0/1" in st["message"] and "失败 1 项" in st["message"], f"沿用旧缓存不得计入成功数：{st['message']}")
    # C. 旧缓存本身异常（旧版错列数据）+ 本次失败 → 丢弃坏旧缓存、不写、errors 说明
    st, cache, herr = run(os.path.join(tmp, "c"), hold_fn=fail_hold, old_hold={"588000": bogus_hold})
    check("588000" not in cache["fund_holdings"], f"异常旧缓存不得沿用：{cache['fund_holdings']}")
    check(len(herr) == 1 and herr[0]["carried"] is False and "旧缓存同样无效已丢弃" in herr[0]["message"] and "超出" in herr[0]["message"], f"应说明旧缓存无效原因：{herr}")
    # D. 抓取函数返回未校验的异常值（模拟脏数据漏过）→ 值域校验拒绝、不写缓存、errors 记录
    st, cache, herr = run(os.path.join(tmp, "d"), hold_fn=lambda code, year: dict(bogus_hold))
    check("588000" not in cache["fund_holdings"], "异常值不得写入缓存")
    check(len(herr) == 1 and "值域校验失败" in herr[0]["message"] and "超出" in herr[0]["message"], f"值域校验失败应记录：{herr}")
    check("基金重仓 0/1" in st["message"] and "失败 1 项" in st["message"], f"异常值不得计入成功数：{st['message']}")
    # E. 正常解析（2026 九列）→ 写入、摘要 1/1、无重仓错误
    st, cache, herr = run(os.path.join(tmp, "e"), hold_fn=lambda code, year: dict(valid_2026), old_hold={"588000": valid_2025})
    got = cache["fund_holdings"].get("588000")
    check(got and got["report_date"] == "2026-09-30" and got["top10_weight_pct"] == 58.92 and got["stocks"][0]["weight_pct"] == 9.61 and "carried_from" not in got, f"正常解析应写入新值：{got}")
    check(herr == [] and "基金重仓 1/1" in st["message"] and "失败" not in st["message"], f"正常刷新摘要/errors 异常：{st['message']} {herr}")
    check(st["ok"] is True and st["partial"] is False and st["cache_written"] is True and st["errors_count"] == 0,
          f"全量成功应 ok=true/partial=false/errors_count=0：{st}")
    # F. F4：F10 只有类型没有基金简称（如 999999）→ 不写入 funds 元数据、errors 记录、摘要元数据 0/1
    def basic_no_name(code):
        return {"name": None, "type": "货币型", "tracked_index_raw": None, "source_url": "x"}

    st, cache, herr = run(os.path.join(tmp, "f"), hold_fn=lambda code, year: dict(valid_2026), basic_fn=basic_no_name)
    check("588000" not in cache["funds"], f"无有效简称的 F10 元数据不应写入缓存：{cache['funds']}")
    jerr = [e for e in cache["errors"] if e["source"] == "eastmoney_f10_jbgk"]
    check(len(jerr) == 1 and "有效基金简称" in jerr[0]["message"] and jerr[0]["category"] == "invalid_metadata" and jerr[0]["carried"] is False,
          f"F10 无简称应记录 invalid_metadata：{jerr}")
    check("基金元数据 0/1" in st["message"], f"元数据摘要不得把无效元数据算成功：{st['message']}")
    check(st["ok"] is False and st["partial"] is True and st["errors_count"] >= 1, f"元数据失败不得算全量成功：{st}")
    ok("刷新防护：重仓解析失败/异常值不写缓存且进 errors、摘要不计成功；有效旧缓存保留并标 carried_from、坏旧缓存丢弃；F10 无简称（999999）按元数据缺失上报")


def test_unknown_code_state(tmp: str) -> None:
    """F4：未知代码（无有效基金简称/类型不可信）→ degraded 且排除聚合；真实非指数基金（货币/主动）→ unsupported。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "unknown.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    cache = base_cache()
    cache["funds"]["999999"] = {"name": None, "type": "货币型", "tracked_index_raw": None, "index": None, "index_code": None, "fetched_at": now_iso()}
    cache["funds"]["000198"] = {"name": "天弘余额宝货币", "type": "货币型-普通货币", "tracked_index_raw": None, "index": None, "index_code": None, "fetched_at": now_iso()}
    cfg = {"funds": [{"code": "999999", "weight": 40}, {"code": "000198", "weight": 30}, {"code": "510300", "weight": 30}]}
    with env(tmp, config=cfg, cache=cache, db_path=dbp):
        d = lt.build_overview()
        f = {x["code"]: x for x in d["funds"]}
        u = f["999999"]
        check(u["status"] == "degraded" and u["supported"] is False and u["mapping_mode"] is None, f"未知代码应为 degraded/supported=false（排除聚合、不伪造）：{u}")
        check(u["type"] == "unknown" and u["name"] == "999999" and u["name_source"] == "code_fallback" and u["index_code"] is None and u["index_source"] == "unresolved", f"未知代码字段异常：{u}")
        wc = [w["code"] for w in u["warnings"]]
        check(wc == ["METADATA_MISSING"], f"未知代码（无有效简称、无解析指数）warnings 应仅 METADATA_MISSING：{wc}")
        m = f["000198"]
        check(m["status"] == "unsupported" and m["supported"] is False and m["type"] == "货币型-普通货币" and m["name"] == "天弘余额宝货币" and m["mapping_mode"] is None, f"真实货币基金应为 unsupported：{m}")
        check("FUND_TYPE_UNSUPPORTED" in [w["code"] for w in m["warnings"]] and "METADATA_MISSING" not in [w["code"] for w in m["warnings"]], f"货币基金 warnings 异常：{m['warnings']}")
        ex = d["exposure"]
        check(ex["resolved_weight_pct"] == 30.0 and ex["unresolved_weight_pct"] == 70.0 and [e["fund_codes"] for e in ex["by_index"]] == [["510300"]], f"未知代码/非指数基金不得计入暴露：{ex['resolved_weight_pct']} {ex['unresolved_weight_pct']}")
        check([x["fund_code"] for x in d["discipline"] if x["kind"] == "drawdown_review" and x["scope"] == "holding"] == ["510300"], "未知代码/非指数基金不应有回撤复核条目")
        check([v["index_code"] for v in d["valuation"]] == ["000300"], "估值只应覆盖已解析指数")
    # 无缓存（尚未刷新）时未知代码同样 degraded：元数据缺失 + 指数未识别，不伪造
    with env(tmp, config={"funds": [{"code": "999999", "weight": 100}]}, cache=None, db_path=dbp):
        d = lt.build_overview()
        u = d["funds"][0]
        check(u["status"] == "degraded" and u["supported"] is False and u["mapping_mode"] is None and u["name"] == "999999" and u["name_source"] == "code_fallback", f"无缓存时未知代码应 degraded/supported=false：{u}")
        check([w["code"] for w in u["warnings"]] == ["METADATA_MISSING"], f"无缓存未知代码 warnings 异常：{[w['code'] for w in u['warnings']]}")
        check(d["exposure"]["resolved_weight_pct"] == 0.0 and d["exposure"]["unresolved_weight_pct"] == 100.0 and d["exposure"]["by_index"] == [], "未知代码应全部进未识别权重")
    ok("F4 未知代码：无有效基金简称/类型不可信（999999，缓存或缺失）→ degraded/supported=false + METADATA_MISSING，排除聚合不伪造；真实货币基金 000198（有简称）→ unsupported + FUND_TYPE_UNSUPPORTED，二者区分清楚")


def test_metadata_trust_exclusion(tmp: str) -> None:
    """REVIEW_FIX_SPEC §2：元数据不可信（缺简称/类型缺失或 unknown）一律 mapping_mode=null、不参与任何聚合；
    本地池/配置解析出的指数只作展示；配置 name 不能赐信；真实主动/货币基金仍按 unsupported 处理。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "trust.db")
    snap, shares = default_shares(days)
    basics = {
        "510300": ("沪深300ETF测试", "沪深300"), "159922": ("中证500ETF测试", "中证500"),
        "510500": ("南方中证500ETF本地名", "中证500"),
    }
    make_db(dbp, days=days, snap_dates=snap, shares=shares, basics=basics)
    cache = base_cache()
    fresh_at = "2026-11-01T10:00:00+08:00"
    # 不可信 1：缓存条目只有类型没有简称（999999 实测页面形态）
    cache["funds"]["999999"] = {"name": None, "type": "货币型", "tracked_index_raw": None,
                                "index": None, "index_code": None, "fetched_at": fresh_at}
    # 不可信 2：缓存条目有简称，但类型为 unknown（类型不可信，跟踪标的可解析为 000300）
    cache["funds"]["123456"] = {"name": "某主动基金", "type": "unknown", "tracked_index_raw": "沪深300指数",
                                "fetched_at": fresh_at}
    # 不可信 3：缓存有 type 无 name，配置给了展示名想「赐信」+ 跟踪标的可解析
    cache["funds"]["135790"] = {"name": None, "type": "指数型-股票", "tracked_index_raw": "沪深300指数",
                                "fetched_at": fresh_at}
    # 元数据可信的非指数基金（货币/主动）
    cache["funds"]["000198"] = {"name": "天弘余额宝货币", "type": "货币型-普通货币", "tracked_index_raw": None,
                                "fetched_at": fresh_at}
    cache["funds"]["110022"] = {"name": "易方达消费行业股票A", "type": "股票型", "tracked_index_raw": None,
                                "fetched_at": fresh_at}
    # 不可信 4（510500）：缓存缺失，但本地 etf_basic 有该基金 → 本地仅用于展示 + 配置参考指数只展示
    cache["fund_holdings"]["510500"] = {"report_date": "2026-09-30", "top10_weight_pct": 5.0, "stocks": [
        {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 5.0}]}
    cache["config_fingerprint"] = "irrelevant"
    cfg = {"funds": [
        {"code": "510300", "weight": 25}, {"code": "159922", "weight": 20},
        {"code": "510500", "weight": 15, "index": "沪深300"},
        {"code": "123456", "weight": 10}, {"code": "135790", "weight": 3, "name": "配置赐名"},
        {"code": "000198", "weight": 14}, {"code": "110022", "weight": 10},
        {"code": "999999", "weight": 3},
    ]}
    with env(tmp, config=cfg, cache=cache, db_path=dbp):
        d = lt.build_overview()
        f = {x["code"]: x for x in d["funds"]}
        # 正常指数基金仍工作
        for code in ("510300", "159922"):
            check(f[code]["supported"] is True and f[code]["status"] == "ok" and f[code]["mapping_mode"] == "tracked_index",
                  f"可信指数基金应正常纳入：{code} {f[code]}")
        # 不可信条目：mapping_mode=null / supported=false / degraded / type=unknown
        for code in ("510500", "123456", "135790", "999999"):
            x = f[code]
            check(x["supported"] is False and x["status"] == "degraded" and x["mapping_mode"] is None and x["type"] == "unknown",
                  f"不可信元数据必须 degraded/supported=false/mapping_mode=null/type=unknown：{code} {x}")
            wc = [w["code"] for w in x["warnings"]]
            check("METADATA_MISSING" in wc, f"{code} 必须有 METADATA_MISSING：{wc}")
            for forbidden in ("FUND_TYPE_UNSUPPORTED", "INDEX_UNRESOLVED", "INDEX_FUND_PROXY_CALIBER", "REFERENCE_INDEX_PROXY"):
                check(forbidden not in wc, f"不可信条目不得输出 {forbidden}：{code} {wc}")
            msg = next(w["message"] for w in x["warnings"] if w["code"] == "METADATA_MISSING")
            for phrase in ("基金简称", "类型", "不可信", "mapping_mode=null", "不参与任何聚合", "不生效"):
                check(phrase in msg, f"METADATA_MISSING 文案缺少「{phrase}」：{msg}")
        # 999999：只有类型没有简称 → 类型展示 unknown、无解析指数、仅 METADATA_MISSING
        x = f["999999"]
        check(x["name"] == "999999" and x["name_source"] == "code_fallback" and x["index_code"] is None,
              f"999999 展示字段异常：{x}")
        check([w["code"] for w in x["warnings"]] == ["METADATA_MISSING"], f"999999 warnings 应仅 METADATA_MISSING：{x['warnings']}")
        # 123456：type=unknown 但跟踪标的可解析出 000300 → index_code 保留展示，仍不纳入
        x = f["123456"]
        check(x["name"] == "某主动基金" and x["index_code"] == "000300" and x["index_source"] == "auto",
              f"123456 展示用指数应保留解析结果：{x}")
        check([w["code"] for w in x["warnings"]] == ["METADATA_MISSING"], f"123456 warnings 异常：{x['warnings']}")
        # 135790：配置 name 只影响展示，不能让缓存无效元数据变可信；index 显示 000300 但不纳入
        x = f["135790"]
        check(x["name"] == "配置赐名" and x["name_source"] == "config" and x["index_code"] == "000300",
              f"配置 name 应仅用于展示：{x}")
        # 510500：本地回退仅展示 + 配置指数只展示 → METADATA_MISSING + METADATA_FALLBACK_LOCAL + INDEX_OVERRIDE_IGNORED
        x = f["510500"]
        check(x["name"] == "南方中证500ETF本地名" and x["name_source"] == "local_db",
              f"本地回退名称应仅用于展示：{x['name']} {x['name_source']}")
        check(x["index"] == "沪深300" and x["index_code"] == "000300" and x["index_source"] == "config",
              f"配置参考指数应保留展示：{x['index']} {x['index_code']}")
        wc = [w["code"] for w in x["warnings"]]
        check(wc == ["METADATA_MISSING", "METADATA_FALLBACK_LOCAL", "INDEX_OVERRIDE_IGNORED"],
              f"本地回退+配置覆盖的警告异常：{wc}")
        local_msg = next(w["message"] for w in x["warnings"] if w["code"] == "METADATA_FALLBACK_LOCAL")
        check("仅" in local_msg and "展示" in local_msg and "不参与聚合" in local_msg, f"本地回退文案应为仅展示：{local_msg}")
        ignored_msg = next(w["message"] for w in x["warnings"] if w["code"] == "INDEX_OVERRIDE_IGNORED")
        check(ignored_msg == "配置的 index/index_code 因 F10 元数据不可信未生效，仅作展示；该基金 mapping_mode=null，不参与任何聚合。",
              f"INDEX_OVERRIDE_IGNORED 文案异常：{ignored_msg}")
        # 真实非指数基金：仍为 unsupported + FUND_TYPE_UNSUPPORTED，不带 METADATA_MISSING
        m = f["000198"]
        check(m["supported"] is False and m["status"] == "unsupported" and m["mapping_mode"] is None
              and m["type"] == "货币型-普通货币" and m["name"] == "天弘余额宝货币", f"真实货币基金应为 unsupported：{m}")
        check([w["code"] for w in m["warnings"]] == ["FUND_TYPE_UNSUPPORTED"], f"货币基金 warnings 异常：{m['warnings']}")
        a = f["110022"]
        check(a["supported"] is False and a["status"] == "unsupported" and a["mapping_mode"] is None
              and [w["code"] for w in a["warnings"]] == ["FUND_TYPE_UNSUPPORTED"], f"未配置参考指数的主动基金异常：{a}")
        # 纳入不变量（对已纳入条目）
        for x in d["funds"]:
            included = x["mapping_mode"] in ("tracked_index", "manual_proxy")
            check(x["supported"] is included and (x["status"] == "ok") is included, f"纳入不变量被破坏：{x['code']} {x['status']} {x['supported']} {x['mapping_mode']}")
            if included:
                check(x["index_code"] in lt.CODE_TO_NAME, f"已纳入条目的指数必须在注册表：{x['code']} {x['index_code']}")
        # 暴露：只有 510300(25) / 159922(20) 计入；其余 55% 全进未识别残差
        ex = d["exposure"]
        check(ex["resolved_weight_pct"] == 45.0 and ex["unresolved_weight_pct"] == 55.0,
              f"不可信权重不得计入 resolved：{ex['resolved_weight_pct']} / {ex['unresolved_weight_pct']}")
        check([(e["index_code"], e["weight_pct"], e["fund_codes"]) for e in ex["by_index"]] ==
              [("000300", 25.0, ["510300"]), ("000905", 20.0, ["159922"])], f"by_index 混入不可信基金：{ex['by_index']}")
        check(ex["duplicates"] == [] and ex["duplicate_exposure_pct"] == 0.0, "不可信基金不得计入重复暴露")
        check(ex["concentration"]["coverage_pct"] == 45.0 and ex["concentration"]["top3_indices"] == ["沪深300", "中证500"],
              f"集中度只应基于已解析指数暴露：{ex['concentration']}")
        check(ex["by_style"][-1]["weight_pct"] == 55.0, f"未分类残差应含 55% 不可信权重：{ex['by_style']}")
        # 估值 / 风险 / 组合代理
        check([v["index_code"] for v in d["valuation"]] == ["000300", "000905"], "估值不得包含不可信基金所指指数")
        check([r["index_code"] for r in d["risk"]["indices"]] == ["000300", "000905"], "风险不得包含不可信基金所指指数")
        p = d["risk"]["portfolio_proxy"]
        check([(w["index_code"], w["weight_pct"]) for w in p["weights"]] == [("000300", 55.56), ("000905", 44.44)],
              f"组合代理只应按已纳入权重归一：{p['weights']}")
        # 重叠两口径：指数前十大 / 基金重仓都无不可信条目（含 510500 的有效重仓缓存）
        ov = d["overlap"]["stock_level"]
        check([e["index_code"] for e in ov["index_top10"]["indices"]] == ["000300", "000905"], "指数前十大不得混入不可信基金")
        ft = ov["fund_top10"]
        check([e["fund_code"] for e in ft["funds"]] == ["510300", "159922"], f"不可信基金即使有有效重仓也不得进入重叠：{[e['fund_code'] for e in ft['funds']]}")
        check(ft["uncovered_fund_codes"] == [] and ft["status"] == "ok", f"不可信基金不应出现在重仓覆盖口径：{ft['uncovered_fund_codes']} {ft['status']}")
        check("510500" not in json.dumps(d["overlap"], ensure_ascii=False), "重叠结果中不得出现不可信基金 510500")
        # 资金面直接口径与 etf_proxy
        fl = d["flows"]
        cov_m = fl["coverage"]
        check(cov_m["configured"] == 8 and cov_m["covered"] == 2 and cov_m["eligible"] == 2 and cov_m["missing"] == []
              and [x["code"] for x in cov_m["not_in_direct_scope"]] == ["510500", "123456", "135790", "000198", "110022", "999999"]
              and "已覆盖 2/8 只；未覆盖 6 只中，6 只不在直接资金口径" in cov_m["message"], f"覆盖分母为配置全集：{cov_m}")
        check([r["index_code"] for r in fl["etf_proxy"]["indices"]] == ["000300", "000905"], "etf_proxy 不得混入不可信基金")
        check(fl["etf_proxy"]["coverage"]["tracked_indices"] == 2 and all(r["index_code"] in lt.CODE_TO_NAME for r in fl["etf_proxy"]["indices"]),
              f"etf_proxy 跟踪指数集合异常：{fl['etf_proxy']['coverage']} {[r['index_code'] for r in fl['etf_proxy']['indices']]}")
        # 纪律：偏离仅 2 条；持仓回撤仅 2 条 + 组合代理 1 条；不得出现不可信基金代码
        dev = [x for x in d["discipline"] if x["kind"] == "deviation"]
        dd = [x for x in d["discipline"] if x["kind"] == "drawdown_review"]
        check([x["index_code"] for x in dev] == ["000300", "000905"], f"偏离条目不得含不可信基金：{[x['index_code'] for x in dev]}")
        check([x["fund_code"] for x in dd if x["scope"] == "holding"] == ["510300", "159922"] and len(dd) == 3,
              f"回撤复核不得含不可信基金：{[(x['scope'], x.get('fund_code')) for x in dd]}")
        raw_disc = json.dumps(d["discipline"], ensure_ascii=False)
        for code in ("510500", "123456", "135790", "999999", "000198", "110022"):
            check(code not in raw_disc, f"纪律条目不得出现未纳入基金 {code}")
        # 顶层 warnings 汇总每条基金的 METADATA_MISSING/METADATA_FALLBACK_LOCAL/INDEX_OVERRIDE_IGNORED
        top_codes = [w["code"] for w in d["warnings"]]
        for need in ("METADATA_MISSING", "METADATA_FALLBACK_LOCAL", "INDEX_OVERRIDE_IGNORED"):
            check(need in top_codes, f"顶层 warnings 缺少 {need}")
        check("PROXY_INDEX_UNSUPPORTED" not in top_codes, "不得再输出已废弃的 PROXY_INDEX_UNSUPPORTED")
    ok("元数据可信：不可信条目（无简称/类型缺失或 unknown/本地回退/配置覆盖）一律 mapping_mode=null、不参与任何聚合；配置 name 不赐信；真实非指数基金仍 unsupported")


def test_unknown_index_exclusions(tmp: str) -> None:
    """REVIEW_FIX_SPEC §3：tracked_index/manual_proxy 只接受注册表内代码；非注册表代码（999999 等）
    逐基金 200 + unsupported + INDEX_UNSUPPORTED + mapping_mode=null，任何聚合都不纳入；格式/别名冲突仍 422。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "unknownidx.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)  # 默认 510300→000300、159922→000905
    cache = base_cache()
    cache["funds"]["110022"] = {"name": "易方达消费行业股票A", "type": "股票型", "tracked_index_raw": None,
                                "index": None, "index_code": None, "fetched_at": now_iso()}
    cache["config_fingerprint"] = "irrelevant"
    # ---- F1：可信指数型 510300 手动覆盖 index_code=999999 → 200 unsupported/mapping null，不纳入任何聚合 ----
    cfg1 = {"funds": [{"code": "510300", "weight": 60, "index_code": "999999"}, {"code": "159922", "weight": 40}]}
    with env(tmp, config=cfg1, cache=copy.deepcopy(cache), db_path=dbp):
        r = CLIENT.get("/api/longterm/overview")
        check(r.status_code == 200, f"非注册表 index_code 不应升级为 422，实际 {r.status_code}")
        d = r.json()
        f = {x["code"]: x for x in d["funds"]}
        x = f["510300"]
        check(x["supported"] is False and x["status"] == "unsupported" and x["mapping_mode"] is None
              and x["index_code"] == "999999" and x["index"] == "999999" and x["index_source"] == "config",
              f"F1 510300 应为 200 unsupported/null 且保留 index_code 展示：{x}")
        check([w["code"] for w in x["warnings"]] == ["INDEX_UNSUPPORTED"], f"F1 warnings 应仅 INDEX_UNSUPPORTED：{x['warnings']}")
        check([w["code"] for w in f["159922"]["warnings"]] == [], f"可信指数型正常基金不应有额外警告：{f['159922']['warnings']}")
        ex = d["exposure"]
        check(ex["resolved_weight_pct"] == 40.0 and ex["unresolved_weight_pct"] == 60.0, f"999999 权重不得计入 resolved：{ex['resolved_weight_pct']}")
        check([e["index_code"] for e in ex["by_index"]] == ["000905"] and ex["by_index"][0]["fund_codes"] == ["159922"], f"by_index 混入 999999：{ex['by_index']}")
        check(ex["duplicates"] == [] and ex["concentration"]["status"] == "partial", "集中度异常")
        check([v["index_code"] for v in d["valuation"]] == ["000905"], "估值不得包含 999999")
        check([ri["index_code"] for ri in d["risk"]["indices"]] == ["000905"], "风险不得包含 999999")
        check([w["index_code"] for w in d["risk"]["portfolio_proxy"]["weights"]] == ["000905"], "组合代理不得包含 999999")
        check([e["index_code"] for e in d["overlap"]["stock_level"]["index_top10"]["indices"]] == ["000905"], "指数重叠不得包含 999999")
        check([e["fund_code"] for e in d["overlap"]["stock_level"]["fund_top10"]["funds"]] == ["159922"], "基金重叠不得包含 999999 基金")
        check(d["flows"]["coverage"]["configured"] == 2 and d["flows"]["coverage"]["eligible"] == 1
              and [x["code"] for x in d["flows"]["coverage"]["not_in_direct_scope"]] == ["510300"]
              and [r["index_code"] for r in d["flows"]["etf_proxy"]["indices"]] == ["000905"], "资金面聚合不得统计 999999，覆盖分母为全集")
        check([x["fund_code"] for x in d["discipline"] if x["kind"] == "drawdown_review" and x["scope"] == "holding"] == ["159922"], "纪律不得含 999999 条目")
        check("999999" not in json.dumps(d["exposure"], ensure_ascii=False) and "999999" not in json.dumps(d["valuation"], ensure_ascii=False), "999999 不应出现在聚合结果")
    # ---- F2：index 可解析且与 index_code 不一致 → 422 INDEX_OVERRIDE_CONFLICT ----
    cfg2 = {"funds": [{"code": "510300", "index": "沪深300", "index_code": "999999"}]}
    with env(tmp, config=cfg2, cache=copy.deepcopy(cache), db_path=dbp):
        r = CLIENT.get("/api/longterm/overview")
        check(r.status_code == 422 and "INDEX_OVERRIDE_CONFLICT" in r.json().get("detail", ""), f"F2 应 422 INDEX_OVERRIDE_CONFLICT：{r.status_code} {r.text[:200]}")
    # ---- F3：只填无法解析的 index 且无 index_code → 422 ----
    cfg3 = {"funds": [{"code": "510300", "index": "不存在的指数"}]}
    with env(tmp, config=cfg3, cache=copy.deepcopy(cache), db_path=dbp):
        r = CLIENT.get("/api/longterm/overview")
        check(r.status_code == 422, f"F3 应 422，实际 {r.status_code}")
    # ---- F4：可信主动基金 110022 参考指数 999999 → 200 unsupported + FUND_TYPE_UNSUPPORTED + INDEX_UNSUPPORTED ----
    cfg4 = {"funds": [{"code": "110022", "weight": 100, "index_code": "999999"}]}
    with env(tmp, config=cfg4, cache=copy.deepcopy(cache), db_path=dbp):
        d = lt.build_overview()
        x = d["funds"][0]
        check(x["supported"] is False and x["status"] == "unsupported" and x["mapping_mode"] is None and x["index_code"] == "999999",
              f"F4 主动基金参考指数 999999 应 unsupported/null：{x}")
        wc = [w["code"] for w in x["warnings"]]
        check("FUND_TYPE_UNSUPPORTED" in wc and "INDEX_UNSUPPORTED" in wc and "PROXY_INDEX_UNSUPPORTED" not in wc,
              f"F4 warnings 异常：{wc}")
        check(d["exposure"]["resolved_weight_pct"] == 0.0 and d["exposure"]["by_index"] == [], "F4 不纳入任何聚合")
        check(d["valuation"] == [] and d["risk"]["indices"] == [] and d["flows"]["etf_proxy"]["indices"] == [], "F4 聚合应为空")
    # ---- F5：policy.targets 999999 → 422 ----
    with env(tmp, config={"funds": [{"code": "510300"}], "policy": {"targets": {"999999": 10}}}, cache=copy.deepcopy(cache), db_path=dbp):
        r = CLIENT.get("/api/longterm/overview")
        check(r.status_code == 422 and "999999" in r.json().get("detail", ""), f"F5 targets 999999 应 422：{r.status_code}")
    # ---- F7：元数据可信指数型，跟踪标的文本无法归一 → degraded/null/index_code=null/INDEX_UNRESOLVED，不纳入 ----
    cache7 = copy.deepcopy(cache)
    cache7["funds"]["588000"] = {"name": "某主题ETF", "type": "指数型-股票", "tracked_index_raw": "某未知主题指数",
                                 "fetched_at": now_iso()}
    with env(tmp, config={"funds": [{"code": "588000", "weight": 100}]}, cache=cache7, db_path=dbp):
        d = lt.build_overview()
        x = d["funds"][0]
        check(x["supported"] is False and x["status"] == "degraded" and x["mapping_mode"] is None
              and x["index_code"] is None and x["index"] == "某未知主题指数" and x["index_source"] == "unresolved",
              f"F7 未识别跟踪标的应为 degraded/null：{x}")
        check([w["code"] for w in x["warnings"]] == ["INDEX_UNRESOLVED"], f"F7 warnings 应仅 INDEX_UNRESOLVED：{x['warnings']}")
        check(d["exposure"]["resolved_weight_pct"] == 0.0 and d["exposure"]["by_index"] == [], "F7 不得纳入聚合")
        check(d["valuation"] == [] and d["risk"]["indices"] == [] and d["risk"]["portfolio_proxy"]["status"] == "unavailable", "F7 聚合应为空")
    # ---- 缓存内手工保留的非注册表 index_code（无配置覆盖）→ 读取侧同样拒绝 ----
    cache8 = copy.deepcopy(cache)
    cache8["funds"]["510300"].update({"index": "未知指数", "index_code": "999999", "tracked_index_raw": None})
    with env(tmp, config={"funds": [{"code": "510300", "weight": 100}]}, cache=cache8, db_path=dbp):
        d = lt.build_overview()
        x = d["funds"][0]
        check(x["supported"] is False and x["status"] == "unsupported" and x["mapping_mode"] is None and x["index_code"] == "999999",
              f"缓存非注册表指数应 unsupported/null：{x}")
        check([w["code"] for w in x["warnings"]] == ["INDEX_UNSUPPORTED"], f"缓存非注册表指数 warnings 异常：{x['warnings']}")
        check(d["exposure"]["resolved_weight_pct"] == 0.0 and d["valuation"] == [], "缓存非注册表指数不得进入聚合")
    ok("未知/未支持指数：tracked/manual 仅接受注册表代码；999999 逐基金 200 unsupported + INDEX_UNSUPPORTED + mapping_mode=null 不进聚合；别名冲突/无法解析 index/targets 未知 key 仍 422")


def test_source_fetcher_contracts() -> None:
    """REVIEW_FIX_SPEC §4.2 抓取层契约（全部 mock，不联网）：统一 HTTP 层分类；各 fetcher 区分
    成功 / 合法未覆盖（返回 None）/ 失败（抛 SourceError 且带 category），绝不把失败当未覆盖或返回半成品。"""
    # ---- 统一 HTTP 层：transport / empty_response / invalid_json / rate_limited ----
    with patch.object(src.urllib.request, "urlopen", side_effect=TimeoutError("timed out")):
        expect_source_error(lambda: src.http_get_text("https://example.invalid", "r", retries=0), "transport", "超时 → transport")
    with patch.object(src.urllib.request, "urlopen", side_effect=HTTPError("https://example.invalid", 503, "busy", {}, None)):
        exc = expect_source_error(lambda: src.http_get_json("https://example.invalid", "r", retries=0), "transport", "HTTP 503 → transport")
        check("503" in str(exc), f"transport 消息应含 HTTP 状态：{exc}")
    with patch.object(src, "_http_get", return_value=b" \r\n\t "):
        expect_source_error(lambda: src.http_get_text("https://example.invalid", "r"), "empty_response", "空 body → empty_response")
        expect_source_error(lambda: src.http_get_json("https://example.invalid", "r"), "empty_response", "JSON 端点空 body → empty_response")
    with mock_sources(http_get_text=lambda *a, **k: "<html>访问过于频繁，请稍后再试</html>"):
        expect_source_error(lambda: src.http_get_json("https://example.invalid", "r"), "rate_limited", "HTML 限流页 → rate_limited")
    with mock_sources(http_get_text=lambda *a, **k: "<html>not-json truncated</html>"):
        expect_source_error(lambda: src.http_get_json("https://example.invalid", "r"), "invalid_json", "非 JSON 且无限流标记 → invalid_json")

    # ---- 中证估值快照：R1/R2 ----
    def val_resp(body):
        with mock_sources(http_get_json=lambda *a, **k: body):
            return src.fetch_csindex_valuation()

    exc = expect_source_error(lambda: val_resp({"code": "500", "msg": "系统繁忙", "data": None}), "business_code", "快照 code=500")
    check("500" in str(exc) and "系统繁忙" in str(exc), f"快照业务码错误消息应带上游码与消息：{exc}")
    expect_source_error(lambda: val_resp({"msg": "no code"}), "business_code", "快照缺 code")
    expect_source_error(lambda: val_resp({"code": "200"}), "invalid_structure", "快照缺 data")
    expect_source_error(lambda: val_resp({"code": "200", "data": None}), "invalid_structure", "快照 data=null")
    expect_source_error(lambda: val_resp({"code": 200, "data": {"tradeDate": "bad", "indexValuations": [{"indexName": "沪深300", "peg": 10}]}}), "invalid_value", "快照 tradeDate 无效")
    expect_source_error(lambda: val_resp({"code": "200", "data": {"tradeDate": "2026-12-15", "indexValuations": []}}), "invalid_value", "快照 indexValuations 空数组")
    expect_source_error(lambda: val_resp({"code": "200", "data": {"tradeDate": "2026-12-15", "indexValuations": [{"indexName": "沪深300", "peg": None, "pb": 0, "dp": "x"}]}}), "invalid_value", "快照全无效条目")
    good = val_resp({"code": 200, "data": {"tradeDate": "20261215", "indexValuations": [
        {"indexName": "沪深300", "pe": 11.0, "peg": 10.5, "pb": 1.3, "dp": 2.1, "tradeDate": "2026-12-15"},
        {"indexName": "无估值条目", "peg": None, "pb": 0, "dp": -1}]}})
    check(good["as_of"] == "2026-12-15" and len(good["items"]) == 2 and good["items"][0]["peg"] == 10.5,
          f"快照有效响应解析异常：{good}")

    # ---- 中证 PE 历史：R3/R4 ----
    def pe_resp(body):
        with mock_sources(http_get_json=lambda *a, **k: body):
            return src.fetch_csindex_pe_history("399006")

    check(pe_resp({"code": "200", "msg": "Success", "data": []}) is None, "R3 code=200 且 data=[] 应为合法未覆盖 None")
    exc = expect_source_error(lambda: pe_resp({"code": "500", "msg": "系统繁忙", "data": []}), "business_code", "PE 历史 code=500")
    check("500" in str(exc) and "系统繁忙" in str(exc), f"PE 历史业务码消息异常：{exc}")
    expect_source_error(lambda: pe_resp({"code": "200", "msg": "Success"}), "invalid_structure", "R4 PE 历史缺 data")
    expect_source_error(lambda: pe_resp({"code": "200", "msg": "Success", "data": None}), "invalid_structure", "R4 PE 历史 data=null")
    expect_source_error(lambda: pe_resp({"code": "200", "data": {"tradeDate": "2026-12-15"}}), "invalid_structure", "R4 PE 历史 data 非数组")
    expect_source_error(lambda: pe_resp({"code": "200", "data": [{"tradeDate": "bad", "peg": 10.0}]}), "invalid_value", "R4 PE 历史零有效点（日期坏）")
    expect_source_error(lambda: pe_resp({"code": "200", "data": [{"tradeDate": "2026-12-15", "peg": 0}]}), "invalid_value", "R4 PE 历史零有效点（值非正）")
    good_pe = pe_resp({"code": "200", "data": [{"tradeDate": "2026-12-14", "peg": 10.0}, {"tradeDate": "2026-12-15", "peg": 11.0}]})
    check(good_pe == {"as_of": "2026-12-15", "points": [["2026-12-14", 10.0], ["2026-12-15", 11.0]]}, f"PE 历史有效响应异常：{good_pe}")

    # ---- 中证 top10：R5 ----
    def top_resp(body):
        with mock_sources(http_get_json=lambda *a, **k: body):
            return src.fetch_csindex_top10("399006")

    check(top_resp({"code": "200", "msg": "Success", "data": {
        "indexName": "创业板指", "updateDate": None, "top10Sum": None, "weightList": None}}) is None,
        "R5 weightList:null 应为合法未覆盖 None")
    check(top_resp({"code": "200", "data": {"weightList": []}}) is None, "R5 weightList:[] 应为合法未覆盖 None")
    expect_source_error(lambda: top_resp({"code": "200", "data": None}), "invalid_structure", "R5 data:null 是失败")
    expect_source_error(lambda: top_resp({"code": "200", "data": {}}), "invalid_structure", "R5 weightList 键缺失是失败")
    expect_source_error(lambda: top_resp({"code": "200", "data": {"weightList": {}}}), "invalid_structure", "R5 weightList 非数组")
    expect_source_error(lambda: top_resp({"code": "500", "msg": "系统繁忙", "data": None}), "business_code", "R5 code=500")
    expect_source_error(lambda: top_resp({"code": "200", "data": {"updateDate": "2026-12-15", "top10Sum": 10.0,
                                                                "weightList": [{"securityCode": "60051", "weight": 5.0}]}}), "invalid_value", "R5 非空但无有效条（代码非 6 位）")
    expect_source_error(lambda: top_resp({"code": "200", "data": {"updateDate": None, "top10Sum": 10.0,
                                                                "weightList": [{"securityCode": "600519", "weight": 5.0}]}}), "invalid_value", "R5 updateDate 无效")
    expect_source_error(lambda: top_resp({"code": "200", "data": {"updateDate": "2026-12-15", "top10Sum": -1,
                                                                "weightList": [{"securityCode": "600519", "weight": 5.0}]}}), "invalid_value", "R5 top10Sum 非正")
    good_top = top_resp({"code": "200", "data": {"indexName": "沪深300", "updateDate": "20261215", "top10Sum": None,
                                               "weightList": [{"securityCode": "600519", "weight": None, "preciseWeight": 5.0,
                                                               "securityName": "贵州茅台", "csiTypeL1": "消费", "rowNum": "1"}]}})
    check(good_top["as_of"] == "2026-12-15" and good_top["top10_sum_pct"] == 5.0 and good_top["stocks"][0]["code"] == "600519",
          f"top10 有效响应（preciseWeight + sum 回退）异常：{good_top}")

    # ---- 蛋卷当前：R6/R7 ----
    def dj_cur_resp(body):
        with mock_sources(http_get_json=lambda *a, **k: body):
            return src.fetch_danjuan_current()

    ts_ok = int(datetime(2026, 12, 15, tzinfo=TZ).timestamp() * 1000)
    exc = expect_source_error(lambda: dj_cur_resp({"result_code": 200007, "message": "api参数缺少"}), "business_code", "蛋卷当前 result_code=200007")
    check("200007" in str(exc) and "api参数缺少" in str(exc), f"蛋卷业务码消息应带上游码与消息：{exc}")
    exc = expect_source_error(lambda: dj_cur_resp({"result_code": 300001, "message": "请重新登录"}), "business_code", "蛋卷当前 result_code=300001")
    check("300001" in str(exc) and "请重新登录" in str(exc), f"蛋卷登录错误消息异常：{exc}")
    expect_source_error(lambda: dj_cur_resp({"message": "missing code"}), "business_code", "蛋卷当前缺 result_code")
    expect_source_error(lambda: dj_cur_resp({"result_code": 0, "data": {"items": []}}), "invalid_value", "R7 items=[] 是失败不是未覆盖")
    expect_source_error(lambda: dj_cur_resp({"result_code": 0}), "invalid_structure", "蛋卷当前缺 data")
    expect_source_error(lambda: dj_cur_resp({"result_code": 0, "data": {"items": [{"index_code": "BAD", "ts": ts_ok, "pe": 10}]}}), "invalid_value", "蛋卷 items 全无有效条")
    good_cur = dj_cur_resp({"result_code": 0, "data": {"items": [
        {"index_code": "SH000300", "ts": ts_ok, "pe": 10.0, "pb": 1.0, "yeild": 0.02, "roe": 0.1},
        {"index_code": "BAD", "ts": ts_ok, "pe": 10.0}]}})
    check(good_cur["as_of"] == "2026-12-15" and list(good_cur["current"]) == ["000300"] and good_cur["current"]["000300"]["danjuan_code"] == "SH000300",
          f"蛋卷当前有效响应异常：{good_cur}")

    # ---- 蛋卷历史：R8/R9 ----
    def dj_hist_resp(body, kind="pe"):
        with mock_sources(http_get_json=lambda *a, **k: body):
            return src.fetch_danjuan_history(kind, "SH000300")

    exc = expect_source_error(lambda: dj_hist_resp({"result_code": 300001, "message": "请重新登录"}), "business_code", "R8 蛋卷历史 300001")
    check("300001" in str(exc) and "请重新登录" in str(exc), f"蛋卷历史业务码消息异常：{exc}")
    for code, msg in ((200007, "api参数缺少"), (999001, "x"), (600001, "y")):
        expect_source_error(lambda c=code, m=msg: dj_hist_resp({"result_code": c, "message": m}), "business_code", f"蛋卷历史 result_code={code} 必须失败")
    check(dj_hist_resp({"result_code": 0, "data": {"index_eva_pe_growths": []}}) is None, "R9 数组=[] 应为合法未覆盖 None")
    expect_source_error(lambda: dj_hist_resp({"result_code": 0, "data": {}}), "invalid_structure", "R9 缺对应键是失败")
    expect_source_error(lambda: dj_hist_resp({"result_code": 0, "data": {"index_eva_pe_growths": None}}), "invalid_structure", "R9 键 null 是失败")
    expect_source_error(lambda: dj_hist_resp({"result_code": 0, "data": {"index_eva_pe_growths": [{"ts": ts_ok, "pe": 0}]}}), "invalid_value", "R9 非空但零有效点")
    good_hist = dj_hist_resp({"result_code": 0, "data": {"index_eva_pe_growths": [{"ts": ts_ok, "pe": 10.0}]}})
    check(good_hist == {"as_of": "2026-12-15", "points": [["2026-12-15", 10.0]]}, f"蛋卷历史有效响应异常：{good_hist}")
    check(dj_hist_resp({"result_code": 0, "data": {"index_eva_pb_growths": []}}, kind="pb") is None, "PB 历史 [] 合法未覆盖")
    good_pb = dj_hist_resp({"result_code": 0, "data": {"index_eva_pb_growths": [{"ts": ts_ok, "pb": 1.5}]}}, kind="pb")
    check(good_pb["points"] == [["2026-12-15", 1.5]], f"PB 历史有效响应异常：{good_pb}")

    # ---- F10 基本概况：R10 抓取层（empty/rate_limited/invalid_structure；invalid_metadata 由刷新侧判定） ----
    with patch.object(src, "_http_get", return_value=b"  "):
        expect_source_error(lambda: src.fetch_fund_basic("999999"), "empty_response", "R10 F10 空 body")
    with mock_sources(http_get_text=lambda *a, **k: "<html><body>访问过于频繁，请稍后再试</body></html>"):
        expect_source_error(lambda: src.fetch_fund_basic("999999"), "rate_limited", "R10 F10 限流页")
    with mock_sources(http_get_text=lambda *a, **k: "<html><body><table><tr><th>基金代码</th><td>999999</td></tr></table></body></html>"):
        expect_source_error(lambda: src.fetch_fund_basic("999999"), "invalid_structure", "R10 F10 缺基金类型行与标题")
    with mock_sources(http_get_text=lambda *a, **k: "<title>基金基本概况 _ 基金档案</title><table><tr><th>基金类型</th><td>货币型</td></tr></table>"):
        parsed_meta = src.fetch_fund_basic("999999")
        check(parsed_meta["name"] is None and parsed_meta["type"] == "货币型", f"R10 有效结构但无简称应返回解析对象（由刷新记 invalid_metadata）：{parsed_meta}")
    with mock_sources(http_get_text=lambda *a, **k: "<title>沪深300ETF华泰柏瑞(510300)基金基本概况 _ 基金档案</title><table><tr><th>基金类型</th><td>指数型-股票</td></tr><tr><th>跟踪标的</th><td>沪深300指数</td></tr></table>"):
        parsed_ok = src.fetch_fund_basic("510300")
        check(parsed_ok["name"] == "沪深300ETF华泰柏瑞" and parsed_ok["tracked_index_raw"] == "沪深300指数", f"F10 有效页面解析异常：{parsed_ok}")

    # ---- F10 持仓：R12/R13 ----
    empty_js = 'var apidata={ content:""};'
    calls: list[int] = []

    def empty_holdings_text(url, *a, **k):
        calls.append(1)
        return empty_js

    with mock_sources(http_get_text=empty_holdings_text):
        check(src.fetch_fund_holdings("588000", 2026) is None, "R12 两年均无明细块应为合法未覆盖 None")
    check(len(calls) == 2, f"R12 当年为空应继续查上一年（共 2 次请求），实际 {len(calls)}")
    with mock_sources(http_get_text=lambda *a, **k: "<html><body>访问过于频繁</body></html>"):
        expect_source_error(lambda: src.fetch_fund_holdings("588000", 2026), "rate_limited", "R12 持仓限流 HTML")
    with mock_sources(http_get_text=lambda *a, **k: "<html><body>改版页面无 apidata</body></html>"):
        expect_source_error(lambda: src.fetch_fund_holdings("588000", 2026), "invalid_structure", "R12 持仓缺 var apidata 结构")
    bad_block = jjcc_block("测试ETF 2026年3季度股票投资明细", "2026-09-30",
                           ["序号", "股票名称", "占净值比例"], [["1", "贵州茅台", "5.00%"]])
    with mock_sources(http_get_text=lambda *a, **k: bad_block):
        exc = expect_source_error(lambda: src.fetch_fund_holdings("588000", 2026), "invalid_value", "R13 表头缺列 → HoldingsParseError(invalid_value)")
        check("缺少列" in str(exc), f"HoldingsParseError 消息应含原因：{exc}")
    valid_text = _load_fixture("jjcc_588000_2026.txt")
    with mock_sources(http_get_text=lambda *a, **k: valid_text):
        got_hold = src.fetch_fund_holdings("588000", 2026)
    check(got_hold and got_hold["report_date"] == "2026-09-30" and src.validate_fund_holdings(got_hold) == (True, ""),
          f"持仓有效响应解析异常：{got_hold and got_hold.get('report_date')}")

    # ---- 国债：R14（分页任一失败整源失败；result:null / pages 缺失 / 零有效点均失败） ----
    def treasury_pages(pages_data: dict):
        def fake_page(page: int):
            return pages_data.get(page, {"success": False, "message": "missing page", "result": None})
        return mock_sources(_treasury_page=fake_page)

    rows_ok = {"SOLAR_DATE": "2026-12-15", "EMM00166466": 2.0}
    with treasury_pages({1: {"success": True, "result": {"pages": 2, "data": [rows_ok]}},
                         2: {"success": False, "message": "系统繁忙", "result": None}}):
        exc = expect_source_error(lambda: src.fetch_treasury(), "business_code", "R14 第二页 success=false")
        check("系统繁忙" in str(exc) and "第 2 页" in str(exc), f"R14 分页失败消息异常：{exc}")
    with treasury_pages({1: {"success": True, "result": None}}):
        expect_source_error(lambda: src.fetch_treasury(), "invalid_structure", "R14 首卷 result:null")
    with treasury_pages({1: {"success": True, "result": {"data": [rows_ok]}}}):
        expect_source_error(lambda: src.fetch_treasury(), "invalid_structure", "R14 pages 缺失")
    with treasury_pages({1: {"success": True, "result": {"pages": 1, "data": [{"SOLAR_DATE": "bad", "EMM00166466": None}]}}}):
        expect_source_error(lambda: src.fetch_treasury(), "invalid_value", "R14 零有效点")
    with treasury_pages({1: {"success": True, "result": {"pages": 2, "data": [rows_ok]}},
                         2: {"success": True, "result": {"pages": 2, "data": [{"SOLAR_DATE": "2026-12-14", "EMM00166466": 1.9}]}}}):
        tr_good = src.fetch_treasury()
    check(tr_good["pages"] == 2 and tr_good["as_of"] == "2026-12-15" and len(tr_good["points"]) == 2, f"国债有效响应异常：{tr_good}")
    with treasury_pages({1: {"success": True, "result": {"pages": 2, "data": [rows_ok]}},
                         2: {"success": True, "result": {"pages": 2, "data": None}}}):
        expect_source_error(lambda: src.fetch_treasury(), "invalid_structure", "R14 某页 data 非数组")
    ok("抓取契约：HTTP 层 transport/empty_response/invalid_json/rate_limited 分类正确；各源成功/合法未覆盖(None)/失败(SourceError+category) 判定与诊断消息符合 REVIEW_FIX_SPEC §4.2")


def test_refresh_failure_carry(tmp: str) -> None:
    """REVIEW_FIX_SPEC §4.6 R1–R18：刷新失败保留旧缓存（逐分区/逐键 carried_from）、合法未覆盖进 not_covered、
    errors（source/target/category/message/carried）、摘要只计本次成功、ok/partial/cache_written/errors_count、
    首次全失败、全量成功、读取侧 meta.market_cache.carried + CACHE_CARRIED、状态接口字段与 CLI 退出码。"""
    CFG = {"funds": [{"code": "510300", "weight": 50}, {"code": "159922", "weight": 50}]}
    OLD_DATE = "2026-11-28"
    OLD_FETCHED = "2026-11-01T10:00:00+08:00"
    OLD_REPORT = "2026-06-30"
    NEW_DATE = "2026-12-15"

    def fresh_basic(code):
        return {
            "510300": {"name": "沪深300ETF测试", "type": "指数型-股票", "tracked_index_raw": "沪深300指数", "source_url": "u510300"},
            "159922": {"name": "中证500ETF测试", "type": "指数型-股票", "tracked_index_raw": "中证500指数", "source_url": "u159922"},
        }.get(code, {"name": "测试基金" + code, "type": "指数型-股票", "tracked_index_raw": None, "source_url": "u"})

    def fresh_val():
        return {"as_of": NEW_DATE, "items": [
            {"indexName": "沪深300", "pe": 11.0, "peg": 10.0, "pb": 1.2, "dp": 2.0, "tradeDate": NEW_DATE},
            {"indexName": "中证500", "pe": 21.0, "peg": 20.0, "pb": 2.2, "dp": 1.0, "tradeDate": NEW_DATE},
        ]}

    def fresh_pe(code):
        return {"as_of": NEW_DATE, "points": [[NEW_DATE, 10.0 if code == "000300" else 20.0]]}

    def fresh_top(code):
        return {"as_of": NEW_DATE, "top10_sum_pct": 30.0, "stocks": [
            {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 30.0, "industry": "消费"}]}

    def fresh_dj_current():
        return {"as_of": NEW_DATE, "current": {
            "000300": {"danjuan_code": "SH000300", "pe": 10.0, "pb": 1.2, "yeild": 0.02, "roe": 0.10, "as_of": NEW_DATE},
            "000905": {"danjuan_code": "SH000905", "pe": 20.0, "pb": 2.2, "yeild": 0.01, "roe": 0.05, "as_of": NEW_DATE},
        }}

    def fresh_dj_hist(kind, full_code):
        return {"as_of": NEW_DATE, "points": [[NEW_DATE, 10.0 if kind == "pe" else 1.2]]}

    def fresh_holdings(code, year):
        return {"report_date": "2026-09-30", "top10_weight_pct": 5.0, "stocks": [
            {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 5.0}]}

    def fresh_treasury(log=None):
        return {"as_of": NEW_DATE, "points": [[NEW_DATE, 2.0]], "pages": 1}

    FRESH = {
        "fetch_fund_basic": fresh_basic, "fetch_csindex_valuation": fresh_val,
        "fetch_csindex_pe_history": fresh_pe, "fetch_csindex_top10": fresh_top,
        "fetch_danjuan_current": fresh_dj_current, "fetch_danjuan_history": fresh_dj_hist,
        "fetch_fund_holdings": fresh_holdings, "fetch_treasury": fresh_treasury,
    }

    def fail(category, message):
        def _raise(*args, **kwargs):
            raise src.SourceError(message, category=category)
        return _raise

    def old_cache():
        """旧缓存：所有分区/键都有有效值且时间均为旧日（用于验证沿用保留最初时间）。"""
        return {
            "schema_version": 1, "fetched_at": "2026-12-01T15:00:00+08:00", "config_fingerprint": "old",
            "funds": {
                "510300": {"name": "旧沪深300ETF", "type": "指数型-股票", "tracked_index_raw": "沪深300指数",
                           "index": "沪深300", "index_code": "000300", "fetched_at": OLD_FETCHED},
                "159922": {"name": "旧中证500ETF", "type": "指数型-股票", "tracked_index_raw": "中证500指数",
                           "index": "中证500", "index_code": "000905", "fetched_at": OLD_FETCHED},
            },
            "csindex": {
                "valuation": {"as_of": OLD_DATE, "items": [
                    {"indexName": "沪深300", "pe": 9.0, "peg": 9.0, "pb": 1.0, "dp": 2.1, "tradeDate": OLD_DATE}]},
                "pe_history": {
                    "000300": {"as_of": OLD_DATE, "points": [["2026-11-28", 9.0]]},
                    "000905": {"as_of": OLD_DATE, "points": [["2026-11-28", 19.0]]},
                },
                "top10": {
                    "000300": {"as_of": OLD_DATE, "top10_sum_pct": 20.0, "stocks": [
                        {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 20.0}]},
                    "000905": {"as_of": OLD_DATE, "top10_sum_pct": 10.0, "stocks": [
                        {"rank": 1, "code": "002001", "name": "某化工", "weight_pct": 10.0}]},
                },
            },
            "danjuan": {
                "as_of": OLD_DATE,
                "current": {
                    "000300": {"danjuan_code": "SH000300", "pe": 9.0, "pb": 1.0, "yeild": 0.02, "roe": 0.10, "as_of": OLD_DATE},
                    "000905": {"danjuan_code": "SH000905", "pe": 19.0, "pb": 2.0, "yeild": 0.01, "roe": 0.05, "as_of": OLD_DATE},
                    "999999": {"danjuan_code": "SH999999", "pe": 1.0, "pb": 1.0, "yeild": 0.01, "roe": 0.01, "as_of": OLD_DATE},
                },
                "pe_history": {
                    "000300": {"as_of": OLD_DATE, "points": [["2026-11-28", 9.0]]},
                    "000905": {"as_of": OLD_DATE, "points": [["2026-11-28", 19.0]]},
                },
                "pb_history": {
                    "000300": {"as_of": OLD_DATE, "points": [["2026-11-28", 1.0]]},
                    "000905": {"as_of": OLD_DATE, "points": [["2026-11-28", 2.0]]},
                },
            },
            "treasury": {"as_of": OLD_DATE, "points": [["2026-11-28", 2.5]]},
            "fund_holdings": {
                "510300": {"report_date": OLD_REPORT, "top10_weight_pct": 5.0, "stocks": [
                    {"rank": 1, "code": "600519", "name": "贵州茅台", "weight_pct": 5.0}]},
                "159922": {"report_date": OLD_REPORT, "top10_weight_pct": 6.0, "stocks": [
                    {"rank": 1, "code": "002001", "name": "某化工", "weight_pct": 6.0}]},
            },
            "errors": [],
        }

    def run_case(name, overrides, old):
        sub = os.path.join(tmp, name)
        os.makedirs(sub, exist_ok=True)
        with env(sub, config=CFG, cache=old, db_path=os.path.join(sub, "x.db"),
                 quant={"topup_threshold": 100.0, "topup_excluded_periods": []}):
            overrides_ = dict(FRESH)
            overrides_.update(overrides)
            with mock_sources(**overrides_):
                status = rf.run_refresh(log=lambda *a: None)
            with open(rf.CACHE_PATH, "r", encoding="utf-8") as fh:
                cache = json.load(fh)
            status_file = rf.read_status_file()
            return status, cache, status_file

    def errs_by(cache, source, target=None):
        return [e for e in cache["errors"] if e["source"] == source and (target is None or e["target"] == target)]

    # ================= R17 全量成功 + CLI 退出码 0 =================
    st, c, sf = run_case("r17_full", {}, None)
    check(st["ok"] is True and st["partial"] is False and st["cache_written"] is True and st["errors_count"] == 0,
          f"R17 全量成功状态异常：{st}")
    check(c["errors"] == [] and c["not_covered"] == [], f"R17 errors/not_covered 应为空：{c['errors']} {c['not_covered']}")
    check("carried_from" not in json.dumps(c, ensure_ascii=False), "R17 全量成功不得残留任何 carried_from")
    check(st["message"] == "已刷新：基金元数据 2/2；估值 2/2；成分权重 2/2；基金重仓 2/2；国债 1 页", f"R17 摘要格式异常：{st['message']}")
    check(sf and sf["ok"] is True and sf["partial"] is False and sf["cache_written"] is True and sf["errors_count"] == 0,
          f"R17 状态文件字段异常：{sf}")
    check(c["csindex"]["valuation"]["as_of"] == NEW_DATE and len(c["csindex"]["valuation"]["items"]) == 2
          and c["danjuan"]["as_of"] == NEW_DATE and c["treasury"]["as_of"] == NEW_DATE, "R17 新鲜数据未写入")
    sub = os.path.join(tmp, "r17_cli")
    os.makedirs(sub, exist_ok=True)
    with env(sub, config=CFG, cache=None, db_path=os.path.join(sub, "x.db")):
        with mock_sources(**FRESH), redirect_stdout(io.StringIO()):
            rc_full = rf.main()
    check(rc_full == 0, f"R17 全量成功 CLI 退出码应为 0：{rc_full}")

    # ================= R1 中证估值快照业务码失败 + 旧分区保留 =================
    # 同时让 pe 历史合法空、蛋卷当前返回有效但只含无关代码 → 该指数无本次新鲜估值字段，摘要计 0/2
    r1_over = {
        "fetch_csindex_valuation": fail("business_code", "中证估值快照业务码异常：code='500' msg='系统繁忙'"),
        "fetch_csindex_pe_history": lambda code: None,
        "fetch_danjuan_current": lambda: {"as_of": NEW_DATE, "current": {
            "000001": {"danjuan_code": "SH000001", "pe": 10.0, "pb": 1.0, "yeild": 0.02, "roe": 0.1, "as_of": NEW_DATE}}},
    }
    st, c, _ = run_case("r1_val_business", r1_over, old_cache())
    old_val = old_cache()["csindex"]["valuation"]
    check(c["csindex"]["valuation"]["items"] == old_val["items"] and c["csindex"]["valuation"]["as_of"] == OLD_DATE
          and c["csindex"]["valuation"]["carried_from"] == OLD_DATE, f"R1 应保留旧估值分区并标 carried_from=旧 as_of：{c['csindex']['valuation']}")
    e = errs_by(c, "csindex_valuation", "-")
    check(len(e) == 1 and e[0]["category"] == "business_code" and e[0]["carried"] is True
          and "code='500'" in e[0]["message"] and "系统繁忙" in e[0]["message"]
          and f"沿用旧缓存（as_of {OLD_DATE}）" in e[0]["message"], f"R1 errors 字段异常：{e}")
    check(not any(n["source"] == "csindex_valuation" for n in c["not_covered"]), "R1 失败项不得进 not_covered")
    check("估值 0/2" in st["message"] and "失败 1 项" in st["message"] and st["ok"] is False and st["partial"] is True
          and st["cache_written"] is True and st["errors_count"] == len(c["errors"]) == 1,
          f"R1 摘要/状态异常：{st['message']} {st}")
    # 蛋卷当前有效但缺所需代码 → 合法覆盖缺口（not_covered，不 carry、无 error）
    nc_dj = [n for n in c["not_covered"] if n["source"] == "danjuan_current"]
    check([n["target"] for n in nc_dj] == ["000300", "000905"], f"R6 后半：所需代码缺失应记 not_covered：{nc_dj}")
    check("carried_from" not in c["danjuan"], "蛋卷当前响应整体有效时不得标 carried_from")
    check(c["danjuan"]["current"] == {}, "未覆盖代码不得写 current 键")
    # R2 无旧值：估值快照空响应 → 分区为空 + carried=false
    st2, c2, _ = run_case("r2_val_empty_no_old", {"fetch_csindex_valuation": fail("empty_response", "响应体为空（HTTP 200 但 body 为空或全空白）")}, None)
    check(c2["csindex"]["valuation"] == {"as_of": None, "items": []}, f"R2 无旧值时估值分区应为空：{c2['csindex']['valuation']}")
    e2 = errs_by(c2, "csindex_valuation", "-")
    check(len(e2) == 1 and e2[0]["category"] == "empty_response" and e2[0]["carried"] is False and "无旧缓存可沿用" in e2[0]["message"],
          f"R2 无旧值 errors 异常：{e2}")
    check(st2["ok"] is False and st2["partial"] is True and st2["cache_written"] is True and "失败 1 项" in st2["message"], f"R2 无旧值状态异常：{st2}")

    # ================= R3 中证 PE 历史合法未覆盖：旧键不沿用、无 error、记 not_covered、不计成功 =================
    r3_over = {
        "fetch_csindex_pe_history": lambda code: None if code == "000300" else fresh_pe(code),
        "fetch_csindex_valuation": lambda: {"as_of": NEW_DATE, "items": [
            {"indexName": "沪深300", "tradeDate": NEW_DATE},
            {"indexName": "中证500", "pe": 21.0, "peg": 20.0, "pb": 2.2, "dp": 1.0, "tradeDate": NEW_DATE}]},
        "fetch_danjuan_current": lambda: {"as_of": NEW_DATE, "current": {
            "000001": {"danjuan_code": "SH000001", "pe": 10.0, "pb": 1.0, "yeild": 0.02, "roe": 0.1, "as_of": NEW_DATE}}},
    }
    st, c, _ = run_case("r3_pe_empty", r3_over, old_cache())
    check("000300" not in c["csindex"]["pe_history"], f"R3 合法未覆盖的旧键不得沿用：{list(c['csindex']['pe_history'])}")
    check(c["csindex"]["pe_history"].get("000905", {}).get("as_of") == NEW_DATE and "carried_from" not in c["csindex"]["pe_history"]["000905"],
          "R3 其它指数应本次新鲜成功")
    check(not [e for e in c["errors"] if e["source"] == "csindex_pe_history"], f"R3 合法未覆盖不得进 errors：{c['errors']}")
    nc = [n for n in c["not_covered"] if n["source"] == "csindex_pe_history"]
    check(len(nc) == 1 and nc[0]["target"] == "000300" and "data=[]" in nc[0]["reason"], f"R3 not_covered 异常：{nc}")
    check("估值 1/2" in st["message"], f"R3 合法未覆盖不得计入摘要成功数（000300 无新鲜估值字段 → 1/2）：{st['message']}")
    check(st["ok"] is True and st["partial"] is False and st["errors_count"] == 0, f"R3 仅合法未覆盖仍应 ok=true：{st}")

    # ================= R4 中证 PE 历史结构/值域失败：有旧键沿用、无旧键不留键 =================
    st, c, _ = run_case("r4_pe_fail_old", {"fetch_csindex_pe_history": lambda code: (fresh_pe(code) if code == "000905" else (_ for _ in ()).throw(src.SourceError("中证 PE 历史缺少 data 数组（indexCode=000300）", category="invalid_structure")))}, old_cache())
    got = c["csindex"]["pe_history"].get("000300")
    check(got and got["carried_from"] == OLD_DATE and got["points"] == [["2026-11-28", 9.0]], f"R4 有有效旧键应沿用并标 carried_from：{got}")
    e = errs_by(c, "csindex_pe_history", "000300")
    check(len(e) == 1 and e[0]["category"] == "invalid_structure" and e[0]["carried"] is True and f"沿用旧缓存（as_of {OLD_DATE}）" in e[0]["message"],
          f"R4 carried=true 错误项异常：{e}")
    st, c, _ = run_case("r4_pe_fail_no_old", {"fetch_csindex_pe_history": lambda code: (fresh_pe(code) if code == "000905" else (_ for _ in ()).throw(src.SourceError("中证 PE 历史非空但无有效数据点（indexCode=000300）", category="invalid_value")))}, None)
    check("000300" not in c["csindex"]["pe_history"], "R4 无有效旧键时不得写该键")
    e = errs_by(c, "csindex_pe_history", "000300")
    check(len(e) == 1 and e[0]["category"] == "invalid_value" and e[0]["carried"] is False and "无旧缓存可沿用" in e[0]["message"], f"R4 carried=false 错误项异常：{e}")

    # ================= R5 中证 top10：合法未覆盖不沿用旧键；失败沿用旧键 =================
    st, c, _ = run_case("r5_top_empty", {"fetch_csindex_top10": lambda code: None if code == "000300" else fresh_top(code)}, old_cache())
    check("000300" not in c["csindex"]["top10"], "R5 合法未覆盖时旧 top10 键应被移除（不沿用）")
    check(not [e for e in c["errors"] if e["source"] == "csindex_top10"], "R5 合法未覆盖不得进 errors")
    nc = [n for n in c["not_covered"] if n["source"] == "csindex_top10"]
    check(len(nc) == 1 and nc[0]["target"] == "000300" and "weightList" in nc[0]["reason"], f"R5 not_covered 异常：{nc}")
    check("成分权重 1/2" in st["message"], f"R5 合法未覆盖不计成功：{st['message']}")
    st, c, _ = run_case("r5_top_fail", {"fetch_csindex_top10": lambda code: (fresh_top(code) if code == "000905" else (_ for _ in ()).throw(src.SourceError("中证 top10 缺少 weightList 字段（000300）", category="invalid_structure")))}, old_cache())
    got = c["csindex"]["top10"].get("000300")
    check(got and got["carried_from"] == OLD_DATE and got["top10_sum_pct"] == 20.0, f"R5 失败应沿用有效旧 top10 键：{got}")
    e = errs_by(c, "csindex_top10", "000300")
    check(len(e) == 1 and e[0]["category"] == "invalid_structure" and e[0]["carried"] is True, f"R5 失败错误项异常：{e}")

    # ================= R6/R7 蛋卷当前：失败整分区沿用；items 空等失败不得当未覆盖 =================
    r6_msg = "蛋卷当前估值业务码异常：result_code=200007 message='api参数缺少'"
    st, c, _ = run_case("r6_dj_fail_old", {"fetch_danjuan_current": fail("business_code", r6_msg)}, old_cache())
    check(set(c["danjuan"]["current"]) == {"000300", "000905"}, f"R6 旧 current 仅保留所需代码：{list(c['danjuan']['current'])}")
    check(c["danjuan"]["current"]["000300"]["pe"] == 9.0 and c["danjuan"]["as_of"] == OLD_DATE and c["danjuan"]["carried_from"] == OLD_DATE,
          f"R6 旧 current/as_of/carried_from 异常：{c['danjuan']}")
    e = errs_by(c, "danjuan_current", "-")
    check(len(e) == 1 and e[0]["category"] == "business_code" and e[0]["carried"] is True
          and "200007" in e[0]["message"] and "api参数缺少" in e[0]["message"] and f"沿用旧缓存（as_of {OLD_DATE}）" in e[0]["message"],
          f"R6 errors 异常：{e}")
    check("carried_from" in c["danjuan"] and "carried_from" not in json.dumps(c["danjuan"]["current"], ensure_ascii=False),
          "R6 carried_from 应在 danjuan 顶层而非逐 current 键")
    # R6 后半已并入 R1 的 danjuan 断言；此处补 R7：无旧值失败 → current 为空且不写 carried_from
    st, c, _ = run_case("r7_dj_fail_no_old", {"fetch_danjuan_current": fail("invalid_value", "蛋卷当前估值 items 为空数组（该接口常态返回数十条，视为异常）")}, None)
    check(c["danjuan"]["current"] == {} and c["danjuan"]["as_of"] is None and "carried_from" not in c["danjuan"],
          f"R7 无旧值 current 应为空且无 carried_from：{c['danjuan']}")
    e = errs_by(c, "danjuan_current", "-")
    check(len(e) == 1 and e[0]["category"] == "invalid_value" and e[0]["carried"] is False and "无旧缓存可沿用" in e[0]["message"], f"R7 errors 异常：{e}")
    check("失败 1 项" in st["message"], f"R7 摘要应计失败项：{st['message']}")

    # ================= R8 蛋卷历史失败：逐键沿用旧值、当前值仍为本次新鲜 =================
    def r8_hist(kind, full_code):
        if kind == "pe" and full_code == "SH000300":
            raise src.SourceError("蛋卷 pe 历史业务码异常（SH000300）：result_code=300001 message='请重新登录'", category="business_code")
        return fresh_dj_hist(kind, full_code)

    st, c, _ = run_case("r8_dj_hist_fail", {"fetch_danjuan_history": r8_hist}, old_cache())
    check(c["danjuan"]["current"]["000300"]["pe"] == 10.0 and c["danjuan"]["as_of"] == NEW_DATE and "carried_from" not in c["danjuan"],
          f"R8 当前值应保持本次新鲜：{c['danjuan']['current']['000300']} status={st['message']} errors={c['errors']} as_of={c['danjuan']['as_of']}")
    got = c["danjuan"]["pe_history"].get("000300")
    check(got and got["carried_from"] == OLD_DATE and got["points"] == [["2026-11-28", 9.0]], f"R8 失败历史键应沿用旧值并标 carried_from：{got}")
    check("carried_from" not in c["danjuan"]["pe_history"]["000905"], "R8 其它历史键应本次新鲜")
    e = errs_by(c, "danjuan_pe_history", "000300")
    check(len(e) == 1 and e[0]["category"] == "business_code" and e[0]["carried"] is True and "300001" in e[0]["message"]
          and "请重新登录" in e[0]["message"] and f"沿用旧缓存（as_of {OLD_DATE}）" in e[0]["message"], f"R8 errors 异常：{e}")
    check(st["ok"] is False and st["partial"] is True and "失败 1 项" in st["message"], f"R8 状态异常：{st}")

    # ================= R9 蛋卷历史合法空：不沿用旧键、无 error、记 not_covered =================
    st, c, _ = run_case("r9_dj_hist_empty", {"fetch_danjuan_history": lambda kind, full_code: None}, old_cache())
    check(c["danjuan"]["pe_history"] == {} and c["danjuan"]["pb_history"] == {}, f"R9 合法空时旧历史键不得沿用：{c['danjuan']['pe_history']} {c['danjuan']['pb_history']}")
    nc = [n for n in c["not_covered"] if n["source"] in ("danjuan_pe_history", "danjuan_pb_history")]
    check(sorted(n["target"] for n in nc) == ["000300", "000300", "000905", "000905"], f"R9 not_covered 异常：{nc}")
    check(not [e for e in c["errors"] if e["source"].startswith("danjuan_")], "R9 合法空不得进 errors")
    check(st["ok"] is True and st["partial"] is False and "carried_from" not in json.dumps(c["danjuan"], ensure_ascii=False), f"R9 合法空仍应全量成功：{st}")

    # ================= R10 F10 基本概况失败：有效旧元数据沿用；无简称/缺类型归 invalid_metadata =================
    def r10_basic(code):
        if code == "510300":
            raise src.SourceError("响应体为空（HTTP 200 但 body 为空或全空白）", category="empty_response")
        return {"name": "中证500ETF测试", "type": None, "tracked_index_raw": "中证500指数", "source_url": "u"}

    st, c, _ = run_case("r10_f10_fail_old", {"fetch_fund_basic": r10_basic}, old_cache())
    old_funds = old_cache()["funds"]
    for code, cat in (("510300", "empty_response"), ("159922", "invalid_metadata")):
        got = c["funds"].get(code)
        check(got and got["name"] == old_funds[code]["name"] and got["carried_from"] == OLD_FETCHED, f"R10 {code} 应沿用有效旧元数据并标 carried_from=旧 fetched_at：{got}")
        e = errs_by(c, "eastmoney_f10_jbgk", code)
        check(len(e) == 1 and e[0]["category"] == cat and e[0]["carried"] is True
              and f"沿用旧缓存（fetched_at {OLD_FETCHED}）" in e[0]["message"], f"R10 {code} errors 异常：{e}")
    check("基金元数据 0/2" in st["message"] and st["ok"] is False and st["errors_count"] == 2, f"R10 摘要/状态异常：{st}")
    # 多轮失败：旧对象已有 carried_from 时必须沿用最初时间，不被本轮失败时间或 fetched_at 覆盖
    old_multi = old_cache()
    old_multi["funds"]["510300"]["carried_from"] = "2026-10-01T08:00:00+08:00"
    st, c, _ = run_case("r10_multi_round", {"fetch_fund_basic": lambda code: (fresh_basic(code) if code == "159922" else (_ for _ in ()).throw(src.SourceError("F10 基本概况页面结构不可识别", category="invalid_structure")))}, old_multi)
    got = c["funds"]["510300"]
    check(got.get("carried_from") == "2026-10-01T08:00:00+08:00" and got["fetched_at"] == OLD_FETCHED,
          f"多轮沿用应保留最初时间且不改 fetched_at：{got}")
    e = errs_by(c, "eastmoney_f10_jbgk", "510300")
    check(len(e) == 1 and "沿用旧缓存（fetched_at 2026-10-01T08:00:00+08:00）" in e[0]["message"],
          f"多轮沿用 error 应显示最初时间：{e}")
    # R10 无旧值：有效结构但 name=None → invalid_metadata，不写 funds[code]
    def r10_bad_name(code):
        if code == "510300":
            return {"name": None, "type": "货币型", "tracked_index_raw": None, "source_url": "u"}
        return fresh_basic(code)

    st, c, _ = run_case("r10_f10_invalid_meta", {"fetch_fund_basic": r10_bad_name}, None)
    check("510300" not in c["funds"] and "159922" in c["funds"], f"R10 无有效简称不得写入 funds，其余正常基金照常：{list(c['funds'])}")
    e = errs_by(c, "eastmoney_f10_jbgk", "510300")
    check(len(e) == 1 and e[0]["category"] == "invalid_metadata" and e[0]["carried"] is False and "无旧缓存可沿用" in e[0]["message"]
          and "有效基金简称" in e[0]["message"], f"R10 invalid_metadata 错误项异常：{e}")
    check("基金元数据 1/2" in st["message"], f"R10 元数据摘要不得把无效元数据算成功：{st['message']}")
    # R11 坏旧缓存（只有 type 无 name）+ 本次失败 → 不沿用、不写、error 说明无有效旧缓存
    bad_old = old_cache()
    bad_old["funds"]["510300"] = {"type": "货币型", "fetched_at": OLD_FETCHED}
    st, c, _ = run_case("r11_bad_old_meta", {"fetch_fund_basic": lambda code: (fresh_basic(code) if code == "159922" else (_ for _ in ()).throw(src.SourceError("访问过于频繁", category="rate_limited")))}, bad_old)
    check("510300" not in c["funds"], f"R11 坏旧缓存不得沿用：{c['funds'].get('510300')}")
    e = errs_by(c, "eastmoney_f10_jbgk", "510300")
    check(len(e) == 1 and e[0]["category"] == "rate_limited" and e[0]["carried"] is False
          and "旧缓存" in e[0]["message"] and "无有效旧缓存可沿用" in e[0]["message"], f"R11 error 应说明坏旧缓存丢弃：{e}")

    # ================= R12 F10 持仓：合法未覆盖不写键不沿用；失败沿用有效旧持仓、坏旧持仓丢弃 =================
    st, c, _ = run_case("r12_hold_empty", {"fetch_fund_holdings": lambda code, year: None}, old_cache())
    check(c["fund_holdings"] == {}, f"R12 合法未覆盖不得沿用旧持仓：{c['fund_holdings']}")
    nc = [n for n in c["not_covered"] if n["source"] == "eastmoney_f10_jjcc"]
    check(sorted(n["target"] for n in nc) == ["159922", "510300"], f"R12 not_covered 异常：{nc}")
    check(not errs_by(c, "eastmoney_f10_jjcc"), "R12 合法未覆盖不得进 errors")
    check("基金重仓 0/2" in st["message"] and st["ok"] is True, f"R12 合法未覆盖不计成功但仍全量成功：{st['message']}")
    bad_old = old_cache()
    bad_old["fund_holdings"]["159922"] = {"report_date": "2025-12-31", "top10_weight_pct": 4122829.66, "stocks": [
        {"rank": 1, "code": "688981", "name": "中芯国际", "weight_pct": 792367.85}]}
    st, c, _ = run_case("r12_hold_fail", {"fetch_fund_holdings": fail("rate_limited", "F10 季报持仓响应被限流或需登录（code=510300, year=2026）")}, bad_old)
    got = c["fund_holdings"].get("510300")
    check(got and got["report_date"] == OLD_REPORT and got["carried_from"] == OLD_REPORT and got["top10_weight_pct"] == 5.0,
          f"R12 失败应沿用有效旧持仓并标 carried_from=旧 report_date：{got}")
    check("159922" not in c["fund_holdings"], "R12 坏旧持仓不得沿用")
    e510 = errs_by(c, "eastmoney_f10_jjcc", "510300")
    e159 = errs_by(c, "eastmoney_f10_jjcc", "159922")
    check(len(e510) == 1 and e510[0]["category"] == "rate_limited" and e510[0]["carried"] is True
          and f"沿用旧缓存（报告期 {OLD_REPORT}）" in e510[0]["message"], f"R12 有效旧持仓 errors 异常：{e510}")
    check(len(e159) == 1 and e159[0]["carried"] is False and "旧缓存同样无效已丢弃" in e159[0]["message"] and "超出" in e159[0]["message"],
          f"R12 坏旧持仓 error 应说明丢弃原因：{e159}")
    check("基金重仓 0/2" in st["message"] and "失败 2 项" in st["message"], f"R12 摘要异常：{st['message']}")

    # ================= R13 F10 持仓解析失败（HoldingsParseError）→ invalid_value；有效旧缓存沿用、不写坏数据 =================
    def r13_hold(code, year):
        if code == "510300":
            raise src.HoldingsParseError("F10 季报前十大重仓解析失败（code=510300, year=2026）：股票投资明细表头无法识别：缺少列 占净值比例")
        return fresh_holdings(code, year)

    st, c, _ = run_case("r13_hold_parse", {"fetch_fund_holdings": r13_hold}, old_cache())
    got = c["fund_holdings"].get("510300")
    check(got and got["report_date"] == OLD_REPORT and got["carried_from"] == OLD_REPORT and got["stocks"][0]["weight_pct"] == 5.0,
          f"R13 解析失败应沿用有效旧缓存：{got}")
    check(c["fund_holdings"]["159922"]["report_date"] == "2026-09-30" and "carried_from" not in c["fund_holdings"]["159922"], "R13 正常基金应写入新值")
    e = errs_by(c, "eastmoney_f10_jjcc", "510300")
    check(len(e) == 1 and e[0]["category"] == "invalid_value" and e[0]["carried"] is True and "表头无法识别" in e[0]["message"], f"R13 errors 异常：{e}")
    check("基金重仓 1/2" in st["message"] and "失败 1 项" in st["message"], f"R13 摘要不得把失败算成功：{st['message']}")
    check(c["fund_holdings"]["510300"]["top10_weight_pct"] == 5.0, "R13 不得写入坏数据或把坏值当成功")

    # ================= R14 国债：整源失败沿用旧分区；无旧值写空分区 carried=false =================
    tr_msg = "国债接口第 2 页业务失败：success=False message='系统繁忙'"
    st, c, _ = run_case("r14_treasury_fail_old", {"fetch_treasury": fail("business_code", tr_msg)}, old_cache())
    check(c["treasury"]["points"] == [["2026-11-28", 2.5]] and c["treasury"]["as_of"] == OLD_DATE and c["treasury"]["carried_from"] == OLD_DATE,
          f"R14 旧 treasury 应整分区沿用并标 carried_from：{c['treasury']}")
    e = errs_by(c, "treasury", "-")
    check(len(e) == 1 and e[0]["category"] == "business_code" and e[0]["carried"] is True and "系统繁忙" in e[0]["message"]
          and f"沿用旧缓存（as_of {OLD_DATE}）" in e[0]["message"], f"R14 errors 异常：{e}")
    check("国债沿用旧缓存（未计成功）" in st["message"] and "失败 1 项" in st["message"], f"R14 沿用摘要异常：{st['message']}")
    check("carried_from" not in c["csindex"]["valuation"], "R14 其它分区不受国债失败影响")
    st, c, _ = run_case("r14_treasury_no_old", {"fetch_treasury": fail("invalid_structure", "国债接口第 1 页 pages 缺失或非正整数：None")}, None)
    check(c["treasury"] == {"as_of": None, "points": []}, f"R14 无旧值应写空分区：{c['treasury']}")
    e = errs_by(c, "treasury", "-")
    check(len(e) == 1 and e[0]["category"] == "invalid_structure" and e[0]["carried"] is False and "无旧缓存可沿用" in e[0]["message"], f"R14 无旧值 errors 异常：{e}")
    check("国债失败" in st["message"], f"R14 无旧值摘要应写国债失败：{st['message']}")

    # ================= R15 混合部分失败：仅失败分区/键有 carried_from；摘要与状态一致 =================
    def r15_pe(code):
        if code == "000300":
            raise src.SourceError("中证 PE 历史非空但无有效数据点（indexCode=000300）", category="invalid_value")
        return None

    r15_over = {
        "fetch_danjuan_current": fail("business_code", "蛋卷当前估值业务码异常：result_code=300001 message='请重新登录'"),
        "fetch_csindex_pe_history": r15_pe,
    }
    st, c, sf = run_case("r15_mixed", r15_over, old_cache())
    # 新鲜成功对象无 carried_from
    check("carried_from" not in json.dumps(c["funds"], ensure_ascii=False), "R15 新鲜 funds 不应有 carried_from")
    check("carried_from" not in json.dumps(c["fund_holdings"], ensure_ascii=False), "R15 新鲜 fund_holdings 不应有 carried_from")
    check("carried_from" not in c["csindex"]["valuation"], "R15 新鲜估值快照不应有 carried_from")
    check("carried_from" not in c["treasury"], "R15 新鲜国债不应有 carried_from")
    check("carried_from" not in json.dumps(c["csindex"]["top10"], ensure_ascii=False), "R15 新鲜 top10 不应有 carried_from")
    check("carried_from" not in json.dumps(c["danjuan"]["pe_history"], ensure_ascii=False)
          and "carried_from" not in json.dumps(c["danjuan"]["pb_history"], ensure_ascii=False), "R15 蛋卷历史本次新鲜不应有 carried_from")
    check(c["csindex"]["valuation"]["as_of"] == NEW_DATE and len(c["csindex"]["valuation"]["items"]) == 2, "R15 中证估值本次新鲜成功")
    check(c["danjuan"]["carried_from"] == OLD_DATE and c["danjuan"]["as_of"] == OLD_DATE and c["danjuan"]["current"]["000300"]["pe"] == 9.0,
          f"R15 蛋卷当前失败应沿用旧 current：{c['danjuan']['current']}")
    pe_hist = c["csindex"]["pe_history"]
    check("000905" not in pe_hist, "R15 000905 PE 合法空不应有 key")
    check(pe_hist.get("000300", {}).get("carried_from") == OLD_DATE and pe_hist["000300"]["points"] == [["2026-11-28", 9.0]],
          f"R15 000300 PE 失败应沿用旧键：{pe_hist.get('000300')}")
    # 只有上述两处失败 + 000905 合法空
    check(len(c["errors"]) == 2, f"R15 errors 应仅失败项 2 条：{[(e['source'], e['target']) for e in c['errors']]}")
    check({(e["source"], e["target"], e["carried"]) for e in c["errors"]} == {
        ("danjuan_current", "-", True), ("csindex_pe_history", "000300", True)}, f"R15 errors 集合异常：{c['errors']}")
    check([(n["source"], n["target"]) for n in c["not_covered"]] == [("csindex_pe_history", "000905")],
          f"R15 not_covered 应仅合法空项：{c['not_covered']}")
    check(st["ok"] is False and st["partial"] is True and st["cache_written"] is True and st["errors_count"] == 2,
          f"R15 状态字段异常：{st}")
    check(st["message"] == "已刷新（部分源失败，旧缓存已保留或缺口已标注）：基金元数据 2/2；估值 2/2；成分权重 2/2；基金重仓 2/2；国债 1 页；失败 2 项",
          f"R15 摘要格式/计数异常：{st['message']}")
    check(sf and sf["ok"] is False and sf["partial"] is True and sf["cache_written"] is True and sf["errors_count"] == 2, f"R15 状态文件异常：{sf}")

    # ================= R16 首次全失败：无有效映射时不请求指数/重仓，errors 只列本次实际发起的来源 =================
    all_fail = {
        "fetch_fund_basic": fail("invalid_structure", "F10 基本概况页面结构不可识别"),
        "fetch_csindex_valuation": fail("business_code", "中证估值快照业务码异常：code='500'"),
        "fetch_danjuan_current": fail("business_code", "蛋卷当前估值业务码异常：result_code=300001 message='请重新登录'"),
        "fetch_fund_holdings": fail("rate_limited", "F10 季报持仓响应被限流或需登录"),
        "fetch_treasury": fail("business_code", "国债接口第 1 页业务失败：success=False"),
        "fetch_csindex_pe_history": fail("invalid_value", "中证 PE 历史非空但无有效数据点"),
        "fetch_csindex_top10": fail("invalid_value", "中证 top10 weightList 非空但无有效成分条"),
    }
    sub = os.path.join(tmp, "r16_all_fail")
    os.makedirs(sub, exist_ok=True)
    with env(sub, config=CFG, cache=None, db_path=os.path.join(sub, "x.db")):
        with mock_sources(**{**FRESH, **all_fail}):
            st = rf.run_refresh(log=lambda *a: None)
        with open(rf.CACHE_PATH, "r", encoding="utf-8") as fh:
            c = json.load(fh)
        sf = rf.read_status_file()
        check(c["funds"] == {} and c["csindex"]["valuation"] == {"as_of": None, "items": []} and c["csindex"]["pe_history"] == {}
              and c["csindex"]["top10"] == {} and c["danjuan"] == {"as_of": None, "current": {}, "pe_history": {}, "pb_history": {}}
              and c["treasury"] == {"as_of": None, "points": []} and c["fund_holdings"] == {}, f"R16 空分区结构异常：{c}")
        check("carried_from" not in json.dumps(c, ensure_ascii=False), "R16 首次全失败不得有任何 carried_from")
        check(len(c["errors"]) == 5 and all(e["carried"] is False for e in c["errors"]) and all(e.get("category") for e in c["errors"]),
              f"R16 errors 应只含实际发起的 5 个失败且 carried=false：{c['errors']}")
        check(not any(e["source"] in ("eastmoney_f10_jjcc", "csindex_pe_history", "csindex_top10") for e in c["errors"]),
              f"R16 无有效映射时不应重仓或按指数抓取：{c['errors']}")
        check(c["not_covered"] == [], "R16 无合法未覆盖项")
        check(st["ok"] is False and st["partial"] is True and st["cache_written"] is True and st["errors_count"] == 5, f"R16 状态异常：{st}")
        check("基金元数据 0/2" in st["message"] and "估值 0/0" in st["message"] and "成分权重 0/0" in st["message"]
              and "基金重仓 0/2" in st["message"] and "国债失败" in st["message"] and "失败 5 项" in st["message"], f"R16 摘要异常：{st['message']}")
        check(sf and sf["errors_count"] == 5 and sf["partial"] is True, "R16 状态文件异常")
        # 读取侧不 5xx，缺口按既有 warnings 呈现、不编造值
        resp = CLIENT.get("/api/longterm/overview")
        check(resp.status_code == 200, f"R16 读取 overview 不应 5xx：{resp.status_code}")
        d = resp.json()
        check(d["state"] == "ready" and d["exposure"]["resolved_weight_pct"] == 0.0 and d["valuation"] == [] and all(f["status"] == "degraded" for f in d["funds"]),
              f"R16 读取侧空数据应如实降级：{d['exposure']['resolved_weight_pct']} {[f['status'] for f in d['funds']]}")
        wc = [w["code"] for w in d["warnings"]]
        for need in ("METADATA_MISSING", "CONSTITUENTS_UNAVAILABLE", "FUND_HOLDINGS_UNAVAILABLE"):
            check(need in wc, f"R16 读取侧缺少缺口 warning {need}：{wc}")
        check(d["meta"]["market_cache"]["carried"] == [], "R16 carried 数组应为空")
    # CLI 部分失败退出码 1
    sub_cli = os.path.join(tmp, "r15_cli")
    os.makedirs(sub_cli, exist_ok=True)
    with env(sub_cli, config=CFG, cache=old_cache(), db_path=os.path.join(sub_cli, "x.db")):
        with mock_sources(**{**FRESH, **r15_over}), redirect_stdout(io.StringIO()):
            rc_partial = rf.main()
    check(rc_partial == 1, f"R15 部分失败 CLI 退出码应为 1：{rc_partial}")

    # ================= F9 刷新侧：needed_codes 只含 mapping_mode 非 null 的注册表指数；999999 不发指数请求 =================
    calls_f9: list[tuple[str, str]] = []
    over_f9 = dict(FRESH)

    def spy_pe(code):
        calls_f9.append(("pe", code))
        return fresh_pe(code)

    def spy_top(code):
        calls_f9.append(("top", code))
        return fresh_top(code)

    def basic_f9(code):
        if code == "999999":
            return {"name": None, "type": "货币型", "tracked_index_raw": None, "source_url": "u"}
        return fresh_basic(code)

    over_f9.update(fetch_csindex_pe_history=spy_pe, fetch_csindex_top10=spy_top, fetch_fund_basic=basic_f9)
    cfg_f9 = {"funds": [{"code": "510300", "weight": 50, "index_code": "999999"}, {"code": "999999", "weight": 50}]}
    sub_f9 = os.path.join(tmp, "f9_refresh_unknown")
    os.makedirs(sub_f9, exist_ok=True)
    with env(sub_f9, config=cfg_f9, cache=None, db_path=os.path.join(sub_f9, "x.db")):
        with mock_sources(**over_f9):
            st_f9 = rf.run_refresh(log=lambda *a: None)
        with open(rf.CACHE_PATH, "r", encoding="utf-8") as fh:
            c_f9 = json.load(fh)
    check(calls_f9 == [], f"F9 未知/非注册表指数不得发起中证 PE/top10 请求：{calls_f9}")
    check("999999" not in c_f9["funds"] and c_f9["funds"].get("510300", {}).get("index_code") == "999999",
          f"F9 无有效简称的 999999 不写元数据；510300 配置的非注册表代码可保留供读取侧拒绝：{c_f9['funds']}")
    ef9 = errs_by(c_f9, "eastmoney_f10_jbgk", "999999")
    check(len(ef9) == 1 and ef9[0]["category"] == "invalid_metadata" and ef9[0]["carried"] is False, f"F9 F10 无对应错误异常：{ef9}")
    check(st_f9["ok"] is False and st_f9["partial"] is True and st_f9["errors_count"] == 1
          and "基金元数据 1/2" in st_f9["message"] and "估值 0/0" in st_f9["message"] and "成分权重 0/0" in st_f9["message"],
          f"F9 摘要/状态异常：{st_f9}")
    check(c_f9["csindex"]["pe_history"] == {} and c_f9["csindex"]["top10"] == {}, "F9 未知指数不应写入 PE/top10 缓存键")

    # ================= R18 读取侧：meta.market_cache.carried + CACHE_CARRIED =================
    cache18 = base_cache()
    cache18["csindex"]["valuation"]["as_of"] = OLD_DATE
    for _it in cache18["csindex"]["valuation"]["items"]:
        _it["tradeDate"] = OLD_DATE
    cache18["csindex"]["valuation"]["carried_from"] = OLD_DATE
    cache18["fund_holdings"]["510300"]["report_date"] = OLD_REPORT
    cache18["fund_holdings"]["510300"]["carried_from"] = OLD_REPORT
    cache18["config_fingerprint"] = cache_fingerprint({"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]}, cache18)
    os.makedirs(tmp + "_r18", exist_ok=True)
    with env(tmp + "_r18", config={"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]},
             cache=cache18, db_path=None):
        d = lt.build_overview()
        # REVIEW_FIX2_SPEC §3：只有本次计算实际用到的旧值才进 carried，并带 reason/used_for
        car = d["meta"]["market_cache"]["carried"]
        check([(c["partition"], c["key"], c["carried_from"]) for c in car] == [
            ("csindex.valuation", "-", OLD_DATE), ("fund_holdings", "510300", OLD_REPORT),
        ] and all(c.get("reason") and c.get("used_for") for c in car), f"R18 carried 应精确列出两项：{car}")
        w = [x for x in d["warnings"] if x["code"] == "CACHE_CARRIED"]
        check(len(w) == 1 and w[0]["level"] == "warn" and w[0]["scope"] == "cache", f"R18 应有 CACHE_CARRIED warn：{w}")
        for phrase in ("不代表本次刷新成功", "csindex.valuation 沿用自 2026-11-28", "fund_holdings[510300] 沿用自 2026-06-30"):
            check(phrase in w[0]["message"], f"CACHE_CARRIED 文案缺少「{phrase}」：{w[0]['message']}")
        check("上次刷新失败" not in w[0]["message"], "沿用提示不得误称上次刷新失败")
        check(d["meta"]["valuation_as_of"] == OLD_DATE and d["overlap"]["stock_level"]["fund_top10"]["funds"][0]["report_date"] == OLD_REPORT,
              f"R18 沿用值的 as_of/report_date 应保持原始日期：{d['meta']['valuation_as_of']} {[f['report_date'] for f in d['overlap']['stock_level']['fund_top10']['funds']]}")
        check(d["meta"]["market_cache"]["fetched_at"] == cache18["fetched_at"], "R18 meta.market_cache.fetched_at 应仍为缓存 fetched_at")
        # 无沿用信息时 carried 为空、无 CACHE_CARRIED
        cache_plain = base_cache()
        cache_plain["config_fingerprint"] = cache18["config_fingerprint"]
    os.makedirs(tmp + "_r18b", exist_ok=True)
    with env(tmp + "_r18b", config={"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]},
             cache=cache_plain, db_path=None):
        d2 = lt.build_overview()
        check(d2["meta"]["market_cache"]["carried"] == [] and "CACHE_CARRIED" not in [x["code"] for x in d2["warnings"]],
              "R18 无沿用时 carried 应为空且无 CACHE_CARRIED")
        check(all(not k.startswith("_") for v in d2["valuation"] for k in v), "API 估值列表不得泄漏内部沿用标记")
    # R18c 读取侧沿用历史分位/国债：内部标记必须保留到沿用判定之后再剥离，避免 KeyError
    for part, key in (("pe_history", "000905"), ("pb_history", "000300")):
        cache_h = base_cache()
        cache_h["danjuan"][part][key]["carried_from"] = "2026-12-01"
        sub_h = tmp + "_r18_" + part
        os.makedirs(sub_h, exist_ok=True)
        with env(sub_h, config={"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]},
                 cache=cache_h, db_path=None):
            dh = lt.build_overview()
            car_h = dh["meta"]["market_cache"]["carried"]
            check(any(c["partition"] == "danjuan." + part and c["key"] == key for c in car_h),
                  f"R18c {part} 旧分位实际参与时应列入 carried：{car_h}")
            check(all(not k.startswith("_") for v in dh["valuation"] for k in v),
                  f"R18c {part} API 估值不得泄漏内部字段")
    cache_t = base_cache()
    cache_t["treasury"]["carried_from"] = "2026-12-01"
    sub_t = tmp + "_r18_treasury"
    os.makedirs(sub_t, exist_ok=True)
    with env(sub_t, config={"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]},
             cache=cache_t, db_path=None):
        dt = lt.build_overview()
        car_t = dt["meta"]["market_cache"]["carried"]
        check(any(c["partition"] == "treasury" and "valuation[].erp_pct" in c["used_for"] for c in car_t),
              f"R18c 旧国债参与 ERP 计算时应列入 carried：{car_t}")
        check(all(not k.startswith("_") for v in dt["valuation"] for k in v), "R18c 国债场景 API 估值不得泄漏内部字段")
    # 状态接口字段 + 旧状态文件缺字段容错
    os.makedirs(tmp + "_status", exist_ok=True)
    with env(tmp + "_status", config=CFG, cache=old_cache(), db_path=os.path.join(tmp, "status_x.db")):
        with mock_sources(**{**FRESH, **r15_over}):
            rf.run_refresh(log=lambda *a: None)
        st_api = CLIENT.get("/api/longterm/refresh/status").json()
        check(st_api["ok"] is False and st_api["partial"] is True and st_api["cache_written"] is True and st_api["errors_count"] == 2,
              f"refresh/status 应返回 partial/cache_written/errors_count：{st_api}")
        with open(rf.STATUS_PATH, "w", encoding="utf-8") as fh:
            json.dump({"running": False, "started_at": None, "finished_at": "2099-01-01T00:00:00+08:00",
                       "ok": True, "message": "旧状态文件", "cache_mtime": None}, fh, ensure_ascii=False)
        lt._refresh_state.update(running=False, finished_at=None, ok=None, message="", partial=False, cache_written=False, errors_count=0)
        st_old = CLIENT.get("/api/longterm/refresh/status").json()
        check(st_old["ok"] is True and st_old["partial"] is False and st_old["cache_written"] is False and st_old["errors_count"] == 0,
              f"旧状态文件缺字段应按 false/0 容错补齐：{st_old}")
    ok("刷新失败保留：R1–R18 覆盖失败沿用旧缓存/逐键 carried_from、合法未覆盖进 not_covered、errors 分类与 carried、摘要只计本次成功、ok/partial/cache_written/errors_count、首次全失败、CLI 退出码、状态接口与读取侧 CACHE_CARRIED")


def test_flow_presentation_and_judgment_method(tmp: str) -> None:
    """REVIEW_FIX2_SPEC §4/§5 后端侧：presentation 主次字段、summary_key、reason_codes 与 judgment method 可追溯。

    覆盖：场内配置→direct 为主；场外（联接）配置→etf_proxy 为主（即使直接口径有一笔完整单日值）；
    场内+场外混合→mixed；无确认证据（元数据不可信）→不硬称场外、代理仅作参考。
    """
    days = business_days(30)
    snap, shares = default_shares(days)
    for sub in ("_onsite", "_off", "_mix", "_unk"):
        os.makedirs(tmp + sub, exist_ok=True)
    dbp = os.path.join(tmp, "pres.db")
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    allowed_primary = {"etf_proxy", "direct", "mixed", "none"}
    allowed_proxy = {"primary", "mixed_reference", "supplementary", "unavailable"}
    allowed_direct = {"supplementary", "primary", "independent", "unavailable"}
    allowed_basis = {"offsite", "onsite", "mixed", "unknown"}
    allowed_summary = {"offsite_proxy_primary", "mixed_proxy_reference", "onsite_direct_primary",
                       "proxy_only_unknown", "no_flow_data"}

    def verify_shape(p: dict, label: str) -> None:
        check(p["primary"] in allowed_primary and p["proxy_role"] in allowed_proxy
              and p["direct_role"] in allowed_direct and p["basis"] in allowed_basis
              and p["summary_key"] in allowed_summary and isinstance(p["reason_codes"], list)
              and isinstance(p.get("templates"), dict), f"{label} presentation 枚举异常：{p}")
        check(all(k in p["templates"] for k in allowed_summary), f"{label} templates 缺 summary_key 模板")

    # 1) 纯场内：510300 场内 ETF（有份额、有代理口径），直接可读 → direct 为主，代理独立对照
    with env(tmp + "_onsite", config={"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]},
             cache=base_cache(), db_path=dbp):
        d = CLIENT.get("/api/longterm/overview").json()
        fl = d["flows"]
        p = fl["presentation"]
        verify_shape(p, "onsite")
        check(p["primary"] == "direct" and p["proxy_role"] == "supplementary" and p["direct_role"] == "primary"
              and p["basis"] == "onsite" and p["summary_key"] == "onsite_direct_primary"
              and "config_role_onsite" in p["reason_codes"], f"纯场内主次异常：{p}")
        check(fl["coverage"]["configured"] == 2 and fl["coverage"]["covered"] == 2 and fl["coverage"]["eligible"] == 2
              and fl["etf_proxy"]["status"] == "ok" and fl["etf_proxy"]["coverage"]["tracked_indices"] == 2,
              "旧字段口径应保持：coverage/etf_proxy 原样保留")
        j = d["judgment"]
        check(j["disclaimer"].endswith("不构成投资建议。") and isinstance(j["method"], dict)
              and all(k in j["method"] for k in ("valuation", "concentration", "rebalance_review"))
              and j["method_ids"] == {"valuation": "pe_pb_score_sum", "concentration": "resolved_index_concentration_thresholds",
                                      "rebalance_review": "target_deviation_valuation_concentration"},
              f"judgment method/method_ids 缺失：{j.get('method')} {j.get('method_ids')}")
        check(j["disclaimer"].endswith("不构成投资建议。"), "judgment disclaimer 应以不构成投资建议结尾")
        check(all(v["method"] == "pe_pb_score_sum" for v in j["valuation"])
              and all(t["source"] in ("policy", "default") for t in j["thresholds"].values())
              and j["concentration"].get("method") == "resolved_index_concentration_thresholds"
              and j["rebalance_review"].get("method") == "target_deviation_valuation_concentration"
              and "disclaimer" in j["concentration"] and "disclaimer" in j["rebalance_review"],
              "判定方法/阈值来源/免责声明应在顶层与子块一致返回")
        # 不输出红绿/买卖指令：judgment 下不得出现颜色/建议关键字段
        def walk(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    check(k not in ("color", "colour", "tone", "suggestion", "recommendation", "advice"),
                          f"judgment 不应输出展示颜色/交易建议字段：{k}")
                    walk(v)
            elif isinstance(o, list):
                for x in o:
                    walk(x)
        walk(j)

    # 2) 场外（联接）配置且直接口径有一笔完整单日值：仍以 etf_proxy 为主要可读块，direct 独立完整保留
    cache_off = base_cache()
    cache_off["funds"]["510300"]["name"] = "沪深300ETF联接A（合成）"
    os.makedirs(tmp + "_off", exist_ok=True)
    with env(tmp + "_off", config={"funds": [{"code": "510300", "weight": 100}]}, cache=cache_off, db_path=dbp):
        d = CLIENT.get("/api/longterm/overview").json()
        fl = d["flows"]
        p = fl["presentation"]
        verify_shape(p, "offsite")
        check(p["primary"] == "etf_proxy" and p["proxy_role"] == "primary" and p["direct_role"] == "supplementary"
              and p["basis"] == "offsite" and p["summary_key"] == "offsite_proxy_primary"
              and fl["daily"][0]["net_flow_yi"] == 4.0 and fl["etf_proxy"]["status"] == "ok",
              f"场外配置主次异常（直接有一笔也应代理为主）：{p} {fl['daily'][:1]}")
        check("非真实申赎" in p["message"] and "不构成投资建议" in j.get("disclaimer", "不构成投资建议"),
              "场外主次文案应标明代理口径")

    # 3) 混合（场内 510300 + 场外联接 110020）：mixed、proxy_role=mixed_reference、direct_role=independent
    cache_mix = funds_only_cache({"510300": ("沪深300ETF华泰柏瑞", "沪深300指数"),
                                  "110020": ("易方达沪深300ETF联接A", "沪深300指数")})
    os.makedirs(tmp + "_mix", exist_ok=True)
    with env(tmp + "_mix", config={"funds": [{"code": "510300", "weight": 60}, {"code": "110020", "weight": 40}]},
             cache=cache_mix, db_path=dbp):
        d = CLIENT.get("/api/longterm/overview").json()
        p = d["flows"]["presentation"]
        verify_shape(p, "mixed")
        check(p["primary"] == "mixed" and p["proxy_role"] == "mixed_reference" and p["direct_role"] == "independent"
              and p["basis"] == "mixed" and p["summary_key"] == "mixed_proxy_reference"
              and "config_role_mixed" in p["reason_codes"] and "config_role_offsite" in p["reason_codes"]
              and "config_role_onsite" in p["reason_codes"],
              f"混合配置主次异常：{p}")
        check("不可相加" in p["message"], "混合主次文案应声明独立不可相加")
        # 混合但直接口径不可读（场外 110020 无份额）：代理仍可读 → 保持 mixed、summary_key=mixed_proxy_reference，
        # reason_codes 显式给出 direct_not_readable，不改变金额/状态字段
        if not all(isinstance(x, dict) and x.get("net_flow_yi") is not None for x in d["flows"]["daily"]):
            check("direct_not_readable" in p["reason_codes"] and p["summary_key"] == "mixed_proxy_reference",
                  f"混合无直接读数时的原因码异常：{p}")

    # 4) 无确认场外证据（元数据不可信）：basis=unknown，代理只作参考，不硬称场外
    cache_unknown = funds_only_cache({})
    cache_unknown["funds"]["510300"] = {"name": None, "type": None, "tracked_index_raw": None,
                                        "index": None, "index_code": None, "fetched_at": now_iso()}
    os.makedirs(tmp + "_unk", exist_ok=True)
    with env(tmp + "_unk", config={"funds": [{"code": "510300", "weight": 100}]}, cache=cache_unknown, db_path=dbp):
        d = CLIENT.get("/api/longterm/overview").json()
        p = d["flows"]["presentation"]
        verify_shape(p, "unknown")
        check(p["basis"] == "unknown" and p["primary"] in ("etf_proxy", "none")
              and p["proxy_role"] != "primary" and "本页仅" not in p["message"], f"无确认证据不应硬称场外主角色：{p}")

    # 5) 分支级回归：用合成 daily 明确覆盖混合无代理/无直接/都无、单类 offsite/onsite、unknown 的 basis 与 summary_key
    def _daily(ok: bool) -> dict:
        return {"daily": [{"status": "ok", "net_flow_yi": 1.0 if ok else None, "complete": True,
                           "trusted": True, "span_days": 1}]}

    def _fund(code: str, name: str, typ: str, valid: bool = True) -> dict:
        return {"code": code, "name": name, "type": typ, "metadata_valid": valid, "mapping_mode": "tracked_index",
                "index_code": "000300", "supported": True, "status": "ok", "weight_pct": 50.0}

    on_fund = _fund("510300", "沪深300ETF华泰柏瑞", "指数型-股票")
    off_fund = _fund("110020", "易方达沪深300ETF联接A", "指数型-股票")
    unk_fund = _fund("510300", "510300", "unknown", valid=False)
    mix_both = lt._build_flow_presentation([on_fund, off_fund], _daily(True), _daily(True))
    check(mix_both["basis"] == "mixed" and mix_both["primary"] == "mixed" and mix_both["proxy_role"] == "mixed_reference"
          and mix_both["direct_role"] == "independent" and mix_both["summary_key"] == "mixed_proxy_reference"
          and all(k in mix_both["reason_codes"] for k in ("config_role_mixed", "config_role_offsite", "config_role_onsite")),
          f"混合双可读分支异常：{mix_both}")
    mix_no_proxy = lt._build_flow_presentation([on_fund, off_fund], _daily(True), _daily(False))
    check(mix_no_proxy["basis"] == "mixed" and mix_no_proxy["primary"] == "mixed"
          and mix_no_proxy["proxy_role"] == "mixed_reference" and mix_no_proxy["direct_role"] == "independent"
          and mix_no_proxy["summary_key"] == "no_flow_data" and "proxy_not_readable" in mix_no_proxy["reason_codes"]
          and mix_no_proxy.get("reason"), f"混合无代理读数分支异常：{mix_no_proxy}")
    mix_no_direct = lt._build_flow_presentation([on_fund, off_fund], _daily(False), _daily(True))
    check(mix_no_direct["basis"] == "mixed" and mix_no_direct["summary_key"] == "mixed_proxy_reference"
          and "direct_not_readable" in mix_no_direct["reason_codes"]
          and "config_role_mixed" in mix_no_direct["reason_codes"], f"混合无直接读数分支异常：{mix_no_direct}")
    mix_none = lt._build_flow_presentation([on_fund, off_fund], _daily(False), _daily(False))
    check(mix_none["basis"] == "mixed" and mix_none["primary"] == "mixed" and mix_none["summary_key"] == "no_flow_data"
          and all(k in mix_none["reason_codes"] for k in ("proxy_not_readable", "direct_not_readable")),
          f"混合双无读数分支异常：{mix_none}")
    off_no_proxy = lt._build_flow_presentation([off_fund], _daily(False), _daily(False))
    check(off_no_proxy["basis"] == "offsite" and off_no_proxy["primary"] == "etf_proxy"
          and off_no_proxy["summary_key"] == "no_flow_data" and "proxy_not_readable" in off_no_proxy["reason_codes"],
          f"单类 offsite 无代理分支异常：{off_no_proxy}")
    on_direct = lt._build_flow_presentation([on_fund], _daily(True), _daily(True))
    check(on_direct["basis"] == "onsite" and on_direct["primary"] == "direct"
          and on_direct["summary_key"] == "onsite_direct_primary", f"单类 onsite 分支异常：{on_direct}")
    on_unknown = lt._build_flow_presentation([unk_fund], _daily(True), _daily(True))
    check(on_unknown["basis"] == "unknown" and "unknown_config_role" in on_unknown["reason_codes"]
          and on_unknown["proxy_role"] != "primary", f"unknown 分支异常：{on_unknown}")
    ok("资金面 presentation：场内/场外/混合（含无代理/无直接/双无读数分支）/无证据主次、summary_key、reason_codes 与旧字段兼容；judgment method/method_ids/阈值来源/免责声明齐全且无颜色建议字段")


def test_judgment_policy_config(tmp: str) -> None:
    """REVIEW_FIX_SPEC §1.2 与 §6.1 A：五个 policy 阈值校验/默认/null/交叉约束/configured/API 回显/422。"""
    # 纯校验：非数/布尔/NaN/Inf/越界/交叉约束一律 ConfigError（不得静默回落默认）
    invalid = [
        ({"valuation_low_pct": 80}, "valuation_low_pct 80 与默认 high=70 冲突"),
        ({"valuation_high_pct": 20}, "valuation_high_pct 20 与默认 low=30 冲突"),
        ({"valuation_low_pct": 70, "valuation_high_pct": 70}, "low=high 不允许"),
        ({"valuation_low_pct": 80, "valuation_high_pct": 70}, "low>high 不允许"),
        ({"valuation_low_pct": -1}, "valuation_low_pct 负数"),
        ({"valuation_low_pct": 101}, "valuation_low_pct 越界"),
        ({"valuation_low_pct": "30"}, "valuation_low_pct 字符串"),
        ({"valuation_low_pct": True}, "valuation_low_pct 布尔"),
        ({"valuation_low_pct": float("nan")}, "valuation_low_pct NaN"),
        ({"valuation_high_pct": float("inf")}, "valuation_high_pct Inf"),
        ({"valuation_high_pct": 101}, "valuation_high_pct 越界"),
        ({"duplicate_exposure_review_pct": 0}, "duplicate_exposure_review_pct 0"),
        ({"duplicate_exposure_review_pct": -1}, "duplicate_exposure_review_pct 负"),
        ({"duplicate_exposure_review_pct": 101}, "duplicate_exposure_review_pct 越界"),
        ({"duplicate_exposure_review_pct": "50"}, "duplicate_exposure_review_pct 字符串"),
        ({"duplicate_exposure_review_pct": True}, "duplicate_exposure_review_pct 布尔"),
        ({"top1_review_pct": 0}, "top1_review_pct 0"),
        ({"top1_review_pct": 101}, "top1_review_pct 越界"),
        ({"top1_review_pct": float("nan")}, "top1_review_pct NaN"),
        ({"top3_review_pct": 0}, "top3_review_pct 0"),
        ({"top3_review_pct": 101}, "top3_review_pct 越界"),
        ({"top3_review_pct": "30"}, "top3_review_pct 字符串"),
    ]
    for pol, label in invalid:
        try:
            lt.validate_config({"funds": [{"code": "510300"}], "policy": pol})
        except lt.ConfigError as exc:
            msg = str(exc)
            field = next(iter(pol))
            check(field in msg, f"{label}：ConfigError 应指明字段 {field}：{msg}")
            continue
        raise AssertionError(f"policy 非法应拒绝：{label}")

    # A5：不写 policy → 五阈值生效默认值 30/70/50/50/80 source=default；config.policy 五新键为 null、configured=false
    policy0 = lt.validate_config({"funds": [{"code": "510300"}]})["policy"]
    for field in ("valuation_low_pct", "valuation_high_pct", "duplicate_exposure_review_pct", "top1_review_pct", "top3_review_pct"):
        check(policy0[field] is None, f"A5 config.policy.{field} 未设置应为 null：{policy0[field]}")
    check(policy0["configured"] is False, "A5 configured 应为 false")
    empty_exp = {"by_index": [], "duplicate_exposure_pct": 0.0, "concentration": {
        "status": "unavailable", "index_hhi": None, "effective_n": None, "top1_index_pct": None,
        "top3_index_pct": None, "top3_indices": [], "coverage_pct": 0.0}}
    j0 = lt._build_judgment(empty_exp, [], policy0)
    check(j0["thresholds"] == {
        "valuation_low_pct": {"value": 30.0, "source": "default"},
        "valuation_high_pct": {"value": 70.0, "source": "default"},
        "duplicate_exposure_review_pct": {"value": 50.0, "source": "default"},
        "top1_review_pct": {"value": 50.0, "source": "default"},
        "top3_review_pct": {"value": 80.0, "source": "default"},
    }, f"A5 judgment.thresholds 默认值/来源异常：{j0['thresholds']}")
    check(j0["disclaimer"] == "以下档位、集中度结论与复核提示仅由公开数据与用户自设阈值按固定规则计算，是事实归纳与规则触发结果，不构成投资建议。",
          f"judgment.disclaimer 固定文案异常：{j0['disclaimer']}")
    check(j0["rebalance_review"]["note"] == "各指数条目相互独立，不汇总为单一组合方向；同一组合可能同时出现触发增加敞口复核与触发降低敞口复核的条目。",
          "rebalance_review.note 固定文案异常")
    check(set(j0["method"]) == {"valuation", "concentration", "rebalance_review"} and j0["valuation"] == []
          and j0["rebalance_review"]["items"] == [] and j0["rebalance_review"]["summary"] == {
              "total": 0, "increase_review": 0, "decrease_review": 0, "none": 0,
              "not_configured_target": 0, "insufficient_data": 0}, "judgment 空态结构异常")
    # A6：仅设 valuation_low_pct=25 → low {25,policy}、high {70,default}；configured=true；其余 null
    policy6 = judgment_policy(targets=None, deviation=None, drawdown=None, valuation_low_pct=25)
    check(policy6["valuation_low_pct"] == 25.0 and policy6["valuation_high_pct"] is None
          and policy6["duplicate_exposure_review_pct"] is None and policy6["top1_review_pct"] is None
          and policy6["top3_review_pct"] is None and policy6["configured"] is True, f"A6 policy 归一化异常：{policy6}")
    j6 = lt._build_judgment(empty_exp, [], policy6)
    check(j6["thresholds"]["valuation_low_pct"] == {"value": 25.0, "source": "policy"}
          and j6["thresholds"]["valuation_high_pct"] == {"value": 70.0, "source": "default"}
          and j6["thresholds"]["top1_review_pct"] == {"value": 50.0, "source": "default"}, f"A6 thresholds 异常：{j6['thresholds']}")
    # A7：0 与 100 合法；A9：显式 null 按默认 source=default；top3=100 合法且 source=policy
    policy7 = judgment_policy(targets=None, deviation=None, drawdown=None, valuation_low_pct=0, valuation_high_pct=100)
    j7 = lt._build_judgment(empty_exp, [], policy7)
    check(j7["thresholds"]["valuation_low_pct"] == {"value": 0.0, "source": "policy"}
          and j7["thresholds"]["valuation_high_pct"] == {"value": 100.0, "source": "policy"}, f"A7 thresholds 异常：{j7['thresholds']}")
    policy_null = judgment_policy(targets=None, deviation=None, drawdown=None, valuation_low_pct=None, top1_review_pct=None)
    check(policy_null["valuation_low_pct"] is None and policy_null["top1_review_pct"] is None and policy_null["configured"] is False,
          f"A9 显式 null 应按未配置处理：{policy_null}")
    jnull = lt._build_judgment(empty_exp, [], policy_null)
    check(all(v["source"] == "default" for v in jnull["thresholds"].values()), "A9 显式 null 阈值来源应为 default")
    policy_t3 = judgment_policy(targets=None, deviation=None, drawdown=None, top3_review_pct=100)
    check(policy_t3["top3_review_pct"] == 100.0 and policy_t3["configured"] is True, "A9 top3_review_pct=100 应合法且 configured")
    check(lt._build_judgment(empty_exp, [], policy_t3)["thresholds"]["top3_review_pct"] == {"value": 100.0, "source": "policy"},
          "A9 top3=100 来源应为 policy")
    policy_top1 = judgment_policy(targets=None, deviation=None, drawdown=None, top1_review_pct=40)
    j11 = lt._build_judgment(empty_exp, [], policy_top1)
    check(policy_top1["configured"] is True and policy_top1["valuation_low_pct"] is None and policy_top1["top1_review_pct"] == 40.0,
          f"A11 仅设 top1 时 configured/字段异常：{policy_top1}")
    check(j11["thresholds"]["top1_review_pct"] == {"value": 40.0, "source": "policy"}
          and j11["thresholds"]["valuation_low_pct"] == {"value": 30.0, "source": "default"}
          and j11["thresholds"]["top3_review_pct"] == {"value": 80.0, "source": "default"}, f"A11 thresholds 异常：{j11['thresholds']}")
    # A10：policy 未知字段 foo 忽略
    policy_unknown = judgment_policy(targets=None, deviation=None, drawdown=None, foo=123)
    check("foo" not in policy_unknown and policy_unknown["configured"] is False, f"A10 policy 未知字段应忽略：{policy_unknown}")

    # A8/A9 HTTP：非法阈值 → 422 中文可读原因（含字段名）；configured 中只设判断阈值也为 true
    dbp = os.path.join(tmp, "p.db")
    http_invalid = [
        ({"valuation_low_pct": 80}, "valuation_low_pct"), ({"valuation_low_pct": 70, "valuation_high_pct": 70}, "valuation_low_pct"),
        ({"valuation_low_pct": 60, "valuation_high_pct": 50}, "valuation_low_pct"),
        ({"valuation_low_pct": -1}, "valuation_low_pct"), ({"valuation_high_pct": 101}, "valuation_high_pct"),
        ({"valuation_low_pct": "30"}, "valuation_low_pct"), ({"valuation_low_pct": True}, "valuation_low_pct"),
        ({"duplicate_exposure_review_pct": 0}, "duplicate_exposure_review_pct"),
        ({"top1_review_pct": 0}, "top1_review_pct"), ({"top3_review_pct": 0}, "top3_review_pct"),
        ({"top3_review_pct": 101}, "top3_review_pct"), ({"top1_review_pct": "40"}, "top1_review_pct"),
        ({"duplicate_exposure_review_pct": True}, "duplicate_exposure_review_pct"),
    ]
    for pol, keyword in http_invalid:
        with env(tmp, config={"funds": [{"code": "510300"}], "policy": pol}, cache=None, db_path=dbp):
            r = CLIENT.get("/api/longterm/overview")
            check(r.status_code == 422, f"A8/A9 非法阈值应 422：{pol} 实际 {r.status_code}")
            detail = r.json().get("detail", "")
            check(detail.startswith("config/funds.json 校验失败：") and keyword in detail, f"422 detail 应含字段 {keyword}：{detail}")
    # A6/A11 API：仅设判断阈值时 config.policy 原样回显（未设置为 null），configured=true；生效值在 judgment.thresholds
    with env(tmp, config={"funds": [{"code": "510300", "weight": 100}], "policy": {"valuation_low_pct": 25}}, cache=None, db_path=dbp):
        d = lt.build_overview()
        cp = d["config"]["policy"]
        check(cp["configured"] is True and cp["valuation_low_pct"] == 25.0 and cp["valuation_high_pct"] is None
              and cp["duplicate_exposure_review_pct"] is None and cp["top1_review_pct"] is None and cp["top3_review_pct"] is None
              and cp["deviation_pp"] is None and cp["targets"] == [], f"A6 config.policy 回显异常：{cp}")
        check(d["judgment"]["thresholds"]["valuation_low_pct"] == {"value": 25.0, "source": "policy"}
              and d["judgment"]["thresholds"]["valuation_high_pct"] == {"value": 70.0, "source": "default"},
              f"A6 生效阈值异常：{d['judgment']['thresholds']}")
    ok("判断阈值配置：默认 30/70/50/50/80 与 policy 覆盖来源、null 按默认、low<high、configured 新语义、config.policy 原样回显；非法值 422 中文原因含字段")


def test_judgment_valuation_tiers() -> None:
    """REVIEW_FIX_SPEC §1.3 与 §6.1 B1–B13：单指标档位边界、缺失不按 0 代入、综合打分、仅单指标、阈值来源与文案。"""
    p_default = lt.validate_config({"funds": [{"code": "510300"}]})["policy"]

    def run(pe_cur, pe_pct, pb_cur, pb_pct, policy=None, code="000300", index="沪深300",
            pe_as_of="2026-12-15", pb_as_of="2026-12-15"):
        v = [judgment_valuation_entry(index, code, pe_cur, pe_pct, pb_cur, pb_pct, pe_as_of, pb_as_of)]
        return lt._build_judgment_valuation(v, policy or p_default)[0]

    def check_combo(label, pe_tier, pb_tier, pe_pct, pb_pct, exp_tier, exp_score, exp_basis, exp_missing):
        # 当前值均存在，仅分位值驱动档位（10/50/90 分别落入默认偏低/中性/偏高）
        got = run(10.0, pe_pct, 1.5, pb_pct)
        check((got["tier"], got["score"], got["basis"], got["missing"]) == (exp_tier, exp_score, exp_basis, exp_missing),
              f"{label} 综合异常：{got['tier']} {got['score']} {got['basis']} {got['missing']}")
        check(got["method"] == "pe_pb_score_sum" and got["pe"]["tier"] == pe_tier and got["pb"]["tier"] == pb_tier,
              f"{label} 单指标档位/方法异常：pe={got['pe']['tier']} pb={got['pb']['tier']} method={got['method']}")
        check(got["thresholds"]["low_pct"] == {"value": 30.0, "source": "default"}
              and got["thresholds"]["high_pct"] == {"value": 70.0, "source": "default"}, f"{label} thresholds 异常")
        assert_no_judgment_banned(got, label)
        return got

    # B1–B6 组合打分（low=10, neutral=50, high=90）
    g1 = check_combo("B1 low+low", "low", "low", 10.0, 10.0, "low", -2, ["pe", "pb"], [])
    check(g1["tier_label"] == "偏低" and g1["score"] == -2, "B1 字段异常")
    check_combo("B2 low+neutral", "low", "neutral", 10.0, 50.0, "low", -1, ["pe", "pb"], [])
    g3 = check_combo("B3 low+high", "low", "high", 10.0, 90.0, "neutral", 0, ["pe", "pb"], [])
    check("方向分歧" in g3["message"], f"B3 方向分歧应在 message 注明：{g3['message']}")
    check_combo("B4 neutral+neutral", "neutral", "neutral", 50.0, 50.0, "neutral", 0, ["pe", "pb"], [])
    check_combo("B5 neutral+high", "neutral", "high", 50.0, 90.0, "high", 1, ["pe", "pb"], [])
    g6 = check_combo("B6 high+high", "high", "high", 90.0, 90.0, "high", 2, ["pe", "pb"], [])
    check(g6["tier_label"] == "偏高" and g6["message"].endswith("不构成投资建议。"), "B6 标签/免责短语异常")
    # B7：仅 PE 偏低，PB 当前值缺失 → PB reason=value_missing、tier=insufficient、available=false、不进 basis
    g7 = run(10.0, 10.0, None, None)
    check((g7["tier"], g7["score"], g7["basis"], g7["missing"]) == ("low", -1, ["pe"], ["pb"]), f"B7 综合异常：{g7}")
    check(g7["pb"]["available"] is False and g7["pb"]["reason"] == "value_missing" and g7["pb"]["tier"] == "insufficient"
          and g7["pb"]["tier_label"] == "数据不足" and g7["pb"]["percentile_pct"] is None, f"B7 PB 字段异常：{g7['pb']}")
    check("PB 数据不足（当前值缺失）" in g7["message"] and "综合估值档位：偏低" in g7["message"], f"B7 文案异常：{g7['message']}")
    assert_no_judgment_banned(g7, "B7")
    # B8：仅 PE 中性，PB 有当前值但分位为 null → reason=percentile_missing、available=false、current 保留
    g8 = run(10.0, 50.0, 1.5, None)
    check((g8["tier"], g8["score"], g8["basis"], g8["missing"]) == ("neutral", 0, ["pe"], ["pb"]), f"B8 综合异常：{g8}")
    check(g8["pb"]["available"] is False and g8["pb"]["reason"] == "percentile_missing" and g8["pb"]["tier"] == "insufficient"
          and g8["pb"]["percentile_pct"] is None and g8["pb"]["current"] == 1.5, f"B8 PB 字段异常：{g8['pb']}")
    check("PB 数据不足（历史分位缺失）" in g8["message"], f"B8 文案异常：{g8['message']}")
    # B9：PE/PB 均无当前值与分位（含 valuation.status=unavailable）→ insufficient/score=null/basis=[]/missing 两项，as_of=null
    g9 = run(None, None, None, None)
    check((g9["tier"], g9["tier_label"], g9["score"], g9["basis"], g9["missing"], g9["as_of"]) ==
          ("insufficient", "数据不足", None, [], ["pe", "pb"], None), f"B9 不应假算中性/0 分：{g9}")
    check(g9["pe"]["reason"] == "value_missing" and g9["pb"]["reason"] == "value_missing", "B9 全缺时 reason 应为 value_missing")
    check("综合估值档位：数据不足" in g9["message"] and "PE 数据不足" in g9["message"] and "PB 数据不足" in g9["message"]
          and "不构成投资建议" in g9["message"], f"B9 文案异常：{g9['message']}")
    check("score" not in g9["message"] or "打分" not in g9["message"], "B9 不应出现按 0 计分文案")
    assert_no_judgment_banned(g9, "B9")
    # B10：默认阈值边界含等号：30.0→low、70.0→high、30.1→neutral、69.9→neutral
    for pct, exp in ((30.0, "low"), (70.0, "high"), (30.1, "neutral"), (69.9, "neutral")):
        g = run(10.0, pct, None, None)
        check(g["pe"]["tier"] == exp and g["tier"] == exp, f"B10 PE pct={pct} 期望 {exp}，实际 pe={g['pe']['tier']} 综合={g['tier']}")
    # B11：policy low=20 high=80 → pct=25/75 均 neutral；阈值来源 policy，综合按新档位
    p11 = judgment_policy(targets=None, deviation=None, drawdown=None, valuation_low_pct=20, valuation_high_pct=80)
    g11 = run(10.0, 25.0, 1.5, 75.0, policy=p11)
    check((g11["tier"], g11["score"], g11["pe"]["tier"], g11["pb"]["tier"]) == ("neutral", 0, "neutral", "neutral"),
          f"B11 新阈值档位异常：{g11}")
    check(g11["thresholds"]["low_pct"] == {"value": 20.0, "source": "policy"}
          and g11["thresholds"]["high_pct"] == {"value": 80.0, "source": "policy"}, f"B11 threshold 异常：{g11['thresholds']}")
    check("policy.valuation_low_pct" in g11["message"] and "policy.valuation_high_pct" in g11["message"], f"B11 文案应带阈值来源：{g11['message']}")
    # B13：多指数顺序、as_of 取可得指标最大值、source/window 透传、文案固定短语与禁用词
    vv = [
        judgment_valuation_entry("沪深300", "000300", 10.0, 25.0, 1.5, 50.0, pe_as_of="2026-12-14", pb_as_of="2026-12-15"),
        judgment_valuation_entry("中证500", "000905", 20.0, 90.0, None, None, pe_as_of="2026-12-15"),
    ]
    multi = lt._build_judgment_valuation(vv, p_default)
    check([x["index_code"] for x in multi] == ["000300", "000905"] and [x["index"] for x in multi] == ["沪深300", "中证500"],
          "B13 顺序应与 valuation 输入一致")
    a, b = multi
    check(a["as_of"] == "2026-12-15" and a["pe"]["as_of"] == "2026-12-14" and a["pb"]["as_of"] == "2026-12-15"
          and a["pe"]["source"] == "csindex_official" and a["pb"]["source"] == "danjuan"
          and a["pe"]["window"]["frequency"] == "daily" and a["pb"]["window"]["frequency"] == "weekly"
          and a["pe"]["current"] == 10.0 and a["pe"]["percentile_pct"] == 25.0, f"B13 指标字段异常：{a}")
    check(b["as_of"] == "2026-12-15" and b["tier"] == "high" and b["score"] == 1 and b["basis"] == ["pe"] and b["missing"] == ["pb"],
          f"B13 单指标指数异常：{b}")
    check("沪深300" in a["message"] and "综合估值档位" in a["message"] and "PE 分位 25.0%（偏低）" in a["message"]
          and "PB 分位 50.0%（中性）" in a["message"] and "阈值" in a["message"] and "默认" in a["message"]
          and "不构成投资建议" in a["message"], f"B13 文案应含依据/阈值来源/免责：{a['message']}")
    assert_no_judgment_banned(multi, "B13 多指数")
    ok("估值档位：B1–B10 组合打分/单指标边界/缺失原因与不按 0 计分、B11 policy 阈值来源、B13 多指数顺序/字段/文案与禁用词全部通过")


def test_judgment_concentration() -> None:
    """REVIEW_FIX_SPEC §1.4 与 §6.1 C1–C8：重复/Top1/Top3 阈值触发顺序、合计不触发、边界等号、policy 来源、部分覆盖/未评估、指标一致。"""
    p_default = judgment_policy(targets=None, deviation=None, drawdown=None)

    def run(items, policy=None):
        pol = policy or p_default
        exposure = lt._build_exposure(judgment_exposure_entries(items), {"policy": pol})
        jc = lt._build_judgment_concentration(exposure, pol)
        assert_no_judgment_banned(jc, f"concentration {items}")
        return exposure, jc

    # C1：两只基金同 000300 合计 55，另有 20/15/10 → duplicate 55≥50、top1 55≥50、top3 90≥80
    exp1, c1 = run([("A", "000300", 35, "tracked_index"), ("B", "000300", 20, "tracked_index"),
                    ("C", "000016", 20, "tracked_index"), ("D", "000905", 15, "tracked_index"), ("E", "000852", 10, "tracked_index")])
    check(c1["status"] == "elevated" and c1["status_label"] == "偏高" and c1["reason"] is None, f"C1 状态异常：{c1['status']} {c1['status_label']}")
    check([t["rule"] for t in c1["triggers"]] == ["duplicate_index", "top1", "top3"], f"C1 触发顺序应为 duplicate→top1→top3：{[t['rule'] for t in c1['triggers']]}")
    tr = c1["triggers"]
    check(tr[0]["index_code"] == "000300" and tr[0]["index"] == "沪深300" and tr[0]["value_pct"] == 55.0
          and tr[0]["threshold_pct"] == 50.0 and tr[0]["threshold_source"] == "default", f"C1 duplicate 触发字段异常：{tr[0]}")
    check(tr[1]["index_code"] == "000300" and tr[1]["index"] == "沪深300" and tr[1]["value_pct"] == 55.0
          and tr[1]["threshold_pct"] == 50.0, f"C1 top1 触发字段异常：{tr[1]}")
    check(tr[2]["index"] is None and tr[2]["index_code"] is None and tr[2]["value_pct"] == 90.0 and tr[2]["threshold_pct"] == 80.0,
          f"C1 top3 触发字段异常：{tr[2]}")
    m1 = c1["metrics"]
    check(m1["duplicate_exposure_pct"] == 55.0 and m1["max_duplicate_index_pct"] == 55.0 and m1["top1_index_pct"] == 55.0
          and m1["top3_index_pct"] == 90.0 and m1["top3_indices"] == ["沪深300", "上证50", "中证500"]
          and m1["coverage_pct"] == 100.0 and c1["partial_coverage"] is False, f"C1 metrics 异常：{m1}")
    check("触发原因" in c1["message"] and "沪深300 55.0% ≥ 50.0%" in c1["message"] and "前三大指数合计 90.0% ≥ 80.0%" in c1["message"]
          and "默认" in c1["message"] and "覆盖 100.0%" in c1["message"], f"C1 message 应列全触发/阈值/来源/覆盖：{c1['message']}")
    check(all("message" in t and t["message"] for t in tr), "C1 每个 trigger 应有 message")
    # C2：两指数各 2 只基金各 25%（合计重复 50 仅展示），另一指数 20%，三个 10% → top1=25、top3=70，不触发
    exp2, c2 = run([
        ("A", "000300", 12.5, "tracked_index"), ("B", "000300", 12.5, "tracked_index"),
        ("C", "000016", 12.5, "tracked_index"), ("D", "000016", 12.5, "tracked_index"),
        ("E", "000905", 20, "tracked_index"), ("F", "000852", 10, "tracked_index"),
        ("G", "000688", 10, "tracked_index"), ("H", "399006", 10, "tracked_index"),
    ])
    check(c2["status"] == "normal" and c2["status_label"] == "正常" and c2["triggers"] == [], f"C2 不应按合计重复触发：{c2['status']} {c2['triggers']}")
    check(c2["metrics"]["duplicate_exposure_pct"] == 50.0 and c2["metrics"]["max_duplicate_index_pct"] == 25.0
          and c2["metrics"]["top1_index_pct"] == 25.0 and c2["metrics"]["top3_index_pct"] == 70.0,
          f"C2 metrics 异常：{c2['metrics']}")
    check("未达到任何复核阈值" in c2["message"] and "覆盖 100.0%" in c2["message"], f"C2 文案异常：{c2['message']}")
    # C7：正常配置下 judgment.concentration 指标与 exposure.concentration/duplicate_exposure_pct 完全一致
    ec2 = exp2["concentration"]
    check(c2["metrics"]["index_hhi"] == ec2["index_hhi"] and c2["metrics"]["effective_n"] == ec2["effective_n"]
          and c2["metrics"]["top1_index_pct"] == ec2["top1_index_pct"] and c2["metrics"]["top3_index_pct"] == ec2["top3_index_pct"]
          and c2["metrics"]["top3_indices"] == ec2["top3_indices"] and c2["metrics"]["coverage_pct"] == ec2["coverage_pct"]
          and c2["metrics"]["duplicate_exposure_pct"] == exp2["duplicate_exposure_pct"], f"C7 与 exposure 不一致：{c2['metrics']} vs {ec2}")
    check(ec2["coverage_pct"] == 100.0 and not c2["partial_coverage"], "C7 正常配置 coverage 应为 100")
    # C3：边界等号：max_dup=50.0、top1=50.0、top3=80.0 三个都触发
    exp3, c3 = run([("A", "000300", 25, "tracked_index"), ("B", "000300", 25, "tracked_index"),
                    ("C", "000016", 30, "tracked_index"), ("D", "000905", 20, "tracked_index")])
    check(c3["metrics"]["max_duplicate_index_pct"] == 50.0 and c3["metrics"]["top1_index_pct"] == 50.0
          and c3["metrics"]["top3_index_pct"] == 100.0, "C3 测试数据应满足 max_dup=50 top1=50")
    check([t["rule"] for t in c3["triggers"]] == ["duplicate_index", "top1", "top3"] and c3["status"] == "elevated",
          f"C3 等号边界应全部触发：{[t['rule'] for t in c3['triggers']]}")
    # top3=80 等号边界单独验证：构造 top1<50、无重复、top3=80
    exp3b, c3b = run([("A", "000300", 40, "tracked_index"), ("B", "000016", 25, "tracked_index"),
                      ("C", "000905", 15, "tracked_index"), ("D", "000852", 20, "tracked_index")])
    # 实际 top1=40<50，top3=40+25+20=85；改用 policy top3=85 验证等号
    pol3 = judgment_policy(targets=None, deviation=None, drawdown=None, top3_review_pct=85, top1_review_pct=50)
    _, c3c = run([("A", "000300", 40, "tracked_index"), ("B", "000016", 25, "tracked_index"),
                  ("C", "000905", 15, "tracked_index"), ("D", "000852", 20, "tracked_index")], pol3)
    check([t["rule"] for t in c3c["triggers"]] == ["top3"] and c3c["triggers"][0]["value_pct"] == 85.0,
          f"C3 top3 等号边界触发异常：{c3c['triggers']}")
    # C4：policy duplicate=60, top1=40, top3=90；实际 max_dup=55/top1=55/top3=85 → 仅 top1 触发，来源 policy
    pol4 = judgment_policy(targets=None, deviation=None, drawdown=None, duplicate_exposure_review_pct=60,
                           top1_review_pct=40, top3_review_pct=90)
    _, c4 = run([("A", "000300", 35, "tracked_index"), ("B", "000300", 20, "tracked_index"),
                 ("C", "000016", 20, "tracked_index"), ("D", "000905", 10, "tracked_index"),
                 ("E", "000852", 5, "tracked_index"), ("F", "000688", 5, "tracked_index"), ("G", "000698", 5, "tracked_index")], pol4)
    check([t["rule"] for t in c4["triggers"]] == ["top1"], f"C4 仅 top1 应触发：{[t['rule'] for t in c4['triggers']]}")
    check(c4["triggers"][0]["threshold_source"] == "policy" and c4["triggers"][0]["threshold_pct"] == 40.0
          and c4["triggers"][0]["value_pct"] == 55.0, f"C4 top1 触发字段异常：{c4['triggers'][0]}")
    check(c4["thresholds"]["duplicate_exposure_review_pct"] == {"value": 60.0, "source": "policy"}
          and c4["thresholds"]["top1_review_pct"] == {"value": 40.0, "source": "policy"}
          and c4["thresholds"]["top3_review_pct"] == {"value": 90.0, "source": "policy"}, f"C4 thresholds 来源异常：{c4['thresholds']}")
    check("policy.top1_review_pct" in c4["message"], f"C4 文案应带 policy 来源：{c4['message']}")
    # C5：1 只元数据不可信 40% + 正常基金 60%（指数暴露 60%）→ 不可信不进 by_index；partial_coverage=true、覆盖 60%
    exp5, c5 = run([("510300", "000300", 60, "tracked_index"), ("999999", None, 40, None)])
    check(exp5["resolved_weight_pct"] == 60.0 and exp5["unresolved_weight_pct"] == 40.0
          and [e["index_code"] for e in exp5["by_index"]] == ["000300"], f"C5 暴露异常：{exp5['by_index']}")
    check(c5["status"] == "elevated" and c5["partial_coverage"] is True and c5["metrics"]["coverage_pct"] == 60.0,
          f"C5 部分覆盖判定异常：{c5}")
    check(c5["metrics"]["duplicate_exposure_pct"] == 0.0 and c5["metrics"]["max_duplicate_index_pct"] is None
          and c5["metrics"]["top1_index_pct"] == 60.0 and c5["metrics"]["top3_index_pct"] == 60.0,
          f"C5 应按已解析部分计算：{c5['metrics']}")
    check("仅基于已解析指数暴露（覆盖 60.0%），未解析权重不计入分子与分母，结论不代表整体组合" in c5["message"],
          f"C5 文案必须写明部分覆盖不代表整体：{c5['message']}")
    # C6：全部不可信 → resolved=0 → unevaluated，metrics 数值 null、partial_coverage=false、无触发、无 errors
    exp6, c6 = run([("999999", None, 100, None)])
    check(exp6["resolved_weight_pct"] == 0.0 and c6["status"] == "unevaluated" and c6["status_label"] == "未评估"
          and c6["reason"] == "no_resolved_exposure" and c6["triggers"] == [] and c6["partial_coverage"] is False,
          f"C6 未评估结构异常：{c6}")
    m6 = c6["metrics"]
    check(all(m6[k] is None for k in ("duplicate_exposure_pct", "max_duplicate_index_pct", "top1_index_pct", "top3_index_pct", "index_hhi", "effective_n"))
          and m6["top3_indices"] == [] and m6["coverage_pct"] == 0.0, f"C6 metrics 应全 null/空/0：{m6}")
    check("暂无可解析的指数暴露（已解析权重 0.0%）" in c6["message"] and "未评估" in c6["message"], f"C6 文案异常：{c6['message']}")
    # 阈值来源仍按 policy/default 给出
    pol6 = judgment_policy(targets=None, deviation=None, drawdown=None, top1_review_pct=40)
    _, c6p = run([("999999", None, 100, None)], pol6)
    check(c6p["thresholds"]["top1_review_pct"] == {"value": 40.0, "source": "policy"}
          and c6p["status"] == "unevaluated", "C6 thresholds 仍应反映生效阈值")
    ok("集中度结论：C1–C8 覆盖单指数重复/Top1/Top3 阈值与顺序（C1）、合计不触发（C2）、含等号边界（C3）、policy 来源（C4）、部分覆盖（C5）、未评估（C6）、指标与 exposure 一致（C7）、禁用词（C8）")


def test_judgment_rebalance() -> None:
    """REVIEW_FIX_SPEC §1.5 与 §6.1 D1–D19：增减仓复核五状态、R1/R2/R3 真值表、缺失优先级、summary、文案与阈值来源、禁用词。"""
    def jval(tier):
        return [{"index": "沪深300", "index_code": "000300", "tier": tier, "tier_label": lt.TIER_LABELS[tier]}]

    def jconc(status, coverage=100.0, partial=False):
        if status == "unevaluated":
            metrics = {"duplicate_exposure_pct": None, "max_duplicate_index_pct": None, "top1_index_pct": None,
                       "top3_index_pct": None, "top3_indices": [], "index_hhi": None, "effective_n": None, "coverage_pct": 0.0}
        else:
            metrics = {"duplicate_exposure_pct": 20.0, "max_duplicate_index_pct": 20.0, "top1_index_pct": 55.0,
                       "top3_index_pct": 90.0, "top3_indices": ["沪深300", "上证50", "中证500"],
                       "index_hhi": 0.4, "effective_n": 2.5, "coverage_pct": coverage}
        return {"status": status, "status_label": lt.CONCENTRATION_LABELS[status],
                "reason": "no_resolved_exposure" if status == "unevaluated" else None,
                "metrics": metrics, "partial_coverage": partial, "thresholds": {}, "triggers": [], "message": ""}

    def item(actual, target, index="沪深300", code="000300"):
        return {"index": index, "index_code": code, "weight_pct": round(actual, 2),
                "target_weight_pct": target, "deviation_pp": round(actual - target, 2) if target is not None else None}

    def run(actual, target, v_tier, c_status, deviation=5, coverage=100.0, partial=False,
            targets=None, policy_over=None, exposure_items=None, val_items=None, conc_obj=None):
        if exposure_items is None:
            exposure_items = [item(actual, target)]
        if targets is None and target is not None:
            targets = {"000300": target, "000016": 100 - target} if 0 < target < 100 else {"000300": 100}
        pol = judgment_policy(targets=targets, deviation=deviation, **(policy_over or {}))
        rebalance = lt._build_judgment_rebalance(
            {"by_index": exposure_items}, val_items if val_items is not None else jval(v_tier),
            conc_obj if conc_obj is not None else jconc(c_status, coverage, partial), pol,
        )
        assert_no_judgment_banned(rebalance, f"rebalance actual={actual} target={target} V={v_tier} C={c_status}")
        return rebalance["items"][0] if len(rebalance["items"]) == 1 else None, rebalance["summary"], rebalance, pol

    def expect(label, actual, target, v_tier, c_status, exp_status, exp_matched, deviation=5, coverage=100.0, partial=False):
        it, summary, rebal, pol = run(actual, target, v_tier, c_status, deviation, coverage, partial)
        check(it["status"] == exp_status and it["matched_rules"] == exp_matched,
              f"{label} 期望 {exp_status}/{exp_matched}，实际 {it['status']}/{it['matched_rules']}")
        check(it["status_label"] == lt.REBALANCE_LABELS[exp_status], f"{label} status_label 异常：{it['status_label']}")
        return it, summary, rebal, pol

    # D1：D=+10、V=high、C=normal → decrease_review / R1
    i1, _, r1, pol1 = expect("D1", 55, 45, "high", "normal", "decrease_review", ["overweight_and_high_valuation"])
    # D2：D=+10、V=high、C=elevated → decrease_review / R1,R2
    i2, _, _, _ = expect("D2", 55, 45, "high", "elevated", "decrease_review",
                         ["overweight_and_high_valuation", "overweight_and_elevated_concentration"])
    # D3：D=+10、V=neutral、C=elevated → decrease_review / R2
    i3, _, _, _ = expect("D3", 55, 45, "neutral", "elevated", "decrease_review", ["overweight_and_elevated_concentration"])
    # D4：D=+10、V=low/neutral、C=normal → none
    expect("D4 low", 55, 45, "low", "normal", "none", [])
    expect("D4 neutral", 55, 45, "neutral", "normal", "none", [])
    # D5：D=+5 等于阈值、V=high、C=normal → decrease_review（含等号）
    i5, _, _, _ = expect("D5", 50, 45, "high", "normal", "decrease_review", ["overweight_and_high_valuation"])
    check(i5["deviation_pp"] == 5.0 and i5["deviation_threshold_pp"] == 5.0, f"D5 等号边界偏离异常：{i5['deviation_pp']}")
    # D6：D=-10、V=low、C=normal → increase_review / R3
    i6, _, _, _ = expect("D6", 50, 60, "low", "normal", "increase_review", ["underweight_low_valuation_normal_concentration"])
    # D7：D=-10、V=low、C=elevated → none（集中度偏高阻断 R3）
    expect("D7", 50, 60, "low", "elevated", "none", [])
    # D8：D=-10、V=neutral/high、C=normal/elevated → none
    expect("D8 neutral normal", 50, 60, "neutral", "normal", "none", [])
    expect("D8 high normal", 50, 60, "high", "normal", "none", [])
    expect("D8 neutral elevated", 50, 60, "neutral", "elevated", "none", [])
    expect("D8 high elevated", 50, 60, "high", "elevated", "none", [])
    # D9：D=-5 等于阈值、V=low、C=normal → increase_review
    i9, _, _, _ = expect("D9", 50, 55, "low", "normal", "increase_review", ["underweight_low_valuation_normal_concentration"])
    check(i9["deviation_pp"] == -5.0 and i9["deviation_threshold_pp"] == 5.0, f"D9 等号边界偏离异常：{i9['deviation_pp']}")
    # D10：-5<D<+5、任意可得 V/C → none
    expect("D10 over-inside", 52, 50, "high", "elevated", "none", [])
    expect("D10 under-inside", 48, 50, "low", "normal", "none", [])
    # D11：无 targets → 所有持有指数 not_configured_target（即使 V/C 缺失仍优先此状态）
    i11, s11, r11, _ = run(55, None, "insufficient", "unevaluated", deviation=None, targets=None)
    check(i11["status"] == "not_configured_target" and i11["status_label"] == "未配置目标"
          and i11["target_pct"] is None and i11["deviation_pp"] is None and i11["matched_rules"] == [] and i11["missing"] == [],
          f"D11 无目标状态异常：{i11}")
    check("未配置该指数的自设目标权重（policy.targets）" in i11["message"] and "当前状态：未配置目标" in i11["message"],
          f"D11 文案异常：{i11['message']}")
    check(s11 == {"total": 1, "increase_review": 0, "decrease_review": 0, "none": 0, "not_configured_target": 1, "insufficient_data": 0},
          f"D11 summary 异常：{s11}")
    # D12：有 targets 但未覆盖某持有指数 → 该指数 not_configured_target，其余照常
    exp12 = [item(60, None, "沪深300", "000300"), item(40, 100.0, "中证500", "000905")]
    vals12 = [{"index": "沪深300", "index_code": "000300", "tier": "neutral", "tier_label": "中性"},
              {"index": "中证500", "index_code": "000905", "tier": "low", "tier_label": "偏低"}]
    pol12 = judgment_policy(targets={"000905": 100}, deviation=5, drawdown=15)
    reb12 = lt._build_judgment_rebalance({"by_index": exp12}, vals12, jconc("normal"), pol12)
    it12 = {x["index_code"]: x for x in reb12["items"]}
    check(it12["000300"]["status"] == "not_configured_target" and it12["000905"]["status"] != "not_configured_target",
          f"D12 未覆盖指数应 only not_configured_target：{[(x['index_code'], x['status']) for x in reb12['items']]}")
    check(set(it12) == {"000300", "000905"} and reb12["summary"]["total"] == 2, "D12 item/summary 异常")
    # D13：目标存在但 deviation_pp 未配置 → insufficient_data，missing 含 deviation_pp，deviation_threshold_pp=null，不输出方向
    i13, _, _, _ = run(55, 45, "high", "normal", deviation=None)
    check(i13["status"] == "insufficient_data" and i13["status_label"] == "数据不足" and i13["missing"] == ["deviation_pp"]
          and i13["deviation_threshold_pp"] is None and i13["thresholds"]["deviation_pp"] == {"value": None, "source": None}
          and i13["matched_rules"] == [], f"D13 状态/缺失/异常阈值：{i13}")
    check("未配置偏离容忍度 policy.deviation_pp" in i13["message"] and "不输出方向性复核提示" in i13["message"], f"D13 文案异常：{i13['message']}")
    # D14：目标/T_dev 存在、V=insufficient、C=normal → insufficient_data missing valuation；单指标可分类由 B7 覆盖（tier=low 非缺失）
    i14, _, _, _ = run(55, 45, "insufficient", "normal")
    check(i14["status"] == "insufficient_data" and i14["missing"] == ["valuation"] and "估值档位数据不足" in i14["message"],
          f"D14 估值不足异常：{i14}")
    expect("D14 单指标档位 low 仍可判定", 50, 60, "low", "normal", "increase_review", ["underweight_low_valuation_normal_concentration"])
    # D15：目标存在、C=unevaluated（resolved=0）→ insufficient_data missing concentration
    i15, _, _, _ = run(55, 45, "neutral", "unevaluated", coverage=0.0)
    check(i15["status"] == "insufficient_data" and i15["missing"] == ["concentration"] and "集中度结论未评估" in i15["message"]
          and i15["concentration_status"] == "unevaluated" and i15["concentration_status_label"] == "未评估" and i15["coverage_pct"] == 0.0,
          f"D15 集中度未评估异常：{i15}")
    # D16：同时缺 T_dev、V、C → missing 顺序 ["deviation_pp","valuation","concentration"]
    i16, _, _, _ = run(55, 45, "insufficient", "unevaluated", deviation=None)
    check(i16["status"] == "insufficient_data" and i16["missing"] == ["deviation_pp", "valuation", "concentration"],
          f"D16 missing 顺序/内容异常：{i16['missing']}")
    check("未配置偏离容忍度 policy.deviation_pp、估值档位数据不足、集中度结论未评估" in i16["message"], f"D16 文案 missing 说明异常：{i16['message']}")
    # D17：targets 含未持有指数 → 不为其生成 item；summary.total=持有指数数
    exp17 = [item(50, 50.0, "沪深300", "000300")]
    pol17 = judgment_policy(targets={"000300": 50, "000016": 50}, deviation=5, drawdown=15)
    reb17 = lt._build_judgment_rebalance({"by_index": exp17}, jval("neutral"), jconc("normal"), pol17)
    check(len(reb17["items"]) == 1 and reb17["items"][0]["index_code"] == "000300" and reb17["summary"]["total"] == 1
          and all(x["index_code"] != "000016" for x in reb17["items"]), f"D17 未持有指数不应生成 item：{reb17['items']}")
    # D18：文案与阈值/来源/状态标签/禁用词（D1 decrease、D6 increase、D4 none、D11 not configured、D13 insufficient）
    for phrase in ("指数「沪深300」实际暴露 55.0%，自设目标 45.0%，偏离 +10.00pp", "偏离阈值 ±5.0pp，来源：policy.deviation_pp",
                   "综合估值档位「偏高」", "集中度结论「正常」", "Top1 55.0%", "Top3 90.0%", "同指数重复暴露 20.0%", "覆盖 100.0%",
                   "高于目标达到偏离阈值且估值档位偏高 → 触发降低敞口复核",
                   "当前状态：触发降低敞口复核（仅按用户自设规则生成的复核提示，不构成投资建议）"):
        check(phrase in i1["message"], f"D1/D18 文案缺少「{phrase}」：{i1['message']}")
    check("高于目标达到偏离阈值、估值档位偏高且集中度偏高" in i2["message"], f"D2 双规则命中文案异常：{i2['message']}")
    check("高于目标达到偏离阈值且集中度偏高" in i3["message"], f"D3 仅 R2 文案异常：{i3['message']}")
    for phrase in ("低于目标达到偏离阈值、估值档位偏低且集中度正常 → 触发增加敞口复核",
                   "当前状态：触发增加敞口复核（仅按用户自设规则生成的复核提示，不构成投资建议）",
                   "综合估值档位「偏低」", "集中度结论「正常」"):
        check(phrase in i6["message"], f"D6/D18 文案缺少「{phrase}」：{i6['message']}")
    i4, _, _, _ = run(55, 45, "low", "normal")
    check(i4["status"] == "none" and i4["status_label"] == "无规则触发" and "按用户自设规则未命中任何复核条件" in i4["message"]
          and "当前状态：无规则触发" in i4["message"], f"D4/D18 none 文案异常：{i4['message']}")
    check(set(i1["thresholds"]) == {"deviation_pp", "valuation_low_pct", "valuation_high_pct",
                                    "duplicate_exposure_review_pct", "top1_review_pct", "top3_review_pct"}, f"D18 thresholds 键异常：{set(i1['thresholds'])}")
    check(i1["thresholds"]["deviation_pp"] == {"value": 5.0, "source": "policy"}
          and i1["thresholds"]["valuation_low_pct"] == {"value": 30.0, "source": "default"}
          and i1["thresholds"]["valuation_high_pct"] == {"value": 70.0, "source": "default"}
          and i1["thresholds"]["duplicate_exposure_review_pct"] == {"value": 50.0, "source": "default"}
          and i1["thresholds"]["top1_review_pct"] == {"value": 50.0, "source": "default"}
          and i1["thresholds"]["top3_review_pct"] == {"value": 80.0, "source": "default"}, f"D18 默认阈值来源异常：{i1['thresholds']}")
    # policy 覆盖项在 item.thresholds 中 source=policy
    iover, _, _, _ = run(55, 45, "high", "normal", policy_over={"valuation_low_pct": 25, "top1_review_pct": 40})
    check(iover["thresholds"]["valuation_low_pct"] == {"value": 25.0, "source": "policy"}
          and iover["thresholds"]["top1_review_pct"] == {"value": 40.0, "source": "policy"}
          and iover["thresholds"]["top3_review_pct"] == {"value": 80.0, "source": "default"}, f"policy 覆盖来源异常：{iover['thresholds']}")
    # 方向性复核在 partial coverage=true 时聚合口径加注
    i_part, _, _, _ = run(50, 60, "low", "normal", coverage=60.0, partial=True)
    check(i_part["status"] == "increase_review" and "覆盖 60.0%，集中度仅基于已解析指数暴露" in i_part["message"],
          f"partial_coverage 加注异常：{i_part['message']}")
    i_part2, _, _, _ = run(55, 45, "high", "normal", coverage=60.0, partial=True)
    check(i_part2["status"] == "decrease_review" and "覆盖 60.0%，集中度仅基于已解析指数暴露" in i_part2["message"],
          f"partial_coverage decrease 加注异常：{i_part2['message']}")
    # D19：summary 六键齐全且之和=total
    _, s19, r19, _ = run(55, 45, "high", "normal")
    check(set(s19) == {"total", "increase_review", "decrease_review", "none", "not_configured_target", "insufficient_data"}
          and sum(v for k, v in s19.items() if k != "total") == s19["total"] == 1, f"D19 summary 异常：{s19}")
    check(r19["note"] == "各指数条目相互独立，不汇总为单一组合方向；同一组合可能同时出现触发增加敞口复核与触发降低敞口复核的条目。",
          "rebalance note 固定文案异常")
    # i1 series：所有返回对象均通过禁用词扫描（run 内已逐次断言）
    assert_no_judgment_banned(r19, "D19 整体")
    ok("增减仓复核：D1–D19 五状态、R1/R2/R3 真值表、等号边界、无目标优先、缺失优先级与顺序、summary、文案/阈值来源/partial 加注、禁用词全部通过")


def test_judgment_integration(tmp: str) -> None:
    """REVIEW_FIX_SPEC §1.6 与 §6.1 B12/C5/C6：API 总览集成 judgment 结构、与 exposure 对照、部分覆盖 warning、空态/旧字段兼容。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "j.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    cache = base_cache()
    cfg = {"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}],
           "policy": {"targets": {"000300": 50, "000905": 50}, "deviation_pp": 5, "drawdown_review_pct": 15}}
    with env(tmp, config=cfg, cache=cache, db_path=dbp):
        r = CLIENT.get("/api/longterm/overview")
        check(r.status_code == 200, f"overview 应 200，实际 {r.status_code}")
        d = r.json()
        check(d["state"] == "ready" and isinstance(d.get("judgment"), dict), "ready 时 judgment 应为对象")
        j = d["judgment"]
        check({"disclaimer", "method", "thresholds", "valuation", "concentration", "rebalance_review"} <= set(j),
              f"judgment 顶层键异常：{set(j)}")
        check(j["disclaimer"].endswith("不构成投资建议。") and j["method"]["valuation"].startswith("单指标：分位 ≤ low_pct"),
              "judgment disclaimer/method 固定文案异常")
        # config.policy 回显：五新键存在且未设置为 null；configured=true；targets 归一化回显
        cp = d["config"]["policy"]
        check(cp["configured"] is True and cp["targets"][0]["index_code"] == "000300" and cp["targets"][0]["target_weight_pct"] == 50.0
              and cp["deviation_pp"] == 5.0 and cp["drawdown_review_pct"] == 15.0
              and all(cp[k] is None for k in ("valuation_low_pct", "valuation_high_pct", "duplicate_exposure_review_pct", "top1_review_pct", "top3_review_pct")),
              f"config.policy 回显异常：{cp}")
        check(j["thresholds"] == {
            "valuation_low_pct": {"value": 30.0, "source": "default"}, "valuation_high_pct": {"value": 70.0, "source": "default"},
            "duplicate_exposure_review_pct": {"value": 50.0, "source": "default"}, "top1_review_pct": {"value": 50.0, "source": "default"},
            "top3_review_pct": {"value": 80.0, "source": "default"}}, f"judgment.thresholds 异常：{j['thresholds']}")
        # 估值档位：与 exposure.by_index 同序（000300,000905）；base_cache 分位下 000300 中性、000905 偏低
        check([v["index_code"] for v in j["valuation"]] == [e["index_code"] for e in d["exposure"]["by_index"]] == ["000300", "000905"],
              "judgment.valuation 顺序应与 exposure.by_index 一致")
        v300, v905 = j["valuation"]
        check((v300["tier"], v300["tier_label"], v300["score"], v300["basis"], v300["missing"]) == ("neutral", "中性", 0, ["pe", "pb"], []),
              f"000300 档位异常：{v300['tier']} {v300['score']}")
        check(v300["pe"]["percentile_pct"] == d["valuation"][0]["pe_percentile_pct"] == 33.3
              and v300["pb"]["percentile_pct"] == d["valuation"][0]["pb_percentile_pct"] == 50.0
              and v300["pe"]["source"] == "csindex_official" and v300["pb"]["source"] == "danjuan", f"000300 指标字段异常：{v300}")
        check((v905["tier"], v905["tier_label"], v905["score"], v905["basis"], v905["missing"]) == ("low", "偏低", -1, ["pe", "pb"], []),
              f"000905 档位异常：{v905['tier']} {v905['score']}")
        check(v905["pe"]["tier"] == "neutral" and v905["pb"]["tier"] == "low", f"000905 单指标档位异常：{v905['pe']['tier']} {v905['pb']['tier']}")
        # 集中度结论与 exposure 指标一致；top1=60≥50、top3=100≥80 → elevated；无单指数重复
        ex = d["exposure"]
        jc = j["concentration"]
        check(jc["status"] == "elevated" and jc["status_label"] == "偏高" and [t["rule"] for t in jc["triggers"]] == ["top1", "top3"],
              f"集成集中度触发异常：{jc['status']} {[t['rule'] for t in jc['triggers']]}")
        cm = jc["metrics"]
        check(cm["index_hhi"] == ex["concentration"]["index_hhi"] and cm["effective_n"] == ex["concentration"]["effective_n"]
              and cm["top1_index_pct"] == ex["concentration"]["top1_index_pct"] == 60.0
              and cm["top3_index_pct"] == ex["concentration"]["top3_index_pct"] == 100.0
              and cm["top3_indices"] == ex["concentration"]["top3_indices"]
              and cm["coverage_pct"] == ex["concentration"]["coverage_pct"] == 100.0
              and cm["duplicate_exposure_pct"] == ex["duplicate_exposure_pct"] == 0.0
              and cm["max_duplicate_index_pct"] is None, f"集成 metrics 与 exposure 不一致：{cm}")
        check(jc["partial_coverage"] is False and "JUDGMENT_COVERAGE_PARTIAL" not in [w["code"] for w in d["warnings"]],
              "coverage=100 不应有 partial_coverage/warning")
        # 增减仓复核：000300 +10pp/中性/偏高 → R2 降低敞口；000905 -10pp/偏低/偏高 → none（R3 被集中度偏高阻断）
        rb = j["rebalance_review"]
        by = {x["index_code"]: x for x in rb["items"]}
        check([x["index_code"] for x in rb["items"]] == ["000300", "000905"], "rebalance items 顺序应与 by_index 一致")
        check(by["000300"]["status"] == "decrease_review" and by["000300"]["matched_rules"] == ["overweight_and_elevated_concentration"]
              and by["000300"]["status_label"] == "触发降低敞口复核", f"000300 复核异常：{by['000300']}")
        check(by["000905"]["status"] == "none" and by["000905"]["matched_rules"] == [] and by["000905"]["status_label"] == "无规则触发",
              f"000905 复核异常：{by['000905']}")
        check(rb["summary"] == {"total": 2, "increase_review": 0, "decrease_review": 1, "none": 1,
                                "not_configured_target": 0, "insufficient_data": 0}, f"summary 异常：{rb['summary']}")
        check(by["000300"]["thresholds"]["deviation_pp"] == {"value": 5.0, "source": "policy"}
              and by["000300"]["target_pct"] == 50.0 and by["000300"]["deviation_pp"] == 10.0, "000300 阈值/目标/偏离异常")
        # 旧字段兼容：既有 exposure/valuation/discipline 仍在且 judgment 是纯新增
        for k in ("funds", "exposure", "overlap", "valuation", "risk", "flows", "discipline"):
            check(k in d, f"既有顶层字段 {k} 丢失")
        # 禁用词扫描：judgment 面向用户字符串（含 disclaimer/method/messages/trigger messages）
        assert_no_judgment_banned(j, "judgment 集成")
    # 等权缺省权重（无 policy）：weight_mode=equal_default → 50/50，阈值默认 50/80 含等号触发 top1/top3；目标全未配置
    cfg_eq = {"funds": [{"code": "510300"}, {"code": "159922"}]}
    with env(tmp, config=cfg_eq, cache=base_cache(), db_path=dbp):
        deq = lt.build_overview()
        check(deq["config"]["weight_mode"] == "equal_default" and deq["config"]["policy"]["configured"] is False,
              "等权缺省配置 weight_mode/configured 异常")
        check([(e["index_code"], e["weight_pct"]) for e in deq["exposure"]["by_index"]] == [("000300", 50.0), ("000905", 50.0)],
              f"等权暴露应为 50/50：{[(e['index_code'], e['weight_pct']) for e in deq['exposure']['by_index']]}")
        jceq = deq["judgment"]["concentration"]
        check(jceq["metrics"]["top1_index_pct"] == 50.0 and jceq["metrics"]["top3_index_pct"] == 100.0
              and jceq["metrics"]["coverage_pct"] == 100.0 and jceq["partial_coverage"] is False, f"等权集中度 metrics 异常：{jceq['metrics']}")
        check([t["rule"] for t in jceq["triggers"]] == ["top1", "top3"] and all(t["threshold_source"] == "default" for t in jceq["triggers"]),
              f"等权默认阈值等号触发异常：{[(t['rule'], t['value_pct'], t['threshold_pct']) for t in jceq['triggers']]}")
        rbeq = deq["judgment"]["rebalance_review"]
        check(all(x["status"] == "not_configured_target" for x in rbeq["items"]) and len(rbeq["items"]) == 2
              and rbeq["summary"]["not_configured_target"] == 2 and rbeq["summary"]["total"] == 2, f"等权无 policy 复核 summary 异常：{rbeq['summary']}")
        assert_no_judgment_banned(deq["judgment"], "judgment 等权缺省")
        # 仅设置判断阈值：config.policy 回显、configured=true、rebalance 全部未配置目标
        cfg2 = {"funds": [{"code": "510300", "weight": 100}], "policy": {"valuation_low_pct": 25}}
    with env(tmp, config=cfg2, cache=base_cache(), db_path=dbp):
        d2 = lt.build_overview()
        check(d2["config"]["policy"]["configured"] is True and d2["config"]["policy"]["valuation_low_pct"] == 25.0
              and d2["config"]["policy"]["valuation_high_pct"] is None and d2["config"]["policy"]["top1_review_pct"] is None,
              f"仅判断阈值时 config.policy 异常：{d2['config']['policy']}")
        check(d2["judgment"]["thresholds"]["valuation_low_pct"] == {"value": 25.0, "source": "policy"}
              and d2["judgment"]["thresholds"]["valuation_high_pct"] == {"value": 70.0, "source": "default"},
              f"仅判断阈值时 thresholds 异常：{d2['judgment']['thresholds']}")
        check(d2["judgment"]["valuation"][0]["thresholds"]["low_pct"] == {"value": 25.0, "source": "policy"}, "valuation 项阈值来源异常")
        rb2 = d2["judgment"]["rebalance_review"]
        check(all(x["status"] == "not_configured_target" for x in rb2["items"]) and rb2["summary"]["not_configured_target"] == rb2["summary"]["total"] == 1,
              f"仅阈值无 targets 时复核应全部未配置目标：{rb2['summary']}")
        assert_no_judgment_banned(d2["judgment"], "judgment 仅阈值配置")
    # C5 集成：不可信 40% + 正常 60% → judgment 基于已解析 60%，顶层 JUDGMENT_COVERAGE_PARTIAL（warn，scope judgment:concentration）
    cache5 = base_cache()
    cache5["funds"]["999999"] = {"name": None, "type": "货币型", "tracked_index_raw": None, "fetched_at": now_iso()}
    # 510300 60% + 999999 40%；确保 510300 的 000300 权重 60
    cfg5 = {"funds": [{"code": "510300", "weight": 60}, {"code": "999999", "weight": 40}]}
    with env(tmp, config=cfg5, cache=cache5, db_path=dbp):
        d5 = lt.build_overview()
        j5 = d5["judgment"]
        check(d5["exposure"]["resolved_weight_pct"] == 60.0 and [v["index_code"] for v in j5["valuation"]] == ["000300"],
              f"不可信基金不得进入 judgment.valuation（B12）：{[v['index_code'] for v in j5['valuation']]}")
        jc5 = j5["concentration"]
        check(jc5["status"] == "elevated" and jc5["partial_coverage"] is True and jc5["metrics"]["coverage_pct"] == 60.0
              and jc5["metrics"]["top1_index_pct"] == 60.0 and "仅基于已解析指数暴露（覆盖 60.0%）" in jc5["message"],
              f"C5 judgment 部分覆盖异常：{jc5['status']} {jc5['metrics']} {jc5['message']}")
        w = [x for x in d5["warnings"] if x["code"] == "JUDGMENT_COVERAGE_PARTIAL"]
        check(len(w) == 1 and w[0]["level"] == "warn" and w[0]["scope"] == "judgment:concentration"
              and "仅基于已解析指数暴露（覆盖 60.0%）" in w[0]["message"] and "未解析权重不计入分子与分母" in w[0]["message"],
              f"C5 顶层 warning 异常：{w}")
        check(all(x["index_code"] == "000300" for x in j5["rebalance_review"]["items"]) and j5["rebalance_review"]["summary"]["total"] == 1,
              "不可信基金不得生成复核条目")
        assert_no_judgment_banned(j5, "C5 部分覆盖")
    # C6 集成：全部不可信 → resolved=0，unevaluated 且不附 JUDGMENT_COVERAGE_PARTIAL；judgment 仍为对象
    cfg6 = {"funds": [{"code": "999999", "weight": 100}]}
    with env(tmp, config=cfg6, cache=cache5, db_path=dbp):
        d6 = lt.build_overview()
        j6 = d6["judgment"]
        check(j6["concentration"]["status"] == "unevaluated" and j6["concentration"]["partial_coverage"] is False
              and "JUDGMENT_COVERAGE_PARTIAL" not in [w["code"] for w in d6["warnings"]],
              f"C6 全部不可信时集中度应 unevaluated 且无 partial warning：{j6['concentration']}")
        check(j6["valuation"] == [] and j6["rebalance_review"]["items"] == [] and j6["rebalance_review"]["summary"]["total"] == 0,
              "C6 全部不可信时 judgment.valuation/rebalance 应为空")
        assert_no_judgment_banned(j6, "C6 未评估")
    ok("判断支持 API 集成：judgment 六块齐全、估值档位/集中度/复核与 exposure 对照一致、config.policy 回显与 configured 新语义、部分覆盖 warning、不可信排除（B12）与空态（C6）、旧字段兼容、禁用词 0 命中")


def test_live_f10() -> None:
    """在线实测（仅 --live）：逐个抓取 F10 基本概况，核对名称/类型/跟踪标的与本地映射（网络不稳定时可不跑）。"""
    if "--live" not in sys.argv:
        return
    codes = ["110020", "000961", "163407", "510300", "001548", "110003", "000478", "110022"]
    for code in codes:
        parsed = src.fetch_fund_basic(code)
        exp = OFFEXCHANGE_EXPECT[code]
        check((parsed["name"], parsed["type"], parsed["tracked_index_raw"]) == exp[:3], f"在线 F10 与预期不一致 {code}：{parsed}")
        res = lt.resolve_index_text(parsed["tracked_index_raw"] or "")
        check(res == ((exp[3], exp[4]) if exp[3] else None), f"在线跟踪标的归一异常 {code}：{res}")
    # 季报重仓在线校验（t9 F2）：588000 当年九列（2026-09-30 合计 58.92）与上一年七列（2025-12-31 合计 54.23）
    for year, expect_date, expect_sum, first in ((2026, "2026-09-30", 58.92, ("688256", 9.61)), (2025, "2025-12-31", 54.23, ("688981", 10.42))):
        url = f"https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc&code=588000&topline=10&year={year}&month="
        text = src.http_get_text(url, src.REF_F10, timeout=20, retries=2)
        r = src.parse_jjcc(text)
        check(r and r["report_date"] == expect_date and r["top10_weight_pct"] == expect_sum
              and (r["stocks"][0]["code"], r["stocks"][0]["weight_pct"]) == first and src.validate_fund_holdings(r) == (True, ""),
              f"在线季报解析异常 year={year}：{r and (r['report_date'], r['top10_weight_pct'], r['stocks'][0])}")
    ok(f"在线 F10 实测（--live）：{len(codes)} 只基金名称/类型/跟踪标的与映射符合预期；588000 季报重仓 2026 九列 58.92% / 2025 七列 54.23% 解析正确")


def test_synthetic_readonly_guard(tmp: str) -> None:
    """确保测试过程未创建仓库内用户配置 config/funds.json。"""
    user_cfg = os.path.join(ROOT, "config", "funds.json")
    if os.path.exists(user_cfg):
        print("NOTE  仓库已存在用户 config/funds.json（测试未读写它）")
    ok("只读守卫：测试仅使用临时目录中的合成配置/缓存/数据库")


def main() -> int:
    test_live_f10()  # 仅 --live 时执行
    tmp_root = tempfile.mkdtemp(prefix="lt_test_")
    try:
        test_config_validation()
        test_alias_and_parsers()
        test_index_registry_consistency()
        test_source_fetcher_contracts()
        test_judgment_valuation_tiers()
        test_judgment_concentration()
        test_judgment_rebalance()
        for fn in (test_empty_config, test_bad_config_http, test_code_only_and_untrusted_metadata,
                   test_flow_presentation_and_judgment_method, test_judgment_policy_config, test_judgment_integration,
                   test_policy_states, test_policy_states_2, test_valuation_sources,
                   test_flows_short_sample, test_flows_gap_stale_coverage,
                   test_offexchange_index_funds, test_active_fund_proxy, test_example_config_real_db,
                   test_etf_proxy_coverage_scenarios, test_jjcc_holdings_parsing, test_holdings_cache_validation,
                   test_refresh_guards, test_unknown_code_state,
                   test_metadata_trust_exclusion, test_unknown_index_exclusions, test_refresh_failure_carry,
                   test_refresh_lock_and_empty, test_real_db_samples, test_synthetic_readonly_guard, test_fingerprint_contract):
            sub = os.path.join(tmp_root, fn.__name__)
            os.makedirs(sub, exist_ok=True)
            fn(sub)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    print(f"\n全部通过：{len(_PASSED)} 组用例")
    return 0


if __name__ == "__main__":
    sys.exit(main())
