"""DB 마이그레이션 — schema.sql 적용 + lawyers 초기 데이터.

Plan SC: SC-1 (변호사 3인 인덱싱 인프라 준비)
Design Ref: §4 데이터 모델

CLI:
  python -m pipeline.legal_news.db.migrate
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from pipeline.legal_news.config import DB_PATH, LAWYERS

log = logging.getLogger("legal_news.db.migrate")

SCHEMA_FILE = Path(__file__).parent / "schema.sql"


def get_conn(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    """Connection helper — PRAGMA WAL/foreign_keys 활성화."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;")
    return conn


def run() -> None:
    schema = SCHEMA_FILE.read_text(encoding="utf-8")
    conn = get_conn(DB_PATH)
    try:
        conn.executescript(schema)
        # lawyers upsert (idempotent)
        for lw in LAWYERS:
            conn.execute(
                """
                INSERT INTO lawyers (slug, display_name, blog_url, rss_url, role)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                  display_name = excluded.display_name,
                  blog_url     = excluded.blog_url,
                  rss_url      = excluded.rss_url,
                  role         = excluded.role
                """,
                (lw["slug"], lw["display_name"], lw["blog_url"], lw["rss_url"], lw["role"]),
            )
        rows = conn.execute("SELECT slug, display_name FROM lawyers ORDER BY slug").fetchall()
        print(f"OK schema applied at: {DB_PATH}")
        print(f"OK lawyers: {len(rows)}")
        for r in rows:
            print(f"  - {r['slug']:14s} | {r['display_name']}")
    finally:
        conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    run()
