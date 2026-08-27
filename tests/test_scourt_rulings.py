"""fetchers/scourt_rulings.py 단위 테스트 — 네트워크 접근 없이 결정론적으로 검증.

다룬다:
  - EUC-KR 계열 디코딩 (meta charset 감지 + 폴백)
  - 목록 HTML 파싱
  - ◇/☞ 기호 기반 상세 페이지 파싱 (명시적 소제목이 없는 실제 대법원 보도자료 관행)
  - 구조가 전혀 없거나 깨진(malformed) 상세 페이지에서도 예외 없이 안전하게 폴백
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.legal_resources.fetchers import scourt_rulings as sr


class TestDecodeKrWeb(unittest.TestCase):
    def test_decodes_euc_kr_with_meta_charset(self):
        html = '<html><head><meta charset="EUC-KR"></head><body>대법원 판결</body></html>'
        raw = html.encode("euc-kr")
        out = sr.decode_krweb(raw)
        self.assertIn("대법원 판결", out)

    def test_decodes_cp949_without_meta_charset(self):
        # cp949 전용 확장 한자/기호가 없는 일반 텍스트는 euc-kr 로도 디코딩되지만,
        # meta charset 이 없을 때 폴백 순서(euc-kr → cp949 → utf-8)가 예외 없이 동작해야 한다.
        html = "<html><body>선고 사건번호 2024다12345</body></html>"
        raw = html.encode("cp949")
        out = sr.decode_krweb(raw)
        self.assertIn("사건번호", out)

    def test_decodes_utf8_fallback(self):
        html = "<html><body>대법원 주요판결 UTF-8</body></html>"
        raw = html.encode("utf-8")
        out = sr.decode_krweb(raw)
        self.assertIn("UTF-8", out)

    def test_never_raises_on_garbage_bytes(self):
        raw = b"\xff\xfe\x00\x01\x02broken\xfa\xfb"
        out = sr.decode_krweb(raw)
        self.assertIsInstance(out, str)

    def test_is_deterministic(self):
        raw = "동일 입력 반복 디코딩".encode("euc-kr")
        self.assertEqual(sr.decode_krweb(raw), sr.decode_krweb(raw))


class TestParseList(unittest.TestCase):
    LIST_HTML = """
    <table><tbody>
    <tr><td><a href="/supreme/news/NewsViewAction2.work?seqnum=1001&gubun=4&type=5">
        임대차보증금 반환청구 사건</a></td><td>2026.08.20</td></tr>
    <tr><td><a href="/supreme/news/NewsViewAction2.work?seqnum=1002&gubun=4&type=5">
        손해배상(기) 사건</a></td><td>2026.08.19</td></tr>
    </tbody></table>
    """

    def test_extracts_rows_with_seqnum_and_title(self):
        rows = sr.parse_list(self.LIST_HTML)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["seqnum"], "1001")
        self.assertIn("임대차보증금", rows[0]["title"])
        self.assertTrue(rows[0]["official_url"].startswith("https://www.scourt.go.kr"))

    def test_dedupes_repeated_seqnum(self):
        html = self.LIST_HTML + self.LIST_HTML
        rows = sr.parse_list(html)
        self.assertEqual(len(rows), 2)

    def test_empty_html_returns_empty_list(self):
        self.assertEqual(sr.parse_list(""), [])

    def test_extracts_list_date_when_present(self):
        rows = sr.parse_list(self.LIST_HTML)
        self.assertEqual(rows[0]["list_date"], "2026-08-20")


class TestSymbolBasedDetailParsing(unittest.TestCase):
    """실제 대법원 보도자료는 '판시사항' 류 명시적 소제목 대신
    ◇ 로 감싼 소제목 + ☞ 콜아웃을 쓰는 경우가 많다."""

    DETAIL_HTML_WITH_SYMBOLS = """
    <html><body>
    <div>
    2024다12345 임대차보증금 반환청구<br>
    2026. 3. 15. 선고<br>
    <p>◇ 사건개요 ◇</p>
    <p>임차인 甲은 임대인 乙을 상대로 임대차보증금 반환을 구하는 소를 제기하였다.</p>
    <p>◇ 대법원의 판단 ◇</p>
    <p>대법원은 원심 판결을 파기하고 사건을 원심법원에 환송하였다.</p>
    <p>☞ 이 판결은 임대차보증금 반환채무의 이행기 산정 기준을 최초로 명시한 판결이다.</p>
    </div>
    </body></html>
    """

    def test_split_sections_recognizes_symbol_headers(self):
        lines = sr._extract_block_text(self.DETAIL_HTML_WITH_SYMBOLS).split("\n")
        sections = sr.split_sections(lines)
        self.assertIsNotNone(sections)
        self.assertIn("임차인", sections["사건 개요"])
        self.assertIn("파기", sections["대법원 판단"])

    def test_callout_line_excluded_from_sections_body(self):
        lines = sr._extract_block_text(self.DETAIL_HTML_WITH_SYMBOLS).split("\n")
        sections = sr.split_sections(lines)
        joined = " ".join(sections.values())
        self.assertNotIn("☞", joined)

    def test_extract_callouts_strips_symbol(self):
        lines = sr._extract_block_text(self.DETAIL_HTML_WITH_SYMBOLS).split("\n")
        callouts = sr.extract_callouts(lines)
        self.assertEqual(len(callouts), 1)
        self.assertFalse(callouts[0].startswith("☞"))
        self.assertIn("이행기 산정 기준", callouts[0])

    def test_normalize_uses_callout_as_top_key_point(self):
        row = {"seqnum": "9001", "title": "임대차보증금 반환청구 사건",
               "official_url": "https://www.scourt.go.kr/x", "list_date": "2026-03-10"}
        out = sr.normalize(row, self.DETAIL_HTML_WITH_SYMBOLS)
        self.assertEqual(out["source"], "scourt")
        self.assertEqual(out["source_type"], "prec")
        self.assertEqual(out["external_id"], "9001")
        self.assertEqual(out["published_date"], "2026-03-15")
        self.assertIn("2024다12345", out["title"])
        import json
        points = json.loads(out["key_points"])
        self.assertIn("이행기 산정 기준", points[0])
        self.assertIn("사건 개요", out["body_md"])
        self.assertIn("대법원 판단", out["body_md"])

    def test_normalize_is_deterministic(self):
        row = {"seqnum": "9001", "title": "임대차보증금 반환청구 사건",
               "official_url": "https://www.scourt.go.kr/x", "list_date": "2026-03-10"}
        a = sr.normalize(row, self.DETAIL_HTML_WITH_SYMBOLS)
        b = sr.normalize(row, self.DETAIL_HTML_WITH_SYMBOLS)
        self.assertEqual(a, b)


class TestMalformedDetail(unittest.TestCase):
    """상세 페이지가 깨졌거나(구조 없음/빈 문자열/half-tag) 예외 없이 안전한 값으로 폴백해야 한다."""

    def test_empty_detail_html_falls_back_to_title(self):
        row = {"seqnum": "1", "title": "제목만 있는 사건",
               "official_url": "https://www.scourt.go.kr/x", "list_date": "2026-01-01"}
        out = sr.normalize(row, "")
        self.assertEqual(out["summary"], "제목만 있는 사건")
        self.assertEqual(out["body_md"], "")
        self.assertIsNone(out["key_points"])
        self.assertEqual(out["published_date"], "2026-01-01")

    def test_no_recognizable_structure_uses_extractive_fallback(self):
        row = {"seqnum": "2", "title": "구조 없는 사건",
               "official_url": "https://www.scourt.go.kr/x", "list_date": "2026-01-02"}
        html = "<html><body><p>그냥 평범한 본문 문단입니다. 소제목이 전혀 없습니다.</p></body></html>"
        out = sr.normalize(row, html)
        self.assertIn("그냥 평범한 본문", out["body_md"])
        self.assertTrue(out["summary"])

    def test_truncated_unclosed_tags_do_not_raise(self):
        row = {"seqnum": "3", "title": "깨진 HTML 사건",
               "official_url": "https://www.scourt.go.kr/x", "list_date": None}
        broken = "<html><body><p>닫히지 않은 태그 <div><span>내용"
        try:
            out = sr.normalize(row, broken)
        except Exception as e:  # pragma: no cover - 실패 시 즉시 원인 노출
            self.fail(f"normalize() raised on malformed HTML: {e}")
        self.assertIsInstance(out, dict)
        self.assertEqual(out["external_id"], "3")

    def test_garbage_bytes_decoded_then_normalized_without_raising(self):
        raw = b"\xff\xfe\x00broken\xfa<p>\xfb</p>"
        decoded = sr.decode_krweb(raw)
        row = {"seqnum": "4", "title": "인코딩 깨진 사건",
               "official_url": "https://www.scourt.go.kr/x", "list_date": "2026-01-04"}
        out = sr.normalize(row, decoded)
        self.assertIsInstance(out, dict)
        self.assertEqual(out["published_date"], "2026-01-04")

    def test_latest_skips_individual_detail_failures(self):
        """상세 조회/파싱 1건이 예외를 던져도 latest() 전체가 죽지 않고 나머지는 계속 처리한다."""
        rows = [
            {"seqnum": "10", "title": "정상 건 A",
             "official_url": "https://www.scourt.go.kr/a", "list_date": "2026-02-01"},
            {"seqnum": "11", "title": "실패 건",
             "official_url": "https://www.scourt.go.kr/b", "list_date": "2026-02-02"},
            {"seqnum": "12", "title": "정상 건 B",
             "official_url": "https://www.scourt.go.kr/c", "list_date": "2026-02-03"},
        ]

        def fake_fetch_list_page(page_index=1):
            return rows if page_index == 1 else []

        def fake_fetch_detail_html(seqnum):
            if seqnum == "11":
                raise RuntimeError("boom")
            return "<html><body><p>정상 본문 내용입니다.</p></body></html>"

        orig_list, orig_detail, orig_sleep = (
            sr.fetch_list_page, sr.fetch_detail_html, sr.time.sleep,
        )
        sr.fetch_list_page = fake_fetch_list_page
        sr.fetch_detail_html = fake_fetch_detail_html
        sr.time.sleep = lambda *_: None
        try:
            out = sr.latest(limit=10)
        finally:
            sr.fetch_list_page, sr.fetch_detail_html, sr.time.sleep = (
                orig_list, orig_detail, orig_sleep,
            )
        self.assertEqual({r["external_id"] for r in out}, {"10", "12"})


if __name__ == "__main__":
    unittest.main()
