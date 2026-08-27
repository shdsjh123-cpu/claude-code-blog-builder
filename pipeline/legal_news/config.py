"""legal-news-curator — 정책성 상수.

환경변수는 os.getenv. 정책(소스 URL, 카테고리, 스케줄)은 코드 고정.
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # .env 누락 시 os.environ 직접 사용

# Design Ref: §2 High-Level Architecture
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
OUTPUT_DIR = PROJECT_ROOT / "output"
# DB 는 iCloud 밖(로컬). 이유는 scripts/legal-daily-publish.py 주석 참조.
DB_PATH = Path(os.getenv("LEGAL_NEWS_DB", Path.home() / "automation" / "blog-db" / "legal_news.db"))
LOG_DIR = OUTPUT_DIR / "logs" / "legal_news"
LOG_DIR.mkdir(parents=True, exist_ok=True)

# ──────────────────────────────────────────────
# 변호사 3인 (Design §4 lawyers 테이블 초기 데이터와 동일)
# ──────────────────────────────────────────────
LAWYERS = (
    {
        "slug": "shinminho",
        "display_name": "신민호 변호사",
        "blog_url": "https://blog.naver.com/justlawit",
        "rss_url":  "https://rss.blog.naver.com/justlawit.xml",
        "role": "lawyer",
    },
    {
        "slug": "kwon-woosang",
        "display_name": "권우상 변호사",
        "blog_url": "https://blog.naver.com/jbnfa123",
        "rss_url":  "https://rss.blog.naver.com/jbnfa123.xml",
        "role": "lawyer",
    },
    {
        "slug": "kim-kyungin",
        "display_name": "김경인 변호사·회계사",
        "blog_url": "https://blog.naver.com/boutque1",
        "rss_url":  "https://rss.blog.naver.com/boutque1.xml",
        "role": "both",
    },
)

# ──────────────────────────────────────────────
# 카테고리 (Design §3.3 — 6 + etc)
# ──────────────────────────────────────────────
CATEGORIES = ("family", "criminal", "civil", "inheritance", "real_estate", "tax", "etc")

CATEGORY_LABELS = {
    "family":      "가족·이혼",
    "criminal":    "형사",
    "civil":       "민사·계약",
    "inheritance": "상속",
    "real_estate": "부동산",
    "tax":         "세무·세금",
    "etc":         "기타",
}

# ──────────────────────────────────────────────
# 4종 포맷
# ──────────────────────────────────────────────
FORMATS = ("news", "compare", "faq", "weekly")

FORMAT_CONFIG = {
    "news":    {"target_chars": (1300, 1800), "cluster_size": (2, 3)},
    "compare": {"target_chars": (1500, 2200), "cluster_size": (2, 3)},
    "faq":     {"target_chars": (1200, 2000), "cluster_size": (5, 8)},
    "weekly":  {"target_chars": (2000, 3000), "cluster_size": (5, 20)},
}

# ──────────────────────────────────────────────
# 스케줄 (launchd plist와 일치, OQ-5 보수적 시작)
# ──────────────────────────────────────────────
SCHEDULE = {
    "fetcher": "hourly",            # 매시간 :00
    "digest":  [(9, [1, 3, 5])],   # 월·수·금 09:00
    "compare": [(14, [2, 4])],     # 화·목 14:00
    "faq":     [(11, [3])],         # 수 11:00
    "weekly":  [(18, [0])],         # 일 18:00
}

# ──────────────────────────────────────────────
# Fetcher 정책 (네이버 블로그 크롤링)
# ──────────────────────────────────────────────
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_0) legal-news-curator/1.0 (+https://webapp-1ae.pages.dev)"
CRAWL_INTERVAL_SEC = 1.0          # 글 사이 요청 간격
RSS_TIMEOUT_SEC = 10
HTML_TIMEOUT_SEC = 15

# ──────────────────────────────────────────────
# Cluster 정책
# ──────────────────────────────────────────────
SIMILARITY_THRESHOLD = 0.5        # category 매칭 시 기본 0.5 + 키워드 보너스
CLUSTER_MAX_PER_LAWYER = 1        # 한 클러스터에 같은 변호사 글 ≤ 1
                                   # 단, 글 수 부족시 자동 완화

# ──────────────────────────────────────────────
# Quality 정책 (Plan FR-10 / NFR-7)
# ──────────────────────────────────────────────
MAX_SIMILARITY_TO_SOURCE = 0.25   # 6-gram Jaccard
MIN_SEO_SCORE = 80                # 결정론 채점 통과

# ──────────────────────────────────────────────
# 모델
# ──────────────────────────────────────────────
CLAUDE_MODEL_SONNET = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6")
CLAUDE_MODEL_HAIKU = "claude-haiku-4-5-20251001"   # 한->영 번역 (이미지 검색)

# ──────────────────────────────────────────────
# Publish (OQ-3·OQ-6 해결)
# ──────────────────────────────────────────────
PERSONA_SLUG = os.getenv("LEGAL_NEWS_PERSONA", "legal-news")
TG_PREFIX = os.getenv("LEGAL_NEWS_TG_PREFIX", "[LegalNews]")

# ──────────────────────────────────────────────
# Viewer (OQ-4 해결)
# ──────────────────────────────────────────────
VIEWER_PORTS = [7700, 7701, 7702]

# ──────────────────────────────────────────────
# 비용 가드 (전역 watchdog과 통합)
# ──────────────────────────────────────────────
COST_BREACH_LOCKFILE = "/tmp/api-cost-breach.lock"


def is_cost_breached() -> bool:
    """전역 watchdog이 일일 한도(1000 KRW) 초과 시 True."""
    return os.path.exists(COST_BREACH_LOCKFILE)
