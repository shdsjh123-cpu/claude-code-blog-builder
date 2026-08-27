"""기존 v0 의 scripts/quality-check.js 결과를 파싱.

선택적 호출 — quality 실패해도 발행은 진행 (선-발행 정책).
실패 항목은 Telegram 알림에 한 줄로 첨부.
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

from pipeline.config import PROJECT_ROOT

log = logging.getLogger("pipeline.quality.gates")

QUALITY_SCRIPT = PROJECT_ROOT / "scripts" / "quality-check.js"


def run_quality_check(post_file: Path, keyword: str | None = None) -> dict:
    """node scripts/quality-check.js 실행. 리포트 JSON 반환.

    실패해도 raise 하지 않음 — 호출자가 dict 보고 판단.
    """
    if not QUALITY_SCRIPT.exists():
        log.warning("quality-check.js not found at %s — skip", QUALITY_SCRIPT)
        return {"skipped": True}

    cmd = ["node", str(QUALITY_SCRIPT), "--file", str(post_file)]
    if keyword:
        cmd += ["--keyword", keyword]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        log.info("quality-check exit=%d", proc.returncode)
    except Exception as e:
        log.warning("quality-check failed: %s", e)
        return {"skipped": True, "error": str(e)}

    report_path = post_file.parent / "quality-report.json"
    if report_path.exists():
        with report_path.open() as f:
            return json.load(f)
    return {"skipped": True, "stdout": proc.stdout[-500:]}


def warning_summary(report: dict) -> str:
    """리포트 → 한 줄 요약 (Telegram 첨부용)."""
    if report.get("skipped"):
        return "quality: skipped"
    results = report.get("results") or []
    fails = [r["name"] for r in results if not r.get("pass")]
    if not fails:
        return "quality: all passed"
    return f"quality: {len(fails)} warnings ({', '.join(fails)})"
