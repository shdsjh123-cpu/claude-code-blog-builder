"""사례 비교형 Generator (M4).

Design Ref: §3.5 M4.
Plan FR-6.

특징:
- 1500~2200자, 비교표 1개 이상
- 같은 쟁점 다른 결론
- JSON-LD: Article
- "vs" / "차이" / "비교" 키워드 SEO 강조

CLI:
  python -m pipeline.legal_news.generator.compare --cluster-id 4
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from collections import Counter

from pipeline.legal_news.generator._base import BaseGenerator, SourcePost, save_draft

log = logging.getLogger("legal_news.generator.compare")

PROMPT_TEMPLATE = """당신은 한국 법률 비교 분석 편집자입니다. 변호사 {n_lawyers}인의 블로그 글 \
{n_sources}건을 출처로 활용해 '같은 쟁점, 다른 결론'을 강조하는 사례 비교 1편을 작성하세요.

# 작성 규칙

1. 분량: 1,500~2,200자 (한국어 기준, 공백 포함)
2. 구조:
   - **헤드라인 + 도입부 3~4줄** (쟁점 한 줄 + 사례 개요 + 시사점)
   - **비교표 1개** (markdown `|` 표): 쟁점/사실관계/변호사 관점/결론을 행/열로 비교
   - **사례별 H2**: 각 사례 사실관계 + 변호사 견해 + 출처 인용블록 + "원본 보기" 링크
   - **결론 비교 H2**: 왜 결론이 갈렸나, 분기점 키워드
3. 메인 카테고리는 "{primary_category}"
4. 메인 키워드: {main_keywords} (5~12회 자연 삽입)
5. 출처 표기: 각 사례 H2 직후 `> {{lawyer}} 변호사 — [원본 보기]({{blog_url}})`
6. 광고규정 금지어 사용 절대 금지: 단정적 표현(반드시·100%·확실·보장·최고·1위·독보적), 승소율 숫자, 다른 변호사 비교, 실명+사건번호
7. 면책 문구 자동 부착되므로 본문에 별도 면책 쓰지 마세요.

# 출력 형식 (정확히 이 구조)

TITLE: 글 제목 (50~70자, 메인 키워드 1개 + "비교/vs/차이" 중 1개 포함)
META: 메타 설명 (120~160자)
MAIN_KEYWORD: 메인 키워드 1개
SECONDARY: 보조키워드1, 보조키워드2, 보조키워드3
---BODY---
(마크다운 본문 전체)

# 원본 소스 ({n_sources}개)

{sources_block}
"""


def _build_sources_block(posts: list[SourcePost]) -> str:
    blocks = []
    for i, p in enumerate(posts, 1):
        kw = ", ".join(p.keywords[:5]) if p.keywords else "—"
        blocks.append(
            f"## 소스 {i} — {p.lawyer_display}\n"
            f"제목: {p.title}\n카테고리: {p.primary_category}\n키워드: {kw}\n"
            f"URL: {p.blog_url}\n본문 (앞 2200자):\n{p.content_text[:2200]}\n"
        )
    return "\n\n".join(blocks)


_META_KEYS = {"TITLE": "title", "META": "meta_description",
              "MAIN_KEYWORD": "main_keyword", "SECONDARY": "secondary_keywords"}


def _parse_frontmatter(raw: str) -> dict:
    raw = raw.strip()
    m = re.match(r"^```[a-zA-Z]*\n(.*)\n```$", raw, re.S)
    if m:
        raw = m.group(1).strip()
    parts = re.split(r"\n-{3,}\s*BODY\s*-{3,}\s*\n", raw, maxsplit=1)
    if len(parts) != 2:
        raise ValueError(f"missing ---BODY---: head={raw[:200]!r}")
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


class CompareGenerator(BaseGenerator):
    format = "compare"
    target_chars = (1500, 2200)

    def build_prompt(self, posts: list[SourcePost], cluster: dict) -> str:
        all_kw = []
        for p in posts:
            all_kw.extend(p.keywords)
        top_kws = [k for k, _ in Counter(all_kw).most_common(5)]
        primary_category = posts[0].primary_category
        return PROMPT_TEMPLATE.format(
            n_lawyers=len({p.lawyer_slug for p in posts}),
            n_sources=len(posts),
            primary_category=primary_category,
            main_keywords=", ".join(top_kws),
            sources_block=_build_sources_block(posts),
        )

    def parse_output(self, raw: str) -> dict:
        parsed = _parse_frontmatter(raw)
        if not parsed.get("title") or not parsed.get("content_md"):
            raise ValueError(f"missing required fields: {list(parsed.keys())}")
        parsed.setdefault("meta_description", parsed["content_md"][:150])
        parsed.setdefault("main_keyword", "")
        return parsed


def generate_for_cluster(cluster_id: int, *, save: bool = True) -> dict:
    from pipeline.legal_news.ad_check.legal_rules import check as ad_check
    from pipeline.legal_news.config import DB_PATH
    from pipeline.legal_news.db.migrate import get_conn

    gen = CompareGenerator()
    draft = gen.generate(cluster_id)
    ad = ad_check(draft.content_md, has_source_section=True)
    result = {
        "cluster_id": cluster_id, "format": draft.format, "title": draft.title,
        "char_count": draft.char_count, "cost_krw": draft.generation_cost_krw,
        "ad_check": ad.as_dict(), "source_post_ids": draft.source_post_ids,
    }
    if save:
        post_id = save_draft(draft)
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
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    print(json.dumps(generate_for_cluster(args.cluster_id), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
