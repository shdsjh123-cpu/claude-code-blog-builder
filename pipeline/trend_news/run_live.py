"""v1.1.1 라이브 단편 실행 — M2 → M3 → preview HTML.

operations doc §2 워크플로우의 M2 이후 부분만 분리 실행.
M1(collector)은 이미 캐시(output/trend-news/<date>/raw.json)가 있으면 거기서 winner 키워드를 읽고,
없으면 collector를 호출.

CLI:
  python -m pipeline.trend_news.run_live              # 오늘 winner 키워드 사용
  python -m pipeline.trend_news.run_live --date 2026-05-09  # 캐시된 날짜
  python -m pipeline.trend_news.run_live --keyword "직접 키워드"  # 키워드 강제
  python -m pipeline.trend_news.run_live --no-open       # 브라우저 자동 open 끄기

Plan: operations doc §8 Option B.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime

from pipeline.config import OUTPUT_DIR
from pipeline.trend_news import m3_pipeline, preview_html, writer
from pipeline.trend_news.exceptions import TrendNewsError

log = logging.getLogger("trend_news.run_live")


def _read_cached_winner(date: str) -> str | None:
    """output/trend-news/<date>/raw.json 에서 winner 키워드 읽기."""
    raw_path = OUTPUT_DIR / "trend-news" / date / "raw.json"
    if not raw_path.exists():
        return None
    try:
        data = json.loads(raw_path.read_text(encoding="utf-8"))
        return data.get("winner", {}).get("keyword")
    except (json.JSONDecodeError, OSError) as e:
        log.warning("Failed to read cached winner from %s: %s", raw_path, e)
        return None


async def _run(keyword: str, date: str, *, open_browser: bool, notify: bool) -> int:
    log.info("=== M2 writer start: keyword=%r ===", keyword)
    try:
        m2_out = await writer.run_pipeline(keyword, max_retry=1)
    except TrendNewsError as e:
        log.error("[%s] M2 failed: %s", e.code, e)
        return 1

    log.info(
        "M2 result: title=%r, word_count=%d, all_passed=%s",
        m2_out.draft.title,
        m2_out.draft.word_count,
        m2_out.all_passed,
    )
    for r in m2_out.reviews:
        log.info(
            "  - %s: passed=%s%s",
            r.reviewer,
            r.passed,
            f" score={r.score:.2f}" if r.score is not None else "",
        )

    log.info("=== M3 clean-saver start ===")
    article = m3_pipeline.run(m2_out, date=date, keyword=keyword)
    log.info(
        "M3 result: cleaned=%d chars, gdrive_paths=%s",
        len(article.body_clean),
        list(article.gdrive_paths.keys()) if article.gdrive_paths else "(empty)",
    )

    log.info("=== M3.5 preview HTML start ===")
    preview_dir = OUTPUT_DIR / "trend-news" / date
    preview_path = preview_html.write_and_open(
        article,
        preview_dir,
        reviews=m2_out.reviews,
        open_browser=open_browser,
        notify=notify,
    )

    print()
    print(f"  ✅ Title: {article.title}")
    print(f"  📊 Reviews: {sum(1 for r in m2_out.reviews if r.passed)}/{len(m2_out.reviews)} passed")
    print(f"  📂 Local: {preview_dir}")
    print(f"  🌐 Preview: {preview_path}")
    print()
    return 0


def _cli() -> int:
    p = argparse.ArgumentParser(description="trend-news v1.1.1 live run (M2 → M3 → preview)")
    p.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    p.add_argument("--keyword", default=None, help="키워드 강제 지정 (생략 시 캐시 winner)")
    p.add_argument("--no-open", dest="open_browser", action="store_false")
    p.add_argument("--no-notify", dest="notify", action="store_false")
    p.add_argument("--verbose", "-v", action="store_true")
    p.set_defaults(open_browser=True, notify=True)
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s [%(name)s] %(levelname)s — %(message)s",
    )

    date = args.date or datetime.now().strftime("%Y-%m-%d")
    keyword = args.keyword or _read_cached_winner(date)

    if not keyword:
        # fallback: 어제 캐시 시도
        for offset_days in range(1, 4):
            from datetime import timedelta
            try_date = (datetime.now() - timedelta(days=offset_days)).strftime("%Y-%m-%d")
            kw = _read_cached_winner(try_date)
            if kw:
                print(f"⚠️  오늘({date}) raw.json 없음 — {try_date} 캐시 winner 사용: {kw!r}")
                keyword = kw
                date = try_date
                break

    if not keyword:
        print(
            "❌ 키워드를 결정할 수 없습니다. --keyword 로 직접 지정하거나 collector 먼저 실행:\n"
            "   python -m pipeline.trend_news.collector",
            file=sys.stderr,
        )
        return 2

    return asyncio.run(
        _run(
            keyword,
            date,
            open_browser=args.open_browser,
            notify=args.notify,
        )
    )


if __name__ == "__main__":
    sys.exit(_cli())
