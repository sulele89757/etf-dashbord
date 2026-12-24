"""隔离回归：快照只追加、原样回读、失败不覆盖、重启不带旧记录。"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from server import history as store

checks = []


def check(name, condition):
    checks.append((name, bool(condition)))
    if not condition:
        raise AssertionError(name)


def main():
    with tempfile.TemporaryDirectory(prefix='etf-history-test-') as tmp:
        with patch.object(store, 'HISTORY_DIR', Path(tmp) / 'fresh' / 'history'):
            check('首次启动前历史目录不存在', not store.HISTORY_DIR.exists())
            old = store.begin_session()
            check('首次启动创建历史目录与独立索引', (store.HISTORY_DIR / 'market.json').is_file() and (store.HISTORY_DIR / 'longterm.json').is_file())
            p = {'state': 'ready', 'generated_at': '2026-12-16T17:00:00+08:00', 'funds': [{'code': '510300'}], 'config_fingerprint': 'lm-config-v3:aaa', 'as_of': '2026-12-16', 'disclaimer': '原规则原值', 'judgment': {'thresholds': [{'key': 'low', 'value': 30}]}}
            first = store.record('longterm', p, context={'source': 'overview', 'refresh': {}}, refresh={'outcome': 'cache_written'})
            check('ready 可写入，且保留原数据', store.load_snapshot('longterm', first['id'])['payload'] == p)
            check('业务未变不重复', store.record('longterm', dict(p)) is None)
            check('刷新备注变化不改原文件', store.load_snapshot('longterm', first['id'])['payload'] == p and len(store.list_snapshots('longterm')['days']) == 1)
            changed = {**p, 'as_of': '2026-12-17', 'generated_at': '2026-12-17T09:31:00+08:00', 'judgment': {'thresholds': [{'key': 'low', 'value': 20}]}}
            second = store.record('longterm', changed, context={'source': 'refresh'})
            check('同一指纹有变即追加而非覆盖', second['id'] != first['id'] and len(store.list_snapshots('longterm')['days']) == 1 and len(store.list_snapshots('longterm')['days'][0]['snapshots']) == 2 and store.load_snapshot('longterm', first['id'])['payload'] == p)
            check('列表新记录在前', store.list_snapshots('longterm')['days'][0]['snapshots'][0]['id'] == second['id'])
            empty = {'state': 'empty_config', 'funds': [], 'warnings': ['未配置']}
            check('空配置单独留时点', store.record('longterm', empty) is not None and store.record('longterm', empty) is None)
            check('未就绪总览拒绝', _raises(store.record, 'longterm', {'state': 'error', 'funds': []}))
            first_file = next(store.HISTORY_DIR.glob(f"longterm-{first['id']}-*.json"))
            fp = first_file
            saved = fp.read_bytes()
            before_index = (store.HISTORY_DIR / 'longterm.json').read_bytes()
            before_files = set(store.HISTORY_DIR.iterdir())
            try:
                with patch.object(store, '_atomic', side_effect=[None, OSError('disk full')]):
                    store.record('longterm', {**p, 'funds': [{'code': '110022'}]})
                check('索引写入失败要抛出', False)
            except OSError:
                pass
            check('索引失败不改原索引与原内容', fp.read_bytes() == saved and (store.HISTORY_DIR / 'longterm.json').read_bytes() == before_index and store.load_snapshot('longterm', first['id'])['payload'] == p)
            added = set(store.HISTORY_DIR.iterdir()) - before_files
            check('索引失败不改原文件或留下未引用记录', fp.read_bytes() == saved and len(added) == 0 and not any(x.name.endswith('.tmp') for x in store.HISTORY_DIR.iterdir()))
            try:
                store.record('market', {'overview': {'times': ['09:30']}}, source='overview')
                check('未齐备的行情不得记录', False)
            except store.HistoryError:
                pass
            market = {'snapshot_ready': True, 'trade_date': '2026-12-16', 'overview': {'trade_date': '2026-12-16', 'times': ['09:30', '09:31'], 'minute_amount': [1.0, 2.0]}, 'meta': {'generated_at': '2026-12-16T15:01:00+08:00', 'trade_date': '2026-12-16'}, 'review': {'trade_date': '2026-12-16', 'conclusion': {'headline': '原结论'}, 'metrics': {'ratio_vs_avg20': 1.2}}, 'series': {'000300': {'times': ['09:30']}}}
            m = store.record('market', market, source='refresh', refresh={'outcome': 'rebuild_succeeded', 'ok': True})
            check('收盘复盘与分时原样读取', store.load_snapshot('market', m['id'])['payload']['review']['conclusion']['headline'] == '原结论' and store.record('market', market, source='overview') is None)
            try:
                store.record('market', {**market, 'snapshot_ready': False}, source='overview')
                check('显式不完整拒绝写入', False)
            except store.HistoryError:
                pass
            second_file = store.HISTORY_DIR / f"longterm-{second['id']}-{second['sha256']}.json"
            saved_second = second_file.read_bytes()
            check('损坏原记录摘要失配时报错', (second_file.write_bytes(saved_second + b' '), _raises(store.load_snapshot, 'longterm', second['id']))[1])
            second_file.write_bytes(saved_second)
            check('类型和未知 id 不可互读', _raises(store.load_snapshot, 'market', first['id']) and _raises(store.load_snapshot, 'longterm', '../bad'))
            fp.write_bytes(saved)
            grouped = store.list_snapshots('longterm')
            day_now = second['day']
            check('按自然日分组，保留同日多条', [g['day'] for g in grouped['days']] == [day_now] and [e['id'] for e in grouped['days'][-1]['snapshots'] if e['id'] in (first['id'], second['id'])] == [second['id'], first['id']])
            grouped_market = store.list_snapshots('market')
            check('市场按保存自然日分组，业务日期仍为原值', [g['day'] for g in grouped_market['days']] == [m['day']] and [e['id'] for e in grouped_market['days'][0]['snapshots']] == [m['id']] and store.load_snapshot('market', m['id'])['payload']['overview']['trade_date'] == '2026-12-16')
            store.record('market', {**market, 'review': {**market['review'], 'conclusion': {'headline': '后一次结论'}}}, source='overview')
            check('同日原结论更新不覆盖早档', len(store.list_snapshots('market')['days'][0]['snapshots']) == 2 and store.load_snapshot('market', m['id'])['payload']['review']['conclusion']['headline'] == '原结论')
            item = {**p, 'as_of': '2026-12-18', 'generated_at': '2026-12-18T10:00:00+08:00'}
            day_next = ((datetime.now(store.BEIJING) + timedelta(days=1)).date()).isoformat()
            with patch.object(store, '_now', return_value=day_next + 'T00:01:00+08:00'):
                after = store.record('longterm', {**p, 'as_of': day_next})
            check('跨自然日分组，组内顺序保持新到旧', [g['day'] for g in store.list_snapshots('longterm')['days']] == [day_next, day_now] and [e['id'] for e in store.list_snapshots('longterm')['days'][-1]['snapshots'] if e['id'] in (first['id'], second['id'])] == [second['id'], first['id']])
            second_file.write_bytes(saved_second)
            new = store.begin_session()
            check('重启隔离旧代次', new['longterm'] != old['longterm'] and store.list_snapshots('longterm')['days'] == [] and _raises(store.load_snapshot, 'longterm', first['id']))
            nxt = store.record('longterm', p)
            check('新运行同内容也单独留档', nxt is not None and nxt['id'] != first['id'] and store.load_snapshot('longterm', nxt['id'])['payload'] == p)
            old_market = ((store.HISTORY_DIR / 'market.json')).read_bytes()
            ((store.HISTORY_DIR / 'market.json')).write_text('{broken', encoding='utf-8')
            check('损坏索引不能伪装成空历史', _raises(store.list_snapshots, 'market') and _raises(store.record, 'market', market))
            check('损坏索引不覆盖已有长期索引', store.load_snapshot('longterm', nxt['id'])['payload'] == p)
            ((store.HISTORY_DIR / 'market.json')).write_bytes(old_market)
        print(f'HISTORY CONTRACT: {sum(ok for _, ok in checks)}/{len(checks)} passed')


def _raises(fn, *args):
    try:
        fn(*args)
    except store.HistoryError:
        return True
    return False


if __name__ == '__main__':
    main()
