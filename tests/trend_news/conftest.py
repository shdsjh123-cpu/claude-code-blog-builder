"""tests/trend_news 공통 fixture.

Design Ref: §8.5 Seed Data Requirements.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def raw_items_3sources() -> list[dict]:
    """3 소스 모두 동일한 키워드(`AI 반도체`)를 1위로 반환하는 시나리오 (L1-1)."""
    return [
        # google_trends top3
        {"topic": "AI 반도체 수출 규제", "score": 1.0, "source": "google_trends"},
        {"topic": "환율 1400 돌파", "score": 0.667, "source": "google_trends"},
        {"topic": "수능 등급제", "score": 0.333, "source": "google_trends"},
        # naver_datalab top3
        {"topic": "AI 반도체", "score": 1.0, "source": "naver_datalab"},
        {"topic": "엔비디아 실적", "score": 0.5, "source": "naver_datalab"},
        # naver_news top3
        {"topic": "AI 반도체 규제", "score": 0.5, "source": "naver_news"},
        {"topic": "환율 1400원", "score": 0.5, "source": "naver_news"},
    ]


@pytest.fixture
def raw_items_no_overlap() -> list[dict]:
    """3 소스가 서로 다른 키워드를 반환 — 크로스 보너스 0."""
    return [
        {"topic": "AI 반도체", "score": 1.0, "source": "google_trends"},
        {"topic": "엔비디아", "score": 1.0, "source": "naver_datalab"},
        {"topic": "삼성전자", "score": 0.5, "source": "naver_news"},
    ]


@pytest.fixture
def raw_items_empty() -> list[dict]:
    return []
