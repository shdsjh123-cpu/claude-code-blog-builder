#!/usr/bin/env python3
"""법률맛집(harvester.cloud) 브랜드 카드 썸네일 생성기.

Unsplash 스톡사진 대신, 제목 + '법률맛집' 로고 + 3인 변호사 큐레이션 정체성을
담은 통일된 브랜드 카드(1200×630)를 만든다.

방식: HTML 템플릿 → 헤드리스 Google Chrome 스크린샷(PNG) → sips JPG 변환 → R2 업로드.
외부 파이썬 의존성 0 (stdlib only). macOS 전용(Chrome + sips).

사용:
    python3 scripts/legal-thumbnail-card.py --id 38 \
        --title "세 변호사가 짚은 이번 주 대법원 판례" --category weekly \
        --out /tmp/card-38.jpg            # 로컬 파일만
    python3 scripts/legal-thumbnail-card.py --id 38 --title "..." --category weekly --upload
                                            # 생성 + R2 업로드 → URL 출력

다른 스크립트에서 재사용:
    from importlib import import_module  (파일명 대시 → spec_from_file_location 권장)
    make_card(post_id, title, category) -> 로컬 jpg 경로
    make_and_upload(post_id, title, category) -> R2 public URL | None
"""

from __future__ import annotations

import argparse
import html
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRANGLER = Path.home() / ".npm-global" / "bin" / "wrangler"
R2_BUCKET = os.getenv("R2_BUCKET", "blog-assets")
R2_PUBLIC_BASE = os.getenv("R2_PUBLIC_BASE", "https://pub-554dea8610924cfda180160b83463a3c.r2.dev")
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

# 법률맛집 브랜드 (builder.py 와 동일 팔레트)
WINE = "#2A1F2D"      # 다크 와인 배경
CREAM = "#F5F1E8"     # 크림 텍스트
GOLD = "#C9A24B"      # 골드 액센트
TAN = "#C8BFA6"       # 탄 보더/서브
MUTED = "#B7A9B0"     # 와인 위 흐린 텍스트

CATEGORY_LABEL = {
    "news": "법률 뉴스",
    "compare": "비교 분석",
    "faq": "자주 묻는 질문",
    "weekly": "주간 리포트",
}


def _title_font_px(title: str) -> int:
    """제목 길이에 따라 폰트 크기 자동 조절 (1200폭 안에서 2~3줄)."""
    n = len(title)
    if n <= 22:
        return 84
    if n <= 32:
        return 72
    if n <= 44:
        return 60
    return 52


def card_html(title: str, category: str) -> str:
    cat = CATEGORY_LABEL.get(category, "법률 큐레이션")
    fs = _title_font_px(title)
    t = html.escape(title)
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<style>
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  html,body {{ width:1200px; height:750px;
    font-family:'Apple SD Gothic Neo','Pretendard','Nanum Gothic',sans-serif;
    background:{WINE}; color:{CREAM}; -webkit-font-smoothing:antialiased; }}
  .frame {{ width:100%; height:100%; padding:92px 84px; display:flex;
    flex-direction:column; justify-content:space-between;
    background:
      radial-gradient(1200px 500px at 100% -10%, rgba(201,162,75,0.14), transparent 60%),
      linear-gradient(180deg, {WINE} 0%, #241925 100%); }}
  .top {{ display:flex; align-items:center; gap:14px; }}
  .eyebrow {{ font-family:Georgia,'Times New Roman',serif; font-size:18px;
    letter-spacing:0.32em; text-transform:uppercase; color:{GOLD}; }}
  .dot {{ width:5px; height:5px; border-radius:50%; background:{TAN}; opacity:.7; }}
  .cat {{ font-size:18px; font-weight:600; color:{CREAM}; letter-spacing:0.02em; }}
  .title {{ font-size:{fs}px; font-weight:800; line-height:1.22; letter-spacing:-0.01em;
    word-break:keep-all; max-width:1010px; margin-top:14px;
    display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; }}
  .bar {{ width:96px; height:6px; background:{GOLD}; border-radius:3px; margin-bottom:20px; }}
  .footer {{ display:flex; justify-content:space-between; align-items:flex-end; }}
  .brand {{ display:flex; flex-direction:column; gap:4px; }}
  .brand .name {{ font-size:30px; font-weight:800; letter-spacing:0.01em; }}
  .brand .sub {{ font-family:Georgia,serif; font-size:13px; letter-spacing:0.28em;
    text-transform:uppercase; color:{GOLD}; }}
  .curation {{ text-align:right; font-size:15px; color:{MUTED}; line-height:1.7; }}
  .curation b {{ color:{CREAM}; font-weight:600; }}
</style></head>
<body><div class="frame">
  <div>
    <div class="top">
      <span class="eyebrow">Legal Taste</span>
      <span class="dot"></span>
      <span class="cat">{cat}</span>
    </div>
    <div class="title">{t}</div>
  </div>
  <div>
    <div class="bar"></div>
    <div class="footer">
      <div class="brand">
        <span class="name">법률맛집</span>
        <span class="sub">harvester.cloud</span>
      </div>
      <div class="curation">
        <b>신민호 · 김경인 · 권우상</b> 변호사<br>공개 블로그 큐레이션 미디어
      </div>
    </div>
  </div>
</div></body></html>"""


def make_card(post_id: int, title: str, category: str, out: str | None = None) -> str:
    """브랜드 카드 JPG 를 로컬에 생성하고 경로를 반환.

    작업 디렉터리는 반드시 /tmp 하위로 둔다. macOS 의 per-user 임시폴더
    (/var/folders/...) 에 --user-data-dir 를 두면 헤드리스 Chrome 이 멈추는 현상이 있어
    /tmp 로 고정한다 (검증됨).
    """
    if not Path(CHROME).exists():
        raise RuntimeError(f"Google Chrome 없음: {CHROME}")
    out_jpg = Path(out) if out else Path("/tmp") / f"legal-card-{post_id}.jpg"
    work = Path("/tmp") / f"legal-card-work-{os.getpid()}-{post_id}"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    try:
        html_path = work / "card.html"
        png_path = work / "card.png"
        profile = work / "cprofile"
        html_path.write_text(card_html(title, category), encoding="utf-8")
        cmd = [
            CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
            "--no-sandbox", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--virtual-time-budget=3000",
            "--window-size=1200,750", f"--user-data-dir={profile}",
            f"--screenshot={png_path}", f"file://{html_path}",
        ]
        # --headless=new 는 스크린샷 파일은 쓰지만 프로세스가 즉시 종료되지 않는다.
        # 따라서 종료를 기다리지 않고, PNG 파일이 생기면 Chrome 을 종료시킨다.
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            waited = 0.0
            while not png_path.exists() and waited < 30:
                time.sleep(0.3)
                waited += 0.3
                if proc.poll() is not None:  # Chrome 이 먼저 죽었으면 중단
                    break
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if not png_path.exists():
            raise RuntimeError("Chrome 렌더 실패: 스크린샷 미생성(30s)")
        # PNG → JPG (macOS 내장 sips, 품질 90)
        conv = subprocess.run(
            ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "90",
             str(png_path), "--out", str(out_jpg)],
            capture_output=True, text=True, timeout=30)
        if conv.returncode != 0 or not out_jpg.exists():
            raise RuntimeError(f"sips 변환 실패: {conv.stderr[-300:]}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return str(out_jpg)


def upload_file_to_r2(local_path: str, key: str) -> str | None:
    """로컬 파일 → R2 (wrangler, OAuth). 실패 시 None."""
    try:
        env = os.environ.copy()
        env.pop("CLOUDFLARE_API_TOKEN", None)  # R2 put 은 OAuth 필요 (API 토큰이면 실패)
        cmd = [str(WRANGLER), "r2", "object", "put", f"{R2_BUCKET}/{key}",
               f"--file={local_path}", "--content-type=image/jpeg", "--remote"]
        out = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        if out.returncode != 0:
            print(f"⚠️ R2 업로드 실패: {out.stderr[:200]}")
            return None
        return f"{R2_PUBLIC_BASE}/{key}"
    except Exception as e:
        print(f"⚠️ R2 업로드 예외: {e}")
        return None


def make_and_upload(post_id: int, title: str, category: str) -> str | None:
    """카드 생성 + R2 업로드 → public URL (실패 시 None)."""
    jpg = make_card(post_id, title, category)
    key = f"legal-news/{post_id}/thumbnail.jpg"
    return upload_file_to_r2(jpg, key)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", type=int, required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--category", default="news")
    ap.add_argument("--out")
    ap.add_argument("--upload", action="store_true")
    args = ap.parse_args()

    if args.upload:
        url = make_and_upload(args.id, args.title, args.category)
        if not url:
            sys.exit("❌ 업로드 실패")
        print(url)
    else:
        path = make_card(args.id, args.title, args.category, args.out)
        print(path)


if __name__ == "__main__":
    main()
