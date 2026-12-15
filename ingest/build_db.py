"""真实数据构建脚本：从免费公开源抓取并落库。

数据来源（无需 token、无需积分）：
- 腾讯 qt.gtimg.cn        → ETF 快照（价格/成交额/外盘内盘/规模/份额）
- 新浪 K 线（东财兜底）    → 日线、5 分钟、当日 1 分钟
- assets/share_history    → 随项目自带的 15 天收盘份额（第三方回填，标注 source）
- 每日收盘后的 etf_snapshot → 自动追加到 etf_share，让新老标的的份额历史持续累积

名单来源：ingest/watchlist.py 读取 config/watchlist.json（自选监测池），
huijin_yi 从 assets/huijin_pool.json 历史池关联，仅作历史标签。

产出的库同时支持两件事：
1. 看板渲染（当日分钟柱、12 张卡片、资金全景）；
2. 异动算法回测（近 20 交易日 5 分钟桶 + 当日 1 分钟）。

用法：python -m ingest.build_db [--offline]
  --offline 只重建表结构，不抓数据（调试用）。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ingest import source_eastmoney, source_sina  # noqa: E402
from ingest.source_tencent import fetch_snapshot  # noqa: E402
from ingest.watchlist import (  # noqa: E402
    BENCHMARK, INDEX_MAP, load_watchlist_items,
)
from server.db import DB_PATH, SCHEMA_SQL, init_db  # noqa: E402

# 份额快照目录：默认用项目自带的 assets/share_history，可用环境变量覆盖以便对接每日采集
SHARE_HISTORY_DIR = (os.environ.get("SHARE_HISTORY_DIR")
                     or os.path.join(ROOT, "assets", "share_history"))
DAILY_START = "2023-10-01"
BUILD_LOCK_PATH = DB_PATH + ".lock"
LOCK_STALE_SECONDS = 900


def to_rows_daily(code: str, bars: list[dict], start: str) -> list[tuple]:
    """日线 → etf_daily 行；同时算涨跌幅。"""
    rows = []
    prev = None
    for bar in bars:
        day = bar["time"][:10]
        pct = 0.0 if prev in (None, 0) else (bar["close"] / prev - 1) * 100
        prev = bar["close"]
        if day < start:
            continue
        rows.append((code, day, bar["close"], source_sina.bar_amount(bar), round(pct, 3)))
    return rows


def to_rows_minute(code: str, bars: list[dict], table: str) -> list[tuple]:
    """5 分钟 / 1 分钟 K → 分钟表行。"""
    rows = []
    for bar in bars:
        stamp = bar["time"]
        day, _, hhmm = stamp.partition(" ")
        if not hhmm:
            continue
        # 新浪分钟线时间戳带秒（09:31:00），统一裁到 HH:MM 供查表与桶映射使用
        hhmm = hhmm[:5]
        amount = source_sina.bar_amount(bar)
        if table == "etf_minute5":
            rows.append((code, day, hhmm, amount))
        else:
            rows.append((code, day, hhmm, amount, bar["close"]))
    return rows


def to_rows_index_minute(code: str, bars: list[dict]) -> list[tuple]:
    """指数分钟 K → index_minute5 / index_minute1 通用行（指数需要收盘点位）。

    返回 (index_code, trade_date, time, close, amount)，两张表列序一致。
    """
    rows = []
    for bar in bars:
        day, _, hhmm = bar["time"].partition(" ")
        if not hhmm:
            continue
        hhmm = hhmm[:5]
        rows.append((code, day, hhmm, bar["close"], source_sina.bar_amount(bar)))
    return rows


def pull_etf(item: dict) -> dict:
    """抓一只 ETF 的日线 + 5 分钟 + 当日 1 分钟（新浪为主，东财兜底）。"""
    code = item["code"]
    symbol = item["tcode"]
    try:
        daily = source_sina.fetch_kline(symbol, 240, 1023)
        m5 = source_sina.fetch_kline(symbol, 5, 1023)
        m1 = source_sina.fetch_kline(symbol, 1, 300)
        return {"code": code, "daily": daily, "m5": m5, "m1": m1, "error": None}
    except Exception:  # noqa: BLE001
        try:
            daily = source_eastmoney.fetch_daily(code)
            m5 = source_eastmoney.fetch_minute5(code)
            m1 = source_eastmoney.fetch_minute1(code)
            return {"code": code, "daily": daily, "m5": m5, "m1": m1, "error": None}
        except Exception as exc:  # noqa: BLE001
            return {"code": code, "daily": [], "m5": [], "m1": [], "error": repr(exc)}


def pull_index(name: str, code: str) -> dict:
    """抓一个指数的日线 + 5 分钟 + 当日 1 分钟（新浪为主，东财兜底）。"""
    try:
        symbol = source_sina.index_symbol(code)
        return {
            "name": name,
            "code": code,
            "daily": source_sina.fetch_kline(symbol, 240, 1023),
            "m5": source_sina.fetch_kline(symbol, 5, 1023),
            "m1": source_sina.fetch_kline(symbol, 1, 300),
            "error": None,
        }
    except Exception:  # noqa: BLE001
        try:
            return {
                "name": name,
                "code": code,
                "daily": source_eastmoney.fetch_daily(code, index=True),
                "m5": source_eastmoney.fetch_minute5(code, index=True),
                "m1": source_eastmoney.fetch_minute1(code, index=True),
                "error": None,
            }
        except Exception as exc:  # noqa: BLE001
            return {"name": name, "code": code, "daily": [], "m5": [], "m1": [],
                    "error": repr(exc)}


def import_share_history(conn: sqlite3.Connection) -> int:
    """导入 skill 目录下已有的收盘份额快照（shares_YYYYMMDD.json）。"""
    if not os.path.isdir(SHARE_HISTORY_DIR):
        return 0
    total = 0
    for name in sorted(os.listdir(SHARE_HISTORY_DIR)):
        if not (name.startswith("shares_") and name.endswith(".json")):
            continue
        day = name[len("shares_"):-len(".json")]
        day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        path = os.path.join(SHARE_HISTORY_DIR, name)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, ValueError):
            continue
        rows = []
        for code, info in payload.items():
            shares_yi = info.get("shares_yi")
            if shares_yi is None:
                continue
            rows.append((code, day, float(shares_yi) * 1e8, "skill_snapshot"))
        conn.executemany(
            "INSERT OR REPLACE INTO etf_share(ts_code, trade_date, share_fen, source) "
            "VALUES (?,?,?,?)",
            rows,
        )
        total += len(rows)
    return total


def publish(build_path: str) -> None:
    """把构建好的临时库发布到正式库。

    不能用 os.replace：Windows 下只要服务进程还持有 dashboard.db 的句柄，
    替换就会抛 PermissionError，导致「采集成功了但库没更新」。
    改用 SQLite 在线 backup API 把内容写入正式库——它对并发读者是安全的，
    写完后再删临时库。
    """
    src = sqlite3.connect(build_path)
    dst = sqlite3.connect(DB_PATH)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    for suffix in ("", "-wal", "-shm"):
        path = build_path + suffix
        if os.path.exists(path):
            os.remove(path)


def persist_close_snapshot(conn: sqlite3.Connection, now: datetime | None = None) -> int:
    """收盘后把当日份额快照写入 etf_share，让份额历史能按天累积。

    盘中绝不写：当日尚未收盘时留给 15:05 之后的采集轮次；周末 / 隔天运行则直接
    写入最后一份快照。每只 ETF 取该日 quote_time 最新的一条记录。返回写入行数。
    """
    now = now or datetime.now()
    row = conn.execute("SELECT MAX(trade_date) AS d FROM etf_snapshot").fetchone()
    latest = row[0] if row else None
    if not latest:
        return 0
    today = now.strftime("%Y-%m-%d")
    if latest == today and now.hour * 60 + now.minute < 15 * 60 + 5:
        return 0
    rows = conn.execute(
        "SELECT s.ts_code AS ts_code, s.share_fen AS share_fen FROM etf_snapshot s "
        "JOIN (SELECT ts_code, MAX(quote_time) AS qt FROM etf_snapshot "
        "      WHERE trade_date = ? GROUP BY ts_code) m "
        "  ON s.ts_code = m.ts_code AND s.quote_time = m.qt AND s.trade_date = ? "
        "WHERE s.share_fen > 0",
        (latest, latest),
    ).fetchall()
    if not rows:
        return 0
    conn.executemany(
        "INSERT OR REPLACE INTO etf_share(ts_code, trade_date, share_fen, source) VALUES (?,?,?,?)",
        [(r[0], latest, r[1], "tencent_close") for r in rows],
    )
    return len(rows)


def acquire_build_lock():
    """文件锁：同一时刻只允许一轮采集（collector 与面板「保存并重新采集」互斥）。

    返回文件描述符；已有采集在进行时返回 None。锁文件超过 15 分钟视为残留并清理。
    """
    os.makedirs(os.path.dirname(BUILD_LOCK_PATH), exist_ok=True)
    try:
        fd = os.open(BUILD_LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(BUILD_LOCK_PATH) > LOCK_STALE_SECONDS:
                os.remove(BUILD_LOCK_PATH)
                return acquire_build_lock()
        except OSError:
            pass
        return None
    os.write(fd, str(os.getpid()).encode("ascii", "ignore"))
    return fd


def release_build_lock(fd) -> None:
    """释放采集锁。"""
    try:
        os.close(fd)
    except OSError:
        pass
    try:
        os.remove(BUILD_LOCK_PATH)
    except OSError:
        pass


def main() -> None:
    """入口：先抢文件锁，抢不到说明有另一轮采集在进行，直接跳过。"""
    fd = acquire_build_lock()
    if fd is None:
        print("另一轮采集正在进行，本轮跳过")
        return
    try:
        _build()
    finally:
        release_build_lock(fd)


def _build() -> None:
    offline = "--offline" in sys.argv
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    # 先写临时库，全部写成功后原子替换正式库：
    # 这样盘中重采集时，正在读库的服务不会读到半成品或空库。
    build_path = DB_PATH + ".building"
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(build_path + suffix):
            os.remove(build_path + suffix)
    conn = sqlite3.connect(build_path)
    conn.execute("PRAGMA journal_mode=WAL")
    init_db(conn)

    try:
        items = load_watchlist_items()
    except (ValueError, RuntimeError, OSError) as exc:
        conn.close()
        print(f"自选名单无效，已放弃本次采集并保留旧库：{exc}")
        raise SystemExit(1)

    if offline:
        conn.close()
        publish(build_path)
        print(f"表结构已重建（offline）：{DB_PATH}")
        return

    tcodes = [it["tcode"] for it in items]
    snap = fetch_snapshot(tcodes)
    print(f"快照：{len(snap)}/{len(tcodes)} 只")

    # 基础信息 + 最新快照落库
    basic_rows, snap_rows = [], []
    for it in items:
        s = snap.get(it["tcode"], {})
        aum = s.get("market_cap_yi", 0.0) * 1e8
        share = s.get("share_fen", 0.0)
        basic_rows.append((
            it["code"], it["tcode"], it["name"], it["index"],
            it.get("group", "core"), it.get("huijin_yi"), aum, share,
        ))
        if s:
            qday = datetime.now().strftime("%Y-%m-%d")
            qtime = s.get("quote_time") or ""
            if len(qtime) >= 14:
                qday = f"{qtime[:4]}-{qtime[4:6]}-{qtime[6:8]}"
                qtime = f"{qtime[8:10]}:{qtime[10:12]}:{qtime[12:14]}"
            snap_rows.append((
                it["code"], qday, qtime, s["price"], s["pct"],
                s["amount_yuan"], s["outer_hand"], s["inner_hand"], s["share_fen"],
            ))
    conn.executemany(
        "INSERT OR REPLACE INTO etf_basic(ts_code, tcode, name, index_name, grp, huijin_yi, "
        "aum_yuan, share_fen) VALUES (?,?,?,?,?,?,?,?)",
        basic_rows,
    )
    conn.executemany(
        "INSERT OR REPLACE INTO etf_snapshot(ts_code, trade_date, quote_time, price, pct, "
        "amount_yuan, outer_hand, inner_hand, share_fen) VALUES (?,?,?,?,?,?,?,?,?)",
        snap_rows,
    )
    conn.commit()

    core_n = sum(1 for it in items if it["group"] == "core")
    print(f"监测池：{len(items)} 只（核心 {core_n} / 观察 {len(items) - core_n}），开始抓取日线 / 5 分钟 / 1 分钟 ……")
    with ThreadPoolExecutor(max_workers=3) as pool:
        etf_results = list(pool.map(pull_etf, items))

    daily_rows, m5_rows, m1_rows = [], [], []
    failed = []
    for res in etf_results:
        if res["error"]:
            failed.append((res["code"], res["error"]))
            continue
        daily_rows.extend(to_rows_daily(res["code"], res["daily"], DAILY_START))
        m5_rows.extend(to_rows_minute(res["code"], res["m5"], "etf_minute5"))
        m1_rows.extend(to_rows_minute(res["code"], res["m1"], "etf_minute1"))

    # 指数：上证综指 + 监测池涉及的跟踪指数（代码取每个指数的 index_code）
    print("抓取指数日线 / 5 分钟 / 1 分钟 ……")
    index_targets = [(BENCHMARK[1], BENCHMARK[0])]
    seen_index: dict[str, str] = {}
    for it in items:
        seen_index.setdefault(it["index"], it["index_code"])
    for name in sorted(seen_index):
        index_targets.append((name, seen_index[name]))
    with ThreadPoolExecutor(max_workers=3) as pool:
        index_results = list(pool.map(lambda t: pull_index(t[0], t[1]), index_targets))

    idx_daily, idx_m5, idx_m1 = [], [], []
    for res in index_results:
        if res["error"]:
            failed.append((res["code"], res["error"]))
            continue
        idx_daily.extend(to_rows_daily(res["code"], res["daily"], DAILY_START))
        idx_m5.extend(to_rows_index_minute(res["code"], res["m5"]))
        idx_m1.extend(to_rows_index_minute(res["code"], res["m1"]))

    conn.executemany(
        "INSERT OR REPLACE INTO etf_daily(ts_code, trade_date, close, amount, pct_chg) "
        "VALUES (?,?,?,?,?)", daily_rows)
    conn.executemany(
        "INSERT OR REPLACE INTO etf_minute5(ts_code, trade_date, time, amount) VALUES (?,?,?,?)",
        m5_rows)
    conn.executemany(
        "INSERT OR REPLACE INTO etf_minute1(ts_code, trade_date, time, amount, price) "
        "VALUES (?,?,?,?,?)", m1_rows)
    conn.executemany(
        "INSERT OR REPLACE INTO index_daily(index_code, trade_date, close, amount, pct_chg) "
        "VALUES (?,?,?,?,?)", idx_daily)
    conn.executemany(
        "INSERT OR REPLACE INTO index_minute5(index_code, trade_date, time, close, amount) "
        "VALUES (?,?,?,?,?)", idx_m5)
    conn.executemany(
        "INSERT OR REPLACE INTO index_minute1(index_code, trade_date, time, close, amount) "
        "VALUES (?,?,?,?,?)", idx_m1)

    # 失败标的多于 3 个说明大概率是被限流，此时宁可保留上一版完整库，也不要用残缺数据覆盖
    if len(failed) > 3:
        conn.close()
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(build_path + suffix):
                os.remove(build_path + suffix)
        print(f"\n采集失败 {len(failed)} 个标的，超过阈值，已放弃本次替换以保留旧库。")
        for code, err in failed[:10]:
            print(f"  {code}: {err[:100]}")
        raise SystemExit(1)

    share_rows = import_share_history(conn)
    close_rows = persist_close_snapshot(conn)

    now = datetime.now().astimezone()
    meta = [
        ("generated_at", now.isoformat(timespec="seconds")),
        ("trade_date", now.strftime("%Y-%m-%d")),
        ("benchmark_code", BENCHMARK[0]),
        ("benchmark_name", BENCHMARK[1]),
        ("index_map", json.dumps(INDEX_MAP, ensure_ascii=False)),
        ("share_history_rows", str(share_rows)),
        ("share_close_rows", str(close_rows)),
        ("sources", "腾讯 qt.gtimg.cn（快照）/ 新浪 K 线（分钟与日线）/ 东财 K 线（兜底）/ "
                    "项目自带份额快照 assets/share_history"),
        ("disclaimer",
         "全部为公开行情数据推算：放量只代表交易活跃度突变，主动净买入是逐笔方向推算而非资金流入；"
         "份额为 T+1 快照且需过可信度自检；名单为自选监测池，其中标注汇金历史持仓的仅代表 2025 年报"
         "披露的历史持有，不代表当前持仓。不构成投资建议。"),
    ]
    conn.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", meta)
    conn.commit()

    def count(table: str) -> int:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    print("\n构建完成：", DB_PATH)
    print(f"  监测池          {len(items):>8d} 只（核心 {core_n} / 观察 {len(items) - core_n}，覆盖 {len(seen_index)} 类指数）")
    print(f"  份额快照追加    {close_rows:>8d} 行（收盘后自动落库；盘中跳过）")
    for table in ("etf_basic", "etf_daily", "etf_minute5", "etf_minute1",
                  "etf_snapshot", "etf_share", "index_daily", "index_minute5", "index_minute1"):
        print(f"  {table:15s}{count(table):>9d} 行")
    if failed:
        print("\n失败标的：")
        for code, err in failed:
            print(f"  {code}: {err[:120]}")
    # 收尾：checkpoint 把 WAL 合并回主文件，再去掉附属文件，最后原子替换
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.commit()
    conn.close()
    publish(build_path)
    print(f"已发布到正式库：{DB_PATH}")


if __name__ == "__main__":
    main()
