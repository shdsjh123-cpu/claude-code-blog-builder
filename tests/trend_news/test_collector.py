"""L1: collector + gdrive_writer 단위 테스트.

Design Ref: §8.2 L1-4.
Plan SC: FR-04 (로컬+GDrive 동시 저장).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.trend_news import gdrive_writer


# ──────────────────────────────────────────────
# L1-4: GDrive 마운트 폴더 부재 시 None 반환 (raise 안 함)
# ──────────────────────────────────────────────
def test_l1_4_gdrive_unmount_returns_none(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """존재하지 않는 경로를 GDRIVE_BLOG_TREND_PATH로 셋팅 → write_keywords가 None 반환."""
    fake_path = tmp_path / "non" / "existent" / "blog-trend"
    monkeypatch.setenv("GDRIVE_BLOG_TREND_PATH", str(fake_path))

    assert not gdrive_writer.is_mounted()

    result = gdrive_writer.write_keywords("2026-05-09", {"hello": "world"})
    assert result is None, "Unmounted GDrive should return None, not raise"


# ──────────────────────────────────────────────
# L1-4b: GDrive 정상 쓰기 — tmp_path를 GDrive 마운트로 위장
# ──────────────────────────────────────────────
def test_l1_4b_gdrive_write_keywords_success(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """parent 디렉토리가 존재하면 (= 마운트됨) keywords.json 정상 저장."""
    # tmp_path 안에 가짜 GDrive 루트 만들기
    fake_root = tmp_path / "blog-trend"
    monkeypatch.setenv("GDRIVE_BLOG_TREND_PATH", str(fake_root))

    # parent (tmp_path) 는 존재 → mount 정상으로 인식되어야 함
    assert gdrive_writer.is_mounted()

    payload = {"date": "2026-05-09", "winner": {"keyword": "AI 반도체"}}
    result = gdrive_writer.write_keywords("2026-05-09", payload)

    assert result is not None
    assert result.exists()
    assert result.name == "keywords.json"
    saved = json.loads(result.read_text(encoding="utf-8"))
    assert saved["winner"]["keyword"] == "AI 반도체"


# ──────────────────────────────────────────────
# L1-4c: write_text_file 한글 파일명 안전 처리
# ──────────────────────────────────────────────
def test_l1_4c_write_text_file_korean_filename(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_root = tmp_path / "blog-trend"
    monkeypatch.setenv("GDRIVE_BLOG_TREND_PATH", str(fake_root))

    result = gdrive_writer.write_text_file(
        "2026-05-09",
        "AI 반도체 수출 규제.txt",
        "본문 내용 here",
    )
    assert result is not None
    assert result.exists()
    assert result.read_text(encoding="utf-8") == "본문 내용 here"


# ──────────────────────────────────────────────
# L1-4d: 위험한 파일명(`/`, `:`) 자동 치환
# ──────────────────────────────────────────────
def test_l1_4d_unsafe_filename_sanitized(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_root = tmp_path / "blog-trend"
    monkeypatch.setenv("GDRIVE_BLOG_TREND_PATH", str(fake_root))

    result = gdrive_writer.write_text_file(
        "2026-05-09",
        "AI/반도체:수출.txt",   # 슬래시·콜론 포함
        "test",
    )
    assert result is not None
    # macOS 호환 문자로 치환되었는지
    assert "/" not in result.name.replace("／", "")
    assert ":" not in result.name.replace("：", "")
