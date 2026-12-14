"""SQLite 访问层：建表语句、连接封装与只读查询。

数据全部来自免费公开源（腾讯快照 + 东财 K 线），不依赖 Tushare token。
两类粒度并存：
- etf_minute1 / index_minute1：当日 1 分钟，用于画分钟柱、算当分钟异动；
- etf_minute5 / index_minute5：近 20 交易日 5 分钟桶，用于建「同一时点」历史基线。

单位约定（写库统一；接口层再换算成亿元/亿份展示）：
- 成交额：元
- 份额：份（腾讯 72 号字段，整数无噪声）
- 价格/净值：元
- 指数点位：点
"""

from __future__ import annotations

import os
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "data", "dashboard.db")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS etf_basic (
    ts_code     TEXT PRIMARY KEY,   -- 6 位代码
    tcode       TEXT NOT NULL,      -- 带市场前缀，如 sh510300
    name        TEXT NOT NULL,
    index_name  TEXT NOT NULL,      -- 跟踪指数名称（看板卡片按这个分组）
    grp         TEXT NOT NULL,      -- core / watch
    huijin_yi   REAL,               -- 2025 年报前十大持有人中的汇金历史持仓（亿份），仅作历史标签
    aum_yuan    REAL,               -- 最新规模（元，行情口径 = 价格 × 份额）
    share_fen   REAL                -- 最新总份额（份）
);

CREATE TABLE IF NOT EXISTS etf_daily (
    ts_code     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    close       REAL NOT NULL,
    amount      REAL NOT NULL,      -- 当日成交额（元）
    pct_chg     REAL NOT NULL,      -- 当日涨跌幅（%）
    PRIMARY KEY (ts_code, trade_date)
);

CREATE TABLE IF NOT EXISTS etf_minute5 (
    ts_code     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    time        TEXT NOT NULL,      -- HH:MM（5 分钟桶末）
    amount      REAL NOT NULL,      -- 桶内成交额（元）
    PRIMARY KEY (ts_code, trade_date, time)
);

CREATE TABLE IF NOT EXISTS etf_minute1 (
    ts_code     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    time        TEXT NOT NULL,      -- HH:MM（1 分钟）
    amount      REAL NOT NULL,
    price       REAL NOT NULL,
    PRIMARY KEY (ts_code, trade_date, time)
);

CREATE TABLE IF NOT EXISTS etf_snapshot (
    ts_code     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    quote_time  TEXT NOT NULL,      -- 快照时间 HH:MM:SS
    price       REAL NOT NULL,
    pct         REAL NOT NULL,
    amount_yuan REAL NOT NULL,      -- 当日累计成交额（元）
    outer_hand  REAL NOT NULL,      -- 外盘（主动买，手）
    inner_hand  REAL NOT NULL,      -- 内盘（主动卖，手）
    share_fen   REAL NOT NULL,      -- 总份额（份）
    PRIMARY KEY (ts_code, trade_date, quote_time)
);

CREATE TABLE IF NOT EXISTS etf_share (
    ts_code     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    share_fen   REAL NOT NULL,      -- 收盘份额快照（份）
    source      TEXT NOT NULL,      -- tencent / skill_snapshot
    PRIMARY KEY (ts_code, trade_date)
);

CREATE TABLE IF NOT EXISTS index_daily (
    index_code  TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    close       REAL NOT NULL,
    amount      REAL NOT NULL,
    pct_chg     REAL NOT NULL,
    PRIMARY KEY (index_code, trade_date)
);

CREATE TABLE IF NOT EXISTS index_minute5 (
    index_code  TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    time        TEXT NOT NULL,
    close       REAL NOT NULL,
    amount      REAL NOT NULL,
    PRIMARY KEY (index_code, trade_date, time)
);

CREATE TABLE IF NOT EXISTS index_minute1 (
    index_code  TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    time        TEXT NOT NULL,
    close       REAL NOT NULL,
    amount      REAL NOT NULL,
    PRIMARY KEY (index_code, trade_date, time)
);

CREATE TABLE IF NOT EXISTS meta (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_minute1_date ON etf_minute1(trade_date);
CREATE INDEX IF NOT EXISTS idx_minute5_date ON etf_minute5(trade_date);
CREATE INDEX IF NOT EXISTS idx_share_date ON etf_share(trade_date);
"""


def connect(readonly: bool = False) -> sqlite3.Connection:
    """打开数据库连接；readonly=True 时以只读模式打开（服务端只用这一档）。"""
    if not os.path.exists(DB_PATH):
        raise FileNotFoundError(
            f"未找到数据库 {DB_PATH}，请先执行 python -m ingest.build_db"
        )
    if readonly:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, check_same_thread=False)
    else:
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """建表（幂等）。"""
    conn.executescript(SCHEMA_SQL)


def query(conn: sqlite3.Connection, sql: str, params=()) -> list[sqlite3.Row]:
    """执行查询并返回行列表。"""
    return conn.execute(sql, params).fetchall()
