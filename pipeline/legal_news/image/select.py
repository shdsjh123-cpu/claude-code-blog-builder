"""Unsplash 이미지 검색 → Claude pick → R2 업로드.

Design Ref: §3.6 M7.
Plan FR-11.

처리:
1. 한국어 키워드 → 영어 번역 (Claude Haiku — 비용 ↓)
2. Unsplash search → 후보 N장
3. Claude Sonnet 으로 가장 적합한 1장 선정
4. 이미지 다운로드 → R2 업로드 → 공개 URL 반환
5. photographer credit 보존 (Unsplash License 요구사항)

CLI:
  python -m pipeline.legal_news.image.select --post-id 1
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import tempfile
from pathlib import Path

import httpx

from pipeline.legal_news.config import (
    CLAUDE_MODEL_HAIKU,
    CLAUDE_MODEL_SONNET,
    DB_PATH,
)
from pipeline.legal_news.db.migrate import get_conn
from pipeline.legal_news.generator._base import call_claude

log = logging.getLogger("legal_news.image.select")


# ──────────────────────────────────────────────
# Step 1: 한->영 키워드 번역 (Haiku, 매우 저렴)
# ──────────────────────────────────────────────


_TRANSLATE_PROMPT = """한국어 법률 키워드를 영어 1~3개로 번역하세요. 결과는 콤마 구분 1줄.
이미지 검색에 쓸 거라 추상적·은유적 단어보다 시각적인 단어 선호.

한국어: {keyword}

영어 (1~3개, 콤마 구분):"""


def translate_keyword_kr_to_en(keyword: str) -> str:
    raw, _ = call_claude(
        _TRANSLATE_PROMPT.format(keyword=keyword),
        max_tokens=100,
        model=CLAUDE_MODEL_HAIKU,
    )
    # 응답에서 영어 키워드만 추출
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return "legal document"
    line = lines[-1]  # 마지막 줄이 실제 답인 경우 많음
    # 콤마 분리해서 정리
    parts = [p.strip().strip("\"'.,") for p in line.split(",")]
    parts = [p for p in parts if p and re.match(r"^[a-zA-Z][a-zA-Z\s\-]*$", p)]
    return " ".join(parts[:3]) if parts else "legal document"


# ──────────────────────────────────────────────
# Step 2: Unsplash search
# ──────────────────────────────────────────────


def unsplash_search(query: str, per_page: int = 8) -> list[dict]:
    api_key = os.getenv("UNSPLASH_ACCESS_KEY")
    if not api_key:
        raise RuntimeError("UNSPLASH_ACCESS_KEY missing in .env")
    headers = {"Authorization": f"Client-ID {api_key}"}
    params = {
        "query": query,
        "per_page": per_page,
        "orientation": "landscape",
        "content_filter": "high",
    }
    with httpx.Client(timeout=30.0) as c:
        r = c.get("https://api.unsplash.com/search/photos",
                  headers=headers, params=params)
        r.raise_for_status()
        data = r.json()
    results = []
    for item in data.get("results", []):
        results.append({
            "id": item["id"],
            "description": (item.get("description") or item.get("alt_description") or "")[:200],
            "tags": [t.get("title", "") for t in item.get("tags", []) if t.get("title")],
            "url_regular": item["urls"]["regular"],
            "url_full": item["urls"]["full"],
            "photographer": item["user"]["name"],
            "photographer_url": item["user"]["links"]["html"],
            "html_link": item["links"]["html"],
        })
    return results


# ──────────────────────────────────────────────
# Step 3: Claude pick — 가장 적합한 1장
# ──────────────────────────────────────────────


_PICK_PROMPT = """다음은 Unsplash에서 검색된 이미지 후보입니다.
글 컨셉에 가장 잘 맞는 1장의 인덱스(0부터)만 숫자로 답하세요.

# 글 컨셉
제목: {title}
요약: {meta}
카테고리: {category}

# 이미지 후보
{candidates_block}

# 출력 (숫자 1개만, 다른 설명 금지)
INDEX:"""


def pick_best_image(title: str, meta: str, category: str, candidates: list[dict]) -> int:
    if not candidates:
        return -1
    if len(candidates) == 1:
        return 0
    blocks = []
    for i, c in enumerate(candidates):
        desc = c["description"] or "(no description)"
        tags = ", ".join(c["tags"][:6]) if c["tags"] else "—"
        blocks.append(f"[{i}] {desc}\n    tags: {tags}")
    prompt = _PICK_PROMPT.format(
        title=title,
        meta=meta,
        category=category,
        candidates_block="\n\n".join(blocks),
    )
    raw, _ = call_claude(prompt, max_tokens=20, model=CLAUDE_MODEL_HAIKU)
    m = re.search(r"\d+", raw)
    if not m:
        log.warning("pick: model returned no number, defaulting to 0. raw=%r", raw[:80])
        return 0
    idx = int(m.group(0))
    if 0 <= idx < len(candidates):
        return idx
    return 0


# ──────────────────────────────────────────────
# Step 4: 다운로드 + R2 업로드
# ──────────────────────────────────────────────


def download_image(url: str, dest: Path) -> Path:
    with httpx.stream("GET", url, timeout=60.0, follow_redirects=True) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_bytes(8192):
                f.write(chunk)
    return dest


def upload_to_r2(local_path: Path, key: str) -> str:
    """기존 pipeline.publisher.r2_uploader 재사용 (회귀 0)."""
    from pipeline.publisher.r2_uploader import upload_file
    return upload_file(local_path, key, content_type="image/jpeg")


# ──────────────────────────────────────────────
# 전체 파이프라인
# ──────────────────────────────────────────────


def select_image_for_post(post_id: int) -> dict:
    conn = get_conn(DB_PATH)
    try:
        row = conn.execute(
            "SELECT id, title, meta_description, format, jsonld FROM curated_posts WHERE id = ?",
            (post_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"curated_post {post_id} not found")
        # 카테고리: jsonld → keywords 또는 cluster에서
        jsonld = json.loads(row["jsonld"] or "{}")
        keywords_str = jsonld.get("keywords", "")
        # 메인 키워드 1개 (혹은 title 첫 단어)
        main_kw = (keywords_str.split(",")[0].strip() if keywords_str else row["title"][:20])

        # 1) 번역
        en_query = translate_keyword_kr_to_en(main_kw)
        log.info("translated %r → %r", main_kw, en_query)

        # 2) 검색
        candidates = unsplash_search(en_query, per_page=8)
        if not candidates:
            # fallback 검색
            candidates = unsplash_search("law office", per_page=8)
        log.info("unsplash candidates: %d", len(candidates))
        if not candidates:
            raise RuntimeError("no unsplash candidates")

        # 3) pick
        idx = pick_best_image(
            row["title"], row["meta_description"] or "", row["format"], candidates
        )
        chosen = candidates[idx]
        log.info("picked idx=%d photographer=%s", idx, chosen["photographer"])

        # 4) download + R2 업로드
        tmpdir = Path(tempfile.mkdtemp(prefix="legalnews_img_"))
        local = tmpdir / f"thumb_{post_id}.jpg"
        download_image(chosen["url_regular"], local)
        key = f"legal-news/{post_id}/thumbnail.jpg"
        r2_url = upload_to_r2(local, key)

        image_meta = {
            "thumbnail_url": r2_url,
            "unsplash_id": chosen["id"],
            "photographer": chosen["photographer"],
            "photographer_url": chosen["photographer_url"],
            "unsplash_page": chosen["html_link"],
            "query_en": en_query,
            "query_ko": main_kw,
        }
        # DB 업데이트
        conn.execute(
            """
            UPDATE curated_posts SET
              thumbnail_url = ?,
              image_urls = ?
            WHERE id = ?
            """,
            (r2_url, json.dumps(image_meta, ensure_ascii=False), post_id),
        )
        return image_meta
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--post-id", type=int, required=True)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    out = select_image_for_post(args.post_id)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
