"""트렌드 자동화 파이프라인 — 전역 상수.

여기서 정의된 상수는 cron / orchestrator / 각 모듈에서 모두 import 한다.
환경변수에 의존하는 값은 os.getenv 로 읽되, 정책성 상수(스케줄·카테고리 등)는 코드로 고정.
"""

from __future__ import annotations

import os
from pathlib import Path

# ──────────────────────────────────────────────
# 경로
# ──────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_ROOT / "output"
DRAFTS_DIR = OUTPUT_DIR / "drafts"
PUBLISHED_DIR = OUTPUT_DIR / "published"
KNOWLEDGE_DIR = PROJECT_ROOT / "knowledge"
STYLE_GUIDE = PROJECT_ROOT / "style-guide.md"

# ──────────────────────────────────────────────
# 카테고리 (페르소나·키워드 화이트리스트)
# ──────────────────────────────────────────────
CATEGORIES = ("it", "economy", "society")

CATEGORY_LABELS = {
    "it":      "IT/테크",
    "economy": "경제/금융",
    "society": "사회/문화",
}

# 카테고리별로 통과시킬 트렌드 키워드 패턴 (소문자 매칭).
# aggregate_topics 가 수집한 후보 중 이 화이트리스트에 1개 이상 매칭되는 것만 채택.
KEYWORD_WHITELIST = {
    "it": [
        "ai", "인공지능", "챗gpt", "claude", "클로드", "gpt",
        "반도체", "엔비디아", "아이폰", "삼성전자", "갤럭시",
        "테슬라", "자율주행", "오픈ai", "구글", "애플", "메타",
        "코딩", "개발자", "스타트업", "유니콘", "saas", "클라우드",
        "보안", "해킹", "양자", "로봇",
    ],
    "economy": [
        "금리", "환율", "주식", "코스피", "코스닥", "나스닥", "다우",
        "부동산", "아파트", "전세", "분양", "청약",
        "물가", "인플레", "디플레", "경기", "gdp",
        "달러", "원화", "엔화", "위안",
        "비트코인", "암호화폐", "etf", "채권",
        "한은", "한국은행", "fomc", "fed", "연준",
    ],
    "society": [
        "교육", "입시", "수능", "대학",
        "복지", "건강", "의료", "백신",
        "기후", "환경", "탄소", "재난",
        "범죄", "사건", "사고", "재판",
        "결혼", "출산", "인구", "고령",
        "문화", "영화", "드라마", "콘서트", "올림픽",
    ],
}

# ──────────────────────────────────────────────
# 스케줄 (launchd plist 와 일치해야 함)
# ──────────────────────────────────────────────
SCHEDULE = {
    "it":      9,   # 매일 09:00
    "economy": 13,  # 매일 13:00
    "society": 19,  # 매일 19:00
}

# ──────────────────────────────────────────────
# 트렌드 수집 파라미터
# ──────────────────────────────────────────────
TREND_TOP_N = int(os.getenv("TREND_TOP_N", "1"))
TREND_CROSS_SOURCE_BONUS = 0.5  # 곽두팔 기본값과 동일

# ──────────────────────────────────────────────
# 모델
# ──────────────────────────────────────────────
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6")
IMAGE_MODEL = os.getenv("IMAGE_MODEL", "gemini-2.5-flash-image")

# ──────────────────────────────────────────────
# ahaDB
# ──────────────────────────────────────────────
AHADB_API_BASE = os.getenv("AHADB_API_BASE", "https://webapp-1ae.pages.dev")
AHADB_TOKEN = os.getenv("AHADB_TOKEN", "")
AHADB_PERSONA_SLUG = os.getenv("AHADB_PERSONA_SLUG", "trend")

# ──────────────────────────────────────────────
# R2
# ──────────────────────────────────────────────
R2_ACCOUNT_ID = os.getenv("R2_ACCOUNT_ID", "")
R2_ACCESS_KEY = os.getenv("R2_ACCESS_KEY", "")
R2_SECRET = os.getenv("R2_SECRET", "")
R2_BUCKET = os.getenv("R2_BUCKET", "blog-assets")
R2_PUBLIC_BASE = os.getenv("R2_PUBLIC_BASE", "")
R2_ENDPOINT = (
    f"https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com" if R2_ACCOUNT_ID else ""
)

# ──────────────────────────────────────────────
# Telegram — 마스터 자격 증명 폴백
# ──────────────────────────────────────────────
# 우선순위: 프로젝트 .env > 00_System_Core/Telegram/credentials.env (마스터)
# 마스터를 두는 이유: 토큰 회전 시 한 곳만 바꾸면 모든 자동화 프로젝트 자동 반영.
_TELEGRAM_MASTER = Path(
    "/Users/harvester/Library/Mobile Documents/com~apple~CloudDocs/"
    "1. 프로젝트/0. 클로드코드/클로드코드 자동화 폴더 2/"
    "00_System_Core/Telegram/credentials.env"
)


def _load_telegram_master_fallback() -> None:
    """TG_* 환경변수가 비어있으면 마스터에서 채워온다 (override 안 함)."""
    if os.getenv("TG_TOKEN") and os.getenv("TG_CHAT_ID"):
        return
    if not _TELEGRAM_MASTER.exists():
        return
    for line in _TELEGRAM_MASTER.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and not os.getenv(key):
            os.environ[key] = value


_load_telegram_master_fallback()

TG_TOKEN = os.getenv("TG_TOKEN", "")
TG_CHAT_ID = os.getenv("TG_CHAT_ID", "")

# ──────────────────────────────────────────────
# 글 정책 (style-guide.md 와 일치)
# ──────────────────────────────────────────────
MIN_CHARS = 700
MAX_CHARS = 1200
MAX_RETRY = 1  # Writer 1회 재시도


def assert_runtime_env(category: str) -> None:
    """orchestrator 시작 시 호출 — 누락 키 즉시 fail-fast."""
    missing = []
    if category not in CATEGORIES:
        raise ValueError(f"Unknown category: {category}. Allowed: {CATEGORIES}")
    for key in ("ANTHROPIC_API_KEY", "AHADB_TOKEN", "GEMINI_API_KEY",
                "R2_ACCESS_KEY", "R2_SECRET", "R2_ACCOUNT_ID", "R2_BUCKET",
                "TG_TOKEN", "TG_CHAT_ID"):
        if not os.getenv(key):
            missing.append(key)
    if missing:
        raise RuntimeError(
            f"Missing required env vars: {', '.join(missing)}. "
            f"Check .env (compare with .env.example)."
        )
