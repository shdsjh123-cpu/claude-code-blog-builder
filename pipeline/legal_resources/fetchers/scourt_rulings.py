"""대법원 주요판결(판례속보) 페처 — /info/ 1차 소스. LAW_OC(법제처 키) 불필요.

https://www.scourt.go.kr/supreme/news/NewsListAction2.work?gubun=4&type=5 목록에서
새 항목을 찾고, 각 항목의 상세 페이지(NewsViewAction2.work?seqnum=...)에서 사건번호·
선고일자·판시 관련 공식 텍스트를 그대로 추출해 인용한다.

요약은 LLM 으로 생성하지 않는다 — 대법원이 공개한 원문 문장을 그대로 쓰거나
(선택 시) 문장 경계에서 보존적으로 절단할 뿐, 의미를 바꾸는 재작성·요약은 하지 않는다.

실제 대법원 주요판결 상세 페이지는 "판시사항"류 명시적 소제목 대신
◇ 사건개요 ◇ 처럼 기호로 감싼 소제목이나 ☞ 로 시작하는 실무 콜아웃(참조·의의)을
쓰는 경우가 흔하다. split_sections()/extract_callouts() 가 이 기호들을 인식해
소제목·핵심 포인트로 각각 매핑하고, 어떤 구조도 인식 못하면 extractive 로 폴백한다.

목록·상세 페이지는 EUC-KR 인코딩이다. Content-Type 헤더/메타 charset 을 우선 사용하고
euc-kr → cp949 → utf-8 순으로 폴백 디코딩한다(디코딩 실패는 마지막에 errors="replace").

외부 의존: 0 (urllib/re/html stdlib only).
"""

from __future__ import annotations

import html as html_lib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402


class ScourtError(RuntimeError):
    pass


# ─────────────────────────────────────────────────────────
# HTTP + EUC-KR 디코딩
# ─────────────────────────────────────────────────────────
_CHARSET_RE = re.compile(r'charset\s*=\s*["\']?\s*([\w-]+)', re.I)


def decode_krweb(raw: bytes) -> str:
    """EUC-KR 계열 정부 사이트 응답 디코딩. meta charset 우선, 실패 시 순차 폴백."""
    head = raw[:2048].decode("latin-1", "ignore")
    m = _CHARSET_RE.search(head)
    candidates = []
    if m:
        candidates.append(m.group(1).lower())
    for enc in ("euc-kr", "cp949", "utf-8"):
        if enc not in candidates:
            candidates.append(enc)
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("euc-kr", "replace")


def _fetch_bytes(url: str, params: dict) -> bytes:
    qs = urllib.parse.urlencode(params, encoding="euc-kr")
    full = f"{url}?{qs}"
    req = urllib.request.Request(full, headers={"User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT) as r:
        return r.read()


def _get_html(url: str, params: dict) -> str:
    return decode_krweb(_fetch_bytes(url, params))


# ─────────────────────────────────────────────────────────
# 목록 파싱
# ─────────────────────────────────────────────────────────
_ROW_LINK_RE = re.compile(
    r'<a\b[^>]*href=["\']([^"\']*NewsViewAction2\.work[^"\']*)["\'][^>]*>(.*?)</a>',
    re.I | re.S,
)
_SEQNUM_RE = re.compile(r"seqnum=(\d+)", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_DATE_DOTTED_RE = re.compile(r"(20\d{2})[.\-/](\d{1,2})[.\-/](\d{1,2})")


def _clean_text(s: str) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", html_lib.unescape(s or ""))).strip()


def parse_list(page_html: str) -> list:
    """목록 HTML → [{seqnum, title, official_url, list_date}] (문서 등장 순서 = 최신 우선 가정)."""
    rows = []
    seen_seq = set()
    for m in _ROW_LINK_RE.finditer(page_html):
        href, inner = m.group(1), m.group(2)
        href_unescaped = html_lib.unescape(href)
        sm = _SEQNUM_RE.search(href_unescaped)
        if not sm:
            continue
        seqnum = sm.group(1)
        if seqnum in seen_seq:
            continue
        title = _clean_text(inner)
        if not title:
            continue
        seen_seq.add(seqnum)
        official_url = f"{config.SCOURT_VIEW_URL}?seqnum={seqnum}&gubun=4&type=5"

        next_row = page_html.find("<tr", m.end())
        row_end = next_row if 0 <= (next_row - m.end()) <= 400 else min(len(page_html), m.end() + 200)
        context = _clean_text(page_html[max(0, m.start() - 20):row_end])
        dm = _DATE_DOTTED_RE.search(context)
        list_date = f"{dm.group(1)}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}" if dm else None

        rows.append({
            "seqnum": seqnum, "title": title,
            "official_url": official_url, "list_date": list_date,
        })
    return rows


def fetch_list_page(page_index: int = 1) -> list:
    params = dict(config.SCOURT_LIST_PARAMS)
    params["pageIndex"] = str(page_index)
    return parse_list(_get_html(config.SCOURT_LIST_URL, params))


def fetch_detail_html(seqnum: str) -> str:
    params = {"seqnum": str(seqnum), "gubun": "4", "type": "5"}
    return _get_html(config.SCOURT_VIEW_URL, params)


# ─────────────────────────────────────────────────────────
# 상세 파싱: 블록 텍스트 추출 → 사건번호/선고일자/섹션 분리
# ─────────────────────────────────────────────────────────
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)
_BR_RE = re.compile(r"<br\s*/?>", re.I)
_BLOCK_CLOSE_RE = re.compile(r"</(p|div|tr|li|h[1-6]|table)\s*>", re.I)
_TAG_ANY_RE = re.compile(r"<[^>]+>")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")

_CASE_NO_RE = re.compile(r"\d{4}\s*[가-힣]{1,2}\s*\d{2,7}(?:\([^)]{1,20}\))?")
_DECIDE_DATE_RE = re.compile(r"(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})\s*\.?\s*선고")

# 헤더 매칭 우선순위 — 구체적인 것부터. 각 문자열은 공백·기호 제거 후 부분일치로 검사.
_HEADER_BUCKETS = [
    ("대법원 판단", ["대법원의판단", "대법원판단", "이사건에대한판단", "결론", "주문"]),
    ("사건 개요", ["사건개요", "사건의경위", "공소사실의요지", "사실관계", "이사건의경과", "사안의개요"]),
    ("핵심 법리", ["쟁점및판단", "쟁점", "판시사항", "판결요지", "재판요지", "이유", "판단"]),
]

# 대법원 주요판결 보도자료는 "판시사항"류 명시적 소제목 대신
#   ◇ 사건개요 ◇ / ◇ 쟁점 ◇  형태의 기호 소제목과
#   ☞ 이 판결은 ...              형태의 실무 콜아웃(참조·의의)을 쓰는 경우가 많다.
# 헤더 인식 시 이 기호들도 함께 제거해 키워드만 남긴다.
_HEADER_SYMBOL_STRIP_RE = re.compile(
    r"[\s0-9.\-)\]\[【】□■▶◆◇▣·:「」]+"
)
# 헤더 후보 최대 길이 — 기호(◇ ... ◇)가 앞뒤로 붙으면 순수 키워드보다 길어지므로 여유를 둔다.
_HEADER_MAX_LEN = 50
# ☞ 콜아웃 — 헤더 유무와 무관하게 그 자체로 핵심 포인트 후보(대법원이 직접 단 참조/의의 문구).
_CALLOUT_RE = re.compile(r"^[☞▷➡]\s*")


def _extract_block_text(raw_html: str) -> str:
    s = _COMMENT_RE.sub(" ", raw_html)
    s = _SCRIPT_STYLE_RE.sub(" ", s)
    s = _BR_RE.sub("\n", s)
    s = _BLOCK_CLOSE_RE.sub("\n", s)
    s = _TAG_ANY_RE.sub("", s)
    s = html_lib.unescape(s)
    s = _MULTI_SPACE_RE.sub(" ", s)
    lines = [ln.strip() for ln in s.split("\n")]
    lines = [ln for ln in lines if ln]
    return "\n".join(lines)


def _match_bucket(header_line: str):
    h = _HEADER_SYMBOL_STRIP_RE.sub("", header_line)
    if not h:
        return None
    for bucket, keywords in _HEADER_BUCKETS:
        for kw in keywords:
            if kw in h:
                return bucket
    return None


def is_callout_line(line: str) -> bool:
    """☞(대법원 실무 콜아웃) 로 시작하는 줄인지 — 명시적 소제목 없이도 핵심 문장으로 채택."""
    return line.strip().startswith(("☞", "▷", "➡"))


def extract_callouts(lines: list) -> list:
    """☞ 콜아웃 줄들 → 기호 제거한 문장 리스트. 순서 보존, 중복은 상위(build_key_points)에서 제거."""
    out = []
    for ln in lines:
        s = ln.strip()
        if not is_callout_line(s):
            continue
        text = _CALLOUT_RE.sub("", s).strip()
        if len(text) >= 8:
            out.append(_truncate_conservative(text))
    return out


def split_sections(lines: list):
    """블록 텍스트 라인 → {사건 개요, 핵심 법리, 대법원 판단} 섹션 딕셔너리.
    헤더로 인식되는 라인이 하나도 없으면 None(구조 없음 → 상위에서 extractive 처리).

    ☞ 콜아웃 줄은 소제목이 아니라 참조 문구이므로 섹션 분류에서 제외하고
    본문에도 섞지 않는다(handled separately by extract_callouts).
    """
    sections = {"사건 개요": [], "핵심 법리": [], "대법원 판단": []}
    current = None
    matched_any = False
    for ln in lines:
        if is_callout_line(ln):
            continue
        if len(ln) <= _HEADER_MAX_LEN:
            bucket = _match_bucket(ln)
            if bucket:
                current = bucket
                matched_any = True
                continue
        if current:
            sections[current].append(ln)
    if not matched_any:
        return None
    return {k: "\n".join(v).strip() for k, v in sections.items()}


_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[가-힣A-Za-z0-9\"「『(])")


def _split_sentences(text: str) -> list:
    text = (text or "").strip()
    if not text:
        return []
    return [s.strip() for s in _SENT_SPLIT_RE.split(text) if s.strip()]


def _truncate_conservative(s: str, limit: int = 200) -> str:
    """의미를 바꾸지 않는 보존적 절단 — 단어 경계에서만 자르고 말줄임표만 붙인다."""
    s = (s or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(".,;:·") + "…"


def build_key_points(sections, fallback_text: str, callouts: list | None = None) -> list:
    """3~5개 핵심 포인트 — 공식 섹션 문장을 그대로(또는 보존적 절단만) 선별.

    ☞ 콜아웃(대법원이 직접 단 참조/의의 문구)이 있으면 최우선으로 채택한다 —
    소제목 없이도 그 자체가 사람이 고른 핵심 포인트이기 때문이다.
    """
    out = []
    seen = set()
    for t in (callouts or []):
        key = t[:30]
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
        if len(out) >= 5:
            return out

    pool = []
    if sections:
        for bucket in ("핵심 법리", "대법원 판단", "사건 개요"):
            pool.extend(_split_sentences(sections.get(bucket, "")))
    else:
        pool.extend(_split_sentences(fallback_text))
    for sent in pool:
        if len(sent) < 8:
            continue
        t = _truncate_conservative(sent)
        key = t[:30]
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
        if len(out) >= 5:
            break
    return out


def _slugify(seqnum: str, case_no: str, title: str) -> str:
    base = case_no or title
    base = re.sub(r"[^a-zA-Z0-9가-힣]+", "-", base).strip("-")
    base = base[:40].strip("-") or "ruling"
    return f"scourt-{base}-{seqnum}"


def normalize(list_row: dict, detail_html: str) -> dict:
    """목록 1건 + 상세 HTML → gov_contents row dict (source=scourt, source_type=prec)."""
    seqnum = list_row["seqnum"]
    title = list_row["title"]

    lines = _extract_block_text(detail_html).split("\n")
    full_text = "\n".join(lines)

    case_no_m = _CASE_NO_RE.search(full_text)
    case_no = case_no_m.group(0).strip() if case_no_m else None

    date_m = _DECIDE_DATE_RE.search(full_text)
    decided_date = None
    if date_m:
        y, mo, d = date_m.groups()
        decided_date = f"{y}-{int(mo):02d}-{int(d):02d}"
    published_date = decided_date or list_row.get("list_date")

    sections = split_sections(lines)
    if sections:
        md_parts = []
        for bucket in ("사건 개요", "핵심 법리", "대법원 판단"):
            body = sections.get(bucket, "").strip()
            if body:
                md_parts.append(f"## {bucket}\n\n{body}")
        body_md = "\n\n".join(md_parts)
        summary_source = sections.get("핵심 법리") or sections.get("대법원 판단") or sections.get("사건 개요") or ""
    else:
        extractive = "\n".join(lines[:12])[:1200]
        body_md = f"## 핵심 법리\n\n{extractive}" if extractive else ""
        summary_source = extractive

    summary = _truncate_conservative(summary_source or title, 280)
    callouts = extract_callouts(lines)
    key_points = build_key_points(sections, full_text, callouts=callouts)

    disp_title = title
    if case_no and case_no not in title:
        disp_title = f"{title} ({case_no})"

    return {
        "slug": _slugify(seqnum, case_no, title),
        "title": disp_title[:180],
        "source": "scourt",
        "source_type": "prec",
        "category": None,
        "summary": summary,
        "body_md": body_md,
        "key_points": json.dumps(key_points, ensure_ascii=False) if key_points else None,
        "keywords": ", ".join(x for x in [case_no, "대법원", "주요판결", title[:30]] if x),
        "official_url": list_row["official_url"],
        "external_id": seqnum,
        "published_date": published_date,
    }


# ─────────────────────────────────────────────────────────
# 고수준: 새 항목 N건 (기존 external_id 는 호출측에서 existing_ids 로 넘김)
# ─────────────────────────────────────────────────────────
def latest(limit: int = 10, existing_ids=None, max_pages: int = 5) -> list:
    """미수집 seqnum 최대 limit 건 → gov_contents row 리스트. 최신순 목록을 그대로 신뢰한다.

    상세 페이지 개별 실패는 skip(로그)하고 계속 진행 — 부분 실패가 전체 실행을 막지 않는다.
    1페이지째부터 목록 자체를 못 읽으면 ScourtError 를 던진다(완전 실패는 상위에서 처리).
    """
    existing_ids = existing_ids or set()
    out = []
    seen_this_run = set()
    for page in range(1, max_pages + 1):
        if len(out) >= limit:
            break
        try:
            rows = fetch_list_page(page)
        except (urllib.error.URLError, OSError) as e:
            if page == 1 and not out:
                raise ScourtError(f"목록 조회 실패(page={page}): {e}") from e
            print(f"[scourt_rulings] 목록 조회 실패 page={page}: {e}", file=sys.stderr)
            break
        if not rows:
            break
        for row in rows:
            if len(out) >= limit:
                break
            seq = row["seqnum"]
            if seq in existing_ids or seq in seen_this_run:
                continue
            seen_this_run.add(seq)
            try:
                time.sleep(config.REQUEST_DELAY_SEC)
                detail_html = fetch_detail_html(seq)
                norm = normalize(row, detail_html)
            except Exception as e:
                print(f"[scourt_rulings] 상세 조회/파싱 실패 seqnum={seq}: {e}", file=sys.stderr)
                continue
            if not (norm.get("summary") or norm.get("body_md")):
                continue
            out.append(norm)
    return out


if __name__ == "__main__":
    # 스모크 테스트: python3 fetchers/scourt_rulings.py [limit]
    config.load_env()
    lim = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    try:
        rows = latest(limit=lim)
        print(f"scourt 주요판결 → {len(rows)}건")
        for r in rows:
            print(f"  - {r['title']}  [{r['external_id']}]  {r['published_date']}")
            print(f"    {r['official_url']}")
    except ScourtError as e:
        print(f"⚠️ {e}")
