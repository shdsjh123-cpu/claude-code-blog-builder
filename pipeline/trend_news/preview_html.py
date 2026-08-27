"""M3.5 self-contained preview HTML — 작성된 글을 즉시 검토 가능한 단일 HTML.

사용자 요구: "작성완료된 내용을 워크대시보드 알림으로 오게 + 클릭하면 내용확인 +
원본글복사하기 + 이미지 프롬프트 복사하기"

워크 대시보드(work-dashboard-5ad.pages.dev)는 ahaDB CORS 미설정이라 즉각 노출 어려움.
대신 이 모듈이 self-contained HTML 을 생성 → 브라우저로 자동 open → macOS 알림 띄움.
사용자는 메모장 대신 브라우저에서 복사 버튼 클릭으로 즉시 사용.

CORS 설정 후에는 워크 대시보드 카드도 같이 작동 (이중 채널).
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from html import escape
from pathlib import Path

from pipeline.trend_news.types import CleanedArticle

log = logging.getLogger("trend_news.preview_html")

_TEMPLATE = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>{TITLE_ESC} — 트렌드 신문기사</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: -apple-system, "SF Pro Text", "Apple SD Gothic Neo", sans-serif;
  background: #f7f6f2;
  color: #1a1a1a;
  line-height: 1.7;
  padding: 32px 24px;
  max-width: 820px;
  margin: 0 auto;
}
header {
  border-bottom: 2px solid #d97a3a;
  padding-bottom: 20px;
  margin-bottom: 32px;
}
header .label {
  font-size: 11px;
  letter-spacing: 0.1em;
  color: #d97a3a;
  font-weight: 600;
  text-transform: uppercase;
}
header h1 {
  font-size: 28px;
  font-weight: 700;
  margin-top: 8px;
  line-height: 1.3;
  color: #1a1a1a;
}
header .meta {
  margin-top: 12px;
  font-size: 13px;
  color: #666;
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
}
header .meta span { font-family: ui-monospace, monospace; }

.action-bar {
  position: sticky;
  top: 16px;
  background: white;
  border: 1px solid #e5e5e5;
  border-radius: 12px;
  padding: 14px 18px;
  margin-bottom: 28px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  box-shadow: 0 2px 8px rgba(0,0,0,0.04);
  z-index: 10;
}
.copy-btn {
  font-size: 13px;
  padding: 8px 14px;
  background: #1a1a1a;
  color: white;
  border: none;
  border-radius: 6px;
  cursor: pointer;
  font-weight: 500;
  transition: all 0.15s ease;
}
.copy-btn:hover { background: #333; transform: translateY(-1px); }
.copy-btn:active { transform: scale(0.97); }
.copy-btn.secondary {
  background: white;
  color: #1a1a1a;
  border: 1px solid #d4d4d4;
}
.copy-btn.secondary:hover { border-color: #1a1a1a; }
.copy-btn.success { background: #34d399; }

section {
  background: white;
  border: 1px solid #e5e5e5;
  border-radius: 12px;
  padding: 28px 32px;
  margin-bottom: 20px;
}
section h2 {
  font-size: 12px;
  letter-spacing: 0.1em;
  color: #888;
  font-weight: 600;
  text-transform: uppercase;
  margin-bottom: 14px;
}

.body-content {
  font-size: 16px;
  line-height: 1.8;
  white-space: pre-wrap;
  word-break: break-word;
  color: #2a2a2a;
}
.body-content [class^="image-marker"] {
  display: block;
  background: #fef3c7;
  border-left: 3px solid #f59e0b;
  padding: 10px 14px;
  margin: 16px 0;
  font-size: 13px;
  color: #92400e;
  border-radius: 4px;
  font-family: ui-monospace, monospace;
}

.prompt-block {
  background: #fafaf8;
  border-radius: 8px;
  padding: 14px 16px;
  margin-bottom: 12px;
  font-size: 14px;
  line-height: 1.6;
}
.prompt-block .prompt-label {
  font-size: 11px;
  font-weight: 700;
  color: #d97a3a;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  margin-bottom: 6px;
}
.prompt-block .prompt-text {
  color: #2a2a2a;
}

.review-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 8px;
  margin-top: 8px;
}
.review-card {
  background: #f0fdf4;
  border-left: 3px solid #34d399;
  padding: 8px 12px;
  border-radius: 4px;
  font-size: 12px;
}
.review-card.fail {
  background: #fef2f2;
  border-left-color: #ef4444;
}
.review-card .name {
  font-weight: 600;
  color: #1a1a1a;
  margin-bottom: 2px;
}
.review-card .status {
  font-size: 11px;
  color: #666;
}

footer {
  margin-top: 40px;
  padding-top: 20px;
  border-top: 1px solid #e5e5e5;
  font-size: 12px;
  color: #888;
  text-align: center;
}

.toast {
  position: fixed;
  top: 24px;
  right: 24px;
  background: #1a1a1a;
  color: white;
  padding: 12px 20px;
  border-radius: 8px;
  font-size: 14px;
  box-shadow: 0 4px 20px rgba(0,0,0,0.3);
  opacity: 0;
  transform: translateY(-10px);
  transition: all 0.3s ease;
  z-index: 100;
}
.toast.show {
  opacity: 1;
  transform: translateY(0);
}
.toast.success { background: #34d399; }
</style>
</head>
<body>

<header>
  <div class="label">📰 트렌드 신문기사 · 작성 완료</div>
  <h1>{TITLE_ESC}</h1>
  <div class="meta">
    <span>📅 {DATE}</span>
    <span>🔍 keyword: "{KEYWORD_ESC}"</span>
    <span>📝 {WORD_COUNT}자</span>
  </div>
</header>

<div class="action-bar">
  <button class="copy-btn" onclick="copy('body', this)">📋 원본글 전체 복사</button>
  <button class="copy-btn" onclick="copy('images', this)">📋 이미지 프롬프트 전체 복사</button>
</div>

<section>
  <h2>본문</h2>
  <div class="body-content" id="body-text">{BODY_CONTENT_HTML}</div>
</section>

<section>
  <h2>1:1 이미지 프롬프트</h2>
  <div class="prompt-block">
    <div class="prompt-label">썸네일 (1:1)</div>
    <div class="prompt-text" id="thumb-text">{THUMB_PROMPT_ESC}</div>
  </div>
  <div class="prompt-block">
    <div class="prompt-label">본문 시각화 1 (1:1)</div>
    <div class="prompt-text" id="visual-1-text">{VISUAL_1_ESC}</div>
  </div>
  <div class="prompt-block">
    <div class="prompt-label">본문 시각화 2 (1:1)</div>
    <div class="prompt-text" id="visual-2-text">{VISUAL_2_ESC}</div>
  </div>
</section>

<section>
  <h2>검수 결과</h2>
  <div class="review-summary">{REVIEWS_HTML}</div>
</section>

<section>
  <h2>저장 위치</h2>
  <div style="font-size: 13px; color: #555; line-height: 1.8;">
    <div>📂 <strong>로컬</strong>: {LOCAL_PATH}</div>
    <div>☁️ <strong>Google Drive</strong>: {GDRIVE_PATH}</div>
  </div>
</section>

<footer>
  trend-news-blog-agent v1.1 · 자동 생성됨
</footer>

<div class="toast" id="toast">복사됨</div>

<script>
const data = {DATA_JSON};

function showToast(msg, kind) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = 'toast show' + (kind ? ' ' + kind : '');
  setTimeout(() => t.className = 'toast', 2500);
}

async function copy(kind, btn) {
  let text = '';
  if (kind === 'body') {
    text = data.body;
  } else if (kind === 'images') {
    text = '## 썸네일 프롬프트 (1:1)\\n\\n' + data.thumb +
      '\\n\\n---\\n\\n## 본문 시각화 1 (1:1)\\n\\n' + data.visual_1 +
      '\\n\\n---\\n\\n## 본문 시각화 2 (1:1)\\n\\n' + data.visual_2;
  }
  try {
    await navigator.clipboard.writeText(text);
    btn.classList.add('success');
    showToast('✅ 복사됨', 'success');
    setTimeout(() => btn.classList.remove('success'), 1500);
  } catch (e) {
    showToast('복사 실패: ' + e.message);
  }
}
</script>

</body>
</html>
"""


def _format_body_with_markers(body_md: str) -> str:
    """본문을 HTML 로 변환. [IMAGE: ...] 마커는 노란 배지로 표시."""
    out_lines = []
    for line in body_md.split("\n"):
        line_html = escape(line)
        # 마커 시각적으로 강조
        line_html = re.sub(
            r"\[IMAGE\s*[:：]\s*([^\]]+)\]",
            r'<span class="image-marker">🖼️ [\1]</span>',
            line_html,
        )
        out_lines.append(line_html)
    return "\n".join(out_lines)


def render(article: CleanedArticle, *, reviews: list | None = None) -> str:
    """CleanedArticle → self-contained HTML 문자열."""
    reviews = reviews or []
    reviews_html_parts = []
    for r in reviews:
        is_pass = getattr(r, "passed", True)
        cls = "review-card" if is_pass else "review-card fail"
        icon = "✅" if is_pass else "❌"
        reviewer = escape(getattr(r, "reviewer", "?"))
        status = "PASS" if is_pass else "FAIL"
        reviews_html_parts.append(
            f'<div class="{cls}"><div class="name">{icon} {reviewer}</div>'
            f'<div class="status">{status}</div></div>'
        )

    if not reviews_html_parts:
        reviews_html_parts.append(
            '<div class="review-card"><div class="name">검수 결과 없음</div>'
            '<div class="status">M2 라이브 호출 필요</div></div>'
        )

    data = {
        "body": article.body_clean,
        "thumb": article.image_prompts.thumbnail,
        "visual_1": article.image_prompts.visual_1,
        "visual_2": article.image_prompts.visual_2,
    }

    # str.format() 대신 .replace() 사용 — 템플릿 안의 CSS/JS 중괄호({})
    # 가 format placeholder 로 오해되어 KeyError 발생하는 것을 회피.
    placeholders = {
        "{TITLE_ESC}": escape(article.title),
        "{KEYWORD_ESC}": escape(article.keyword),
        "{DATE}": escape(article.date),
        "{WORD_COUNT}": f"{len(article.body_clean):,}",
        "{BODY_CONTENT_HTML}": _format_body_with_markers(article.body_clean),
        "{THUMB_PROMPT_ESC}": escape(article.image_prompts.thumbnail),
        "{VISUAL_1_ESC}": escape(article.image_prompts.visual_1),
        "{VISUAL_2_ESC}": escape(article.image_prompts.visual_2),
        "{REVIEWS_HTML}": "\n    ".join(reviews_html_parts),
        "{LOCAL_PATH}": escape(article.gdrive_paths.get("body", "(없음)").replace(
            str(Path.home()), "~"
        )),
        "{GDRIVE_PATH}": escape(article.gdrive_paths.get("body", "(없음)").replace(
            str(Path.home()), "~"
        )),
        "{DATA_JSON}": json.dumps(data, ensure_ascii=False),
    }
    html = _TEMPLATE
    for token, value in placeholders.items():
        html = html.replace(token, value)
    return html


def write_and_open(
    article: CleanedArticle,
    output_dir: Path,
    *,
    reviews: list | None = None,
    open_browser: bool = True,
    notify: bool = True,
) -> Path:
    """preview HTML 생성 후 (옵션) 브라우저 자동 open + macOS 알림.

    Args:
        article: M3 결과
        output_dir: HTML 저장 폴더 (output/trend-news/<date>/)
        reviews: 검수 결과 리스트 (선택)
        open_browser: True 면 macOS open 명령으로 브라우저 자동 실행
        notify: True 면 osascript 알림

    Returns:
        생성된 preview.html 파일 경로
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    html = render(article, reviews=reviews)
    preview_path = output_dir / "preview.html"
    preview_path.write_text(html, encoding="utf-8")
    log.info("Preview HTML written: %s", preview_path)

    if open_browser and shutil.which("open"):
        try:
            subprocess.run(
                ["open", str(preview_path)], check=False, timeout=5
            )
            log.info("Opened preview in default browser")
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("Failed to open browser: %s", e)

    if notify and shutil.which("osascript"):
        title_short = article.title[:50] + ("…" if len(article.title) > 50 else "")
        msg = f'display notification "{title_short}" with title "📰 신문기사 작성 완료" subtitle "클릭하여 확인" sound name "Glass"'
        try:
            subprocess.run(
                ["osascript", "-e", msg], check=False, timeout=5
            )
            log.info("macOS notification sent")
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("Failed to send notification: %s", e)

    return preview_path
