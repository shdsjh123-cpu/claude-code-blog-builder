"""trend-news 파이프라인 데이터 클래스.

Design Ref: §3.1 Entity Definition — Pure Domain layer (no I/O).
모든 dataclass 는 dict 변환(asdict) 가능. JSON 직렬화 친화적.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


# ──────────────────────────────────────────────
# M1 trend-collector
# ──────────────────────────────────────────────

SourceName = Literal[
    "naver_datalab",
    "google_trends",
    "naver_news",
    "daum_news",
]


@dataclass
class TrendSource:
    name: SourceName
    rank: int                 # 1-based rank in source
    raw_score: float          # 0.0~1.0 normalized
    fetched_at: str = ""      # ISO 8601


@dataclass
class TrendKeyword:
    keyword: str
    score: float                          # cross-source weighted
    sources: list[TrendSource] = field(default_factory=list)
    blacklisted: bool = False             # last 7 days seen
    selected_at: str = ""                 # winner 인 경우만 채워짐

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TrendCollectionResult:
    date: str                             # YYYY-MM-DD
    winner: TrendKeyword
    top10: list[TrendKeyword]
    raw_excerpt: dict[str, Any] = field(default_factory=dict)
    fallback_used: list[str] = field(default_factory=list)  # 실패한 source 명

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ──────────────────────────────────────────────
# M2 news-writer
# ──────────────────────────────────────────────

ToneName = Literal["newspaper-formal"]
StructureName = Literal["fact-context-meaning-outlook"]


@dataclass
class NewsArticleDraft:
    title: str                            # 헤드라인 스타일
    body_md: str                          # 마크다운 본문 (1500~2200자, [IMAGE: ...] 마커 3개)
    keyword: str
    structure: StructureName = "fact-context-meaning-outlook"
    word_count: int = 0
    image_markers: list[str] = field(default_factory=list)
    tone: ToneName = "newspaper-formal"


ReviewerName = Literal[
    "yusiminstyle",
    "kangwonkukstyle",
    "legal",
    "newspaper",
    "ai-smell-lint",
    "quality-check",
    "duplicate-check",
]


@dataclass
class ReviewResult:
    reviewer: ReviewerName
    passed: bool
    score: float | None = None            # 0.0~1.0
    changes: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] | None = None


@dataclass
class WriterPipelineOutput:
    draft: NewsArticleDraft
    reviews: list[ReviewResult]
    final_md: str
    all_passed: bool


# ──────────────────────────────────────────────
# M3 clean-saver
# ──────────────────────────────────────────────

@dataclass
class ImagePrompts:
    thumbnail: str                        # 1:1 썸네일
    visual_1: str                         # 1:1 본문 시각화 1
    visual_2: str                         # 1:1 본문 시각화 2

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class CleanedArticle:
    title: str
    body_clean: str
    date: str                             # YYYY-MM-DD
    keyword: str
    image_prompts: ImagePrompts
    gdrive_paths: dict[str, str] = field(default_factory=dict)
    ahadb_post_id: int | None = None
    ahadb_slug: str | None = None


# ──────────────────────────────────────────────
# M5 publish-orchestrator
# ──────────────────────────────────────────────

ImageProvider = Literal["unsplash", "pexels"]


@dataclass
class StockImage:
    url: str
    provider: ImageProvider
    photographer: str
    photographer_url: str
    license: str                          # "Unsplash License" / "Pexels License"
    alt_text: str
    width: int
    height: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PublishResult:
    post_id: int
    slug: str
    live_url: str                         # https://webapp-1ae.pages.dev/p/<slug>
    images: list[StockImage]
    published_at: str                     # ISO 8601
