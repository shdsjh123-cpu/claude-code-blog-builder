"""M5 마크다운 자동 삽입 — `[IMAGE: ...]` 마커를 실제 이미지 마크다운으로 치환.

Design Ref: §3.1 StockImage, §11.1.
Plan SC: FR-16 (마크다운 자동 삽입, 첫 이미지 = thumbnail_url).

순수 함수 — 외부 I/O 0.

규칙:
1. `[IMAGE: ...]` 마커 첫 번째 = 이미지 0번 (썸네일)
2. 마커 두 번째 = 이미지 1번 (visual_1)
3. 마커 세 번째 = 이미지 2번 (visual_2)
4. 마커 < 이미지 수: 부족한 이미지를 본문 끝에 추가
5. 마커 > 이미지 수: 남은 마커는 그대로 유지 (또는 제거 옵션)
6. alt text: ImagePrompts 의 한국어 묘사 + StockImage 의 photographer 크레딧 (Unsplash 정책)
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pipeline.trend_news.types import StockImage

log = logging.getLogger("trend_news.markdown_injector")

_MARKER_PATTERN = re.compile(r"\[IMAGE\s*[:：][^\]]+\]")


def _build_image_md(img: "StockImage", alt_text: str) -> str:
    """단일 이미지 마크다운 + Unsplash/Pexels 크레딧.

    Unsplash 정책: photographer 이름 표기 + photographer_url 링크 권장.
    Pexels 도 유사 정책. 다만 본문에 외부 URL 0건 정책(style-guide §v1.1 §4)이 있으므로,
    크레딧은 alt 텍스트 안에 inline 으로 (URL 없이 이름만).
    """
    safe_alt = alt_text.replace("[", "(").replace("]", ")")
    if img.photographer:
        safe_alt = f"{safe_alt} (photo: {img.photographer})"
    return f"![{safe_alt}]({img.url})"


def inject(
    body_md: str,
    images: list["StockImage"],
    *,
    alt_texts: list[str] | None = None,
    drop_unused_markers: bool = True,
) -> str:
    """본문의 [IMAGE: ...] 마커들을 실제 이미지 마크다운으로 순차 치환.

    Args:
        body_md: 신문기사 본문 (마커 포함).
        images: 치환할 StockImage 리스트 (순서 유지).
        alt_texts: 마커별 alt 텍스트 override (생략 시 마커 텍스트 사용).
        drop_unused_markers: True면 이미지 부족 시 남은 마커 제거. False면 유지.

    Returns:
        실제 이미지 마크다운이 삽입된 본문. 이미지가 마커보다 많으면 남는 이미지는 본문 끝 추가.
    """
    markers = list(_MARKER_PATTERN.finditer(body_md))
    if not markers and not images:
        return body_md

    n_markers = len(markers)
    n_images = len(images)

    # 마커별 치환 텍스트 결정
    replacements: list[str] = []
    for i, marker in enumerate(markers):
        if i < n_images:
            alt = (
                alt_texts[i] if alt_texts and i < len(alt_texts) else marker.group(0)[7:-1].strip()
            )
            replacements.append(_build_image_md(images[i], alt))
        else:
            # 이미지 부족
            replacements.append("" if drop_unused_markers else marker.group(0))

    # 역순 치환 (offset 영향 회피)
    out = body_md
    for marker, repl in zip(reversed(markers), reversed(replacements)):
        start, end = marker.span()
        out = out[:start] + repl + out[end:]

    # 이미지 > 마커 — 본문 끝에 추가
    if n_images > n_markers:
        extra = []
        for i in range(n_markers, n_images):
            alt = (
                alt_texts[i] if alt_texts and i < len(alt_texts) else f"이미지 {i + 1}"
            )
            extra.append(_build_image_md(images[i], alt))
        out = out.rstrip() + "\n\n" + "\n\n".join(extra) + "\n"

    log.info(
        "Injected %d/%d images (markers=%d)",
        min(n_markers, n_images),
        n_images,
        n_markers,
    )
    return out


def first_thumbnail_url(images: list["StockImage"]) -> str | None:
    """첫 번째 이미지의 URL — ahaDB thumbnail_url 필드용. 없으면 None."""
    if not images:
        return None
    return images[0].url
