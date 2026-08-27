"""sitemap.xml 생성 후 R2 에 업로드.

ahaDB `GET /api/blog/posts?status=published` → 리스트 → sitemap.xml 직렬화 → R2 `sitemap.xml`.

CLI:
  python -m pipeline.seo.sitemap
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from pipeline.config import AHADB_API_BASE
from pipeline.publisher import ahadb_client, r2_uploader

log = logging.getLogger("pipeline.seo.sitemap")


def _format_lastmod(raw: str | None) -> str:
    """ahaDB 응답의 published_at/updated_at/created_at 을 W3C datetime 으로."""
    if not raw:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    # SQLite TEXT (YYYY-MM-DD HH:MM:SS) 또는 ISO 처리
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            dt = datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        except ValueError:
            continue
    return raw


def build_sitemap(posts: list[dict]) -> bytes:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]

    # 사이트 홈
    lines.append(
        "<url>"
        f"<loc>{escape(AHADB_API_BASE)}/blog</loc>"
        f"<lastmod>{_format_lastmod(None)}</lastmod>"
        "<changefreq>daily</changefreq>"
        "<priority>1.0</priority>"
        "</url>"
    )

    for p in posts:
        post_id = p.get("id")
        if post_id is None:
            continue
        loc = escape(f"{AHADB_API_BASE}/blog/{post_id}")
        lastmod = _format_lastmod(
            p.get("published_at") or p.get("updated_at") or p.get("created_at")
        )
        lines.append(
            f"<url><loc>{loc}</loc><lastmod>{lastmod}</lastmod>"
            "<changefreq>weekly</changefreq><priority>0.7</priority></url>"
        )

    lines.append("</urlset>")
    return "\n".join(lines).encode("utf-8")


def regenerate_and_upload(key: str = "sitemap.xml") -> str:
    """전체 사이클. 공개 URL 반환."""
    posts = ahadb_client.list_published(limit=5000)
    xml = build_sitemap(posts)
    url = r2_uploader.upload_bytes(xml, key=key, content_type="application/xml")
    log.info("sitemap regenerated: %d posts → %s", len(posts), url)
    return url


def _cli() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    print(regenerate_and_upload())
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
