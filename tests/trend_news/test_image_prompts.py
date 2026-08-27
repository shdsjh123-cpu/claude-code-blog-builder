"""L1: image_prompts 추출 단위 테스트.

Plan SC: FR-11 (1:1 이미지 프롬프트 3종).
"""

from __future__ import annotations

import pytest

from pipeline.trend_news import image_prompts
from pipeline.trend_news.types import ImagePrompts


SAMPLE_BODY = """# AI 반도체 수출 규제

본문 1단

[IMAGE: 1:1 썸네일 — AI 반도체 웨이퍼 보도사진]

본문 2단

[IMAGE: 1:1 시각화 — 미·중·한 무역 흐름 인포그래픽]

본문 3단

[IMAGE: 1:1 시각화 — 반도체 공장 내부 보도사진]

본문 4단
"""


def test_extract_markers_returns_3() -> None:
    markers = image_prompts.extract_markers(SAMPLE_BODY)
    assert len(markers) == 3
    assert "썸네일" in markers[0]
    assert "인포그래픽" in markers[1]
    assert "공장" in markers[2]


def test_extract_image_prompts_normal() -> None:
    p = image_prompts.extract_image_prompts(SAMPLE_BODY)
    assert isinstance(p, ImagePrompts)
    assert "썸네일" in p.thumbnail
    assert "인포그래픽" in p.visual_1
    assert "공장" in p.visual_2


def test_extract_image_prompts_too_few() -> None:
    """마커가 2개 → 3번째 슬롯에 generic placeholder 채움."""
    body = "# 제목\n\n본문\n[IMAGE: 1:1 a]\n본문\n[IMAGE: 1:1 b]\n끝"
    p = image_prompts.extract_image_prompts(body)
    assert "1:1 a" in p.thumbnail
    assert "1:1 b" in p.visual_1
    # 부족한 visual_2 는 generic
    assert p.visual_2  # 비어있지 않음
    assert len(p.visual_2) > 0


def test_extract_image_prompts_too_many() -> None:
    """마커가 5개 → 첫 3개만 사용."""
    body = "\n".join([f"[IMAGE: 1:1 #{i}]" for i in range(5)])
    p = image_prompts.extract_image_prompts(body)
    assert "#0" in p.thumbnail
    assert "#1" in p.visual_1
    assert "#2" in p.visual_2
    # #3, #4 는 무시


def test_extract_image_prompts_zero() -> None:
    """마커 0개 → 모두 generic 채움. 함수 raise 안 함."""
    body = "# 제목\n\n본문 마커 없음"
    p = image_prompts.extract_image_prompts(body)
    assert p.thumbnail
    assert p.visual_1
    assert p.visual_2
    # 모두 generic 텍스트
    assert "1:1" in p.thumbnail


def test_remove_markers() -> None:
    cleaned = image_prompts.remove_markers(SAMPLE_BODY)
    assert "[IMAGE:" not in cleaned
    # 본문 보존
    assert "본문 1단" in cleaned
    assert "본문 4단" in cleaned


def test_extract_markers_preserves_order() -> None:
    body = "[IMAGE: 1:1 first]\n중간\n[IMAGE: 1:1 second]\n끝\n[IMAGE: 1:1 third]"
    markers = image_prompts.extract_markers(body)
    assert markers == ["1:1 first", "1:1 second", "1:1 third"]
