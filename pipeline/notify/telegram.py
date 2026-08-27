"""Telegram 알림 — 발행 직후 호출되는 'fire-and-forget' 클라이언트.

[🙈 비공개] 콜백 버튼 callback_data: "blog:hide:{post_id}"
↓ 봇 데몬(`bot/`)이 수신해서 ahadb_client.unpublish 호출.

CLI:
  python -m pipeline.notify.telegram --message "test"
  python -m pipeline.notify.telegram --post-id 123 --title "..." --url "..." --category it
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application

from pipeline.config import CATEGORY_LABELS, TG_CHAT_ID, TG_TOKEN

log = logging.getLogger("pipeline.notify.telegram")


def _build_message(post_id: int, title: str, url: str, category: str) -> str:
    label = CATEGORY_LABELS.get(category, category)
    return (
        f"📝 *새 글 발행*\n\n"
        f"*{title}*\n\n"
        f"📂 {label}\n"
        f"🔗 {url}\n"
        f"🆔 `{post_id}`"
    )


def _build_keyboard(post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🙈 비공개 처리", callback_data=f"blog:hide:{post_id}")]]
    )


async def _send_async(post_id: int | None, title: str, url: str, category: str,
                      raw_text: str | None = None) -> None:
    if not (TG_TOKEN and TG_CHAT_ID):
        raise RuntimeError("TG_TOKEN / TG_CHAT_ID missing in env")

    app = Application.builder().token(TG_TOKEN).build()
    bot = app.bot

    if raw_text is not None:
        await bot.send_message(chat_id=TG_CHAT_ID, text=raw_text)
        return

    text = _build_message(post_id or 0, title, url, category)
    keyboard = _build_keyboard(post_id) if post_id is not None else None
    await bot.send_message(
        chat_id=TG_CHAT_ID,
        text=text,
        parse_mode="Markdown",
        reply_markup=keyboard,
        disable_web_page_preview=False,
    )


def notify(post_id: int, title: str, url: str, category: str) -> None:
    """동기 진입점 — orchestrator.py 에서 호출."""
    asyncio.run(_send_async(post_id, title, url, category))


def alert(message: str) -> None:
    """장애·스킵 알림 (버튼 없음)."""
    asyncio.run(_send_async(None, "", "", "", raw_text=f"⚠️ {message}"))


def _cli() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--message", help="단순 문자열 알림")
    p.add_argument("--post-id", type=int)
    p.add_argument("--title")
    p.add_argument("--url")
    p.add_argument("--category", default="it")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")

    if args.message:
        alert(args.message)
    elif args.post_id and args.title and args.url:
        notify(args.post_id, args.title, args.url, args.category)
    else:
        p.error("Provide --message OR (--post-id --title --url)")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
