"""scripts/legal-daily-publish.py — SEO 프리플라이트 shadow/enforce 통합 테스트.

다룬다:
  - 기본(shadow) 모드: 결정적 블로커가 있어도 발행은 그대로 진행되고, 감사
    기록은 남는다(관찰만, 절대 차단하지 않음).
  - enforce 모드: 결정적 블로커(예: information_gain 근거 결측)가 있으면
    발행을 막는다 — status 는 'scheduled' 로 남고 빌드/배포 서브프로세스는
    호출되지 않는다.
  - enforce 모드에서도 블로커가 없는(정보이득 근거+검색의도 모두 갖춘) 후보는
    정상 발행된다.
  - 어느 모드든 감사 기록은 audit_store 로 읽어올 수 있다(read-back).

실제 DB(~/automation/blog-db/*)는 전혀 건드리지 않는다 — 전부 tempfile 기반.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.legal_news.seo import audit_store  # noqa: E402


def _load_publish_module():
    spec = importlib.util.spec_from_file_location(
        "legal_daily_publish_seo_test", ROOT / "scripts" / "legal-daily-publish.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


publish = _load_publish_module()


class SeoPreflightIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmpdir = Path(self._tmp.name)
        self.db_path = tmpdir / "legal_news.db"
        with sqlite3.connect(self.db_path) as c:
            c.executescript(
                """
                CREATE TABLE curated_posts (
                    id INTEGER PRIMARY KEY,
                    title TEXT, format TEXT, thumbnail_url TEXT, image_prompts TEXT,
                    status TEXT, published_at TEXT
                );
                """
            )

        self._patches = [
            mock.patch.object(publish, "DB_PATH", self.db_path),
            mock.patch.object(publish, "load_env_files", lambda: None),
            mock.patch.object(publish, "notify", lambda *a, **k: None),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def _insert_scheduled(self, cid: int, title: str = "제목") -> None:
        with sqlite3.connect(self.db_path) as c:
            c.execute(
                "INSERT INTO curated_posts(id,title,format,thumbnail_url,image_prompts,status,published_at) "
                "VALUES (?,?,?,?,?, 'scheduled', NULL)",
                (cid, title, "news", "https://example.com/thumb.png", None),
            )
            c.commit()

    def _status(self, cid: int) -> str:
        with sqlite3.connect(self.db_path) as c:
            return c.execute(
                "SELECT status FROM curated_posts WHERE id=?", (cid,)
            ).fetchone()[0]

    def _run_main(self, subprocess_calls, argv=None):
        def fake_run(args, **kwargs):
            args = list(args)
            subprocess_calls.append(args)
            if args[0] == sys.executable and str(publish.BUILDER) in args:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            if str(publish.WRANGLER) in args:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected subprocess.run call: {args}")

        with mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(sys, "argv", ["legal-daily-publish.py"] + list(argv or [])):
            try:
                publish.main()
                exited = None
            except SystemExit as e:
                exited = e
        return exited

    def test_shadow_mode_never_blocks_publish_even_with_deterministic_blocker(self):
        self._insert_scheduled(1)
        with mock.patch.object(publish, "SEO_PREFLIGHT_MODE", "shadow"):
            calls = []
            exited = self._run_main(calls)

        self.assertIsNone(exited)
        self.assertEqual(self._status(1), "published")
        self.assertTrue(any(str(publish.BUILDER) in c for c in calls))

        audit = audit_store.read_latest_audit_for_post(self.db_path, 1)
        self.assertIsNotNone(audit)
        self.assertEqual(audit["mode"], "shadow")
        self.assertFalse(audit["blocked"])
        self.assertEqual(audit["report"]["status"], "block")  # observed, not enforced

    def test_enforce_mode_blocks_on_deterministic_blocker_without_touching_build_or_deploy(self):
        self._insert_scheduled(2)
        with mock.patch.object(publish, "SEO_PREFLIGHT_MODE", "enforce"):
            calls = []
            exited = self._run_main(calls)

        self.assertIsNotNone(exited)
        self.assertNotEqual(exited.code, 0)
        self.assertEqual(self._status(2), "scheduled")  # never flipped
        self.assertEqual(calls, [])  # builder/wrangler never invoked

        audit = audit_store.read_latest_audit_for_post(self.db_path, 2)
        self.assertIsNotNone(audit)
        self.assertEqual(audit["mode"], "enforce")
        self.assertTrue(audit["blocked"])

    def test_enforce_mode_allows_publish_when_candidate_has_no_blockers(self):
        self._insert_scheduled(3)
        clean_candidate = {
            "title": "제목",
            "meta_description": "",
            "search_intent": "informational",
            "information_gain": {"claim": "근거", "evidence": ["대법원 판례 인용"]},
        }
        with mock.patch.object(publish, "SEO_PREFLIGHT_MODE", "enforce"), \
             mock.patch.object(publish, "_build_seo_candidate", lambda row: clean_candidate):
            calls = []
            exited = self._run_main(calls)

        self.assertIsNone(exited)
        self.assertEqual(self._status(3), "published")

        audit = audit_store.read_latest_audit_for_post(self.db_path, 3)
        self.assertEqual(audit["report"]["status"], "ok")
        self.assertFalse(audit["blocked"])


class RealisticSchemaMetaDescriptionTests(unittest.TestCase):
    """실제 curated_posts 스키마(pipeline/legal_news/db/schema.sql) 기준 회귀 테스트.

    비축(scheduled) 후보를 꺼내는 SELECT 가 meta_description 을 누락하면,
    실제 스키마에 값이 있어도 프리플라이트 후보는 항상 빈 문자열을 받는다
    (회귀 버그). 이 테스트는 실제 프로덕션 스키마로 DB 를 만들어 그 버그를
    잡아낸다.
    """

    SCHEMA_PATH = ROOT / "pipeline" / "legal_news" / "db" / "schema.sql"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmpdir = Path(self._tmp.name)
        self.db_path = tmpdir / "legal_news.db"
        with sqlite3.connect(self.db_path) as c:
            c.executescript(self.SCHEMA_PATH.read_text(encoding="utf-8"))

        self._patches = [
            mock.patch.object(publish, "DB_PATH", self.db_path),
            mock.patch.object(publish, "load_env_files", lambda: None),
            mock.patch.object(publish, "notify", lambda *a, **k: None),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def _insert_scheduled(self, cid: int, title: str, meta_description: str) -> None:
        with sqlite3.connect(self.db_path) as c:
            c.execute(
                "INSERT INTO curated_posts"
                "(id,title,meta_description,content_md,content_html,status,format) "
                "VALUES (?,?,?,?,?, 'scheduled', 'news')",
                (cid, title, meta_description, "본문", "<p>본문</p>"),
            )
            c.commit()

    def _insert_published(self, cid: int, title: str, meta_description: str) -> None:
        with sqlite3.connect(self.db_path) as c:
            c.execute(
                "INSERT INTO curated_posts"
                "(id,title,meta_description,content_md,content_html,status,format,published_at) "
                "VALUES (?,?,?,?,?, 'published', 'news', datetime('now'))",
                (cid, title, meta_description, "본문", "<p>본문</p>"),
            )
            c.commit()

    def _run_main(self, subprocess_calls, argv=None):
        def fake_run(args, **kwargs):
            args = list(args)
            subprocess_calls.append(args)
            if args[0] == sys.executable and str(publish.BUILDER) in args:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            if str(publish.WRANGLER) in args:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected subprocess.run call: {args}")

        with mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(sys, "argv", ["legal-daily-publish.py"] + list(argv or [])):
            try:
                publish.main()
                exited = None
            except SystemExit as e:
                exited = e
        return exited

    def test_scheduled_candidate_meta_description_reaches_preflight(self):
        self._insert_scheduled(
            10, "상속포기 신청 절차 총정리", "상속포기 신청 서류와 기한을 정리한다."
        )
        captured = {}
        original = publish.seo_preflight.evaluate_candidate

        def spy(candidate, existing_corpus=None, **kwargs):
            captured["candidate"] = candidate
            return original(candidate, existing_corpus, **kwargs)

        with mock.patch.object(publish.seo_preflight, "evaluate_candidate", side_effect=spy):
            calls = []
            exited = self._run_main(calls)

        self.assertIsNone(exited)
        self.assertIn("candidate", captured)
        self.assertEqual(
            captured["candidate"]["meta_description"],
            "상속포기 신청 서류와 기한을 정리한다.",
        )

    def test_existing_corpus_meta_description_is_fetched(self):
        self._insert_published(1, "이혼 소송 절차 정리", "이혼 소송 접수부터 판결까지 절차를 정리한다.")
        self._insert_scheduled(2, "상속포기 신청 절차 총정리", "상속포기 신청 서류와 기한을 정리한다.")

        captured = {}
        original = publish.seo_preflight.evaluate_candidate

        def spy(candidate, existing_corpus=None, **kwargs):
            captured["existing_corpus"] = existing_corpus
            return original(candidate, existing_corpus, **kwargs)

        with mock.patch.object(publish.seo_preflight, "evaluate_candidate", side_effect=spy):
            calls = []
            self._run_main(calls, argv=["--force"])

        corpus_by_id = {e["id"]: e for e in captured["existing_corpus"]}
        self.assertEqual(
            corpus_by_id[1]["meta_description"],
            "이혼 소송 접수부터 판결까지 절차를 정리한다.",
        )

    def test_existing_corpus_order_is_deterministic_regardless_of_insertion_order(self):
        # id 를 내림차순으로 삽입해도 조회 순서는 항상 id 오름차순이어야 한다.
        self._insert_published(30, "이혼 소송 절차 정리", "")
        self._insert_published(10, "상속포기 신청 절차", "")
        self._insert_published(20, "부동산 매매 계약서 작성", "")
        self._insert_scheduled(99, "상속포기 신청 절차 총정리", "")

        captured = {}
        original = publish.seo_preflight.evaluate_candidate

        def spy(candidate, existing_corpus=None, **kwargs):
            captured["existing_corpus"] = existing_corpus
            return original(candidate, existing_corpus, **kwargs)

        with mock.patch.object(publish.seo_preflight, "evaluate_candidate", side_effect=spy):
            calls = []
            self._run_main(calls, argv=["--force"])

        ids = [e["id"] for e in captured["existing_corpus"]]
        self.assertEqual(ids, sorted(ids))


if __name__ == "__main__":
    unittest.main()
