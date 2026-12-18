"""长期持有台持仓编辑接口回归（REVIEW_FIX2_SPEC §1/§2/§3/§6/§7）。

运行：python scripts/test_longterm_editor.py
全部数据为临时目录内的合成夹具：不读取真实 data/longterm_market.json、data/dashboard.db 或用户 config；
不访问外网、不启动真实刷新线程、不写生产库。
"""
from __future__ import annotations

import copy
import contextlib
import json
import os
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402
from server import longterm as lt  # noqa: E402
from server.app import app  # noqa: E402
from ingest import longterm_refresh as rf  # noqa: E402
from ingest.longterm_sources import SourceError  # noqa: E402

PASSED = 0
FAILED = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print(f"PASS  {name}")
    else:
        FAILED += 1
        print(f"FAIL  {name} {detail}")


def synth_cache(fetched_at: str = "2026-12-16T12:00:00+08:00") -> dict:
    """合成 F10 元数据缓存：指数型（自动可识别 000300 / 000905）+ 可信主动基金 110022（无跟踪指数）。"""
    return {
        "schema_version": 1, "fetched_at": fetched_at, "config_fingerprint": "synthetic",
        "funds": {
            "110020": {"name": "易方达沪深300ETF联接A", "type": "指数型-股票", "tracked_index_raw": "沪深300指数",
                       "index": "沪深300", "index_code": "000300", "fetched_at": fetched_at},
            "000478": {"name": "建信中证500指数增强A", "type": "指数型-股票", "tracked_index_raw": "中证500指数",
                       "index": "中证500", "index_code": "000905", "fetched_at": fetched_at},
            "110022": {"name": "易方达消费行业股票A", "type": "股票型", "tracked_index_raw": None,
                       "index": None, "index_code": None, "fetched_at": fetched_at},
        },
        "csindex": {"valuation": {"as_of": "2026-12-15", "items": [
            {"indexName": "沪深300", "pe": 11.0, "peg": 10.0, "pb": 1.0, "dp": 2.0, "tradeDate": "2026-12-15"}]},
            "pe_history": {}, "top10": {}},
        "danjuan": {"as_of": "2026-12-15", "current": {}, "pe_history": {}, "pb_history": {}},
        "treasury": {"as_of": "2026-12-15", "points": []},
        "fund_holdings": {}, "errors": [],
    }


def _loopback_asgi(app_obj, peer: str = "127.0.0.1"):
    """包装 ASGI：把真实对端地址设为指定回环/非回环地址（模拟不同来源 TCP 连接，不改请求头）。"""
    async def wrapped(scope, receive, send):
        if scope.get("type") == "http":
            scope = {**scope, "client": (peer, 50000)}
        await app_obj(scope, receive, send)
    return wrapped


def _wait_refresh_done(done: threading.Event) -> None:
    """等待桩刷新线程结束并复位进程内刷新状态，避免跨场景串扰。"""
    done.wait(5)
    done.clear()


@contextlib.contextmanager
def _stubbed_watchlist(saved: list[dict]):
    """隔离 watchlist POST 的外部依赖，记录保存项并在异常时恢复原函数。"""
    import server.app as app_module
    names = (
        (app_module.watchlist_mod, "validate_items"),
        (app_module.watchlist_mod, "save_watchlist"),
        (app_module, "_start_rebuild"),
        (app_module, "fetch_snapshot"),
    )
    original = [getattr(module, name) for module, name in names]
    stubs = (
        lambda items: [{**dict(x), "tcode": "sh" + x["code"]} for x in items],
        lambda items: saved.append(list(items)) or list(items),
        lambda: False,
        lambda tcodes: {t: {"name": "桩ETF"} for t in tcodes},
    )
    try:
        for (module, name), stub in zip(names, stubs):
            setattr(module, name, stub)
        yield
    finally:
        for (module, name), func in zip(names, original):
            setattr(module, name, func)


def _client(peer: str, host: str) -> TestClient:
    return TestClient(_loopback_asgi(app, peer), base_url=f"http://{host}:8770")


def main() -> int:
    global PASSED, FAILED
    saved_env = {k: os.environ.get(k) for k in (
        "LONGTERM_WRITE_POLICY", "LONGTERM_WRITE_PASSWORD", "LONGTERM_PROXY_TOKEN", "LONGTERM_TRUSTED_PROXY_IPS")}
    orig = {k: getattr(lt, k) for k in ("CONFIG_PATH", "MARKET_CACHE_PATH", "QUANT_CONFIG_PATH", "DB_PATH")}
    orig_fetch = lt.fetch_fund_basic
    orig_run_refresh = rf.run_refresh
    with tempfile.TemporaryDirectory(prefix="lt-editor-") as tmp:
        config_path = os.path.join(tmp, "funds.json")
        cache_path = os.path.join(tmp, "longterm_market.json")
        quant_path = os.path.join(tmp, "quant_config.json")
        db_path = os.path.join(tmp, "none.db")  # 不存在的本地库：只读加载降级为空数据，不触碰真实库
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(synth_cache(), fh, ensure_ascii=False)
        with open(quant_path, "w", encoding="utf-8") as fh:
            json.dump({"topup_threshold": 4.5, "topup_excluded_periods": []}, fh)
        lt.CONFIG_PATH, lt.MARKET_CACHE_PATH, lt.QUANT_CONFIG_PATH, lt.DB_PATH = config_path, cache_path, quant_path, db_path
        rf.CACHE_PATH, rf.STATUS_PATH, rf.LOCK_PATH = cache_path, os.path.join(tmp, "status.json"), os.path.join(tmp, "refresh.lock")
        lt.clear_overview_cache()
        lt.clear_write_sessions()
        os.environ["LONGTERM_WRITE_POLICY"] = "local"
        for k in ("LONGTERM_WRITE_PASSWORD", "LONGTERM_PROXY_TOKEN", "LONGTERM_TRUSTED_PROXY_IPS"):
            os.environ.pop(k, None)
        refresh_calls: list[str] = []
        refresh_done = threading.Event()
        # 刷新状态是长期台模块级变量：每个门禁用例前复位，避免前一次后台线程的收尾覆盖本次 running/started

        def fake_refresh(lock_fd=None, log=None):
            # 桩源：不联网、不写缓存，只记录是否被调用
            refresh_calls.append("called")
            if lock_fd is not None:
                rf.release_file_lock(lock_fd)
            refresh_done.set()
            return {"running": False, "ok": True, "finished_at": lt._now_iso(), "message": "合成桩刷新"}

        rf.run_refresh = fake_refresh
        lt.refresh_mod.run_refresh = fake_refresh
        try:
            client = TestClient(app)  # 默认 peer=testclient：非回环 → 写操作应被 local 策略拒绝
            loop = _client("127.0.0.1", "127.0.0.1")

            # ===== 1) GET：缺失配置稳定修订号 / 空配置区分 / 索引 / 自动解析派生 =====
            r = loop.get("/api/longterm/config")
            j = r.json()
            check("空配置 GET 200", r.status_code == 200, str(r.status_code))
            check("缺失配置 funds=[]/version=1 且无 policy 键", j.get("config") == {"version": 1, "funds": []}, str(j))
            check("缺失配置返回固定修订号与 ETag", j.get("config_revision") == lt.MISSING_CONFIG_REVISION
                  and r.headers.get("etag") == f'"{lt.MISSING_CONFIG_REVISION}"', str(j.get("config_revision")))
            check("返回 13 个支持指数", len(j.get("indexes") or []) == 13, str(len(j.get("indexes") or [])))
            rev0 = j["config_revision"]
            # 缺失配置保存必须带 token；不带一律 409，不建文件
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "weight": 100}]})
            check("缺 config_revision/If-Match → 409 CONFIG_REVISION_REQUIRED", r.status_code == 409
                  and r.json()["error"]["code"] == "CONFIG_REVISION_REQUIRED" and r.json()["reason"] == "missing"
                  and r.json()["config_revision"] == rev0
                  and not os.path.exists(config_path), str(r.status_code) + r.text[:160])
            # 显式写入空配置文件：token 与缺失态不同
            with open(config_path, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "funds": []}, fh)
            r = loop.get("/api/longterm/config")
            rev_empty = r.json()["config_revision"]
            check("已有空配置与缺失配置 token 不同", rev_empty != rev0 and rev_empty.startswith("cfg-v1:"), str(rev_empty))
            os.remove(config_path)
            r = loop.get("/api/longterm/config")
            check("缺失→存在→缺失 token 稳定", r.json()["config_revision"] == rev0)

            # ===== 2) 查询：指数基金 / 主动基金 / 无效元数据 / 代码格式 / 上游失败 =====
            def fake_fetch(code: str) -> dict:
                if code == "110020":
                    return {"name": "易方达沪深300ETF联接A", "type": "指数型-股票", "tracked_index_raw": "沪深300指数"}
                if code == "000478":
                    return {"name": "建信中证500指数增强A", "type": "指数型-股票", "tracked_index_raw": "中证500指数"}
                if code == "110022":
                    return {"name": "易方达消费行业股票A", "type": "股票型", "tracked_index_raw": None}
                if code == "999999":
                    return {"name": None, "type": "货币型", "tracked_index_raw": None}
                if code == "510300":
                    raise SourceError("mock upstream unavailable", category="rate_limited")
                return {"name": None, "type": None, "tracked_index_raw": None}

            lt.fetch_fund_basic = fake_fetch
            r = loop.get("/api/longterm/fund_lookup?code=110020")
            j = r.json()
            check("F10 指数联接查询 200/auto index", r.status_code == 200 and j.get("index_code") == "000300"
                  and j.get("kind") == "index" and j.get("name") == "易方达沪深300ETF联接A", str(j))
            r = loop.get("/api/longterm/fund_lookup?code=000478")
            j = r.json()
            check("F10 指数增强查询自动映射中证500", r.status_code == 200 and j.get("index_code") == "000905", str(j))
            r = loop.get("/api/longterm/fund_lookup?code=110022")
            j = r.json()
            check("F10 主动基金返回 active 且无自动指数", r.status_code == 200 and j.get("kind") == "active"
                  and j.get("index_code") is None, str(j))
            r = loop.get("/api/longterm/fund_lookup?code=999999")
            check("无有效简称/类型返回 404", r.status_code == 404, str(r.status_code) + " " + r.text[:120])
            r = loop.get("/api/longterm/fund_lookup?code=abc")
            check("非法基金代码 400", r.status_code == 400, str(r.status_code))
            r = loop.get("/api/longterm/fund_lookup?code=510300")
            check("上游失败返回 502", r.status_code == 502, str(r.status_code))

            # ===== 3) 首次保存：If-Match 强/弱引号；policy 保留；未知字段剥除 =====
            payload = {
                "version": 1,
                "funds": [
                    {"code": "110020", "name": "易方达沪深300ETF联接A", "weight": 70, "_junk": 1},
                    {"code": "000478", "weight": 30}
                ],
                "policy": {"targets": {"000300": 60, "000905": 40}, "deviation_pp": 5, "drawdown_review_pct": 15},
                "unknown_top": True,
            }
            r = loop.put("/api/longterm/config", json=payload, headers={"If-Match": f'W/"{rev0}"'})
            j = r.json()
            check("PUT 合法配置 200（If-Match 弱 ETag）", r.status_code == 200 and j.get("ok") is True, str(r.status_code) + " " + r.text[:160])
            saved = json.loads(open(config_path, encoding="utf-8").read())
            check("写入仅保留声明字段并带换行", "unknown_top" not in saved and all("_junk" not in x for x in saved["funds"])
                  and open(config_path, "rb").read().endswith(b"\n"), str(saved))
            check("policy 完整保留", saved["policy"] == {"targets": {"000300": 60, "000905": 40},
                                                         "deviation_pp": 5, "drawdown_review_pct": 15}, str(saved.get("policy")))
            check("无临时文件残留", not os.path.exists(config_path + ".tmp"))
            rev1 = j["config_revision"]
            check("PUT 响应修订号=新文件内容摘要且与 ETag 一致", rev1 == lt.config_revision_of(open(config_path, "rb").read())
                  and rev1 != rev0 and r.headers.get("etag") == f'"{rev1}"', str(rev1))

            r = loop.get("/api/longterm/config")
            j = r.json()
            check("GET 回读一致", r.status_code == 200 and j["config"]["funds"][0]["weight"] == 70.0
                  and j["config"]["funds"][0]["name"] == "易方达沪深300ETF联接A" and j["config_revision"] == rev1, str(j.get("config")))
            check("E1 自动基金保存后不固化指数字段", "index" not in j["config"]["funds"][0] and "index_code" not in j["config"]["funds"][0], str(j["config"]["funds"]))
            res = {x["code"]: x for x in j["resolution"]}
            check("GET resolution 给自动解析派生（只读，不入草稿）", res["110020"]["index_code"] == "000300"
                  and res["110020"]["mapping_mode"] == "tracked_index" and res["000478"]["index_code"] == "000905", str(res))

            r = loop.get("/api/longterm/overview")
            j = r.json()
            check("保存后 overview ready 且只含新两只", r.status_code == 200 and j.get("state") == "ready"
                  and [f["code"] for f in j.get("funds") or []] == ["110020", "000478"], str(r.status_code))
            check("overview policy 为新目标", (j.get("config") or {}).get("policy", {}).get("deviation_pp") == 5.0)
            check("overview 携带与 GET 相同的 config_revision", j.get("config_revision") == rev1 and j["config"]["config_revision"] == rev1)
            check("judgment 存在", isinstance(j.get("judgment"), dict))

            # ===== 4) 校验失败 422：旧文件与修订号不变，无临时文件；body 带旧 token 也必须先过校验 =====
            before_bytes = open(config_path, "rb").read()
            bad_cases = [
                ("部分权重 422", {"version": 1, "funds": [{"code": "110020", "weight": 1}, {"code": "000478"}]}, "weight"),
                ("权重非正 422", {"version": 1, "funds": [{"code": "110020", "weight": 0}]}, "weight"),
                ("version:null 422", {"version": None, "funds": [{"code": "110020"}]}, "version"),
                ("index/index_code 冲突 422", {"version": 1, "funds": [{"code": "110020", "index": "沪深300", "index_code": "000905"}]}, "INDEX_OVERRIDE_CONFLICT"),
            ]
            for label, body, needle in bad_cases:
                r = loop.put("/api/longterm/config", json={**body, "config_revision": rev1})
                check(label, r.status_code == 422 and needle in r.text, str(r.status_code) + " " + r.text[:120])
            check("422 后旧文件与 revision 不变", open(config_path, "rb").read() == before_bytes and loop.get("/api/longterm/config").json()["config_revision"] == rev1
                  and not os.path.exists(config_path + ".tmp"))
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020"}], "config_revision": 123})
            check("非字符串 config_revision → 409", r.status_code == 409 and r.json()["error"]["code"] == "CONFIG_REVISION_REQUIRED"
                  and r.json()["reason"] == "missing", str(r.status_code))

            # ===== 5) E5/E6/E9 乐观并发：A 成功、B 旧 token 409 且拿到最新；同值写也冲突；双 header/body 不一致 409 =====
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "weight": 20}, {"code": "000478", "weight": 80}],
                                                        "policy": {"targets": {"000300": 60, "000905": 40}, "deviation_pp": 5, "drawdown_review_pct": 15},
                                                        "config_revision": rev1})
            rev2 = r.json().get("config_revision")
            check("A 基于 rev1 保存成功得到新 token", r.status_code == 200 and rev2 and rev2 != rev1, str(r.status_code) + r.text[:120])
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "weight": 30}, {"code": "000478", "weight": 70}],
                                                        "config_revision": rev1})
            jb = r.json()
            check("B 用过期 token → 409 CONFIG_REVISION_CONFLICT", r.status_code == 409 and jb.get("error", {}).get("code") == "CONFIG_REVISION_CONFLICT"
                  and jb.get("reason") == "stale" and jb.get("config_revision") == rev2
                  and "草稿尚未保存" in jb.get("detail", ""), str(r.status_code) + r.text[:160])
            check("409 响应携带最新配置供差异展示", jb.get("config", {}).get("funds", [{}])[0].get("weight") == 20.0 and len(jb.get("indexes") or []) == 13, str(jb.get("config")))
            check("B 冲突后磁盘仍为 A 的内容且 policy 保留", json.loads(open(config_path, encoding="utf-8").read())["funds"][0]["weight"] == 20.0
                  and json.loads(open(config_path, encoding="utf-8").read())["policy"]["deviation_pp"] == 5.0)
                        # 同值写（E6）：先改 policy 让内容确定变化得到 rev3；再把相同内容原样重写，token 稳定；持更早 token 的写者必须冲突
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "weight": 20}, {"code": "000478", "weight": 80}],
                                                        "config_revision": rev2})
            rev3 = r.json().get("config_revision")
            check("A 移除 policy 保存成功并得到新 token", r.status_code == 200 and rev3 and rev3 != rev2, f"{r.status_code} rev2={rev2} rev3={rev3}")
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "weight": 20}, {"code": "000478", "weight": 80}],
                                                        "config_revision": rev3})
            check("E6 同内容同值写成功且 token 稳定", r.status_code == 200 and r.json().get("config_revision") == rev3, str(r.status_code))
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "weight": 20}, {"code": "000478", "weight": 80}]},
                         headers={"If-Match": f'"{rev2}"'})
            check("E6 持旧 token 即使内容与现文件一致仍 409", r.status_code == 409 and r.json()["config_revision"] == rev3, str(r.status_code))
            # body 与 If-Match 同时出现且不一致 → 409；一致 → 成功
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020"}], "config_revision": rev3}, headers={"If-Match": f'"{rev2}"'})
            check("body token 与 If-Match 不一致 → 409 且不写", r.status_code == 409 and r.json()["error"]["code"] == "CONFIG_REVISION_CONFLICT"
                  and r.json()["reason"] == "mismatch" and r.json().get("config_revision") == rev3
                  and r.json().get("config", {}).get("funds")
                  and loop.get("/api/longterm/config").json()["config_revision"] == rev3, str(r.status_code))
            # 外部工具（非本进程锁）改写文件：token 由实际内容摘要得出，服务必须识别
            raw_now = json.loads(open(config_path, encoding="utf-8").read())
            raw_now["funds"][0]["weight"] = 25.0
            with open(config_path, "w", encoding="utf-8") as fh:
                json.dump(raw_now, fh, ensure_ascii=False)
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "weight": 20}, {"code": "000478", "weight": 80}],
                                                        "config_revision": rev3})
            rev4 = r.json().get("config_revision")
            check("外部编辑后旧 token → 409 且返回最新", r.status_code == 409 and r.json()["config"]["funds"][0]["weight"] == 25.0
                  and rev4 != rev3, str(r.status_code) + r.text[:160])
            # 真并发：8 个线程持同一 token 同时 PUT，只能 1 个成功，其余 409，最终内容与成功者一致
            barrier = threading.Barrier(8)
            outcomes: list[tuple[int, float]] = []
            lock = threading.Lock()

            def racer(i: int) -> None:
                c = _client("127.0.0.1", "127.0.0.1")
                barrier.wait()
                resp = c.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "weight": 10 + i}],
                                                            "config_revision": rev4})
                with lock:
                    outcomes.append((resp.status_code, float(i)))

            threads = [threading.Thread(target=racer, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            wins = [i for code, i in outcomes if code == 200]
            conflicts = [i for code, i in outcomes if code == 409]
            final_w = json.loads(open(config_path, encoding="utf-8").read())["funds"][0]["weight"]
            check("并发 8 写：仅 1 个 200、其余 7 个 409", len(wins) == 1 and len(conflicts) == 7 and final_w == 10.0 + wins[0],
                  f"{outcomes} final={final_w}")
            check("并发后无临时文件残留", not os.path.exists(config_path + ".tmp"))
            rev5 = loop.get("/api/longterm/config").json()["config_revision"]

            # ===== 6) E2/E3/E4/E8：手动保留、恢复自动、主动基金去代理、自动→手动→自动 =====
            # E2：仅改权重并移除旁边条目，已有 index_code 原样保留
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "000478", "weight": 60, "index_code": "000905", "name": "自定义名"}],
                                                        "config_revision": rev5})
            j = r.json()
            rev6 = j.get("config_revision")
            check("E2 手动覆盖仅改权重保留 index_code 与自定义名称", r.status_code == 200 and j["config"]["funds"] == [
                {"code": "000478", "name": "自定义名", "index_code": "000905", "weight": 60.0}], str(j.get("config")))
            # 只提供 index（名称）的手动覆盖逐字保留
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "000478", "weight": 60, "index": "中证500"}],
                                                        "config_revision": rev6})
            rev7 = r.json().get("config_revision")
            check("E2 仅 index 名称的手动覆盖逐字保留", r.status_code == 200 and r.json()["config"]["funds"] == [
                {"code": "000478", "index": "中证500", "weight": 60.0}], str(r.json().get("config")))
            ov = loop.get("/api/longterm/overview").json()
            check("手动参考指数仍为 tracked_index", ov["funds"][0]["mapping_mode"] == "tracked_index" and ov["funds"][0]["index_source"] == "config")
            # E3：恢复自动 = 移除两显式键；文件与回读均无两键；派生解析仍在
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "000478", "weight": 60}], "config_revision": rev7})
            rev8 = r.json().get("config_revision")
            saved = json.loads(open(config_path, encoding="utf-8").read())
            check("E3 恢复自动后保存与文件无 index/index_code", r.status_code == 200 and saved == {"version": 1, "funds": [{"code": "000478", "weight": 60.0}]}
                  and r.json()["config"] == {"version": 1, "funds": [{"code": "000478", "weight": 60.0}]}, str(saved))
            ov = loop.get("/api/longterm/overview").json()
            check("E3 恢复自动后仍按自动识别 000905 纳入且来源 auto", ov["funds"][0]["index_code"] == "000905"
                  and ov["funds"][0]["index_source"] == "auto" and ov["funds"][0]["mapping_mode"] == "tracked_index", str(ov["funds"][0]))
            # 自动基金展示的识别结果属于未支持指数（999999）时：不写死、不纳入
            with open(cache_path, "r", encoding="utf-8") as fh:
                cdata = json.load(fh)
            c999 = copy.deepcopy(cdata)
            c999["funds"]["000478"].update(index="未知指数", index_code="999999")
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(c999, fh, ensure_ascii=False)
            lt.clear_overview_cache()
            g = loop.get("/api/longterm/config").json()
            ov = loop.get("/api/longterm/overview").json()
            check("自动派生为未支持指数：草稿仍无 index 字段，overview unsupported 不纳入", "index_code" not in g["config"]["funds"][0]
                  and g["resolution"][0]["index_code"] == "999999" and g["resolution"][0]["mapping_mode"] is None
                  and ov["funds"][0]["supported"] is False and ov["funds"][0]["mapping_mode"] is None
                  and ov["exposure"]["by_index"] == [], str(g["resolution"]) + str(ov["funds"][0]))
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(cdata, fh, ensure_ascii=False)
            lt.clear_overview_cache()
            # E4：主动基金手动参考指数 000905 → manual_proxy；恢复自动后 unsupported、不凭缓存补回
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110022", "weight": 100, "index_code": "000905"}],
                                                        "config_revision": rev8})
            rev9 = r.json().get("config_revision")
            ov = loop.get("/api/longterm/overview").json()
            check("E4 主动基金显式参考指数 → manual_proxy", r.status_code == 200 and ov["funds"][0]["mapping_mode"] == "manual_proxy"
                  and ov["funds"][0]["index_code"] == "000905" and "REFERENCE_INDEX_PROXY" in [w["code"] for w in ov["funds"][0]["warnings"]], str(ov["funds"][0]))
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110022", "weight": 100}], "config_revision": rev9})
            rev10 = r.json().get("config_revision")
            ov = loop.get("/api/longterm/overview").json()
            f = ov["funds"][0]
            check("E4 主动恢复自动 → unsupported/mapping_mode=null/index=null 不入聚合", r.status_code == 200
                  and f["status"] == "unsupported" and f["mapping_mode"] is None and f["index_code"] is None and f["index"] is None
                  and ov["exposure"]["by_index"] == [], str(f))
            g = loop.get("/api/longterm/config").json()
            check("E4 恢复自动后草稿/派生均无参考指数", g["config"]["funds"] == [{"code": "110022", "weight": 100.0}]
                  and g["resolution"][0]["index_code"] is None and g["resolution"][0]["mapping_mode"] is None, str(g["resolution"]))
            # 未知 index_code 仍按原规格允许保存（手动显式），overview 排除
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "index_code": "999999"}], "config_revision": rev10})
            rev11 = r.json().get("config_revision")
            check("未知指数手动保存 200（overview 排除）", r.status_code == 200, str(r.status_code) + r.text[:100])
            j = loop.get("/api/longterm/overview").json()
            check("未知指数无需刷新即不支持/不聚合", j.get("state") == "ready"
                  and j["funds"][0]["supported"] is False and j["funds"][0]["mapping_mode"] is None
                  and j["funds"][0]["index_code"] == "999999", str(j.get("funds")))
            # 自动→手动→自动→手动多次：仅保留显式选择
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "index_code": "000300"}], "config_revision": rev11})
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020"}], "config_revision": r.json()["config_revision"]})
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "index_code": "000905"}], "config_revision": r.json()["config_revision"]})
            check("E8 多次切换后只保留最后一次显式选择", r.status_code == 200 and r.json()["config"]["funds"] == [{"code": "110020", "index_code": "000905"}], str(r.json().get("config")))
            rev12 = r.json()["config_revision"]

            # 请求体为 GET 形状 {config:{...}, config_revision} 也可应用
            r = loop.put("/api/longterm/config", json={"config": {"version": 1, "funds": [{"code": "110020", "weight": 100}], "policy": {}}, "config_revision": rev12})
            rev13 = r.json().get("config_revision")
            check("回传 GET 形状 {config, config_revision} 可保存并保留显式空 policy", r.status_code == 200 and r.json()["config"] == {
                "version": 1, "funds": [{"code": "110020", "weight": 100.0}], "policy": {}}, str(r.json().get("config")))

            # 损坏的既有文件：GET 422，不崩；带该文件字节摘要的 PUT 因校验失败 422 不改文件；修好后用新 token 可写
            with open(config_path, "w", encoding="utf-8") as fh:
                fh.write("{ broken")
            broken_rev = lt.config_revision_of(b"{ broken")
            r = loop.get("/api/longterm/config")
            check("配置文件损坏 GET 422", r.status_code == 422 and "语法" in r.text, str(r.status_code))
            # 锁内先比版本再校验旧文件：旧文件损坏时即便字节摘要匹配也必须 422（不覆盖），旧文件保持原样
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020"}], "config_revision": broken_rev})
            check("损坏旧文件 token 匹配仍 422（不盲覆盖）", r.status_code == 422 and r.json()["error"]["code"] == "CONFIG_VALIDATION_FAILED"
                  and open(config_path, encoding="utf-8").read() == "{ broken", str(r.status_code) + r.text[:160])
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020"}], "config_revision": "cfg-v1:stale"})
            check("损坏文件 token 过期 → 409 CONFIG_REVISION_CONFLICT 且不落盘", r.status_code == 409 and r.json()["error"]["code"] == "CONFIG_REVISION_CONFLICT"
                  and r.json().get("config") is None and open(config_path, encoding="utf-8").read() == "{ broken", str(r.status_code))
            os.remove(config_path)
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020"}]}, headers={"If-Match": f'"{lt.MISSING_CONFIG_REVISION}"'})
            check("移除损坏文件后缺失态 token 可写修复", r.status_code == 200 and json.loads(open(config_path, encoding="utf-8").read())["funds"][0]["code"] == "110020", str(r.status_code))
            rev_now = r.json()["config_revision"]

            # ===== 7) HHI 与直接 coverage 手算（REVIEW_FIX2_SPEC §2 用例 A/B） =====
            with open(cache_path, "w", encoding="utf-8") as fh:
                c2 = copy.deepcopy(cdata)
            # 三只配置：50/30/20；第三只无映射（可信主动未设参考指数）；第一只可选变为不可信
            c2["funds"]["110022"].update(name="某主动混合", type="混合型", tracked_index_raw=None, index=None, index_code=None)
            c2["funds"]["999999"] = {"name": None, "type": None, "tracked_index_raw": None, "fetched_at": cdata["fetched_at"]}
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(c2, fh, ensure_ascii=False)
            lt.clear_overview_cache()
            funds3 = [{"code": "110020", "weight": 50}, {"code": "000478", "weight": 30}, {"code": "110022", "weight": 20}]
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": funds3, "config_revision": rev_now})
            rev_now = r.json()["config_revision"]
            ex = loop.get("/api/longterm/overview").json()["exposure"]["concentration"]
            check("B1 50/30/20（r=0.8）：指数 HHI=0.5312、有效数 1.88、基金 HHI=0.38、指数覆盖 80%", r.status_code == 200
                  and ex["index_hhi"] == 0.5312 and ex["effective_n"] == 1.88 and ex["fund_hhi"] == 0.38 and ex["coverage_pct"] == 80.0, str(ex))
            check("B1 基金 HHI 口径字段：覆盖 100%、3 只配置/2 只已解析", ex["fund_hhi_basis"] == "configured_weight_funds"
                  and ex["fund_hhi_coverage_pct"] == 100 and ex["fund_count"] == 3 and ex["resolved_fund_count"] == 2
                  and ex["basis"] == "resolved_index_exposure", str(ex))
            # 第一只改为元数据不可信（暂留展示指数）：有效仅 000478 0.3 → 指数 HHI=1、r=30%、基金 HHI 仍 0.38
            c3 = copy.deepcopy(c2)
            c3["funds"]["110020"].update(name=None, type=None)
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(c3, fh, ensure_ascii=False)
            lt.clear_overview_cache()
            d = loop.get("/api/longterm/overview").json()
            ex = d["exposure"]["concentration"]
            check("B2 首只不可信（展示指数保留）：指数 HHI=1、覆盖 30%、基金 HHI 仍 0.38", ex["index_hhi"] == 1.0 and ex["coverage_pct"] == 30.0
                  and ex["fund_hhi"] == 0.38 and ex["resolved_fund_count"] == 1 and ex["fund_count"] == 3
                  and ex["fund_hhi_coverage_pct"] == 100, str(ex))
            cov = d["flows"]["coverage"]
            # 当前两边均无本地份额序列：configured=3、covered=0、eligible=1（仅 000478 可纳入且缺份额）、missing=['000478']，
            # 不可信的 110020 与主动未设参考指数的 110022 只列排除原因；不把指数权重/ETF池当配置基金计数
            check("A 50/30/20：直接口径 configured=3/covered=0/eligible=1/missing=[000478]/排除两只（不可信+主动未设参考）", cov["configured"] == 3 and cov["total"] == 3
                  and cov["covered"] == 0 and cov["eligible"] == 1 and cov["missing"] == ["000478"]
                  and [x["code"] for x in cov["not_in_direct_scope"]] == ["110020", "110022"]
                  and "已覆盖 0/3 只；未覆盖 3 只中，1 只为可纳入指数映射但缺份额，2 只不在直接资金口径；直接资金口径适用基金为 1/3 只" in cov["message"], str(cov))
            # 首只恢复可信、全部映射失效 → r=0：基金 HHI=0.38 保留，指数 HHI=null/unavailable/effective_n=null
            c4 = copy.deepcopy(cdata)
            for code in ("110020", "000478"):
                c4["funds"][code].update(tracked_index_raw="无法识别的标的", index=None, index_code=None)
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(c4, fh, ensure_ascii=False)
            lt.clear_overview_cache()
            ex = loop.get("/api/longterm/overview").json()["exposure"]["concentration"]
            check("B3 r=0：指数层 null/unavailable/覆盖 0，基金层仍 0.38 且覆盖 100%", ex["index_hhi"] is None and ex["effective_n"] is None
                  and ex["status"] == "unavailable" and ex["coverage_pct"] == 0.0 and ex["fund_hhi"] == 0.38
                  and ex["fund_hhi_coverage_pct"] == 100 and ex["fund_count"] == 3 and ex["resolved_fund_count"] == 0, str(ex))
            # 手算 50/50+不可信 50（权重 1/4、1/4、1/2）：不同指数 index_hhi=0.5，同指数 index_hhi=1，fund_hhi=0.375
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(c2, fh, ensure_ascii=False)
            lt.clear_overview_cache()
            funds_50 = [{"code": "110020", "weight": 50}, {"code": "000478", "weight": 50}, {"code": "999999", "weight": 100}]
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": funds_50, "config_revision": rev_now})
            rev_now = r.json()["config_revision"]
            ex = loop.get("/api/longterm/overview").json()["exposure"]["concentration"]
            check("HHI 50/50+不可信 50（不同指数）：fund_hhi=0.375、index_hhi=0.5、覆盖 50%", ex["fund_hhi"] == 0.375 and ex["index_hhi"] == 0.5
                  and ex["effective_n"] == 2.0 and ex["coverage_pct"] == 50.0 and ex["fund_count"] == 3 and ex["resolved_fund_count"] == 2
                  and ex["fund_hhi_coverage_pct"] == 100, str(ex))
            funds_same = [{"code": "110020", "weight": 50}, {"code": "000478", "weight": 50, "index_code": "000300"}, {"code": "999999", "weight": 100}]
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": funds_same, "config_revision": rev_now})
            rev_now = r.json()["config_revision"]
            ex = loop.get("/api/longterm/overview").json()["exposure"]["concentration"]
            check("HHI 50/50+不可信 50（同一指数）：index_hhi=1、fund_hhi 仍 0.375", ex["fund_hhi"] == 0.375 and ex["index_hhi"] == 1.0
                  and ex["effective_n"] == 1.0 and ex["coverage_pct"] == 50.0, str(ex))
            # 最大单项权重为 1：基金 HHI=1
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "999999", "weight": 100}], "config_revision": rev_now})
            rev_now = r.json()["config_revision"]
            ex = loop.get("/api/longterm/overview").json()["exposure"]["concentration"]
            check("仅一只不可信基金：fund_hhi=1、fund_hhi_coverage_pct=100、index_hhi=null", ex["fund_hhi"] == 1.0 and ex["fund_hhi_coverage_pct"] == 100
                  and ex["index_hhi"] is None and ex["resolved_fund_count"] == 0, str(ex))

            # ===== 8) 键格式与旧缓存兼容（REVIEW_FIX2_SPEC §6） =====
            check("format_carried_key 整块", lt.format_carried_key({"partition": "csindex.valuation", "key": "-"}) == "csindex.valuation")
            check("format_carried_key 子项", lt.format_carried_key({"partition": "csindex.pe_history", "key": "000300"}) == "csindex.pe_history[000300]"
                  and lt.format_carried_key({"partition": "funds", "key": "510300"}) == "funds[510300]")
            check("format_carried_key 非法/旧格式给安全占位", lt.format_carried_key({"partition": "csindex.valuation[-]", "key": "-"}) == "source_error"
                  and lt.format_carried_key({"partition": "funds:", "key": "510300"}) == "source_error"
                  and lt.format_carried_key({"partition": "csindex.valuation", "key": "-300"}) == "source_error"
                  and lt.format_carried_key(None) == "source_error" and lt.format_carried_key({"partition": "treasury", "key": ""}) == "source_error")
            old_cache = {"fetched_at": "2026-12-16T12:00:00+08:00", "funds": {"110020": "legacy-string", "000478": []},
                         "csindex": {"valuation": {"as_of": "2026-12-15", "items": []}, "pe_history": ["bad"]},
                         "danjuan": {"carried_from": ["not-a-string"]}, "treasury": None, "fund_holdings": {}, "errors": []}
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(old_cache, fh, ensure_ascii=False)
            lt.clear_overview_cache()
            r = loop.get("/api/longterm/overview")
            check("旧/坏形状缓存读取不崩且不伪造沿用", r.status_code == 200 and r.json()["meta"]["market_cache"]["carried"] == []
                  and "CACHE_CARRIED" not in [w["code"] for w in r.json()["warnings"]], str(r.status_code))
        finally:
            # 门禁用例还需要桩刷新；统一在 main 末尾恢复，避免提早在 finally 恢复真实 run_refresh
            pass
            for k, v in orig.items():
                setattr(lt, k, v)
            lt.fetch_fund_basic = orig_fetch
            lt.clear_overview_cache()
            lt.clear_write_sessions()
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        # ===== 9) 写闸门（REVIEW_FIX2_SPEC §7）：local / trusted_proxy / off =====
        with tempfile.TemporaryDirectory(prefix="lt-gate-") as gtmp:
            gcfg = os.path.join(gtmp, "funds.json")
            lt.CONFIG_PATH = gcfg
            lt.MARKET_CACHE_PATH = os.path.join(gtmp, "none-cache.json")
            lt.QUANT_CONFIG_PATH = os.path.join(gtmp, "none-quant.json")
            lt.clear_overview_cache()
            lt.clear_write_sessions()
            lt._refresh_state.update(running=False, started_at=None, finished_at=None, ok=None, message="", partial=False, cache_written=False, errors_count=0)
            loop = _client("127.0.0.1", "127.0.0.1")
            other = _client("192.168.1.20", "192.168.1.20")
            # 9.1 local：仅回环直连可写；非回环 peer、非回环 Host、伪造转发头均拒绝；GET 不受限
            os.environ["LONGTERM_WRITE_POLICY"] = "local"
            r = loop.get("/api/longterm/write_policy")
            check("local 模式 write_policy 下发可写且不需口令", r.status_code == 200 and r.json()["policy"] == "local"
                  and r.json()["writable"] is True and r.json()["requires_password"] is False
                  and "lease" not in r.text and "password" not in {k.lower() for k in r.json()}, str(r.json()))
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020"}], "config_revision": lt.MISSING_CONFIG_REVISION})
            check("S1 本机回环直连带新 token PUT 成功（无需口令）", r.status_code == 200 and r.json()["ok"] is True, str(r.status_code) + r.text[:120])
            rev = r.json()["config_revision"]
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": "cfg-v1:forged"})
            check("S1 本机回环乱填 token 仍 409（权限通过后才判版本）", r.status_code == 409 and r.json()["error"]["code"] == "CONFIG_REVISION_CONFLICT", str(r.status_code))
            r = other.get("/api/longterm/config")
            check("local 模式下非回环 GET 仍可读", r.status_code == 200)
            r = other.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev},
                          headers={"X-Forwarded-For": "127.0.0.1", "Origin": "http://192.168.1.20:8770"})
            check("S4 非回环 peer + 伪造 XFF/Origin → 403 WRITE_FORBIDDEN", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_FORBIDDEN"
                  and json.loads(open(gcfg, encoding="utf-8").read())["funds"][0]["code"] == "110020", str(r.status_code))
            r = other.post("/api/longterm/refresh")
            check("S4 非回环 POST refresh → 403 且不触发刷新", r.status_code == 403 and refresh_calls == [], str(r.status_code))
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev}, headers={"Host": "evil.example"})
            check("S4 回环 peer 但 Host 非回环 → 403", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_FORBIDDEN", str(r.status_code))
            r = TestClient(app).put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev})
            check("S1 默认 TestClient peer=testclient 不可写", r.status_code == 403, str(r.status_code))
            # local 模式回环/非回环下的 watchlist POST 行为：回环放行进入路由（此处以桩函数验证），非回环 403
            saved_loc: list[dict] = []
            with _stubbed_watchlist(saved_loc):
                r = loop.post("/api/watchlist", json={"items": [{"code": "510300", "index": "沪深300", "index_code": "000300"}]})
                check("local 回环 watchlist POST 放行（既有自选行为）", r.status_code == 200 and len(saved_loc) == 1, str(r.status_code) + r.text[:120])
                r = other.post("/api/watchlist", json={"items": [{"code": "510300", "index": "沪深300", "index_code": "000300"}]})
                check("local 非回环 watchlist POST → 403", r.status_code == 403 and len(saved_loc) == 1, str(r.status_code))
            r = loop.post("/api/longterm/refresh")
            import time as _time
            for _i in range(40):
                if refresh_calls:
                    break
                _time.sleep(0.05)
            check("S1 本机回环 POST refresh 成功进入桩刷新", r.status_code == 200 and r.json()["started"] is True and len(refresh_calls) >= 1, str(r.status_code) + r.text[:120])
            _wait_refresh_done(refresh_done)
            r = loop.delete("/api/longterm/config")
            check("未知写路由在可写模式下由路由层 405（不绕过鉴权）", r.status_code == 405, str(r.status_code))

            # 9.2 trusted_proxy：未配独立口令 fail-closed；配齐后需受信 peer + 内部令牌 + 写会话
            os.environ["LONGTERM_WRITE_POLICY"] = "trusted_proxy"
            for k in ("LONGTERM_WRITE_PASSWORD", "LONGTERM_PROXY_TOKEN", "LONGTERM_TRUSTED_PROXY_IPS"):
                os.environ.pop(k, None)
            proxy_client = _client("172.18.0.2", "etf.example")
            os.environ["LONGTERM_TRUSTED_PROXY_IPS"] = "172.18.0.2"
            os.environ["LONGTERM_PROXY_TOKEN"] = "proxy-token-synthetic"
            proxy_h = {lt.PROXY_TOKEN_HEADER: "proxy-token-synthetic"}
            r = proxy_client.get("/api/longterm/write_policy", headers=proxy_h)
            check("trusted_proxy 未配写口令：writable=false 且 requires_password=true", r.json()["policy"] == "trusted_proxy"
                  and r.json()["writable"] is False and r.json()["requires_password"] is True, str(r.json()))
            r = proxy_client.post("/api/longterm/write_session", headers={**proxy_h, lt.WRITE_PASSWORD_HEADER: "whatever"})
            check("S2 未配写口令 fail-closed：403 WRITE_DISABLED（不静默回退 BasicAuth）", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_DISABLED", str(r.status_code))
            r = proxy_client.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev}, headers=proxy_h)
            check("S2 未配写口令 PUT 403 不落盘", r.status_code == 403 and json.loads(open(gcfg, encoding="utf-8").read())["funds"][0]["code"] == "110020", str(r.status_code))
            # 未配长期台写口令时，legacy watchlist POST 仍可保存（兼容），但长期台写入口 continue fail-closed
            saved_nop: list[dict] = []
            with _stubbed_watchlist(saved_nop):
                r = proxy_client.post("/api/watchlist", json={"items": [{"code": "510300", "index": "沪深300", "index_code": "000300"}]}, headers=proxy_h)
                check("未配 LONGTERM_WRITE_PASSWORD 时 watchlist 仍可保存（不被长期台口令阻断）", r.status_code == 200 and len(saved_nop) == 1, str(r.status_code) + r.text[:120])
            calls_before = len(refresh_calls)
            r = proxy_client.post("/api/longterm/refresh", headers={**proxy_h, lt.WRITE_SESSION_HEADER: "x"})
            check("未配写口令时 POST refresh 403（fail-closed）且不触发", r.status_code == 403 and len(refresh_calls) == calls_before
                  and r.json()["error"]["code"] == "WRITE_DISABLED", str(r.status_code) + r.text[:120])
            os.environ["LONGTERM_WRITE_PASSWORD"] = "write-pass-synthetic-0123456789"
            r = proxy_client.get("/api/longterm/write_policy", headers=proxy_h)
            check("S3 受信网关 + 写口令已配：writable=true（不含任何 secret）", r.json()["writable"] is True
                  and "write-pass-synthetic" not in r.text and "proxy-token-synthetic" not in r.text, str(r.json()))
            # 网关可达但来源不是固定 peer / 缺内部令牌 / 令牌错：403，不可换会话
            r = proxy_client.post("/api/longterm/write_session", headers={lt.WRITE_PASSWORD_HEADER: "write-pass-synthetic-0123456789"})
            check("S4 受信 peer 缺网关内部令牌 → 403", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_FORBIDDEN", str(r.status_code))
            r = loop.post("/api/longterm/write_session", headers={**proxy_h, lt.WRITE_PASSWORD_HEADER: "write-pass-synthetic-0123456789",
                                                                  "X-Forwarded-For": "127.0.0.1"})
            check("S4 非白名单真实 peer 带正确内部令牌 → 403", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_FORBIDDEN", str(r.status_code))
            r = proxy_client.post("/api/longterm/write_session", headers={lt.PROXY_TOKEN_HEADER: "wrong", lt.WRITE_PASSWORD_HEADER: "write-pass-synthetic-0123456789"})
            check("S4 内部令牌错误 → 403", r.status_code == 403, str(r.status_code))
            r = proxy_client.post("/api/longterm/write_session", headers={**proxy_h, lt.WRITE_PASSWORD_HEADER: "wrong-password"})
            check("S3 持入口身份但写口令错 → 401 WRITE_AUTH_FAILED", r.status_code == 401 and r.json()["error"]["code"] == "WRITE_AUTH_FAILED", str(r.status_code))
            r = proxy_client.post("/api/longterm/write_session", headers={**proxy_h, "Authorization": "Basic dmlld2VyOmJhc2lj"})
            check("S3 只带 BasicAuth、不带写口令 → 401（入口凭据不是写口令）", r.status_code == 401 and r.json()["error"]["code"] == "WRITE_AUTH_FAILED", str(r.status_code))
            r = proxy_client.post("/api/longterm/write_session", headers={**proxy_h, lt.WRITE_PASSWORD_HEADER: "write-pass-synthetic-0123456789"})
            js = r.json()
            check("S3 正确写口令签发短期租约（不返回口令）", r.status_code == 200 and len(js.get("lease", "")) >= 32 and js.get("expires_in") == lt.WRITE_SESSION_TTL_SECONDS
                  and "write-pass-synthetic" not in r.text, str(r.status_code) + r.text[:100])
            lease = js["lease"]
            r = proxy_client.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev}, headers=proxy_h)
            check("S5 缺写会话头 → 403 WRITE_SESSION_INVALID", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_SESSION_INVALID", str(r.status_code))
            r = proxy_client.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev}, headers={**proxy_h, lt.WRITE_SESSION_HEADER: "bogus"})
            check("S5 伪造写会话 → 403", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_SESSION_INVALID", str(r.status_code))
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev}, headers={**proxy_h, lt.WRITE_SESSION_HEADER: lease})
            check("S5 真实租约但非可信网关来源 → 403", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_FORBIDDEN", str(r.status_code))
            r = proxy_client.put("/api/longterm/config", json={"version": 1, "funds": [{"code": "110020", "weight": 100}], "config_revision": rev},
                                 headers={**proxy_h, lt.WRITE_SESSION_HEADER: lease})
            rev2 = r.json().get("config_revision")
            check("S3 受信网关 + 有效租约 PUT 成功", r.status_code == 200 and rev2 and rev2 != rev, str(r.status_code) + r.text[:120])
            r = proxy_client.post("/api/longterm/refresh", headers={**proxy_h, lt.WRITE_SESSION_HEADER: lease})
            check("S3 同一租约可触发刷新", r.status_code == 200 and r.json()["started"] is True, str(r.status_code))
            _wait_refresh_done(refresh_done)
            # 会话过期：租约到期后拒绝；服务重启（清空内存租约）同样拒绝
            lt._write_sessions[lease]["expires"] = 0.0
            r = proxy_client.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev2}, headers={**proxy_h, lt.WRITE_SESSION_HEADER: lease})
            check("S5 租约过期 → 403 WRITE_SESSION_INVALID 且不落盘", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_SESSION_INVALID"
                  and json.loads(open(gcfg, encoding="utf-8").read())["funds"][0]["code"] == "110020", str(r.status_code))
            r = proxy_client.post("/api/longterm/write_session", headers={**proxy_h, lt.WRITE_PASSWORD_HEADER: "write-pass-synthetic-0123456789"})
            lease2 = r.json()["lease"]
            lt.clear_write_sessions()  # 等价于进程重启后内存租约全部失效
            r = proxy_client.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev2}, headers={**proxy_h, lt.WRITE_SESSION_HEADER: lease2})
            check("S5 重启后旧租约失效 → 403", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_SESSION_INVALID", str(r.status_code))
            # watchlist POST 兼容性：trusted_proxy 下不要求长期台写会话（沿用入口 BasicAuth 既有行为）
            saved_wl: list[dict] = []
            with _stubbed_watchlist(saved_wl):
                wl_body = {"items": [{"code": "510300", "name": "沪深300ETF", "index": "沪深300", "index_code": "000300", "group": "core"}]}
                r = proxy_client.post("/api/watchlist", json=wl_body, headers=proxy_h)
                check("trusted_proxy 下列表 POST 无需写会话即可保存（兼容既有自选）", r.status_code == 200 and r.json().get("saved") == 1
                      and len(saved_wl) == 1, str(r.status_code) + r.text[:120])
                r = proxy_client.post("/api/watchlist", json=wl_body)
                check("trusted_proxy 下缺少内部令牌的 watchlist POST → 403 且不保存", r.status_code == 403 and len(saved_wl) == 1, str(r.status_code))
            # 未知写路由：受信来源下也 fail-closed；即使持合法租约也不授予任意写路由
            r = proxy_client.post("/api/longterm/nope", headers=proxy_h)
            check("未知写路由无租约 → 403（全局闸门先验）", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_SESSION_INVALID", str(r.status_code))
            r = proxy_client.post("/api/longterm/nope", headers={**proxy_h, lt.WRITE_SESSION_HEADER: lease2})
            check("未知写路由即使持有有效租约也 403（会话只授予长期台写点，不授予任意写路由）", r.status_code == 403
                  and r.json()["error"]["code"] == "WRITE_SESSION_INVALID", str(r.status_code) + r.text[:120])

            # 9.3 off：任何凭据都不能升级可写；GET 正常
            os.environ["LONGTERM_WRITE_POLICY"] = "off"
            r = loop.get("/api/longterm/write_policy")
            check("off 模式 writable=false", r.status_code == 200 and r.json()["policy"] == "off" and r.json()["writable"] is False)
            r = proxy_client.post("/api/longterm/write_session", headers={**proxy_h, lt.WRITE_PASSWORD_HEADER: "write-pass-synthetic-0123456789"})
            check("S5 off 模式持正确写口令也不能签发租约 → 403 WRITE_DISABLED", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_DISABLED", str(r.status_code))
            r = loop.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev2})
            check("S5 off 模式回环 PUT → 403 不落盘", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_DISABLED"
                  and json.loads(open(gcfg, encoding="utf-8").read())["funds"][0]["code"] == "110020", str(r.status_code))
            # captain t3 裁定：off 是只读模式，watchlist POST 也一律 403 WRITE_DISABLED（不与 Caddy 隐藏按钮混淆）
            r = loop.post("/api/watchlist", json={"items": [{"code": "510300", "index": "沪深300", "index_code": "000300"}]})
            check("off 模式 watchlist POST 也 403 WRITE_DISABLED", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_DISABLED", str(r.status_code))
            r = proxy_client.post("/api/watchlist", json={"items": [{"code": "510300", "index": "沪深300", "index_code": "000300"}]}, headers=proxy_h)
            check("off 模式受信网关 watchlist POST 仍 403 WRITE_DISABLED", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_DISABLED", str(r.status_code))
            r = proxy_client.put("/api/longterm/config", json={"version": 1, "funds": [], "config_revision": rev2}, headers={**proxy_h, lt.WRITE_SESSION_HEADER: lease2})
            check("S5 off 模式旧租约也不能写", r.status_code == 403 and r.json()["error"]["code"] == "WRITE_DISABLED", str(r.status_code))
            r = loop.get("/api/longterm/config")
            check("S5 off 模式 GET 读配置正常", r.status_code == 200 and r.json()["config"]["funds"][0]["code"] == "110020")
            os.environ["LONGTERM_WRITE_POLICY"] = "bogus"
            r = loop.get("/api/longterm/write_policy")
            check("未知写策略按 off fail-closed", r.json()["policy"] == "off" and r.json()["writable"] is False, str(r.json()))
    # 整个 main 结束时恢复真实 run_refresh（测试桩不得遗留到后续用例）
    rf.run_refresh = orig_run_refresh
    lt.refresh_mod.run_refresh = orig_run_refresh
    print(f"\n{'PASS' if FAILED == 0 else 'FAIL'} longterm editor: {PASSED} passed, {FAILED} failed")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
