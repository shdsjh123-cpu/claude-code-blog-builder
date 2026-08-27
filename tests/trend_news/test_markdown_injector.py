"""L1: markdown_injector 단위 테스트.

Design Ref: §8.2 L1-13, L1-14.
Plan SC: FR-16 (마크다운 자동 삽입).
"""

from __future__ import annotations

from pipeline.trend_news import markdown_injector
from pipeline.trend_news.types import StockImage


def _img(url: str, photographer: str = "Test User") -> StockImage:
    return StockImage(
        url=url,
        provider="unsplash",
        photographer=photographer,
        photographer_url=f"https://unsplash.com/@{photographer.lower().replace(' ', '_')}",
        license="Unsplash License",
        alt_text="alt",
        width=1000,
        height=1000,
    )


# ──────────────────────────────────────────────
# L1-13: 마커 3개 정확 치환
# ──────────────────────────────────────────────

def test_l1_13_markers_3_images_3() -> None:
    body = (
        "1단 본문\n\n"
        "[IMAGE: 1:1 썸네일 — desc1]\n\n"
        "2단 본문\n\n"
        "[IMAGE: 1:1 시각화 — desc2]\n\n"
        "3단 본문\n\n"
        "[IMAGE: 1:1 시각화 — desc3]\n\n"
        "4단 본문"
    )
    images = [
        _img("https://images.unsplash.com/photo-1.jpg", "Alice"),
        _img("https://images.unsplash.com/photo-2.jpg", "Bob"),
        _img("https://images.unsplash.com/photo-3.jpg", "Carol"),
    ]
    out = markdown_injector.inject(body, images)
    # 3 마커 모두 ![alt](url) 으로 치환
    assert "[IMAGE:" not in out
    assert "https://images.unsplash.com/photo-1.jpg" in out
    assert "https://images.unsplash.com/photo-2.jpg" in out
    assert "https://images.unsplash.com/photo-3.jpg" in out
    # 크레딧 표기
    assert "Alice" in out
    assert "Bob" in out
    assert "Carol" in out
    # 마크다운 형식
    assert out.count("![") == 3


# ──────────────────────────────────────────────
# L1-14: 마커 2개 + 이미지 3개 → 본문 끝에 1개 추가
# ──────────────────────────────────────────────

def test_l1_14_more_images_than_markers() -> None:
    body = "1단\n[IMAGE: 1:1 썸네일]\n2단\n[IMAGE: 1:1 v1]\n3단"
    images = [
        _img("https://x.com/1.jpg", "Alice"),
        _img("https://x.com/2.jpg", "Bob"),
        _img("https://x.com/3.jpg", "Carol"),  # 추가됨
    ]
    out = markdown_injector.inject(body, images)
    assert "https://x.com/1.jpg" in out
    assert "https://x.com/2.jpg" in out
    assert "https://x.com/3.jpg" in out, "extra image should be appended at end"
    # 본문 끝에 추가
    assert out.rstrip().endswith(")"), "extra image markdown at end"


# ──────────────────────────────────────────────
# 추가: 마커 3개 + 이미지 2개 → 마지막 마커 제거 (drop_unused_markers=True)
# ──────────────────────────────────────────────

def test_fewer_images_drops_marker() -> None:
    body = "1단\n[IMAGE: a]\n2단\n[IMAGE: b]\n3단\n[IMAGE: c]\n끝"
    images = [_img("https://x/1"), _img("https://x/2")]
    out = markdown_injector.inject(body, images, drop_unused_markers=True)
    assert "https://x/1" in out
    assert "https://x/2" in out
    assert "[IMAGE:" not in out, "third marker should be dropped"


# ──────────────────────────────────────────────
# 추가: drop_unused_markers=False 에서는 미사용 마커 유지
# ──────────────────────────────────────────────

def test_fewer_images_keeps_marker() -> None:
    body = "[IMAGE: a]\n[IMAGE: b]\n[IMAGE: c]"
    images = [_img("https://x/1"), _img("https://x/2")]
    out = markdown_injector.inject(body, images, drop_unused_markers=False)
    assert "https://x/1" in out
    assert "[IMAGE: c]" in out, "third marker should remain"


# ──────────────────────────────────────────────
# 추가: 빈 입력 안전
# ──────────────────────────────────────────────

def test_empty_inputs() -> None:
    assert markdown_injector.inject("", []) == ""
    # 마커 없는 본문, 이미지 없으면 그대로
    body = "마커 없는 본문"
    assert markdown_injector.inject(body, []) == body


# ──────────────────────────────────────────────
# 추가: 마커 0개 + 이미지 3개 → 모두 본문 끝에 추가
# ──────────────────────────────────────────────

def test_no_markers_all_appended() -> None:
    body = "마커 없는 본문 1\n2단\n3단"
    images = [_img("https://x/1"), _img("https://x/2"), _img("https://x/3")]
    out = markdown_injector.inject(body, images)
    for url in ["https://x/1", "https://x/2", "https://x/3"]:
        assert url in out
    assert "마커 없는 본문 1" in out


# ──────────────────────────────────────────────
# 추가: alt_text 안에 [, ] 안전 처리
# ──────────────────────────────────────────────

def test_alt_text_brackets_escaped() -> None:
    body = "[IMAGE: alt with [brackets]]"
    images = [_img("https://x/1")]
    out = markdown_injector.inject(body, images)
    # alt 안의 [ ] 가 ( ) 로 치환되어 마크다운 깨짐 방지
    assert "![" in out
    # 깨진 마크다운 패턴 검사
    assert out.count("](") == 1


# ──────────────────────────────────────────────
# 추가: first_thumbnail_url
# ──────────────────────────────────────────────

def test_first_thumbnail_url() -> None:
    images = [
        _img("https://x.com/first.jpg"),
        _img("https://x.com/second.jpg"),
    ]
    assert markdown_injector.first_thumbnail_url(images) == "https://x.com/first.jpg"
    assert markdown_injector.first_thumbnail_url([]) is None
