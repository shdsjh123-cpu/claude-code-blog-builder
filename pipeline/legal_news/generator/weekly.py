"""주간 리포트 Generator (M6).

Design Ref: §3.5 M6.
Plan FR-8.

특징:
- 2000~3000자
- 지난 7일 변호사 글 종합
- 섹션: '이번 주 핫이슈' / '변호사별 신글' / '다음 주 예상'
- JSON-LD: Article
- 일요일 18:00 cron

CLI:
  python -m pipeline.legal_news.generator.weekly --cluster-id 8
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import time
from collections import Counter

from pipeline.legal_news.generator._base import BaseGenerator, SourcePost, save_draft

log = logging.getLogger("legal_news.generator.weekly")

PROMPT_TEMPLATE = """당신은 한국 법률 주간 뉴스레터 편집자입니다. 변호사 {n_lawyers}인의 \
지난 한 주 블로그 글 {n_sources}건을 종합해 주간 리포트 1편을 작성하세요.

# 작성 규칙

1. 분량: 2,000~3,000자 (한국어 기준, 공백 포함)
2. 구조:
   - **헤드라인 + 도입부 3~4줄** (이번 주 핵심 흐름)
   - **## 이번 주 핫이슈** — Top 1~2 사건 깊이 설명
   - **## 변호사별 신글 — 한눈에** — 각 변호사 작성 글 1줄 요약 + "원본 보기" 링크 표
   - **## 다음 주 주목 포인트** — 후속 사건·일정 예상 2~3개
3. 카테고리: weekly (여러 카테고리 혼합 가능)
4. 메인 키워드: {main_keywords} (5~12회 자연 삽입)
5. 인용블록 형식 사용 OK
6. 광고규정 금지어 사용 절대 금지: 단정적 표현(반드시·100%·확실·보장·최고·1위·독보적), 승소율 숫자, 다른 변호사 비교, 실명+사건번호
7. 면책 문구 자동 부착되므로 본문에 별도 면책 쓰지 마세요.

# 출력 형식 (정확히 이 구조)

TITLE: 글 제목 (50~70자, "주간 법률 리포트 [날짜]" 패턴)
META: 메타 설명 (120~160자)
MAIN_KEYWORD: 메인 키워드 1개
SECONDARY: 보조키워드1, 보조키워드2, 보조키워드3
---BODY---
(마크다운 본문 전체)

# 원본 소스 ({n_sources}개)

{sources_block}

# 발행 주차
{week_label}
"""


def _build_sources_block(posts: list[SourcePost]) -> str:
    blocks = []
    for i, p in enumerate(posts, 1):
        kw = ", ".join(p.keywords[:5]) if p.keywords else "—"
        blocks.append(
            f"## 소스 {i} — {p.lawyer_display}\n"
            f"제목: {p.title}\n카테고리: {p.primary_category}\n키워드: {kw}\n"
            f"URL: {p.blog_url}\n본문 (앞 1500자):\n{p.content_text[:1500]}\n"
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


class WeeklyGenerator(BaseGenerator):
    format = "weekly"
    target_chars = (2000, 3000)

    def build_prompt(self, posts: list[SourcePost], cluster: dict) -> str:
        all_kw = []
        for p in posts:
            all_kw.extend(p.keywords)
        top_kws = [k for k, _ in Counter(all_kw).most_common(5)]
        week_label = time.strftime("%Y년 %W주차 (~%m.%d)")
        return PROMPT_TEMPLATE.format(
            n_lawyers=len({p.lawyer_slug for p in posts}),
            n_sources=len(posts),
            main_keywords=", ".join(top_kws),
            sources_block=_build_sources_block(posts),
            week_label=week_label,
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

    gen = WeeklyGenerator()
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
