#!/usr/bin/env python3
"""법률맛집(harvester.cloud) 하루 1편 자동 발행.

curated_posts 의 status='scheduled' 비축 큐에서 가장 오래된 1편을 꺼내
status='published' 로 전환 → 정적 빌드 → Cloudflare Pages 배포 → 텔레그램 알림.

비축 글(scheduled)은 채팅/워크플로로 미리 생성하며 이미지(R2 썸네일)까지 포함해 둔다.
빌더는 status='published' 만 사이트에 출력하므로, scheduled 비축은 발행 전까지 노출되지 않는다.
이 스크립트는 '발행(전환+배포)' 만 담당한다. 콘텐츠 생성·ANTHROPIC API 호출 0회.

사용:
    python3 scripts/legal-daily-publish.py            # 1편 발행 (오늘 이미 발행했으면 skip)
    python3 scripts/legal-daily-publish.py --dry-run  # 대상만 출력
    python3 scripts/legal-daily-publish.py --force     # 오늘 발행 여부 무시

launchd: ops/com.legal-daily.publish.plist (매일 10:00 KST)
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# DB 는 iCloud 밖(로컬)에 둔다. iCloud 안 SQLite 는 용량압박 시 -wal/-shm 이 퇴거(dataless)되어
# 'disk I/O error' 로 죽고, 이후 launchd 가 exit 0 으로 위장해 무음 중단된다 (2026-07-28~08-01 6일 실증).
DB_PATH = Path(os.getenv("LEGAL_NEWS_DB", Path.home() / "automation" / "blog-db" / "legal_news.db"))
BUILDER = ROOT / "public_site" / "legal_insight" / "builder.py"
WRANGLER = Path.home() / ".npm-global" / "bin" / "wrangler"
SITE_URL = "https://harvester.cloud"
LOW_STOCK_THRESHOLD = 7


def load_env_files() -> None:
    """~/.env + 프로젝트 .env 를 환경에 주입 (기존 환경변수 우선)."""
    for env_path in (Path.home() / ".env", ROOT / ".env"):
        if not env_path.exists():
            continue
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and v and k not in os.environ:
                os.environ[k] = v


def load_add_module():
    """legal-insight-add.py (파일명 대시) 를 모듈로 로드해 이미지 함수 재사용."""
    spec = importlib.util.spec_from_file_location(
        "legal_insight_add", ROOT / "scripts" / "legal-insight-add.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_card_module():
    """legal-thumbnail-card.py (법률맛집 브랜드 카드 생성기) 를 모듈로 로드."""
    spec = importlib.util.spec_from_file_location(
        "legal_thumbnail_card", ROOT / "scripts" / "legal-thumbnail-card.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rollback_to_scheduled(cid: int) -> None:
    """빌드·배포 실패 시 status 를 scheduled 로 되돌린다.

    published 로 남겨 두면 DB(발행됨)와 실서버(페이지 없음)가 어긋나고,
    워치독은 '오늘 published 행 존재'만 검사하므로 실패를 못 본다
    (2026-08-05 10:00 실증 — iCloud 퇴거로 빌드 실패, /post/76/ 무음 404).
    되돌려 두면 워치독(11:20·14:20·17:20)이 당일 발행을 처음부터 재시도한다.
    이미 만든 썸네일(thumbnail_url)은 남겨 재시도 때 재사용.
    """
    try:
        c = sqlite3.connect(DB_PATH)
        c.execute(
            "UPDATE curated_posts SET status='scheduled', published_at=NULL WHERE id=?",
            (cid,),
        )
        c.commit()
        c.close()
        print(f"↩️ curated #{cid} status='scheduled' 롤백 (워치독이 재시도)")
    except Exception as e:
        print(f"⚠️ 롤백 실패 — 수동 확인 필요: {e}")


def notify(text: str) -> None:
    token = os.getenv("TG_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
    chat = os.getenv("TG_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("ℹ️ 텔레그램 미설정 — 알림 skip")
        return
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps({"chat_id": chat, "text": text}).encode(),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=15)
    except Exception as e:
        print(f"⚠️ 텔레그램 실패(발행은 완료): {e}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    load_env_files()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    # 0) 오늘 이미 발행했으면 skip (idempotent — launchd 재기동 대비)
    if not args.force:
        row = conn.execute(
            "SELECT id FROM curated_posts WHERE status='published' "
            "AND date(published_at) = date('now','localtime') "
            "ORDER BY published_at DESC LIMIT 1"
        ).fetchone()
        if row:
            print(f"✓ 오늘 이미 발행됨 (curated #{row['id']}) — skip")
            return

    # 1) 비축(scheduled) 큐에서 가장 오래된 1편
    row = conn.execute(
        "SELECT id, title, format, thumbnail_url, image_prompts FROM curated_posts "
        "WHERE status='scheduled' ORDER BY id ASC LIMIT 1"
    ).fetchone()
    if not row:
        notify("⚠️ [법률맛집] 비축 원고 소진 — 오늘 발행할 글이 없습니다. 보충이 필요합니다.")
        sys.exit("❌ 비축 큐(scheduled) 비어 있음")
    cid, title = row["id"], row["title"]
    category = row["format"] or "news"
    have_thumb = bool(row["thumbnail_url"])
    print(f"→ 발행 대상: curated #{cid} «{title}»")

    if args.dry_run:
        remaining = conn.execute(
            "SELECT COUNT(*) n FROM curated_posts WHERE status='scheduled'"
        ).fetchone()["n"]
        print(f"(dry-run — 비축 {remaining}편)")
        return

    # 2) 발행 전환
    # published_at 은 localtime(KST) 으로 저장 — '오늘 이미 발행?' 체크(date('now','localtime'))와
    # 타임존을 맞춰 자정~오전 시간대 중복 방지가 어긋나지 않게 한다.
    conn.execute(
        "UPDATE curated_posts SET status='published', published_at=datetime('now','localtime') WHERE id=?",
        (cid,),
    )
    conn.commit()
    print("✓ status='published' 전환")

    # 2.5) 썸네일 (없을 때만 — 법률맛집 브랜드 카드 생성 + R2)
    #      제목 + '법률맛집' 로고 + 3인 변호사 큐레이션 정체성을 담은 통일 카드.
    #      (Unsplash 스톡사진 방식 폐기 — scripts/legal-thumbnail-card.py)
    if not have_thumb:
        try:
            card = load_card_module()
            r2_url = card.make_and_upload(cid, title, category)
            if r2_url:
                conn.execute("UPDATE curated_posts SET thumbnail_url=? WHERE id=?", (r2_url, cid))
                conn.commit()
                print(f"✓ 브랜드 카드 썸네일: {r2_url}")
            else:
                print("⚠️ 썸네일 업로드 실패 — 썸네일 없이 발행 진행")
        except Exception as e:
            print(f"⚠️ 썸네일 생성 예외 — 썸네일 없이 발행 진행: {e}")

    remaining = conn.execute(
        "SELECT COUNT(*) n FROM curated_posts WHERE status='scheduled'"
    ).fetchone()["n"]
    conn.close()
    print(f"  (남은 비축 {remaining}편)")

    # 3~4) 빌드 + 배포 — iCloud DIST 를 절대 거치지 않고, 매 실행마다 고유한 비-iCloud
    #    임시 디렉터리(tempfile.mkdtemp)에 직접 빌드(--output)한 뒤 그 스테이지를 그대로 배포한다.
    #    이전 방식(iCloud DIST 로 빌드 → 고정 /tmp 경로로 copytree)은 iCloud 쪽 DIST 에 남은
    #    충돌 디렉터리(예: 'post 2/95')를 shutil.copytree 가 스캔하다 os.scandir 이 멈추거나
    #    'Errno 11 Resource deadlock avoided' 로 실패하는 근본 원인이었다. 빌더가 직접 임시
    #    디렉터리에 쓰면 iCloud 경로를 아예 읽지 않으므로 이 클래스의 실패가 원천 차단된다.
    #    고정 경로(/tmp/legal-insight-dist)도 동시 실행 시 서로 덮어써 경쟁이 날 수 있어
    #    매 실행마다 고유한 이름(mkdtemp)을 쓴다.
    stage = Path(tempfile.mkdtemp(prefix="legal-insight-dist-"))
    try:
        out = subprocess.run(
            [sys.executable, str(BUILDER), "--output", str(stage)],
            capture_output=True, text=True)
        if out.returncode != 0:
            rollback_to_scheduled(cid)
            notify(f"⚠️ [법률맛집] 빌드 실패 — curated #{cid} «{title}». "
                   f"scheduled 로 롤백, 워치독이 재시도합니다.")
            sys.exit(f"❌ builder failed: {out.stderr[-400:]}")
        print("✓ builder rebuilt")

        out = subprocess.run(
            [str(WRANGLER), "pages", "deploy", str(stage),
             "--project-name=legal-insight", "--branch=main", "--commit-dirty=true"],
            capture_output=True, text=True, env=os.environ, timeout=300)
        if out.returncode != 0:
            rollback_to_scheduled(cid)
            notify(f"⚠️ [법률맛집] 배포 실패 — curated #{cid} «{title}». "
                   f"scheduled 로 롤백, 워치독이 재시도합니다.")
            sys.exit(f"❌ deploy failed: {out.stderr[-400:]}")
        print("✓ deployed")
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    # 5) 알림
    url = f"{SITE_URL}/post/{cid}/"
    msg = f"✅ [법률맛집] 오늘의 글 발행\n{title}\n{url}\n남은 비축: {remaining}편"
    if remaining < LOW_STOCK_THRESHOLD:
        msg += f"\n\n⚠️ 재고 {remaining}편 — 임계값({LOW_STOCK_THRESHOLD}) 미만. 보충 필요!"
    notify(msg)
    print(f"\n✅ 발행 완료: {url} (남은 비축 {remaining}편)")


if __name__ == "__main__":
    main()
