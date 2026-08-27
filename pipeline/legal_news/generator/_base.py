"""Generator base — 4종 큐레이션 포맷 공통 베이스.

Design Ref: §3.5 Generators (공통 패턴)
Plan FR: FR-5, FR-6, FR-7, FR-8 / NFR-7
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import httpx

from pipeline.legal_news.config import (
    CLAUDE_MODEL_SONNET,
    DB_PATH,
    is_cost_breached,
)
from pipeline.legal_news.db.migrate import get_conn

log = logging.getLogger("legal_news.generator.base")


# ──────────────────────────────────────────────
# 데이터 모델
# ──────────────────────────────────────────────


@dataclass
class SourcePost:
    id: int
    lawyer_slug: str
    lawyer_display: str
    blog_url: str
    title: str
    content_text: str
    primary_category: str
    summary_50char: str
    keywords: list[str] = field(default_factory=list)


@dataclass
class CuratedDraft:
    cluster_id: int
    format: str
    title: str
    meta_description: str
    content_md: str
    content_html: str
    jsonld: dict[str, Any]
    char_count: int
    source_post_ids: list[int]
    generation_cost_krw: float = 0.0
    raw_model_output: str = ""

    def as_dict(self) -> dict:
        return {
            "cluster_id": self.cluster_id,
            "format": self.format,
            "title": self.title,
            "meta_description": self.meta_description,
            "char_count": self.char_count,
            "source_post_ids": self.source_post_ids,
        }


# ──────────────────────────────────────────────
# Claude API 호출 (공유)
# ──────────────────────────────────────────────


def call_claude(prompt: str, *, max_tokens: int = 3000, model: str | None = None) -> tuple[str, dict]:
    """Anthropic Messages API 호출. (text, usage_dict) 반환."""
    if is_cost_breached():
        raise RuntimeError("API cost breached — generation blocked")
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY missing")
    body = {
        "model": model or CLAUDE_MODEL_SONNET,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    with httpx.Client(timeout=120.0) as c:
        r = c.post("https://api.anthropic.com/v1/messages", headers=headers, json=body)
        r.raise_for_status()
        data = r.json()
    text = "\n".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    usage = data.get("usage", {})
    return text.strip(), usage


def estimate_cost_krw(usage: dict) -> float:
    """Claude Sonnet 4.6 가격 (대략).

    input: $3/1M tokens, output: $15/1M tokens. 1 USD = 1370 KRW (러프).
    """
    in_t = usage.get("input_tokens", 0)
    out_t = usage.get("output_tokens", 0)
    usd = in_t / 1_000_000 * 3.0 + out_t / 1_000_000 * 15.0
    return round(usd * 1370.0, 2)


# ──────────────────────────────────────────────
# 클러스터 → 소스 로딩
# ──────────────────────────────────────────────


def load_cluster_sources(cluster_id: int) -> tuple[dict, list[SourcePost]]:
    conn = get_conn(DB_PATH)
    try:
        cluster = conn.execute(
            "SELECT * FROM clusters WHERE id = ?", (cluster_id,)
        ).fetchone()
        if cluster is None:
            raise ValueError(f"cluster {cluster_id} not found")
        ids = json.loads(cluster["member_post_ids"])
        placeholders = ",".join("?" * len(ids))
        rows = conn.execute(
            f"""
            SELECT sp.*, l.display_name AS lawyer_display
              FROM source_posts sp
              JOIN lawyers l ON l.slug = sp.lawyer_slug
             WHERE sp.id IN ({placeholders})
             ORDER BY sp.published_at DESC, sp.id DESC
            """,
            ids,
        ).fetchall()
        posts = [
            SourcePost(
                id=r["id"],
                lawyer_slug=r["lawyer_slug"],
                lawyer_display=r["lawyer_display"],
                blog_url=r["blog_url"],
                title=r["title"],
                content_text=r["content_text"],
                primary_category=r["primary_category"] or "etc",
                summary_50char=r["summary_50char"] or r["title"][:50],
                keywords=json.loads(r["keywords"] or "[]"),
            )
            for r in rows
        ]
        return dict(cluster), posts
    finally:
        conn.close()


# ──────────────────────────────────────────────
# Generator Base Class
# ──────────────────────────────────────────────


class BaseGenerator(ABC):
    format: str                        # 'news' / 'compare' / 'faq' / 'weekly'
    target_chars: tuple[int, int]      # (min, max)

    @abstractmethod
    def build_prompt(self, posts: list[SourcePost], cluster: dict) -> str:
        ...

    @abstractmethod
    def parse_output(self, raw: str) -> dict:
        """raw model output → {title, meta_description, content_md} 등."""
        ...

    def build_jsonld(self, posts: list[SourcePost], parsed: dict) -> dict:
        """기본 Article JSON-LD. format별로 override."""
        return {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": parsed["title"],
            "description": parsed["meta_description"],
            "datePublished": time.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
            "author": [
                {"@type": "Person", "name": p.lawyer_display}
                for p in posts
            ],
            "publisher": {
                "@type": "Organization",
                "name": "법률 인사이트",
                "url": "https://webapp-1ae.pages.dev",
            },
            "citation": [
                {"@type": "CreativeWork", "url": p.blog_url, "name": p.title}
                for p in posts
            ],
        }

    def render_html(self, parsed: dict, posts: list[SourcePost], jsonld: dict) -> str:
        """마크다운 → HTML.

        순서: 본문 → 원본 출처 → 면책 → JSON-LD (맨 끝).
        JSON-LD를 끝으로 옮긴 이유: ahaDB 등 발행 플랫폼이 본문 앞부분을
        meta description으로 자동 추출하기 때문 — 앞에 JSON-LD가 있으면
        description이 "<script type=..." 으로 시작하는 SEO 사고가 남.
        """
        md = parsed["content_md"]
        html_body = _md_to_html(md)

        # 원본 출처 섹션 (광고규정 — 출처 명시 의무)
        sources_html = "\n<h3>원본 출처</h3>\n<ul>\n"
        for p in posts:
            sources_html += (
                f'  <li><a href="{p.blog_url}" rel="noopener" target="_blank">'
                f"{p.lawyer_display} — {p.title}</a></li>\n"
            )
        sources_html += "</ul>\n"

        # 면책 문구
        disclaimer = (
            '\n<p class="disclaimer" '
            'style="margin-top:24px;padding:12px;background:#F7F6F2;font-size:14px;color:#555;">'
            "본 글은 법률 자문이 아닙니다. 구체 사안에 대한 판단은 변호사 상담을 권합니다."
            "</p>\n"
        )

        # JSON-LD는 맨 끝 (description 오염 방지)
        jsonld_script = (
            '\n<script type="application/ld+json">'
            + json.dumps(jsonld, ensure_ascii=False)
            + "</script>\n"
        )

        return f"{html_body}\n{sources_html}{disclaimer}{jsonld_script}"

    # ──────────────────────────────────────────────
    # Pipeline 진입점 (retry 포함)
    # ──────────────────────────────────────────────

    def generate(self, cluster_id: int, *, max_retries: int = 2) -> CuratedDraft:
        """Retry 로직 포함:
           - 글자수가 target_chars[1]을 30% 초과 → retry
           - 광고규정 R1/R2/R4/R5 위반 → retry (위반 단어를 회피 지침으로 추가)
        """
        from pipeline.legal_news.ad_check.legal_rules import check as ad_check
        cluster, posts = load_cluster_sources(cluster_id)
        if not posts:
            raise ValueError(f"cluster {cluster_id}: no source posts loaded")

        prompt_base = self.build_prompt(posts, cluster)
        avoid_terms: list[str] = []
        total_cost = 0.0
        last_draft: CuratedDraft | None = None

        for attempt in range(1, max_retries + 2):
            prompt = prompt_base
            if avoid_terms:
                prompt += (
                    "\n\n# 추가 회피 지침 (이전 시도 위반)\n"
                    + "본문에 절대 사용 금지 단어 (대체어 사용):\n"
                    + "\n".join(f"- {t}" for t in avoid_terms)
                )
            max_chars = int(self.target_chars[1] * 1.1)  # 살짝 여유
            if attempt > 1:
                prompt += (
                    f"\n\n# 분량 엄수\n"
                    f"본문 마크다운은 정확히 {self.target_chars[0]}~{self.target_chars[1]}자 사이.\n"
                    f"이전 시도는 글자수 초과. 더 짧게."
                )
            raw, usage = call_claude(prompt, max_tokens=4000)
            parsed = self.parse_output(raw)
            jsonld = self.build_jsonld(posts, parsed)
            html = self.render_html(parsed, posts, jsonld)
            char_count = len(parsed["content_md"])
            cost = estimate_cost_krw(usage)
            total_cost += cost
            draft = CuratedDraft(
                cluster_id=cluster_id,
                format=self.format,
                title=parsed["title"],
                meta_description=parsed["meta_description"],
                content_md=parsed["content_md"],
                content_html=html,
                jsonld=jsonld,
                char_count=char_count,
                source_post_ids=[p.id for p in posts],
                generation_cost_krw=total_cost,
                raw_model_output=raw,
            )
            # 검수
            ad = ad_check(parsed["content_md"], has_source_section=True)
            char_ok = char_count <= max_chars
            log.info("attempt %d/%d: chars=%d (ok=%s) ad_passed=%s",
                     attempt, max_retries + 1, char_count, char_ok, ad.passed)
            last_draft = draft
            if ad.passed and char_ok:
                return draft
            # 다음 시도 준비 — 위반 단어 누적
            for v in ad.blocking_violations:
                term = v.get("match", "").strip()
                if term and term not in avoid_terms:
                    avoid_terms.append(term)
        # 모두 실패 → 마지막 draft 반환 (publish는 fail로 표시됨)
        log.warning("generate exhausted retries — returning last draft (publish will be blocked)")
        return last_draft


# ──────────────────────────────────────────────
# DB save (공통)
# ──────────────────────────────────────────────


def save_draft(draft: CuratedDraft) -> int:
    conn = get_conn(DB_PATH)
    try:
        cur = conn.execute(
            """
            INSERT INTO curated_posts
              (cluster_id, format, title, meta_description, content_md, content_html,
               jsonld, char_count, generation_cost_krw, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft')
            """,
            (
                draft.cluster_id,
                draft.format,
                draft.title,
                draft.meta_description,
                draft.content_md,
                draft.content_html,
                json.dumps(draft.jsonld, ensure_ascii=False),
                draft.char_count,
                draft.generation_cost_krw,
            ),
        )
        post_id = cur.lastrowid
        # 클러스터 → 사용 표시
        conn.execute(
            "UPDATE clusters SET used_in_curated = ? WHERE id = ?",
            (post_id, draft.cluster_id),
        )
        return int(post_id)
    finally:
        conn.close()


# ──────────────────────────────────────────────
# Tiny Markdown → HTML (외부 의존 0)
# ──────────────────────────────────────────────


def _md_to_html(md: str) -> str:
    lines = md.split("\n")
    out: list[str] = []
    in_list = False
    in_table = False
    table_buf: list[str] = []

    def _close_list():
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    def _close_table():
        nonlocal in_table, table_buf
        if in_table:
            out.append(_render_table(table_buf))
            table_buf = []
            in_table = False

    for line in lines:
        s = line.rstrip()
        if not s.strip():
            _close_list(); _close_table()
            out.append("")
            continue

        # 표 (| col | col |)
        if s.lstrip().startswith("|") and s.rstrip().endswith("|"):
            _close_list()
            in_table = True
            table_buf.append(s.strip())
            continue
        if in_table:
            _close_table()

        # 헤더
        m = re.match(r"^(#{1,6})\s+(.+)$", s.lstrip())
        if m:
            _close_list()
            level = len(m.group(1))
            content = _inline(m.group(2).strip())
            out.append(f"<h{level}>{content}</h{level}>")
            continue

        # 리스트
        if re.match(r"^\s*[-*]\s+", s):
            if not in_list:
                out.append("<ul>")
                in_list = True
            content = _inline(re.sub(r"^\s*[-*]\s+", "", s))
            out.append(f"  <li>{content}</li>")
            continue
        _close_list()

        # 인용
        if s.lstrip().startswith(">"):
            out.append(f"<blockquote>{_inline(s.lstrip().lstrip('>').strip())}</blockquote>")
            continue

        # 단락
        out.append(f"<p>{_inline(s)}</p>")

    _close_list(); _close_table()
    return "\n".join(out)


def _inline(text: str) -> str:
    """**bold** + [link](url) 인라인 변환."""
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(
        r"\[([^\]]+)\]\(([^)]+)\)",
        r'<a href="\2" rel="noopener" target="_blank">\1</a>',
        text,
    )
    return text


def _render_table(rows: list[str]) -> str:
    if not rows:
        return ""
    cells = [
        [c.strip() for c in r.strip("|").split("|")]
        for r in rows
    ]
    # 두번째 행이 구분선이면 제거
    if len(cells) >= 2 and all(re.fullmatch(r"-+", c) for c in cells[1] if c):
        header = cells[0]
        body = cells[2:]
    else:
        header = cells[0]
        body = cells[1:]
    html = '<table style="border-collapse:collapse;width:100%;margin:16px 0;">\n'
    html += "<thead><tr>"
    for c in header:
        html += f'<th style="border:1px solid #ddd;padding:8px;background:#F7F6F2;">{_inline(c)}</th>'
    html += "</tr></thead>\n<tbody>\n"
    for row in body:
        html += "<tr>"
        for c in row:
            html += f'<td style="border:1px solid #ddd;padding:8px;">{_inline(c)}</td>'
        html += "</tr>\n"
    html += "</tbody></table>"
    return html
