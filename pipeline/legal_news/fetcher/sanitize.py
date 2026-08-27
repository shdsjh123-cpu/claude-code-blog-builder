"""Sanitizer — 네이버 블로그 HTML → 정제 평문.

Design Ref: §3.2 — 모든 HTML 태그·트래킹 픽셀·인라인 광고 박스 제거.
"원본 정제 복사" 버튼이 이 함수 출력을 그대로 클립보드에 넣는다.
"""

from __future__ import annotations

import re
from bs4 import BeautifulSoup, NavigableString, Tag

# 광고규정 위반 키워드 (블로그-검수-법률 에이전트와 통일)
_BANNED_PHRASES = [
    r"\b(반드시|100%|확실(히|함)?|보장|최고|1\s*위|독보적)\b",
    r"(승소|성공)\s*률\s*\d+\s*%",
    r"(상담|문의)\s*\d{2,3}[-.\s]\d{3,4}[-.\s]\d{4}",  # 전화번호
]

# 제거 대상 태그·class
_REMOVE_TAGS = ["script", "style", "iframe", "noscript", "form", "button", "video", "audio"]
_REMOVE_CLASS_KEYWORDS = ["ad", "banner", "share", "social", "comment", "counter",
                          "se-tracking", "se_count", "se-share", "se-social"]


def _looks_like_tracking_img(tag: Tag) -> bool:
    """1x1 픽셀·.naver.com 카운터 등 트래킹 이미지 식별."""
    src = (tag.get("src") or "").lower()
    if not src:
        return False
    if any(k in src for k in ["log", "count", "stat", "track", "pixel", "tracker"]):
        return True
    w = tag.get("width") or ""
    h = tag.get("height") or ""
    if str(w) in {"1", "0"} and str(h) in {"1", "0"}:
        return True
    return False


def _should_remove_by_class(tag: Tag) -> bool:
    cls = tag.get("class") or []
    cls_text = " ".join(cls).lower() if isinstance(cls, list) else str(cls).lower()
    return any(k in cls_text for k in _REMOVE_CLASS_KEYWORDS)


def sanitize(raw_html: str) -> str:
    """평문 반환. 단락 구조·리스트·인용은 보존, 광고 박스·트래킹은 제거."""
    if not raw_html or not raw_html.strip():
        return ""
    soup = BeautifulSoup(raw_html, "lxml")

    # 1) 통째 제거 태그
    for sel in _REMOVE_TAGS:
        for t in soup.find_all(sel):
            t.decompose()

    # 2) 트래킹 이미지 + 광고 박스 제거
    for img in soup.find_all("img"):
        if _looks_like_tracking_img(img):
            img.decompose()
    for tag in soup.find_all(True):
        if _should_remove_by_class(tag):
            tag.decompose()

    # 3) 표 → markdown
    for table in soup.find_all("table"):
        rows = []
        for tr in table.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            rows.append(" | ".join(cells))
        table.replace_with(NavigableString("\n".join(rows)))

    # 4) 리스트·인용 마커
    for li in soup.find_all("li"):
        li.insert(0, NavigableString("- "))
    for bq in soup.find_all("blockquote"):
        text = bq.get_text("\n", strip=True)
        bq.replace_with(NavigableString("\n".join(f"> {ln}" for ln in text.split("\n"))))

    # 5) 평문 추출
    text = soup.get_text(separator="\n", strip=False)

    # 6) 공백 정리
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = text.strip()
    return text


def sanitize_for_copy(raw_html: str) -> str:
    """뷰어 '원본 정제 복사' 전용 — 광고규정 위반 표현을 [···]로 마스킹.

    Plan FR-16, FR-2.
    """
    text = sanitize(raw_html)
    for pattern in _BANNED_PHRASES:
        text = re.sub(pattern, lambda m: "[···]", text)
    return text


def count_html_chars(text: str) -> int:
    """남아있는 HTML 흔적 카운트 (검증용 — FR-2)."""
    return text.count("<") + text.count(">")
