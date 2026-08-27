"""법률 인사이트 — 정적 사이트 빌더.

SQLite (`~/automation/blog-db/legal_news.db`) 를 읽어 Cloudflare Pages 배포용 정적 HTML 사이트를 생성합니다.

외부 의존: 0 (Python stdlib only)

사용:
    python public_site/legal_insight/builder.py
    python public_site/legal_insight/builder.py --serve     # 빌드 + 로컬 미리보기 (port 7710)
    python public_site/legal_insight/builder.py --output DIR

산출:
    public_site/legal_insight/dist/
    ├── index.html
    ├── category/{news,compare,faq,weekly}/index.html
    ├── post/{id}/index.html
    ├── static/style.css
    └── feed.xml  (RSS, 옵션)
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import socketserver
import sqlite3
import sys
from datetime import datetime
from http.server import SimpleHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# DB 는 iCloud 밖(로컬). 이유는 scripts/legal-daily-publish.py 주석 참조.
DB_PATH = Path(os.getenv("LEGAL_NEWS_DB", Path.home() / "automation" / "blog-db" / "legal_news.db"))
DIST = ROOT / "dist"
STATIC_SRC = ROOT / "static"

# style.css 캐시 버스팅 — /static/* 는 immutable(max-age 1y) 이라 파일을 갈아끼워도
# 방문자 브라우저가 옛 CSS 를 계속 쓴다. 콘텐츠 해시를 ?v= 로 붙여 변경 시 새 URL 강제.
def _css_ver():
    p = STATIC_SRC / "style.css"
    return hashlib.md5(p.read_bytes()).hexdigest()[:8] if p.exists() else "1"

CSS_VER = _css_ver()

SITE_NAME = "법률맛집"
SITE_TAGLINE = "LEGAL TASTE"
SITE_DESC = "변호사 3인의 공개 블로그를 미디어 시점에서 재해설하는 독립 큐레이션 미디어. 비접촉폭행·상속·부동산·형사사건까지 골라 읽는 법률맛집."
SITE_URL = "https://harvester.cloud"  # 커스텀 도메인 (Cloudflare Pages → Custom domains 에서 연결)
SITE_OG_IMAGE = "https://harvester.cloud/static/og-default.jpg"  # 1200x630 권장 (없으면 placeholder)
GA4_ID = "G-23QX6Q189B"  # 2026-06-23 법률맛집 전용 GA4 스트림 (harvester.cloud). 빈 문자열이면 미주입.
NOINDEX = False  # 2026-05-21 SEO 오픈 (사용자 결정). True 로 바꾸면 전면 크롤링 차단.

FORMAT_LABELS = {
    "news":    "뉴스",
    "compare": "비교",
    "faq":     "FAQ",
    "weekly":  "주간",
}
FORMAT_ORDER = ["news", "compare", "faq", "weekly"]

# ─────────────────────────────────────────────────────────
# 신규 섹션: 법률 자료실(/forms/) + 기관 정보(/info/)
#   별도 DB(~/automation/blog-db/legal_resources.db) 를 read-only 로 읽는다.
#   DB·테이블이 없으면 빈 리스트 → 기존 큐레이션 빌드는 절대 깨지지 않는다(무회귀).
# ─────────────────────────────────────────────────────────
RES_DB_PATH = Path(os.getenv("LEGAL_RESOURCES_DB",
                             Path.home() / "automation" / "blog-db" / "legal_resources.db"))
# 네비에 추가될 섹션: (active_nav 키, 라벨, base_path 기준 경로)
EXTRA_NAV = [("forms", "자료실", "forms/"), ("info", "정보", "info/")]
FORM_CAT_LABELS = {
    "civil": "민사", "criminal": "형사", "family": "가사",
    "execution": "민사집행·보전", "payment": "지급명령·독촉",
    "registry": "등기·공탁", "admin": "행정", "etc": "기타",
}
FORM_CAT_ORDER = ["payment", "civil", "execution", "family", "registry", "admin", "etc"]
RES_SOURCE_LABELS = {
    "lawgo": "법제처 국가법령정보", "scourt": "대법원", "spo": "검찰청",
    "kba": "대한변호사협회", "moleg": "법제처", "other": "공공기관",
}
INFO_TYPE_LABELS = {
    "prec": "판례", "expc": "법령해석례", "news": "보도자료",
    "notice": "공지", "law": "법령",
}

# /info/ 법률정보 고지 — 요약은 공식 요지 인용이지만 법률 자문이 아님을 항상 명시(index+detail 공통).
INFO_DISCLAIMER = (
    "본 정보는 공공기관이 공개한 판례·법령해석례 등을 요약·정리한 일반 정보이며 "
    "법률 자문이 아닙니다. 구체적인 사안은 원문을 직접 확인하시고 변호사 등 "
    "전문가와 상담하시기 바랍니다."
)

# ─────────────────────────────────────────────────────────
# 운영자 정보 (P0-A · 미디어 정체성 명시, 2026-05-20)
# ─────────────────────────────────────────────────────────
# 변호사 광고규정·변호사법 §34 안전선 4조건 충족 명시용.
# placeholder 는 사용자 확정 후 채울 것 — `~/.claude/marketing-assets.md` 참조.
OPERATOR = {
    "name": "하베스터",                                 # 운영 주체 (개인 또는 사업체)
    "rep": "강민혁",                                    # 대표/책임자
    "biz_no": "[사업자등록번호 미입력]",                  # ⚠ 사용자 입력 필요
    "email": "kakaiuina@gmail.com",
    "address": "[주소 미입력]",                          # ⚠ 사용자 입력 필요
    "phone": "[전화 미입력]",                            # ⚠ 사용자 입력 필요
    "founded": "2026-05",
}

# 본 사이트가 큐레이션하는 변호사 — 본인 블로그 운영 책임은 각자에게.
LAWYERS_PUBLIC = [
    {"name": "신민호 변호사", "blog": "https://blog.naver.com/justlawit",  "firm": "법무법인 저스트"},
    {"name": "김경인 변호사", "blog": "https://blog.naver.com/boutque1",   "firm": "법무법인 동인"},
    {"name": "권우상 변호사", "blog": None,                                 "firm": "법무법인 동북아"},
]

# ─────────────────────────────────────────────────────────
# SNS 채널 (법률맛집 · 2026-06-05)
# ─────────────────────────────────────────────────────────
# SSoT: SNS통합업로드/config/channels.json (핸들) + Safari 북마크 "1. 법률맛집".
# X 는 핸들 미확정(enabled=false) 이라 제외. 핸들 확정 시 아래에 1줄 추가.
# 브랜드 로고 SVG (24x24 viewBox, simple-icons 단일 path, fill=currentColor).
_SOCIAL_ICONS = {
    "instagram": '<path d="M12 0C8.74 0 8.333.015 7.053.072 5.775.132 4.905.333 4.14.63c-.789.306-1.459.717-2.126 1.384S.935 3.35.63 4.14C.333 4.905.131 5.775.072 7.053.012 8.333 0 8.74 0 12s.015 3.667.072 4.947c.06 1.277.261 2.148.558 2.913.306.788.717 1.459 1.384 2.126.667.666 1.336 1.079 2.126 1.384.766.296 1.636.499 2.913.558C8.333 23.988 8.74 24 12 24s3.667-.015 4.947-.072c1.277-.06 2.148-.262 2.913-.558.788-.306 1.459-.718 2.126-1.384.666-.667 1.079-1.335 1.384-2.126.296-.765.499-1.636.558-2.913.06-1.28.072-1.687.072-4.947s-.015-3.667-.072-4.947c-.06-1.277-.262-2.149-.558-2.913-.306-.789-.718-1.459-1.384-2.126C21.319 1.347 20.651.935 19.86.63c-.765-.297-1.636-.499-2.913-.558C15.667.012 15.26 0 12 0zm0 2.16c3.203 0 3.585.016 4.85.071 1.17.055 1.805.249 2.227.415.562.217.96.477 1.382.896.419.42.679.819.896 1.381.164.422.36 1.057.413 2.227.057 1.266.07 1.646.07 4.85s-.015 3.585-.074 4.85c-.061 1.17-.256 1.805-.421 2.227-.224.562-.479.96-.899 1.382-.419.419-.824.679-1.38.896-.42.164-1.065.36-2.235.413-1.274.057-1.649.07-4.859.07-3.211 0-3.586-.015-4.859-.074-1.171-.061-1.816-.256-2.236-.421-.569-.224-.96-.479-1.379-.899-.421-.419-.69-.824-.9-1.38-.165-.42-.359-1.065-.42-2.235-.045-1.26-.061-1.649-.061-4.844 0-3.196.016-3.586.061-4.861.061-1.17.255-1.814.42-2.234.21-.57.479-.96.9-1.381.419-.419.81-.689 1.379-.898.42-.166 1.051-.361 2.221-.421 1.275-.045 1.65-.06 4.859-.06l.045.03zm0 3.678c-3.405 0-6.162 2.76-6.162 6.162 0 3.405 2.76 6.162 6.162 6.162 3.405 0 6.162-2.76 6.162-6.162 0-3.405-2.76-6.162-6.162-6.162zM12 16c-2.21 0-4-1.79-4-4s1.79-4 4-4 4 1.79 4 4-1.79 4-4 4zm7.846-10.405c0 .795-.646 1.44-1.44 1.44-.795 0-1.44-.646-1.44-1.44 0-.794.646-1.439 1.44-1.439.793-.001 1.44.645 1.44 1.439z"/>',
    "facebook": '<path d="M24 12.073c0-6.627-5.373-12-12-12s-12 5.373-12 12c0 5.99 4.388 10.954 10.125 11.854v-8.385H7.078v-3.47h3.047V9.43c0-3.007 1.792-4.669 4.533-4.669 1.312 0 2.686.235 2.686.235v2.953H15.83c-1.491 0-1.956.925-1.956 1.874v2.25h3.328l-.532 3.47h-2.796v8.385C19.612 23.027 24 18.062 24 12.073z"/>',
    "threads": '<path d="M12.186 24h-.007c-3.581-.024-6.334-1.205-8.184-3.509C2.35 18.44 1.5 15.586 1.472 12.01v-.017c.03-3.579.879-6.43 2.525-8.482C5.845 1.205 8.6.024 12.18 0h.014c2.746.02 5.043.725 6.826 2.098 1.677 1.29 2.858 3.13 3.509 5.467l-2.04.569c-1.104-3.96-3.898-5.984-8.304-6.015-2.91.022-5.11.936-6.54 2.717C4.307 6.504 3.616 8.914 3.589 12c.027 3.086.718 5.496 2.057 7.164 1.43 1.783 3.631 2.698 6.54 2.717 2.623-.02 4.358-.631 5.8-2.045 1.647-1.613 1.618-3.593 1.09-4.798-.31-.71-.873-1.3-1.634-1.75-.192 1.352-.622 2.446-1.284 3.272-.886 1.102-2.14 1.704-3.73 1.79-1.202.065-2.36-.218-3.259-.801-1.063-.689-1.685-1.74-1.752-2.964-.065-1.19.408-2.285 1.33-3.082.88-.76 2.119-1.207 3.583-1.291a13.853 13.853 0 0 1 3.02.142c-.126-.742-.375-1.332-.745-1.757-.513-.589-1.316-.89-2.387-.898h-.029c-.86 0-2.029.236-2.774 1.355L9.31 8.155c.998-1.5 2.609-2.325 4.526-2.325h.039c3.207.02 5.118 1.967 5.295 5.348.107.046.213.094.318.143 1.49.7 2.58 1.76 3.155 3.07.802 1.82.875 4.79-1.54 7.155-1.846 1.808-4.084 2.62-7.245 2.642z"/>',
    "tiktok": '<path d="M12.525.02c1.31-.02 2.61-.01 3.91-.02.08 1.53.63 3.09 1.75 4.17 1.12 1.11 2.7 1.62 4.24 1.79v4.03c-1.44-.05-2.89-.35-4.2-.97-.57-.26-1.1-.59-1.62-.93-.01 2.92.01 5.84-.02 8.75-.08 1.4-.54 2.79-1.35 3.94-1.31 1.92-3.58 3.17-5.91 3.21-1.43.08-2.86-.31-4.08-1.03-2.02-1.19-3.44-3.37-3.65-5.71-.02-.5-.03-1-.01-1.49.18-1.9 1.12-3.72 2.58-4.96 1.66-1.44 3.98-2.13 6.15-1.72.02 1.48-.04 2.96-.04 4.44-.99-.32-2.15-.23-3.02.37-.63.41-1.11 1.04-1.36 1.75-.21.51-.15 1.07-.14 1.61.24 1.64 1.82 3.02 3.5 2.87 1.12-.01 2.19-.66 2.77-1.61.19-.33.4-.67.41-1.06.1-1.79.06-3.57.07-5.36.01-4.03-.01-8.05.02-12.07z"/>',
    "youtube": '<path d="M23.498 6.186a3.016 3.016 0 0 0-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 0 0 .505 6.186C0 8.07 0 12 0 12s0 3.93.505 5.814a3.016 3.016 0 0 0 2.122 2.136c1.871.505 9.373.505 9.373.505s7.505 0 9.377-.505a3.015 3.015 0 0 0 2.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z"/>',
    "navercafe": '<path d="M16.273 12.845 7.376 0H0v24h7.726V11.155L16.624 24H24V0h-7.727z"/>',
}

SOCIALS = [
    {"name": "Instagram",   "slug": "instagram",  "url": "https://www.instagram.com/lawgoodjib"},
    {"name": "Facebook",    "slug": "facebook",   "url": "https://www.facebook.com/profile.php?id=61580233021162"},
    {"name": "Threads",     "slug": "threads",    "url": "https://www.threads.com/@lawgoodjib"},
    {"name": "TikTok",      "slug": "tiktok",     "url": "https://www.tiktok.com/@lawgoodzip"},
    {"name": "YouTube",     "slug": "youtube",    "url": "https://www.youtube.com/channel/UCPeW_lpT9TNIc10gJ2a8uxA"},
    {"name": "네이버 카페", "slug": "navercafe",  "url": "https://cafe.naver.com/aifunlab"},
]


def footer_socials_html():
    """푸터 SNS 행 — 각 채널 대표 로고(SVG) 버튼. 외부 채널이므로 rel=noopener, target=_blank."""
    if not SOCIALS:
        return ""
    links = "".join(
        f'<a class="s-{s["slug"]}" href="{esc(s["url"])}" target="_blank" '
        f'rel="noopener noreferrer" aria-label="법률맛집 {esc(s["name"])}" title="{esc(s["name"])}">'
        f'<svg viewBox="0 0 24 24" aria-hidden="true">{_SOCIAL_ICONS[s["slug"]]}</svg></a>'
        for s in SOCIALS
    )
    return (
        '<div class="footer-socials">'
        '<span class="footer-socials-label">팔로우</span>'
        f'{links}</div>'
    )


# ─────────────────────────────────────────────────────────
# DB
# ─────────────────────────────────────────────────────────

def db():
    if not DB_PATH.exists():
        sys.exit(f"DB not found: {DB_PATH}")
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def fetch_posts():
    """ad_check 통과한 글 중 ahaDB 발행(published) 또는 사이트 대기(ready_to_publish) 상태를 표시.

    'draft' 와 'hidden' 은 제외 (운영자 뷰어에서만 노출).
    """
    with db() as c:
        rows = c.execute(
            """
            SELECT id, format, title, meta_description, content_html, content_md,
                   thumbnail_url, char_count, created_at, published_at, cluster_id, status
              FROM curated_posts
             WHERE status = 'published'
               AND ad_check_passed = 1
             ORDER BY datetime(COALESCE(published_at, created_at)) DESC, id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def fetch_lawyers():
    with db() as c:
        rows = c.execute(
            "SELECT slug, display_name, blog_url, role FROM lawyers WHERE is_active=1"
        ).fetchall()
        return [dict(r) for r in rows]


def fetch_cluster_sources(cluster_id):
    """클러스터에 속한 원본 글들 (변호사 + 블로그 URL)"""
    if not cluster_id:
        return []
    with db() as c:
        r = c.execute(
            "SELECT member_post_ids FROM clusters WHERE id = ?", (cluster_id,)
        ).fetchone()
        if not r:
            return []
        import json
        ids = json.loads(r["member_post_ids"])
        if not ids:
            return []
        ph = ",".join("?" * len(ids))
        srcs = c.execute(
            f"""SELECT sp.lawyer_slug, sp.title, sp.blog_url, l.display_name AS lawyer
                  FROM source_posts sp
                  JOIN lawyers l ON l.slug = sp.lawyer_slug
                 WHERE sp.id IN ({ph})""",
            ids,
        ).fetchall()
        return [dict(s) for s in srcs]


# ─────────────────────────────────────────────────────────
# HTML 헬퍼
# ─────────────────────────────────────────────────────────

def esc(s):
    return html.escape(s or "", quote=True)


def fmt_date(s):
    if not s:
        return ""
    try:
        dt = datetime.fromisoformat(s.split(".")[0])
        return f"{dt.year}.{dt.month:02d}.{dt.day:02d}"
    except Exception:
        return s[:10] if len(s) >= 10 else s


def tag_html(fmt):
    label = FORMAT_LABELS.get(fmt, fmt)
    return f'<span class="tag tag-{fmt}">{esc(label)}</span>'


def strip_h1(html_str):
    """첫 <h1>...</h1> 제거 (상세 페이지에서는 별도 헤더로 표시)"""
    return re.sub(r"<h1[^>]*>.*?</h1>\s*", "", html_str or "", count=1, flags=re.DOTALL | re.IGNORECASE)


def extract_toc(html_str):
    """본문에서 h2 추출 → TOC 항목 (id, label) 리스트.
    동시에 h2에 id 속성을 주입한 html_str을 반환."""
    toc = []
    counter = [0]

    def repl(m):
        attrs = m.group(1) or ""
        content = m.group(2)
        # content 는 이미 escape된 HTML(예: &#x27;). 태그 제거 후 엔티티를 디코드해
        # 평문 text 로 만든다. 목차 렌더 시 esc(text)가 한 번만 적용되어 이중 이스케이프 방지.
        text = html.unescape(re.sub(r"<[^>]+>", "", content)).strip()
        counter[0] += 1
        slug = f"sec-{counter[0]}"
        toc.append((slug, text))
        return f'<h2 id="{slug}"{attrs}>{content}</h2>'

    new_html = re.sub(
        r"<h2([^>]*)>(.*?)</h2>",
        repl,
        html_str or "",
        flags=re.DOTALL | re.IGNORECASE,
    )
    return new_html, toc


def lawyer_initial(name):
    return (name or "?")[0]


# ─────────────────────────────────────────────────────────
# SEO/GEO 구조화 데이터 헬퍼 (2026-08-04)
#   구글 리치결과 + 네이버 스마트블록 + AI 브리핑 인용 대응.
#   - author 를 Organization → Person(변호사 실명) 으로 승격 (E-E-A-T)
#   - citation/isBasedOn 으로 원본 블로그를 기계가독 출처로 명시
#   - Q&A 본문이면 FAQPage 를 @graph 에 동시 발행 (AI 답변 인용 단위)
#   - BreadcrumbList 로 카테고리 경로 노출
# ─────────────────────────────────────────────────────────

# 변호사별 전문 영역 — Person.knowsAbout (E-E-A-T 신호)
LAWYER_EXPERTISE = {
    "shinminho":    ["형사변호", "상고심", "손해배상", "명예훼손", "기업법무"],
    "kwon-woosang": ["형사변호", "음주운전", "의료분쟁", "교통사고", "채권추심"],
    "kim-kyungin":  ["부동산", "상속", "노동", "조세", "집합건물"],
}
LAWYER_JOBTITLE = {
    "shinminho": "변호사",
    "kwon-woosang": "변호사",
    "kim-kyungin": "변호사·공인회계사",
}


def _qa_pairs(html_str):
    """본문에서 질문형 헤딩(h3) + 뒤따르는 단락을 (질문, 답변) 쌍으로 추출.

    FAQPage 스키마용. 'Q1.' 접두사와 물음표 헤딩을 모두 인식한다.
    답변은 다음 헤딩 전까지의 <p> 를 이어붙인 평문.
    """
    pairs = []
    blocks = re.split(r"<h[23][^>]*>(.*?)</h[23]>", html_str or "", flags=re.DOTALL | re.I)
    # blocks = [before, head1, body1, head2, body2, ...]
    for i in range(1, len(blocks) - 1, 2):
        head = html.unescape(re.sub(r"<[^>]+>", "", blocks[i])).strip()
        if not head:
            continue
        is_q = head.endswith("?") or re.match(r"^Q\s?\d*\s*[.)]", head, re.I)
        if not is_q:
            continue
        # 'Q1.' / 'Q.' / 'Q)' 접두어 제거 — 스키마의 Question.name 은 질문문만 담아야 한다.
        head = re.sub(r"^Q\s?\d*\s*[.)]\s*", "", head, flags=re.I).strip()
        answer = " ".join(
            html.unescape(re.sub(r"<[^>]+>", "", m)).strip()
            for m in re.findall(r"<p[^>]*>(.*?)</p>", blocks[i + 1], flags=re.DOTALL | re.I)
        ).strip()
        if head and len(answer) >= 20:
            pairs.append((head, answer))
    return pairs


def _person_authors(sources, lawyers):
    """cluster 원본에 참여한 변호사 → schema.org Person 배열.

    원본이 없으면(cluster 미연결) 전체 변호사 3인을 fallback 으로 쓴다.
    Person.url 을 원본 블로그로 두어 저자 실체를 검증 가능하게 만든다.
    """
    by_slug = {lw["slug"]: lw for lw in lawyers}
    slugs = []
    for s in sources or []:
        if s["lawyer_slug"] not in slugs:
            slugs.append(s["lawyer_slug"])
    if not slugs:
        slugs = [lw["slug"] for lw in lawyers]
    out = []
    for sl in slugs:
        lw = by_slug.get(sl)
        if not lw:
            continue
        out.append({
            "@type": "Person",
            "name": lw["display_name"],
            "jobTitle": LAWYER_JOBTITLE.get(sl, "변호사"),
            "url": lw["blog_url"],
            "knowsAbout": LAWYER_EXPERTISE.get(sl, []),
        })
    return out


def _breadcrumb(fmt, title, canonical_full):
    label = FORMAT_LABELS.get(fmt, fmt)
    return {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": SITE_NAME, "item": SITE_URL + "/"},
            {"@type": "ListItem", "position": 2, "name": label,
             "item": f"{SITE_URL}/category/{fmt}/"},
            {"@type": "ListItem", "position": 3, "name": title, "item": canonical_full},
        ],
    }


def related_posts(p, all_posts, limit=3):
    """같은 주제의 글을 우선 노출 — 내부링크 연관성(구글 토픽 클러스터) 강화.

    제목 토큰 겹침 + 같은 format 가산점. 겹침이 없으면 최신순으로 채운다.
    """
    def toks(s):
        return {w for w in re.findall(r"[가-힣]{2,}", s or "") if len(w) >= 2}

    base = toks(p["title"]) | toks(p.get("meta_description") or "")
    scored = []
    for q in all_posts:
        if q["id"] == p["id"]:
            continue
        overlap = len(base & (toks(q["title"]) | toks(q.get("meta_description") or "")))
        bonus = 1 if q["format"] == p["format"] else 0
        scored.append((overlap * 2 + bonus, q))
    scored.sort(key=lambda x: -x[0])
    return [q for sc, q in scored[:limit]]


def author_box_html(lawyers_in_cluster, all_lawyers):
    """본문에 등장한 변호사들 (cluster sources) 우선 노출, 나머지는 일반 변호사 카드."""
    seen = set()
    rows = []
    for src in lawyers_in_cluster:
        slug = src["lawyer_slug"]
        if slug in seen:
            continue
        seen.add(slug)
        rows.append(
            f'''<div class="lawyer-row">
              <div class="lawyer-avatar">{esc(lawyer_initial(src["lawyer"]))}</div>
              <div class="lawyer-info">
                <div class="lawyer-name">{esc(src["lawyer"])}</div>
                <div class="lawyer-link"><a href="{esc(src["blog_url"])}" target="_blank" rel="nofollow noopener external">원본 블로그 →</a></div>
              </div>
            </div>'''
        )
    # 본문에 안 나온 변호사도 카드 하단에 추가
    for lw in all_lawyers:
        if lw["slug"] in seen:
            continue
        rows.append(
            f'''<div class="lawyer-row">
              <div class="lawyer-avatar">{esc(lawyer_initial(lw["display_name"]))}</div>
              <div class="lawyer-info">
                <div class="lawyer-name">{esc(lw["display_name"])}</div>
                <div class="lawyer-link"><a href="{esc(lw["blog_url"])}" target="_blank" rel="nofollow noopener external">원본 블로그 →</a></div>
              </div>
            </div>'''
        )
    return "\n".join(rows)


# ─────────────────────────────────────────────────────────
# 페이지 템플릿
# ─────────────────────────────────────────────────────────

def page_wrap(title, body, active_nav=None, extra_head="", base_path="",
              canonical_path="", description=None, og_type="website",
              og_image=None, jsonld=None):
    """전체 페이지 wrap (헤더 + 본문 + 푸터).
    base_path: 정적 자원 prefix ("../" 등). 루트는 ""
    canonical_path: SITE_URL 기준 절대 경로 (예: "/post/12/"). 빈 문자열이면 SITE_URL.
    description: 페이지별 메타 설명 (None이면 SITE_DESC).
    og_type: "website" | "article"
    og_image: 페이지별 OG 이미지 (None이면 SITE_OG_IMAGE).
    jsonld: JSON-LD structured data dict 또는 None.
    """
    import json as _json
    nav_items = "".join(
        f'<li><a href="{base_path}category/{f}/" class="{"is-active" if active_nav==f else ""}">{esc(FORMAT_LABELS[f])}</a></li>'
        for f in FORMAT_ORDER
    )
    # 신규 섹션(자료실·정보) 네비 — 큐레이션 카테고리 뒤에 붙인다.
    nav_items += "".join(
        f'<li><a href="{base_path}{path}" class="{"is-active" if active_nav==key else ""}">{esc(label)}</a></li>'
        for key, label, path in EXTRA_NAV
    )
    home_active = ' class="is-active"' if active_nav == "home" else ""
    # About 은 네비에서 숨김 (2026-06-05 사용자 결정). /about/ 페이지·푸터 링크는 유지.

    desc = description or SITE_DESC
    canon = SITE_URL.rstrip("/") + (canonical_path or "/")
    ogi = og_image or SITE_OG_IMAGE

    if NOINDEX:
        robots_meta = '<meta name="robots" content="noindex,nofollow,noarchive,nosnippet">\n<meta name="googlebot" content="noindex,nofollow">\n'
    else:
        robots_meta = '<meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">\n'

    jsonld_block = ""
    if jsonld and not NOINDEX:
        jsonld_block = f'<script type="application/ld+json">{_json.dumps(jsonld, ensure_ascii=False)}</script>\n'

    ga_block = ""
    if GA4_ID:
        ga_block = (
            f'<script async src="https://www.googletagmanager.com/gtag/js?id={GA4_ID}"></script>\n'
            f'<script>window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments);}}'
            f"gtag('js',new Date());gtag('config','{GA4_ID}');</script>\n"
        )

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
{robots_meta}<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{esc(canon)}">
<link rel="icon" href="/favicon.ico" sizes="any">
<link rel="icon" type="image/png" sizes="32x32" href="/static/favicon-32.png">
<link rel="icon" type="image/png" sizes="16x16" href="/static/favicon-16.png">
<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">
<link rel="manifest" href="/site.webmanifest">
<meta name="theme-color" content="#2A1F2D">
<meta property="og:type" content="{esc(og_type)}">
<meta property="og:site_name" content="{esc(SITE_NAME)}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{esc(canon)}">
<meta property="og:image" content="{esc(ogi)}">
<meta property="og:locale" content="ko_KR">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(desc)}">
<meta name="twitter:image" content="{esc(ogi)}">
<meta name="naver-site-verification" content="d8e12070c11d8b54f7c46565f14ed925e94e3c91">
<meta name="google-site-verification" content="">
<link rel="preconnect" href="https://cdn.jsdelivr.net">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard/dist/web/static/pretendard.css">
<link rel="stylesheet" href="{base_path}static/style.css?v={CSS_VER}">
{jsonld_block}{ga_block}{extra_head}
</head>
<body>
<header class="site-header">
  <div class="site-header-inner">
    <a href="{base_path or '/'}" class="brand">
      <span>{esc(SITE_NAME)}</span>
      <span class="brand-sub">{esc(SITE_TAGLINE)}</span>
    </a>
    <nav>
      <ul class="nav-list">
        <li><a href="{base_path}"{home_active}>전체</a></li>
        {nav_items}
      </ul>
    </nav>
  </div>
</header>
{body}
<footer class="site-footer">
  <div class="site-footer-inner">
    <div>
      <div style="color:#F5F1E8; font-weight:700; margin-bottom:8px;">{esc(SITE_NAME)}</div>
      <div style="margin-bottom:10px;">변호사 3인의 공개 블로그를 미디어 시점에서 재해설하는 독립 큐레이션 미디어.</div>
      <div style="font-size:12px; opacity:0.85; line-height:1.7;">
        운영: {esc(OPERATOR['name'])}<br>
        {esc(OPERATOR['email'])}<br>
        <a href="{base_path}privacy/" style="color:#F5F1E8; text-decoration:underline;">개인정보처리방침</a>
      </div>
      {footer_socials_html()}
    </div>
    <div class="disclaimer">
      ① 본 사이트는 변호사 3인의 공개 블로그를 큐레이션·재해설하는 독립 미디어입니다.<br>
      ② 변호사들로부터 사이트 운영 대가를 수수하지 않으며 운영자 자체 비용으로 운영됩니다.<br>
      ③ 각 글의 원본 출처는 본문 상단에 명시되며 변호사 블로그 링크는 nofollow 처리됩니다.<br>
      ④ 모든 콘텐츠는 일반 정보 제공 목적이며 법률 자문이 아닙니다. 구체 사안은 변호사와 직접 상담하시기 바랍니다.<br>
      ⑤ 광고 규정에 따른 광고 책임은 각 변호사 본인 블로그 운영자에게 귀속됩니다.
    </div>
  </div>
</footer>
</body>
</html>
"""


def card_html(p, base_path=""):
    thumb = p.get("thumbnail_url") or ""
    img_tag = (
        f'<img class="card-thumb" src="{esc(thumb)}" alt="" loading="lazy">'
        if thumb else '<div class="card-thumb"></div>'
    )
    return f"""<a class="card" href="{base_path}post/{p['id']}/">
  {img_tag}
  <div class="card-body">
    {tag_html(p['format'])}
    <h3 class="card-title">{esc(p['title'])}</h3>
    <p class="card-desc">{esc(p.get('meta_description') or '')}</p>
    <div class="card-meta">{fmt_date(p.get('published_at') or p.get('created_at'))} · {p.get('char_count',0):,}자</div>
  </div>
</a>"""


def hero_html(p, base_path=""):
    thumb = p.get("thumbnail_url") or ""
    img_tag = (
        f'<img class="hero-thumb" src="{esc(thumb)}" alt="">'
        if thumb else '<div class="hero-thumb"></div>'
    )
    return f"""<a class="hero-card" href="{base_path}post/{p['id']}/">
  {img_tag}
  <div class="hero-body">
    <div class="hero-tag">{tag_html(p['format'])}</div>
    <h2 class="hero-title">{esc(p['title'])}</h2>
    <p class="hero-desc">{esc(p.get('meta_description') or '')}</p>
    <div class="hero-meta">{fmt_date(p.get('published_at') or p.get('created_at'))} · {p.get('char_count',0):,}자</div>
  </div>
</a>"""


def build_index(posts, lawyers):
    if not posts:
        return page_wrap(
            SITE_NAME,
            '<div class="grid-wrap"><p>아직 발행된 글이 없습니다.</p></div>',
            active_nav="home",
        )
    hero = posts[0]
    rest = posts[1:]
    rest_cards = "\n".join(card_html(p) for p in rest)
    hero_block = f'<section class="hero">{hero_html(hero)}</section>'
    grid_block = f'''<section class="grid-wrap">
  <div class="section-head">
    <h2 class="section-title">최신 글</h2>
    <div class="section-meta">{len(posts)}편의 인사이트</div>
  </div>
  <div class="card-grid">
    {rest_cards}
  </div>
</section>''' if rest else ""
    body = hero_block + grid_block
    home_jsonld = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": SITE_NAME,
        "url": SITE_URL,
        "description": SITE_DESC,
        "inLanguage": "ko-KR",
        "potentialAction": {
            "@type": "SearchAction",
            "target": SITE_URL.rstrip("/") + "/?q={search_term_string}",
            "query-input": "required name=search_term_string",
        },
    }
    return page_wrap(
        f"{SITE_NAME} — {SITE_TAGLINE}",
        body,
        active_nav="home",
        canonical_path="/",
        description=SITE_DESC,
        jsonld=home_jsonld,
    )


def build_about():
    """About 페이지 — 미디어 정체성 + 운영자·변호사·합법성 4조건 충족 명시.

    변호사 광고규정·변호사법 §34 안전선의 가장 핵심적 방어선.
    이 페이지가 있어야 변협이 봐도, 구글이 봐도, 클라이언트 변호사가 봐도 미디어 정체성이 명확.
    """
    base_path = "../"

    lawyer_rows = "\n".join(
        f'''<div class="about-lawyer-row">
          <div class="about-lawyer-name">{esc(lw["name"])}</div>
          <div class="about-lawyer-firm">{esc(lw["firm"])}</div>
          {f'<div class="about-lawyer-blog"><a href="{esc(lw["blog"])}" target="_blank" rel="nofollow noopener external">원본 블로그 →</a></div>' if lw["blog"] else ''}
        </div>''' for lw in LAWYERS_PUBLIC
    )

    body = f'''<main class="about-wrap" style="max-width:760px; margin:48px auto; padding:0 24px;">
      <header style="margin-bottom:36px;">
        <div style="font-family:Georgia,serif; font-size:11px; letter-spacing:0.3em; color:var(--c-muted, #807763); text-transform:uppercase; margin-bottom:8px;">About</div>
        <h1 style="font-size:32px; font-weight:500; letter-spacing:-0.02em; margin-bottom:14px;">{esc(SITE_NAME)}는 독립 큐레이션 미디어입니다</h1>
        <p style="font-size:15px; color:var(--c-ink-2, #3A3A3A); line-height:1.7;">
          변호사 3인의 공개 블로그를 미디어 시점에서 재해설·큐레이션합니다.
          변호사 광고 대행이 아니며, 운영비는 운영자 자체 비용으로 부담합니다.
        </p>
      </header>

      <section style="margin-bottom:36px; padding:24px; border:1px solid #C8BFA6; background:#F8F2DF;">
        <h2 style="font-size:18px; font-weight:600; margin-bottom:14px;">미디어 정체성 5문장</h2>
        <ol style="padding-left:22px; line-height:1.8; font-size:14px;">
          <li>{esc(SITE_NAME)}는 신민호·김경인·권우상 변호사의 공개 블로그를 미디어 시점에서 재해설·큐레이션하는 독립 미디어입니다.</li>
          <li>운영: {esc(OPERATOR['name'])} (대표 {esc(OPERATOR['rep'])} / 사업자등록번호 {esc(OPERATOR['biz_no'])} / 이메일 {esc(OPERATOR['email'])}).</li>
          <li>본 사이트는 위 변호사들로부터 사이트 운영 대가를 수수하지 않으며 운영자 자체 비용으로 운영됩니다.</li>
          <li>각 글의 원본 출처는 본문 상단에 명시되며 변호사 블로그로의 외부 링크는 <code style="background:rgba(0,0,0,0.05); padding:1px 5px; border-radius:2px;">rel="nofollow"</code> 처리됩니다.</li>
          <li>본 사이트의 모든 콘텐츠는 일반 정보 제공 목적이며 법률 자문이 아닙니다. 광고 규정에 따른 광고 책임은 각 변호사 본인 블로그 운영자에게 귀속됩니다.</li>
        </ol>
      </section>

      <section style="margin-bottom:36px;">
        <h2 style="font-size:18px; font-weight:600; margin-bottom:14px;">큐레이션하는 변호사</h2>
        <p style="font-size:13px; color:var(--c-muted, #807763); margin-bottom:14px;">
          본 사이트는 아래 변호사들의 <strong>이미 공개된 블로그 글</strong>을 출처로 인용·재해설합니다.
          본 사이트의 콘텐츠는 변호사 본인이 작성·관여하지 않으며, 운영자가 미디어 시점에서 재구성한 결과물입니다.
        </p>
        <div style="display:grid; gap:12px;">
          {lawyer_rows}
        </div>
      </section>

      <section style="margin-bottom:36px;">
        <h2 style="font-size:18px; font-weight:600; margin-bottom:14px;">콘텐츠 생성 + 검수 파이프라인</h2>
        <ol style="padding-left:22px; line-height:1.85; font-size:14px;">
          <li><strong>수집</strong> — 변호사 공개 블로그의 글을 출처와 함께 자동 수집 (게시 후 7일 이상 경과한 글만 대상).</li>
          <li><strong>재해설</strong> — 운영자가 채팅 인터페이스 안에서 직접 미디어 시점의 요약·비교·Q&amp;A·주간 정리 4종 포맷으로 본문을 작성합니다. 변호사 본인은 작성·관여하지 않으며, 본문은 100% 운영자의 미디어 해설입니다.</li>
          <li><strong>광고규정 자동 검수</strong> — 발행 전 변호사 광고규정 7룰(R1~R7) 자동 차단·자동 부착.
            R1 단정적 표현, R2 승소율, R3 구체 수임가, R4 비교광고, R5 의뢰인 식별 (법원·일자·직업·회사·금액·지명·학교 등 종합 식별 가능성 포함), R6 출처 누락, R7 면책 자동 부착.</li>
          <li><strong>사람 검수</strong> — 운영자가 최종 확인 후 발행.</li>
        </ol>
        <p style="font-size:12.5px; color:var(--c-muted, #807763); margin-top:12px; line-height:1.6;">
          운영자는 콘텐츠 생성·재해설을 위한 외부 자동 생성 API를 일상 운영에서 사용하지 않으며,
          모든 본문은 운영자 본인의 명시 트리거 하에 작성·검토 후 발행됩니다.
        </p>
      </section>

      <section style="margin-bottom:36px;">
        <h2 style="font-size:18px; font-weight:600; margin-bottom:14px;">사업자정보</h2>
        <table style="width:100%; border-collapse:collapse; font-size:13.5px;">
          <tbody>
            <tr><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6; width:180px; color:var(--c-muted, #807763);">상호</td><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6;">{esc(OPERATOR['name'])}</td></tr>
            <tr><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6; color:var(--c-muted, #807763);">대표</td><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6;">{esc(OPERATOR['rep'])}</td></tr>
            <tr><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6; color:var(--c-muted, #807763);">사업자등록번호</td><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6;">{esc(OPERATOR['biz_no'])}</td></tr>
            <tr><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6; color:var(--c-muted, #807763);">이메일</td><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6;">{esc(OPERATOR['email'])}</td></tr>
            <tr><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6; color:var(--c-muted, #807763);">전화</td><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6;">{esc(OPERATOR['phone'])}</td></tr>
            <tr><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6; color:var(--c-muted, #807763);">주소</td><td style="padding:8px 12px; border-bottom:1px solid #C8BFA6;">{esc(OPERATOR['address'])}</td></tr>
            <tr><td style="padding:8px 12px; color:var(--c-muted, #807763);">개설</td><td style="padding:8px 12px;">{esc(OPERATOR['founded'])}</td></tr>
          </tbody>
        </table>
      </section>

      <section style="margin-bottom:36px;">
        <h2 style="font-size:18px; font-weight:600; margin-bottom:14px;">문의</h2>
        <p style="font-size:14px; line-height:1.7;">
          큐레이션 정정 요청, 인용 범위 협의, 미디어 협력 문의는 <a href="mailto:{esc(OPERATOR['email'])}" style="color:inherit; text-decoration:underline;">{esc(OPERATOR['email'])}</a> 로 보내주세요.
          개별 사건 상담은 본 사이트의 업무 범위가 아닙니다 — 본문 상단에 표기된 원본 출처(변호사 본인 블로그)를 통해 해당 변호사에게 직접 문의하시기 바랍니다.
        </p>
      </section>

      <section style="font-size:12.5px; color:var(--c-muted, #807763); line-height:1.7; padding-top:24px; border-top:1px solid #C8BFA6;">
        본 페이지는 변호사 광고규정·변호사법 §34 준수 차원에서 미디어 정체성을 명시합니다.
        본 사이트는 변호사 또는 그 사무직원이 아니며, 사건 알선·매칭·수수료 수수 행위를 일체 하지 않습니다.
        본 사이트의 모든 콘텐츠는 일반 정보 제공 목적이며 법률 자문이 아닙니다.
      </section>
    </main>'''
    about_desc = f"{SITE_NAME} 소개 — 변호사 3인의 공개 블로그를 미디어 시점에서 재해설하는 독립 큐레이션 미디어. 운영자·합법성·콘텐츠 파이프라인 명시."
    return page_wrap(
        f"About | {SITE_NAME}",
        body,
        active_nav="about",
        base_path=base_path,
        canonical_path="/about/",
        description=about_desc,
    )


def build_privacy():
    """개인정보처리방침 — 개인정보보호법 §30 표시 의무."""
    base_path = "../"
    body = f'''<main style="max-width:760px; margin:48px auto; padding:0 24px; font-size:14px; line-height:1.75;">
      <div style="font-family:Georgia,serif; font-size:11px; letter-spacing:0.3em; color:var(--c-muted, #807763); text-transform:uppercase; margin-bottom:8px;">Privacy</div>
      <h1 style="font-size:28px; font-weight:500; margin-bottom:24px;">개인정보처리방침</h1>

      <p style="margin-bottom:18px;">{esc(OPERATOR['name'])}(이하 "운영자")는 「개인정보 보호법」 등 관련 법령을 준수하며, 다음과 같이 본 사이트({esc(SITE_NAME)}, 이하 "본 사이트")의 개인정보 처리방침을 안내합니다.</p>

      <h2 style="font-size:17px; font-weight:600; margin:24px 0 10px;">1. 수집하는 개인정보 항목 및 수집 방법</h2>
      <p>본 사이트는 회원가입·로그인 기능을 제공하지 않으며, 방문자로부터 직접 개인정보를 수집하지 않습니다. 단, 다음 항목은 서비스 운영 과정에서 자동 수집될 수 있습니다.</p>
      <ul style="padding-left:22px;">
        <li>방문 로그 (IP 주소, 접속 시각, User-Agent, Referer) — Cloudflare Pages 기본 로그</li>
        <li>쿠키 — 사이트 환경 유지용 기능 쿠키 (필요 시)</li>
      </ul>

      <h2 style="font-size:17px; font-weight:600; margin:24px 0 10px;">2. 개인정보의 수집·이용 목적</h2>
      <ul style="padding-left:22px;">
        <li>방문 통계 분석 (사이트 운영 개선 목적)</li>
        <li>이상 트래픽·악의적 접근 차단 (보안 목적)</li>
      </ul>

      <h2 style="font-size:17px; font-weight:600; margin:24px 0 10px;">3. 개인정보의 보유·이용 기간</h2>
      <p>방문 로그는 수집일로부터 최대 90일간 보관 후 자동 파기됩니다.</p>

      <h2 style="font-size:17px; font-weight:600; margin:24px 0 10px;">4. 개인정보의 제3자 제공</h2>
      <p>본 사이트는 방문자의 개인정보를 외부에 제공·판매하지 않습니다.</p>

      <h2 style="font-size:17px; font-weight:600; margin:24px 0 10px;">5. 개인정보 처리위탁</h2>
      <p>본 사이트는 Cloudflare Pages (Cloudflare Inc., 美) 인프라를 사용하며, 방문 로그가 Cloudflare 서버에 일시적으로 저장될 수 있습니다.</p>

      <h2 style="font-size:17px; font-weight:600; margin:24px 0 10px;">6. 이용자의 권리</h2>
      <p>방문자는 본인의 개인정보 처리에 대한 열람·정정·삭제·처리정지 요구를 할 수 있으며, 운영자는 지체 없이 조치합니다.</p>

      <h2 style="font-size:17px; font-weight:600; margin:24px 0 10px;">7. 개인정보 보호책임자</h2>
      <ul style="padding-left:22px;">
        <li>책임자: {esc(OPERATOR['rep'])} (운영자 대표)</li>
        <li>이메일: <a href="mailto:{esc(OPERATOR['email'])}" style="color:inherit; text-decoration:underline;">{esc(OPERATOR['email'])}</a></li>
      </ul>

      <h2 style="font-size:17px; font-weight:600; margin:24px 0 10px;">8. 변경 고지</h2>
      <p>본 방침의 내용 추가·삭제·수정이 있을 시 본 페이지를 통해 고지합니다.</p>

      <p style="margin-top:30px; padding-top:16px; border-top:1px solid #C8BFA6; font-size:12.5px; color:var(--c-muted, #807763);">
        시행일: {esc(OPERATOR['founded'])}
      </p>
    </main>'''
    return page_wrap(
        f"개인정보처리방침 | {SITE_NAME}",
        body,
        active_nav=None,
        base_path=base_path,
        canonical_path="/privacy/",
        description=f"{SITE_NAME} 개인정보처리방침 — 수집 항목·이용 목적·보유 기간·이용자 권리 안내.",
    )


def build_category(fmt, posts):
    base_path = "../../"
    label = FORMAT_LABELS.get(fmt, fmt)
    items = [p for p in posts if p["format"] == fmt]
    cards = "\n".join(card_html(p, base_path=base_path) for p in items) if items else \
        "<p>아직 발행된 글이 없습니다.</p>"
    body = f'''<section class="grid-wrap" style="margin-top:48px;">
  <div class="section-head">
    <h2 class="section-title">{esc(label)} <span style="color:var(--c-muted); font-weight:400;">({len(items)}편)</span></h2>
    <div class="section-meta"><a href="{base_path}" style="color:var(--c-muted);">← 전체로</a></div>
  </div>
  <div class="card-grid">
    {cards}
  </div>
</section>'''
    cat_desc = f"{SITE_NAME} {label} 카테고리 — 변호사 3인이 공개한 {label} 포맷 글 {len(items)}편을 미디어 시점으로 큐레이션."
    return page_wrap(
        f"{label} | {SITE_NAME}",
        body,
        active_nav=fmt,
        base_path=base_path,
        canonical_path=f"/category/{fmt}/",
        description=cat_desc,
    )


def build_post(p, all_posts, lawyers):
    base_path = "../../"
    content = strip_h1(p["content_html"])
    content_with_ids, toc = extract_toc(content)
    toc_items = "".join(f'<li><a href="#{slug}">{esc(text)}</a></li>' for slug, text in toc)
    toc_block = f'''<aside class="post-toc">
      <div class="post-toc-title">CONTENTS</div>
      <ul>{toc_items}</ul>
    </aside>''' if toc else "<aside></aside>"

    sources = fetch_cluster_sources(p.get("cluster_id"))
    author_rows = author_box_html(sources, lawyers)

    related = related_posts(p, all_posts, limit=3)
    related_cards = "".join(
        f'''<a class="related-card" href="{base_path}post/{q['id']}/">
            {tag_html(q['format'])}
            <div class="title">{esc(q['title'])}</div>
        </a>''' for q in related
    )
    related_block = f'''<section class="related">
        <div class="section-head">
            <h2 class="section-title">관련 글</h2>
        </div>
        <div class="related-grid">{related_cards}</div>
    </section>''' if related else ""

    thumb = p.get("thumbnail_url") or ""
    hero_img = f'<img class="post-hero-img" src="{esc(thumb)}" alt="">' if thumb else ""

    share_script = """
<script>
function copyURL(){navigator.clipboard.writeText(location.href).then(()=>{const b=event.target;const o=b.textContent;b.textContent='✓ 복사됨';setTimeout(()=>b.textContent=o,1500);});}

document.addEventListener('DOMContentLoaded',()=>{
  const headings=document.querySelectorAll('.post-content h2[id]');
  const links=document.querySelectorAll('.post-toc a');
  if(!headings.length||!links.length)return;
  const io=new IntersectionObserver((entries)=>{
    entries.forEach(e=>{
      if(e.isIntersecting){
        const id=e.target.id;
        links.forEach(a=>a.classList.toggle('is-active',a.getAttribute('href')==='#'+id));
      }
    });
  },{rootMargin:'-30% 0px -60% 0px'});
  headings.forEach(h=>io.observe(h));
});
</script>
"""

    body = f'''<main class="post-wrap">
    {toc_block}
    <article class="post-main">
      <header class="post-header">
        {tag_html(p['format'])}
        <h1 class="post-title">{esc(p['title'])}</h1>
        <p class="post-summary">{esc(p.get('meta_description') or '')}</p>
        <div class="post-meta">
          <span>📅 {fmt_date(p.get('published_at') or p.get('created_at'))}</span>
          <span>📄 {p.get('char_count',0):,}자</span>
          <span>👥 변호사 {len(set(s['lawyer_slug'] for s in sources)) if sources else len(lawyers)}인</span>
        </div>
      </header>
      {hero_img}
      <div class="post-content">{content_with_ids}</div>
    </article>
    <aside class="post-aside">
      <div class="aside-box">
        <div class="aside-box-title">변호사 원본</div>
        {author_rows}
        <div class="share-bar">
          <button class="share-btn" onclick="copyURL()">🔗 링크 복사</button>
        </div>
      </div>
    </aside>
  </main>
  {related_block}
'''
    post_url_path = f"/post/{p['id']}/"
    post_desc = p.get("meta_description") or SITE_DESC
    canonical_full = SITE_URL.rstrip("/") + post_url_path

    published = p.get("published_at") or p.get("created_at") or ""
    modified = p.get("updated_at") or published
    article = {
        "@type": "Article",
        "@id": canonical_full + "#article",
        "headline": p["title"][:110],          # 구글 권장 상한
        "description": post_desc,
        "image": p.get("thumbnail_url") or SITE_OG_IMAGE,
        "datePublished": published,
        "dateModified": modified,
        # E-E-A-T: 저자를 사이트가 아니라 원본을 쓴 변호사(Person)로 명시.
        "author": _person_authors(sources, lawyers),
        "publisher": {
            "@type": "Organization",
            "name": SITE_NAME,
            "url": SITE_URL,
            "logo": {"@type": "ImageObject", "url": SITE_OG_IMAGE},
        },
        "mainEntityOfPage": {"@type": "WebPage", "@id": canonical_full},
        "inLanguage": "ko-KR",
        "articleSection": FORMAT_LABELS.get(p.get("format"), ""),
        "wordCount": p.get("char_count") or 0,
        "isAccessibleForFree": True,
    }
    if sources:
        # 기계가독 출처 — AI 요약/브리핑이 인용 주체를 특정할 수 있게 한다.
        article["citation"] = [
            {"@type": "CreativeWork", "name": s["title"], "url": s["blog_url"],
             "author": {"@type": "Person", "name": s["lawyer"]}}
            for s in sources
        ]
        article["isBasedOn"] = [s["blog_url"] for s in sources]

    graph = [article, _breadcrumb(p.get("format", "news"), p["title"], canonical_full)]

    # Q&A 구조가 있으면 FAQPage 동시 발행 — 구글 FAQ 리치결과 + AI 답변 인용 단위.
    qa = _qa_pairs(content_with_ids)
    if len(qa) >= 2:
        graph.append({
            "@type": "FAQPage",
            "@id": canonical_full + "#faq",
            "mainEntity": [
                {"@type": "Question", "name": q,
                 "acceptedAnswer": {"@type": "Answer", "text": a}}
                for q, a in qa
            ],
        })

    jsonld = {"@context": "https://schema.org", "@graph": graph}
    return page_wrap(
        f"{p['title']} | {SITE_NAME}",
        body,
        base_path=base_path,
        extra_head=share_script,
        canonical_path=post_url_path,
        description=post_desc,
        og_type="article",
        og_image=(p.get("thumbnail_url") or SITE_OG_IMAGE),
        jsonld=jsonld,
    )


# ─────────────────────────────────────────────────────────
# 신규 섹션: 법률 자료실(/forms/) + 기관 정보(/info/)
# ─────────────────────────────────────────────────────────

def _res_db():
    """legal_resources.db 연결 (없으면 None — 기존 빌드 무영향)."""
    if not RES_DB_PATH.exists():
        return None
    c = sqlite3.connect(RES_DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def _res_query(sql, params=()):
    c = _res_db()
    if c is None:
        return []
    try:
        with c:
            return [dict(r) for r in c.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []  # 테이블 부재 등 — 빈 결과로 graceful
    finally:
        c.close()


def fetch_forms():
    return _res_query(
        "SELECT * FROM forms WHERE status='published' "
        "ORDER BY datetime(COALESCE(published_at, created_at)) DESC, id DESC"
    )


def fetch_info():
    return _res_query(
        "SELECT * FROM gov_contents WHERE status='published' "
        "ORDER BY datetime(COALESCE(published_at, created_at)) DESC, id DESC"
    )


def md_to_html(md: str) -> str:
    """의존성 없는 미니 마크다운 → HTML. ##/### 제목, - / 1. 목록, **굵게**, 단락, [링크](url).
    모든 텍스트는 esc 로 이스케이프 후 인라인 서식만 재주입(XSS 안전)."""
    if not md:
        return ""

    def inline(s):
        s = esc(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"\[(.+?)\]\((https?://[^\s)]+)\)",
                   r'<a href="\2" target="_blank" rel="nofollow noopener">\1</a>', s)
        return s

    lines = md.replace("\r\n", "\n").split("\n")
    out, i, n = [], 0, len(lines)
    while i < n:
        ln = lines[i].rstrip()
        if not ln.strip():
            i += 1
            continue
        m = re.match(r"^(#{2,4})\s+(.*)$", ln)
        if m:
            lvl = len(m.group(1))
            out.append(f"<h{lvl}>{inline(m.group(2).strip())}</h{lvl}>")
            i += 1
            continue
        if re.match(r"^\s*[-*]\s+", ln):
            items = []
            while i < n and re.match(r"^\s*[-*]\s+", lines[i]):
                # re.sub 결과를 먼저 변수로 — f-string 표현식에 백슬래시 금지(py3.9)
                txt = inline(re.sub(r"^\s*[-*]\s+", "", lines[i]).strip())
                items.append("<li>" + txt + "</li>")
                i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        if re.match(r"^\s*\d+\.\s+", ln):
            items = []
            while i < n and re.match(r"^\s*\d+\.\s+", lines[i]):
                txt = inline(re.sub(r"^\s*\d+\.\s+", "", lines[i]).strip())
                items.append("<li>" + txt + "</li>")
                i += 1
            out.append("<ol>" + "".join(items) + "</ol>")
            continue
        # 단락 (연속 비어있지 않은 줄 묶기)
        para = [ln]
        i += 1
        while i < n and lines[i].strip() and not re.match(r"^(#{2,4}\s|\s*[-*]\s|\s*\d+\.\s)", lines[i]):
            para.append(lines[i].rstrip())
            i += 1
        out.append("<p>" + inline(" ".join(para)) + "</p>")
    return "\n".join(out)


def form_card_html(f, base_path=""):
    cat = FORM_CAT_LABELS.get(f.get("category"), f.get("category") or "")
    return f"""<a class="card res-card" href="{base_path}forms/{esc(f['slug'])}/">
  <div class="card-body">
    <span class="tag tag-form">{esc(cat)}</span>
    <h3 class="card-title">{esc(f['title'])}</h3>
    <p class="card-desc">{esc(f.get('summary') or '')}</p>
    <div class="card-meta">{esc(RES_SOURCE_LABELS.get(f.get('source'), '공공기관'))} · 양식 다운로드</div>
  </div>
</a>"""


def info_card_html(it, base_path=""):
    """카드뉴스형 /info/ 목록 카드. 스크린리더가 유형+제목+출처를 한 번에 읽도록
    aria-label 을 명시하고, 날짜는 <time datetime> 으로 기계가독 처리한다."""
    typ = INFO_TYPE_LABELS.get(it.get("source_type"), it.get("source_type") or "정보")
    source_label = RES_SOURCE_LABELS.get(it.get("source"), "공공기관")
    date_raw = it.get("published_date") or it.get("published_at") or ""
    date_disp = fmt_date(date_raw)
    aria = f"{typ} · {it['title']} · 출처 {source_label}"
    return f"""<a class="card res-card" href="{base_path}info/{esc(it['slug'])}/" aria-label="{esc(aria)}">
  <div class="card-body">
    <span class="tag tag-info">{esc(typ)}</span>
    <h3 class="card-title">{esc(it['title'])}</h3>
    <p class="card-desc">{esc(it.get('summary') or '')}</p>
    <div class="card-meta">{esc(source_label)} · <time datetime="{esc(date_raw)}">{esc(date_disp)}</time></div>
  </div>
</a>"""


def build_forms_index(forms):
    base_path = "../"
    intro = (
        "법원·공공기관이 제공하는 소송·신청 서식을 분야별로 모았습니다. "
        "각 양식은 <strong>언제 쓰는지·작성법·제출처·관련 법령</strong>을 정리한 안내와 "
        "공식 출처 링크를 함께 제공합니다."
    )
    sections = ""
    for cat in FORM_CAT_ORDER:
        items = [f for f in forms if f.get("category") == cat]
        if not items:
            continue
        cards = "\n".join(form_card_html(f, base_path=base_path) for f in items)
        sections += f'''<div class="section-head" style="margin-top:36px;">
    <h2 class="section-title">{esc(FORM_CAT_LABELS[cat])} <span style="color:var(--c-muted);font-weight:400;">({len(items)})</span></h2>
  </div>
  <div class="card-grid">{cards}</div>'''
    if not sections:
        sections = '<p style="margin-top:24px;">준비 중입니다. 곧 양식이 추가됩니다.</p>'
    body = f'''<section class="grid-wrap" style="margin-top:40px;">
  <div class="section-head">
    <h1 class="section-title">법률 양식 자료실</h1>
    <div class="section-meta">{len(forms)}종</div>
  </div>
  <p style="color:var(--c-ink-2,#3A3A3A);line-height:1.7;margin:8px 0 4px;">{intro}</p>
  {sections}
</section>'''
    jsonld = {
        "@context": "https://schema.org", "@type": "CollectionPage",
        "name": "법률 양식 자료실", "url": SITE_URL + "/forms/",
        "description": "법원·공공기관 제공 소송·신청 서식 모음 — 작성법·제출처·관련 법령 안내.",
        "inLanguage": "ko-KR",
        "hasPart": [{"@type": "DigitalDocument", "name": f["title"],
                      "url": f"{SITE_URL}/forms/{f['slug']}/"} for f in forms[:50]],
    }
    return page_wrap(
        f"법률 양식 자료실 | {SITE_NAME}", body,
        active_nav="forms", base_path=base_path, canonical_path="/forms/",
        description="법원·공공기관이 제공하는 소장·지급명령·가압류·내용증명 등 법률 양식을 분야별로 모았습니다. 작성법·제출처·관련 법령 안내와 공식 출처 제공.",
        jsonld=jsonld,
    )


def build_form_page(f, forms):
    base_path = "../../"
    cat = FORM_CAT_LABELS.get(f.get("category"), "")
    body_html = md_to_html(f.get("description_md") or "")

    # 다운로드 박스 (미러 + 공식 출처 항상 병기)
    dl_rows = []
    if f.get("mirror_url"):
        size = f.get("file_bytes")
        sz = f" ({size//1024} KB)" if size else ""
        dl_rows.append(
            f'<a class="dl-btn dl-primary" href="{esc(f["mirror_url"])}" '
            f'target="_blank" rel="noopener" download>⬇ 양식 다운로드 (PDF{sz})</a>'
        )
    dl_rows.append(
        f'<a class="dl-btn dl-secondary" href="{esc(f["official_url"])}" '
        f'target="_blank" rel="nofollow noopener external">공식 출처에서 보기 →</a>'
    )
    related_law = (
        f'<div class="form-law"><strong>관련 법령</strong> · {esc(f["related_law"])}</div>'
        if f.get("related_law") else ""
    )
    download_box = f'''<div class="dl-box">
      <div class="dl-box-title">{esc(f["title"])} 내려받기</div>
      <div class="dl-actions">{"".join(dl_rows)}</div>
      <p class="dl-note">※ 자체 미러 사본과 공식 출처를 함께 제공합니다. 제출 전 최신 양식 여부를 공식 출처에서 확인하세요.</p>
    </div>'''

    # 관련 양식 (같은 분야)
    rel = [g for g in forms if g["id"] != f["id"] and g.get("category") == f.get("category")][:4]
    rel_cards = "".join(
        f'<a class="related-card" href="{base_path}forms/{esc(g["slug"])}/">'
        f'<span class="tag tag-form">{esc(FORM_CAT_LABELS.get(g.get("category"),""))}</span>'
        f'<div class="title">{esc(g["title"])}</div></a>' for g in rel
    )
    rel_block = (f'<section class="related"><div class="section-head">'
                 f'<h2 class="section-title">같은 분야 양식</h2></div>'
                 f'<div class="related-grid">{rel_cards}</div></section>') if rel else ""

    body = f'''<main class="post-wrap form-wrap">
    <aside></aside>
    <article class="post-main">
      <header class="post-header">
        <span class="tag tag-form">{esc(cat)}</span>
        <h1 class="post-title">{esc(f["title"])}</h1>
        <p class="post-summary">{esc(f.get("summary") or "")}</p>
        <div class="post-meta">
          <span>🏛 {esc(RES_SOURCE_LABELS.get(f.get("source"), "공공기관"))}</span>
          <span>📄 PDF 양식</span>
        </div>
      </header>
      {download_box}
      <div class="post-content">{body_html}</div>
      {related_law}
      {download_box}
    </article>
    <aside></aside>
  </main>
  {rel_block}
'''
    url_path = f"/forms/{f['slug']}/"
    desc = f.get("summary") or f"{f['title']} 양식 — 작성법·제출처·관련 법령 안내와 공식 출처."
    canonical_full = SITE_URL.rstrip("/") + url_path
    # 본문에서 FAQ 성격(질문형 ## )이 있으면 Article + 다운로드 가능한 문서로 표현
    jsonld = {
        "@context": "https://schema.org", "@type": "HowTo",
        "name": f["title"], "description": desc,
        "inLanguage": "ko-KR",
        "mainEntityOfPage": {"@type": "WebPage", "@id": canonical_full},
    }
    return page_wrap(
        f"{f['title']} 양식 (작성법·다운로드) | {SITE_NAME}", body,
        active_nav="forms", base_path=base_path, canonical_path=url_path,
        description=desc, og_type="article", jsonld=jsonld,
    )


def build_info_index(info):
    base_path = "../"
    intro = (
        "법제처·법원 등 공공기관의 판례·법령해석례 등 정보성 콘텐츠를 "
        "<strong>제목과 핵심 요약</strong>으로 정리하고 공식 원문 출처를 함께 제공합니다. "
        "요약은 공식 판시사항·판결요지 등 원자료를 그대로 인용합니다."
    )
    cards = "\n".join(info_card_html(it, base_path=base_path) for it in info) \
        if info else '<p style="margin-top:24px;">준비 중입니다. 곧 콘텐츠가 추가됩니다.</p>'
    disclaimer_html = (
        f'<p class="disclaimer-note" role="note" '
        f'style="font-size:12.5px;color:var(--c-muted,#807763);'
        f'border-left:3px solid #C8BFA6;padding:8px 12px;margin:14px 0 0;">'
        f'{esc(INFO_DISCLAIMER)}</p>'
    )
    body = f'''<section class="grid-wrap" style="margin-top:40px;">
  <div class="section-head">
    <h1 class="section-title">기관 법률정보</h1>
    <div class="section-meta">{len(info)}건</div>
  </div>
  <p style="color:var(--c-ink-2,#3A3A3A);line-height:1.7;margin:8px 0 4px;">{intro}</p>
  {disclaimer_html}
  <div class="card-grid" style="margin-top:24px;">{cards}</div>
</section>'''
    jsonld = {
        "@context": "https://schema.org", "@type": "CollectionPage",
        "name": "기관 법률정보", "url": SITE_URL + "/info/",
        "description": "법제처·법원 등 공공기관의 판례·법령해석례 핵심 요약과 공식 출처.",
        "inLanguage": "ko-KR",
    }
    return page_wrap(
        f"기관 법률정보 (판례·법령해석례) | {SITE_NAME}", body,
        active_nav="info", base_path=base_path, canonical_path="/info/",
        description="법제처·법원 등 공공기관의 판례·법령해석례를 제목과 핵심 요약으로 모았습니다. 공식 원문 출처 제공.",
        jsonld=jsonld,
    )


def build_info_page(it, info):
    base_path = "../../"
    typ = INFO_TYPE_LABELS.get(it.get("source_type"), it.get("source_type") or "정보")
    body_html = md_to_html(it.get("body_md") or "")

    # 핵심 포인트 (GEO 인용성 — 첫 화면 자기완결 요약)
    points_block = ""
    try:
        pts = json.loads(it.get("key_points") or "[]")
    except Exception:
        pts = []
    if pts:
        lis = "".join(f"<li>{esc(p)}</li>" for p in pts if p)
        points_block = f'<div class="info-points"><div class="info-points-title">핵심 요약</div><ul>{lis}</ul></div>'

    # 접근성: 버튼 텍스트("원문 보기")만으로는 실제 목적지가 어디인지 스크린리더/저시력
    # 사용자에게 드러나지 않으므로, 원문 URL 그 자체를 눈에 보이는 텍스트로도 병기한다.
    source_box = f'''<div class="dl-box">
      <div class="dl-box-title">원문 출처</div>
      <div class="dl-actions">
        <a class="dl-btn dl-secondary" href="{esc(it["official_url"])}" target="_blank" rel="nofollow noopener external"
           aria-label="{esc(RES_SOURCE_LABELS.get(it.get('source'), '공공기관'))} 원문 페이지로 이동: {esc(it['official_url'])}">
          {esc(RES_SOURCE_LABELS.get(it.get("source"), "공공기관"))} 원문 보기 →</a>
      </div>
      <p class="dl-url" style="font-size:12.5px;word-break:break-all;margin:8px 0 0;">
        <span style="color:var(--c-muted,#807763);">원문 링크</span>
        <code>{esc(it["official_url"])}</code>
      </p>
      <p class="dl-note">※ 본 페이지는 공식 자료를 요약·정리한 것으로, 정확한 내용은 위 원문을 확인하세요.</p>
    </div>'''
    disclaimer_html = (
        f'<p class="disclaimer-note" role="note" '
        f'style="font-size:12.5px;color:var(--c-muted,#807763);'
        f'border-left:3px solid #C8BFA6;padding:8px 12px;margin:16px 0;">'
        f'{esc(INFO_DISCLAIMER)}</p>'
    )

    rel = [q for q in info if q["id"] != it["id"]][:4]
    rel_cards = "".join(
        f'<a class="related-card" href="{base_path}info/{esc(q["slug"])}/">'
        f'<span class="tag tag-info">{esc(INFO_TYPE_LABELS.get(q.get("source_type"), "정보"))}</span>'
        f'<div class="title">{esc(q["title"])}</div></a>' for q in rel
    )
    rel_block = (f'<section class="related"><div class="section-head">'
                 f'<h2 class="section-title">관련 정보</h2></div>'
                 f'<div class="related-grid">{rel_cards}</div></section>') if rel else ""

    body = f'''<main class="post-wrap">
    <aside></aside>
    <article class="post-main">
      <header class="post-header">
        <span class="tag tag-info">{esc(typ)}</span>
        <h1 class="post-title">{esc(it["title"])}</h1>
        <p class="post-summary">{esc(it.get("summary") or "")}</p>
        <div class="post-meta">
          <span>🏛 {esc(RES_SOURCE_LABELS.get(it.get("source"), "공공기관"))}</span>
          <span>📅 {fmt_date(it.get("published_date") or it.get("published_at"))}</span>
        </div>
      </header>
      {points_block}
      <div class="post-content">{body_html}</div>
      {source_box}
      {disclaimer_html}
    </article>
    <aside></aside>
  </main>
  {rel_block}
'''
    url_path = f"/info/{it['slug']}/"
    desc = it.get("summary") or it["title"]
    canonical_full = SITE_URL.rstrip("/") + url_path
    jsonld = {
        "@context": "https://schema.org", "@type": "Article",
        "headline": it["title"], "description": desc,
        "datePublished": (it.get("published_date") or it.get("published_at") or ""),
        "author": {"@type": "Organization", "name": RES_SOURCE_LABELS.get(it.get("source"), "공공기관")},
        "publisher": {"@type": "Organization", "name": SITE_NAME,
                      "logo": {"@type": "ImageObject", "url": SITE_OG_IMAGE}},
        "mainEntityOfPage": {"@type": "WebPage", "@id": canonical_full},
        "inLanguage": "ko-KR",
        "isBasedOn": it.get("official_url"),
    }
    return page_wrap(
        f"{it['title']} | {SITE_NAME}", body,
        active_nav="info", base_path=base_path, canonical_path=url_path,
        description=desc, og_type="article", jsonld=jsonld,
    )


# ─────────────────────────────────────────────────────────
# 빌드
# ─────────────────────────────────────────────────────────

def write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def build(out_dir: Path = DIST):
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    posts = fetch_posts()
    lawyers = fetch_lawyers()

    # static
    # iCloud 퇴거(dataless) 방어 — 파일을 먼저 read 해 실체화한 뒤 복사한다.
    # 퇴거된 파일을 copytree 로 바로 복사하면 'Resource deadlock avoided'(Errno 11)로
    # 빌드가 죽는다 (2026-08-05 10:00 발행 실패 실증: DB 는 published 전환됐는데 배포 누락).
    static_out = out_dir / "static"
    if STATIC_SRC.exists():
        for f in STATIC_SRC.rglob("*"):
            if f.is_file():
                try:
                    f.read_bytes()  # 읽기가 iCloud 다운로드를 트리거
                except OSError:
                    pass  # 실체화 실패 시 copytree 단계에서 다시 드러남
        shutil.copytree(STATIC_SRC, static_out)
    print(f"[1/4] static copied: {static_out}")

    # favicon: 루트 /favicon.ico (브라우저 기본 요청) + web manifest
    import json as _json
    fav = STATIC_SRC / "favicon.ico"
    if fav.exists():
        shutil.copy2(fav, out_dir / "favicon.ico")
    write(out_dir / "site.webmanifest", _json.dumps({
        "name": SITE_NAME, "short_name": SITE_NAME,
        "icons": [
            {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
        "theme_color": "#2A1F2D", "background_color": "#FAFAF8", "display": "standalone",
    }, ensure_ascii=False))

    # index
    write(out_dir / "index.html", build_index(posts, lawyers))
    print(f"[2/4] index.html (posts={len(posts)})")

    # categories
    for fmt in FORMAT_ORDER:
        write(out_dir / "category" / fmt / "index.html", build_category(fmt, posts))
    print(f"[3/4] categories ({len(FORMAT_ORDER)})")

    # posts
    for p in posts:
        write(out_dir / "post" / str(p["id"]) / "index.html", build_post(p, posts, lawyers))
    print(f"[4/4] posts ({len(posts)})")

    # about / privacy (P0-A · 2026-05-20 미디어 정체성)
    write(out_dir / "about" / "index.html", build_about())
    write(out_dir / "privacy" / "index.html", build_privacy())
    print("[+] about/ + privacy/ generated")

    # 신규 섹션: 법률 자료실(/forms/) + 기관 정보(/info/)
    #   legal_resources.db 가 없거나 비어 있으면 인덱스만 '준비 중'으로 생성(무회귀).
    forms = fetch_forms()
    info = fetch_info()
    write(out_dir / "forms" / "index.html", build_forms_index(forms))
    for f in forms:
        write(out_dir / "forms" / f["slug"] / "index.html", build_form_page(f, forms))
    write(out_dir / "info" / "index.html", build_info_index(info))
    for it in info:
        write(out_dir / "info" / it["slug"] / "index.html", build_info_page(it, info))
    print(f"[+] forms/ ({len(forms)}) + info/ ({len(info)}) generated")

    # robots / sitemap / headers
    if NOINDEX:
        # 전면 차단 모드 — 검색엔진 크롤링 금지, sitemap 미생성
        write(out_dir / "robots.txt", "User-agent: *\nDisallow: /\n")
        # Cloudflare Pages _headers — 모든 응답에 X-Robots-Tag: noindex 헤더 추가
        write(out_dir / "_headers", "/*\n  X-Robots-Tag: noindex, nofollow, noarchive, nosnippet\n  Cache-Control: public, max-age=60\n")
    else:
        # SEO 오픈 모드 — 크롤링 허용 + sitemap 발행 + 보안 헤더만 부착
        write(
            out_dir / "robots.txt",
            (
                "User-agent: *\n"
                "Allow: /\n"
                "Disallow: /privacy/\n"
                f"Sitemap: {SITE_URL}/sitemap.xml\n"
            ),
        )

        def iso_date(s):
            if not s:
                return datetime.now().strftime("%Y-%m-%d")
            try:
                return datetime.fromisoformat(s.split(".")[0]).strftime("%Y-%m-%d")
            except Exception:
                return s[:10]

        latest = iso_date(posts[0].get("published_at") or posts[0].get("created_at")) if posts else datetime.now().strftime("%Y-%m-%d")
        sitemap = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        sitemap += f'  <url><loc>{SITE_URL}/</loc><lastmod>{latest}</lastmod><changefreq>daily</changefreq><priority>1.0</priority></url>\n'
        sitemap += f'  <url><loc>{SITE_URL}/about/</loc><changefreq>monthly</changefreq><priority>0.5</priority></url>\n'
        for fmt in FORMAT_ORDER:
            sitemap += f'  <url><loc>{SITE_URL}/category/{fmt}/</loc><lastmod>{latest}</lastmod><changefreq>weekly</changefreq><priority>0.7</priority></url>\n'
        for p in posts:
            d = iso_date(p.get("published_at") or p.get("created_at"))
            sitemap += f'  <url><loc>{SITE_URL}/post/{p["id"]}/</loc><lastmod>{d}</lastmod><changefreq>monthly</changefreq><priority>0.8</priority></url>\n'
        # 신규 섹션: 자료실 + 정보
        sitemap += f'  <url><loc>{SITE_URL}/forms/</loc><lastmod>{latest}</lastmod><changefreq>weekly</changefreq><priority>0.8</priority></url>\n'
        for f in forms:
            d = iso_date(f.get("published_at") or f.get("created_at"))
            sitemap += f'  <url><loc>{SITE_URL}/forms/{f["slug"]}/</loc><lastmod>{d}</lastmod><changefreq>monthly</changefreq><priority>0.7</priority></url>\n'
        sitemap += f'  <url><loc>{SITE_URL}/info/</loc><lastmod>{latest}</lastmod><changefreq>daily</changefreq><priority>0.8</priority></url>\n'
        for it in info:
            d = iso_date(it.get("published_at") or it.get("created_at"))
            sitemap += f'  <url><loc>{SITE_URL}/info/{it["slug"]}/</loc><lastmod>{d}</lastmod><changefreq>monthly</changefreq><priority>0.6</priority></url>\n'
        sitemap += '</urlset>\n'
        write(out_dir / "sitemap.xml", sitemap)

        # Cloudflare Pages 보안 + 캐싱 헤더 (noindex 제거)
        write(
            out_dir / "_headers",
            (
                "/*\n"
                "  X-Content-Type-Options: nosniff\n"
                "  X-Frame-Options: SAMEORIGIN\n"
                "  Referrer-Policy: strict-origin-when-cross-origin\n"
                "  Permissions-Policy: geolocation=(), microphone=(), camera=()\n"
                "  Cache-Control: public, max-age=300, s-maxage=600\n"
                "\n"
                "/static/*\n"
                "  Cache-Control: public, max-age=31536000, immutable\n"
            ),
        )

    write(out_dir / "404.html", page_wrap(
        f"찾을 수 없음 | {SITE_NAME}",
        '<div class="grid-wrap" style="text-align:center; padding: 80px 24px;"><h1 style="font-size:32px;">404</h1><p>요청하신 페이지를 찾을 수 없습니다.</p><p><a href="/" style="color: var(--c-accent);">홈으로 →</a></p></div>',
    ))

    print(f"\n✅ Built {out_dir} — total {sum(1 for _ in out_dir.rglob('*.html'))} HTML files")
    return out_dir


# ─────────────────────────────────────────────────────────
# 미리보기 서버
# ─────────────────────────────────────────────────────────

def serve(out_dir: Path = DIST, port: int = 7710):
    import os
    os.chdir(out_dir)
    handler = SimpleHTTPRequestHandler
    with socketserver.TCPServer(("127.0.0.1", port), handler) as httpd:
        print(f"\n🌐 Preview: http://127.0.0.1:{port}")
        print("   Ctrl+C to stop\n")
        httpd.serve_forever()


# ─────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=str(DIST))
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--port", type=int, default=7710)
    args = ap.parse_args()

    out_dir = Path(args.output)
    build(out_dir)
    if args.serve:
        serve(out_dir, port=args.port)


if __name__ == "__main__":
    main()
