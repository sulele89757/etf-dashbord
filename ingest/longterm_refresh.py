"""长期持有参考台 · 外部数据缓存刷新（离线采集与页面「刷新」按钮共用同一实现）。

用法：
- CLI：python -m ingest.longterm_refresh
- 服务端：POST /api/longterm/refresh 在后台线程调用 run_refresh()（先持有文件锁）

行为约定（详见 docs/LONGTERM_SPEC.md §3.11、§4.3、§4.4 与 docs/REVIEW_FIX_SPEC.md §4）：
- 读取并校验 config/funds.json，只抓取配置涉及的基金代码与已纳入映射（mapping_mode 非 null）的指数；
- 并发 ≤4；单源/单键失败只影响该键：沿用旧缓存中同一分区/同一键的最近成功值并标 carried_from，
  旧缓存也没有则该键缺失（读取侧返回 null），绝不写入猜测值；失败逐项写入 errors（source/target/category/message/carried），
  合法未覆盖（如中证 PE history data=[]、top10 weightList=null、蛋卷历史数组=[]）写入 not_covered，不计失败；
- 摘要的成功计数只统计本次真正成功的条目，沿用旧缓存/失败/合法未覆盖都不计成功；存在任一失败项时 ok=false、partial=true；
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
STATUS_PATH_REF = None
LOCK_PATH = CACHE_PATH + ".lock"
LOCK_PATH_REF = None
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
        with open(STATUS_PATH_REF or STATUS_PATH, "r", encoding="utf-8") as fh:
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
        _atomic_write_json(STATUS_PATH_REF or STATUS_PATH, status)
    except OSError:
        pass


def acquire_file_lock():
    """获取刷新文件锁（O_CREAT|O_EXCL）；已被占用返回 None。

    锁文件 mtime 超过 LOCK_STALE_SECONDS 视为残留并清理后重试一次。
    """
    lock_path = LOCK_PATH_REF or LOCK_PATH
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(lock_path)
            except OSError:
                continue
            if age > LOCK_STALE_SECONDS:
                try:
                    os.remove(lock_path)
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
        os.remove(LOCK_PATH_REF or LOCK_PATH)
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
    """只读本地库取 etf_basic（名称/指数名）与 meta.index_map，供展示回退与指数解析。"""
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


# ---------------------------------------------------------------------------
# 旧缓存沿用/组装辅助
# ---------------------------------------------------------------------------

def _fresh_copy(value: dict) -> dict:
    """本次新鲜成功的数据复制一份并确保不残留旧 carried_from 标记（REVIEW_FIX_SPEC §4.1.5）。"""
    out = dict(value)
    out.pop("carried_from", None)
    return out


# 各源旧值的「原始时间」字段（REVIEW_FIX_SPEC §4.3）：沿用既有 carried_from 优先，保留最初成功时间
_OLD_TIME_KEY = {
    "funds": "fetched_at",
    "csindex.valuation": "as_of",
    "pe_history": "as_of",
    "top10": "as_of",
    "danjuan.current": "as_of",
    "danjuan.pe_history": "as_of",
    "danjuan.pb_history": "as_of",
    "fund_holdings": "report_date",
    "treasury": "as_of",
}


def _orig_time(old_obj: dict, kind: str) -> str | None:
    """旧对象的最初成功时间：old.carried_from 优先，否则取该源原始时间字段。"""
    if old_obj.get("carried_from"):
        return old_obj.get("carried_from")
    t = old_obj.get(_OLD_TIME_KEY[kind])
    if t:
        return t
    # 点位型对象缺 as_of 时回退最后一点的日期，避免沿用标记丢失原始时间
    pts = old_obj.get("points")
    if isinstance(pts, list) and pts and isinstance(pts[-1], (list, tuple)) and pts[-1]:
        d = pts[-1][0]
        if isinstance(d, str):
            return d
    return None


def _valid_points(obj, key: str = "points") -> bool:
    """逐键点位对象是否有效（dict 且 key 为非空数组）；坏旧缓存不得沿用。"""
    return isinstance(obj, dict) and isinstance(obj.get(key), list) and len(obj[key]) > 0


def _exc_category(exc) -> str:
    """取异常的 errors 分类；未知异常归 invalid_structure（不伪装成成功/未覆盖）。"""
    cat = getattr(exc, "category", None)
    return cat if isinstance(cat, str) and cat else "invalid_structure"


def run_refresh(lock_fd=None, log=None) -> dict:
    """执行一次刷新并返回状态字典（running/started_at/finished_at/ok/partial/cache_written/errors_count/message/cache_mtime）。

    lock_fd：调用方已持有的文件锁描述符（服务端后台线程用）；为 None 时自行加锁。
    语义（REVIEW_FIX_SPEC §4.4）：ok 仅表示「无失败项」；部分失败已原子写缓存时 ok=False、partial=True、
    cache_written=True、errors_count=len(errors)；致命失败 ok=False、partial=False、cache_written=False，旧缓存保持不变。
    """
    log = log or (lambda *args: None)
    if lock_fd is None:
        lock_fd = acquire_file_lock()
        if lock_fd is None:
            return {
                "running": False, "started_at": None, "finished_at": _now_iso(), "ok": False,
                "partial": False, "cache_written": False, "errors_count": 0,
                "message": "已有刷新任务在运行", "cache_mtime": cache_mtime_iso(), "busy": True,
            }
    started_at = _now_iso()
    status = {
        "running": True, "started_at": started_at, "finished_at": None, "ok": None,
        "partial": False, "cache_written": False, "errors_count": 0,
        "message": "正在刷新长期持有数据（基金元数据 / 估值 / 成分 / 持仓）…",
        "cache_mtime": cache_mtime_iso(),
    }
    _write_status(status)
    try:
        body = _refresh_body(log)
        errs = body.get("errors") or []
        # 部分失败：缓存已原子写入（失败键沿用旧值或标注缺口），但绝不能当成功
        status.update(
            running=False, finished_at=_now_iso(), ok=(len(errs) == 0), partial=bool(errs),
            cache_written=True, errors_count=len(errs), message=body["message"],
        )
    except Exception as exc:  # noqa: BLE001 - 任何失败都只影响缓存更新，不抛给调用方
        status.update(
            running=False, finished_at=_now_iso(), ok=False, partial=False, cache_written=False,
            errors_count=0, message=f"刷新失败：{exc}（旧缓存保留）",
        )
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
    old = _load_old_cache() or {}
    old_funds = old.get("funds") if isinstance(old.get("funds"), dict) else {}
    old_holdings = old.get("fund_holdings") if isinstance(old.get("fund_holdings"), dict) else {}
    errors: list[dict] = []
    not_covered: list[dict] = []

    def add_error(source: str, target: str, category: str, message: str, carried: bool = False) -> None:
        """记录一条失败（REVIEW_FIX_SPEC §4.3：source/target/category/message/carried）。"""
        errors.append({
            "source": source, "target": target, "category": category, "message": message,
            "carried": bool(carried),
        })

    def add_not_covered(source: str, target: str, reason: str) -> None:
        """记录合法未覆盖：不进 errors、不影响 ok、不沿用旧键。"""
        not_covered.append({"source": source, "target": target, "reason": reason})

    def exc_failure(exc) -> tuple[str, str]:
        """把异常转为 (category, message)。"""
        return _exc_category(exc), str(exc)

    local_basic, index_map = _local_basic_and_map()
    now = _now_iso()

    # ---- 1) 基金元数据：F10 基本概况（逐只隔离失败；只有有效简称+非空类型才采信）----
    basic_results: dict[str, dict | None] = {}
    basic_failures: dict[str, tuple[str, str]] = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = {pool.submit(src.fetch_fund_basic, code): code for code in codes}
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                basic_results[code] = fut.result()
            except Exception as exc:  # noqa: BLE001
                basic_results[code] = None
                basic_failures[code] = exc_failure(exc)

    meta_candidates = []
    fresh_meta_codes: set[str] = set()
    for f in cfg["funds"]:
        code = f["code"]
        fresh = basic_results.get(code)
        old_meta = old_funds.get(code) if isinstance(old_funds.get(code), dict) else None
        meta = None
        failure = None
        if code in basic_failures:
            failure = basic_failures[code]
        elif not isinstance(fresh, dict):
            failure = ("invalid_structure", "F10 基本概况抓取结果不是对象")
        else:
            raw_name, raw_type = fresh.get("name"), fresh.get("type")
            name_ok = isinstance(raw_name, str) and bool(raw_name.strip()) and raw_name.strip() != code
            type_ok = isinstance(raw_type, str) and bool(raw_type.strip()) and raw_type.strip() != "unknown"
            if name_ok and type_ok:
                meta = {"name": raw_name.strip(), "type": raw_type.strip(), "tracked_index_raw": fresh.get("tracked_index_raw"),
                        "fetched_at": now, "source_url": fresh.get("source_url")}
                fresh_meta_codes.add(code)
            else:
                failure = ("invalid_metadata", "F10 基本概况未解析出有效基金简称或类型")
        old_trusted = old_meta is not None and lt.metadata_trusted(code, old_meta)
        if failure is not None:
            if old_trusted:
                meta = dict(old_meta)
                meta["carried_from"] = _orig_time(old_meta, "funds")
                add_error("eastmoney_f10_jbgk", code, failure[0], failure[1] + "；无旧缓存可沿用", True)
            else:
                tail = "；旧缓存缺少有效基金简称或类型，已丢弃且无有效旧缓存可沿用" if old_meta is not None else "；无旧缓存可沿用"
                add_error("eastmoney_f10_jbgk", code, failure[0], failure[1] + tail, False)
                continue
        if meta is None:
            add_error("eastmoney_f10_jbgk", code, "invalid_metadata", "F10 基本概况未返回有效结果；无旧缓存可沿用", False)
            continue
        meta["_from_failure"] = failure is not None
        meta["_orig_time"] = _orig_time(meta, "funds")
        m = lt.resolve_fund_mapping(f, meta, code, (local_basic.get(code) or {}).get("index_name"), index_map)
        meta["index"], meta["index_code"] = m["index"], m["index_code"]
        meta_candidates.append((f, meta))
    # 刷新继承旧 F10 时必须先核对配置意图与当前支持规则，不能把仅展示的旧映射洗成新权威。
    # F10 沿用只依赖该基金配置意图和可信缓存；同只基金支持的指数随注册表，无须拿旧显示文本猜测。
    choices = {f["code"]: lt.resolve_fund_mapping(f, None, f["code"], None, {}) for f in cfg["funds"]}

    # 一次有效映射既决定本次取数范围，也决定指纹；不要再次用展示指数或单独解析覆盖有效结果。
    # 刷新侧 F10 字典是权威快照；支持判断统一委托 resolve_fund_mapping，不另写映射规则。
    raw_meta = {f["code"]: meta for f, meta in meta_candidates}
    # 先统一本轮可沿用的 F10 快照；指数请求、旧值裁剪和指纹共用权威元数据。
    local = {"etf_basic": local_basic, "index_map": index_map}
    plan_cache = {"funds": {code: meta for code, meta in raw_meta.items()
                            if code in choices and lt.metadata_trusted(code, meta)}}
    mapping_plan = lt._finance_mapping_plan(cfg, plan_cache, local)
    needed_codes = list(dict.fromkeys(item["index_code"] for item in mapping_plan if item["index_code"] is not None))
    # 当前有效/仍支持的预算不把不能沿用的失败旧读取写进当前资格。
    active_codes = {item["code"] for item in mapping_plan if item["mapping_mode"] is not None}
    # 元数据字典保留可信项的展示码（如手动未支持指数）供诊断；匹配与归集只用 mapping_plan。
    funds_meta = {f["code"]: meta for f, meta in meta_candidates if lt.metadata_trusted(f["code"], meta)}
    for item in mapping_plan:
        code = item["code"]
        meta = funds_meta.get(code)
        if meta is None:
            continue
        flags = meta.pop("_fund_failure", None)
        failed = meta.pop("_from_failure", False)
        if failed:
            flags = next((e for e in errors if e["source"] == "eastmoney_f10_jbgk" and e["target"] == code), None)
            orig = meta.pop("_orig_time", None)
            for cached in errors:
                if cached is flags:
                    cached["carried"] = True
                    cached["message"] = f"F10 源失败；{'沿用旧缓存' if orig else '旧缓存不可用'}（fetched_at {orig}）"
            continue
        meta.pop("_orig_time", None)
        if item["resolution"]["metadata_valid"] and item["resolution"]["index_fund"] and item["resolution"]["index_code"] is None:
            add_error("eastmoney_f10_jbgk", code, "unresolved_index",
                      f"跟踪指数未识别（原文：{meta.get('tracked_index_raw')!r}）；未纳入任何聚合", False)
    log(f"[plan] 基金 {len(codes)} 只；待抓取指数 {len(needed_codes)} 个：{', '.join(needed_codes) or '无'}")

    # ---- 2) 指数级数据 + 基金重仓 + 国债（并发 ≤4；结果保留 成功/合法未覆盖/失败 三态）----
    results: dict[tuple[str, str | None], tuple[str, object]] = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs: dict = {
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
            key = futs[fut]
            try:
                results[key] = ("ok", fut.result())
            except Exception as exc:  # noqa: BLE001
                results[key] = ("err", exc)

    def result_status(key) -> tuple[str, object]:
        """取 (状态, 值/异常)；未提交的键视为失败（避免静默成功）。"""
        return results.get(key, ("err", RuntimeError("任务未执行")))

    # ---- 3) 蛋卷当前：整分区源；失败按旧缓存保留（仅所需代码），成功但缺所需代码记未覆盖 ----
    # 不再用的旧读数清掉本轮回填标记，确保缓存中只有真正可用的旧项。
    old_dj = old.get("danjuan") if isinstance(old.get("danjuan"), dict) else {}
    old_dj_cur = old_dj.get("current") if isinstance(old_dj.get("current"), dict) else {}
    dj_st, dj_val = result_status(("dj_cur", None))
    dj_cur_fresh = False
    dj_carried: str | None = None
    dj_current: dict = {}
    dj_as_of = None
    if (dj_st == "ok" and isinstance(dj_val, dict) and isinstance(dj_val.get("current"), dict)
            and isinstance(dj_val.get("as_of"), str) and dj_val.get("as_of")):
        dj_cur_fresh = True
        dj_as_of = dj_val.get("as_of")
        resp_current = dj_val["current"]
        for c in needed_codes:
            if isinstance(resp_current.get(c), dict):
                dj_current[c] = _fresh_copy(resp_current[c])
            else:
                # 已收到覆盖响应：即使旧库有此项，也不沿用，按实测未覆盖留缺口。
                add_not_covered("danjuan_current", c, "响应整体有效（result_code=0）但未包含该指数代码")
    else:
        if dj_st == "err":
            cat, msg = exc_failure(dj_val)
        else:
            cat, msg = "invalid_value", "蛋卷当前估值响应结构无效或缺少 as_of/current"
        old_subset = {c: dict(old_dj_cur[c]) for c in needed_codes
                      if isinstance(old_dj_cur.get(c), dict)
                      and isinstance(old_dj_cur[c].get("as_of"), str) and old_dj_cur[c].get("as_of")}
        old_orig = _orig_time(old_dj, "danjuan.current") if old_dj else None
        if old_subset and old_orig:
            dj_current = old_subset
            dj_as_of = old_dj.get("as_of")
            dj_carried = old_orig
            for c in old_subset:
                dj_current[c]["_retry_carry"] = old_orig
        if old_subset and old_orig:
            add_error("danjuan_current", "-", cat, f"{msg}；沿用旧缓存（as_of {old_orig}）", True)
        else:
            add_error("danjuan_current", "-", cat, msg + "；无旧缓存可沿用", False)

    # ---- 4) 蛋卷 PE/PB 历史（依赖当前估值列表给出 SH/SZ 前缀代码；逐键隔离）----
    # 有当前成功估值时不重抓历史；只有源失败或当前读数字段仍缺失才用旧历史并计 carried。
    dj_targets = [(c, v.get("danjuan_code")) for c, v in dj_current.items()
                  if isinstance(v, dict) and v.get("danjuan_code")]
    dj_hist: dict[tuple[str, str], tuple[str, object]] = {}
    if dj_targets:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            futs_h: dict = {}
            for c, full_code in dj_targets:
                futs_h[pool.submit(src.fetch_danjuan_history, "pe", full_code)] = ("pe", c)
                futs_h[pool.submit(src.fetch_danjuan_history, "pb", full_code)] = ("pb", c)
            for fut in as_completed(futs_h):
                key = futs_h[fut]
                try:
                    dj_hist[key] = ("ok", fut.result())
                except Exception as exc:  # noqa: BLE001
                    dj_hist[key] = ("err", exc)

    def assemble_dj_hist(kind: str, source_name: str) -> dict:
        """组装蛋卷 PE/PB 历史：[] 为合法未覆盖（不写键不沿用）；失败沿用旧键并标 carried_from。"""
        old_part = old_dj.get(f"{kind}_history") if isinstance(old_dj.get(f"{kind}_history"), dict) else {}
        out: dict = {}
        for c, _ in dj_targets:
            st, val = dj_hist.get((kind, c), ("err", RuntimeError("任务未执行")))
            if st == "ok" and (val is None or (isinstance(val, dict) and not val.get("points"))):
                add_not_covered(source_name, c, "result_code=0 且对应历史数组为空（数据源明确未覆盖）")
                continue
            failure: tuple[str, str] | None = None
            if st == "err":
                failure = exc_failure(val)
            elif not (isinstance(val, dict) and isinstance(val.get("points"), list) and val["points"]):
                failure = ("invalid_value", f"蛋卷 {kind} 历史返回结构无效")
            if failure is None:
                out[c] = _fresh_copy(val)
                continue
            cat, msg = failure
            old_item = old_part.get(c)
            if _valid_points(old_item):
                carried = dict(old_item)
                orig = _orig_time(old_item, f"danjuan.{kind}_history")
                carried["carried_from"] = orig
                out[c] = carried
                add_error(source_name, c, cat, f"{msg}；沿用旧缓存（as_of {orig}）", True)
            else:
                add_error(source_name, c, cat, msg + "；无旧缓存可沿用", False)
        return out

    dj_pe = assemble_dj_hist("pe", "danjuan_pe_history")
    dj_pb = assemble_dj_hist("pb", "danjuan_pb_history")

    # ---- 5) 中证数据组装：整分区（估值快照）+ 逐键（PE 历史 / top10）----
    old_cs = old.get("csindex") if isinstance(old.get("csindex"), dict) else {}
    old_cs_val = old_cs.get("valuation")
    cs_st, cs_val = result_status(("cs_val", None))
    cs_val_fresh_ok = bool(
        cs_st == "ok" and isinstance(cs_val, dict) and isinstance(cs_val.get("items"), list)
        and isinstance(cs_val.get("as_of"), str) and cs_val.get("as_of")
    )
    if cs_val_fresh_ok:
        cs_valuation = _fresh_copy(cs_val)
        # 快照整体成功但未列出某所需指数：属于该指数的覆盖缺口（记 not_covered，不算失败、不沿用旧值）
        listed_codes = {
            lt.NAME_TO_CODE.get(it.get("indexName"))
            for it in cs_valuation.get("items") or [] if isinstance(it, dict)
        }
        for ic in needed_codes:
            if ic not in listed_codes:
                add_not_covered("csindex_valuation", ic, "成功估值快照未列出该指数（数据源覆盖缺口）")
    else:
        if cs_st == "err":
            cat, msg = exc_failure(cs_val)
        else:
            cat, msg = "invalid_value", "中证估值快照响应结构无效或缺少 as_of/items"
        if isinstance(old_cs_val, dict) and isinstance(old_cs_val.get("items"), list) and old_cs_val["items"]:
            carried = dict(old_cs_val)
            orig = _orig_time(old_cs_val, "csindex.valuation")
            carried["carried_from"] = orig
            cs_valuation = carried
            add_error("csindex_valuation", "-", cat, f"{msg}；沿用旧缓存（as_of {orig}）", True)
        else:
            cs_valuation = {"as_of": None, "items": []}
            add_error("csindex_valuation", "-", cat, msg + "；无旧缓存可沿用", False)

    old_pe = old_cs.get("pe_history") if isinstance(old_cs.get("pe_history"), dict) else {}
    new_pe: dict = {}
    pe_fresh_ok: set[str] = set()
    for ic in needed_codes:
        st, val = result_status(("pe_hist", ic))
        if st == "ok" and (val is None or (isinstance(val, dict) and not val.get("points"))):
            add_not_covered("csindex_pe_history", ic, "code=200 且 data=[]（数据源明确未覆盖）")
            continue
        failure = None
        if st == "err":
            failure = exc_failure(val)
        elif not (isinstance(val, dict) and isinstance(val.get("points"), list) and val["points"]):
            failure = ("invalid_value", f"中证 PE 历史返回结构无效（indexCode={ic}）")
        if failure is None:
            new_pe[ic] = _fresh_copy(val)
            pe_fresh_ok.add(ic)
            continue
        cat, msg = failure
        old_item = old_pe.get(ic)
        if _valid_points(old_item):
            carried = dict(old_item)
            orig = _orig_time(old_item, "pe_history")
            carried["carried_from"] = orig
            new_pe[ic] = carried
            add_error("csindex_pe_history", ic, cat, f"{msg}；沿用旧缓存（as_of {orig}）", True)
        else:
            add_error("csindex_pe_history", ic, cat, msg + "；无旧缓存可沿用", False)

    old_top = old_cs.get("top10") if isinstance(old_cs.get("top10"), dict) else {}
    new_top: dict = {}
    top_fresh_ok: set[str] = set()
    for ic in needed_codes:
        st, val = result_status(("top10", ic))
        if st == "ok" and (val is None or (isinstance(val, dict) and not val.get("stocks"))):
            add_not_covered("csindex_top10", ic, "code=200 且 weightList 为 null/空（数据源明确未覆盖）")
            continue
        failure = None
        if st == "err":
            failure = exc_failure(val)
        elif not (isinstance(val, dict) and isinstance(val.get("stocks"), list) and val["stocks"]):
            failure = ("invalid_value", f"中证 top10 返回结构无效（indexCode={ic}）")
        if failure is None:
            new_top[ic] = _fresh_copy(val)
            top_fresh_ok.add(ic)
            continue
        cat, msg = failure
        old_item = old_top.get(ic)
        if isinstance(old_item, dict) and isinstance(old_item.get("stocks"), list) and old_item["stocks"]:
            carried = dict(old_item)
            orig = _orig_time(old_item, "top10")
            carried["carried_from"] = orig
            new_top[ic] = carried
            add_error("csindex_top10", ic, cat, f"{msg}；沿用旧缓存（as_of {orig}）", True)
        else:
            add_error("csindex_top10", ic, cat, msg + "；无旧缓存可沿用", False)

    # ---- 6) 基金重仓（严格值域校验；本次失败不得写成成功，旧缓存通过校验才沿用）----
    old_hold = old.get("fund_holdings") if isinstance(old.get("fund_holdings"), dict) else {}
    new_hold: dict = {}
    fresh_hold_codes: set[str] = set()
    for code in codes:
        if code not in active_codes:
            # 未纳入有效计划的基金既不读取旧重仓沿用，也不接受抓取器返回值或计入成功/错误。
            continue
        old_item = old_hold.get(code)
        if old_item is not None:
            old_ok, old_reason = src.validate_fund_holdings(old_item)
        else:
            old_ok, old_reason = False, "无旧缓存"
        st, val = result_status(("holdings", code))
        if st == "ok" and val is None:
            # 合法未覆盖：当年与上一年均无「股票投资明细」数据块；不写键、不沿用旧键、不计成功
            add_not_covered("eastmoney_f10_jjcc", code, "当年与上一年均无股票投资明细数据块（数据源明确未覆盖）")
            continue
        failure: tuple[str, str] | None = None
        if st == "err":
            failure = exc_failure(val)
        elif not isinstance(val, dict):
            failure = ("invalid_value", "F10 季报持仓抓取结果不是对象")
        else:
            valid, reason = src.validate_fund_holdings(val)
            if valid:
                new_hold[code] = _fresh_copy(val)
                fresh_hold_codes.add(code)
                continue
            failure = ("invalid_value", f"解析结果值域校验失败：{reason}")
        cat, msg = failure
        if old_ok:
            carried = dict(old_item)
            orig = _orig_time(old_item, "fund_holdings")
            carried["carried_from"] = orig
            new_hold[code] = carried
            add_error("eastmoney_f10_jjcc", code, cat, f"{msg}；沿用旧缓存（报告期 {orig}）", True)
        else:
            extra = "" if old_item is None else f"；旧缓存同样无效已丢弃（{old_reason}）"
            tail = "；无旧缓存可沿用" if old_item is None else ""
            add_error("eastmoney_f10_jjcc", code, cat, msg + extra + tail, False)

    # ---- 7) 国债（整分区；任一分页失败即整源失败，不返回残缺序列）----
    old_tr = old.get("treasury") if isinstance(old.get("treasury"), dict) else {}
    tr_st, tr_val = result_status(("treasury", None))
    tr_fresh = False
    tr_carried = False
    tr_pages = None
    if (tr_st == "ok" and isinstance(tr_val, dict) and isinstance(tr_val.get("points"), list)
            and tr_val["points"] and isinstance(tr_val.get("as_of"), str) and tr_val.get("as_of")):
        tr_fresh = True
        treasury = {"as_of": tr_val.get("as_of"), "points": tr_val.get("points")}
        tr_pages = tr_val.get("pages")
    else:
        if tr_st == "err":
            cat, msg = exc_failure(tr_val)
        else:
            cat, msg = "invalid_value", "国债收益率响应结构无效或缺少有效数据点"
        if isinstance(old_tr, dict) and isinstance(old_tr.get("points"), list) and old_tr["points"]:
            carried = dict(old_tr)
            orig = _orig_time(old_tr, "treasury")
            carried["carried_from"] = orig
            treasury = carried
            tr_carried = True
            add_error("treasury", "-", cat, f"{msg}；沿用旧缓存（as_of {orig}）", True)
        else:
            treasury = {"as_of": None, "points": []}
            add_error("treasury", "-", cat, msg + "；无旧缓存可沿用", False)

    # ---- 8) 汇总摘要（成功计数只统计本次真正成功的条目；先算摘要再原子写缓存）----
    meta_ok = len(fresh_meta_codes)

    def index_has_fresh_valuation(ic: str) -> bool:
        """该指数本次是否至少拿到一个可用估值字段（PE/PB/股息率）；沿用旧值/未覆盖都不算。"""
        if cs_val_fresh_ok:
            for it in cs_valuation.get("items") or []:
                if isinstance(it, dict) and lt.NAME_TO_CODE.get(it.get("indexName")) == ic and any(
                    isinstance(it.get(k), (int, float)) and not isinstance(it.get(k), bool) and it.get(k) > 0
                    for k in ("peg", "pb", "dp")
                ):
                    return True
        if ic in pe_fresh_ok:
            return True
        if dj_cur_fresh:
            cur = dj_current.get(ic) or {}
            if any(isinstance(cur.get(k), (int, float)) and not isinstance(cur.get(k), bool) and cur.get(k) > 0
                   for k in ("pe", "pb", "yeild")):
                return True
        return False

    # 本轮新已尝试沿用的旧值不计成功；整源失败时保留的整块旧估值、旧合并快照都不冒充新鲜结果。
    def index_has_fresh_valuation(ic: str) -> bool:
        if cs_val_fresh_ok:
            for it in cs_valuation.get("items") or []:
                if isinstance(it, dict) and lt.NAME_TO_CODE.get(it.get("indexName")) == ic and any(
                    isinstance(it.get(k), (int, float)) and not isinstance(it.get(k), bool) and it.get(k) > 0
                    for k in ("peg", "pb", "dp")
                ):
                    return True
        if ic in pe_fresh_ok:
            return True
        if ic in needed_codes and dj_cur_fresh:
            cur = dj_current.get(ic) or {}
            if "_retry_carry" not in cur and not cur.get("carried_from") and any(
                    isinstance(cur.get(k), (int, float)) and not isinstance(cur.get(k), bool) and cur.get(k) > 0
                    for k in ("pe", "pb", "yeild")):
                return True
        return False

    val_ok = sum(1 for ic in needed_codes if index_has_fresh_valuation(ic))
    top10_ok = len(top_fresh_ok)
    hold_ok = len(fresh_hold_codes)
    if tr_fresh:
        tr_part = f"国债 {tr_pages} 页" if isinstance(tr_pages, int) and not isinstance(tr_pages, bool) and tr_pages > 0 else "国债已刷新"
    elif tr_carried:
        tr_part = "国债沿用旧缓存（未计成功）"
    else:
        tr_part = "国债失败"
    counts = (
        f"基金元数据 {meta_ok}/{len(codes)}；估值 {val_ok}/{len(needed_codes)}；"
        f"成分权重 {top10_ok}/{len(needed_codes)}；基金重仓 {hold_ok}/{len(codes)}；{tr_part}"
    )
    if errors:
        message = f"已刷新（部分源失败，旧缓存已保留或缺口已标注）：{counts}；失败 {len(errors)} 项"
    else:
        message = f"已刷新：{counts}"

    # ---- 9) 组装并原子写缓存（仅组装完成后 .tmp + os.replace；失败由 run_refresh 记致命失败）----
    danjuan_out: dict = {"as_of": dj_as_of, "current": dj_current, "pe_history": dj_pe, "pb_history": dj_pb}
    if dj_cur_fresh:
        for item in dj_current.values():
            if isinstance(item, dict) and "_retry_carry" in item:
                item["carried_from"] = item.pop("_retry_carry")
    if dj_carried:
        danjuan_out["carried_from"] = dj_carried
    # 契约以本次刷新实际取得的源键和错误为计数口径；继续保留的旧分区仍保留原时点。
    for vals in (dj_current, dj_pe, dj_pb, new_pe, new_top, new_hold):
        for item in vals.values():
            if isinstance(item, dict):
                item.pop("_retry_carry", None)
    cs_valuation.pop("_retry_carry", None)
    new_cache = {
        "schema_version": lt.CACHE_SCHEMA_VERSION,
        "fetched_at": now,
        "config_fingerprint": lt.config_fingerprint({**cfg, "mapping_plan": mapping_plan}),
        "funds": funds_meta,
        "csindex": {"valuation": cs_valuation, "pe_history": new_pe, "top10": new_top},
        "danjuan": danjuan_out,
        "treasury": treasury,
        "fund_holdings": new_hold,
        "errors": errors,
        "not_covered": not_covered,
    }
    if dj_cur_fresh:
        for c, obj in dj_current.items():
            if c in resp_current:
                obj.pop("carried_from", None)
            elif obj.get("carried_from"):
                obj["as_of"] = obj["carried_from"]
    _atomic_write_json(CACHE_PATH, new_cache)
    log(f"[done] {message}")
    return {"message": message, "errors": errors}


def main() -> int:
    """CLI 入口：退出码 0 仅全量成功（ok=true）；部分失败或致命失败退出码 1（摘要仍打印，errors 已写入缓存）。"""
    t0 = time.time()
    print(f"[longterm_refresh] 开始刷新（{_now_iso()}）…", flush=True)
    status = run_refresh(log=lambda msg: print(msg, flush=True))
    print(f"[longterm_refresh] 结束：ok={status.get('ok')}，partial={status.get('partial')}，耗时 {time.time() - t0:.1f}s", flush=True)
    return 0 if status.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
