"""L1: publish 단위 테스트.

Design Ref: §8.2 L1-15, L1-16, L1-17.
Plan SC: FR-17 (POST + PUT publish), FR-18 (게시 성공 상태 갱신).

전략: stock_image.search + ahaDB POST/PUT 모두 monkeypatch mock.
"""

from __future__ import annotations

import pytest

from pipeline.trend_news import publish
from pipeline.trend_news.exceptions import (
    AhaDbDuplicate,
    AhaDbTokenExpired,
    UserNotConfirmedError,
)
from pipeline.trend_news.types import StockImage


def _img(idx: int) -> StockImage:
    return StockImage(
        url=f"https://images.unsplash.com/photo-{idx}.jpg",
        provider="unsplash",
        photographer=f"User{idx}",
        photographer_url=f"https://unsplash.com/@user{idx}",
        license="Unsplash License",
        alt_text=f"alt {idx}",
        width=1000,
        height=1000,
    )


SAMPLE_BODY = (
    "1단 본문\n\n[IMAGE: 1:1 썸네일]\n\n"
    "2단 본문\n\n[IMAGE: 1:1 시각화]\n\n"
    "3단 본문\n\n[IMAGE: 1:1 시각화]\n\n"
    "4단 본문"
)


# ──────────────────────────────────────────────
# L1-15: 정상 흐름 — 이미지 검색 + POST + PUT publish
# ──────────────────────────────────────────────

def test_l1_15_normal_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    """user_confirmed=True + Unsplash 3개 + ahaDB 정상 → PublishResult 반환."""
    # AHADB_TOKEN 강제 셋
    monkeypatch.setenv("AHADB_TOKEN", "fake-token")
    # config 에서 import 된 상수도 갱신
    monkeypatch.setattr(publish, "AHADB_TOKEN", "fake-token")

    # stock_image.search mock
    monkeypatch.setattr(
        publish.stock_image,
        "search",
        lambda *a, **kw: [_img(0), _img(1), _img(2)],
    )

    # _create_with_slug + _publish_post mock
    create_calls: list[dict] = []

    def fake_create(*, title, content, keyword, thumbnail_url=None, persona_slug=None):
        create_calls.append(
            {
                "title": title,
                "content": content,
                "keyword": keyword,
                "thumbnail_url": thumbnail_url,
                "persona_slug": persona_slug,
            }
        )
        return 1247, "ai-bandojae-suchul-gyuje-a4f9c2"

    monkeypatch.setattr(publish, "_create_with_slug", fake_create)

    publish_calls: list[int] = []

    def fake_publish(post_id):
        publish_calls.append(post_id)
        return {"ok": True}

    monkeypatch.setattr(publish, "_publish_post", fake_publish)

    result = publish.run(
        title="AI 반도체 수출 규제 강화…국내 기업 영향 본격 분석",
        body_md=SAMPLE_BODY,
        keyword="AI 반도체",
        user_confirmed=True,
        image_count=3,
        image_seed=42,
    )

    # PublishResult 검증
    assert result.post_id == 1247
    assert result.slug == "ai-bandojae-suchul-gyuje-a4f9c2"
    assert "/p/" in result.live_url
    assert len(result.images) == 3

    # POST 호출 검증
    assert len(create_calls) == 1
    call = create_calls[0]
    assert call["title"].startswith("AI 반도체")
    # 본문에 이미지 마크다운 삽입됨
    assert "https://images.unsplash.com/photo-0.jpg" in call["content"]
    assert "https://images.unsplash.com/photo-1.jpg" in call["content"]
    assert "https://images.unsplash.com/photo-2.jpg" in call["content"]
    # [IMAGE: ...] 마커는 모두 치환됨
    assert "[IMAGE:" not in call["content"]
    # thumbnail = 첫번째 이미지
    assert call["thumbnail_url"] == "https://images.unsplash.com/photo-0.jpg"

    # PUT publish 호출 검증
    assert publish_calls == [1247]


# ──────────────────────────────────────────────
# L1-16: user_confirmed=False → UserNotConfirmedError
# ──────────────────────────────────────────────

def test_l1_16_user_not_confirmed_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AHADB_TOKEN", "fake-token")
    with pytest.raises(UserNotConfirmedError) as exc:
        publish.run(
            title="제목",
            body_md=SAMPLE_BODY,
            keyword="AI 반도체",
            user_confirmed=False,  # 가드 위반
        )
    assert exc.value.code == "M5_USER_NOT_CONFIRMED"


# ──────────────────────────────────────────────
# L1-17: ahaDB 401 → AhaDbTokenExpired
# ──────────────────────────────────────────────

def test_l1_17_ahadb_401(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AHADB_TOKEN", "fake-bad-token")
    monkeypatch.setattr(publish, "AHADB_TOKEN", "fake-bad-token")

    monkeypatch.setattr(
        publish.stock_image,
        "search",
        lambda *a, **kw: [_img(0), _img(1), _img(2)],
    )

    def fake_create(**kw):
        raise AhaDbTokenExpired("ahaDB 401: invalid token")

    monkeypatch.setattr(publish, "_create_with_slug", fake_create)

    with pytest.raises(AhaDbTokenExpired) as exc:
        publish.run(
            title="제목",
            body_md=SAMPLE_BODY,
            keyword="AI 반도체",
            user_confirmed=True,
        )
    assert exc.value.code == "M5_AHADB_TOKEN_EXPIRED"


# ──────────────────────────────────────────────
# 추가: ahaDB 409 (중복) → AhaDbDuplicate
# ──────────────────────────────────────────────

def test_ahadb_409_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AHADB_TOKEN", "fake-token")
    monkeypatch.setattr(publish, "AHADB_TOKEN", "fake-token")
    monkeypatch.setattr(
        publish.stock_image,
        "search",
        lambda *a, **kw: [_img(0), _img(1), _img(2)],
    )

    def fake_create(**kw):
        raise AhaDbDuplicate("동일 hash")

    monkeypatch.setattr(publish, "_create_with_slug", fake_create)

    with pytest.raises(AhaDbDuplicate):
        publish.run(
            title="제목",
            body_md=SAMPLE_BODY,
            keyword="AI 반도체",
            user_confirmed=True,
        )


# ──────────────────────────────────────────────
# 추가: 이미지 없을 때(NoStockImagesError) 발행 차단
# ──────────────────────────────────────────────

def test_no_images_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    from pipeline.trend_news.exceptions import NoStockImagesError

    monkeypatch.setenv("AHADB_TOKEN", "fake-token")

    def fake_search(*a, **kw):
        raise NoStockImagesError("no images")

    monkeypatch.setattr(publish.stock_image, "search", fake_search)

    with pytest.raises(NoStockImagesError):
        publish.run(
            title="제목",
            body_md=SAMPLE_BODY,
            keyword="존재안하는키워드",
            user_confirmed=True,
        )


# ──────────────────────────────────────────────
# 추가: live_url 형식 — slug 있을 때 /p/<slug>
# ──────────────────────────────────────────────

def test_live_url_uses_slug(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AHADB_TOKEN", "fake-token")
    monkeypatch.setattr(publish, "AHADB_TOKEN", "fake-token")
    monkeypatch.setattr(
        publish.stock_image, "search", lambda *a, **kw: [_img(0), _img(1), _img(2)]
    )
    monkeypatch.setattr(
        publish, "_create_with_slug", lambda **kw: (123, "my-test-slug")
    )
    monkeypatch.setattr(publish, "_publish_post", lambda pid: {"ok": True})

    r = publish.run(
        title="제목", body_md=SAMPLE_BODY, keyword="AI", user_confirmed=True
    )
    assert "/p/my-test-slug" in r.live_url


# ──────────────────────────────────────────────
# 추가: live_url 형식 — slug 없을 때 /blog/<id> fallback
# ──────────────────────────────────────────────

def test_live_url_fallback_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AHADB_TOKEN", "fake-token")
    monkeypatch.setattr(publish, "AHADB_TOKEN", "fake-token")
    monkeypatch.setattr(
        publish.stock_image, "search", lambda *a, **kw: [_img(0), _img(1), _img(2)]
    )
    monkeypatch.setattr(
        publish, "_create_with_slug", lambda **kw: (456, "")  # slug 없음
    )
    monkeypatch.setattr(publish, "_publish_post", lambda pid: {"ok": True})

    r = publish.run(
        title="제목", body_md=SAMPLE_BODY, keyword="AI", user_confirmed=True
    )
    assert "/blog/456" in r.live_url
