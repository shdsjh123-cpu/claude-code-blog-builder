"""legal_resources.db 생성/마이그레이션 (idempotent).

사용:
    python3 pipeline/legal_resources/db/migrate.py
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402


def migrate() -> None:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    sql = config.SCHEMA_PATH.read_text(encoding="utf-8")
    with sqlite3.connect(config.DB_PATH) as c:
        c.executescript(sql)
    tables = sqlite3.connect(config.DB_PATH).execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    print(f"✅ {config.DB_PATH}")
    print(f"   tables: {', '.join(t[0] for t in tables)}")


if __name__ == "__main__":
    migrate()
