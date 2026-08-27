"""M3 clean-saver 오케스트레이션.

Design Ref: §2.1 Component Diagram (M3), §11.1 File Structure.
Plan SC: FR-09 (출처 흔적 정제), FR-10 (GDrive 4파일), FR-11 (이미지 프롬프트 텍스트).

오케스트레이션:
1. WriterPipelineOutput 받음 (M2 산출물)
2. cleaner.clean_traces() 로 본문 정제
3. image_prompts.extract_image_prompts() 로 1:1 프롬프트 3종 추출
4. CleanedArticle 생성
5. 로컬 (output/trend-news/<date>/) + GDrive (~/Library/CloudStorage/.../blog-trend/<date>/) 4파일 동시 저장
   - <제목>.txt: 정제 본문 (frontmatter 미포함, 마커 그대로)
   - <제목>_썸네일_프롬프트.txt: 썸네일 프롬프트
   - <제목>_본문이미지_프롬프트.txt: visual_1 + visual_2 (--- 구분)
   - <제목>_meta.json: 전체 메타데이터 (CleanedArticle.to_dict)
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from dataclasses import asdict

from pipeline.config import OUTPUT_DIR
from pipeline.trend_news import cleaner, gdrive_writer, image_prompts
from pipeline.trend_news.types import (
    CleanedArticle,
    NewsArticleDraft,
    WriterPipelineOutput,
)

log = logging.getLogger("trend_news.m3_pipeline")

# ──────────────────────────────────────────────
# Helper
# ──────────────────────────────────────────────

def _safe_filename(title: str, max_len: int = 80) -> str:
    """파일명 안전 처리 — 슬래시·콜론·따옴표·말줄임표 등 제거 + 길이 제한.

    macOS 호환 (HFS+ / APFS): `/`, `:` 만 금지. 보너스로 따옴표·꺽쇠 제거.
    """
    # 마크다운 헤더 prefix `#` 제거
    cleaned = re.sub(r"^#+\s*", "", title.strip())
    # 위험 문자 치환
    cleaned = cleaned.replace("/", "／").replace(":", "：")
    # 따옴표·꺽쇠 제거
    cleaned = re.sub(r"[\"\'<>|?*]", "", cleaned)
    # 줄바꿈 제거
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # 길이 제한
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip()
    return cleaned or "untitled"


def _local_dir(date: str) -> Path:
    folder = OUTPUT_DIR / "trend-news" / date
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# ──────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────

def run(
    writer_output: WriterPipelineOutput,
    *,
    date: str | None = None,
    keyword: str | None = None,
) -> CleanedArticle:
    """M3 메인. WriterPipelineOutput → CleanedArticle (저장 후 반환).

    Args:
        writer_output: M2 결과
        date: YYYY-MM-DD (생략 시 today)
        keyword: 트렌드 키워드 (writer_output.draft.keyword 사용 가능)

    Returns:
        CleanedArticle (gdrive_paths 채워진 상태)
    """
    date = date or datetime.now().strftime("%Y-%m-%d")
    keyword = keyword or writer_output.draft.keyword
    draft = writer_output.draft

    log.info("=== M3 clean-saver start: date=%s keyword=%r ===", date, keyword)

    # 1) 정제
    cleaned_body = cleaner.clean_traces(writer_output.final_md)

    # 2) 이미지 프롬프트 추출 (정제 전 원본에서 — 마커가 정제로 사라지지 않음)
    prompts = image_prompts.extract_image_prompts(writer_output.final_md)

    # 3) 파일명 / 경로
    safe_title = _safe_filename(draft.title)
    body_filename = f"{safe_title}.txt"
    thumb_filename = f"{safe_title}_썸네일_프롬프트.txt"
    visual_filename = f"{safe_title}_본문이미지_프롬프트.txt"
    meta_filename = f"{safe_title}_meta.json"

    # 4) 본문 텍스트 (제목 + 빈줄 + 날짜 + 빈줄 + 본문)
    body_text = (
        f"{draft.title}\n\n"
        f"{date}\n\n"
        f"{cleaned_body}\n"
    )

    # 5) 썸네일 프롬프트 텍스트 (제목 + 프롬프트)
    thumb_text = (
        f"{draft.title}\n\n"
        f"썸네일 (1:1):\n{prompts.thumbnail}\n"
    )

    # 6) 본문 이미지 프롬프트 (visual_1 + visual_2)
    visual_text = (
        f"{draft.title}\n\n"
        f"본문 시각화 1 (1:1):\n{prompts.visual_1}\n\n"
        f"---\n\n"
        f"본문 시각화 2 (1:1):\n{prompts.visual_2}\n"
    )

    # 7) 로컬 저장
    local = _local_dir(date)
    local_paths = {
        "body": local / body_filename,
        "thumb_prompt": local / thumb_filename,
        "visual_prompts": local / visual_filename,
    }
    local_paths["body"].write_text(body_text, encoding="utf-8")
    local_paths["thumb_prompt"].write_text(thumb_text, encoding="utf-8")
    local_paths["visual_prompts"].write_text(visual_text, encoding="utf-8")
    log.info("Local saved: %s", local)

    # 8) GDrive 저장 (best-effort)
    gdrive_paths: dict[str, str] = {}
    saved_body = gdrive_writer.write_text_file(date, body_filename, body_text)
    saved_thumb = gdrive_writer.write_text_file(date, thumb_filename, thumb_text)
    saved_visual = gdrive_writer.write_text_file(date, visual_filename, visual_text)
    if saved_body:
        gdrive_paths["body"] = str(saved_body)
    if saved_thumb:
        gdrive_paths["thumb_prompt"] = str(saved_thumb)
    if saved_visual:
        gdrive_paths["visual_prompts"] = str(saved_visual)

    # 9) CleanedArticle 객체
    article = CleanedArticle(
        title=draft.title,
        body_clean=cleaned_body,
        date=date,
        keyword=keyword,
        image_prompts=prompts,
        gdrive_paths=gdrive_paths,
        ahadb_post_id=None,
        ahadb_slug=None,
    )

    # 10) meta.json (로컬 + GDrive)
    meta_local = local / meta_filename
    meta_local.write_text(
        json.dumps(asdict(article), ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    saved_meta = gdrive_writer.write_text_file(
        date,
        meta_filename,
        json.dumps(asdict(article), ensure_ascii=False, indent=2, default=str),
    )
    if saved_meta:
        gdrive_paths["meta"] = str(saved_meta)
    article.gdrive_paths = gdrive_paths

    log.info(
        "=== M3 done: local=%s gdrive_paths=%d ===",
        local,
        len(gdrive_paths),
    )
    return article
