"""PDF 미러 — 공식 출처 PDF 를 내려받아 R2 에 업로드(자체 사본).

저작권·최신성 안전선: 미러는 항상 공식 출처와 병기되며, 공공저작물(법원/정부
제공 양식)에 한한다. 다운로드 실패/직링크 부재 시 None 반환 — 랜딩 페이지는
공식 출처 링크만으로도 정상 동작(사용자 승인 정책: 랜딩+미러+출처).

업로드는 wrangler r2(OAuth) — legal-thumbnail-card.py 와 동일 방식(추가 키 불필요).

외부 의존: 0 (urllib + wrangler CLI).
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402

import os

WRANGLER = Path.home() / ".npm-global" / "bin" / "wrangler"
R2_BUCKET = os.getenv("R2_BUCKET", "blog-assets")
R2_PUBLIC_BASE = os.getenv(
    "R2_PUBLIC_BASE", "https://pub-554dea8610924cfda180160b83463a3c.r2.dev"
)
R2_PREFIX = "legal-forms"  # R2 object key prefix


def _download(url: str, dest: Path) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT})
        with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            data = r.read()
        # PDF 가 아니면(로그인/HTML 안내 페이지로 리다이렉트 등) 미러 안 함
        if b"%PDF" not in data[:1024] and "pdf" not in ctype:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return True
    except Exception as e:
        print(f"  ⚠️ download 실패: {e}")
        return False


def _upload(local: Path, key: str) -> str | None:
    if not WRANGLER.exists():
        print(f"  ⚠️ wrangler 없음: {WRANGLER}")
        return None
    try:
        cmd = [str(WRANGLER), "r2", "object", "put", f"{R2_BUCKET}/{key}",
               "--file", str(local), "--content-type", "application/pdf",
               "--remote"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                             env=os.environ)
        if out.returncode != 0:
            print(f"  ⚠️ r2 put 실패: {out.stderr[-200:]}")
            return None
        return f"{R2_PUBLIC_BASE}/{key}"
    except Exception as e:
        print(f"  ⚠️ upload 예외: {e}")
        return None


def mirror_pdf(slug: str, source_file_url: str) -> dict | None:
    """source_file_url 의 PDF → R2. 성공 시 {mirror_url, mirror_key, file_bytes, content_hash}."""
    if not source_file_url:
        return None
    config.PDF_STAGE_DIR.mkdir(parents=True, exist_ok=True)
    local = config.PDF_STAGE_DIR / f"{slug}.pdf"
    if not _download(source_file_url, local):
        return None
    data = local.read_bytes()
    h = hashlib.sha256(data).hexdigest()[:16]
    key = f"{R2_PREFIX}/{slug}-{h}.pdf"
    url = _upload(local, key)
    try:
        local.unlink()
    except Exception:
        pass
    if not url:
        return None
    return {"mirror_url": url, "mirror_key": key,
            "file_bytes": len(data), "content_hash": h}


if __name__ == "__main__":
    config.load_env()
    if len(sys.argv) < 3:
        print("usage: r2.py <slug> <pdf_url>")
        sys.exit(1)
    print(mirror_pdf(sys.argv[1], sys.argv[2]))
