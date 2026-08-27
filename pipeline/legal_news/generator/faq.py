"""FAQ/Q&A Generator (M5).

Design Ref: §3.5 M5.
Plan FR-7.

특징:
- 1200~2000자
- 5~8 Q&A 쌍
- 각 Q는 검색 친화 (어떻게/무엇/언제/누가/왜로 시작)
- JSON-LD: FAQPage (필수, Google AI Overview·음성검색 노출에 유리)

CLI:
  python -m pipeline.legal_news.generator.faq --cluster-id 7
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from collections import Counter

from pipeline.legal_news.generator._base import BaseGenerator, SourcePost, save_draft

log = logging.getLogger("legal_news.generator.faq")

PROMPT_TEMPLATE = """당신은 한국 법률 FAQ 편집자입니다. 변호사 {n_lawyers}인의 블로그 글 \
{n_sources}건에서 자주 묻는 질문(FAQ) 5~8개를 추출·재구성해 1편으로 정리하세요.

# 작성 규칙

1. 분량: 1,200~2,000자 (한국어 기준, 공백 포함)
2. 구조:
   - **도입부 2~3줄** (이 FAQ 대상 + 활용법)
   - **5~8 Q&A 쌍**: 각 Q는 H3(`###`), A는 단락. Q는 "어떻게/무엇/언제/누가/왜/얼마"로 시작
   - **출처 표기**: 마지막에 "원본 출처" H2 + 변호사별 링크 리스트
3. 카테고리: "{primary_category}"
4. 메인 키워드: {main_keywords} (각 Q 또는 A에 자연 삽입)
5. 각 Q는 50자 이내, 검색 친화. 각 A는 80~300자.
6. 광고규정 금지어 사용 절대 금지: 단정적 표현(반드시·100%·확실·보장·최고·1위·독보적), 승소율 숫자, 다른 변호사 비교, 실명+사건번호
7. 면책 문구 자동 부착되므로 본문에 별도 면책 쓰지 마세요.

# 출력 형식 (정확히 이 구조)

TITLE: 글 제목 (50~70자, "FAQ" 또는 "자주 묻는 질문" 포함)
META: 메타 설명 (120~160자)
MAIN_KEYWORD: 메인 키워드 1개
SECONDARY: 보조키워드1, 보조키워드2, 보조키워드3
QA_PAIRS_JSON: [{{"q":"...","a":"..."}}, ...]   (FAQPage JSON-LD 자동 생성용. JSON 한 줄)
---BODY---
(마크다운 본문 전체. 각 Q를 `### Q. 질문` 형태로 표기)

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
            f"URL: {p.blog_url}\n본문 (앞 2000자):\n{p.content_text[:2000]}\n"
        )
    return "\n\n".join(blocks)


_META_KEYS = {"TITLE": "title", "META": "meta_description",
              "MAIN_KEYWORD": "main_keyword", "SECONDARY": "secondary_keywords",
              "QA_PAIRS_JSON": "qa_pairs_json"}


def _parse_frontmatter(raw: str) -> dict:
    raw = raw.strip()
    m = re.match(r"^```[a-zA-Z]*\n(.*)\n```$", raw, re.S)
    if m:
        raw = m.group(1).strip()
    parts = re.split(r"\n-{3,}\s*BODY\s*-{3,}\s*\n", raw, maxsplit=1)
    if len(parts) != 2:
        raise ValueError(f"missing ---BODY---: head={raw[:200]!r}")
    head, body = parts[0].strip(), parts[1].strip()
    out: dict = {"content_md": body, "secondary_keywords": [], "qa_pairs": []}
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
        elif key == "qa_pairs_json":
            try:
                out["qa_pairs"] = json.loads(val)
            except json.JSONDecodeError:
                log.warning("QA_PAIRS_JSON parse fail — falling back to body extraction")
                out["qa_pairs"] = _extract_qa_from_body(body)
        else:
            out[key] = val
    # qa_pairs가 비었으면 본문에서 추출
    if not out["qa_pairs"]:
        out["qa_pairs"] = _extract_qa_from_body(body)
    return out


def _extract_qa_from_body(body: str) -> list[dict]:
    """본문에서 `### Q.` 또는 `### Q:` 패턴으로 Q/A 추출."""
    qa: list[dict] = []
    parts = re.split(r"\n###\s+(?:Q[\.:]\s*)?", body)
    # 첫 파트는 도입부, 마지막 항목 이후는 다음 H2/H3가 잘릴 수 있음
    for chunk in parts[1:]:
        lines = chunk.strip().split("\n", 1)
        if len(lines) < 2:
            continue
        q = lines[0].strip()
        a = lines[1].strip()
        # 다음 헤더가 나오면 그 전까지
        a = re.split(r"\n#{2,3}\s+", a, maxsplit=1)[0].strip()
        if q and a:
            qa.append({"q": q, "a": a})
    return qa


class FAQGenerator(BaseGenerator):
    format = "faq"
    target_chars = (1200, 2000)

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

    def build_jsonld(self, posts: list[SourcePost], parsed: dict) -> dict:
        """FAQPage JSON-LD (Google AI Overview·음성검색용)."""
        base = super().build_jsonld(posts, parsed)
        qa_pairs = parsed.get("qa_pairs", [])
        if not qa_pairs:
            return base
        return {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": p["q"],
                    "acceptedAnswer": {"@type": "Answer", "text": p["a"]},
                }
                for p in qa_pairs
            ],
            "citation": base.get("citation", []),
            "publisher": base.get("publisher", {}),
        }


def generate_for_cluster(cluster_id: int, *, save: bool = True) -> dict:
    from pipeline.legal_news.ad_check.legal_rules import check as ad_check
    from pipeline.legal_news.config import DB_PATH
    from pipeline.legal_news.db.migrate import get_conn

    gen = FAQGenerator()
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
