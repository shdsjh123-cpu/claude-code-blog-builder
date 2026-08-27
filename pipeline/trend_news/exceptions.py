"""trend-news 파이프라인 커스텀 예외.

Design Ref: §6.1 Error Code Definition.
모든 예외는 .code 속성을 가져 로깅·텔레그램 알림에서 일관 식별.
"""

from __future__ import annotations


class TrendNewsError(Exception):
    """Base exception for trend-news pipeline."""

    code: str = "TREND_NEWS_GENERIC"

    def __init__(self, message: str = "", **kwargs: object) -> None:
        super().__init__(message)
        self.context = kwargs


# ──────────────────────────────────────────────
# M1 trend-collector
# ──────────────────────────────────────────────

class NaverQuotaExceeded(TrendNewsError):
    code = "M1_NAVER_QUOTA_EXCEEDED"


class NoValidKeywordsError(TrendNewsError):
    code = "M1_NO_VALID_KEYWORDS"


class GDriveNotMountedError(TrendNewsError):
    """GDrive 마운트 폴더 부재 — 실패가 아닌 경고용 (M3 외에서 raise 안 함)."""

    code = "M3_GDRIVE_NOT_MOUNTED"


# ──────────────────────────────────────────────
# M2 news-writer
# ──────────────────────────────────────────────

class ReviewFailed(TrendNewsError):
    code = "M2_REVIEW_FAILED"

    def __init__(self, failed_reviewers: list[str]) -> None:
        self.failed_reviewers = failed_reviewers
        super().__init__(
            f"Review failed: {failed_reviewers}",
            failed_reviewers=failed_reviewers,
        )


class DuplicateThreshold(TrendNewsError):
    code = "M2_DUPLICATE_THRESHOLD"


# ──────────────────────────────────────────────
# M5 publish-orchestrator
# ──────────────────────────────────────────────

class NoStockImagesError(TrendNewsError):
    code = "M5_NO_STOCK_IMAGES"


class AhaDbTokenExpired(TrendNewsError):
    code = "M5_AHADB_TOKEN_EXPIRED"


class AhaDbDuplicate(TrendNewsError):
    code = "M5_AHADB_DUPLICATE"


class UserNotConfirmedError(TrendNewsError):
    """`--user-confirmed` 인자 또는 `X-User-Confirmed: true` 헤더 누락 — 발행 거부."""

    code = "M5_USER_NOT_CONFIRMED"
