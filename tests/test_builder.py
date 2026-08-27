"""public_site/legal_insight/builder.py 단위 테스트 — 임시 SQLite DB 로 실제 build() 를 실행.

다룬다:
  - 임시 legal_news.db + legal_resources.db 로 정적 사이트 빌드가 예외 없이 끝나는지
    (temporary-DB builder smoke test)
  - /info/ 카드뉴스형 목록·상세 페이지에 법률정보 고지(legal-information disclaimer)가
    실제로 렌더링되는지
  - 상세 페이지에 원문 링크가 href 뿐 아니라 화면에 보이는 텍스트로도 노출되는지
  - legal_resources.db 가 아예 없을 때도 기존 큐레이션 빌드가 깨지지 않는지(회귀 0)

실제 DB(~/automation/blog-db/*)는 절대 건드리지 않는다 — 모두 tempfile 기반.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import public_site.legal_insight.builder as builder  # noqa: E402
from pipeline.legal_resources import config as res_config  # noqa: E402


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


def _make_news_db(path: Path) -> None:
    with sqlite3.connect(path) as c:
        c.executescript(NEWS_SCHEMA)


def _make_resources_db(path: Path, with_info_row: bool = True) -> None:
    schema = res_config.SCHEMA_PATH.read_text(encoding="utf-8")
    with sqlite3.connect(path) as c:
        c.executescript(schema)
        if with_info_row:
            c.execute(
                """INSERT INTO gov_contents
                   (slug, title, source, source_type, category, summary, body_md,
                    key_points, keywords, official_url, external_id, published_date,
                    status, published_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
                ("scourt-test-123", "테스트 사건 (2026다123)", "scourt", "prec", None,
                 "이 사건은 테스트 요약입니다.", "## 핵심 법리\n\n테스트 판시 내용.",
                 '["대법원은 원심을 파기하였다."]', "대법원, 테스트",
                 "https://www.scourt.go.kr/supreme/news/NewsViewAction2.work?seqnum=999",
                 "999", "2026-08-01", "published"),
            )
        c.commit()


class BuilderSmokeTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = Path(self._tmp.name)

    def _patch_dbs(self, news_db: Path, res_db: Path):
        return (
            mock.patch.object(builder, "DB_PATH", news_db),
            mock.patch.object(builder, "RES_DB_PATH", res_db),
        )


class TestBuilderTemporaryDbSmoke(BuilderSmokeTestCase):
    def test_build_succeeds_end_to_end_with_temporary_dbs(self):
        news_db = self.tmpdir / "legal_news.db"
        res_db = self.tmpdir / "legal_resources.db"
        _make_news_db(news_db)
        _make_resources_db(res_db, with_info_row=True)
        out_dir = self.tmpdir / "dist"

        p1, p2 = self._patch_dbs(news_db, res_db)
        with p1, p2:
            builder.build(out_dir)

        self.assertTrue((out_dir / "index.html").exists())
        self.assertTrue((out_dir / "forms" / "index.html").exists())
        self.assertTrue((out_dir / "info" / "index.html").exists())
        self.assertTrue((out_dir / "info" / "scourt-test-123" / "index.html").exists())

    def test_missing_resources_db_does_not_break_existing_build(self):
        """legal_resources.db 가 아예 없어도 기존 큐레이션 빌드는 정상 — 회귀 0."""
        news_db = self.tmpdir / "legal_news.db"
        _make_news_db(news_db)
        missing_res_db = self.tmpdir / "does_not_exist.db"
        out_dir = self.tmpdir / "dist2"

        p1, p2 = self._patch_dbs(news_db, missing_res_db)
        with p1, p2:
            builder.build(out_dir)

        self.assertTrue((out_dir / "index.html").exists())
        info_html = (out_dir / "info" / "index.html").read_text(encoding="utf-8")
        self.assertIn("준비 중입니다", info_html)


class TestInfoAccessibleRendering(BuilderSmokeTestCase):
    def setUp(self):
        super().setUp()
        self.news_db = self.tmpdir / "legal_news.db"
        self.res_db = self.tmpdir / "legal_resources.db"
        _make_news_db(self.news_db)
        _make_resources_db(self.res_db, with_info_row=True)
        self.out_dir = self.tmpdir / "dist"
        p1, p2 = self._patch_dbs(self.news_db, self.res_db)
        with p1, p2:
            builder.build(self.out_dir)
        self.index_html = (self.out_dir / "info" / "index.html").read_text(encoding="utf-8")
        self.detail_html = (self.out_dir / "info" / "scourt-test-123" / "index.html").read_text(
            encoding="utf-8"
        )
        self.official_url = "https://www.scourt.go.kr/supreme/news/NewsViewAction2.work?seqnum=999"

    def test_disclaimer_present_on_index(self):
        self.assertIn("법률 자문이 아닙니다", self.index_html)
        self.assertIn('role="note"', self.index_html)

    def test_disclaimer_present_on_detail_page(self):
        self.assertIn("법률 자문이 아닙니다", self.detail_html)
        self.assertIn('role="note"', self.detail_html)

    def test_exact_official_url_visible_as_text_not_just_href(self):
        href_form = f'href="{self.official_url}"'
        self.assertIn(href_form, self.detail_html)
        # 버튼 href 만이 아니라, 사람이 읽을 수 있는 원문 링크 텍스트로도 노출되어야 한다.
        visible_form = f"<code>{self.official_url}</code>"
        self.assertIn(visible_form, self.detail_html)

    def test_card_and_button_have_accessible_labels(self):
        self.assertIn("aria-label=", self.index_html)
        self.assertIn("aria-label=", self.detail_html)

    def test_key_points_rendered_as_card_news_summary(self):
        self.assertIn("대법원은 원심을 파기하였다", self.detail_html)
        self.assertIn("핵심 요약", self.detail_html)


if __name__ == "__main__":
    unittest.main()
