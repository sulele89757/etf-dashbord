"""长期持有台只读入口回归：使用隔离服务与真实页面，不执行任何写入或外网刷新。

运行：python scripts/test_longterm_readonly.py
只读策略、临时缓存及临时SQLite路径在测试内设置；服务关闭后清理。
"""
from __future__ import annotations


import json
import re
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from fastapi.responses import FileResponse  # noqa: E402
from server import longterm as lt  # noqa: E402
from ingest import longterm_refresh as rf  # noqa: E402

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


def main() -> int:
    """在独立站点验证只读入口的不可见、不可用、无写入副作用及窄屏布局。"""
    global PASSED, FAILED
    # 为隔离站点只切路径与策略，不在真实运行路径保存任何数据。
    os.environ.update(DOCKER_HOST="", DOCKER_CONTEXT="", DOCKER_CONFIG="", LONGTERM_WRITE_POLICY="off")
    with tempfile.TemporaryDirectory(prefix="lt-readonly-") as tmp:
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
        os.environ["LONGTERM_WRITE_POLICY"] = "off"
        for k in ("LONGTERM_WRITE_PASSWORD", "LONGTERM_PROXY_TOKEN", "LONGTERM_TRUSTED_PROXY_IPS"):
            os.environ.pop(k, None)
        from starlette.applications import Starlette
        from starlette.routing import Route
        from starlette.requests import Request
        from starlette.responses import JSONResponse
        import uvicorn

        web_dir = Path(ROOT) / "web"
        files = ["longterm.html", "longterm.js", "longterm.css", "styles.css", "theme.js", "carried.js", "vendor/echarts.min.js"]
        network = []

        async def static(request: Request):
            # 真实打包脚本必须通过语法检查，页面仅由隔离站点提供。
            return FileResponse(web_dir / request.path_params["name"], headers={"Cache-Control": "no-store"})

        async def policy(request: Request):
            result = lt.api_longterm_write_policy(request)
            if hasattr(result, "__await__"):
                result = await result
            return JSONResponse(result)

        async def overview(request: Request):
            result = lt.api_longterm_overview()
            if hasattr(result, "__await__"):
                result = await result
            return JSONResponse(result)

        async def config(request: Request):
            if request.method != "GET":
                network.append((request.method, request.url.path))
                return JSONResponse({"detail": "只读夹具禁止写入"}, status_code=403)
            return JSONResponse(lt.api_longterm_config_get())

        routes = [Route("/static/{name:path}", static),
                  Route("/api/longterm/write_policy", policy, methods=["GET"]),
                  Route("/api/longterm/overview", overview, methods=["GET"]),
                  Route("/api/longterm/config", config, methods=["GET", "PUT"]),
                  Route("/api/longterm/refresh", lambda request: JSONResponse({"detail": "禁止刷新"}, status_code=403), methods=["GET", "POST"])]
        fixture = Starlette(routes=routes)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(fixture, host="127.0.0.1", port=port, log_level="error"))
        # 测试只访问隔离缓存，刷新函数若触发即视为失败，避免发起外网探测。
        def forbidden_refresh(**kwargs):
            raise AssertionError("只读测试不得触发刷新")
        rf.run_refresh = forbidden_refresh
        lt.refresh_mod.run_refresh = forbidden_refresh
        worker = threading.Thread(target=server.run, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("隔离浏览器服务未启动")
            base = f"http://127.0.0.1:{port}"
            import httpx
            with httpx.Client(trust_env=False, timeout=5) as client:
                policy = client.get(base + "/api/longterm/write_policy").json()
                check("只读策略由后端给出", policy["policy"] == "off" and policy["writable"] is False, str(policy))
                for name in files:
                    result = client.get(base + "/static/" + name)
                    check(f"{name} 可加载", result.status_code == 200 and bool(result.content), str(result.status_code))
                js = client.get(base + "/static/longterm.js").text
                check("长期台脚本无中文注释", not __import__("re").search(r"^\s*(?://|/\*).*[\u4e00-\u9fff]", js, __import__("re").M))
                checked = subprocess.run(["node", "--check", str(web_dir / "longterm.js")], capture_output=True, text=True)
                check("长期台脚本语法有效", checked.returncode == 0, checked.stderr)
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe", headless=True)
                try:
                    for width in (1440, 390):
                        def route(route, request):
                            if not request.url.startswith(base):
                                network.append((request.method, request.url))
                                return route.abort()
                            return route.continue_()
                        page = browser.new_page(viewport={"width": width, "height": 1000})
                        errors = []
                        page.on("pageerror", lambda err: errors.append(str(err)))
                        page.route("**/*", route)
                        page.goto(base + "/static/longterm.html", wait_until="domcontentloaded", timeout=15000)
                        page.wait_for_function("document.querySelector('#ltMain')?.getAttribute('aria-busy') === 'false'", timeout=8000)
                        for i in range(4):
                            actual = page.evaluate("(() => { const e=document.querySelector('#editFundsBtn'), r=document.querySelector('#refreshBtn'); return [e.hidden, e.className.includes('hidden'), e.getClientRects().length===0, r.disabled, r.textContent, document.querySelector('#writeModeBadge').textContent]; })()")
                            check(f"{width} 只读入口隐藏且刷新禁用 #{i+1}",
                                  actual[:4] == [True, True, True, True] and actual[4:] == ["只读", "只读模式"], str(actual))
                            page.wait_for_timeout(200)
                        page.locator("#editFundsBtn").dispatch_event("click")
                        page.wait_for_timeout(300)
                        check(f"{width} 只读无编辑抽屉或横向溢出",
                              not page.locator("#fundEditDrawer").is_visible()
                              and page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
                        check(f"{width} 只读浏览器无 JS 报错", not errors, str(errors))
                finally:
                    browser.close()
                check("只读页面无外网或写请求", not [item for item in network if item[0] != "GET" or not item[1].startswith(base)], str(network))
        finally:
            server.should_exit = True
            worker.join(timeout=5)
    print(f"\n{'PASS' if FAILED == 0 else 'FAIL'} longterm readonly: {PASSED} passed, {FAILED} failed")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
