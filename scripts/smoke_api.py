"""接口冒烟测试：逐条请求本地服务并打印关键读数。

用途：改完接口后一条命令确认既有 10 个业务接口与长期持有参考台接口都通、数字没跑偏。
用法：python scripts/smoke_api.py [--base http://127.0.0.1:8770]
只读：只发 GET，不触发 /api/longterm/refresh（刷新会外呼并写 data/ 缓存）。
"""
from __future__ import annotations

import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8770"
if "--base" in sys.argv:
    BASE = sys.argv[sys.argv.index("--base") + 1]


def api(path: str):
    """请求一个接口并解析 JSON。"""
    with urllib.request.urlopen(BASE + path, timeout=120) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def main() -> None:
    """只读冒烟：按固定顺序 GET 既有业务接口与长期台 overview/refresh-status（可用 `--base` 指定临时端口服务），打印关键读数；不发 POST、不触发刷新、不写库。"""
    status, meta = api("/api/meta")
    print(f"[meta] {status} 交易日={meta['trade_date']} 核心池={meta['core_etf_count']} 指数类={len(meta['indices'])}")

    status, overview = api("/api/overview")
    summary = overview["summary"]
    print(f"[overview] {status} 分钟点={len(overview['times'])} "
          f"今日={summary['today_total']}亿 昨日={summary['prev_day_total']}亿 "
          f"20日均={summary['avg20_total']}亿 倍数={summary['ratio_vs_avg20']}")

    status, indices = api("/api/indices")
    print(f"[indices] {status} 卡片={len(indices['cards'])}")
    for card in sorted(indices["cards"], key=lambda c: -c["max_multiple"]):
        print(f"   {card['index_name']:10s} 最新桶={card['latest_time']} "
              f"额={card['bucket_amount']:7.2f}亿 倍数={card['multiple']:5.2f} "
              f"z={card['z']:6.2f} 峰值倍数={card['max_multiple']:5.2f} "
              f"报警={card['alert_count']} 亮灯={card['alert_state']} "
              f"净申赎={card['latest_net_flow']}")

    status, series = api("/api/series/000300")
    print(f"[series] {status} {series['index_name']} 分钟柱={len(series['times'])} "
          f"5分钟桶={len(series['bucket_times'])} 红标={len(series['markers'])}")

    status, topup = api("/api/topup")
    trust = topup.get("trust", {}).get("markets", {})
    print(f"[topup] {status} 天数={len(topup['days'])} 托底日={topup['sample_count']} "
          f"份额可信度={trust} 产品={len(topup['products'])}")

    status, daily = api("/api/daily")
    rows = daily["rows"]
    print(f"[daily] {status} 行数={len(rows)} 起={rows[0]['trade_date'] if rows else '-'} "
          f"止={rows[-1]['trade_date'] if rows else '-'}")

    status, cats = api("/api/categories")
    print(f"[categories] {status} 指数类={len(cats['rows'])} 天数={len(cats['days'])} "
          f"月份={cats['month']}")

    status, compare = api("/api/session-compare")
    print(f"[session-compare] {status} 桶={len(compare['buckets'])} "
          f"放量日={len(compare['surge']['dates'])} 常态日={len(compare['normal']['dates'])}")

    status, backtest = api("/api/backtest")
    rules = backtest.get("rules") or []
    print(f"[backtest] {status} 口径={len(rules)} 说明={backtest.get('message', '已校准')}")

    status, review = api("/api/review")
    conclusion = review.get("conclusion", {})
    metrics = review.get("metrics", {})
    print(f"[review] {status} 模式={review.get('mode_label')} "
          f"结论={conclusion.get('headline')}({conclusion.get('key')}) "
          f"倍数={metrics.get('ratio_vs_avg20')} 净买入={metrics.get('net_buy_total')} "
          f"明日条件={len(review.get('next_day') or [])} 条")

    # 长期持有参考台（只读）：空配置 / 就绪两态都打印；不触发刷新，避免冒烟产生外呼与缓存写入
    status, longterm = api("/api/longterm/overview")
    if longterm.get("state") == "empty_config":
        print(f"[longterm] {status} state=empty_config "
              f"warnings={[w['code'] for w in longterm.get('warnings', [])]}")
    else:
        print(f"[longterm] {status} state={longterm.get('state')} as_of={longterm.get('as_of')} "
              f"基金={len(longterm.get('funds', []))} 估值={len(longterm.get('valuation', []))} "
              f"warnings={len(longterm.get('warnings', []))} 纪律条目={len(longterm.get('discipline', []))}")
    status, lt_status = api("/api/longterm/refresh/status")
    print(f"[longterm/refresh/status] {status} running={lt_status.get('running')} "
          f"ok={lt_status.get('ok')} message={lt_status.get('message')}")


if __name__ == "__main__":
    main()
