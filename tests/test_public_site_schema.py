"""public_site/legal_insight/builder.py — 신뢰·스키마 일관성 회귀 테스트.

다룬다:
  - Article.author 는 독립 발행 주체(법률맛집/하베스터, Organization)를 나타내야
    하며, 원본을 쓴 변호사(source lawyer)를 저자로 둔갑시키지 않는다.
  - 원본 변호사는 citation/isBasedOn 인용·출처 표시로만 남아야 한다(저자 아님).
  - OPERATOR 의 미확정 placeholder 값("...미입력")은 공개 페이지에 노출되지 않는다.
  - '법률맛집는' 조사 오류가 '법률맛집은'으로 수정되어 있다.
  - 썸네일 이미지에는 진짜(제목 기반) alt 텍스트가 붙는다 — 빈 alt="" 도, 키워드
    남발도 아니다.

기존 test_builder.py 와 동일한 패턴(임시 SQLite, builder.DB_PATH 패치)을 따른다 —
실제 DB(~/automation/blog-db/*)는 절대 건드리지 않는다.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import public_site.legal_insight.builder as builder  # noqa: E402

NEWS_SCHEMA = """
CREATE TABLE curated_posts (
    id INTEGER PRIMARY KEY,
    format TEXT, title TEXT, meta_description TEXT,
    content_html TEXT, content_md TEXT, thumbnail_url TEXT,
    char_count INTEGER, created_at TEXT, published_at TEXT,
    cluster_id INTEGER, status TEXT, ad_check_passed INTEGER
);
CREATE TABLE lawyers (
    slug TEXT, display_name TEXT, blog_url TEXT, role TEXT, is_active INTEGER
);
CREATE TABLE clusters (id INTEGER PRIMARY KEY, member_post_ids TEXT);
CREATE TABLE source_posts (id INTEGER PRIMARY KEY, lawyer_slug TEXT, title TEXT, blog_url TEXT);
"""


def _extract_jsonld_graph(html_str):
    m = re.search(
        r'<script type="application/ld\+json">(.*?)</script>', html_str, re.DOTALL
    )
    assert m, "no JSON-LD script tag found"
    data = json.loads(m.group(1))
    return data.get("@graph", [data])


class SchemaAuthorshipTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmpdir = Path(self._tmp.name)
        self.news_db = tmpdir / "legal_news.db"
        self.res_db = tmpdir / "legal_resources.db"  # 의도적으로 생성하지 않음(무회귀 경로)
        self.out_dir = tmpdir / "dist"

        with sqlite3.connect(self.news_db) as c:
            c.executescript(NEWS_SCHEMA)
            c.execute(
                "INSERT INTO lawyers VALUES (?,?,?,?,?)",
                ("shinminho", "신민호 변호사", "https://blog.naver.com/justlawit", "lawyer", 1),
            )
            c.execute(
                "INSERT INTO source_posts VALUES (?,?,?,?)",
                (1, "shinminho", "원본 글 제목", "https://blog.naver.com/justlawit/1"),
            )
            c.execute(
                "INSERT INTO clusters VALUES (?,?)",
                (1, json.dumps([1])),
            )
            c.execute(
                """INSERT INTO curated_posts
                   (id, format, title, meta_description, content_html, content_md,
                    thumbnail_url, char_count, created_at, published_at, cluster_id,
                    status, ad_check_passed)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    1, "news", "비접촉폭행 판례 총정리", "비접촉폭행 처벌 기준을 정리한다.",
                    "<h1>제목</h1><p>본문 내용입니다.</p>", "# 제목\n\n본문 내용입니다.",
                    "https://r2.example.com/thumb1.png", 1200,
                    "2026-08-01 09:00:00", "2026-08-01 10:00:00", 1, "published", 1,
                ),
            )
            c.commit()

        p1 = mock.patch.object(builder, "DB_PATH", self.news_db)
        p2 = mock.patch.object(builder, "RES_DB_PATH", self.res_db)
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)

        builder.build(self.out_dir)
        self.post_html = (self.out_dir / "post" / "1" / "index.html").read_text(encoding="utf-8")
        self.about_html = (self.out_dir / "about" / "index.html").read_text(encoding="utf-8")
        self.graph = _extract_jsonld_graph(self.post_html)
        self.article = next(n for n in self.graph if n.get("@type") == "Article")

    # ── author must be the independent publisher, never the source lawyer ──

    def test_article_author_is_publisher_organization(self):
        author = self.article["author"]
        self.assertIsInstance(author, dict)
        self.assertEqual(author["@type"], "Organization")
        self.assertEqual(author["name"], builder.SITE_NAME)

    def test_article_author_does_not_name_source_lawyer(self):
        author_str = json.dumps(self.article["author"], ensure_ascii=False)
        self.assertNotIn("신민호", author_str)

    # ── source lawyer remains citation/isBasedOn attribution only ──

    def test_source_lawyer_present_as_citation_not_author(self):
        citations = self.article.get("citation") or []
        self.assertTrue(citations, "citation should list the original source")
        names = [c.get("author", {}).get("name") for c in citations]
        self.assertIn("신민호 변호사", names)

    def test_is_based_on_points_to_original_blog(self):
        self.assertIn("https://blog.naver.com/justlawit/1", self.article.get("isBasedOn") or [])

    # ── placeholder suppression ──

    def test_no_unfilled_placeholder_leaks_onto_about_page(self):
        self.assertNotIn("미입력", self.about_html)

    # ── grammar fix: 법률맛집는 → 법률맛집은 ──

    def test_josa_grammar_fixed(self):
        self.assertNotIn("법률맛집는", self.about_html)
        self.assertIn("법률맛집은", self.about_html)

    # ── truthful, non-stuffed alt text on thumbnails ──

    def test_post_hero_image_has_truthful_alt_text(self):
        self.assertNotIn('class="post-hero-img" src="https://r2.example.com/thumb1.png" alt=""', self.post_html)
        m = re.search(r'<img class="post-hero-img"[^>]*alt="([^"]*)"', self.post_html)
        self.assertIsNotNone(m)
        alt_text = m.group(1)
        self.assertTrue(alt_text.strip())
        self.assertIn("비접촉폭행 판례 총정리", alt_text)
        # not keyword-stuffed: the title should not appear more than once in the alt text
        self.assertEqual(alt_text.count("비접촉폭행 판례 총정리"), 1)

    def test_index_card_thumb_has_truthful_alt_text(self):
        index_html = (self.out_dir / "index.html").read_text(encoding="utf-8")
        m = re.search(r'<img class="hero-thumb"[^>]*alt="([^"]*)"', index_html)
        self.assertIsNotNone(m)
        self.assertTrue(m.group(1).strip())


if __name__ == "__main__":
    unittest.main()
