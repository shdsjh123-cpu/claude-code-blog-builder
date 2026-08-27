"""L1: writer.run_pipeline 단위 테스트.

Design Ref: §8.2 L1-5, L1-6, L1-7.
Plan SC: FR-07 (검수 4 + 린터 2 모두 PASS), FR-08 (Jaccard < 25%).

전략: Anthropic SDK 호출은 모두 monkeypatch 로 mock. subprocess 린터도 monkeypatch.
실제 LLM 호출 0건 = CI 친화적.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from pipeline.trend_news import writer
from pipeline.trend_news.exceptions import ReviewFailed
from pipeline.trend_news.types import (
    NewsArticleDraft,
    ReviewResult,
    WriterPipelineOutput,
)


# ──────────────────────────────────────────────
# Mock helpers
# ──────────────────────────────────────────────

SAMPLE_BODY_MD = """# AI 반도체 수출 규제 강화…국내 기업 영향 본격 분석

미국 정부가 6일 발표한 AI 반도체 수출 규제 강화 조치는 한국 기업에 적지 않은 파장을 예고한다. 정부 발표에 따르면 이번 조치는 첨단 칩 4종을 대상으로 하며, 시행은 다음달 1일부터다.

[IMAGE: 1:1 썸네일 — AI 반도체 웨이퍼와 미국 정부 청사 합성 보도사진]

이번 조치의 배경에는 지난 3월 발표된 동맹국 재정렬 정책이 있는 것으로 분석된다. 복수의 업계 관계자에 따르면, 본 규제는 그 후속 조치로 풀이된다.

[IMAGE: 1:1 시각화 — 미·중·한 반도체 무역 흐름 인포그래픽]

영향은 양방향이다. 국내 반도체 제조사 측에서는 단기 매출 압박을 우려하는 반면, 일부 부품 협력사들은 새로운 우회 시장 기회로 평가한다. 정부 측은 적극적 협상 의지를 밝혔다.

[IMAGE: 1:1 시각화 — 반도체 공장 내부 보도사진]

향후 미·한 통상 회의(다음달 15일 예정)가 1차 분기점이 될 것으로 전망된다. 국내 산업의 대응 속도가 핵심 변수가 될 가능성이 있다.
"""


async def _mock_llm_writer(*args, **kwargs):
    return SAMPLE_BODY_MD


async def _mock_llm_reviewer_pass(*args, **kwargs):
    return json.dumps({
        "category": "신문기사",
        "passed": True,
        "scores": {"objectivity": 0.85, "balance": 0.80, "citation": 0.75, "sensationalism": 0.90},
        "violations": [],
        "cleaned": SAMPLE_BODY_MD,
        "changes": [],
        "newspaperCheck": {
            "fourPartStructureFollowed": True,
            "headlineCompliant": True,
            "imageMarkersCount": 3,
            "wordCount": 1700,
            "mainKeywordCount": 8,
            "externalUrlCount": 0,
        },
    })


async def _mock_llm_reviewer_fail(*args, **kwargs):
    return json.dumps({
        "category": "신문기사",
        "passed": False,
        "scores": {"objectivity": 0.50, "balance": 0.30, "citation": 0.40, "sensationalism": 0.60},
        "violations": [{"axis": "balance", "evidence": "단일 입장만", "severity": "major", "suggestion": "양측 추가"}],
        "cleaned": SAMPLE_BODY_MD,
        "changes": [],
        "newspaperCheck": {
            "fourPartStructureFollowed": True,
            "headlineCompliant": True,
            "imageMarkersCount": 3,
            "wordCount": 1700,
            "mainKeywordCount": 8,
            "externalUrlCount": 0,
        },
    })


def _mock_linters_pass(body_md, keyword):
    return [
        ReviewResult(reviewer="quality-check", passed=True, metadata={}),
        ReviewResult(reviewer="duplicate-check", passed=True, metadata={}),
    ]


def _mock_linters_fail(body_md, keyword):
    return [
        ReviewResult(reviewer="quality-check", passed=False, metadata={"reason": "외부링크 1개"}),
        ReviewResult(reviewer="duplicate-check", passed=True, metadata={}),
    ]


# ──────────────────────────────────────────────
# L1-5: 검수 1 모두 PASS → all_passed=True
# (v1.1.1: 4 → 2 — yusimin·강원국 제거)
# (v1.1.2: 2 → 1 — legal 제거, newspaper 단일)
# ──────────────────────────────────────────────
def test_l1_5_all_reviewers_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """1 검수자(newspaper) PASS + 린터 2 모두 PASS → all_passed=True."""
    # writer 호출 mock (1번)
    call_count = {"writer": 0, "reviewer": 0}

    async def mock_call(system, user, **kwargs):
        # writer 호출인지 reviewer 호출인지 system 프롬프트로 구분
        if "Trend News Writer" in system or "신문기사 톤 본문 작성" in system:
            call_count["writer"] += 1
            return SAMPLE_BODY_MD
        # 검수자 호출 (1명 — PASS)
        call_count["reviewer"] += 1
        return await _mock_llm_reviewer_pass()

    monkeypatch.setattr(writer, "_call_llm", mock_call)
    monkeypatch.setattr(writer, "run_linters", _mock_linters_pass)

    result = asyncio.run(writer.run_pipeline("AI 반도체", max_retry=1))

    assert result.all_passed
    assert call_count["writer"] == 1, f"Writer should be called once, got {call_count['writer']}"
    assert call_count["reviewer"] == 1, f"Should call 1 reviewer, got {call_count['reviewer']}"
    # 린터 2개 + 검수자 1개 = 3개 ReviewResult
    assert len(result.reviews) == 3
    assert all(r.passed for r in result.reviews)


# ──────────────────────────────────────────────
# L1-6: 1회차 실패 → 재시도 → 2회차 PASS
# ──────────────────────────────────────────────
def test_l1_6_retry_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """1회차에 1 검수자 FAIL → 2회차에 모두 PASS → 결국 all_passed=True."""
    state = {"attempt": 0, "writer_calls": 0}

    async def mock_call(system, user, **kwargs):
        if "신문기사 톤 본문 작성" in system or "Trend News Writer" in system:
            state["writer_calls"] += 1
            state["attempt"] += 1
            return SAMPLE_BODY_MD
        # 검수자: 첫번째 attempt 일 때는 fail (newspaper만), 두번째는 모두 pass
        if state["attempt"] == 1:
            if "신문기사 톤 검수자" in system or "News Checker" in system:
                return await _mock_llm_reviewer_fail()
        return await _mock_llm_reviewer_pass()

    monkeypatch.setattr(writer, "_call_llm", mock_call)
    monkeypatch.setattr(writer, "run_linters", _mock_linters_pass)

    result = asyncio.run(writer.run_pipeline("AI 반도체", max_retry=1))

    assert result.all_passed, "After retry should pass"
    assert state["writer_calls"] == 2, f"Should retry once → 2 writer calls, got {state['writer_calls']}"


# ──────────────────────────────────────────────
# L1-7: 2회 모두 FAIL → ReviewFailed
# ──────────────────────────────────────────────
def test_l1_7_max_retry_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """모든 재시도에서 검수 실패 → ReviewFailed raise."""
    async def mock_call(system, user, **kwargs):
        if "신문기사 톤 본문 작성" in system or "Trend News Writer" in system:
            return SAMPLE_BODY_MD
        # 모든 검수자 항상 fail
        return await _mock_llm_reviewer_fail()

    monkeypatch.setattr(writer, "_call_llm", mock_call)
    monkeypatch.setattr(writer, "run_linters", _mock_linters_pass)

    with pytest.raises(ReviewFailed) as exc_info:
        asyncio.run(writer.run_pipeline("AI 반도체", max_retry=1))

    assert exc_info.value.code == "M2_REVIEW_FAILED"
    assert "newspaper" in exc_info.value.failed_reviewers or len(exc_info.value.failed_reviewers) > 0


# ──────────────────────────────────────────────
# 추가: _parse_draft 단위 테스트
# ──────────────────────────────────────────────
def test_parse_draft_extracts_title_and_markers() -> None:
    draft = writer._parse_draft(SAMPLE_BODY_MD, "AI 반도체")
    assert "AI 반도체" in draft.title
    assert "수출 규제" in draft.title
    assert len(draft.image_markers) == 3
    assert draft.word_count > 0


def test_parse_draft_no_h1_uses_first_line() -> None:
    text = "AI 반도체 분석\n\n본문..."
    draft = writer._parse_draft(text, "AI 반도체")
    # `# ` 가 없으면 첫 줄을 제목으로
    assert "AI 반도체" in draft.title


# ──────────────────────────────────────────────
# 추가: _load_system_prompt frontmatter 분리
# ──────────────────────────────────────────────
def test_load_system_prompt_strips_frontmatter(tmp_path) -> None:
    md = tmp_path / "test-agent.md"
    md.write_text(
        "---\nname: test\ndescription: foo\n---\n\nThis is the system prompt body.\n",
        encoding="utf-8",
    )
    result = writer._load_system_prompt(md)
    assert "name: test" not in result
    assert "This is the system prompt body" in result


def test_load_system_prompt_no_frontmatter() -> None:
    """frontmatter 없는 파일은 그대로 반환."""
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write("Just plain content\n")
        path = f.name
    try:
        from pathlib import Path
        result = writer._load_system_prompt(Path(path))
        assert result == "Just plain content"
    finally:
        import os
        os.unlink(path)


# ──────────────────────────────────────────────
# 추가: _merge_cleaned 우선순위 검증
# ──────────────────────────────────────────────
def test_merge_cleaned_newspaper_only() -> None:
    """v1.1.2: legal 제거 후 newspaper 단일 — newspaper의 cleaned 사용."""
    draft = "원본 텍스트"
    reviews = [
        ReviewResult(
            reviewer="newspaper",
            passed=True,
            metadata={"cleaned": "신문 버전"},
        ),
    ]
    final = writer._merge_cleaned(draft, reviews)
    assert final == "신문 버전"


def test_merge_cleaned_ignores_unknown_reviewer() -> None:
    """priority 외 검수자(과거 legal/yusiminstyle 등)의 cleaned는 무시.

    v1.1.2: priority list 가 newspaper 단일이라, 풀에 없는 검수자가 들어와도 영향 없음.
    """
    draft = "원본 텍스트"
    reviews = [
        ReviewResult(
            reviewer="legal",  # priority 에 없음
            passed=True,
            metadata={"cleaned": "법률 버전"},
        ),
    ]
    final = writer._merge_cleaned(draft, reviews)
    # cleaned 적용 안 됨 + changes 도 없으니 원본 그대로
    assert final == "원본 텍스트"


def test_merge_cleaned_uses_changes_when_no_cleaned() -> None:
    """cleaned 없으면 changes 적용."""
    draft = "이번 조치는 좋다"
    reviews = [
        ReviewResult(
            reviewer="newspaper",
            passed=True,
            changes=[
                {"original": "좋다", "replacement": "긍정적으로 평가된다"},
            ],
            metadata={},
        ),
    ]
    final = writer._merge_cleaned(draft, reviews)
    assert "긍정적으로 평가된다" in final


# ──────────────────────────────────────────────
# v1.1.1 신규: _extract_json_object 강건성 테스트 (I-2)
# ──────────────────────────────────────────────
class TestExtractJsonObject:
    """LLM 응답의 다양한 포맷에서 JSON 객체를 안전하게 추출."""

    def test_pure_json(self) -> None:
        text = '{"passed": true, "score": 0.85}'
        assert writer._extract_json_object(text) == text

    def test_json_in_markdown_fence(self) -> None:
        text = '```json\n{"passed": true}\n```'
        result = writer._extract_json_object(text)
        assert result == '{"passed": true}'

    def test_json_in_plain_fence(self) -> None:
        text = '```\n{"passed": false}\n```'
        result = writer._extract_json_object(text)
        assert result == '{"passed": false}'

    def test_json_with_leading_text(self) -> None:
        text = '여기 검수 결과입니다:\n\n{"passed": true, "changes": []}'
        result = writer._extract_json_object(text)
        assert result == '{"passed": true, "changes": []}'

    def test_json_with_trailing_text(self) -> None:
        """이전 버전 (re.search r'\\{.*\\}') 가 trailing 처리 못한 케이스."""
        text = '{"passed": true}\n\n위 결과는 ...'
        result = writer._extract_json_object(text)
        assert result == '{"passed": true}'
        # 파싱도 가능해야 함
        parsed = json.loads(result)
        assert parsed["passed"] is True

    def test_nested_braces(self) -> None:
        """중첩된 객체도 정확히 추출."""
        text = '{"passed": true, "scores": {"objectivity": 0.85, "balance": 0.80}}'
        result = writer._extract_json_object(text)
        assert result == text
        parsed = json.loads(result)
        assert parsed["scores"]["objectivity"] == 0.85

    def test_brace_in_string(self) -> None:
        """문자열 안에 brace 가 있어도 균형 카운팅 유지."""
        text = '{"passed": false, "reason": "이상한 {brace} 포함"}'
        result = writer._extract_json_object(text)
        assert result == text
        parsed = json.loads(result)
        assert "{brace}" in parsed["reason"]

    def test_escaped_quote_in_string(self) -> None:
        """escape 된 따옴표가 있어도 정확 매칭."""
        text = r'{"passed": true, "msg": "He said \"hi\""}'
        result = writer._extract_json_object(text)
        assert result == text
        parsed = json.loads(result)
        assert parsed["msg"] == 'He said "hi"'

    def test_empty_text(self) -> None:
        assert writer._extract_json_object("") is None

    def test_no_brace(self) -> None:
        assert writer._extract_json_object("그냥 일반 텍스트") is None

    def test_unbalanced_brace(self) -> None:
        """짝 안 맞는 brace → None."""
        text = '{"passed": true'
        assert writer._extract_json_object(text) is None

    def test_legal_reviewer_real_world_response(self) -> None:
        """실제 legal 검수자 응답 형태 (코드펜스 + trailing 설명)."""
        text = '''```json
{
  "category": "법률",
  "passed": true,
  "cleaned": "정제된 본문...",
  "changes": [],
  "legalCheck": {
    "citations": ["민법 제750조"],
    "adRuleViolations": [],
    "disclaimerAdded": true,
    "searchQueriesUsed": ["민법 제750조"]
  }
}
```

위 결과는 변호사 광고 규정에 부합합니다.'''
        result = writer._extract_json_object(text)
        assert result is not None
        parsed = json.loads(result)
        assert parsed["passed"] is True
        assert parsed["legalCheck"]["disclaimerAdded"] is True
