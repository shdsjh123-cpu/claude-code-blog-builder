"""orchestrator.py 단위 테스트 — 실제 네트워크·DB·배포 없이 임시 SQLite 로 검증.

다룬다:
  - info 수집: 대법원(scourt) 1차 소스 우선, 법제처(lawgo) 는 상한 미달 시에만 폴백
  - 하루 총 상한(DAILY_LIMIT)이 소스 합산으로 지켜지는지
  - 반복 실행에도 중복 삽입되지 않는지(idempotency)
  - 신규 건수가 0이면 빌드·배포가 호출되지 않는지(no-change suppression)

모든 테스트는 config.DB_PATH/LOG_DIR 를 임시 경로로 monkeypatch 하고, 텔레그램 알림은
항상 no-op 으로 대체한다 — 외부 부작용(메시지 발송/실제 DB 접근)을 절대 만들지 않는다.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.legal_resources import orchestrator as orch  # noqa: E402


def _fresh_db(tmpdir: Path) -> Path:
    db_path = tmpdir / "legal_resources_test.db"
    schema = orch.config.SCHEMA_PATH.read_text(encoding="utf-8")
    with sqlite3.connect(db_path) as c:
        c.executescript(schema)
    return db_path


class OrchestratorTestCase(unittest.TestCase):
    """공통 격리: DB_PATH/LOG_DIR 를 임시 경로로, 알림은 no-op 으로 대체."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmpdir = Path(self._tmp.name)
        self.db_path = _fresh_db(tmpdir)

        self._patches = [
            mock.patch.object(orch.config, "DB_PATH", self.db_path),
            mock.patch.object(orch.config, "LOG_DIR", tmpdir / "logs"),
            mock.patch.object(orch, "notify", lambda *a, **k: None),
            # config.load_env() reads ~/.env (protected path) and overwrites LAW_OC from the
            # real environment — never allow that during tests; LAW_OC is set explicitly per test.
            mock.patch.object(orch.config, "load_env", lambda: None),
            # Deterministic baseline regardless of the host shell's actual LAW_OC — each test
            # overrides this explicitly when it needs the law.go fallback path enabled.
            mock.patch.object(orch.config, "LAW_OC", ""),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(self._tmp.cleanup)
        for p in self._patches:
            self.addCleanup(p.stop)

    def _gov_contents_count(self, source=None):
        with sqlite3.connect(self.db_path) as c:
            if source:
                return c.execute(
                    "SELECT COUNT(*) FROM gov_contents WHERE source=?", (source,)
                ).fetchone()[0]
            return c.execute("SELECT COUNT(*) FROM gov_contents").fetchone()[0]


def _scourt_row(seq: str) -> dict:
    return {
        "slug": f"scourt-x-{seq}", "title": f"scourt 사건 {seq}",
        "source": "scourt", "source_type": "prec", "category": None,
        "summary": f"scourt 요약 {seq}", "body_md": f"## 핵심 법리\n\n요지 {seq}",
        "key_points": None, "keywords": "대법원",
        "official_url": f"https://www.scourt.go.kr/{seq}",
        "external_id": seq, "published_date": "2026-01-01",
    }


def _lawgo_row(ext_id: str) -> dict:
    return {
        "slug": f"lawgo-{ext_id}", "title": f"법제처 판례 {ext_id}",
        "source": "scourt", "source_type": "prec", "category": None,
        "summary": None, "body_md": None, "key_points": None,
        "keywords": "판례", "official_url": f"https://www.law.go.kr/{ext_id}",
        "external_id": ext_id, "published_date": "2026-01-02",
    }


class TestScourtPrimaryAndDailyLimit(OrchestratorTestCase):
    def test_scourt_alone_fills_limit_without_touching_lawgo(self):
        pool = [_scourt_row(str(i)) for i in range(1, 6)]

        def fake_latest(limit, existing_ids=None, max_pages=5):
            existing_ids = existing_ids or set()
            return [r for r in pool if r["external_id"] not in existing_ids][:limit]

        lawgo_calls = {"n": 0}

        def fake_lawgo_latest(*a, **k):
            lawgo_calls["n"] += 1
            return []

        with mock.patch.object(orch.scourt_rulings, "latest", fake_latest), \
             mock.patch.object(orch.lawgo_api, "latest", fake_lawgo_latest), \
             mock.patch.object(orch.config, "LAW_OC", "dummy-oc"):
            inserted = orch.run_info(2)

        self.assertEqual(inserted, 2)
        self.assertEqual(self._gov_contents_count("scourt"), 2)
        self.assertEqual(lawgo_calls["n"], 0)

    def test_lawgo_fallback_only_fills_remaining_after_scourt(self):
        def fake_scourt_latest(limit, existing_ids=None, max_pages=5):
            return [_scourt_row("only-1")][:limit]

        def fake_lawgo_latest(target, query="", limit=10):
            return [_lawgo_row("l1"), _lawgo_row("l2"), _lawgo_row("l3")][:limit]

        def fake_enrich_prec(row):
            row["summary"] = f"법제처 요지 {row['external_id']}"
            row["body_md"] = f"## 판결요지\n\n{row['summary']}"
            return row

        # INFO_ROTATION 은 day-of-year 로 prec/expc 를 바꿔 도는데, 실행일이 우연히 expc 를
        # 골라 실제(미패치) enrich_expc → 네트워크 호출로 새는 일이 없도록 prec 로 고정한다.
        with mock.patch.object(orch.scourt_rulings, "latest", fake_scourt_latest), \
             mock.patch.object(orch.lawgo_api, "latest", fake_lawgo_latest), \
             mock.patch.object(orch.lawgo_api, "enrich_prec", fake_enrich_prec), \
             mock.patch.object(orch, "INFO_ROTATION", [("prec", "테스트")]), \
             mock.patch.object(orch.config, "LAW_OC", "dummy-oc"):
            inserted = orch.run_info(3)

        self.assertEqual(inserted, 3)
        self.assertEqual(self._gov_contents_count("scourt"), 3)  # scourt 1건 + lawgo(prec→scourt) 2건

    def test_lawgo_skipped_gracefully_when_law_oc_missing(self):
        def fake_scourt_latest(limit, existing_ids=None, max_pages=5):
            return [_scourt_row("solo")][:limit]

        lawgo_calls = {"n": 0}

        def fake_lawgo_latest(*a, **k):
            lawgo_calls["n"] += 1
            return []

        with mock.patch.object(orch.scourt_rulings, "latest", fake_scourt_latest), \
             mock.patch.object(orch.lawgo_api, "latest", fake_lawgo_latest), \
             mock.patch.object(orch.config, "LAW_OC", ""):
            inserted = orch.run_info(5)

        self.assertEqual(inserted, 1)
        self.assertEqual(lawgo_calls["n"], 0)

    def test_scourt_hard_failure_does_not_crash_and_lawgo_still_tried(self):
        def raising_latest(limit, existing_ids=None, max_pages=5):
            raise orch.scourt_rulings.ScourtError("목록 조회 실패(시뮬레이션)")

        def fake_lawgo_latest(target, query="", limit=10):
            return [_lawgo_row("fallback-1")][:limit]

        def fake_enrich_prec(row):
            row["summary"] = "폴백 요지"
            row["body_md"] = "## 판결요지\n\n폴백 요지"
            return row

        with mock.patch.object(orch.scourt_rulings, "latest", raising_latest), \
             mock.patch.object(orch.lawgo_api, "latest", fake_lawgo_latest), \
             mock.patch.object(orch.lawgo_api, "enrich_prec", fake_enrich_prec), \
             mock.patch.object(orch, "INFO_ROTATION", [("prec", "테스트")]), \
             mock.patch.object(orch.config, "LAW_OC", "dummy-oc"):
            inserted = orch.run_info(2)

        self.assertEqual(inserted, 1)
        self.assertEqual(self._gov_contents_count(), 1)


class TestIdempotency(OrchestratorTestCase):
    def test_repeated_run_info_does_not_duplicate(self):
        pool = [_scourt_row("dup-1"), _scourt_row("dup-2")]

        def fake_latest(limit, existing_ids=None, max_pages=5):
            existing_ids = existing_ids or set()
            return [r for r in pool if r["external_id"] not in existing_ids][:limit]

        with mock.patch.object(orch.scourt_rulings, "latest", fake_latest), \
             mock.patch.object(orch.config, "LAW_OC", ""):
            first = orch.run_info(5)
            second = orch.run_info(5)

        self.assertEqual(first, 2)
        self.assertEqual(second, 0)
        self.assertEqual(self._gov_contents_count("scourt"), 2)

    def test_orchestrator_level_guard_even_if_fetcher_ignores_existing_ids(self):
        """가짜 fetcher 가 existing_ids 필터링을 깜빡해도(버그 상황) DB UNIQUE 제약 +
        orchestrator 의 이중 검사 덕분에 절대 중복 삽입되지 않는다."""
        pool = [_scourt_row("buggy-1")]

        def buggy_latest(limit, existing_ids=None, max_pages=5):
            return list(pool)  # existing_ids 무시 — 항상 전체 반환

        with mock.patch.object(orch.scourt_rulings, "latest", buggy_latest), \
             mock.patch.object(orch.config, "LAW_OC", ""):
            first = orch.run_info(5)
            second = orch.run_info(5)
            third = orch.run_info(5)

        self.assertEqual(first, 1)
        self.assertEqual(second, 0)
        self.assertEqual(third, 0)
        self.assertEqual(self._gov_contents_count("scourt"), 1)


class TestBuildDeploySuppression(OrchestratorTestCase):
    def _run_main(self, argv):
        with mock.patch.object(sys, "argv", ["orchestrator.py"] + argv):
            orch.main()

    def test_no_new_items_skips_rebuild(self):
        calls = {"n": 0}

        def fake_rebuild(deploy):
            calls["n"] += 1
            return True

        with mock.patch.object(orch.config, "enabled", lambda: True), \
             mock.patch.object(orch, "run_forms", lambda limit: 0), \
             mock.patch.object(orch, "run_info", lambda limit: 0), \
             mock.patch.object(orch, "rebuild_and_deploy", fake_rebuild):
            self._run_main([])

        self.assertEqual(calls["n"], 0)

    def test_new_items_triggers_rebuild(self):
        calls = {"n": 0}

        def fake_rebuild(deploy):
            calls["n"] += 1
            return True

        with mock.patch.object(orch.config, "enabled", lambda: True), \
             mock.patch.object(orch, "run_forms", lambda limit: 1), \
             mock.patch.object(orch, "run_info", lambda limit: 0), \
             mock.patch.object(orch, "rebuild_and_deploy", fake_rebuild):
            self._run_main([])

        self.assertEqual(calls["n"], 1)

    def test_gate_off_skips_everything(self):
        run_forms_calls = {"n": 0}

        with mock.patch.object(orch.config, "enabled", lambda: False), \
             mock.patch.object(orch, "run_forms", lambda limit: run_forms_calls.update(n=1) or 0):
            self._run_main([])

        self.assertEqual(run_forms_calls["n"], 0)

    def test_dry_run_skips_rebuild_even_when_changed(self):
        calls = {"n": 0}

        def fake_rebuild(deploy):
            calls["n"] += 1
            return True

        with mock.patch.object(orch.config, "enabled", lambda: True), \
             mock.patch.object(orch, "run_forms", lambda limit: 1), \
             mock.patch.object(orch, "run_info", lambda limit: 1), \
             mock.patch.object(orch, "rebuild_and_deploy", fake_rebuild):
            self._run_main(["--dry-run"])

        self.assertEqual(calls["n"], 0)


if __name__ == "__main__":
    unittest.main()
