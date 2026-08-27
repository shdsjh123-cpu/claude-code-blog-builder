"""Tagger — Claude Sonnet으로 소스 글 카테고리·키워드 자동 분류.

Design Ref: §3.3 M2-b.
Plan FR-3.

CLI:
  python -m pipeline.legal_news.tagger.classify --limit 10
  python -m pipeline.legal_news.tagger.classify --post-id 1
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import time

import httpx

from pipeline.legal_news.config import (
    CATEGORIES,
    CLAUDE_MODEL_SONNET,
    DB_PATH,
    is_cost_breached,
)
from pipeline.legal_news.db.migrate import get_conn

log = logging.getLogger("legal_news.tagger.classify")

PROMPT = """다음 변호사·회계사 블로그 글을 분류하세요. JSON만 반환 (markdown 코드블록 금지).

제목: {title}

본문 (앞 1800자):
{content}

스키마:
{{
  "primary_category": "family|criminal|civil|inheritance|real_estate|tax|etc",
  "secondary_categories": ["family", "criminal", ...],
  "professional_role": "lawyer|accountant|both",
  "keywords": ["키워드1", "키워드2", "키워드3", "키워드4", "키워드5"],
  "summary_50char": "한 줄 요약 (50자 이내)"
}}

분류 기준:
- family: 이혼·양육·재산분할
- criminal: 형사·고소·고발·구속·집행유예
- civil: 민사·계약·손해배상·소액사건
- inheritance: 상속·유류분·증여
- real_estate: 부동산·임대차·매매·전세금
- tax: 세무·세금·국세·증여세
- etc: 위 6개에 속하지 않는 경우

professional_role:
- lawyer: 법률 자문·소송 중심
- accountant: 세무·회계 중심
- both: 둘 다 다룸

JSON만 반환.
"""


def _call_claude(prompt: str) -> str:
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY missing")
    body = {
        "model": CLAUDE_MODEL_SONNET,
        "max_tokens": 600,
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    with httpx.Client(timeout=60.0) as c:
        r = c.post("https://api.anthropic.com/v1/messages", headers=headers, json=body)
        r.raise_for_status()
        data = r.json()
    text_blocks = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
    return "\n".join(text_blocks).strip()


def _extract_json(text: str) -> dict:
    """모델이 코드블록을 붙여보낸 경우에도 robust하게 추출."""
    text = text.strip()
    # ```json ... ``` 안에 들어있을 경우
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        text = m.group(1)
    # 첫 { ~ 마지막 } 범위
    if not text.startswith("{"):
        m2 = re.search(r"\{.*\}", text, re.S)
        if m2:
            text = m2.group(0)
    return json.loads(text)


def classify_post(post_id: int) -> dict:
    """단건 분류 + DB 업데이트."""
    if is_cost_breached():
        raise RuntimeError("API cost breached — classify blocked")

    conn = get_conn(DB_PATH)
    try:
        row = conn.execute(
            "SELECT id, title, content_text FROM source_posts WHERE id = ?",
            (post_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"post {post_id} not found")
        content = row["content_text"][:1800]
        prompt = PROMPT.format(title=row["title"], content=content)
        raw = _call_claude(prompt)
        try:
            parsed = _extract_json(raw)
        except json.JSONDecodeError as e:
            log.warning("json decode fail post=%s: %s | raw=%s", post_id, e, raw[:200])
            parsed = {
                "primary_category": "etc",
                "secondary_categories": [],
                "professional_role": "lawyer",
                "keywords": [],
                "summary_50char": row["title"][:50],
            }
        pc = parsed.get("primary_category", "etc")
        if pc not in CATEGORIES:
            pc = "etc"
        conn.execute(
            """
            UPDATE source_posts SET
              primary_category = ?,
              secondary_categories = ?,
              professional_role = ?,
              keywords = ?,
              summary_50char = ?
            WHERE id = ?
            """,
            (
                pc,
                json.dumps(parsed.get("secondary_categories", []), ensure_ascii=False),
                parsed.get("professional_role", "lawyer"),
                json.dumps(parsed.get("keywords", []), ensure_ascii=False),
                (parsed.get("summary_50char") or row["title"])[:50],
                post_id,
            ),
        )
        return parsed
    finally:
        conn.close()


def classify_unprocessed(limit: int = 20) -> int:
    """미분류 글 N건 일괄 처리. 반환: 처리한 글 수."""
    conn = get_conn(DB_PATH)
    try:
        rows = conn.execute(
            "SELECT id FROM source_posts WHERE primary_category IS NULL OR primary_category = '' "
            "ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()
        ids = [r["id"] for r in rows]
    finally:
        conn.close()

    processed = 0
    for pid in ids:
        try:
            parsed = classify_post(pid)
            log.info("post %s → %s | %s",
                     pid, parsed.get("primary_category"), parsed.get("summary_50char"))
            processed += 1
            time.sleep(0.5)  # API rate limit guard
        except Exception as e:
            log.warning("post %s classify fail: %s", pid, e)
    return processed


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--post-id", type=int)
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    if args.post_id:
        out = classify_post(args.post_id)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        n = classify_unprocessed(args.limit)
        print(f"classified: {n}")


if __name__ == "__main__":
    main()
