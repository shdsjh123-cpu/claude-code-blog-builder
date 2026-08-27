"""법률 자료실 + 기관 정보 — 공용 설정.

법원/검찰청/법제처 등 공공기관이 제공하는 (1) PDF 양식과 (2) 정보성 콘텐츠를
수집해 legal_insight 정적사이트(harvester.cloud)에 SEO 페이지로 발행하기 위한
파이프라인의 공용 상수·경로·소스 정의.

대상 자료는 모두 공공저작물(공공누리/자유이용) 또는 공식 OPEN API 결과물이며,
양식 PDF 는 자체 미러(R2) + 공식 출처를 항상 병기한다(저작권·최신성 안전선).

외부 의존: 0 (Python stdlib only) — 키 주입은 .env.
"""

from __future__ import annotations

import os
from pathlib import Path

# ─────────────────────────────────────────────────────────
# 경로
# ─────────────────────────────────────────────────────────
PKG_ROOT = Path(__file__).resolve().parent
PROJ_ROOT = PKG_ROOT.parents[1]
# DB 는 iCloud 밖(로컬). 이유는 scripts/legal-daily-publish.py 주석 참조.
DB_PATH = Path(os.getenv("LEGAL_RESOURCES_DB",
                         Path.home() / "automation" / "blog-db" / "legal_resources.db"))
SCHEMA_PATH = PKG_ROOT / "db" / "schema.sql"
SEED_FORMS_PATH = PKG_ROOT / "data" / "forms_seed.json"
LOG_DIR = PROJ_ROOT / "output" / "logs" / "legal_resources"

# 빌더(정적사이트) 위치 — 발행 후 재빌드·배포 트리거에 사용
BUILDER = PROJ_ROOT / "public_site" / "legal_insight" / "builder.py"
DIST = PROJ_ROOT / "public_site" / "legal_insight" / "dist"

# 미러 PDF 임시 다운로드 위치 (R2 업로드 전 staging)
PDF_STAGE_DIR = Path("/tmp/legal_resources_pdf")

SITE_URL = "https://harvester.cloud"

# ─────────────────────────────────────────────────────────
# 안전 게이트 (legal-news 패턴 동일 — 기본 OFF, launchd EnvironmentVariables 로 ON)
# ─────────────────────────────────────────────────────────
def enabled() -> bool:
    return os.getenv("LEGAL_RES_ENABLED", "0") == "1"


def auto_publish() -> bool:
    """수집한 항목을 사람 검토 없이 바로 published 로 둘지.
    기본 0 = ready_to_publish 로만 적재(선검토). legal-daily 큐와 동일 철학."""
    return os.getenv("LEGAL_RES_AUTO_PUBLISH", "0") == "1"


# 하루 수집 상한 (사용자 요구: "하루 1건씩 꾸준히"). 소스별 합산 1건이 기본.
DAILY_LIMIT = int(os.getenv("LEGAL_RES_DAILY_LIMIT", "1"))

# 크롤링 매너 — 요청 간 최소 간격(초) + User-Agent
REQUEST_DELAY_SEC = float(os.getenv("LEGAL_RES_DELAY", "1.5"))
USER_AGENT = (
    "Mozilla/5.0 (compatible; legalresearch/1.0; +https://harvester.cloud/about/) "
    "public-data-archival"
)
HTTP_TIMEOUT = 20

# ─────────────────────────────────────────────────────────
# 법제처 국가법령정보 공동활용 OPEN API
#   가입: https://open.law.go.kr → 이메일 인증 → OC(=이메일 ID) 발급(무료)
#   List : http://www.law.go.kr/DRF/lawSearch.do?OC={oc}&target=...&type=JSON
#   Body : http://www.law.go.kr/DRF/lawService.do?OC={oc}&target=...&type=JSON&ID=...
# ─────────────────────────────────────────────────────────
LAW_OC = os.getenv("LAW_OC", "") or os.getenv("OPEN_LAW_OC", "")
LAW_SEARCH_URL = "http://www.law.go.kr/DRF/lawSearch.do"
LAW_SERVICE_URL = "http://www.law.go.kr/DRF/lawService.do"

# 법제처에서 끌어올 타깃과 사람용 라벨. target 코드는 공식 가이드 기준.
LAWGO_TARGETS = {
    "prec": "판례",          # 대법원·각급 법원 판례
    "expc": "법령해석례",     # 법제처 법령해석
    "law":  "현행법령",       # 현행 법령
}

# ─────────────────────────────────────────────────────────
# 대법원 주요판결(판례속보) — /info/ 1차 소스. LAW_OC 불필요(키 없이 동작).
#   목록: NewsListAction2.work?gubun=4&type=5&pageIndex={n}
#   상세: NewsViewAction2.work?seqnum={id}&gubun=4&type=5
#   응답 인코딩: EUC-KR (fetchers/scourt_rulings.py 가 meta charset 우선 감지 후 폴백 디코딩)
# ─────────────────────────────────────────────────────────
SCOURT_BASE = "https://www.scourt.go.kr"
SCOURT_NEWS_PATH = "/supreme/news/"
SCOURT_LIST_URL = SCOURT_BASE + SCOURT_NEWS_PATH + "NewsListAction2.work"
SCOURT_VIEW_URL = SCOURT_BASE + SCOURT_NEWS_PATH + "NewsViewAction2.work"
SCOURT_LIST_PARAMS = {"gubun": "4", "type": "5"}

# ─────────────────────────────────────────────────────────
# 소스 카테고리 (사이트 섹션 매핑)
# ─────────────────────────────────────────────────────────
# forms  → /forms/  (PDF 양식 자료실)
# info   → /info/   (기관 정보 큐레이션: 보도자료·해석례·판례요지 등)
SECTION_FORMS = "forms"
SECTION_INFO = "info"

# 정보 콘텐츠 출처 라벨 (gov_contents.source 값 → 표시명)
SOURCE_LABELS = {
    "lawgo":   "법제처 국가법령정보",
    "scourt":  "대법원",
    "spo":     "검찰청",
    "kba":     "대한변호사협회",
    "moleg":   "법제처",
    "other":   "기타 기관",
}

# 양식 분야 분류 (forms.category) — 사용자 검색 의도 기반
FORM_CATEGORIES = {
    "civil":    "민사",
    "criminal": "형사",
    "family":   "가사",
    "execution":"민사집행·보전",
    "payment":  "지급명령·독촉",
    "registry": "등기·공탁",
    "admin":    "행정",
    "etc":      "기타",
}


def load_env() -> None:
    """~/.env + 프로젝트 .env 주입 (기존 환경변수 우선). legal-daily 와 동일."""
    for env_path in (Path.home() / ".env", PROJ_ROOT / ".env"):
        if not env_path.exists():
            continue
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and v and k not in os.environ:
                os.environ[k] = v
    # .env 주입 후 모듈 전역 키 갱신
    global LAW_OC
    LAW_OC = os.getenv("LAW_OC", "") or os.getenv("OPEN_LAW_OC", "")
