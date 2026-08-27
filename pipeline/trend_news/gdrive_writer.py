"""Google Drive 마운트 폴더 쓰기.

Design Ref: §2.1 Component Diagram (M1 → GDrive cp), §6.1 M3_GDRIVE_NOT_MOUNTED.
Plan SC: FR-04 (GDrive 동시 저장), FR-10 (GDrive 4파일).

iCloud symlink 절대 금지 — 사용자 전역 CLAUDE.md §맥 저장소 비서 정책.
GDrive는 마운트된 일반 폴더이므로 단순 cp 사용 가능.

unmount 상태에서도 raise 안 함 (경고만). 메인 흐름이 GDrive 의존 X.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

log = logging.getLogger("trend_news.gdrive_writer")

# 기본 마운트 경로 (env 없으면 fallback). 사용자 전역 CLAUDE.md 의 인덱스 따름.
_DEFAULT_GDRIVE_PATH = (
    "/Users/harvester/Library/CloudStorage/GoogleDrive-kakaiuina@gmail.com/"
    "내 드라이브/0. 구글드라이브 클로드코드/blog-trend"
)


def _gdrive_root() -> Path:
    """env GDRIVE_BLOG_TREND_PATH 우선, 없으면 기본 경로."""
    return Path(os.getenv("GDRIVE_BLOG_TREND_PATH", _DEFAULT_GDRIVE_PATH))


def is_mounted() -> bool:
    """마운트 폴더의 부모 디렉토리(`내 드라이브`)가 접근 가능한지 점검."""
    root = _gdrive_root()
    parent = root.parent
    try:
        return parent.exists() and parent.is_dir()
    except (OSError, PermissionError) as e:
        log.warning("GDrive mount check failed: %s", e)
        return False


def ensure_date_dir(date: str) -> Path | None:
    """`<root>/<date>/` 폴더 생성. unmount 시 None 반환 (경고만)."""
    if not is_mounted():
        log.warning(
            "GDrive not mounted at %s — skipping GDrive write (local save still works)",
            _gdrive_root().parent,
        )
        return None

    target = _gdrive_root() / date
    try:
        target.mkdir(parents=True, exist_ok=True)
    except (OSError, PermissionError) as e:
        log.warning("Cannot create GDrive date folder %s: %s", target, e)
        return None
    return target


def write_keywords(date: str, payload: dict[str, Any]) -> Path | None:
    """`<root>/<date>/keywords.json` 저장. unmount 시 None.

    Args:
        date: YYYY-MM-DD
        payload: TrendCollectionResult.to_dict() 결과 (또는 임의 dict)

    Returns:
        저장된 파일 경로 또는 None (unmount).
    """
    folder = ensure_date_dir(date)
    if folder is None:
        return None
    path = folder / "keywords.json"
    try:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log.info("Wrote keywords to GDrive: %s", path)
        return path
    except (OSError, PermissionError) as e:
        log.warning("GDrive write failed for %s: %s", path, e)
        return None


def write_text_file(date: str, filename: str, content: str) -> Path | None:
    """`<root>/<date>/<filename>` 저장. M3 에서 본문/프롬프트 .txt 저장에 사용.

    Args:
        date: YYYY-MM-DD
        filename: 파일명 (예: "AI 반도체 수출 규제.txt")
        content: 파일 내용

    Returns:
        저장된 경로 또는 None (unmount).
    """
    folder = ensure_date_dir(date)
    if folder is None:
        return None
    # 파일명 안전 처리: 슬래시·콜론 제거 (macOS 호환)
    safe_name = filename.replace("/", "／").replace(":", "：")
    path = folder / safe_name
    try:
        path.write_text(content, encoding="utf-8")
        log.info("Wrote text file to GDrive: %s", path)
        return path
    except (OSError, PermissionError) as e:
        log.warning("GDrive write failed for %s: %s", path, e)
        return None


def write_meta(date: str, meta: object) -> Path | None:
    """`<root>/<date>/meta.json` 저장 (CleanedArticle 등 dataclass도 가능)."""
    payload = asdict(meta) if hasattr(meta, "__dataclass_fields__") else meta
    folder = ensure_date_dir(date)
    if folder is None:
        return None
    path = folder / "meta.json"
    try:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        log.info("Wrote meta to GDrive: %s", path)
        return path
    except (OSError, PermissionError) as e:
        log.warning("GDrive meta write failed for %s: %s", path, e)
        return None
