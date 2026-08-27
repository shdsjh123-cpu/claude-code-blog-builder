"""L1: stock_image 단위 테스트.

Design Ref: §8.2 L1-10, L1-11, L1-12.
Plan SC: FR-15 (Unsplash + Pexels 폴백).

전략: httpx.Client 호출을 monkeypatch 로 mock. 외부 API 0건.
"""

from __future__ import annotations

import pytest

from pipeline.trend_news import stock_image
from pipeline.trend_news.exceptions import NoStockImagesError


# ──────────────────────────────────────────────
# Helpers — fake response 생성
# ──────────────────────────────────────────────

class _FakeResp:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import httpx
            raise httpx.HTTPStatusError(
                f"{self.status_code}", request=None, response=None
            )


class _FakeClient:
    def __init__(self, get_handler) -> None:
        self.get_handler = get_handler

    def __enter__(self) -> "_FakeClient":
        return self

    def __exit__(self, *args) -> None:
        return None

    def get(self, url: str, params=None, headers=None) -> _FakeResp:
        return self.get_handler(url, params, headers)


def _unsplash_payload(n: int) -> dict:
    return {
        "results": [
            {
                "id": f"abc{i}",
                "urls": {"regular": f"https://images.unsplash.com/photo-{i}.jpg"},
                "user": {
                    "name": f"User{i}",
                    "links": {"html": f"https://unsplash.com/@user{i}"},
                },
                "alt_description": f"description {i}",
                "width": 1000,
                "height": 1000,
            }
            for i in range(n)
        ]
    }


def _pexels_payload(n: int) -> dict:
    return {
        "photos": [
            {
                "id": i,
                "src": {"large": f"https://images.pexels.com/photo-{i}.jpg"},
                "photographer": f"Pexels User{i}",
                "photographer_url": f"https://pexels.com/@user{i}",
                "alt": f"pexels desc {i}",
                "width": 1000,
                "height": 1000,
            }
            for i in range(n)
        ]
    }


# ──────────────────────────────────────────────
# L1-10: Unsplash 30 결과 → 무작위 3개 반환
# ──────────────────────────────────────────────

def test_l1_10_unsplash_30_pick_3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNSPLASH_ACCESS_KEY", "fake-key")

    def handler(url, params, headers):
        if "unsplash" in url:
            return _FakeResp(200, _unsplash_payload(30))
        return _FakeResp(404, {})

    import httpx
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: _FakeClient(handler)
    )

    result = stock_image.search("AI 반도체", count=3, seed=42)
    assert len(result) == 3
    for img in result:
        assert img.provider == "unsplash"
        assert "unsplash.com" in img.url
        assert img.photographer.startswith("User")
        assert img.license == "Unsplash License"


# ──────────────────────────────────────────────
# L1-11: Unsplash 401 → Pexels 폴백 → 3개 반환
# ──────────────────────────────────────────────

def test_l1_11_unsplash_401_falls_back_to_pexels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UNSPLASH_ACCESS_KEY", "fake-bad-key")
    monkeypatch.setenv("PEXELS_API_KEY", "fake-pexels-key")

    def handler(url, params, headers):
        if "unsplash" in url:
            return _FakeResp(401, {})  # Unsplash 401
        if "pexels" in url:
            return _FakeResp(200, _pexels_payload(30))
        return _FakeResp(404, {})

    import httpx
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: _FakeClient(handler)
    )

    result = stock_image.search("AI 반도체", count=3, seed=42)
    assert len(result) == 3
    for img in result:
        assert img.provider == "pexels"
        assert "pexels.com" in img.url
        assert img.license == "Pexels License"


# ──────────────────────────────────────────────
# L1-12: Unsplash + Pexels 양쪽 모두 0개 → NoStockImagesError
# ──────────────────────────────────────────────

def test_l1_12_both_empty_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNSPLASH_ACCESS_KEY", "fake-key")
    monkeypatch.setenv("PEXELS_API_KEY", "fake-pexels-key")

    def handler(url, params, headers):
        return _FakeResp(200, {"results": [], "photos": []})

    import httpx
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: _FakeClient(handler)
    )

    with pytest.raises(NoStockImagesError) as exc:
        stock_image.search("xyznonexistent", count=3)
    assert exc.value.code == "M5_NO_STOCK_IMAGES"


# ──────────────────────────────────────────────
# 추가: 환경변수 없으면 skip → NoStockImagesError
# ──────────────────────────────────────────────

def test_no_keys_skips_both(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UNSPLASH_ACCESS_KEY", raising=False)
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    with pytest.raises(NoStockImagesError):
        stock_image.search("AI 반도체", count=3)


# ──────────────────────────────────────────────
# 추가: 한국어 → 영문 변환 (사전 매핑)
# ──────────────────────────────────────────────

def test_to_english_query_known() -> None:
    assert "semiconductor" in stock_image.to_english_query("반도체")
    assert "interest rate" in stock_image.to_english_query("금리")
    assert "AI" in stock_image.to_english_query("AI 반도체")


def test_to_english_query_unknown_passes_through() -> None:
    # 사전 매핑 없는 한국어는 그대로 (Unsplash/Pexels 가 일부 처리)
    result = stock_image.to_english_query("매우희귀한단어")
    assert result == "매우희귀한단어"


def test_to_english_query_empty() -> None:
    assert stock_image.to_english_query("") == ""


# ──────────────────────────────────────────────
# 추가: Unsplash 결과 < count → Pexels 폴백 시도
# ──────────────────────────────────────────────

def test_unsplash_less_than_count_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UNSPLASH_ACCESS_KEY", "fake-key")
    monkeypatch.setenv("PEXELS_API_KEY", "fake-pexels-key")

    def handler(url, params, headers):
        if "unsplash" in url:
            return _FakeResp(200, _unsplash_payload(2))  # 부족
        if "pexels" in url:
            return _FakeResp(200, _pexels_payload(30))
        return _FakeResp(404, {})

    import httpx
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: _FakeClient(handler)
    )

    result = stock_image.search("AI 반도체", count=3, seed=42)
    assert len(result) == 3
    # Pexels 로 폴백되었으므로 모두 pexels provider
    assert all(img.provider == "pexels" for img in result)
