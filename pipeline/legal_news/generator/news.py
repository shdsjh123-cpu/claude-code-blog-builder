"""뉴스형 디제스트 Generator (M3).

Design Ref: §3.5 M3.
Plan FR-5.

특징:
- 1300~1800자, 도입부 4줄, 사례별 H2, 시사점, 원본 링크
- JSON-LD: NewsArticle
- 메인 키워드 5~12회

CLI:
  python -m pipeline.legal_news.generator.news --cluster-id 1
"""

from __future__ import annotations

import argparse
import json
import logging
import re  # used by _parse_frontmatter

from pipeline.legal_news.generator._base import (
    BaseGenerator,
    SourcePost,
    save_draft,
)

log = logging.getLogger("legal_news.generator.news")


PROMPT_TEMPLATE = """당신은 한국 법률 뉴스 편집자입니다. 변호사 {n_lawyers}인의 블로그 글을 출처로 활용해 \
독자가 빠르게 흐름을 파악할 수 있는 뉴스 디제스트 1편을 작성하세요.

# 작성 규칙

1. 분량: 1,300~1,800자 (한국어 기준, 공백 포함)
2. 구조:
   - **도입부 4줄**: (1) 헤드라인 → (2) 사례 1 한줄 요약 → (3) 사례 2 한줄 요약 → (4) 독자에게 시사점
   - **사례별 섹션**: H2(`##`) + 사실관계 요약 + 변호사 견해 + "원본 보기" 링크 마커
   - **마무리 시사점**: H2(`## 시사점`)
3. 메인 카테고리는 "{primary_category}"
4. 메인 키워드는 5~12회 자연 삽입: {main_keywords}
5. 출처 표기: 각 사례 H2 직후 `> {{lawyer}} 변호사 — [원본 보기]({{blog_url}})` 인용 블록 1줄
6. 표 1개 이상 권장 (사건 비교표 등)
7. 광고규정 금지 표현 사용 금지:
   - 단정적 표현 ("반드시", "100%", "최고", "1위", "확실", "보장" 등)
   - 승소율 숫자 표시
   - 다른 변호사 비교
   - 실명 + 사건번호
8. 면책 문구 자동 부착되므로 본문에 별도 면책 쓰지 마세요.

# 출력 형식 (정확히 이 구조를 지킬 것)

다음 6줄 메타블록을 먼저 출력하고, `---BODY---` 구분선 뒤에 마크다운 본문만 출력하세요.

TITLE: 글 제목 (50~70자, 메인 키워드 1개 포함)
META: 메타 설명 (120~160자, 핵심 시사점)
MAIN_KEYWORD: 메인 키워드 1개
SECONDARY: 보조키워드1, 보조키워드2, 보조키워드3
---BODY---
(여기에 마크다운 본문 전체. 자유롭게 인용·표·따옴표 사용 가능.)

# 원본 소스 ({n_lawyers}개)

{sources_block}
"""


def _build_sources_block(posts: list[SourcePost]) -> str:
    blocks = []
    for i, p in enumerate(posts, 1):
        kw = ", ".join(p.keywords[:5]) if p.keywords else "—"
        blocks.append(
            f"## 소스 {i} — {p.lawyer_display}\n"
            f"제목: {p.title}\n"
            f"카테고리: {p.primary_category}\n"
            f"키워드: {kw}\n"
            f"블로그 URL: {p.blog_url}\n"
            f"본문 (앞 2200자):\n{p.content_text[:2200]}\n"
        )
    return "\n\n".join(blocks)


_META_KEYS = {"TITLE": "title", "META": "meta_description",
              "MAIN_KEYWORD": "main_keyword", "SECONDARY": "secondary_keywords"}


def _parse_frontmatter(raw: str) -> dict:
    """TITLE: / META: / MAIN_KEYWORD: / SECONDARY: + ---BODY--- + 본문 파싱."""
    raw = raw.strip()
    # 코드블록이 둘러싸여 있으면 벗기기
    m = re.match(r"^```[a-zA-Z]*\n(.*)\n```$", raw, re.S)
    if m:
        raw = m.group(1).strip()
    # ---BODY--- 분리
    parts = re.split(r"\n-{3,}\s*BODY\s*-{3,}\s*\n", raw, maxsplit=1)
    if len(parts) != 2:
        raise ValueError(f"missing ---BODY--- separator: head={raw[:200]!r}")
    head, body = parts[0].strip(), parts[1].strip()

    out: dict = {"content_md": body, "secondary_keywords": []}
    for line in head.splitlines():
        m = re.match(r"^([A-Z_]+):\s*(.+)$", line.strip())
        if not m:
            continue
        key = _META_KEYS.get(m.group(1))
        if not key:
            continue
        val = m.group(2).strip()
        if key == "secondary_keywords":
            out[key] = [s.strip() for s in re.split(r"[,،;]+", val) if s.strip()]
        else:
            out[key] = val
    return out


class NewsDigestGenerator(BaseGenerator):
    format = "news"
    target_chars = (1300, 1800)

    def build_prompt(self, posts: list[SourcePost], cluster: dict) -> str:
        # 메인 키워드 자동 결정 — 가장 빈도 높은 키워드 + 카테고리
        all_kw = []
        for p in posts:
            all_kw.extend(p.keywords)
        from collections import Counter
        top_kws = [k for k, _ in Counter(all_kw).most_common(5)]
        primary_category = posts[0].primary_category

        return PROMPT_TEMPLATE.format(
            n_lawyers=len({p.lawyer_slug for p in posts}),
            primary_category=primary_category,
            main_keywords=", ".join(top_kws),
            sources_block=_build_sources_block(posts),
        )

    def parse_output(self, raw: str) -> dict:
        try:
            parsed = _parse_frontmatter(raw)
        except ValueError as e:
            log.error("frontmatter parse fail: %s | raw start=%s", e, raw[:400])
            raise
        if not parsed.get("title") or not parsed.get("content_md"):
            raise ValueError(f"missing required fields: {list(parsed.keys())}")
        # meta_description default
        parsed.setdefault("meta_description", parsed["content_md"][:150])
        parsed.setdefault("main_keyword", "")
        return parsed

    def build_jsonld(self, posts: list[SourcePost], parsed: dict) -> dict:
        """NewsArticle JSON-LD."""
        base = super().build_jsonld(posts, parsed)
        base["@type"] = "NewsArticle"
        base["dateModified"] = base["datePublished"]
        if parsed.get("main_keyword"):
            base["keywords"] = ", ".join(
                [parsed["main_keyword"]] + parsed.get("secondary_keywords", [])
            )
        return base


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────


def generate_for_cluster(cluster_id: int, *, save: bool = True) -> dict:
    from pipeline.legal_news.ad_check.legal_rules import check as ad_check
    gen = NewsDigestGenerator()
    draft = gen.generate(cluster_id)
    ad = ad_check(draft.content_md, has_source_section=True)
    result = {
        "cluster_id": cluster_id,
        "format": draft.format,
        "title": draft.title,
        "char_count": draft.char_count,
        "cost_krw": draft.generation_cost_krw,
        "ad_check": ad.as_dict(),
        "source_post_ids": draft.source_post_ids,
    }
    if save:
        # ad-check 결과 반영
        post_id = save_draft(draft)
        from pipeline.legal_news.db.migrate import get_conn
        from pipeline.legal_news.config import DB_PATH
        conn = get_conn(DB_PATH)
        try:
            conn.execute(
                "UPDATE curated_posts SET ad_check_passed = ?, ad_check_warnings = ? WHERE id = ?",
                (1 if ad.passed else 0, json.dumps(ad.as_dict(), ensure_ascii=False), post_id),
            )
        finally:
            conn.close()
        result["curated_post_id"] = post_id
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster-id", type=int, required=True)
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    out = generate_for_cluster(args.cluster_id, save=not args.no_save)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
