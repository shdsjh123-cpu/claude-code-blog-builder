"""claude-agent-sdk 로 .claude/agents/orchestrator 를 호출해 draft_v2.md 를 만든다.

CLI:
  python -m pipeline.agent_runner.claude_pipeline output/drafts/2026-04-21_test/ --category it
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from pipeline.config import CATEGORIES, CLAUDE_MODEL, PROJECT_ROOT

log = logging.getLogger("pipeline.agent_runner.claude_pipeline")


PROMPT_TEMPLATE = """\
트렌드 블로그 작성 시작.

draft_dir: {draft_dir}
category: {category}

이 폴더에는 이미 topic.md 가 있다.
.claude/agents/orchestrator 의 절차를 따라 Writer → (Reviewer + SEO + Style 병렬) → Writer v2 까지 끝내고
{draft_dir}/draft_v2.md 가 생성되었음을 확인한 뒤 마지막에 "DONE" 한 줄만 출력하라.

작업 디렉토리: {project_root}
"""


async def _run_async(draft_dir: Path, category: str) -> Path:
    """claude-agent-sdk 를 통해 orchestrator 에이전트 실행."""
    # claude_agent_sdk 는 비동기 query 인터페이스를 제공한다.
    # 0.1.x 시점 API 기준 (변경되면 이 부분만 수정).
    from claude_agent_sdk import ClaudeAgentOptions, query

    prompt = PROMPT_TEMPLATE.format(
        draft_dir=draft_dir.resolve(),
        category=category,
        project_root=PROJECT_ROOT.resolve(),
    )

    options = ClaudeAgentOptions(
        model=CLAUDE_MODEL,
        cwd=str(PROJECT_ROOT),
        allowed_tools=["Read", "Write", "Edit", "Bash", "Agent", "WebSearch"],
        permission_mode="bypassPermissions",
    )

    saw_done = False
    async for message in query(prompt=prompt, options=options):
        # 메시지 형태에 따라 콘솔 로깅
        text = getattr(message, "result", None) or getattr(message, "text", None)
        if text:
            log.info("claude: %s", str(text)[:200])
            if "DONE" in str(text):
                saw_done = True

    final = draft_dir / "draft_v2.md"
    if not final.exists():
        raise RuntimeError(
            f"Pipeline did not produce {final}. saw_done={saw_done}. "
            f"Check {draft_dir}/draft_v1.md and review_notes.md to debug."
        )
    return final


def run(draft_dir: Path, category: str) -> Path:
    """동기 진입점 — orchestrator.py 에서 호출."""
    if category not in CATEGORIES:
        raise ValueError(f"Unknown category: {category}")
    if not (draft_dir / "topic.md").exists():
        raise FileNotFoundError(f"{draft_dir}/topic.md not found — write it first")
    return asyncio.run(_run_async(draft_dir, category))


def _cli() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("draft_dir", type=Path)
    p.add_argument("--category", required=True, choices=CATEGORIES)
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s [%(name)s] %(message)s",
    )

    final = run(args.draft_dir, args.category)
    print(final)
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
