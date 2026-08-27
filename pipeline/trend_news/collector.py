"""M1 trend-collector — 매일 09:00 KST 자동 실행.

Design Ref: §2.1 Component Diagram (M1), §11.1 File Structure.
Plan SC: FR-01 (launchd 09:00), FR-02 (전체 1위), FR-03 (7일 블랙리스트), FR-04 (로컬+GDrive 동시 저장).

오케스트레이션 책임:
1. 3 소스 fetcher 호출 (실패 → 빈 리스트, 다른 소스에서 메꿈)
2. select_top_overall() 호출 (블랙리스트 적용)
3. 로컬 + GDrive 동시 저장
4. 실패 시 Telegram 알림 (best-effort)
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pipeline.config import OUTPUT_DIR
from pipeline.trend_news import gdrive_writer
from pipeline.trend_news.aggregate import select_top_overall
from pipeline.trend_news.exceptions import NoValidKeywordsError, TrendNewsError
from pipeline.trend_news.types import (
    TrendCollectionResult,
    TrendKeyword,
)
from pipeline.trend_scraper import (
    google_trends,
    naver_trends,
    nate_realtime,
    news_main,
)

log = logging.getLogger("trend_news.collector")

# 7일 슬라이딩 윈도우 (Plan §11 Q4 default)
BLACKLIST_DAYS = 7


def _local_output_dir(date: str) -> Path:
    folder = OUTPUT_DIR / "trend-news" / date
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _load_recent_keywords(days: int = BLACKLIST_DAYS) -> list[str]:
    """최근 N일 raw.json 들의 winner 키워드 모음 (블랙리스트 입력)."""
    base = OUTPUT_DIR / "trend-news"
    if not base.exists():
        return []

    today = datetime.now().date()
    blacklist: list[str] = []
    for child in sorted(base.iterdir(), reverse=True):
        if not child.is_dir():
            continue
        try:
            d = datetime.strptime(child.name, "%Y-%m-%d").date()
        except ValueError:
            continue
        delta_days = (today - d).days
        if delta_days < 0 or delta_days > days:
            continue
        raw = child / "raw.json"
        if not raw.exists():
            continue
        try:
            data = json.loads(raw.read_text(encoding="utf-8"))
            winner_kw = (data.get("winner") or {}).get("keyword")
            if winner_kw:
                blacklist.append(winner_kw)
        except (json.JSONDecodeError, OSError) as e:
            log.warning("Failed to read %s: %s", raw, e)

    log.info("Loaded %d blacklist keywords from last %d days", len(blacklist), days)
    return blacklist


def _gather_raw_items() -> tuple[list[dict[str, Any]], list[str]]:
    """3 소스 fetcher 호출. 실패한 소스 이름 리스트도 반환."""
    raw_items: list[dict[str, Any]] = []
    failed_sources: list[str] = []
    fetched_at = datetime.now(timezone.utc).isoformat()

    fetchers = (
        ("google_trends", google_trends.fetch),
        ("naver_datalab", naver_trends.fetch),
        ("nate_realtime", nate_realtime.fetch),  # ⭐ v1.1.1 추가 — google/naver 깨진 후 백업
        ("news_main", news_main.fetch),
    )

    for name, fetcher in fetchers:
        try:
            items = fetcher()
            for it in items:
                it.setdefault("fetched_at", fetched_at)
            raw_items.extend(items)
            log.info("%s returned %d items", name, len(items))
            if not items:
                failed_sources.append(f"{name}(empty)")
        except Exception as e:
            log.warning("%s fetch failed: %s", name, e)
            failed_sources.append(f"{name}({type(e).__name__})")

    return raw_items, failed_sources


def run(date: str | None = None, *, dry_run: bool = False) -> TrendCollectionResult:
    """M1 메인 진입점.

    Args:
        date: YYYY-MM-DD (생략 시 today KST).
        dry_run: True면 파일 저장 생략 (테스트/검증용).

    Returns:
        TrendCollectionResult — winner + top10 + raw_excerpt.

    Raises:
        NoValidKeywordsError: 블랙리스트 적용 후 후보 0.
    """
    date = date or datetime.now().strftime("%Y-%m-%d")
    log.info("=== M1 trend-collector start: %s (dry_run=%s) ===", date, dry_run)

    # 1) 3 소스 수집
    raw_items, failed_sources = _gather_raw_items()
    if not raw_items:
        raise NoValidKeywordsError(
            f"All 3 sources returned empty. failed={failed_sources}"
        )

    # 2) 블랙리스트 로드 + Top10 선정
    blacklist = _load_recent_keywords()
    top10: list[TrendKeyword] = select_top_overall(
        raw_items=raw_items,
        blacklist=blacklist,
        top_n=10,
    )
    if not top10:
        raise NoValidKeywordsError("select_top_overall returned empty")

    winner = top10[0]
    winner.selected_at = datetime.now(timezone.utc).isoformat()
    log.info(
        "Winner: %r (score=%.4f, sources=%d)",
        winner.keyword,
        winner.score,
        len(winner.sources),
    )

    # 3) raw_excerpt: 각 소스에서 상위 5개씩만 (디버깅·재현성)
    raw_excerpt: dict[str, list[dict[str, Any]]] = {}
    for it in raw_items:
        src = it.get("source", "unknown")
        raw_excerpt.setdefault(src, [])
        if len(raw_excerpt[src]) < 5:
            raw_excerpt[src].append(it)

    result = TrendCollectionResult(
        date=date,
        winner=winner,
        top10=top10,
        raw_excerpt=raw_excerpt,
        fallback_used=failed_sources,
    )

    # 4) 저장 (dry_run 이면 생략)
    if not dry_run:
        local_path = _local_output_dir(date) / "raw.json"
        local_path.write_text(
            json.dumps(result.to_dict(), ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        log.info("Wrote local: %s", local_path)

        # GDrive (best-effort, unmount 시 경고만)
        gdrive_path = gdrive_writer.write_keywords(date, result.to_dict())
        if gdrive_path:
            log.info("Wrote GDrive: %s", gdrive_path)
        else:
            log.warning("GDrive write skipped (unmount or error)")

    log.info("=== M1 trend-collector done ===")
    return result


def _cli() -> int:
    p = argparse.ArgumentParser(
        description="M1 trend-collector — 매일 09:00 KST 트렌드 1위 키워드 수집"
    )
    p.add_argument("--date", default=None, help="YYYY-MM-DD (기본: today)")
    p.add_argument("--dry-run", action="store_true", help="파일 저장 생략")
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s [%(name)s] %(levelname)s — %(message)s",
    )

    try:
        result = run(date=args.date, dry_run=args.dry_run)
    except TrendNewsError as e:
        log.error("[%s] %s", e.code, e)
        return 1

    if args.dry_run:
        json.dump(result.to_dict(), sys.stdout, ensure_ascii=False, indent=2, default=str)
        sys.stdout.write("\n")
    else:
        print(f"✅ Winner: {result.winner.keyword!r} (score={result.winner.score:.4f})")
        print(f"   Sources: {[s.name for s in result.winner.sources]}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
