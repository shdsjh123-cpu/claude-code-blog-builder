"""테스트 단계 — 발행된 모든 글을 ahaDB에서 unpublish + 로컬 DB 상태 갱신.

사용:
  python -m pipeline.legal_news._scripts.unpublish_all
"""

from __future__ import annotations

import logging

from pipeline.legal_news.config import DB_PATH
from pipeline.legal_news.db.migrate import get_conn
from pipeline.legal_news.publish.ahadb_legal import _ahadb_unpublish


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    log = logging.getLogger("unpublish_all")
    conn = get_conn(DB_PATH)
    try:
        rows = conn.execute(
            "SELECT id, ahadb_post_id, title FROM curated_posts "
            "WHERE status='published' AND ahadb_post_id IS NOT NULL"
        ).fetchall()
        log.info("found %d published posts", len(rows))
        for r in rows:
            try:
                _ahadb_unpublish(r["ahadb_post_id"])
                conn.execute(
                    "UPDATE curated_posts SET status='hidden', hidden_at=datetime('now') WHERE id=?",
                    (r["id"],),
                )
                log.info("unpublished #%d (ahadb=%d): %s",
                         r["id"], r["ahadb_post_id"], r["title"][:50])
            except Exception as e:
                log.warning("unpublish fail for #%d: %s", r["id"], e)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
