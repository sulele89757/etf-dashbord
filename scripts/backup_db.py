"""SQLite 在线备份脚本：用 sqlite3 的 backup API 复制一份一致快照。

用途：放进 cron / Windows 计划任务，每日收盘后执行，保留最近 N 份。
用法：python scripts/backup_db.py [--keep 7]
"""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "data", "dashboard.db")
BACKUP_DIR = os.path.join(ROOT, "data", "backups")


def main() -> None:
    """执行一次在线备份：读取 `--keep N`（默认 7），用 sqlite3 backup API 把只读源库复制到 data/backups 带时间戳文件，并仅保留最新 N 份旧备份。"""
    keep = 7
    if "--keep" in sys.argv:
        keep = int(sys.argv[sys.argv.index("--keep") + 1])
    if not os.path.exists(DB_PATH):
        raise SystemExit(f"数据库不存在：{DB_PATH}")
    os.makedirs(BACKUP_DIR, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = os.path.join(BACKUP_DIR, f"dashboard-{stamp}.db")

    # 用 backup API 而不是直接复制文件：即使服务正在读，也能拿到一致快照
    src = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    print(f"已备份到 {target}")

    backups = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith(".db"))
    for name in backups[:-keep]:
        os.remove(os.path.join(BACKUP_DIR, name))
        print(f"已清理旧备份 {name}")


if __name__ == "__main__":
    main()
