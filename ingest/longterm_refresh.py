"""长期持有参考台 · 外部数据缓存刷新（离线采集与页面「刷新」按钮共用同一实现）。

用法：
- CLI：python -m ingest.longterm_refresh
- 服务端：POST /api/longterm/refresh 在后台线程调用 run_refresh()（先持有文件锁）

行为约定（详见 docs/LONGTERM_SPEC.md §3.11、§4.3、§4.4）：
- 读取并校验 config/funds.json，只抓取配置涉及的基金代码与跟踪指数；
- 并发 ≤4；单源/单键失败只影响该键：沿用旧缓存中同一分区/同一键的最近成功值并标 carried_from，
  旧缓存也没有则该键缺失（读取侧返回 null），绝不写入猜测值；
- 结果原子写入 data/longterm_market.json（先写 .tmp 再 os.replace）；绝不写 data/dashboard.db；
- 刷新状态写 data/longterm_refresh_status.json；文件锁 data/longterm_market.json.lock 避免并发刷新。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ingest import longterm_sources as src  # noqa: E402
from server.db import DB_PATH  # noqa: E402

TZ = timezone(timedelta(hours=8))
CACHE_PATH = os.path.join(ROOT, "data", "longterm_market.json")
STATUS_PATH = os.path.join(ROOT, "data", "longterm_refresh_status.json")
LOCK_PATH = CACHE_PATH + ".lock"
LOCK_STALE_SECONDS = 900  # 文件锁超过 15 分钟视为上次进程异常退出留下的残留
MAX_WORKERS = 4


def _now_iso() -> str:
    """当前北京时间（ISO 8601，带 +08:00）。"""
    return datetime.now(TZ).isoformat(timespec="seconds")


def cache_mtime_iso() -> str | None:
    """缓存文件的最后修改时间（ISO 8601）；文件不存在返回 None。"""
    try:
        return datetime.fromtimestamp(os.path.getmtime(CACHE_PATH), TZ).isoformat(timespec="seconds")
    except OSError:
        return None


def read_status_file() -> dict | None:
    """读取刷新状态文件；不存在或损坏返回 None。"""
    try:
        with open(STATUS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _atomic_write_json(path: str, data) -> None:
    """原子写 JSON：先写同目录 .tmp，fsync 后 os.replace，避免读到半截文件。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _write_status(status: dict) -> None:
    """写刷新状态文件（失败不影响刷新主流程）。"""
    try:
        _atomic_write_json(STATUS_PATH, status)
    except OSError:
        pass


def acquire_file_lock():
    """获取刷新文件锁（O_CREAT|O_EXCL）；已被占用返回 None。

    锁文件 mtime 超过 LOCK_STALE_SECONDS 视为残留并清理后重试一次。
    """
    os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(LOCK_PATH)
            except OSError:
                continue
            if age > LOCK_STALE_SECONDS:
                try:
                    os.remove(LOCK_PATH)
                except OSError:
                    return None
                continue
            return None
        except OSError:
            return None
        try:
            os.write(fd, f"{os.getpid()} {_now_iso()}".encode("utf-8"))
        except OSError:
            pass
        return fd
    return None


def release_file_lock(fd) -> None:
    """释放刷新文件锁：关闭描述符并删除锁文件。"""
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    try:
        os.remove(LOCK_PATH)
    except OSError:
        pass


def _load_old_cache() -> dict | None:
    """读取上一次成功写入的缓存（损坏/缺失返回 None）。"""
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _local_basic_and_map() -> tuple[dict, dict]:
    """只读本地库取 etf_basic（名称/指数名）与 meta.index_map，供 F10 失败时回退解析。"""
    try:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}, {}
    try:
        basic = {r[0]: {"name": r[1], "index_name": r[2]} for r in conn.execute("SELECT ts_code, name, index_name FROM etf_basic")}
        row = conn.execute("SELECT value FROM meta WHERE key = 'index_map'").fetchone()
        try:
            index_map = json.loads(row[0]) if row and row[0] else {}
        except ValueError:
            index_map = {}
        return basic, index_map if isinstance(index_map, dict) else {}
    except sqlite3.Error:
        return {}, {}
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def run_refresh(lock_fd=None, log=None) -> dict:
    """执行一次刷新并返回状态字典（running/started_at/finished_at/ok/message/cache_mtime）。

    lock_fd：调用方已持有的文件锁描述符（服务端后台线程用）；为 None 时自行加锁。
    任何异常都转为 ok=False 的状态返回，旧缓存保持不变。
    """
    log = log or (lambda *args: None)
    if lock_fd is None:
        lock_fd = acquire_file_lock()
        if lock_fd is None:
            return {
                "running": False, "started_at": None, "finished_at": _now_iso(), "ok": False,
                "message": "已有刷新任务在运行", "cache_mtime": cache_mtime_iso(), "busy": True,
            }
    started_at = _now_iso()
    status = {
        "running": True, "started_at": started_at, "finished_at": None, "ok": None,
        "message": "正在刷新长期持有数据（基金元数据 / 估值 / 成分 / 持仓）…",
        "cache_mtime": cache_mtime_iso(),
    }
    _write_status(status)
    try:
        body = _refresh_body(log)
        status.update(running=False, finished_at=_now_iso(), ok=True, message=body["message"])
    except Exception as exc:  # noqa: BLE001 - 任何失败都只影响缓存更新，不抛给调用方
        status.update(running=False, finished_at=_now_iso(), ok=False, message=f"刷新失败：{exc}（旧缓存保留）")
    status["cache_mtime"] = cache_mtime_iso()
    _write_status(status)
    release_file_lock(lock_fd)
    log(status["message"])
    return status


def _refresh_body(log) -> dict:
    """抓取并组装新缓存、原子落盘；返回 {"message", "errors"}。"""
    # 延迟导入：server.longterm 在模块顶层 import 了本模块，避免循环导入
    from server import longterm as lt

    state = lt.load_config_file(lt.CONFIG_PATH)
    if state["empty"]:
        raise RuntimeError("未配置基金（config/funds.json 不存在或 funds 为空），未写入缓存")
    cfg = state["config"]
    codes = [f["code"] for f in cfg["funds"]]
    old = _load_old_cache()
    errors: list[dict] = []

    def err(source: str, target: str, message: str) -> None:
        errors.append({"source": source, "target": target, "message": message})

    local_basic, index_map = _local_basic_and_map()
    old_funds = (old or {}).get("funds") or {}
    now = _now_iso()

    # ---- 1) 基金元数据：F10 基本概况（逐只隔离失败）----
    basic_results: dict[str, dict | None] = {}
    basic_errors: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = {pool.submit(src.fetch_fund_basic, code): code for code in codes}
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                basic_results[code] = fut.result()
            except Exception as exc:  # noqa: BLE001
                basic_results[code] = None
                basic_errors[code] = str(exc)
                err("eastmoney_f10_jbgk", code, str(exc))

    funds_meta: dict[str, dict] = {}
    fresh_meta_codes: set[str] = set()  # 本次 F10 成功解析到有效基金简称的代码（摘要计数只算这些，不把沿用旧缓存算成功）
    for f in cfg["funds"]:
        code = f["code"]
        fresh = basic_results.get(code)
        old_meta = old_funds.get(code) or {}
        fresh_name = str((fresh or {}).get("name") or "").strip()
        meta = None
        if fresh and fresh_name:
            # 必须解析到有效基金简称才采信 F10 元数据；只有类型没有简称（如无效代码 999999）不可信
            meta = {
                "name": fresh_name, "type": fresh.get("type") or "unknown",
                "tracked_index_raw": fresh.get("tracked_index_raw"), "fetched_at": now,
                "source_url": fresh.get("source_url"),
            }
            fresh_meta_codes.add(code)
        elif old_meta.get("name"):
            # 单源失败：沿用旧缓存中同一代码的最近成功值，并标 carried_from
            meta = dict(old_meta)
            meta["carried_from"] = old_meta.get("carried_from") or old_meta.get("fetched_at")
            if fresh is not None and code not in basic_errors:
                err("eastmoney_f10_jbgk", code, "F10 基本概况未解析到有效基金简称，沿用旧缓存")
        if meta is None:
            # 旧缓存也没有：不写入猜测值；读取侧回退本地 etf_basic 或代码本身（未知代码按 degraded 处理）
            if fresh is not None and code not in basic_errors:
                err("eastmoney_f10_jbgk", code, "F10 基本概况未解析到有效基金简称（可能是无效代码或页面改版）")
            if code in basic_errors:
                log(f"[funds] {code} F10 失败且无旧缓存：{basic_errors[code]}")
            continue
        lf = local_basic.get(code) or {}
        idx_name, idx_code, _ = lt.resolve_tracking(f, meta, lf.get("index_name"), index_map)
        meta["index"] = idx_name
        meta["index_code"] = idx_code
        if idx_code is None:
            err("index_resolve", code, f"跟踪指数未识别（原文：{meta.get('tracked_index_raw')!r}）")
        funds_meta[code] = meta

    # 本次配置解析出的 (code, index_code) 对与所需指数代码（含配置手动覆盖但 F10 失败的条目）
    pairs: list[tuple[str, str | None]] = []
    needed_codes: list[str] = []
    for f in cfg["funds"]:
        cf = funds_meta.get(f["code"]) or {}
        lf = local_basic.get(f["code"]) or {}
        _, ic, _ = lt.resolve_tracking(f, cf, lf.get("index_name"), index_map)
        pairs.append((f["code"], ic))
        if ic and ic not in needed_codes:
            needed_codes.append(ic)
    log(f"[plan] 基金 {len(codes)} 只；待抓取指数 {len(needed_codes)} 个：{', '.join(needed_codes) or '无'}")

    # ---- 2) 指数级数据 + 基金重仓 + 国债（并发 ≤4，逐任务隔离失败）----
    results: dict = {"cs_val": None, "dj_cur": None, "treasury": None, "holdings": {}, "pe_hist": {}, "top10": {}}
    failures: dict[tuple[str, str | None], str] = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = {
            pool.submit(src.fetch_csindex_valuation): ("cs_val", None),
            pool.submit(src.fetch_danjuan_current): ("dj_cur", None),
            pool.submit(src.fetch_treasury, log): ("treasury", None),
        }
        for code in codes:
            futs[pool.submit(src.fetch_fund_holdings, code, datetime.now(TZ).year)] = ("holdings", code)
        for ic in needed_codes:
            futs[pool.submit(src.fetch_csindex_pe_history, ic)] = ("pe_hist", ic)
            futs[pool.submit(src.fetch_csindex_top10, ic)] = ("top10", ic)
        for fut in as_completed(futs):
            kind, key = futs[fut]
            try:
                res = fut.result()
            except Exception as exc:  # noqa: BLE001
                failures[(kind, key)] = str(exc)
                continue
            if kind in ("holdings", "pe_hist", "top10"):
                results[kind][key] = res
            else:
                results[kind] = res

    # ---- 3) 蛋卷历史（依赖当前估值列表给出 SH/SZ 前缀代码）----
    old_dj = (old or {}).get("danjuan") or {}
    old_dj_cur = old_dj.get("current") or {}
    dj_cur_res = results["dj_cur"]
    dj_carried = None
    if dj_cur_res is not None:
        dj_current = {c: v for c, v in (dj_cur_res.get("current") or {}).items() if c in needed_codes}
        dj_as_of = dj_cur_res.get("as_of")
    else:
        msg = failures.get(("dj_cur", None), "未知错误")
        dj_current = {c: dict(v) for c, v in old_dj_cur.items() if c in needed_codes}
        if dj_current:
            dj_carried = old_dj.get("carried_from") or old_dj.get("as_of")
            dj_as_of = old_dj.get("as_of")
            err("danjuan_current", "-", f"{msg}；沿用旧缓存（as_of {dj_as_of}）")
        else:
            dj_as_of = None
            err("danjuan_current", "-", msg)

    dj_targets = [(c, v.get("danjuan_code")) for c, v in dj_current.items() if v.get("danjuan_code")]
    dj_hist_res: dict[str, dict] = {"pe": {}, "pb": {}}
    dj_hist_fail: dict[tuple[str, str], str] = {}
    if dj_targets:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            futs = {}
            for c, full_code in dj_targets:
                futs[pool.submit(src.fetch_danjuan_history, "pe", full_code)] = ("pe", c)
                futs[pool.submit(src.fetch_danjuan_history, "pb", full_code)] = ("pb", c)
            for fut in as_completed(futs):
                kind, c = futs[fut]
                try:
                    dj_hist_res[kind][c] = fut.result()
                except Exception as exc:  # noqa: BLE001
                    dj_hist_fail[(kind, c)] = str(exc)

    def assemble_dj_hist(kind: str, source_name: str) -> dict:
        """组装蛋卷 PE/PB 历史：未覆盖 → 记 errors 不写；失败 → 沿用旧键并标 carried_from。"""
        old_part = old_dj.get(f"{kind}_history") or {}
        out: dict = {}
        for c, _ in dj_targets:
            if c in dj_hist_res[kind]:
                val = dj_hist_res[kind][c]
                if val is not None:
                    out[c] = val
                else:
                    err(source_name, c, "无数据（数据源未覆盖或接口参数失效）")
            else:
                msg = dj_hist_fail.get((kind, c), "未知错误")
                if old_part.get(c):
                    carried = dict(old_part[c])
                    carried["carried_from"] = old_part[c].get("carried_from") or old_part[c].get("as_of")
                    out[c] = carried
                    err(source_name, c, f"{msg}；沿用旧缓存（as_of {old_part[c].get('as_of')}）")
                else:
                    err(source_name, c, msg)
        return out

    dj_pe = assemble_dj_hist("pe", "danjuan_pe_history")
    dj_pb = assemble_dj_hist("pb", "danjuan_pb_history")

    # ---- 4) 中证数据组装 ----
    old_cs = (old or {}).get("csindex") or {}
    old_cs_val = old_cs.get("valuation")
    if results["cs_val"] is not None:
        cs_valuation = results["cs_val"]
    elif old_cs_val and old_cs_val.get("items"):
        cs_valuation = dict(old_cs_val)
        cs_valuation["carried_from"] = old_cs_val.get("as_of")
        err("csindex_valuation", "-", f"{failures.get(('cs_val', None), '未知错误')}；沿用旧缓存（as_of {old_cs_val.get('as_of')}）")
    else:
        cs_valuation = {"as_of": None, "items": []}
        err("csindex_valuation", "-", failures.get(("cs_val", None), "未知错误"))

    old_pe = old_cs.get("pe_history") or {}
    new_pe: dict = {}
    for ic in needed_codes:
        if ic in results["pe_hist"]:
            if results["pe_hist"][ic] is not None:
                new_pe[ic] = results["pe_hist"][ic]
            else:
                err("csindex_pe_history", ic, "data 为空（数据源未覆盖）")
        else:
            msg = failures.get(("pe_hist", ic), "未知错误")
            if old_pe.get(ic):
                carried = dict(old_pe[ic])
                carried["carried_from"] = old_pe[ic].get("carried_from") or old_pe[ic].get("as_of")
                new_pe[ic] = carried
                err("csindex_pe_history", ic, f"{msg}；沿用旧缓存（as_of {old_pe[ic].get('as_of')}）")
            else:
                err("csindex_pe_history", ic, msg)

    old_top = old_cs.get("top10") or {}
    new_top: dict = {}
    for ic in needed_codes:
        if ic in results["top10"]:
            if results["top10"][ic] is not None:
                new_top[ic] = results["top10"][ic]
            else:
                err("csindex_top10", ic, "weightList 为空（数据源未覆盖）")
        else:
            msg = failures.get(("top10", ic), "未知错误")
            if old_top.get(ic):
                carried = dict(old_top[ic])
                carried["carried_from"] = old_top[ic].get("carried_from") or old_top[ic].get("as_of")
                new_top[ic] = carried
                err("csindex_top10", ic, f"{msg}；沿用旧缓存（as_of {old_top[ic].get('as_of')}）")
            else:
                err("csindex_top10", ic, msg)

    # ---- 5) 基金重仓（t9 修复 F2：严格值域校验；本次失败/异常不得写成成功，旧缓存也要校验后才沿用）----
    old_hold = (old or {}).get("fund_holdings") or {}
    new_hold: dict = {}
    fresh_hold_codes: set[str] = set()  # 本次成功解析且通过值域校验的代码（摘要计数只算这些）
    for code in codes:
        old_item = old_hold.get(code)
        if old_item is not None:
            old_ok, old_reason = src.validate_fund_holdings(old_item)
        else:
            old_ok, old_reason = False, "无旧缓存"
        msg: str | None = None
        if code in results["holdings"]:
            item = results["holdings"][code]
            if item is not None:
                valid, reason = src.validate_fund_holdings(item)
                if valid:
                    new_hold[code] = item
                    fresh_hold_codes.add(code)
                    continue
                msg = f"解析结果值域校验失败：{reason}"
            else:
                msg = "未解析到季报前十大重仓（数据源未覆盖或无数据）"
        else:
            msg = failures.get(("holdings", code), "未知错误")
        # 走到这里说明本次没有有效结果：只沿用「值域校验通过」的旧缓存；坏旧缓存丢弃并记录原因
        if old_ok:
            carried = dict(old_item)
            carried["carried_from"] = old_item.get("carried_from") or old_item.get("report_date")
            new_hold[code] = carried
            err("eastmoney_f10_jjcc", code, f"{msg}；沿用旧缓存（报告期 {old_item.get('report_date')}）")
        else:
            extra = "" if old_item is None else f"；旧缓存同样无效已丢弃（{old_reason}）"
            err("eastmoney_f10_jjcc", code, msg + extra)

    # ---- 6) 国债 ----
    old_tr = (old or {}).get("treasury")
    tr_res = results["treasury"]
    tr_pages = None
    if tr_res is not None:
        treasury = {"as_of": tr_res["as_of"], "points": tr_res["points"]}
        tr_pages = tr_res.get("pages")
    elif old_tr and old_tr.get("points"):
        treasury = dict(old_tr)
        treasury["carried_from"] = old_tr.get("carried_from") or old_tr.get("as_of")
        err("treasury", "-", f"{failures.get(('treasury', None), '未知错误')}；沿用旧缓存（as_of {old_tr.get('as_of')}）")
    else:
        treasury = {"as_of": None, "points": []}
        err("treasury", "-", failures.get(("treasury", None), "未知错误"))

    # ---- 7) 组装并原子写缓存 ----
    danjuan_out: dict = {"as_of": dj_as_of, "current": dj_current, "pe_history": dj_pe, "pb_history": dj_pb}
    if dj_carried:
        danjuan_out["carried_from"] = dj_carried
    new_cache = {
        "schema_version": 1,
        "fetched_at": now,
        "config_fingerprint": lt.config_fingerprint([{"code": c, "index_code": ic} for c, ic in pairs]),
        "funds": funds_meta,
        "csindex": {"valuation": cs_valuation, "pe_history": new_pe, "top10": new_top},
        "danjuan": danjuan_out,
        "treasury": treasury,
        "fund_holdings": new_hold,
        "errors": errors,
    }
    _atomic_write_json(CACHE_PATH, new_cache)

    # ---- 8) 汇总摘要（写入刷新状态）----
    # 摘要里的「成功计数」只统计本次真正解析成功并通过校验的条目；沿用旧缓存/失败的不算成功（另见「失败 N 项」）
    meta_ok = len(fresh_meta_codes)

    def has_valuation(ic: str) -> bool:
        """该指数是否至少拿到 PE/PB/股息率之一（用于摘要里的估值覆盖计数）。"""
        for it in cs_valuation.get("items") or []:
            if lt.NAME_TO_CODE.get(it.get("indexName")) == ic and any(it.get(k) for k in ("peg", "pb", "dp")):
                return True
        if ic in new_pe:
            return True
        cur = dj_current.get(ic) or {}
        return any(cur.get(k) for k in ("pe", "pb", "yeild"))

    val_ok = sum(1 for ic in needed_codes if has_valuation(ic))
    top10_ok = sum(1 for ic in needed_codes if ic in new_top)
    hold_ok = len(fresh_hold_codes)
    if tr_pages:
        tr_part = f"国债 {tr_pages} 页"
    elif treasury.get("points"):
        tr_part = "国债沿用旧缓存"
    else:
        tr_part = "国债失败"
    message = (
        f"已刷新：基金元数据 {meta_ok}/{len(codes)}；估值 {val_ok}/{len(needed_codes)}；"
        f"成分权重 {top10_ok}/{len(needed_codes)}；基金重仓 {hold_ok}/{len(codes)}；{tr_part}"
    )
    if errors:
        message += f"；失败 {len(errors)} 项（已沿用旧缓存或标记缺口）"
    log(f"[done] {message}")
    return {"message": message, "errors": errors}


def main() -> int:
    """CLI 入口：退出码 0 表示成功/部分成功并已写缓存；非 0 表示配置错误、锁占用或写文件失败。"""
    t0 = time.time()
    print(f"[longterm_refresh] 开始刷新（{_now_iso()}）…", flush=True)
    status = run_refresh(log=lambda msg: print(msg, flush=True))
    print(f"[longterm_refresh] 结束：ok={status.get('ok')}，耗时 {time.time() - t0:.1f}s", flush=True)
    return 0 if status.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
