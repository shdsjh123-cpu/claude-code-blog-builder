"""L1: cleaner 단위 테스트.

Design Ref: §8.2 L1-8, L1-9.
Plan SC: FR-09 (출처 흔적 정제).
"""

from __future__ import annotations

import pytest

from pipeline.trend_news import cleaner


# ──────────────────────────────────────────────
# L1-8: URL + 출처 라인 제거
# ──────────────────────────────────────────────

def test_l1_8_strip_urls() -> None:
    text = (
        "본문 시작\n\n"
        "관련 통계는 https://example.com/stats 에서 확인 가능하다.\n\n"
        "추가 자료: http://news.example.com/article-12345\n\n"
        "본문 끝"
    )
    cleaned = cleaner.strip_urls(text)
    assert "https://" not in cleaned
    assert "http://" not in cleaned
    # 본문 텍스트는 보존
    assert "본문 시작" in cleaned
    assert "본문 끝" in cleaned


def test_l1_8_strip_source_lines() -> None:
    text = (
        "신문기사 본문 1단\n"
        "출처: 한국은행 4월 보고서\n\n"
        "본문 2단\n"
        "Source: Reuters, 2026-04-15\n\n"
        "본문 3단\n"
        "참고: 추가 자료 다수\n\n"
        "본문 끝"
    )
    cleaned = cleaner.strip_source_lines(text)
    assert "출처:" not in cleaned
    assert "Source:" not in cleaned
    assert "참고:" not in cleaned
    # 본문 보존
    assert "신문기사 본문 1단" in cleaned
    assert "본문 끝" in cleaned


def test_l1_8_clean_traces_full_pipeline() -> None:
    """모든 단계 통합 — 5개 URL + 3개 출처 라인 모두 제거."""
    text = (
        "# 제목\n\n"
        "본문 1단입니다. https://example.com 참조.\n"
        "출처: 정부 발표\n\n"
        "본문 2단. http://test.org/foo 도 있음.\n"
        "Source: Official report\n\n"
        "본문 3단. https://news.com\n"
        "참고: 보조 자료\n\n"
        "본문 4단."
    )
    cleaned = cleaner.clean_traces(text)
    # URL 5개 모두 제거
    assert "https://" not in cleaned
    assert "http://" not in cleaned
    # 출처 라인 3개 모두 제거
    assert "출처:" not in cleaned
    assert "Source:" not in cleaned
    assert "참고:" not in cleaned
    # 본문 보존
    for txt in ["본문 1단", "본문 2단", "본문 3단", "본문 4단"]:
        assert txt in cleaned, f"{txt} 본문 누락"


# ──────────────────────────────────────────────
# L1-9: AI 자기지시 제거
# ──────────────────────────────────────────────

def test_l1_9_strip_ai_selfreference() -> None:
    text = (
        "본문 시작\n"
        "이 글은 AI가 분석한 자료를 바탕으로 작성되었다.\n"
        "본문 중간\n"
        "Claude가 정리한 핵심 포인트는 다음과 같다.\n"
        "본문 끝\n"
    )
    cleaned = cleaner.strip_ai_selfreference(text)
    # AI 흔적 라인 제거
    assert "AI가 분석한" not in cleaned
    assert "Claude가 정리한" not in cleaned
    # 본문 보존
    assert "본문 시작" in cleaned
    assert "본문 중간" in cleaned
    assert "본문 끝" in cleaned


def test_l1_9_strip_meta_self() -> None:
    text = (
        "신문기사\n"
        "본 글은 AI 챗봇이 생성한 결과를 인간이 수정한 것이다.\n"
        "필자는 AI 어시스턴트로서 다음을 강조한다.\n"
        "정상 본문\n"
    )
    cleaned = cleaner.strip_ai_selfreference(text)
    assert "본 글은 AI" not in cleaned
    assert "필자는 AI" not in cleaned
    assert "정상 본문" in cleaned


# ──────────────────────────────────────────────
# 추가: footer 제거
# ──────────────────────────────────────────────

def test_strip_footer_kor_date() -> None:
    text = "본문 끝\n\n2026-05-09 작성\n작성자: 익명\n"
    cleaned = cleaner.strip_footer(text)
    assert "2026-05-09 작성" not in cleaned
    assert "작성자:" not in cleaned


def test_strip_footer_eng() -> None:
    text = "Body end\n\nWritten: 2026-05-09\nAuthor: AI Assistant\n"
    cleaned = cleaner.strip_footer(text)
    assert "Written:" not in cleaned
    assert "Author:" not in cleaned


# ──────────────────────────────────────────────
# 추가: frontmatter 분리
# ──────────────────────────────────────────────

def test_split_frontmatter_with_yaml() -> None:
    text = (
        "---\n"
        "keyword: AI 반도체\n"
        "image_prompts:\n"
        "  thumbnail: 1:1 보도사진\n"
        "  visual_1: 1:1 인포그래픽\n"
        "  visual_2: 1:1 사진\n"
        "---\n"
        "# 제목\n\n본문..."
    )
    meta, body = cleaner.split_frontmatter(text)
    assert meta["keyword"] == "AI 반도체"
    assert meta["image_prompts"]["thumbnail"] == "1:1 보도사진"
    assert body.startswith("# 제목")


def test_split_frontmatter_without() -> None:
    text = "# 제목\n\n본문 내용"
    meta, body = cleaner.split_frontmatter(text)
    assert meta == {}
    assert body == text


def test_split_frontmatter_invalid_yaml_safe() -> None:
    """잘못된 YAML도 ({}, original) 반환 — raise 안 함."""
    text = "---\nkey: : : value\n---\n본문"
    meta, body = cleaner.split_frontmatter(text)
    # invalid 시 graceful: meta 빈 dict 또는 body == text
    assert isinstance(meta, dict)


# ──────────────────────────────────────────────
# 추가: 공백 축소 + 통합 정제 (frontmatter + URL + AI + footer)
# ──────────────────────────────────────────────

def test_clean_traces_complex_input() -> None:
    text = (
        "---\n"
        "keyword: AI 반도체\n"
        "---\n\n"
        "# AI 반도체 수출 규제 강화\n\n\n"
        "1단 본문. 출처: 정부 발표\n\n\n\n"
        "관련 자료: https://example.com/regulation\n\n"
        "이 글은 AI가 정리한 자료다.\n\n"
        "2단 본문.\n\n\n"
        "Author: Claude\n"
        "2026-05-09 작성\n"
    )
    cleaned = cleaner.clean_traces(text)
    # frontmatter 제거됨
    assert "keyword: AI 반도체" not in cleaned
    # URL 제거됨
    assert "https://" not in cleaned
    # 출처 제거됨
    assert "출처:" not in cleaned
    # AI 흔적 제거됨
    assert "AI가 정리한" not in cleaned
    # footer 제거됨
    assert "2026-05-09 작성" not in cleaned
    assert "Author:" not in cleaned
    # 본문 보존
    assert "AI 반도체 수출 규제 강화" in cleaned
    assert "1단 본문" in cleaned
    assert "2단 본문" in cleaned
    # 3+ 빈 줄이 2줄로 축소되어 있어야
    assert "\n\n\n" not in cleaned


# ──────────────────────────────────────────────
# 추가: 정제 후 본문 글자수 합리적 보존
# ──────────────────────────────────────────────

def test_clean_traces_preserves_korean_text() -> None:
    text = "한국어 본문이 잘 보존되어야 한다. 단어가 잘리지 않아야 한다."
    cleaned = cleaner.clean_traces(text)
    assert cleaned == text  # 정제할 게 없으면 입력 그대로 (양 끝 공백만 strip)
