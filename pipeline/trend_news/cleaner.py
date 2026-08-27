"""M3 출처 흔적·AI 흔적·외부 URL 정제 — Pure function.

Design Ref: §3 CleanedArticle, §6.1 M3, §11.1.
Plan SC: FR-09 (출처 흔적 정제), style-guide.md §v1.1 §9 (정제 정책).

규칙:
1. URL `https?://...` 라인 또는 inline 모두 제거
2. "출처:", "Source:", "참고:", "References:" 라인 제거
3. AI 자기지시: "AI가", "Claude가", "이 글은 AI가", "위 내용은", "본 글은", "필자는" 라인/문장 제거
4. footer: 작성일자 라인 (`2026-05-09 작성`, `Written: 2026-05-09` 등) 제거
5. 마크다운 frontmatter (---로 감싼 메타) 본문 시작 부분에서 분리 후 반환

순수 함수 — 외부 I/O 0. 입력 텍스트 → 출력 (cleaned_body, frontmatter_dict).
"""

from __future__ import annotations

import logging
import re
from typing import Any

try:
    import yaml  # type: ignore
    _HAS_YAML = True
except ImportError:
    _HAS_YAML = False

log = logging.getLogger("trend_news.cleaner")

# ──────────────────────────────────────────────
# 정규식 패턴
# ──────────────────────────────────────────────

_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)

# 출처 표기 (라인 시작 또는 inline 모두 잡음 — `^\s*` 또는 단어 경계)
# 매칭 후 줄 끝까지 또는 다음 문장 종료까지 제거.
_SOURCE_LINE_PATTERNS = [
    # 라인 시작 출처: → 라인 전체 제거
    re.compile(r"^\s*출처\s*[:：]\s*[^\n]*$", re.MULTILINE),
    re.compile(r"^\s*Source\s*[:：]\s*[^\n]*$", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^\s*참고\s*[:：]\s*[^\n]*$", re.MULTILINE),
    re.compile(r"^\s*References?\s*[:：]\s*[^\n]*$", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^\s*인용\s*[:：]\s*[^\n]*$", re.MULTILINE),
    # inline 출처 (다른 텍스트 뒤에 등장) — `출처: ...` 부분만 줄 끝까지 제거
    re.compile(r"(?<!\S)출처\s*[:：]\s*[^\n]*", re.IGNORECASE),
    re.compile(r"(?<!\S)Source\s*[:：]\s*[^\n]*", re.IGNORECASE),
    re.compile(r"(?<!\S)참고\s*[:：]\s*[^\n]*", re.IGNORECASE),
]

# AI 자기지시 (라인 단위 제거)
_AI_SELFREFERENCE_PATTERNS = [
    re.compile(r"^.*\b(AI가|Claude가|GPT가|ChatGPT가|챗GPT가)\s+(분석|작성|정리|생성)\S*.*$", re.MULTILINE),
    re.compile(r"^.*(이 글은|본 글은|위 내용은|이 본문은)\s+(AI|인공지능|Claude|GPT)\S*.*$", re.MULTILINE),
    re.compile(r"^.*(필자는|작성자는)\s+(AI|인공지능|Claude|이 글)\S*.*$", re.MULTILINE),
    re.compile(r"^.*(\*\*Disclaimer\*\*|Note:\s*This\s+article\s+(is|was)\s+(written|generated)\s+by\s+AI).*$", re.MULTILINE | re.IGNORECASE),
]

# Footer (작성일자, 작성자)
_FOOTER_PATTERNS = [
    re.compile(r"^\s*\d{4}[-./]\d{1,2}[-./]\d{1,2}\s*(작성|기록|발행)\s*$", re.MULTILINE),
    re.compile(r"^\s*Written\s*[:：]?\s*\d{4}.*$", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^\s*Author\s*[:：]\s*.*$", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^\s*작성자\s*[:：]\s*.*$", re.MULTILINE),
]

# Frontmatter (--- ... ---)
_FRONTMATTER_PATTERN = re.compile(
    r"^---\s*\n(.*?)\n---\s*\n",
    re.DOTALL,
)


# ──────────────────────────────────────────────
# Pure functions
# ──────────────────────────────────────────────

def _simple_yaml_parse(raw: str) -> dict[str, Any]:
    """yaml 패키지 없을 때 사용하는 단순 파서. 1단계 깊이만 지원 (`key: value`).

    중첩 dict (예: image_prompts.thumbnail) 는 nested_key 를 string 으로 보존.
    완전한 YAML 호환 X. M3 frontmatter 분리에만 사용.
    """
    out: dict[str, Any] = {}
    current_dict: dict[str, str] | None = None

    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        # 들여쓰기 있는 라인 = 중첩
        is_indented = line.startswith(("  ", "\t"))
        stripped = line.strip()
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        key = key.strip()
        value = value.strip().strip('"').strip("'")

        if is_indented and current_dict is not None:
            current_dict[key] = value
        else:
            if value:
                out[key] = value
                current_dict = None
            else:
                # 값 없는 key — 다음에 중첩 dict
                current_dict = {}
                out[key] = current_dict
    return out


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """본문 시작에 있는 `---` frontmatter 를 dict 로 분리. 없으면 ({}, text).

    yaml 패키지 있으면 yaml.safe_load, 없으면 단순 파서.

    Returns:
        (frontmatter_dict, body_without_frontmatter)
    """
    m = _FRONTMATTER_PATTERN.match(text)
    if not m:
        return {}, text
    raw = m.group(1)
    if _HAS_YAML:
        try:
            meta = yaml.safe_load(raw) or {}
        except yaml.YAMLError as e:
            log.warning("frontmatter YAML parse failed: %s", e)
            return {}, text
        if not isinstance(meta, dict):
            return {}, text
    else:
        meta = _simple_yaml_parse(raw)
    body = text[m.end():]
    return meta, body


def strip_urls(text: str) -> str:
    """모든 `https?://` URL 제거 (inline 포함)."""
    return _URL_PATTERN.sub("", text)


def strip_source_lines(text: str) -> str:
    """출처/Source/참고/References/인용 라인 제거."""
    out = text
    for p in _SOURCE_LINE_PATTERNS:
        out = p.sub("", out)
    return out


def strip_ai_selfreference(text: str) -> str:
    """LLM 자기지시 라인 제거."""
    out = text
    for p in _AI_SELFREFERENCE_PATTERNS:
        out = p.sub("", out)
    return out


def strip_footer(text: str) -> str:
    """작성일자·작성자 footer 제거."""
    out = text
    for p in _FOOTER_PATTERNS:
        out = p.sub("", out)
    return out


def collapse_whitespace(text: str) -> str:
    """3줄 이상 빈 줄을 2줄로 축소. 양 끝 공백 제거."""
    # 3+ 연속 빈 줄 → 2개
    out = re.sub(r"\n{3,}", "\n\n", text)
    return out.strip()


def clean_traces(text: str) -> str:
    """모든 정제 단계를 순서대로 적용. Pure function — 입출력 외 부작용 없음.

    Order:
        1. frontmatter 분리 (분리한 frontmatter 는 본문에서 제거)
        2. URL 제거 (가장 먼저 — 그 다음 출처 라인 패턴이 잡지 못하는 경우 방어)
        3. 출처 라인 제거
        4. AI 자기지시 제거
        5. footer 제거
        6. 공백 축소

    Note: frontmatter 가 image_prompts 등 메타데이터를 담고 있다면 caller 가 split_frontmatter() 를 별도 호출.
    """
    _, body = split_frontmatter(text)
    body = strip_urls(body)
    body = strip_source_lines(body)
    body = strip_ai_selfreference(body)
    body = strip_footer(body)
    body = collapse_whitespace(body)
    return body
