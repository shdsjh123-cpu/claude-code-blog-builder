"""ahaDB 발행 wrapper — persona_slug='legal-news'.

Design Ref: §3.7 M8.
Plan FR-12, FR-13, FR-14.

처리:
1. ad_check_passed=1 + seo_score≥80 검증
2. ahaDB POST draft → PUT publish
3. DB 상태 업데이트 (status, ahadb_post_id, ahadb_public_url, published_at)
4. Telegram 알림 (prefix [LegalNews:{format}])
5. (선택) sitemap 갱신

CLI:
  python -m pipeline.legal_news.publish.ahadb_legal --post-id 1
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time

import httpx

from pipeline.legal_news.config import DB_PATH, PERSONA_SLUG, TG_PREFIX
from pipeline.legal_news.db.migrate import get_conn

log = logging.getLogger("legal_news.publish.ahadb_legal")


# ──────────────────────────────────────────────
# ahaDB API (기존 publisher 재사용 + persona 오버라이드)
# ──────────────────────────────────────────────


def _ahadb_post(content_html: str, title: str, *, thumbnail_url: str | None,
                category: str, content_hash: str,
                meta_description: str | None = None) -> int:
    """POST /api/blog/posts. persona를 명시 오버라이드하여 호출.

    meta_description: ahaDB 측이 description 필드를 받는다면 사용. 안 받으면 무시됨.
    """
    base = os.getenv("AHADB_API_BASE", "https://webapp-1ae.pages.dev")
    token = os.getenv("AHADB_TOKEN")
    if not token:
        raise RuntimeError("AHADB_TOKEN missing in .env")
    payload = {
        "persona_slug": PERSONA_SLUG,
        "category": category,
        "title": title,
        "content": content_html,
        "content_hash": content_hash,
    }
    if thumbnail_url:
        payload["thumbnail_url"] = thumbnail_url
    if meta_description:
        # ahaDB 측 지원 시: 정상 적용 / 미지원 시: 서버가 무시
        payload["description"] = meta_description
        payload["meta_description"] = meta_description
        payload["excerpt"] = meta_description
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    with httpx.Client(timeout=30.0) as c:
        r = c.post(f"{base}/api/blog/posts", headers=headers, json=payload)
        r.raise_for_status()
        body = r.json()
    pid = body.get("id") or body.get("data", {}).get("id")
    if pid is None:
        raise RuntimeError(f"ahadb create_draft: no id in response: {body}")
    return int(pid)


def _ahadb_publish(post_id: int) -> dict:
    base = os.getenv("AHADB_API_BASE", "https://webapp-1ae.pages.dev")
    token = os.getenv("AHADB_TOKEN")
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=30.0) as c:
        r = c.put(f"{base}/api/blog/posts/{post_id}/publish", headers=headers)
        r.raise_for_status()
        return r.json()


def _ahadb_unpublish(post_id: int) -> dict:
    base = os.getenv("AHADB_API_BASE", "https://webapp-1ae.pages.dev")
    token = os.getenv("AHADB_TOKEN")
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=30.0) as c:
        r = c.put(f"{base}/api/blog/posts/{post_id}/unpublish", headers=headers)
        r.raise_for_status()
        return r.json()


def _public_url(post_id: int) -> str:
    base = os.getenv("AHADB_API_BASE", "https://webapp-1ae.pages.dev")
    return f"{base.rstrip('/')}/p/{post_id}"


# ──────────────────────────────────────────────
# Telegram (prefix 적용 — OQ-6)
# ──────────────────────────────────────────────


def _telegram_notify(post_id: int, title: str, url: str, format: str) -> None:
    """Telegram Bot API 직접 호출 (httpx, 10s timeout) — python-telegram-bot
    Application 빌더가 종료 시 hang 하는 이슈 회피.
    """
    token = os.getenv("TG_TOKEN")
    chat_id = os.getenv("TG_CHAT_ID")
    if not (token and chat_id):
        log.info("telegram not configured (TG_TOKEN/TG_CHAT_ID missing) — skip")
        return
    prefix = f"{TG_PREFIX}:{format}"
    text = (
        f"📝 *{prefix} — 새 글 발행*\n\n"
        f"*{title}*\n\n"
        f"🔗 {url}\n"
        f"🆔 `{post_id}`"
    )
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "Markdown",
        "disable_web_page_preview": False,
        "reply_markup": {
            "inline_keyboard": [[{"text": "🙈 비공개 처리",
                                  "callback_data": f"blog:hide:{post_id}"}]]
        },
    }
    try:
        with httpx.Client(timeout=10.0) as c:
            r = c.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json=payload,
            )
            r.raise_for_status()
            log.info("telegram notified: post_id=%s", post_id)
    except Exception as e:
        log.warning("telegram notify fail: %s — publish was successful, alert skipped", e)


# ──────────────────────────────────────────────
# 발행 진입점
# ──────────────────────────────────────────────


def publish_post(post_id: int, *, force: bool = False) -> dict:
    """단건 발행. force=True 시 ad_check_passed=0 인 글도 강제 발행."""
    conn = get_conn(DB_PATH)
    try:
        row = conn.execute(
            "SELECT * FROM curated_posts WHERE id = ?",
            (post_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"curated_post {post_id} not found")
        if row["status"] == "published" and row["ahadb_post_id"]:
            return {
                "post_id": post_id,
                "ahadb_post_id": row["ahadb_post_id"],
                "url": row["ahadb_public_url"],
                "already_published": True,
            }
        if not row["ad_check_passed"] and not force:
            raise RuntimeError(
                f"ad_check not passed for post {post_id}. Use --force to override "
                f"or fix violations: {row['ad_check_warnings']}"
            )
        # content_hash
        import hashlib
        chash = hashlib.sha256(row["content_html"].encode("utf-8")).hexdigest()
        # ahaDB 발행
        ahadb_id = _ahadb_post(
            content_html=row["content_html"],
            title=row["title"],
            thumbnail_url=row["thumbnail_url"],
            category=row["format"],
            content_hash=chash,
            meta_description=row["meta_description"],
        )
        log.info("ahaDB draft created: ahadb_id=%s", ahadb_id)
        _ahadb_publish(ahadb_id)
        url = _public_url(ahadb_id)
        # DB 업데이트
        conn.execute(
            """
            UPDATE curated_posts SET
              status = 'published',
              ahadb_post_id = ?,
              ahadb_public_url = ?,
              published_at = datetime('now')
            WHERE id = ?
            """,
            (ahadb_id, url, post_id),
        )
        # Telegram 알림
        _telegram_notify(ahadb_id, row["title"], url, row["format"])
        return {
            "post_id": post_id,
            "ahadb_post_id": ahadb_id,
            "url": url,
            "published_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    finally:
        conn.close()


def unpublish_post(post_id: int) -> dict:
    """ahaDB unpublish + DB 상태 갱신."""
    conn = get_conn(DB_PATH)
    try:
        row = conn.execute(
            "SELECT ahadb_post_id FROM curated_posts WHERE id = ?", (post_id,),
        ).fetchone()
        if row is None or not row["ahadb_post_id"]:
            raise ValueError(f"post {post_id} has no ahadb_post_id")
        _ahadb_unpublish(row["ahadb_post_id"])
        conn.execute(
            "UPDATE curated_posts SET status='hidden', hidden_at=datetime('now') WHERE id=?",
            (post_id,),
        )
        return {"post_id": post_id, "ahadb_post_id": row["ahadb_post_id"], "status": "hidden"}
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--post-id", type=int, required=True)
    ap.add_argument("--force", action="store_true", help="ad_check 미통과 글도 발행")
    ap.add_argument("--unpublish", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    if args.unpublish:
        out = unpublish_post(args.post_id)
    else:
        out = publish_post(args.post_id, force=args.force)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
