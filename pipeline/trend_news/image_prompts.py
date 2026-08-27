"""M3 이미지 프롬프트 추출 — 본문 [IMAGE: ...] 마커에서 1:1 비율 3종 생성.

Design Ref: §3.1 ImagePrompts (thumbnail / visual_1 / visual_2).
Plan SC: FR-11 (1:1 이미지 프롬프트 3종 텍스트로 저장).

규칙:
1. trend-news-writer 가 본문에 정확히 3개의 `[IMAGE: 1:1 ...]` 마커를 삽입 (자기점검 체크리스트 강제)
2. 첫번째 = 썸네일 (1단 끝), 두번째 = 시각화1 (2단 끝), 세번째 = 시각화2 (3단 끝)
3. 마커 텍스트만 추출하면 한국어 짧은 묘사. 영문 변환·디테일 강화는 M5 stock_image 단계에서 수행.
4. M3 단계에서는 한국어 마커 텍스트를 그대로 ImagePrompts 에 담아 GDrive 저장.

순수 함수 — 외부 I/O 0.
"""

from __future__ import annotations

import logging
import re

from pipeline.trend_news.types import ImagePrompts

log = logging.getLogger("trend_news.image_prompts")

# `[IMAGE: ...]` 마커. 줄바꿈 미포함, ] 까지.
_MARKER_PATTERN = re.compile(r"\[IMAGE\s*[:：]\s*([^\]]+)\]")


def extract_markers(body_md: str) -> list[str]:
    """본문에서 [IMAGE: ...] 마커 텍스트 (괄호 안 부분) 추출. 순서 유지."""
    return [m.group(1).strip() for m in _MARKER_PATTERN.finditer(body_md)]


def extract_image_prompts(body_md: str) -> ImagePrompts:
    """본문 → ImagePrompts(thumbnail, visual_1, visual_2). 정확히 3개 마커 가정.

    2개 이하면 부족한 슬롯에 generic placeholder 채움. 4개 이상이면 첫 3개만 사용.
    """
    markers = extract_markers(body_md)

    if len(markers) < 3:
        log.warning(
            "Expected 3 [IMAGE: ...] markers, found %d. Filling missing with generic.",
            len(markers),
        )
        # generic placeholder (1:1 비율, 보도사진 스타일)
        defaults = [
            "1:1 보도사진 스타일 — 트렌드 키워드의 핵심 장면",
            "1:1 인포그래픽 — 배경 흐름 시각화",
            "1:1 보도사진 — 영향 받는 이해당사자 또는 상황",
        ]
        while len(markers) < 3:
            markers.append(defaults[len(markers)])

    if len(markers) > 3:
        log.info("Found %d markers, using first 3", len(markers))

    return ImagePrompts(
        thumbnail=markers[0],
        visual_1=markers[1],
        visual_2=markers[2],
    )


def remove_markers(body_md: str) -> str:
    """본문에서 모든 [IMAGE: ...] 마커 제거 (M5 단계에서 실제 이미지 마크다운으로 치환되므로,
    M3 정제 저장 단계에서는 마커를 그대로 두지만, 텍스트 전용 파일에는 제거된 본문 저장 옵션)."""
    return _MARKER_PATTERN.sub("", body_md)
