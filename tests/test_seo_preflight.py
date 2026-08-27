"""pipeline/legal_news/seo/preflight.py + audit_store.py 단위 테스트.

다룬다:
  - search intent 메타데이터 결측 → 결정적 블로커
  - information_gain/evidence 결측 → 결정적 블로커 (근거 있으면 통과)
  - 제목·주제 겹침은 어휘적 '후보 신호'로만 라벨링되고 실제 SERP 겹침으로 절대
    둔갑하지 않는다 — serp_overlap.status 는 실제 근거가 명시적으로 주어지지
    않는 한 항상 'not_measured'
  - internal-link 제안은 existing_corpus 에 실재하는(= url 이 있는) 항목만,
    그리고 limit 개수로 상한
  - gate_decision: shadow 모드는 절대 차단하지 않고, enforce 모드는 결정적
    블로커가 있을 때만 차단
  - audit_store: 감사 기록을 저장하고 다시 읽어올 수 있다(read-back)

전부 stdlib 전용, 외부 API/네트워크/실 DB 접근 없음 — tempfile 기반 sqlite 만 사용.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.legal_news.seo import audit_store  # noqa: E402
from pipeline.legal_news.seo import preflight  # noqa: E402


def _candidate(**overrides):
    base = {
        "title": "비접촉폭행이란 무엇인가",
        "meta_description": "비접촉폭행의 성립 요건과 처벌 수위를 정리한다.",
        "search_intent": "informational",
        "information_gain": {
            "claim": "2026년 개정 양형기준 반영",
            "evidence": ["대법원 2026도1234 판결문 인용"],
        },
    }
    base.update(overrides)
    return base


def _corpus_entry(id_, title, url=None, meta_description=""):
    entry = {"id": id_, "title": title, "meta_description": meta_description}
    if url is not None:
        entry["url"] = url
    return entry


class SearchIntentTests(unittest.TestCase):
    def test_missing_search_intent_is_deterministic_blocker(self):
        report = preflight.evaluate_candidate(_candidate(search_intent=None), [])
        self.assertEqual(report["status"], "block")
        self.assertIn("missing_search_intent", report["reasons"])

    def test_present_search_intent_is_not_a_blocker(self):
        report = preflight.evaluate_candidate(_candidate(search_intent="informational"), [])
        self.assertNotIn("missing_search_intent", report["reasons"])


class InformationGainBlockerTests(unittest.TestCase):
    def test_missing_information_gain_evidence_blocks(self):
        report = preflight.evaluate_candidate(_candidate(information_gain=None), [])
        self.assertEqual(report["status"], "block")
        self.assertIn("missing_information_gain_evidence", report["reasons"])
        self.assertFalse(report["information_gain"]["present"])

    def test_empty_evidence_list_blocks(self):
        report = preflight.evaluate_candidate(
            _candidate(information_gain={"claim": "x", "evidence": []}), []
        )
        self.assertEqual(report["status"], "block")
        self.assertIn("missing_information_gain_evidence", report["reasons"])

    def test_evidence_present_clears_blocker(self):
        report = preflight.evaluate_candidate(_candidate(), [])
        self.assertNotIn("missing_information_gain_evidence", report["reasons"])
        self.assertTrue(report["information_gain"]["present"])


class NoFalseSerpClaimTests(unittest.TestCase):
    def test_serp_overlap_not_measured_by_default(self):
        report = preflight.evaluate_candidate(_candidate(), [])
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_lexical_overlap_never_labeled_as_serp(self):
        corpus = [_corpus_entry(1, "비접촉폭행 성립 요건", url="https://harvester.cloud/post/1/")]
        report = preflight.evaluate_candidate(_candidate(), corpus)
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")
        self.assertTrue(len(report["existing_content_candidates"]) >= 1)
        for cand in report["existing_content_candidates"]:
            self.assertEqual(cand["signal"], "lexical_title_overlap_candidate")
            self.assertNotIn("serp", cand["signal"])

    def test_malformed_serp_evidence_is_ignored_not_trusted(self):
        report = preflight.evaluate_candidate(
            _candidate(), [], serp_evidence={"bogus": True}
        )
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")
        self.assertIn("serp_evidence_malformed_ignored", report["reasons"])

    def test_well_formed_serp_evidence_is_measured(self):
        evidence = {
            "query": "비접촉폭행",
            "overlap_ratio": 0.3,
            "top_results": ["https://search.example/a", "https://search.example/b"],
            "provenance": "manual_serp_review:2026-08-20",
            "observed_at": "2026-08-20T09:00:00+00:00",
        }
        report = preflight.evaluate_candidate(_candidate(), [], serp_evidence=evidence)
        self.assertEqual(report["serp_overlap"]["status"], "measured")
        self.assertEqual(report["serp_overlap"]["overlap_ratio"], 0.3)
        self.assertEqual(report["serp_overlap"]["provenance"], "manual_serp_review:2026-08-20")
        self.assertEqual(report["serp_overlap"]["observed_at"], "2026-08-20T09:00:00+00:00")
        self.assertEqual(
            report["serp_overlap"]["top_results"],
            ["https://search.example/a", "https://search.example/b"],
        )

    def test_serp_evidence_without_optional_top_results_is_still_measured(self):
        evidence = {
            "query": "비접촉폭행",
            "overlap_ratio": 0.5,
            "provenance": "manual_serp_review:2026-08-20",
            "observed_at": "2026-08-20T09:00:00+00:00",
        }
        report = preflight.evaluate_candidate(_candidate(), [], serp_evidence=evidence)
        self.assertEqual(report["serp_overlap"]["status"], "measured")
        self.assertEqual(report["serp_overlap"]["top_results"], [])

    def _base_evidence(self, **overrides):
        base = {
            "query": "비접촉폭행",
            "overlap_ratio": 0.3,
            "provenance": "manual_serp_review:2026-08-20",
            "observed_at": "2026-08-20T09:00:00+00:00",
        }
        base.update(overrides)
        return base

    def test_empty_query_is_not_measured(self):
        report = preflight.evaluate_candidate(
            _candidate(), [], serp_evidence=self._base_evidence(query="   ")
        )
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")
        self.assertIn("serp_evidence_malformed_ignored", report["reasons"])

    def test_missing_provenance_is_not_measured(self):
        evidence = self._base_evidence()
        del evidence["provenance"]
        report = preflight.evaluate_candidate(_candidate(), [], serp_evidence=evidence)
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")
        self.assertIn("serp_evidence_malformed_ignored", report["reasons"])

    def test_empty_provenance_is_not_measured(self):
        report = preflight.evaluate_candidate(
            _candidate(), [], serp_evidence=self._base_evidence(provenance="  ")
        )
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_missing_observed_at_is_not_measured(self):
        evidence = self._base_evidence()
        del evidence["observed_at"]
        report = preflight.evaluate_candidate(_candidate(), [], serp_evidence=evidence)
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_empty_observed_at_is_not_measured(self):
        report = preflight.evaluate_candidate(
            _candidate(), [], serp_evidence=self._base_evidence(observed_at="")
        )
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_overlap_ratio_out_of_range_is_not_measured(self):
        for bad in (-0.01, 1.01, 2, -5):
            with self.subTest(bad=bad):
                report = preflight.evaluate_candidate(
                    _candidate(), [], serp_evidence=self._base_evidence(overlap_ratio=bad)
                )
                self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_overlap_ratio_boundary_values_are_measured(self):
        for ok in (0, 0.0, 1, 1.0, 0.5):
            with self.subTest(ok=ok):
                report = preflight.evaluate_candidate(
                    _candidate(), [], serp_evidence=self._base_evidence(overlap_ratio=ok)
                )
                self.assertEqual(report["serp_overlap"]["status"], "measured")

    def test_non_numeric_overlap_ratio_is_not_measured(self):
        for bad in ("0.3", None, [0.3], {"v": 0.3}):
            with self.subTest(bad=bad):
                report = preflight.evaluate_candidate(
                    _candidate(), [], serp_evidence=self._base_evidence(overlap_ratio=bad)
                )
                self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_boolean_overlap_ratio_is_not_measured(self):
        report = preflight.evaluate_candidate(
            _candidate(), [], serp_evidence=self._base_evidence(overlap_ratio=True)
        )
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_non_finite_overlap_ratio_is_not_measured(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                report = preflight.evaluate_candidate(
                    _candidate(), [], serp_evidence=self._base_evidence(overlap_ratio=bad)
                )
                self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_top_results_not_a_list_is_not_measured(self):
        report = preflight.evaluate_candidate(
            _candidate(), [], serp_evidence=self._base_evidence(top_results="https://example.com/a")
        )
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_top_results_with_non_string_items_is_not_measured(self):
        report = preflight.evaluate_candidate(
            _candidate(), [], serp_evidence=self._base_evidence(top_results=["https://example.com/a", 42])
        )
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_top_results_with_blank_items_is_not_measured(self):
        report = preflight.evaluate_candidate(
            _candidate(), [], serp_evidence=self._base_evidence(top_results=["https://example.com/a", "  "])
        )
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")

    def test_self_asserted_status_cannot_override_validation(self):
        """호출자가 status/measured 를 직접 자기보고해도 유효성 검증을 통과하지 못하면 무시된다."""
        evidence = self._base_evidence()
        del evidence["provenance"]
        evidence["status"] = "measured"  # 자기보고 시도 — 무시되어야 함
        report = preflight.evaluate_candidate(_candidate(), [], serp_evidence=evidence)
        self.assertEqual(report["serp_overlap"]["status"], "not_measured")


class OverlapCandidateTests(unittest.TestCase):
    def test_overlap_candidates_are_scored_and_sorted(self):
        corpus = [
            _corpus_entry(1, "완전히 무관한 상속 이야기", url="https://harvester.cloud/post/1/"),
            _corpus_entry(2, "비접촉폭행 처벌 수위 총정리", url="https://harvester.cloud/post/2/"),
        ]
        report = preflight.evaluate_candidate(_candidate(), corpus)
        ids = [c["id"] for c in report["existing_content_candidates"]]
        self.assertIn(2, ids)
        # 더 많이 겹치는 후보(2)가 무관한 후보(1)보다 앞선다(있다면).
        if 1 in ids:
            self.assertLess(ids.index(2), ids.index(1))

    def test_duplicate_title_exact_match_blocks(self):
        corpus = [_corpus_entry(9, "비접촉폭행이란 무엇인가", url="https://harvester.cloud/post/9/")]
        report = preflight.evaluate_candidate(_candidate(), corpus)
        self.assertEqual(report["status"], "block")
        self.assertIn("duplicate_title_exists", report["reasons"])


class EqualOverlapDeterministicOrderingTests(unittest.TestCase):
    """동률(overlap_ratio 동일) 후보의 정렬 순서는 입력 순서와 무관하게 결정적이어야 한다."""

    def test_equal_overlap_ratio_order_is_stable_regardless_of_input_order(self):
        entry_a = _corpus_entry(1, "비접촉폭행 처벌 기준", url="https://harvester.cloud/post/1/")
        entry_b = _corpus_entry(2, "비접촉폭행 처벌 총정리", url="https://harvester.cloud/post/2/")

        report_forward = preflight.evaluate_candidate(_candidate(), [entry_a, entry_b])
        report_reversed = preflight.evaluate_candidate(_candidate(), [entry_b, entry_a])

        ids_forward = [c["id"] for c in report_forward["existing_content_candidates"]]
        ids_reversed = [c["id"] for c in report_reversed["existing_content_candidates"]]

        # 두 항목의 어휘 겹침 비율이 동일함을 전제로 한다 — 실제로 동률인지 확인.
        ratios = {c["id"]: c["overlap_ratio"] for c in report_forward["existing_content_candidates"]}
        self.assertEqual(ratios[1], ratios[2])

        self.assertEqual(ids_forward, ids_reversed)
        self.assertEqual(ids_forward, sorted(ids_forward))

    def test_equal_overlap_ratio_internal_link_suggestions_are_deterministic(self):
        entry_a = _corpus_entry(5, "비접촉폭행 처벌 기준", url="https://harvester.cloud/post/5/")
        entry_b = _corpus_entry(3, "비접촉폭행 처벌 총정리", url="https://harvester.cloud/post/3/")

        report_forward = preflight.evaluate_candidate(_candidate(), [entry_a, entry_b])
        report_reversed = preflight.evaluate_candidate(_candidate(), [entry_b, entry_a])

        ids_forward = [s["id"] for s in report_forward["internal_link_suggestions"]]
        ids_reversed = [s["id"] for s in report_reversed["internal_link_suggestions"]]
        self.assertEqual(ids_forward, ids_reversed)


class InternalLinkExistenceAndLimitTests(unittest.TestCase):
    def test_suggestions_only_include_entries_with_a_real_url(self):
        corpus = [
            _corpus_entry(1, "이혼 소송 처벌 판례 정리", url="https://harvester.cloud/post/1/"),
            _corpus_entry(2, "이혼 소송 처벌 기준"),  # url 없음 — 존재 미확인, 제안 금지
        ]
        report = preflight.evaluate_candidate(_candidate(), corpus)
        suggested_ids = {s["id"] for s in report["internal_link_suggestions"]}
        self.assertIn(1, suggested_ids)
        self.assertNotIn(2, suggested_ids)
        for s in report["internal_link_suggestions"]:
            self.assertTrue(s["url"])

    def test_suggestions_are_capped_to_limit(self):
        corpus = [
            _corpus_entry(i, f"처벌 수위 이슈 {i}", url=f"https://harvester.cloud/post/{i}/")
            for i in range(1, 11)
        ]
        report = preflight.evaluate_candidate(_candidate(), corpus, internal_link_limit=3)
        self.assertGreater(len(report["internal_link_suggestions"]), 0)
        self.assertLessEqual(len(report["internal_link_suggestions"]), 3)


class GateDecisionTests(unittest.TestCase):
    def test_shadow_mode_never_blocks_even_with_blocker(self):
        report = preflight.evaluate_candidate(_candidate(search_intent=None), [])
        self.assertEqual(report["status"], "block")
        decision = preflight.gate_decision(report, mode="shadow")
        self.assertFalse(decision["blocked"])
        self.assertTrue(decision["would_block"])
        self.assertEqual(decision["mode"], "shadow")

    def test_enforce_mode_blocks_on_deterministic_blocker(self):
        report = preflight.evaluate_candidate(_candidate(search_intent=None), [])
        decision = preflight.gate_decision(report, mode="enforce")
        self.assertTrue(decision["blocked"])

    def test_enforce_mode_allows_clean_candidate(self):
        report = preflight.evaluate_candidate(_candidate(), [])
        self.assertEqual(report["status"], "ok")
        decision = preflight.gate_decision(report, mode="enforce")
        self.assertFalse(decision["blocked"])

    def test_invalid_mode_raises(self):
        report = preflight.evaluate_candidate(_candidate(), [])
        with self.assertRaises(ValueError):
            preflight.gate_decision(report, mode="yolo")

    def test_observed_at_and_source_basis_present(self):
        report = preflight.evaluate_candidate(_candidate(), [], observed_at="2026-08-27T00:00:00+00:00")
        self.assertEqual(report["observed_at"], "2026-08-27T00:00:00+00:00")
        self.assertIn("corpus_size", report["source_basis"])


class AuditStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "audit_test.db"

    def test_record_and_read_back(self):
        report = preflight.evaluate_candidate(_candidate(), [])
        decision = preflight.gate_decision(report, mode="shadow")
        audit_id = audit_store.record_audit(self.db_path, 42, decision["mode"], decision["blocked"], report)
        got = audit_store.read_audit(self.db_path, audit_id)
        self.assertIsNotNone(got)
        self.assertEqual(got["curated_post_id"], 42)
        self.assertEqual(got["mode"], "shadow")
        self.assertEqual(got["report"]["status"], "ok")

    def test_read_latest_for_post_returns_most_recent(self):
        report1 = preflight.evaluate_candidate(_candidate(search_intent=None), [])
        report2 = preflight.evaluate_candidate(_candidate(), [])
        audit_store.record_audit(self.db_path, 7, "shadow", False, report1)
        latest_id = audit_store.record_audit(self.db_path, 7, "shadow", False, report2)
        got = audit_store.read_latest_audit_for_post(self.db_path, 7)
        self.assertEqual(got["id"], latest_id)
        self.assertEqual(got["report"]["status"], "ok")

    def test_read_missing_audit_returns_none(self):
        self.assertIsNone(audit_store.read_audit(self.db_path, 999))

    def test_table_created_lazily_on_ad_hoc_db(self):
        # 스키마 마이그레이션 없이도 최초 기록 시 테이블이 idempotent 하게 생성된다.
        self.assertFalse(self.db_path.exists())
        report = preflight.evaluate_candidate(_candidate(), [])
        audit_store.record_audit(self.db_path, 1, "shadow", False, report)
        with sqlite3.connect(self.db_path) as c:
            names = {r[0] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
        self.assertIn("seo_preflight_audits", names)


if __name__ == "__main__":
    unittest.main()
