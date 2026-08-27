#!/usr/bin/env python3
"""법률 인사이트 글 1편 추가 — 채팅창 작성 본문을 받아 DB INSERT + 이미지 + 배포까지.

ANTHROPIC API 직접 호출 없음 (Unsplash·R2·Cloudflare만 사용).

사용:
    python3 scripts/legal-insight-add.py \\
        --format news \\
        --cluster-id 12 \\
        --title "글 제목" \\
        --meta "150자 메타 설명" \\
        --md-file /tmp/post.md \\
        [--image-query "Supreme Court precedent"] \\
        [--skip-deploy]

흐름:
1) ad_check 직접 검수 (변호사법 R1-R7 적용)
2) JSON-LD 자동 생성 (format별)
3) curated_posts INSERT (status='ready_to_publish', ad_check_passed=1)
4) Unsplash 이미지 검색 → 첫 결과 → R2 업로드
5) clusters.used_in_curated = curated_id 표시
6) public_site 빌더 재실행
7) Cloudflare Pages 재배포 (--skip-deploy 시 생략)
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# DB 는 iCloud 밖(로컬). 이유는 scripts/legal-daily-publish.py 주석 참조.
DB_PATH = Path(os.getenv("LEGAL_NEWS_DB", Path.home() / "automation" / "blog-db" / "legal_news.db"))
BUILDER = ROOT / "public_site" / "legal_insight" / "builder.py"
DIST = ROOT / "public_site" / "legal_insight" / "dist"
WRANGLER = Path.home() / ".npm-global" / "bin" / "wrangler"

R2_BUCKET = os.getenv("R2_BUCKET", "blog-assets")
R2_PUBLIC_BASE = os.getenv("R2_PUBLIC_BASE", "https://pub-554dea8610924cfda180160b83463a3c.r2.dev")


# ──────────────────────────────────────────────
# ad_check (R1-R7 — pipeline/legal_news/ad_check/legal_rules.py 와 동일 규칙)
# ──────────────────────────────────────────────

R1 = [r"\b반드시\b", r"100\s*%", r"\b확실(?:히|함|성|하게)?\b", r"\b보장(?:합니다|함|됩니다)?\b",
      r"\b최고(?:의|급)?\b", r"\b1\s*위\b", r"\b독보적\b", r"\b절대(?:적|로)?\b", r"\b완벽(?:한|히|하게)?\b"]
R2 = [r"(?:승소|성공)\s*(?:율|률)\s*\d+\s*%", r"\d+\s*%\s*(?:승소|성공)"]
R4 = [r"다른\s*변호사\s*보다", r"타\s*사무실", r"경쟁\s*로펌", r"타사\s*대비"]
R5 = [r"[가-힣]{2,4}\s*씨\s*\(?\s*\d{4}\s*[가-힣]{1,3}\s*\d{1,5}"]
# 2025-02 변협 신규 금지어 (R8)
R8 = [r"\b전관(?:예우)?\b", r"\b견적\b", r"\b입찰\b", r"\b최저\b", r"\b원가\b",
      r"\b후불\b", r"\b환불\b", r"할인\s*쿠폰", r"\b수익금\b", r"\b공직\s*출신\b"]


def ad_check(md: str) -> dict:
    blockers = []
    for pat in R1:
        for m in re.finditer(pat, md):
            blockers.append({"rule": "R1", "match": m.group(0), "reason": "단정적 표현"})
    for pat in R2:
        for m in re.finditer(pat, md):
            blockers.append({"rule": "R2", "match": m.group(0), "reason": "승소율 명시"})
    for pat in R4:
        for m in re.finditer(pat, md):
            blockers.append({"rule": "R4", "match": m.group(0), "reason": "비교 광고"})
    for pat in R5:
        for m in re.finditer(pat, md):
            blockers.append({"rule": "R5", "match": m.group(0), "reason": "의뢰인 식별"})
    for pat in R8:
        for m in re.finditer(pat, md):
            blockers.append({"rule": "R8", "match": m.group(0), "reason": "2025-02 변협 신규 금지어"})
    return {"passed": len(blockers) == 0, "blockers": blockers}


# ──────────────────────────────────────────────
# Markdown → HTML (간이 변환, 본문은 채팅창에서 작성된 정제 MD 기대)
# ──────────────────────────────────────────────

def md_to_html(md: str) -> str:
    """매우 간이한 MD → HTML 변환. 기존 generator/_base.py 와 호환 출력 패턴."""
    lines = md.split("\n")
    out = []
    in_table = False
    in_list = False
    in_quote = False
    for ln in lines:
        s = ln.rstrip()
        if not s:
            if in_list:
                out.append("</ul>"); in_list = False
            if in_quote:
                out.append("</blockquote>"); in_quote = False
            out.append("")
            continue
        # heading 은 quote=False 로 escape — 작은/큰따옴표를 &#x27; 로 만들지 않아
        # 목차(TOC)·본문에서 따옴표가 깨지지 않게 한다 (<, >, & 만 escape).
        if s.startswith("# "):
            out.append(f"<h1>{html.escape(s[2:].strip(), quote=False)}</h1>"); continue
        if s.startswith("## "):
            out.append(f"<h2>{html.escape(s[3:].strip(), quote=False)}</h2>"); continue
        if s.startswith("### "):
            out.append(f"<h3>{html.escape(s[4:].strip(), quote=False)}</h3>"); continue
        if s.startswith("> "):
            inner = _md_inline(s[2:].strip())
            if not in_quote:
                out.append("<blockquote>"); in_quote = True
            out.append(inner); continue
        if s.startswith("- ") or s.startswith("* "):
            if not in_list:
                out.append("<ul>"); in_list = True
            out.append(f"<li>{_md_inline(s[2:].strip())}</li>"); continue
        if s.startswith("---"):
            if in_quote: out.append("</blockquote>"); in_quote = False
            if in_list: out.append("</ul>"); in_list = False
            out.append("<hr>"); continue
        if s.startswith("|"):
            if not in_table:
                out.append('<table style="border-collapse:collapse;width:100%;margin:16px 0;">'); in_table = True
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.match(r"^[-:\s]+$", c) for c in cells):
                continue  # separator
            tag = "th" if not any("</tr>" in x for x in out[-3:]) else "td"
            cell_html = "".join(f'<{tag} style="border:1px solid #ddd;padding:8px;">{_md_inline(c)}</{tag}>' for c in cells)
            out.append(f"<tr>{cell_html}</tr>"); continue
        else:
            if in_table:
                out.append("</table>"); in_table = False
        out.append(f"<p>{_md_inline(s)}</p>")
    if in_list: out.append("</ul>")
    if in_quote: out.append("</blockquote>")
    if in_table: out.append("</table>")
    return "\n".join(out)


def _md_inline(s: str) -> str:
    # links
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)",
               r'<a href="\2" rel="noopener" target="_blank">\1</a>', s)
    # bold
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    # italic
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
    return s


# ──────────────────────────────────────────────
# JSON-LD
# ──────────────────────────────────────────────

def build_jsonld(fmt: str, title: str, meta: str) -> str:
    if fmt == "faq":
        # FAQPage 패턴은 본문 파싱 필요 — 일단 Article 으로 fallback
        ld = {"@context": "https://schema.org", "@type": "Article",
              "headline": title, "description": meta}
    else:
        ld = {"@context": "https://schema.org", "@type": "Article",
              "headline": title, "description": meta}
    return f'<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>'


# ──────────────────────────────────────────────
# Unsplash 검색 + R2 업로드
# ──────────────────────────────────────────────

def unsplash_first_landscape(query: str) -> dict | None:
    key = os.getenv("UNSPLASH_ACCESS_KEY")
    if not key:
        print("⚠️ UNSPLASH_ACCESS_KEY 없음 — 이미지 skip")
        return None
    q = urllib.parse.quote(query)
    url = (f"https://api.unsplash.com/search/photos?query={q}"
           f"&per_page=1&orientation=landscape&content_filter=high")
    req = urllib.request.Request(url, headers={"Authorization": f"Client-ID {key}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read())
            if not data.get("results"):
                return None
            ph = data["results"][0]
            return {
                "url": ph["urls"]["regular"],
                "photographer": ph["user"]["name"],
                "unsplash_url": ph["links"]["html"],
            }
    except Exception as e:
        print(f"⚠️ Unsplash 호출 실패: {e}")
        return None


def upload_to_r2(image_url: str, key: str) -> str | None:
    """Unsplash 다운로드 → R2 upload via wrangler r2 object put.
    실패 시 R2 무시하고 Unsplash CDN URL 그대로 사용.
    """
    try:
        tmp = Path(f"/tmp/{Path(key).name}")
        urllib.request.urlretrieve(image_url, tmp)
        cmd = [str(WRANGLER), "r2", "object", "put",
               f"{R2_BUCKET}/{key}",
               f"--file={tmp}",
               "--content-type=image/jpeg",
               "--remote"]
        env = os.environ.copy()
        out = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
        if out.returncode != 0:
            print(f"⚠️ R2 업로드 실패 — Unsplash CDN URL 사용: {out.stderr[:200]}")
            return None
        return f"{R2_PUBLIC_BASE}/{key}"
    except Exception as e:
        print(f"⚠️ R2 업로드 예외: {e} — Unsplash CDN URL 사용")
        return None


# ──────────────────────────────────────────────
# 메인
# ──────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", required=True, choices=["news", "compare", "faq", "weekly"])
    ap.add_argument("--cluster-id", type=int, default=None)
    ap.add_argument("--title", required=True)
    ap.add_argument("--meta", required=True, help="meta description (~150자)")
    ap.add_argument("--md-file", required=True, help="본문 markdown 파일 경로")
    ap.add_argument("--image-query", default=None)
    ap.add_argument("--skip-image", action="store_true")
    ap.add_argument("--skip-deploy", action="store_true")
    args = ap.parse_args()

    md_path = Path(args.md_file)
    if not md_path.exists():
        sys.exit(f"❌ md file not found: {md_path}")
    md = md_path.read_text(encoding="utf-8")

    # 1. ad_check
    ck = ad_check(md)
    if not ck["passed"]:
        print("❌ ad_check FAIL:")
        for b in ck["blockers"]:
            print(f"   - {b['rule']} «{b['match']}» {b['reason']}")
        sys.exit(2)
    print("✓ ad_check pass")

    # 2. MD→HTML + JSON-LD
    body_html = md_to_html(md)
    jsonld = build_jsonld(args.format, args.title, args.meta)
    content_html = body_html + "\n" + jsonld

    char_count = len(re.sub(r"<[^>]+>", "", body_html))
    print(f"✓ html built ({char_count}자)")

    # 3. DB INSERT
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.execute(
        """INSERT INTO curated_posts
              (cluster_id, format, title, meta_description, content_md, content_html, jsonld,
               status, ad_check_passed, ad_check_warnings, char_count, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?,
                   'ready_to_publish', 1, ?, ?, datetime('now'))""",
        (args.cluster_id, args.format, args.title, args.meta, md, content_html, jsonld,
         json.dumps({"passed": True, "blockers": []}, ensure_ascii=False),
         char_count),
    )
    post_id = cur.lastrowid
    conn.commit()
    print(f"✓ DB INSERT — curated_post_id={post_id}")

    # 4. 이미지
    if not args.skip_image:
        q = args.image_query or args.title
        img = unsplash_first_landscape(q)
        if img:
            r2_key = f"legal-news/{post_id}/thumbnail.jpg"
            r2_url = upload_to_r2(img["url"], r2_key)
            thumb_url = r2_url or img["url"]
            conn.execute(
                "UPDATE curated_posts SET thumbnail_url=?, image_urls=? WHERE id=?",
                (thumb_url, json.dumps([img], ensure_ascii=False), post_id),
            )
            conn.commit()
            print(f"✓ image: {thumb_url}")
        else:
            print("ℹ️ 이미지 없음 (placeholder 표시됨)")

    # 5. cluster mark
    if args.cluster_id:
        conn.execute("UPDATE clusters SET used_in_curated=? WHERE id=?",
                     (post_id, args.cluster_id))
        conn.commit()
        print(f"✓ cluster {args.cluster_id} marked used")

    conn.close()

    # 6. rebuild
    out = subprocess.run(["python3", str(BUILDER)], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f"❌ builder failed: {out.stderr[-400:]}")
    print(f"✓ builder rebuilt")

    # 7. deploy
    if args.skip_deploy:
        print(f"\n🎯 done (skip-deploy). 미리보기: open https://legal-insight.pages.dev/post/{post_id}/")
        return
    token = os.getenv("CLOUDFLARE_API_TOKEN")
    if not token:
        sys.exit("❌ CLOUDFLARE_API_TOKEN 환경변수 없음 — `source ~/.env` 후 재실행")
    cmd = [str(WRANGLER), "pages", "deploy", str(DIST),
           "--project-name=legal-insight", "--branch=main", "--commit-dirty=true"]
    out = subprocess.run(cmd, capture_output=True, text=True, env=os.environ)
    if out.returncode != 0:
        sys.exit(f"❌ deploy failed: {out.stderr[-400:]}")
    # deploy URL 추출
    m = re.search(r"https://([a-f0-9]+)\.legal-insight\.pages\.dev", out.stdout)
    deploy_url = m.group(0) if m else "https://legal-insight.pages.dev"
    print(f"\n✅ DEPLOYED")
    print(f"   live:    https://legal-insight.pages.dev/post/{post_id}/")
    print(f"   deploy:  {deploy_url}")


if __name__ == "__main__":
    main()
