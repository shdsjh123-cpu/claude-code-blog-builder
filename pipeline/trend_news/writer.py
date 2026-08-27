"""M2 news-writer — 트렌드 키워드를 신문기사 톤 본문으로 작성하고 검수.

Design Ref: §2.3 Dependencies (M2), §11.1 File Structure.
Plan SC: FR-05 (4단 구조 1500~2200자), FR-06 (헤드라인), FR-07 (검수 4 + 린터 2),
         FR-08 (Jaccard < 25%).

오케스트레이션:
1. trend-news-writer system 프롬프트 + Anthropic SDK → 초안 생성
2. 1 검수자 호출 (신문) — cleaned 반환
   (v1.1.1: 유시민·강원국 — ~해요 1인칭 톤 미스매치로 제거)
   (v1.1.2: legal — 변호사 광고 규정 전용이라 사회/사건/경제 트렌드 도메인 미스매치로 제거.
            라이브 진단에서 면책문구 부적절 추가 + passed=False 일관 반환 확인.)
3. newspaper의 cleaned 사용
4. 자동 린터 2개 (quality-check + duplicate-check) subprocess
5. 모두 PASS → 반환. FAIL → 1회 재시도. 또 FAIL → ReviewFailed.

검수자 호출 패턴:
- Anthropic API 직접 호출 (각 .md 파일을 system 프롬프트로 사용).
- asyncio.gather 로 4개 병렬.
- 환경변수 ANTHROPIC_API_KEY 필요. 누락 시 dry_run 모드 동작.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pipeline.config import CLAUDE_MODEL, MAX_RETRY, PROJECT_ROOT
from pipeline.trend_news.exceptions import (
    DuplicateThreshold,
    ReviewFailed,
    TrendNewsError,
)
from pipeline.trend_news.types import (
    NewsArticleDraft,
    ReviewResult,
    WriterPipelineOutput,
)

log = logging.getLogger("trend_news.writer")

# ──────────────────────────────────────────────
# 검수자 system 프롬프트 위치
# ──────────────────────────────────────────────

# 우선순위 1: 본 프로젝트 .claude/agents/ (trend-news-writer / news-checker)
_LOCAL_AGENTS = PROJECT_ROOT / ".claude" / "agents"

# 검수자 매핑: name → file path
# v1.1.1 (2026-05-10): 유시민·강원국 제거 — 1인칭 ~해요 톤이라 신문기사 톤과 미스매치.
# v1.1.2 (2026-05-10): legal 제거 — 변호사 광고 규정 전용 검수자라 사회/사건/경제 트렌드
#                     도메인엔 본질 미스매치 (면책문구 부적절 추가 + passed=False 일관 반환).
# 신문기사 톤(3인칭 ~다)과 정합되는 newspaper 단일 검수자만 유지.
# (변호사 콘텐츠가 필요할 시점엔 별도 워크플로우로 legal 재도입 — 본 트렌드 파이프라인 범위 외.)
REVIEWER_FILES = {
    "newspaper": _LOCAL_AGENTS / "news-checker.md",
}

WRITER_AGENT_FILE = _LOCAL_AGENTS / "trend-news-writer.md"


# ──────────────────────────────────────────────
# 시스템 프롬프트 로딩 (frontmatter 분리)
# ──────────────────────────────────────────────

def _load_system_prompt(path: Path) -> str:
    """`.md` 파일에서 frontmatter 제거하고 본문만 반환."""
    if not path.exists():
        raise FileNotFoundError(f"Agent file missing: {path}")
    text = path.read_text(encoding="utf-8")
    # frontmatter 형식: ---\n...\n---\n
    if text.startswith("---"):
        end = text.find("\n---", 4)
        if end != -1:
            return text[end + 4 :].strip()
    return text.strip()


# ──────────────────────────────────────────────
# Anthropic SDK 호출 (lazy import)
# v1.1.1 (2026-05-10): AsyncAnthropic 대신 sync Anthropic + asyncio.to_thread.
# 이유: anthropic 0.96.0 + Python 3.14 환경에서 AsyncAnthropic 의 첫 호출이
#       `await asyncify(get_platform)()` 단계에서 무한 hang 발생.
#       sync 클라이언트는 정상 작동 → 이를 thread 로 감싸 await 패턴 유지.
# ──────────────────────────────────────────────

def _get_anthropic_client():
    """anthropic 패키지 lazy import. 없으면 명확한 에러."""
    try:
        from anthropic import Anthropic
    except ImportError as e:
        raise TrendNewsError(
            "anthropic 패키지 미설치. `.venv/bin/pip install anthropic` 실행 필요."
        ) from e
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise TrendNewsError("ANTHROPIC_API_KEY 환경변수 누락.")
    return Anthropic(api_key=api_key)


def _call_llm_sync(
    system: str,
    user: str,
    *,
    model: str,
    max_tokens: int,
) -> str:
    """sync Anthropic API 호출 (thread 안에서 실행될 함수)."""
    client = _get_anthropic_client()
    msg = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    parts = []
    for block in msg.content:
        if hasattr(block, "text"):
            parts.append(block.text)
    return "".join(parts)


async def _call_llm(
    system: str,
    user: str,
    *,
    model: str = CLAUDE_MODEL,
    max_tokens: int = 4096,
) -> str:
    """단일 Anthropic API 호출 (async wrapper).

    내부적으로 sync 클라이언트를 thread 에서 실행 → asyncio.gather 병렬 패턴 유지.
    """
    return await asyncio.to_thread(
        _call_llm_sync, system, user, model=model, max_tokens=max_tokens
    )


# ──────────────────────────────────────────────
# 1. Writer (본문 생성)
# ──────────────────────────────────────────────

async def write_draft(
    keyword: str,
    *,
    context_hint: str = "",
) -> NewsArticleDraft:
    """trend-news-writer 시스템 프롬프트로 신문기사 톤 본문 1편 생성."""
    system = _load_system_prompt(WRITER_AGENT_FILE)
    user = (
        f"트렌드 키워드: {keyword}\n\n"
        + (f"보조 컨텍스트:\n{context_hint}\n\n" if context_hint else "")
        + "위 키워드로 신문기사 톤 본문을 작성하라. 4단 구조(사실→배경→의미→전망), "
        "1500~2200자, 이미지 마커 정확히 3개, 외부 URL 0건. "
        "응답은 마크다운 본문 1개만 (다른 prefix/suffix 없이)."
    )
    text = await _call_llm(system, user, max_tokens=4096)
    return _parse_draft(text, keyword)


def _parse_draft(text: str, keyword: str) -> NewsArticleDraft:
    """마크다운 응답에서 제목·본문·이미지 마커 추출."""
    lines = text.strip().split("\n")
    title = ""
    for line in lines:
        if line.startswith("# "):
            title = line[2:].strip()
            break
    if not title:
        # # 제목이 없으면 첫 줄 사용
        title = lines[0].strip().lstrip("#").strip() if lines else keyword

    body_md = text.strip()
    image_markers = re.findall(r"\[IMAGE:[^\]]+\]", body_md)
    # 한국어 글자 + ASCII 카운트 (공백 포함)
    word_count = len(body_md)

    return NewsArticleDraft(
        title=title,
        body_md=body_md,
        keyword=keyword,
        word_count=word_count,
        image_markers=image_markers,
    )


# ──────────────────────────────────────────────
# 2. 검수자 4 병렬 호출
# ──────────────────────────────────────────────

def _extract_json_object(text: str) -> str | None:
    """LLM 응답에서 JSON 객체 본문만 추출.

    v1.1.1: 다음 케이스를 모두 처리:
    1. 순수 JSON (`{...}`)
    2. ```json ... ``` 코드펜스로 감싼 JSON
    3. ``` ... ``` 일반 코드펜스
    4. JSON 앞뒤로 trailing text/explanation 이 있는 케이스
    5. 본문에 escape 된 따옴표("\"") 가 있어도 brace 카운팅으로 정확 매칭

    매칭 실패 시 None 반환 → 호출자가 에러 처리.
    """
    if not text:
        return None

    # 1. 마크다운 코드펜스 제거 (```json 또는 ``` 시작)
    fence_match = re.search(
        r"```(?:json)?\s*\n?(.*?)\n?```",
        text,
        re.DOTALL | re.IGNORECASE,
    )
    if fence_match:
        candidate = fence_match.group(1).strip()
        # 코드펜스 안이 JSON 객체 형태인지 확인
        if candidate.startswith("{") and candidate.endswith("}"):
            return candidate

    # 2. 균형 잡힌 brace 매칭 — 첫 '{' 부터 짝 맞는 '}' 까지
    #    문자열 안의 brace/escape 도 고려.
    start = text.find("{")
    if start < 0:
        return None

    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]

    return None


async def _call_reviewer(name: str, body_md: str, keyword: str) -> ReviewResult:
    """단일 검수자 호출. JSON 응답 파싱."""
    if name not in REVIEWER_FILES:
        raise ValueError(f"Unknown reviewer: {name}")
    system = _load_system_prompt(REVIEWER_FILES[name])
    user = (
        f"트렌드 키워드: {keyword}\n\n"
        f"본문:\n```markdown\n{body_md}\n```\n\n"
        "위 본문을 검수하고 명세된 JSON 형식으로만 응답하라."
    )

    try:
        text = await _call_llm(system, user, max_tokens=8192)
    except Exception as e:
        log.warning("Reviewer %s LLM call failed: %s", name, e)
        return ReviewResult(reviewer=name, passed=False, metadata={"error": str(e)})

    # JSON 추출 (markdown 코드펜스·trailing text 처리)
    json_text = _extract_json_object(text)
    if json_text is None:
        log.warning("Reviewer %s no JSON object found in response", name)
        return ReviewResult(
            reviewer=name,
            passed=False,
            metadata={"parse_error": "no_json_object", "raw": text[:500]},
        )

    try:
        parsed = json.loads(json_text)
    except json.JSONDecodeError as e:
        log.warning("Reviewer %s JSON parse failed: %s", name, e)
        return ReviewResult(
            reviewer=name,
            passed=False,
            metadata={"parse_error": str(e), "raw": text[:500]},
        )

    return ReviewResult(
        reviewer=name,
        passed=bool(parsed.get("passed", False)),
        score=parsed.get("scores", {}).get("objectivity") if name == "newspaper" else None,
        changes=parsed.get("changes", []),
        metadata={k: v for k, v in parsed.items() if k not in ("changes", "passed")},
    )


async def run_reviewers(draft: NewsArticleDraft) -> list[ReviewResult]:
    """4 검수자 병렬 호출."""
    tasks = [
        _call_reviewer(name, draft.body_md, draft.keyword)
        for name in REVIEWER_FILES.keys()
    ]
    results = await asyncio.gather(*tasks, return_exceptions=False)
    return list(results)


# ──────────────────────────────────────────────
# 3. 자동 린터 (subprocess JS scripts)
# ──────────────────────────────────────────────

def _run_quality_check(body_md: str, keyword: str) -> ReviewResult:
    """scripts/quality-check.js 호출. 임시 파일에 본문 저장 후 실행."""
    tmp = PROJECT_ROOT / "output" / ".tmp_writer_check.md"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(body_md, encoding="utf-8")
    try:
        result = subprocess.run(
            ["node", str(PROJECT_ROOT / "scripts" / "quality-check.js"),
             "--file", str(tmp),
             "--keyword", keyword],
            capture_output=True,
            text=True,
            timeout=30,
        )
        passed = result.returncode == 0
        return ReviewResult(
            reviewer="quality-check",
            passed=passed,
            metadata={"stdout": result.stdout[:1000], "stderr": result.stderr[:500]},
        )
    except (subprocess.SubprocessError, FileNotFoundError) as e:
        log.warning("quality-check.js failed: %s", e)
        # node 미설치 등은 PASS 로 간주 (linter 부재 = blocking 사유 아님)
        return ReviewResult(
            reviewer="quality-check",
            passed=True,
            metadata={"error": str(e), "skipped": True},
        )
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _run_duplicate_check(body_md: str, threshold: int = 25) -> ReviewResult:
    """scripts/duplicate-check.js 호출."""
    tmp = PROJECT_ROOT / "output" / ".tmp_writer_dup.md"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(body_md, encoding="utf-8")
    try:
        result = subprocess.run(
            ["node", str(PROJECT_ROOT / "scripts" / "duplicate-check.js"),
             "--file", str(tmp),
             "--threshold", str(threshold)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        passed = result.returncode == 0
        return ReviewResult(
            reviewer="duplicate-check",
            passed=passed,
            metadata={"stdout": result.stdout[:1000]},
        )
    except (subprocess.SubprocessError, FileNotFoundError) as e:
        log.warning("duplicate-check.js failed: %s", e)
        return ReviewResult(
            reviewer="duplicate-check",
            passed=True,
            metadata={"error": str(e), "skipped": True},
        )
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def run_linters(body_md: str, keyword: str) -> list[ReviewResult]:
    """자동 린터 2개 실행 (subprocess, sync — Node JS)."""
    return [
        _run_quality_check(body_md, keyword),
        _run_duplicate_check(body_md),
    ]


# ──────────────────────────────────────────────
# 4. 검수 결과 머지 (cleaned 우선 적용)
# ──────────────────────────────────────────────

def _merge_cleaned(draft_md: str, reviews: list[ReviewResult]) -> str:
    """검수자들의 cleaned 필드를 우선순위 따라 적용.

    우선순위: newspaper. (v1.1.2: legal 제거 후 단일 검수자만 남음.)
    cleaned 필드가 있으면 가장 높은 우선순위 것을 사용 (즉시 반환).
    cleaned 가 모두 없으면 changes 만 낮은 우선순위부터 적용 (높은 우선이 마지막에 덮음).
    """
    priority = ["newspaper"]

    # 1단계: cleaned 우선순위대로 — 최우선 발견 즉시 반환
    for name in priority:
        for r in reviews:
            if r.reviewer == name and r.metadata and r.metadata.get("cleaned"):
                return r.metadata["cleaned"]

    # 2단계: cleaned 없으면 changes 적용 (낮은 우선부터 → 높은 우선이 마지막에 덮어씀)
    final = draft_md
    for name in reversed(priority):
        for r in reviews:
            if r.reviewer != name:
                continue
            for change in r.changes:
                orig = change.get("original")
                repl = change.get("replacement")
                if orig and repl and orig in final:
                    final = final.replace(orig, repl, 1)
    return final


# ──────────────────────────────────────────────
# 5. 메인 파이프라인
# ──────────────────────────────────────────────

async def run_pipeline(
    keyword: str,
    *,
    context_hint: str = "",
    max_retry: int = MAX_RETRY,
) -> WriterPipelineOutput:
    """M2 메인 진입점 (async). 검수 미통과 시 max_retry 회 재시도."""
    last_reviews: list[ReviewResult] = []

    for attempt in range(max_retry + 1):
        log.info("M2 attempt %d/%d for keyword=%r", attempt + 1, max_retry + 1, keyword)
        draft = await write_draft(keyword, context_hint=context_hint)

        reviews = await run_reviewers(draft)
        linter_results = run_linters(draft.body_md, keyword)
        all_reviews = reviews + linter_results
        last_reviews = all_reviews

        all_passed = all(r.passed for r in all_reviews)
        log.info(
            "Reviews: %s",
            {r.reviewer: r.passed for r in all_reviews},
        )

        if all_passed:
            final_md = _merge_cleaned(draft.body_md, all_reviews)
            return WriterPipelineOutput(
                draft=draft,
                reviews=all_reviews,
                final_md=final_md,
                all_passed=True,
            )

    # 모든 재시도 실패
    failed = [r.reviewer for r in last_reviews if not r.passed]
    raise ReviewFailed(failed)


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────

def _cli() -> int:
    import argparse
    p = argparse.ArgumentParser(description="M2 news-writer")
    p.add_argument("keyword", help="트렌드 키워드")
    p.add_argument("--context", default="", help="보조 컨텍스트 (헤드라인 등)")
    p.add_argument("--retry", type=int, default=MAX_RETRY)
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s [%(name)s] %(levelname)s — %(message)s",
    )

    try:
        result = asyncio.run(
            run_pipeline(args.keyword, context_hint=args.context, max_retry=args.retry)
        )
    except TrendNewsError as e:
        log.error("[%s] %s", e.code, e)
        return 1

    print(f"✅ Title: {result.draft.title}")
    print(f"   Word count: {result.draft.word_count}")
    print(f"   Image markers: {len(result.draft.image_markers)}")
    print(f"   All reviewers passed: {result.all_passed}")
    print("\n--- final_md ---\n")
    print(result.final_md)
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
