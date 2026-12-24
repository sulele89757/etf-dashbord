"""看板后端：只读 SQLite 的查询层 + 静态页面托管。

设计取舍：
- 全部请求走本地库，外部数据抓取由 ingest/build_db.py 离线完成，页面请求不打外网；
- 进程内 TTL 缓存（默认 20 秒），多人刷新不会反复扫库；
- 不写业务算法，异动打分统一调用 quant/anomaly.py，阈值从 quant/config.json 读。
"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date, datetime
from statistics import median

from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from quant import anomaly  # noqa: E402
from ingest import indices as indices_mod  # noqa: E402
from ingest import watchlist as watchlist_mod  # noqa: E402
from ingest.source_tencent import fetch_snapshot  # noqa: E402
from server.db import DB_PATH, connect  # noqa: E402
# 长期持有参考台：独立路由模块（只读本地库与 data/ 下外部缓存），仅注册路由，不改既有 /api/* 语义
from server import longterm as longterm_mod  # noqa: E402
from server import history as history_mod  # noqa: E402

WEB_DIR = os.path.join(ROOT, "web")
# 写入实际文件改动的版本；无哈希构建链，但每个资源 URL 与响应摘要绑定，发布后换版本即可换键。
ASSET_REVISION = "v0.4.0"
BACKTEST_PATH = os.path.join(ROOT, "quant", "backtest_result.json")
TTL_SECONDS = 20
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(_app):
    """每次进程启动隔离上次历史；初始化和关停均不补抓外部数据。"""
    _app.state.history_generation = history_mod.begin_session()
    yield


app = FastAPI(title="国家队 ETF 资金监测看板", docs_url=None, redoc_url=None, lifespan=lifespan)
# 全局写闸门（REVIEW_FIX2_SPEC §7 + captain t3 裁定）：只放行只读方法与已授权的写请求，未知写路由同样先验权限
app.add_middleware(longterm_mod.WriteGateMiddleware)
# 注册长期持有参考台路由（/api/longterm*）；既有路由、缓存与自选逻辑保持不变
app.include_router(longterm_mod.router)
app.add_exception_handler(longterm_mod.ConfigHTTPError, longterm_mod._config_http_error_handler)


@app.exception_handler(HTTPException)
@app.exception_handler(RequestValidationError)
async def history_read_error(request: Request, exc: Exception):
    """历史读取即使失败也禁止复用响应，避免运行代次变化后留下不可用 ID。"""
    if request.url.path.startswith(("/api/history/market/", "/api/longterm/history/")):
        if isinstance(exc, HTTPException):
            response = await http_exception_handler(request, exc)
        else:
            response = await request_validation_exception_handler(request, exc)
        response.headers["Cache-Control"] = "no-store"
        return response
    if isinstance(exc, HTTPException):
        return await http_exception_handler(request, exc)
    return await request_validation_exception_handler(request, exc)


_cache: dict[str, tuple[float, object]] = {}
_cache_lock = threading.Lock()
_local = threading.local()


def db() -> sqlite3.Connection:
    """每个线程各自持有一个只读连接；库文件被重建（mtime 变化）后自动重连。

    为什么不能共用一条全局连接：FastAPI 的同步路由跑在线程池里，页面一次加载会并发
    打 8 个接口。原先所有线程共用一条连接，采集刚发布完新库时多个线程同时触发重连，
    一个线程把另一个线程正在用的连接 close 掉了，请求偶发 500
    （TypeError: 'NoneType' object is not subscriptable）。改成线程本地连接后互不干扰。
    """
    try:
        mtime = os.path.getmtime(DB_PATH)
    except OSError:
        mtime = None
    conn = getattr(_local, "conn", None)
    if conn is None or getattr(_local, "mtime", None) != mtime:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        # 采集脚本原子替换库文件的瞬间，旧连接可能拿到已被替换的 inode，重试一次即可
        try:
            conn = connect(readonly=True)
        except sqlite3.Error:
            time.sleep(0.05)
            conn = connect(readonly=True)
        _local.conn = conn
        _local.mtime = mtime
        with _cache_lock:
            _cache.clear()
    return conn


def index_codes(index_name: str) -> tuple[list[str], str]:
    """取某个指数用于聚合的标的列表与口径标记。

    优先用核心池标的；若该指数下所有标的都在观察池（如中证A500 的 3 只），
    则退回用观察池标的并在 `scope` 里标明，避免整张卡片消失——但这类指数
    的倍数噪声偏大，前端需要如实标注口径。
    """
    core = [r["ts_code"] for r in etf_rows("core") if r["index_name"] == index_name]
    if core:
        return core, "core"
    watch = [r["ts_code"] for r in etf_rows() if r["index_name"] == index_name]
    return watch, ("watch_only" if watch else "empty")


def cached(key: str, builder):
    """极简 TTL 缓存：同一 key 在 TTL 内直接复用。"""
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < TTL_SECONDS:
            return hit[1]
    value = builder()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def to_yi(value: float) -> float:
    """元 → 亿元，保留 2 位。"""
    return round(value / 1e8, 2)


def market_state_now() -> str:
    """按本地时钟推导市场状态（不查交易日历，节假日会被判成 open，已在 README 说明）。"""
    now = datetime.now()
    minute = now.hour * 60 + now.minute
    if now.weekday() >= 5:
        return "closed"
    if minute < 9 * 60 + 30:
        return "pre"
    if 11 * 60 + 30 < minute < 13 * 60:
        return "lunch"
    if 9 * 60 + 30 <= minute <= 15 * 60:
        return "open"
    return "closed"


def mode_label_now(day: str | None = None) -> str:
    """页面徽标的统一文案（与数据模式 meta.mode 的 live 无关）。

    - 收盘后，或手里还是上一交易日的数据：收盘复盘
    - 盘中：盘中快照；午休：午间休市；开盘前：盘前
    前端只用这一个字段做徽标，不再自己拼 LIVE/收盘复盘，避免首屏闪一下再变。
    """
    today = datetime.now().strftime("%Y-%m-%d")
    state = market_state_now()
    if state == "closed" or (day and day < today):
        return "收盘复盘"
    if state == "open":
        return "盘中快照"
    if state == "lunch":
        return "午间休市"
    return "盘前"


def state_clock() -> str:
    """亮灯滞回用的「当前时刻」：盘中用真实时钟，非交易时段给一个远超保持期的值。

    否则数据陈旧时 `alert_state` 会一直为真（灯不熄）。
    """
    return datetime.now().strftime("%H:%M") if market_state_now() in ("open", "lunch") else "23:59"


def bucket_minute_counts(day: str, code: str) -> dict[str, int]:
    """统计每个 5 分钟桶实际落了多少个 1 分钟点。

    盘中最后一个桶往往只走了 1–4 分钟，把它当完整桶打分会让倍数与 z 系统性偏低
    （正是原文抱怨的「慢半拍」），所以不满 5 个点的桶要排除在打分与报警之外。
    """
    rows = db().execute(
        "SELECT time FROM etf_minute1 WHERE trade_date = ? AND ts_code = ? ORDER BY time",
        (day, code),
    ).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        bucket = anomaly.bucket_end(row["time"])
        counts[bucket] = counts.get(bucket, 0) + 1
    return counts


def meta_value(key: str, default: str = "") -> str:
    """读取 meta 表的单个键值；缺键返回 default（只读；调用方负责解析 JSON/数值）。"""
    row = db().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def latest_trade_date() -> str:
    """当日分钟数据的最新交易日。"""
    row = db().execute("SELECT MAX(trade_date) AS d FROM etf_minute1").fetchone()
    return row["d"] if row and row["d"] else meta_value("trade_date", "")


def last_minute_of(day: str) -> str | None:
    """给定交易日分钟数据的最后一个时间点（供徽标统一显示「数据截至」）。"""
    if not day:
        return None
    row = db().execute(
        "SELECT MAX(time) AS t FROM etf_minute1 WHERE trade_date = ?", (day,)
    ).fetchone()
    return row["t"] if row and row["t"] else None


def trade_dates(limit: int) -> list[str]:
    """截止最新交易日的最近 N 个交易日（升序）。"""
    rows = db().execute(
        "SELECT DISTINCT trade_date FROM etf_minute5 ORDER BY trade_date DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return sorted(r["trade_date"] for r in rows)


def etf_rows(group: str | None = None) -> list[sqlite3.Row]:
    """ETF 基础信息；group 为 core 时只取核心池。"""
    if group:
        return db().execute(
            "SELECT * FROM etf_basic WHERE grp = ? ORDER BY index_name, ts_code", (group,)
        ).fetchall()
    return db().execute("SELECT * FROM etf_basic ORDER BY index_name, ts_code").fetchall()


def minute_series(day: str, codes: list[str]) -> dict[str, dict[str, float]]:
    """按 (时间 → 代码 → 成交额) 组织当日 1 分钟数据。"""
    if not codes:
        return {}
    marks = ",".join("?" * len(codes))
    rows = db().execute(
        f"SELECT time, ts_code, amount FROM etf_minute1 "
        f"WHERE trade_date = ? AND ts_code IN ({marks}) ORDER BY time",
        (day, *codes),
    ).fetchall()
    out: dict[str, dict[str, float]] = {}
    for row in rows:
        out.setdefault(row["time"], {})[row["ts_code"]] = row["amount"]
    return out


def bucket_totals(day_codes_amounts: dict[str, dict[str, float]]) -> dict[str, float]:
    """把「时间 → 代码 → 额」按 5 分钟桶聚合成「桶末 → 额」。"""
    buckets: dict[str, float] = {}
    for time, per_code in day_codes_amounts.items():
        key = anomaly.bucket_end(time)
        buckets[key] = buckets.get(key, 0.0) + sum(per_code.values())
    return buckets


def history_buckets(days: list[str], codes: list[str]) -> dict[str, dict[str, float]]:
    """多日 5 分钟桶：{交易日: {桶末: 该组合计成交额}}。"""
    if not days or not codes:
        return {}
    marks_d = ",".join("?" * len(days))
    marks_c = ",".join("?" * len(codes))
    rows = db().execute(
        f"SELECT trade_date, time, SUM(amount) AS amount FROM etf_minute5 "
        f"WHERE trade_date IN ({marks_d}) AND ts_code IN ({marks_c}) "
        f"GROUP BY trade_date, time",
        (*days, *codes),
    ).fetchall()
    out: dict[str, dict[str, float]] = {}
    for row in rows:
        out.setdefault(row["trade_date"], {})[row["time"]] = row["amount"]
    return out


def index_close_minutes(day: str, code: str) -> dict[str, float]:
    """某日某指数的分钟收盘点位。"""
    rows = db().execute(
        "SELECT time, close FROM index_minute1 WHERE trade_date = ? AND index_code = ? "
        "ORDER BY time",
        (day, code),
    ).fetchall()
    return {r["time"]: r["close"] for r in rows}


def share_series(code: str, days: int = 60) -> list[sqlite3.Row]:
    """某只 ETF 的份额快照序列（升序）。"""
    return db().execute(
        "SELECT trade_date, share_fen FROM etf_share WHERE ts_code = ? "
        "ORDER BY trade_date DESC LIMIT ?",
        (code, days),
    ).fetchall()[::-1]


def share_trust(days: list[str]) -> dict:
    """份额可信度自检（原文的 70% 规则）。

    沪市某日份额与前一快照完全相同的比例 ≥ 70% → 该日沪市份额视为「源未日更」，
    不给数字，避免把行情商字段滞后讲成「今天没有申赎」。
    """
    if len(days) < 2:
        return {"ok": False, "reason": "份额快照不足 2 天，基准待建立"}
    today, prev = days[-1], days[-2]
    marks = ",".join("?" * len(days))
    rows = db().execute(
        f"SELECT s.ts_code AS ts_code, s.trade_date AS trade_date, s.share_fen AS share_fen "
        f"FROM etf_share s JOIN etf_basic b ON b.ts_code = s.ts_code "
        f"WHERE s.trade_date IN ({marks})",
        tuple(days),
    ).fetchall()
    table: dict[str, dict[str, float]] = {}
    for row in rows:
        table.setdefault(row["ts_code"], {})[row["trade_date"]] = row["share_fen"]
    same_sh = total_sh = same_sz = total_sz = 0
    for code, series in table.items():
        if today not in series or prev not in series:
            continue
        unchanged = abs(series[today] - series[prev]) < 1e3  # 差异 < 1000 份视为未变
        if code.startswith("5"):
            total_sh += 1
            same_sh += int(unchanged)
        else:
            total_sz += 1
            same_sz += int(unchanged)
    flags = {}
    for market, same, total in (("sh", same_sh, total_sh), ("sz", same_sz, total_sz)):
        if total == 0:
            flags[market] = "unknown"
        elif same / total >= 0.7:
            flags[market] = "stale"
        else:
            flags[market] = "ok"
    # 份额快照相对最新交易日的滞后（按交易日计），前端据此提示「非当日快照」
    lag = 0
    try:
        # 注意：不能用 etf_daily 算——日线源要收盘后才更新，当日往往还没入库；
        # 用 5 分钟表算交易日历才与 trade_date 一致
        row = db().execute(
            "SELECT COUNT(DISTINCT trade_date) AS n FROM etf_minute5 "
            "WHERE trade_date > ? AND trade_date <= ?", (today, latest_trade_date()),
        ).fetchone()
        lag = int(row["n"]) if row and row["n"] else 0
    except sqlite3.Error:
        lag = 0
    return {"ok": True, "today": today, "prev": prev, "markets": flags, "lag_days": lag}


@app.get("/api/meta")
def api_meta():
    """页面基础信息：模式、交易日、指数目录、规则阈值、免责声明。"""
    def build():
        """组装 /api/meta 响应体：指数目录按 etf_basic 实际分组计数，基准/映射取 meta 元数据，阈值取 quant 配置。"""
        base = etf_rows()
        indices: dict[str, int] = {}
        for row in base:
            indices[row["index_name"]] = indices.get(row["index_name"], 0) + 1
        cfg = anomaly.load_config()
        market_state = market_state_now()
        trade_day = latest_trade_date()
        return {
            "mode": "live",
            # 徽标文案：由服务端统一给出，前端首屏就能用，不依赖 /api/review 先返回
            "mode_label": mode_label_now(trade_day),
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "trade_date": trade_day,
            "market_state": market_state,
            "core_etf_count": sum(1 for r in base if r["grp"] == "core"),
            "index_map": json.loads(meta_value("index_map", "{}")),
            "data_version": (datetime.fromtimestamp(os.path.getmtime(DB_PATH)).isoformat(
                timespec="seconds") if os.path.exists(DB_PATH) else None),
            # 数据时点：分钟数据的最后一分钟。徽标统一用它，避免与卡片「最近完整桶」打架
            "last_data_time": last_minute_of(trade_day),
            "threshold_mode": cfg.get("threshold_mode", "and"),
            "indices": [
                {"index_name": name, "etf_count": count}
                for name, count in sorted(indices.items(), key=lambda kv: -kv[1])
            ],
            "benchmark": {"index_code": meta_value("benchmark_code", "000001"),
                          "index_name": meta_value("benchmark_name", "上证综指")},
            "rules": {
                "z_threshold": cfg.get("z_threshold"),
                "multiple_threshold": cfg.get("multiple_threshold"),
                "hold_minutes": cfg.get("hold_minutes"),
                "mask_windows": cfg.get("mask_windows"),
                "topup_threshold": cfg.get("topup_threshold"),
            },
            "sources": meta_value("sources"),
            "disclaimer": meta_value("disclaimer"),
            "explanations": {
                "overview": "柱子是核心池该分钟成交额合计，折线是上证综指同刻点位；"
                            "三条累计曲线把今天放到「上一交易日」和「过去 20 日同时点」两个坐标里看。",
                "cards": "倍数 = 该 5 分钟桶成交额 ÷ 过去 20 个交易日同一桶的中位数；"
                         "z 是取对数后的标准差偏离。亮灯需同时过倍数与 z 门槛，且开盘桶与收盘桶不亮。",
                "topup": "净申赎 = 份额变化 × 收盘价，T+1 才有；超过 100 亿标记为托底日样本。"
                         "统计口径为核心池 20 只；沪市份额源未按日更新时不给数字。",
                "daily": "把时间拉长到 2023-10。柱是核心池成交额，折线是上证综指；"
                         "净流入只在有份额快照的交易日给出（当前约两周）。",
                "categories": "按跟踪指数拆开，看当日钱落在哪一层，避免总量掩盖结构。",
            },
        }
    value = cached("meta", build)
    if not isinstance(value.get("generated_at"), str) or not value.get("trade_date"):
        raise ValueError("基础信息缺少生成时间或交易日")
    return value


def _market_context() -> dict:
    """记录取快照所用的名单与口径，不改变任何接口数值或时间。"""
    meta = api_meta()
    return {"watchlist": [dict(row) for row in etf_rows()], "rules": meta.get("rules", {}),
            "benchmark": meta.get("benchmark", {})}


def _record_market(payload: dict, *, source: str = "overview", refresh: dict | None = None) -> None:
    """捕获完整快照失败时只记日志，不改变成功响应的状态码。"""
    try:
        history_mod.record("market", payload, context=_market_context(), source=source, refresh=refresh)
    except Exception:
        logger.error("市场快照未保存，当前读取仍可用", exc_info=True)


def _market_bundle(overview: dict | None = None, *, record: bool = False) -> dict:
    """独立读取一组同口径接口，不读取客户端传来的历史数据，也不在内部重试。

    旧浏览器请求 /api/overview 仍可留下完整原档，但不在补充明细请求里递归捕获。
    """
    overview = overview if overview is not None else api_overview()
    complete = bool(overview.get("times"))
    parts = {"overview": overview}
    if complete:
        try:
            for key, builder in (("meta", api_meta), ("compare", api_session_compare), ("indices", api_indices),
                                 ("topup", api_topup), ("daily", api_daily), ("categories", api_categories),
                                 ("review", api_review)):
                args = (overview["trade_date"],) if key in ("review", "indices") else ()
                parts[key] = builder(*args)
            parts["series"] = {}
            rows = parts["indices"].get("cards")
            if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) and isinstance(r.get("index_code"), str) and r["index_code"] for r in rows):
                raise ValueError("指数明细缺少代码")
            if not isinstance(parts.get("series"), dict):
                raise ValueError("分钟明细缺失")
            for row in rows:
                code = row.get("index_code")
                if isinstance(code, str) and code and code not in parts["series"]:
                    parts["series"][code] = api_series(code, overview["trade_date"])
            if not all(row["index_code"] in parts["series"] for row in rows):
                raise ValueError("分钟明细缺失")
            parts["meta"] = {**parts["meta"], "series_index_code": next((row["index_code"] for row in rows
                                                                       if row.get("alert_today")), rows[0]["index_code"])}
            if record:
                bundle = {"snapshot_ready": True, "trade_date": overview.get("trade_date"), **parts}
                _record_market(bundle)
            return parts
        except Exception:
            complete = False
            logger.exception("市场快照未保存：部分接口未成功")
    return {"snapshot_ready": complete, "trade_date": overview.get("trade_date"), **parts}


@app.get("/api/history/market")
def api_history_market(response: Response):
    """历史列表与最近一次保存口径；读取历史本身不追加快照。"""
    try:
        result = history_mod.list_snapshots("market")
    except history_mod.HistoryError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    response.headers["Cache-Control"] = "no-store"
    return result


@app.get("/api/history/market/days/{day}")
def api_history_market_day(day: str, response: Response):
    """只读对照：同运行、同日保存的原始结果；不重算结论，也不补造业务日。"""
    if len(day) != 10:
        raise HTTPException(status_code=404, detail="该业务日本次运行没有可回看记录")
    try:
        date.fromisoformat(day)
        group = next((g for g in history_mod.list_snapshots("market")["days"] if g["day"] == day), None)
        if group is None:
            raise HTTPException(status_code=404, detail="该业务日本次运行没有可回看记录")
        items = [{**history_mod.load_snapshot("market", ref["id"])["snapshot"],
                  "is_review": ref["id"] in group["review_ids"]}
                 for ref in group["snapshots"]]
    except history_mod.HistoryError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError:
        raise HTTPException(status_code=404, detail="该业务日本次运行没有可回看记录")
    response.headers["Cache-Control"] = "no-store"
    return {"day": day, "snapshots": items}


@app.get("/api/history/market/{snapshot_id}")
def api_history_market_get(snapshot_id: str, response: Response):
    """返回原快照，不替换为当前数据库、名单或复盘。"""
    try:
        result = history_mod.load_snapshot("market", snapshot_id)
    except history_mod.HistoryError as exc:
        raise HTTPException(status_code=404 if "不存在" in str(exc) else 503, detail=str(exc))
    response.headers["Cache-Control"] = "no-store"
    return result


@app.get("/api/overview")
def api_overview(date: str | None = None):
    """盘中总览：分钟成交额合计 + 上证综指分时 + 三条累计曲线。"""
    day = date or latest_trade_date()

    def build():
        """组装 /api/overview 响应体：核心池分钟成交额合计、基准指数分时、当日/上一交易日/20 日累计及量价摘要。"""
        core = [r["ts_code"] for r in etf_rows("core")]
        per_minute = minute_series(day, core)
        times = sorted(per_minute)
        if not times:
            return {"trade_date": day, "times": [], "minute_amount": [], "index_close": [],
                    "cumulative": {"today": [], "prev_day": [], "avg20": []},
                    "summary": {}, "message": "该交易日无分钟数据"}
        minute_amount = [sum(per_minute[t].values()) for t in times]
        bench = meta_value("benchmark_code", "000001")
        closes = index_close_minutes(day, bench)
        index_close = [closes.get(t) for t in times]

        cumulative_today: list[float] = []
        run = 0.0
        for value in minute_amount:
            run += value
            cumulative_today.append(run)

        # 基线：过去 20 个交易日（不含当日）的 5 分钟桶 → 同刻累计均值
        history_days = [d for d in trade_dates(21) if d < day][-20:]
        hist = history_buckets(history_days, core)
        bucket_avg: dict[str, float] = {}
        if hist:
            keys = sorted({t for buckets in hist.values() for t in buckets})
            for key in keys:
                values = [b[key] for b in hist.values() if key in b]
                if values:
                    bucket_avg[key] = sum(values) / len(values)

        prev_rows = db().execute(
            "SELECT time, SUM(amount) AS amount FROM etf_minute5 WHERE trade_date = ? "
            "AND ts_code IN (" + ",".join("?" * len(core)) + ") GROUP BY time ORDER BY time",
            (history_days[-1] if history_days else day, *core),
        ).fetchall()
        prev_bucket = {r["time"]: r["amount"] for r in prev_rows}

        def cumulative_curve(buckets: dict[str, float], minute_times: list[str]) -> list[float]:
            """按分钟推进的历史累计曲线（同刻对齐的关键实现）。

            分钟 t 落在某个 5 分钟桶中间时只能计入该桶的一部分：若把整只桶都算进去，
            09:31 就会包含开盘 5 分钟的全部成交，首分钟比值必然失真（实测 0.357）。
            已走完的桶全额累加，当前桶按「已过去分钟数 ÷ 5」折算。
            """
            ordered = sorted(buckets)
            out: list[float] = []
            acc = 0.0
            cursor = 0
            for time in minute_times:
                bucket = anomaly.bucket_end(time)
                while cursor < len(ordered) and ordered[cursor] < bucket:
                    acc += buckets[ordered[cursor]]
                    cursor += 1
                end_minute = anomaly.hhmm_to_min(bucket)
                elapsed = anomaly.hhmm_to_min(time) - (end_minute - 5)
                part = min(max(elapsed / 5.0, 0.0), 1.0)
                out.append(acc + buckets.get(bucket, 0.0) * part)
            return out

        avg20_curve = cumulative_curve(bucket_avg, times)
        prev_curve = cumulative_curve(prev_bucket, times)

        today_total = cumulative_today[-1] if cumulative_today else 0.0
        avg20_total = avg20_curve[-1] if avg20_curve else 0.0
        return {
            "trade_date": day,
            "times": times,
            "minute_amount": [to_yi(v) for v in minute_amount],
            "index_close": index_close,
            "cumulative": {
                "today": [to_yi(v) for v in cumulative_today],
                "prev_day": [to_yi(v) for v in prev_curve],
                "avg20": [to_yi(v) for v in avg20_curve],
            },
            "summary": {
                "today_total": to_yi(today_total),
                "prev_day_total": to_yi(prev_curve[-1] if prev_curve else 0.0),
                "avg20_total": to_yi(avg20_total),
                "ratio_vs_avg20": round(today_total / avg20_total, 2) if avg20_total else None,
                "baseline_days": len(history_days),
            },
        }
    value = cached(f"overview:{day}", build)
    if not isinstance(value.get("times"), list):
        raise ValueError("总览缺少分钟序列")
    if date is None and value.get("times"):
        try:
            _market_bundle(value, record=True)
        except Exception:
            logger.exception("行情快照捕获失败，当前读数仍可用")
    return value


@app.get("/api/session-compare")
def api_session_compare():
    """15 分钟分桶对照：放量日 vs 常态日的平均成交额与指数涨跌。"""
    def build():
        """组装 /api/session-compare 响应体：按全天成交额排序取常态 5 日与放量 5 日，再逐桶计算均值与指数涨跌。"""
        core = [r["ts_code"] for r in etf_rows("core")]
        days = trade_dates(20)
        hist = history_buckets(days, core)
        if not hist:
            return {"buckets": [], "surge": {"dates": [], "avg_amount": [], "avg_index_pct": []},
                    "normal": {"dates": [], "avg_amount": [], "avg_index_pct": []},
                    "message": "无 5 分钟历史数据"}
        day_total = {d: sum(b.values()) for d, b in hist.items()}
        ordered = sorted(day_total.items(), key=lambda kv: kv[1])
        normal_dates = [d for d, _ in ordered[:5]]
        surge_dates = [d for d, _ in ordered[-5:]]
        buckets = sorted({t for b in hist.values() for t in b})
        bench = meta_value("benchmark_code", "000001")

        def profile(dates: list[str]) -> dict:
            """给定日期列表，逐 5 分钟桶计算平均成交额与基准指数同时点平均涨跌幅；返回 {buckets, avg_amount, avg_index_pct}。"""
            amounts: list[float] = []
            pcts: list[float] = []
            for bucket in buckets:
                values = [hist[d].get(bucket) for d in dates if bucket in hist.get(d, {})]
                amounts.append(sum(values) / len(values) if values else 0.0)
                rows = db().execute(
                    "SELECT trade_date, close FROM index_minute5 WHERE index_code = ? "
                    "AND time = ? AND trade_date IN (" + ",".join("?" * len(dates)) + ")",
                    (bench, bucket, *dates),
                ).fetchall()
                moves = []
                for row in rows:
                    prev = db().execute(
                        "SELECT time, close FROM index_minute5 WHERE index_code = ? "
                        "AND trade_date = ? AND time < ? ORDER BY time DESC LIMIT 1",
                        (bench, row["trade_date"], bucket),
                    ).fetchone()
                    # 必须确认前一桶正好 5 分钟前：跨午休时上一行是 11:30，算出来会是
                    # 「11:30→13:05」的 95 分钟涨跌，不是 5 分钟涨跌
                    if (prev and prev["close"]
                            and anomaly.hhmm_to_min(bucket) - anomaly.hhmm_to_min(prev["time"]) == 5):
                        moves.append((row["close"] / prev["close"] - 1) * 100)
                pcts.append(round(sum(moves) / len(moves), 3) if moves else 0.0)
            return {
                "dates": dates,
                "avg_amount": [to_yi(v) for v in amounts],
                "avg_index_pct": pcts,
            }

        return {
            "buckets": buckets,
            "surge": profile(surge_dates),
            "normal": profile(normal_dates),
        }
    return cached("session-compare", build)


@app.get("/api/indices")
def api_indices(date: str | None = None):
    """11 张分指数卡片的实时状态。"""
    day = date or latest_trade_date()

    def build():
        """组装 /api/indices 响应体：按指数汇总核心池/观察池 ETF，逐张卡片计算当日最新桶倍数、z、历史峰值与净申赎。"""
        cfg = anomaly.load_config()
        base = etf_rows()
        by_index: dict[str, list[str]] = {}
        watch_by_index: dict[str, int] = {}
        for row in base:
            # 卡片按「核心池优先」聚合：与总览的「核心池合计」、托底信号的「20 只」同口径。
            # 仅当该指数下没有任何核心池标的时才退回观察池，并标记 scope=watch_only。
            if row["grp"] != "core":
                watch_by_index[row["index_name"]] = watch_by_index.get(row["index_name"], 0) + 1
        history_days = [d for d in trade_dates(21) if d < day][-20:]
        cards = []
        for index_name in sorted({r["index_name"] for r in base}):
            codes, scope = index_codes(index_name)
            if not codes:
                continue
            per_minute = minute_series(day, codes)
            if not per_minute:
                continue
            # 关键口径：基线按 5 分钟桶估计，当日也必须先聚合成 5 分钟桶再打分。
            # 拿 1 分钟额直接比 5 分钟桶会系统性低估约 5 倍。
            buckets_today = bucket_totals(per_minute)
            counts = bucket_minute_counts(day, codes[0])
            # 排除仍在形成的桶（分钟点不足 5 个），否则盘中读数与报警都会慢半拍
            complete = {b: a for b, a in buckets_today.items() if counts.get(b, 5) >= 5}
            usable = complete or buckets_today
            hist = history_buckets(history_days, codes)
            baseline = anomaly.build_baseline(hist)
            scored = [
                anomaly.score(amount, baseline.get(bucket), bucket, cfg)
                for bucket, amount in sorted(usable.items())
            ]
            state = anomaly.series_state(scored, cfg, state_clock())
            # 收盘后最后一个桶常是竞价零头，取最后一个有成交的桶代表当前状态
            valid = [s for s in scored if s["amount"] > 0] or scored
            last = valid[-1]
            # 主动净买入与当日成交额各算一次：避免同一张卡片重复扫库、重复求和
            net_buy = active_net_buy(codes)
            day_amount_yi = to_yi(sum(buckets_today.values()))
            net_buy_ratio = (round(net_buy / day_amount_yi, 4)
                             if net_buy is not None and day_amount_yi > 0 else None)
            net_flow, net_flow_status = index_net_flow_detail(codes)
            cards.append({
                "index_code": index_code_of(index_name),
                "index_name": index_name,
                "scope": scope,
                "etf_count": len(codes),
                "core_etf_count": len(codes) if scope == "core" else 0,
                "watch_count": watch_by_index.get(index_name, 0),
                "net_buy": net_buy,
                "net_buy_ratio": net_buy_ratio,
                "bucket_amount": to_yi(last["amount"]),
                "latest_time": last["time"],
                "multiple": last["multiple"],
                "z": last["z"],
                "pct": last["pct"],
                "alert_state": state["alert_state"],
                "alert_today": state["alert_today"],
                "last_alert_time": state["last_alert_time"],
                "alert_count": state["alert_count"],
                "max_multiple": state["max_multiple"],
                "max_z": state["max_z"],
                "latest_net_flow": net_flow,
                "net_flow_status": net_flow_status,
            })
        return {"trade_date": day, "cards": cards, "indices": cards}
    return cached(f"indices:{day}", build)


def index_code_of(index_name: str) -> str:
    """指数名称 → 指数代码：统一引用 canonical 指数注册表（ingest/indices.py）。

    规范名/常见别名直接取 canonical 映射；仅对 canonical 未登记的旧库/自定义名称回退读取
    `meta.index_map` 兼容历史数据库，仍未命中则原样返回名称（与既有回退语义一致）。
    """
    code = indices_mod.index_code_of_name(index_name)
    if code != index_name or index_name in indices_mod.INDEX_REGISTRY or index_name in indices_mod.NAME_TO_CODE:
        return code
    try:
        mapping = json.loads(meta_value("index_map", "{}"))
    except (TypeError, ValueError):
        mapping = {}
    if isinstance(mapping, dict) and isinstance(mapping.get(index_name), str):
        return mapping[index_name]
    return index_name


def active_net_buy(codes: list[str]) -> float | None:
    """主动净买入（亿元）= (外盘 − 内盘) ÷ (外盘 + 内盘) × 成交额，按指数内标的合计。

    这是逐笔成交方向的推算，不是资金净流入、也不是基金申赎；
    只用来与放量配合判断方向（放量 + 净买入同向才更像护盘）。
    """
    if not codes:
        return None
    row = db().execute("SELECT MAX(trade_date) AS d FROM etf_snapshot").fetchone()
    latest = row["d"] if row is not None else None
    if not latest:
        return None
    rows = db().execute(
        f"SELECT outer_hand, inner_hand, amount_yuan FROM etf_snapshot "
        f"WHERE trade_date = ? AND ts_code IN ({','.join('?' * len(codes))})",
        (latest, *codes),
    ).fetchall()
    outer = sum(r["outer_hand"] for r in rows)
    inner = sum(r["inner_hand"] for r in rows)
    amount = sum(r["amount_yuan"] for r in rows)
    if outer + inner <= 0:
        return None
    return to_yi((outer - inner) / (outer + inner) * amount)


def index_net_flow_detail(codes: list[str]) -> tuple[float | None, str]:
    """按份额快照估算该指数最近一次净申赎（亿元），并给出状态。

    状态：ok / stale（份额源未日更）/ insufficient（有标的还没有两日快照，例如新加入的 ETF）/
    none（完全没有份额数据）。只要该指数下任一标的数据不全就返回 None + insufficient，
    避免用一个「少算几只」的合计冒充完整净申赎。
    """
    dates = db().execute(
        "SELECT DISTINCT trade_date FROM etf_share ORDER BY trade_date DESC LIMIT 2"
    ).fetchall()
    if len(dates) < 2:
        return None, "none"
    today, prev = dates[0]["trade_date"], dates[1]["trade_date"]
    flags = share_trust([prev, today])["markets"]
    markets = {"sh" if code.startswith("5") else "sz" for code in codes}
    if any(flags.get(market) == "stale" for market in markets):
        return None, "stale"
    marks = ",".join("?" * len(codes))
    rows = db().execute(
        f"SELECT ts_code, trade_date, share_fen FROM etf_share "
        f"WHERE trade_date IN (?, ?) AND ts_code IN ({marks})",
        (today, prev, *codes),
    ).fetchall()
    series: dict[str, dict[str, float]] = {}
    for row in rows:
        series.setdefault(row["ts_code"], {})[row["trade_date"]] = row["share_fen"]
    missing = [c for c in codes if today not in series.get(c, {}) or prev not in series.get(c, {})]
    if missing:
        return None, "insufficient"
    closes = {
        r["ts_code"]: r["close"]
        for r in db().execute(
            f"SELECT ts_code, close FROM etf_daily WHERE trade_date = ? AND ts_code IN ({marks})",
            (today, *codes),
        ).fetchall()
    }
    total = 0.0
    for code in codes:
        total += (series[code][today] - series[code][prev]) * (closes.get(code) or 0)
    return to_yi(total), "ok"


@app.get("/api/series/{index_code}")
def api_series(index_code: str, date: str | None = None):
    """单指数：分钟成交额柱 + 指数分时线 + 全天红标。"""
    day = date or latest_trade_date()

    def build():
        """组装 /api/series/{index_code} 响应体：校验指数存在后计算分钟成交额柱、5 分钟桶打分、指数分时线与当日红标。"""
        cfg = anomaly.load_config()
        code = index_code
        base = etf_rows()
        name = next((r["index_name"] for r in base if index_code_of(r["index_name"]) == code), code)
        # 与卡片同口径：核心池优先，没有核心池标的时退回该指数的全部标的
        codes, _scope = index_codes(name)
        if not codes:
            raise HTTPException(status_code=404, detail="unknown index_code")
        per_minute = minute_series(day, codes)
        times = sorted(per_minute)
        history_days = [d for d in trade_dates(21) if d < day][-20:]
        baseline = anomaly.build_baseline(history_buckets(history_days, codes))
        buckets_today = bucket_totals(per_minute)
        counts = bucket_minute_counts(day, codes[0])
        complete = {b: a for b, a in buckets_today.items() if counts.get(b, 5) >= 5}
        usable = complete or buckets_today
        scored = [
            anomaly.score(amount, baseline.get(bucket), bucket, cfg)
            for bucket, amount in sorted(usable.items())
        ]
        state = anomaly.series_state(scored, cfg, state_clock())
        closes = index_close_minutes(day, code)
        return {
            "index_code": code,
            "index_name": name,
            "trade_date": day,
            "times": times,
            "amount": [to_yi(sum(per_minute[t].values())) for t in times],
            "bucket_times": [s["time"] for s in scored],
            "bucket_amount": [to_yi(s["amount"]) for s in scored],
            # 每个桶的强度与历史中位数，前端可据此画「相对基准的带状区间」与强度着色
            "bucket_multiple": [s["multiple"] for s in scored],
            "bucket_z": [s["z"] for s in scored],
            "bucket_median": [
                to_yi(baseline[s["time"]]["median"]) if s["time"] in baseline else None
                for s in scored
            ],
            # 逐桶是否过阈值，前端可直接做强度着色，不必自己拼门槛
            "bucket_alert": [s["alert"] for s in scored],
            "index_close": [closes.get(t) for t in times],
            "markers": state["markers"],
            "alert_state": state["alert_state"],
            "alert_today": state["alert_today"],
        }
    return cached(f"series:{index_code}:{day}", build)


@app.get("/api/topup")
def api_topup():
    """托底信号：核心池日度净申赎 + 托底日样本 + 单只产品明细。"""
    def build():
        """组装 /api/topup 响应体：核心池逐快照区间估算净申赎，跨期入 bridged，只有单日完整且可信区间计托底样本。"""
        cfg = anomaly.load_config()
        threshold = float(cfg.get("topup_threshold", 100.0))
        core = etf_rows("core")
        dates = [r["trade_date"] for r in db().execute(
            "SELECT DISTINCT trade_date FROM etf_share ORDER BY trade_date DESC LIMIT 60"
        ).fetchall()]
        dates = sorted(dates)
        trust = share_trust(dates)
        closes: dict[str, dict[str, float]] = {}
        for row in db().execute("SELECT ts_code, trade_date, close FROM etf_daily"):
            closes.setdefault(row["ts_code"], {})[row["trade_date"]] = row["close"]
        shares: dict[str, dict[str, float]] = {}
        for row in db().execute("SELECT ts_code, trade_date, share_fen FROM etf_share"):
            shares.setdefault(row["ts_code"], {})[row["trade_date"]] = row["share_fen"]

        # 交易日历（用于识别快照之间跨了几个交易日）
        calendar = [r["trade_date"] for r in db().execute(
            "SELECT DISTINCT trade_date FROM etf_minute5 ORDER BY trade_date").fetchall()]

        def span_days(prev: str, day: str) -> int:
            """两个快照之间跨了几个交易日（1 表示相邻交易日）。"""
            inside = [d for d in calendar if prev < d <= day]
            return len(inside) if inside else 0

        excluded_periods = cfg.get("topup_excluded_periods") or []

        def in_excluded(day: str) -> bool:
            """判断某交易日是否落在 topup_excluded_periods 的任一 {start,end} 排除区间内。"""
            return any(p["start"] <= day <= p["end"] for p in excluded_periods)

        days = []
        bridged = []
        for i in range(1, len(dates)):
            day, prev = dates[i], dates[i - 1]
            total = 0.0
            for etf in core:
                code = etf["ts_code"]
                cur = shares.get(code, {}).get(day)
                old = shares.get(code, {}).get(prev)
                if cur is None or old is None:
                    continue
                total += (cur - old) * (closes.get(code, {}).get(day) or 0)
            span = span_days(prev, day)
            entry = {
                "trade_date": day,
                "net_flow": to_yi(total),
                # 快照缺口不是单日：11-16 → 11-20 跨 4 个交易日，差额是累计流入，
                # 直接和 100 亿门槛比会算出 +1000 亿的假托底日
                "span_days": span,
                "is_topup": span == 1 and to_yi(total) > threshold and not in_excluded(day),
                # 跨期样本要能看出缺口区间，否则只能写「跨 N 日」，读者不知道从哪天到哪天
                "from_date": prev,
            }
            # 跨多日的差额单独放 bridged：留在 days 里会把柱状图压扁（1013 亿 vs 20 亿）
            (days if span == 1 else bridged).append(entry)

        products = []
        if len(dates) >= 2:
            day, prev = dates[-1], dates[-2]
            # 与 days 同口径：只列核心池 20 只，保证「逐只相加 = 合计」能对上
            for etf in core:
                code = etf["ts_code"]
                cur = shares.get(code, {}).get(day)
                old = shares.get(code, {}).get(prev)
                close = closes.get(code, {}).get(day) or 0
                if cur is None or old is None:
                    continue
                products.append({
                    "ts_code": code,
                    "market": "sh" if code.startswith("5") else "sz",
                    "name": etf["name"],
                    "index_code": index_code_of(etf["index_name"]),
                    "index_name": etf["index_name"],
                    "share_chg": round((cur - old) / 1e8, 4),
                    "net_flow": to_yi((cur - old) * close),
                    "aum": to_yi(etf["aum_yuan"] or 0),
                })
            products.sort(key=lambda p: -abs(p["net_flow"]))
        # 份额覆盖度：新加入的 ETF 还没有历史份额快照时明确列出，不把「少了它」的合计当好数
        covered: list[str] = []
        missing_share: list[str] = []
        if len(dates) >= 2:
            for etf in core:
                code = etf["ts_code"]
                ready = (shares.get(code, {}).get(dates[-1]) is not None
                         and shares.get(code, {}).get(dates[-2]) is not None)
                (covered if ready else missing_share).append(code)
        else:
            missing_share = [etf["ts_code"] for etf in core]
        return {
            "threshold": threshold,
            "scope": f"core_{len(core)}",
            "share_coverage": {
                "total": len(core),
                "covered": len(covered),
                "missing": missing_share,
            },
            "sample_count": sum(1 for d in days if d["is_topup"]),
            "excluded_periods": excluded_periods,
            # 净申赎用收盘价近似净值：ETF 折溢价通常 <0.5%，但口径上必须写明
            "valuation": "close",
            "valuation_label": "按收盘价近似净值（ETF 折溢价通常 <0.5%）",
            "trust": trust,
            "days": days,
            "bridged": bridged,
            "products": products,
        }
    return cached("topup", build)


@app.get("/api/daily")
def api_daily(date_from: str = "2023-10-01"):
    """日度资金全景：核心池成交额 + 净流入 + 上证综指收盘。"""
    start = date_from

    def build():
        """组装 /api/daily 响应体：按交易日汇总核心池成交额、份额估算净申赎与基准指数收盘（含当日最新分钟收盘）。"""
        core = [r["ts_code"] for r in etf_rows("core")]
        marks = ",".join("?" * len(core))
        amount_rows = db().execute(
            f"SELECT trade_date, SUM(amount) AS amount FROM etf_daily "
            f"WHERE ts_code IN ({marks}) AND trade_date >= ? GROUP BY trade_date ORDER BY trade_date",
            (*core, start),
        ).fetchall()
        bench = meta_value("benchmark_code", "000001")
        closes = {r["trade_date"]: r["close"] for r in db().execute(
            "SELECT trade_date, close FROM index_daily WHERE index_code = ? AND trade_date >= ?",
            (bench, start),
        ).fetchall()}
        # 净申赎只在有份额快照的日子有值（当前约两周），其余日期为 None
        flow_by_day: dict[str, float] = {}
        share_dates = sorted(r["trade_date"] for r in db().execute(
            "SELECT DISTINCT trade_date FROM etf_share").fetchall())
        share_map_cur: dict[str, dict[str, float]] = {}
        for row in db().execute("SELECT ts_code, trade_date, share_fen FROM etf_share"):
            share_map_cur.setdefault(row["trade_date"], {})[row["ts_code"]] = row["share_fen"]
        daily_close: dict[str, dict[str, float]] = {}
        for row in db().execute("SELECT ts_code, trade_date, close FROM etf_daily"):
            daily_close.setdefault(row["trade_date"], {})[row["ts_code"]] = row["close"]
        for i in range(1, len(share_dates)):
            day, prev = share_dates[i], share_dates[i - 1]
            total = 0.0
            for code in core:
                cur = share_map_cur.get(day, {}).get(code)
                old = share_map_cur.get(prev, {}).get(code)
                if cur is None or old is None:
                    continue
                total += (cur - old) * (daily_close.get(day, {}).get(code) or 0)
            flow_by_day[day] = to_yi(total)
        rows = [
            {
                "trade_date": row["trade_date"],
                "amount": to_yi(row["amount"]),
                "index_close": closes.get(row["trade_date"]),
                "net_flow": flow_by_day.get(row["trade_date"]),
            }
            for row in amount_rows
        ]
        # 日线源要收盘后才更新当日数据，这里用当日分钟数据补最后一根，避免图表停在昨天
        today = latest_trade_date()
        if today and (not rows or rows[-1]["trade_date"] < today):
            amount_row = db().execute(
                f"SELECT SUM(amount) AS a FROM etf_minute1 WHERE trade_date = ? "
                f"AND ts_code IN ({','.join('?' * len(core))})",
                (today, *core),
            ).fetchone()
            today_amount = (amount_row["a"] if amount_row is not None else 0) or 0.0
            if today_amount > 0:
                last_close = db().execute(
                    "SELECT close FROM index_minute1 WHERE index_code = ? AND trade_date = ? "
                    "ORDER BY time DESC LIMIT 1", (bench, today),
                ).fetchone()
                rows.append({
                    "trade_date": today,
                    "amount": to_yi(today_amount),
                    "index_close": last_close["close"] if last_close else None,
                    "net_flow": flow_by_day.get(today),
                })
        return {"from": start, "rows": rows}
    return cached(f"daily:{start}", build)


@app.get("/api/categories")
def api_categories(month: str | None = None):
    """按跟踪指数拆分的逐日净申赎矩阵（受份额快照覆盖范围限制）。"""
    def build():
        """组装 /api/categories 响应体：仅取仍在 etf_basic 的标的与最近至多 30 个快照日，按指数与月份计算净申赎单元格。"""
        dates = sorted(r["trade_date"] for r in db().execute(
            "SELECT DISTINCT trade_date FROM etf_share ORDER BY trade_date DESC LIMIT 30"
        ).fetchall())
        if month:
            dates = [d for d in dates if d.startswith(month)]
        trust = share_trust(dates)
        shares: dict[str, dict[str, float]] = {}
        for row in db().execute("SELECT ts_code, trade_date, share_fen FROM etf_share"):
            shares.setdefault(row["ts_code"], {})[row["trade_date"]] = row["share_fen"]
        closes: dict[str, dict[str, float]] = {}
        for row in db().execute("SELECT ts_code, trade_date, close FROM etf_daily"):
            closes.setdefault(row["ts_code"], {})[row["trade_date"]] = row["close"]

        rows = []
        for index_name in sorted({r["index_name"] for r in etf_rows()}):
            # 含观察池标的的指数（中证A500）也要进矩阵，否则会出现「卡片 11 张、矩阵 10 行」
            codes, _scope = index_codes(index_name)
            cells = []
            total = 0.0
            for i in range(1, len(dates)):
                day, prev = dates[i], dates[i - 1]
                flow = 0.0
                for code in codes:
                    cur = shares.get(code, {}).get(day)
                    old = shares.get(code, {}).get(prev)
                    if cur is None or old is None:
                        continue
                    flow += (cur - old) * (closes.get(code, {}).get(day) or 0)
                total += flow
                cells.append({"trade_date": day, "net_flow": to_yi(flow)})
            rows.append({
                "index_code": index_code_of(index_name),
                "index_name": index_name,
                "month_net_flow": to_yi(total),
                "cells": cells,
            })
        # 现在矩阵已覆盖全部指数（含只有观察池标的的），不再有被排除项
        excluded: list[str] = []
        return {
            "month": dates[-1][:7] if dates else "",
            "days": dates[1:],
            "trust": trust,
            "rows": rows,
            "excluded_indices": excluded,
            "scope_note": "矩阵覆盖全部 11 类指数；含观察池标的的指数（中证A500）按观察池口径计算",
        }
    return cached(f"categories:{month or ''}", build)


@app.get("/api/backtest")
def api_backtest():
    """阈值校准结果（由 quant/backtest.py 产出 JSON，接口只读）。"""
    def build():
        """读取 quant/backtest_result.json 并原样返回；文件缺失时返回空规则与「尚未运行回测校准」提示，不报 5xx。"""
        if not os.path.exists(BACKTEST_PATH):
            return {"rules": [], "chosen": {}, "daily": [], "message": "尚未运行回测校准"}
        with open(BACKTEST_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    return cached("backtest", build)


# 复盘分层用的大盘系（其余归中小盘系）
LARGE_CAP_INDICES = {"沪深300", "上证50", "上证180", "上证180金融", "中证800"}


def review_conclusion(ratio_avg: float | None, net_buy_total: float,
                      large_net: float, small_net: float) -> tuple[str, str, str]:
    """按量价 + 方向的判定矩阵给出结论。

    顺序不能改：「放量但方向不对」必须排在「放量即护盘」之前拦掉，
    这是原文最容易犯的错。返回 (key, 标题, 因果解释)。
    """
    if ratio_avg is None:
        return ("unknown", "数据不足", "当日成交额基线缺失，无法判定量价水平。")
    if ratio_avg >= 1.8 and net_buy_total > 0:
        return ("hot", "全面护盘", "成交额达 20 日均额的 1.8 倍以上，且主动净买入为正，量价同向。")
    if ratio_avg >= 1.3 and net_buy_total > 0:
        return ("mid", "局部护盘", "放量到 1.3 倍以上且方向偏买，但覆盖的指数不全面。")
    if ratio_avg < 1.3 and net_buy_total > 0 and large_net > 0 and small_net < 0:
        return ("index_only", "守指数、放个股",
                "总量没放量，但资金集中在大盘权重、中小盘方向相反——只托指数、不管个股。")
    if ratio_avg >= 1.3:
        return ("no_direction", "放量但方向不对", "成交放大了，可主动净买入不为正，更像换手或出货。")
    if net_buy_total > 0:
        return ("bid_only", "有买盘、没护盘", "有零星承接，但没有放量，谈不上护盘。")
    return ("cool", "没人上班", "量价都平静：既没放量，主动净买入也不为正。")


@app.get("/api/review")
def api_review(date: str | None = None):
    """收盘复盘：一个结论 + 关键读数 + 指数分层 + 明日可证伪的验证条件。"""
    day = date or latest_trade_date()

    def build():
        """组装 /api/review 响应体：聚合指数卡片/总览摘要，给出量价结论、关键读数、大小盘分层与次日验证条件。"""
        cards = api_indices(day)["cards"]
        summary = api_overview(day).get("summary") or {}
        ratio_avg = summary.get("ratio_vs_avg20")
        cfg = anomaly.load_config()

        # 合计与分层必须同一口径：只算核心池卡片，否则「合计 ≠ 大盘 + 中小盘」
        core_cards = [c for c in cards if c["scope"] == "core"]
        large = [c for c in core_cards if c["index_name"] in LARGE_CAP_INDICES]
        small = [c for c in core_cards if c["index_name"] not in LARGE_CAP_INDICES]
        net_buy_total = round(sum(c["net_buy"] or 0 for c in core_cards), 2)
        large_net = round(sum(c["net_buy"] or 0 for c in large), 2)
        small_net = round(sum(c["net_buy"] or 0 for c in small), 2)
        key, headline, reason = review_conclusion(ratio_avg, net_buy_total, large_net, small_net)

        highlights = sorted(cards, key=lambda c: -c["max_multiple"])[:3]
        if key in ("hot", "mid"):
            next_day = [
                "明日同时点倍数若回落到 1.3 倍以下，说明今日是事件性放量而非持续护盘。",
                "若明日份额快照显示净申购转负，则今日的买盘未能转化为一级市场申购。",
                "若明日中小盘系净买入仍为负、而大盘系继续为正，则「只托指数」的判断成立。",
            ]
        elif key == "index_only":
            next_day = [
                "明日若中小盘系净买入转正，则今日的「放个股」只是单日现象。",
                "明日同时点倍数若升到 1.8 倍以上且方向为正，则升级为全面护盘。",
                "若沪深300 系净买入转负，则今日的权重承接没有延续。",
            ]
        elif key == "no_direction":
            next_day = [
                "明日若同一批指数继续放量且净买入仍为负，可确认是换手/出货而非护盘。",
                "若次日价格未跌且净买入转正，则今日更像承接盘换手。",
            ]
        else:
            next_day = [
                "明日同时点倍数若升到 1.3 倍以上且净买入为正，才算出现护盘迹象。",
                "若仅份额净申购为正而成交没放量，只能算有买盘、不是护盘。",
            ]

        layers = [
            {
                "index_name": c["index_name"],
                "scope": c["scope"],
                "max_multiple": c["max_multiple"],
                "max_z": c["max_z"],
                "net_buy": c["net_buy"],
                "net_buy_ratio": c["net_buy_ratio"],
                "alert_today": c["alert_today"],
                "group": "大盘" if c["index_name"] in LARGE_CAP_INDICES else "中小盘",
            }
            for c in sorted(cards, key=lambda c: -c["max_multiple"])
        ]

        return {
            "trade_date": day,
            # 复盘接口按当日数据出结论，但模式标签要跟着真实时钟走：
            # 盘中调用时它仍然只能复盘「已发生的部分」，不能谎称收盘
            "market_state": market_state_now(),
            # 与 /api/meta 的徽标文案共用同一个函数，两处永不打架
            "mode_label": mode_label_now(day),
            "reviewed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "conclusion": {"key": key, "headline": headline, "reason": reason},
            "metrics": {
                "today_total": summary.get("today_total"),
                "avg20_total": summary.get("avg20_total"),
                "baseline_days": summary.get("baseline_days"),
                "ratio_vs_avg20": ratio_avg,
                "net_buy_total": net_buy_total,
                "large_net_buy": large_net,
                "small_net_buy": small_net,
                "multiple_threshold": float(cfg.get("multiple_threshold", 8.0)),
                "z_threshold": float(cfg.get("z_threshold", 0.0)),
                "threshold_source": f"{summary.get('baseline_days')} 个交易日逐日回放校准",
                "calibrated_at": cfg.get("calibrated_at"),
                "alert_count": sum(c["alert_count"] for c in cards),
                "alerted_indices": [c["index_name"] for c in cards if c["alert_today"]],
            },
            "highlights": [
                {
                    "index_name": c["index_name"],
                    # 万一进榜的是只有观察池标的的指数，横幅要能标出口径
                    "scope": c["scope"],
                    "max_multiple": c["max_multiple"],
                    "max_z": c["max_z"],
                    "net_buy": c["net_buy"],
                    "same_direction": (c["net_buy"] or 0) > 0,
                }
                for c in highlights
            ],
            "layers": layers,
            "next_day": next_day,
        }
    value = cached(f"review:{day}", build)
    if not value.get("conclusion") or not isinstance(value.get("layers"), list):
        raise ValueError("收盘复盘缺少结论或分层")
    return value


# ---------- 自选管理（watchlist）：配置在 config/watchlist.json，面板写入后后台重新采集 ----------

_rebuild_lock = threading.Lock()
_rebuild_state: dict = {"running": False, "started_at": None, "finished_at": None,
                        "ok": None, "message": ""}


def _iso_now() -> str:
    """当前本地时区时间的 ISO 8601 字符串（精确到秒；用于刷新/重建状态时间戳）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _run_rebuild() -> None:
    """后台线程：避开可能正在进行的采集（文件锁），再执行 build_db 并记录结果。"""
    outcome, bundle = "rebuild_failed", None
    try:
        for _ in range(60):
            if not os.path.exists(DB_PATH + ".lock"):
                break
            time.sleep(2)
        proc = subprocess.run(
            [sys.executable, "-m", "ingest.build_db"], cwd=ROOT, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=300,
        )
        if proc.returncode == 0:
            tail = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()][-2:]
            msg = ("新名单已生效：" + " / ".join(tail)) if tail else "新名单已生效"
            ok = True
            outcome = "rebuild_succeeded"
            _cache.clear()
            try:
                bundle = _market_bundle()
            except Exception:
                logger.exception("采集完成，但快照读取失败")
                outcome, msg = "rebuild_unavailable", "采集完成，新数据已切换；本次未能取得完整快照，未追加。"
        else:
            raw = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()
            msg = "采集失败（已保留旧数据）：" + (" / ".join(raw[-3:]) if raw else "未知错误")
            ok = False
    except Exception as exc:  # noqa: BLE001
        ok, msg = False, f"采集异常：{exc}"
    with _rebuild_lock:
        _rebuild_state.update(running=False, finished_at=_iso_now(), ok=ok, message=msg)
    if bundle and bundle.get("snapshot_ready") is True:
        _record_market(bundle, source="refresh", refresh={"outcome": outcome, "ok": True, "cache_written": False})


def _start_rebuild() -> bool:
    """启动后台重建采集线程（先抢 _rebuild_lock 防并发）；已在运行时返回 False，成功启动返回 True，不阻塞 HTTP 请求。"""
    with _rebuild_lock:
        if _rebuild_state["running"]:
            return False
        _rebuild_state.update(running=True, started_at=_iso_now(), finished_at=None,
                              ok=None, message="正在按新名单重新采集（约 45–60 秒）…")
    threading.Thread(target=_run_rebuild, daemon=True).start()
    return True


@app.get("/api/watchlist")
def api_watchlist(default: int = 0):
    """当前自选名单（default=1 返回默认名单，供面板「恢复默认」）。"""
    try:
        raw = watchlist_mod.default_items() if default else watchlist_mod.read_config_items()
        items = watchlist_mod.validate_items(raw)
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail=f"自选名单读取失败：{exc}")
    pool = watchlist_mod.load_huijin_pool()
    built = {r["ts_code"]: r for r in etf_rows()}
    out = []
    for it in items:
        hit = pool.get(it["code"])
        row = built.get(it["code"])
        out.append({
            "code": it["code"], "name": (row["name"] if row else None) or it["name"],
            "index": it["index"], "index_code": it["index_code"], "group": it["group"],
            "huijin_yi": hit.get("huijin_yi") if hit else None,
            "aum": to_yi(row["aum_yuan"] or 0) if row else None,
            "building": row is not None,
        })
    updated = None
    if not default and os.path.exists(watchlist_mod.CONFIG_PATH):
        try:
            with open(watchlist_mod.CONFIG_PATH, "r", encoding="utf-8") as fh:
                updated = json.load(fh).get("updated_at")
        except (OSError, ValueError):
            updated = None
    return {
        "items": out,
        "indexes": [{"name": n, "code": c} for n, c in sorted(indices_mod.INDEX_MAP.items())],
        "updated_at": updated,
        "core_count": sum(1 for it in items if it["group"] == "core"),
        "watch_count": sum(1 for it in items if it["group"] == "watch"),
        "source": "default" if default else "config",
    }


@app.get("/api/watchlist/lookup")
def api_watchlist_lookup(code: str):
    """按代码查名称 / 规模，并猜测跟踪指数（面板添加时预览用）。"""
    code = code.strip()
    if not re.fullmatch(r"\d{6}", code):
        raise HTTPException(status_code=400, detail="代码需要 6 位数字")
    tcode = watchlist_mod.tcode_of(code)
    try:
        snap = fetch_snapshot([tcode])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"行情接口不可用，稍后再试：{exc}")
    quote = snap.get(tcode)
    if not quote:
        raise HTTPException(status_code=404, detail=f"取不到 {code} 的行情，请确认是沪深上市的 ETF")
    name = quote.get("name") or code
    # 猜测统一走 canonical 指数注册表（ingest/indices.py），删除本文件内独立关键词表，避免与注册表漂移
    guess = indices_mod.guess_index_name(name)
    return {"code": code, "tcode": tcode, "name": name, "index_guess": guess,
            "aum": to_yi((quote.get("market_cap_yi") or 0) * 1e8)}


@app.post("/api/watchlist")
def api_watchlist_save(payload: dict = Body(...)):
    """保存自选名单：结构校验 → 行情核对代码与名称 → 原子写 config → 后台重新采集。"""
    items = payload.get("items")
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="items 需要是数组")
    try:
        norm = watchlist_mod.validate_items(items)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    by_index: dict[str, str] = {}
    for it in norm:
        prev = by_index.setdefault(it["index"], it["index_code"])
        if prev != it["index_code"]:
            raise HTTPException(status_code=400, detail=f"指数「{it['index']}」出现了两个不同代码")
    try:
        snap = fetch_snapshot([it["tcode"] for it in norm])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"行情接口不可用，无法校验名单，未保存：{exc}")
    unknown = [it["code"] for it in norm if it["tcode"] not in snap]
    if unknown:
        raise HTTPException(status_code=400, detail="以下代码取不到行情，未保存：" + "、".join(unknown))
    for it in norm:
        it["name"] = snap[it["tcode"]].get("name") or it["name"]
    try:
        saved = watchlist_mod.save_watchlist(norm)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=500, detail=f"保存名单失败：{exc}")
    # 保存仅更新名单；行情快照与留档统一由后台重建完成，不在请求线程调用未定义变量。
    started = _start_rebuild()
    return {
        "ok": True, "saved": len(saved), "rebuild_started": started,
        "message": "已保存，正在按新名单重新采集（约 45–60 秒）" if started
        else "已保存；当前已有一轮采集在跑，稍后会自动生效",
    }


@app.get("/api/watchlist/status")
def api_watchlist_status():
    """后台重新采集的状态（面板保存后轮询）。"""
    with _rebuild_lock:
        return dict(_rebuild_state)


@app.get("/")
def index_page():
    """返回看板首页。"""
    page = os.path.join(WEB_DIR, "index.html")
    if not os.path.exists(page):
        return JSONResponse({"message": "前端尚未构建", "api": "/api/meta"})
    # 页面入口不能靠 ETag 304 或启发式缓存保留旧版脚本引用；版本用于静态资源的固定 URL。
    return FileResponse(page, headers={"Cache-Control": "no-store"})


if os.path.isdir(WEB_DIR):
    class VersionedStaticFiles(StaticFiles):
        """带当前接口版本与文件摘要的静态资源可长期缓存；无版本请求必须回源。"""

        async def get_response(self, path, scope):
            response = await super().get_response(path, scope)
            version = scope.get("query_string", b"").decode("latin-1")
            if (isinstance(response, FileResponse) and response.status_code == 200
                    and response.headers.get("etag") and version == "v=" + ASSET_REVISION):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                response.headers["Cache-Control"] = "no-cache, must-revalidate"
            return response

    app.mount("/static", VersionedStaticFiles(directory=WEB_DIR), name="static")
