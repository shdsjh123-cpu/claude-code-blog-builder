"""트렌드 자동화 블로그 v1.0 메인 오케스트레이터.

흐름:
  1) 트렌드 수집 (카테고리 필터)
  2) topic.md 작성
  3) Claude Agent SDK 로 .claude/agents/orchestrator → draft_v2.md
  4) Gemini 로 썸네일
  5) R2 업로드 (썸네일)
  6) ahaDB create_draft → publish
  7) sitemap 재생성 + 검색엔진 ping
  8) Telegram 알림 ([🙈 비공개] 버튼 포함)
  9) output/published 메타 기록

CLI:
  python -m pipeline.orchestrator --category it
  python -m pipeline.orchestrator --category economy --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

# ── .env 로드 (반드시 다른 모듈 import 전에) ─────────────
load_dotenv()

from pipeline.ai_clients import gemini_image
from pipeline.agent_runner import claude_pipeline
from pipeline.config import (
    CATEGORIES,
    CATEGORY_LABELS,
    DRAFTS_DIR,
    PUBLISHED_DIR,
    assert_runtime_env,
)
from pipeline.notify import telegram
from pipeline.publisher import ahadb_client, r2_uploader
from pipeline.quality import gates as quality_gates
from pipeline.seo import ping, sitemap
from pipeline.trend_scraper import aggregate_topics

log = logging.getLogger("pipeline.orchestrator")


# ──────────────────────────────────────────────
# 유틸
# ──────────────────────────────────────────────
def _slugify(s: str, max_len: int = 40) -> str:
    """한글 포함 → 공백·특수문자 제거 후 영숫자만 남김. 한글은 유지."""
    s = re.sub(r"[^\w가-힣]+", "-", s, flags=re.UNICODE).strip("-").lower()
    return s[:max_len] or "untitled"


def _ensure_draft_dir(topic: str) -> Path:
    today = datetime.now().strftime("%Y-%m-%d")
    slug = _slugify(topic)
    path = DRAFTS_DIR / f"{today}_{slug}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_topic_md(draft_dir: Path, topic_data: dict[str, Any], category: str) -> None:
    """Writer 가 읽을 topic.md 작성."""
    sources_md = "\n".join(f"- {s}" for s in topic_data.get("sources", []))
    content = f"""# 트렌드 토픽: {topic_data['topic']}

**카테고리**: {category} ({CATEGORY_LABELS.get(category, category)})
**수집 시점**: {datetime.now().isoformat(timespec="seconds")}
**점수**: {topic_data.get("score", 0):.2f}

## 출처
{sources_md or "- (단일 소스)"}

## 작성 앵글 가이드

이 키워드가 지금 검색되는 이유를 한 문장으로 잡아 본문에서 풀어내세요.
구체적 시점·기관·수치는 위 출처에 있는 것만 인용하고,
없는 수치는 절대 만들지 않습니다.

style-guide.md 의 트렌드 도메인 추가 규칙을 따르세요.
"""
    (draft_dir / "topic.md").write_text(content, encoding="utf-8")


_TITLE_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
_META_BLOCK_RE = re.compile(r"\n---\n(.*?)$", re.DOTALL)


def _parse_draft(draft_path: Path) -> tuple[str, str, dict[str, str]]:
    """draft_v2.md → (title, content_body, meta_dict)."""
    raw = draft_path.read_text(encoding="utf-8")

    title_match = _TITLE_RE.search(raw)
    title = title_match.group(1).strip() if title_match else "제목 없음"

    body = raw
    meta: dict[str, str] = {}

    meta_match = _META_BLOCK_RE.search(raw)
    if meta_match:
        body = raw[: meta_match.start()].rstrip()
        for line in meta_match.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip().lstrip("*").rstrip("*").strip()] = v.strip()

    if title_match:
        body = body.replace(title_match.group(0), "", 1).lstrip()

    return title, body, meta


# ──────────────────────────────────────────────
# 메인 실행 함수
# ──────────────────────────────────────────────
def run(category: str, dry_run: bool = False) -> dict[str, Any]:
    """단일 카테고리 1건 실행. 결과 dict 반환."""
    if not dry_run:
        assert_runtime_env(category)

    log.info("=== orchestrator start: category=%s dry_run=%s ===", category, dry_run)

    # 1) 트렌드 수집
    topics = aggregate_topics.aggregate(category, top_n=1)
    if not topics:
        msg = f"[{category}] 트렌드 0건 — 스킵"
        log.warning(msg)
        if not dry_run:
            try:
                telegram.alert(msg)
            except Exception as e:
                log.warning("telegram alert failed: %s", e)
        return {"status": "skipped", "reason": "no-topics"}

    topic_data = topics[0]
    log.info("topic chosen: %r (score=%.2f, sources=%s)",
             topic_data["topic"], topic_data["score"], topic_data["sources"])

    # 2) draft 폴더 + topic.md
    draft_dir = _ensure_draft_dir(topic_data["topic"])
    _write_topic_md(draft_dir, topic_data, category)

    # 3) Claude Agent 파이프라인 → draft_v2.md
    try:
        draft_v2 = claude_pipeline.run(draft_dir, category)
    except Exception as e:
        log.exception("claude pipeline failed")
        if not dry_run:
            telegram.alert(f"[{category}] Writer 실패: {e}")
        return {"status": "failed", "stage": "writer", "error": str(e)}

    title, body, meta = _parse_draft(draft_v2)
    log.info("draft_v2 ready: title=%r body=%dchars", title[:50], len(body))

    # 품질 점검 (선택적)
    quality_report = quality_gates.run_quality_check(draft_v2, keyword=topic_data["topic"])

    if dry_run:
        log.info("=== DRY RUN end (no publish) ===")
        return {
            "status": "dry-run",
            "draft_dir": str(draft_dir),
            "title": title,
            "topic": topic_data["topic"],
            "quality": quality_gates.warning_summary(quality_report),
        }

    # 4) 썸네일
    thumb_path = draft_dir / "thumbnail.jpg"
    thumbnail_url: str | None = None
    try:
        prompt = gemini_image.build_prompt(topic_data["topic"], category, title=title)
        gemini_image.generate(prompt, thumb_path)
    except Exception as e:
        log.warning("thumbnail generation failed: %s — proceed without thumbnail", e)

    # 5) R2 업로드
    if thumb_path.exists():
        try:
            r2_key = f"thumbnails/{draft_dir.name}.jpg"
            thumbnail_url = r2_uploader.upload_file(thumb_path, key=r2_key)
        except Exception as e:
            log.warning("R2 upload failed: %s", e)
            thumbnail_url = None

    # 6) ahaDB create_draft → publish
    content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    try:
        post_id = ahadb_client.create_draft(
            title=title,
            content=body,
            category=category,
            thumbnail_url=thumbnail_url,
            content_hash=content_hash,
        )
        ahadb_client.publish(post_id)
    except Exception as e:
        log.exception("ahaDB publish failed")
        telegram.alert(f"[{category}] ahaDB 발행 실패: {e}")
        return {"status": "failed", "stage": "ahadb", "error": str(e)}

    # 7) sitemap + ping
    try:
        sitemap_url = sitemap.regenerate_and_upload()
        ping.notify_search_engines(sitemap_url)
    except Exception as e:
        log.warning("sitemap/ping failed: %s", e)

    # 8) Telegram 알림
    url = ahadb_client.post_url(post_id)
    try:
        telegram.notify(post_id, title, url, category)
    except Exception as e:
        log.warning("telegram notify failed: %s", e)

    # 9) output/published 메타
    PUBLISHED_DIR.mkdir(parents=True, exist_ok=True)
    meta_record = {
        "id": post_id,
        "url": url,
        "title": title,
        "category": category,
        "topic": topic_data["topic"],
        "topic_sources": topic_data.get("sources", []),
        "topic_score": topic_data.get("score", 0),
        "published_at": datetime.now().isoformat(timespec="seconds"),
        "draft_dir": str(draft_dir),
        "thumbnail_url": thumbnail_url,
        "content_hash": content_hash,
        "quality": quality_gates.warning_summary(quality_report),
    }
    meta_file = PUBLISHED_DIR / f"{draft_dir.name}.meta.json"
    meta_file.write_text(json.dumps(meta_record, ensure_ascii=False, indent=2))

    log.info("=== orchestrator done: id=%s url=%s ===", post_id, url)
    return {"status": "published", **meta_record}


def _cli() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--category", required=True, choices=CATEGORIES)
    p.add_argument("--dry-run", action="store_true",
                   help="발행/이미지/SEO/Telegram 생략 (draft_v2.md 까지만)")
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
    )

    try:
        result = run(args.category, dry_run=args.dry_run)
    except Exception as e:
        log.exception("orchestrator crashed")
        traceback.print_exc()
        try:
            telegram.alert(f"[{args.category}] orchestrator crash: {e}")
        except Exception:
            pass
        return 1

    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if result.get("status") in ("published", "dry-run") else 2


if __name__ == "__main__":
    sys.exit(_cli())
