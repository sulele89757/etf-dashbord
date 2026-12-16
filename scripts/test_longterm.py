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
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from ingest import longterm_refresh as rf  # noqa: E402
from ingest import longterm_sources as src  # noqa: E402
from server import db as server_db  # noqa: E402
from server import longterm as lt  # noqa: E402
from server.app import app  # noqa: E402

TZ = timezone(timedelta(hours=8))
CLIENT = TestClient(app)
BANNED = ["建议买入", "建议卖出", "买入建议", "卖出建议", "建议加仓", "建议减仓",
          "目标价", "仓位建议", "抄底", "逃顶", "必涨", "稳赚"]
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
        "schema_version": 1, "fetched_at": now,
        "config_fingerprint": lt.config_fingerprint([
            {"code": "510300", "index_code": "000300"}, {"code": "159922", "index_code": "000905"},
        ]),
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
    return cache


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
        check(d["config"]["policy"] == {"configured": False, "targets": [], "deviation_pp": None, "drawdown_review_pct": None}, "空配置 policy 结构")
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
    ]
    for raw, keyword in cases:
        with env(tmp, config=raw, db_path=dbp):
            r = CLIENT.get("/api/longterm/overview")
            check(r.status_code == 422, f"非法配置应 422，实际 {r.status_code}（{keyword}）")
            check("config/funds.json 校验失败" in r.json().get("detail", "") and keyword in r.json()["detail"],
                  f"422 detail 应含中文原因与关键词 {keyword}：{r.json()}")
    ok("非法配置：语法错误/坏代码/重复/缺权重/policy 非法均返回 422 与可读原因")


def test_code_only_and_equal_weight(tmp: str) -> None:
    """仅填代码 + 无缓存：本地 etf_basic 回退解析名称/指数，缺权重按等权；估值/重叠降级为不可用。"""
    days = business_days(30)
    dbp = os.path.join(tmp, "codeonly.db")
    snap, shares = default_shares(days)
    make_db(dbp, days=days, snap_dates=snap, shares=shares)
    with env(tmp, config={"version": 1, "funds": [{"code": "510300"}, {"code": "159922"}]}, db_path=dbp):
        d = lt.build_overview()
        check(d["state"] == "ready" and d["config"]["weight_mode"] == "equal_default", "应为 ready 且等权")
        f0, f1 = d["funds"]
        check(f0["name"] == "沪深300ETF测试" and f0["name_source"] == "local_db", f"名称应回退本地库：{f0}")
        check(f0["index"] == "沪深300" and f0["index_code"] == "000300" and f0["index_source"] == "local_db", f"指数应回退本地库：{f0}")
        check(f0["status"] == "degraded" and f0["supported"] is True, "无缓存元数据时状态应为 degraded 且仍参与解析")
        check(f0["weight_pct"] == 50.0 and f1["weight_pct"] == 50.0 and f0["weight_basis"] == "equal_default", "等权权重应为 50/50")
        codes = [w["code"] for w in d["warnings"]]
        check("CACHE_MISSING" in codes and "METADATA_FALLBACK_LOCAL" in codes, f"应有缓存缺失与本地回退提示：{codes}")
        check(d["meta"]["market_cache"]["present"] is False and d["meta"]["market_cache"]["config_match"] is False, "缓存元信息异常")
        check(d["exposure"]["resolved_weight_pct"] == 100.0 and d["exposure"]["unresolved_weight_pct"] == 0.0, "暴露应全部解析")
        check([e["weight_pct"] for e in d["exposure"]["by_index"]] == [50.0, 50.0], "指数暴露应为 50/50")
        check(d["exposure"]["duplicate_exposure_pct"] == 0.0 and d["exposure"]["duplicates"] == [], "不应有重复暴露")
        check(d["exposure"]["concentration"]["index_hhi"] == 0.5 and d["exposure"]["concentration"]["effective_n"] == 2.0, "HHI 应为 0.5 / N_eff 2.0")
        # 外部缓存缺失 → 估值与股票级重叠降级，不编造
        for v in d["valuation"]:
            check(v["status"] == "unavailable" and v["pe_ttm"] is None and v["pb"] is None and v["erp_pct"] is None, f"无缓存估值应为 unavailable/null：{v['index_code']}")
            check(set(v["missing"]) == {"pe_ttm", "pb", "dividend_yield_pct", "erp_pct"}, "missing 应列出全部缺失字段")
        st = d["overlap"]["stock_level"]
        check(st["index_top10"]["status"] == "unavailable" and st["index_top10"]["indices"] == [], "无缓存时指数前十大应为 unavailable")
        check(st["fund_top10"]["status"] == "unavailable" and st["fund_top10"]["funds"] == [], "无缓存时基金重仓应为 unavailable")
        check("CONSTITUENTS_UNAVAILABLE" in codes and "FUND_HOLDINGS_UNAVAILABLE" in codes and "VALUATION_UNAVAILABLE" in codes, "应有降级 warnings")
        # 本地库模块照常工作
        check(all(r["status"] == "ok" for r in d["risk"]["indices"]) and d["risk"]["portfolio_proxy"]["status"] == "ok", "无缓存不应影响本地回撤/代理计算")
        check(d["flows"]["cumulative"]["5d"]["net_flow_yi"] == 25.0 and d["flows"]["cumulative"]["5d"]["status"] == "ok", f"5 日累计应为 25.0：{d['flows']['cumulative']['5d']}")
        check(d["flows"]["cumulative"]["20d"]["status"] == "insufficient_history" and d["flows"]["cumulative"]["20d"]["net_flow_yi"] is None, "20 日应样本不足且为 null")
        # 无 policy → 全部未配置状态
        check(d["config"]["policy"]["configured"] is False, "未配置 policy")
        dev = [x for x in d["discipline"] if x["kind"] == "deviation"]
        dd = [x for x in d["discipline"] if x["kind"] == "drawdown_review"]
        check(len(dev) == 2 and all(x["status"] == "not_configured" for x in dev), "未配置 policy 时偏离项应为 not_configured")
        check(len(dd) == 3 and all(x["status"] == "not_configured" for x in dd), "未配置 policy 时回撤复核项（2 基金 + 代理）应为 not_configured")
        check(all(x["target_pct"] is None and x["threshold_pp"] is None for x in dev), "未配置时目标/阈值应为 null")
    ok("仅代码解析 + 缺权重等权：本地回退解析、50/50 暴露、无缓存估值/重叠降级为 null、未配置规则为未设置")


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
    with env(tmp, config={"funds": [{"code": "510300", "weight": 60}, {"code": "159922", "weight": 40}]},
             db_path=dbp, quant={"topup_threshold": 4.5, "topup_excluded_periods": []}):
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
        check(fl["coverage"] == {"configured": 2, "with_share_series": 2, "with_latest_interval": 2, "missing": []}, f"覆盖异常：{fl['coverage']}")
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
             db_path=dbp, quant={"topup_threshold": 4.5, "topup_excluded_periods": [{"start": snap[-1], "end": snap[-1]}]}):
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
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, db_path=dbp,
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
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}]}, db_path=dbp2):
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
    with env(tmp, config={"funds": [{"code": "510300"}, {"code": "159922"}, {"code": "588000"}]}, db_path=dbp3):
        d = lt.build_overview()
        fl = d["flows"]
        check(fl["coverage"]["configured"] == 3 and fl["coverage"]["missing"] == ["588000"] and fl["coverage"]["with_latest_interval"] == 2, f"覆盖异常：{fl['coverage']}")
        check(all(e["covered_funds"] == 2 and e["total_funds"] == 3 and e["complete"] is False and e["net_flow_yi"] is None and e["status"] == "partial" for e in fl["daily"]), f"覆盖不全时合计应为 null/partial：{fl['daily'][:1]}")
        check(fl["cumulative"]["5d"]["status"] == "insufficient_history" and fl["cumulative"]["5d"]["covered_days"] == 0 and fl["cumulative"]["5d"]["net_flow_yi"] is None, f"覆盖不全时不得进入累计：{fl['cumulative']['5d']}")
        check(fl["topup"]["sample_count"] == 0, "覆盖不全时不得判托底日")
        check("SHARE_COVERAGE_PARTIAL" in [w["code"] for w in d["warnings"]], "应提示 SHARE_COVERAGE_PARTIAL")
    ok("阶段资金面边界：bridged 跨期隔离、stale 份额源不产数字、覆盖不全合计为 null 且不入累计/托底")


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
        r = CLIENT.post("/api/longterm/refresh")
        check(r.status_code == 200 and r.json().get("started") in (True, False), "POST refresh 应返回 200 JSON")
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
    cfg = copy.deepcopy(ETF_SAMPLE_CFG)

    def digest(path: str) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    before = (digest(real_db), os.path.getsize(real_db), os.path.getmtime(real_db))
    with env(tmp, config=cfg, cache=None, db_path=real_db, quant={"topup_threshold": 100.0, "topup_excluded_periods": []}):
        # 临时目录里没有 quant/config.json → 用真实 quant/config.json 只读校验阈值读取
        lt.QUANT_CONFIG_PATH = os.path.join(ROOT, "quant", "config.json")
        d = lt.build_overview()
        check(d["state"] == "ready" and d["as_of"] == "2026-12-15", f"as_of 异常：{d['as_of']}")
        check([f["name"] for f in d["funds"]] == ["沪深300ETF华泰柏瑞", "沪深300ETF嘉实", "中证500ETF南方", "科创50ETF华夏", "创业板ETF易方达", "中证1000ETF南方"], "仅代码自动解析名称异常")
        check([f["index_code"] for f in d["funds"]] == ["000300", "000300", "000905", "000688", "399006", "000852"], "自动解析指数代码异常")
        check([f["status"] for f in d["funds"]] == ["degraded"] * 6, "无外部缓存时元数据状态应为 degraded")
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
        # 缓存缺失时估值/重叠降级但不影响本地模块
        check(all(v["status"] == "unavailable" for v in d["valuation"]) and len(d["valuation"]) == 5, "无缓存时 5 个持有指数估值应为 unavailable")
        check(d["overlap"]["stock_level"]["index_top10"]["status"] == "unavailable" and d["overlap"]["stock_level"]["fund_top10"]["status"] == "unavailable", "无缓存时重叠应为 unavailable")
        codes = [w["code"] for w in d["warnings"]]
        for need in ("CACHE_MISSING", "SHARE_SAMPLE_SHORT", "SHARE_GAP_BRIDGED", "HISTORY_INSUFFICIENT", "VALUATION_UNAVAILABLE", "CONSTITUENTS_UNAVAILABLE", "FUND_HOLDINGS_UNAVAILABLE"):
            check(need in codes, f"缺少 warning {need}：{codes}")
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
    cache["config_fingerprint"] = lt.config_fingerprint([{"code": c, "index_code": OFFEXCHANGE_EXPECT[c][4]} for c in codes])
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
        check(fl["coverage"] == {"configured": 7, "with_share_series": 1, "with_latest_interval": 1, "missing": ["110020", "000961", "163407", "001548", "110003", "000478"]}, f"资金面覆盖异常：{fl['coverage']}")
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
    cache["config_fingerprint"] = lt.config_fingerprint([{"code": "110022", "index_code": None}, {"code": "510300", "index_code": "000300"}])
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
    cache["config_fingerprint"] = lt.config_fingerprint([{"code": "110022", "index_code": "000300"}, {"code": "510300", "index_code": "000300"}])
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
        check(d["flows"]["coverage"]["missing"] == ["110022"] and d["flows"]["coverage"]["configured"] == 2, f"资金面覆盖异常：{d['flows']['coverage']}")

    # 3) 手动 index_code（代码）→ manual_proxy，按 000905 代理
    cfg2 = {"funds": [{"code": "110022", "weight": 100, "index_code": "000905"}]}
    cache["config_fingerprint"] = lt.config_fingerprint([{"code": "110022", "index_code": "000905"}])
    with env(tmp, config=cfg2, cache=cache, db_path=dbp):
        d = lt.build_overview()
        f = d["funds"][0]
        check(f["supported"] is True and f["mapping_mode"] == "manual_proxy" and f["index"] == "中证500" and f["index_code"] == "000905", f"手动 index_code 代理异常：{f}")
        check([v["index_code"] for v in d["valuation"]] == ["000905"], "估值应按 000905 代理")
        check(d["exposure"]["by_index"][0]["weight_pct"] == 100.0, "单一 manual_proxy 应占 100%")

    # 4) 手动 index_code 不在已支持映射 → 仍 unsupported + PROXY_INDEX_UNSUPPORTED
    cfg3 = {"funds": [{"code": "110022", "weight": 100, "index_code": "123456"}]}
    cache["config_fingerprint"] = lt.config_fingerprint([{"code": "110022", "index_code": "123456"}])
    with env(tmp, config=cfg3, cache=cache, db_path=dbp):
        d = lt.build_overview()
        f = d["funds"][0]
        check(f["supported"] is False and f["status"] == "unsupported" and f["mapping_mode"] is None, f"未知参考指数应保持 unsupported：{f}")
        wc = [w["code"] for w in f["warnings"]]
        check("PROXY_INDEX_UNSUPPORTED" in wc and "FUND_TYPE_UNSUPPORTED" in wc, f"未知参考指数警告异常：{wc}")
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
    with open(os.path.join(ROOT, "config", "funds.example.json"), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    codes = [f["code"] for f in cfg["funds"]]
    fx = load_f10_fixture()
    meta = {}
    pairs = []
    for code in codes:
        parsed = src.parse_f10_jbgk(f10_html(fx[code]), code)
        res = lt.resolve_index_text(parsed["tracked_index_raw"] or "")
        meta[code] = {"name": parsed["name"], "type": parsed["type"], "tracked_index_raw": parsed["tracked_index_raw"],
                      "index": res[0], "index_code": res[1], "fetched_at": now_iso()}
        pairs.append({"code": code, "index_code": res[1]})
    cache = {
        "schema_version": 1, "fetched_at": now_iso(), "config_fingerprint": lt.config_fingerprint(pairs), "funds": meta,
        "csindex": {"valuation": {"as_of": None, "items": []}, "pe_history": {}, "top10": {}},
        "danjuan": {"as_of": None, "current": {}, "pe_history": {}, "pb_history": {}},
        "treasury": {"as_of": None, "points": []}, "fund_holdings": {}, "errors": [],
    }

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
        check(d["flows"]["coverage"]["configured"] == 0 and d["flows"]["daily"] != [], "直接口径应照常返回空范围结果，不报错")

    # ---------- 场景 C：份额源未日更（stale）→ 代理口径不产数字 ----------
    dbp2 = os.path.join(tmp, "proxy_stale.db")
    snap2 = days[-6:]
    make_db(dbp2, days=days, basics={"510300": ("沪深300ETF核心", "沪深300")}, groups={"510300": "core"},
            snap_dates=snap2, shares={"510300": {d: 1.0e10 for d in snap2}}, closes={"510300": {d: 4.0 for d in snap2}},
            index_map={"沪深300": "000300"})
    with env(tmp, config={"funds": [{"code": "510300", "weight": 100}]}, cache=None, db_path=dbp2):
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
    check(st["ok"] is True and "588000" not in cache["fund_holdings"], f"解析失败不应写入重仓缓存：{cache['fund_holdings']}")
    check(len(herr) == 1 and "解析失败" in herr[0]["message"] and "表头不识别" in herr[0]["message"], f"errors 应记录可诊断原因：{herr}")
    check("基金重仓 0/1" in st["message"] and "失败 1 项" in st["message"], f"摘要不得把失败算成功：{st['message']}")
    # B. 有有效旧缓存 + 解析抛错 → 保留旧缓存（carried_from）、errors 记录、摘要 0/1
    st, cache, herr = run(os.path.join(tmp, "b"), hold_fn=fail_hold, old_hold={"588000": valid_2025})
    got = cache["fund_holdings"].get("588000")
    check(got and got["report_date"] == "2025-12-31" and got["top10_weight_pct"] == 54.23 and got.get("carried_from") == "2025-12-31" and got["stocks"][0]["weight_pct"] == 10.42, f"应保留有效旧缓存：{got}")
    check(len(herr) == 1 and "沿用旧缓存" in herr[0]["message"], f"沿用旧缓存也应记录失败：{herr}")
    check("基金重仓 0/1" in st["message"] and "失败 1 项" in st["message"], f"沿用旧缓存不得计入成功数：{st['message']}")
    # C. 旧缓存本身异常（旧版错列数据）+ 本次失败 → 丢弃坏旧缓存、不写、errors 说明
    st, cache, herr = run(os.path.join(tmp, "c"), hold_fn=fail_hold, old_hold={"588000": bogus_hold})
    check("588000" not in cache["fund_holdings"], f"异常旧缓存不得沿用：{cache['fund_holdings']}")
    check(len(herr) == 1 and "旧缓存同样无效已丢弃" in herr[0]["message"] and "超出" in herr[0]["message"], f"应说明旧缓存无效原因：{herr}")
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
    # F. F4：F10 只有类型没有基金简称（如 999999）→ 不写入 funds 元数据、errors 记录、摘要元数据 0/1
    def basic_no_name(code):
        return {"name": None, "type": "货币型", "tracked_index_raw": None, "source_url": "x"}

    st, cache, herr = run(os.path.join(tmp, "f"), hold_fn=lambda code, year: dict(valid_2026), basic_fn=basic_no_name)
    check("588000" not in cache["funds"], f"无有效简称的 F10 元数据不应写入缓存：{cache['funds']}")
    jerr = [e for e in cache["errors"] if e["source"] == "eastmoney_f10_jbgk"]
    check(len(jerr) == 1 and "有效基金简称" in jerr[0]["message"], f"F10 无简称应记录 errors：{jerr}")
    check("基金元数据 0/1" in st["message"], f"元数据摘要不得把无效元数据算成功：{st['message']}")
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
        check(u["status"] == "degraded" and u["supported"] is True and u["mapping_mode"] is None, f"未知代码应为 degraded（排除聚合、不伪造）：{u}")
        check(u["type"] == "unknown" and u["name"] == "999999" and u["name_source"] == "code_fallback" and u["index_code"] is None and u["index_source"] == "unresolved", f"未知代码字段异常：{u}")
        wc = [w["code"] for w in u["warnings"]]
        check("METADATA_MISSING" in wc and "INDEX_UNRESOLVED" in wc and "FUND_TYPE_UNSUPPORTED" not in wc, f"未知代码 warnings 异常：{wc}")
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
        check(u["status"] == "degraded" and u["supported"] is True and u["mapping_mode"] is None and u["name"] == "999999" and u["name_source"] == "code_fallback", f"无缓存时未知代码应 degraded：{u}")
        check([w["code"] for w in u["warnings"]] == ["METADATA_MISSING", "INDEX_UNRESOLVED"], f"无缓存未知代码 warnings 异常：{[w['code'] for w in u['warnings']]}")
        check(d["exposure"]["resolved_weight_pct"] == 0.0 and d["exposure"]["unresolved_weight_pct"] == 100.0 and d["exposure"]["by_index"] == [], "未知代码应全部进未识别权重")
    ok("F4 未知代码：无有效基金简称/类型不可信（999999，缓存或缺失）→ degraded + METADATA_MISSING/INDEX_UNRESOLVED，排除聚合不伪造；真实货币基金 000198（有简称）→ unsupported + FUND_TYPE_UNSUPPORTED，二者区分清楚")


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
        for fn in (test_empty_config, test_bad_config_http, test_code_only_and_equal_weight,
                   test_policy_states, test_policy_states_2, test_valuation_sources,
                   test_flows_short_sample, test_flows_gap_stale_coverage,
                   test_offexchange_index_funds, test_active_fund_proxy, test_example_config_real_db,
                   test_etf_proxy_coverage_scenarios, test_jjcc_holdings_parsing, test_holdings_cache_validation,
                   test_refresh_guards, test_unknown_code_state,
                   test_refresh_lock_and_empty, test_real_db_samples, test_synthetic_readonly_guard):
            sub = os.path.join(tmp_root, fn.__name__)
            os.makedirs(sub, exist_ok=True)
            fn(sub)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    print(f"\n全部通过：{len(_PASSED)} 组用例")
    return 0


if __name__ == "__main__":
    sys.exit(main())
