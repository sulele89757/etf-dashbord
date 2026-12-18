"""份额历史重建回归：全合成样例和自建临时 SQLite，不联网、不读取生产数据。

运行（UTF-8 输出）：python -X utf8 scripts/test_share_history.py
覆盖（t7）：静态快照优先与回灌、连续三次重建幂等、盘中跳过、
收盘写入、缺库/空库/缺表、旧库损坏保护，以及已丢失交易日不恢复。
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ingest import build_db as b  # noqa: E402
from server.db import init_db  # noqa: E402


@contextlib.contextmanager
def open_sqlite(path: str):
    """显式提交并关闭连接；即使提交报错也在退出时释放 Windows 文件句柄。"""
    conn = sqlite3.connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def make_old_db(path: str, rows: list[tuple] | None = None, *, create_table: bool = True) -> None:
    """仅向指定临时库写入合成份额；空表与缺表分别用于首次运行或旧 schema 迁移。"""
    with open_sqlite(path) as conn:
        if create_table:
            init_db(conn)
        if rows:
            conn.executemany(
                "INSERT INTO etf_share(ts_code, trade_date, share_fen, source) VALUES (?,?,?,?)", rows)


def share_map(conn: sqlite3.Connection) -> dict[tuple[str, str], tuple[float, str]]:
    """返回份额主键到份额和来源的完整映射，供精确比较重建结果。"""
    return {(r[0], r[1]): (r[2], r[3]) for r in conn.execute(
        "SELECT ts_code, trade_date, share_fen, source FROM etf_share").fetchall()}


class ShareHistoryCarryTest(unittest.TestCase):
    """每个用例使用独立临时目录；模块路径、时钟与临时资源在异常时也恢复或关闭。"""
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="lt-share-")
        self.tmp = self.temp_dir.name
        # 先把句柄与清理核对排在删除之前，否则清理失败时断言只能看见残留目录本身。
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(self.assert_no_temp_files)
        self.db = os.path.join(self.tmp, "dashboard.db")
        self.shares_dir = os.path.join(self.tmp, "share_history")
        os.makedirs(self.shares_dir)
        with open(os.path.join(ROOT, "scripts", "fixtures", "share_history_carry.json"), encoding="utf-8") as fh:
            self.fixture = json.load(fh)
        self.assertEqual(self.fixture["synthetic"], True)
        self.static_day = self.fixture["static_trade_date"]
        # 静态样例的日期与文件名成对生成，只导入测试目录中的合成快照。
        static_path = os.path.join(self.shares_dir, "shares_" + self.static_day.replace("-", "") + ".json")
        with open(static_path, "w", encoding="utf-8") as fh:
            json.dump(self.fixture["static_committed"], fh)
        self.addCleanup(self.restore_build_settings)
        self.orig = (b.DB_PATH, b.SHARE_HISTORY_DIR, b.BUILD_LOCK_PATH)
        b.SHARE_HISTORY_DIR = self.shares_dir
        b.DB_PATH = self.db
        b.BUILD_LOCK_PATH = os.path.join(self.tmp, "dashboard.db.lock")
        # 所有回灌用例固定判定日期，不随测试机日期、时区或真实数据变化。
        self.addCleanup(patch.stopall)
        patch.object(b, "_today_shanghai", return_value="2026-12-18").start()

    def restore_build_settings(self):
        """恢复采集模块的全局路径，即使构建或断言中途抛出异常。"""
        b.DB_PATH, b.SHARE_HISTORY_DIR, b.BUILD_LOCK_PATH = self.orig

    def assert_no_temp_files(self):
        """清理前核对测试目录中的 SQLite/WAL 句柄均已释放，不掩盖残留文件。"""
        if not os.path.exists(self.tmp):
            return
        leftovers = []
        for folder in (self.tmp, self.shares_dir):
            for name in os.listdir(folder):
                path = os.path.join(folder, name)
                if not os.path.isfile(path):
                    continue
                try:
                    with open(path, "rb"):
                        pass
                except PermissionError:
                    leftovers.append(path)
        self.assertEqual(leftovers, [])

    def build_new(self, now: dt.datetime | None = None) -> tuple[int, int, int]:
        """按生产阶段重建临时库：静态导入→回灌合成旧库→写入合成快照，返回三阶段行数。

        此处省略行情抓取，直接继承临时旧库快照；发布只在临时目录内执行，
        保留 SQLite 备份发布与旧库只读回灌的调用边界。
        """
        build_path = b.DB_PATH + ".building"
        for suffix in ("", "-wal", "-shm"):
            candidate = build_path + suffix
            if os.path.exists(candidate):
                os.remove(candidate)
        with open_sqlite(build_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            init_db(conn)
            imported = b.import_share_history(conn)
            carried, _skipped = b.carry_existing_etf_shares(conn)
            snap_rows = []
            if os.path.exists(self.db):
                try:
                    with open_sqlite(self.db) as old_snap:
                        snap_rows = old_snap.execute(
                            "SELECT ts_code,trade_date,quote_time,price,pct,amount_yuan,"
                            "outer_hand,inner_hand,share_fen FROM etf_snapshot").fetchall()
                except sqlite3.Error:
                    snap_rows = []  # 损坏旧库的回灌错误优先，不能阻止本用例验证中止发布。
            if snap_rows:
                conn.executemany(
                    "INSERT OR REPLACE INTO etf_snapshot(ts_code,trade_date,quote_time,price,pct,"
                    "amount_yuan,outer_hand,inner_hand,share_fen) VALUES (?,?,?,?,?,?,?,?,?)", snap_rows)
            conn.commit()
            closed = b.persist_close_snapshot(conn, now=now)
        b.publish(build_path)
        return imported, carried, closed

    def add_snapshot(self, trade_date: str, quote_time: str, share_fen: float) -> None:
        """向当前临时旧库追加合成盘中/收盘快照，不在断言中运行 SQL。"""
        with open_sqlite(self.db) as conn:
            conn.execute(
                "INSERT INTO etf_snapshot(ts_code,trade_date,quote_time,price,pct,amount_yuan,"
                "outer_hand,inner_hand,share_fen) VALUES ('588000',?,?,1,0,1,1,1,?)",
                (trade_date, quote_time, share_fen))

    def assert_old_unchanged(self, before: dict | None = None) -> None:
        """校验只读回灌不改原有有效记录，且合成旧库文件逐字节不变。"""
        if isinstance(before, dict):
            with open_sqlite(self.db) as conn:
                self.assertEqual(share_map(conn), before)
        previous = Path(self.db).read_bytes()
        patch.object(b, "_today_shanghai", return_value="2026-12-18").start()
        try:
            with open_sqlite(":memory:") as conn:
                init_db(conn)
                b.carry_existing_etf_shares(conn, db_path=self.db)
        finally:
            patch.stopall()
        self.assertEqual(Path(self.db).read_bytes(), previous)

    def test_01_static_priority_and_extra_rows_kept(self):
        missing, retained = self.fixture["missing_trade_date"], self.fixture["retained_trade_date"]
        before = {
            ("588000", self.static_day): (9.9e9, "tencent_close"),
            ("588000", missing): (1.2e10, "tencent_close"),
            ("588000", retained): (1.3e10, "tencent_close"),
            ("588080", retained): (2.3e10, "tencent_close"),
        }
        make_old_db(self.db, [(code, day, share, source) for (code, day), (share, source) in before.items()])
        self.assert_old_unchanged(before)
        self.assertEqual(self.build_new(), (2, 3, 0))
        with open_sqlite(self.db) as conn:
            actual = share_map(conn)
        expected = dict(before)
        expected[("588000", self.static_day)] = (1e10, "skill_snapshot")
        expected[("588080", self.static_day)] = (2e10, "skill_snapshot")
        self.assertEqual(actual, expected)

    def test_02_repeated_rebuilds_idempotent(self):
        missing, retained = self.fixture["missing_trade_date"], self.fixture["retained_trade_date"]
        before = {("588000", missing): (1.2e10, "tencent_close"),
                  ("588000", retained): (1.3e10, "tencent_close")}
        make_old_db(self.db, [(code, day, share, source) for (code, day), (share, source) in before.items()])
        expected = {(code, self.static_day): (share * 1e8, "skill_snapshot")
                    for code, info in self.fixture["static_committed"].items()
                    for share in (info["shares_yi"],)}
        for _ in range(3):
            self.assertEqual(self.build_new(), (2, 2, 0))
            with open_sqlite(self.db) as conn:
                self.assertEqual(share_map(conn), {**expected, **before})

    def test_03_intraday_snapshot_not_written(self):
        missing, today = self.fixture["missing_trade_date"], "2026-12-17"
        old = {("588000", missing): (1.2e10, "tencent_close")}
        make_old_db(self.db, [(code, day, share, source) for (code, day), (share, source) in old.items()])
        self.add_snapshot(today, "13:30:00", 1.5e10)
        self.assertEqual(self.build_new(now=dt.datetime(2026, 12, 17, 13, 30)), (2, 1, 0))
        with open_sqlite(self.db) as conn:
            rows = share_map(conn)
            self.assertNotIn(("588000", today), rows)
            self.assertEqual(rows[("588000", missing)], next(iter(old.values())))

    def test_04_after_close_writes_latest_and_keeps_old(self):
        missing, retained, today = self.fixture["missing_trade_date"], self.fixture["retained_trade_date"], "2026-12-17"
        old = {("588000", missing): (1.2e10, "tencent_close"),
               ("588000", retained): (1.3e10, "tencent_close")}
        make_old_db(self.db, [(code, day, share, source) for (code, day), (share, source) in old.items()])
        self.add_snapshot(today, "14:55:00", 1.4e10)
        self.add_snapshot(today, "15:10:00", 1.5e10)
        self.assertEqual(self.build_new(now=dt.datetime(2026, 12, 17, 15, 10)), (2, 2, 1))
        with open_sqlite(self.db) as conn:
            rows = share_map(conn)
            self.assertEqual(rows[("588000", today)], (1.5e10, "tencent_close"))
            for key, value in old.items():
                self.assertEqual(rows[key], value)

    def test_05_missing_or_empty_old_db_ok(self):
        # 依次覆盖首次缺库、只有 schema 的空库，以及无份额表的旧 schema。
        for create_table in (False, True, True):
            if os.path.exists(self.db):
                make_old_db(self.db, create_table=create_table)
            self.assertFalse(os.path.exists(self.db + ".building"))
            self.assertEqual(self.build_new(), (2, 0, 0))
            with open_sqlite(self.db) as conn:
                self.assertEqual(share_map(conn), {
                    (code, self.static_day): (share * 1e8, "skill_snapshot")
                    for code, info in self.fixture["static_committed"].items()
                    for share in (info["shares_yi"],)
                })
        make_old_db(self.db, create_table=False)
        self.assertEqual(self.build_new(), (2, 0, 0))

    def test_06_corrupt_old_db_aborts_and_preserves(self):
        original = b"not a sqlite database at all" * 10
        Path(self.db).write_bytes(original)
        with self.assertRaises(b.ShareCarryError) as ctx:
            b.read_existing_etf_shares(self.db)
        self.assertIn("旧库", str(ctx.exception))
        with self.assertRaises(b.ShareCarryError):
            self.build_new()
        self.assertEqual(Path(self.db).read_bytes(), original)  # 不含备份内容，也没有被替换

    def test_07_rebuild_uses_retained_history_without_filling_missing_day(self):
        missing = self.fixture["missing_trade_date"]
        retained = self.fixture["retained_trade_date"]
        retained_expected = {(f"588{i:03d}", retained): (1.0e10 + i * 1e8, "tencent_close")
                             for i in range(28)}
        retained_rows = [(code, day, share, source) for (code, day), (share, source) in retained_expected.items()]
        # 相邻的下一交易日无任何旧或静态记录；不能凭空补出来。
        make_old_db(self.db, retained_rows)
        self.assertEqual(len(retained_expected), 28)
        before = {(code, day): (share, source) for code, day, share, source in retained_rows}
        self.assert_old_unchanged(before)
        self.assertEqual(self.build_new(), (2, 28, 0))
        with open_sqlite(self.db) as conn:
            rows = share_map(conn)
            actual_retained = {key: value for key, value in rows.items() if key[1] == retained}
            missing_day = {key: value for key, value in rows.items() if key[1] == missing}
        self.assertEqual(actual_retained, retained_expected)
        self.assertEqual(len(actual_retained), 28)
        self.assertFalse(missing_day)  # 缺日期静态快照不会凭空补出缺失的行情记录。
        self.assertEqual(len(rows), 30)
        # 静态 3 行 + 合成保留 28 行，无该日的旧记录可回灌，恰好验证相邻缺失边界。


if __name__ == "__main__":
    unittest.main(verbosity=2)
