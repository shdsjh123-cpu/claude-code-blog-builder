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
sys.path.insert(0, str(ROOT))
from pipeline.legal_news.seo import audit_store as seo_audit_store  # noqa: E402
from pipeline.legal_news.seo import preflight as seo_preflight  # noqa: E402

# DB 는 iCloud 밖(로컬)에 둔다. iCloud 안 SQLite 는 용량압박 시 -wal/-shm 이 퇴거(dataless)되어
# 'disk I/O error' 로 죽고, 이후 launchd 가 exit 0 으로 위장해 무음 중단된다 (2026-07-28~08-01 6일 실증).
DB_PATH = Path(os.getenv("LEGAL_NEWS_DB", Path.home() / "automation" / "blog-db" / "legal_news.db"))
BUILDER = ROOT / "public_site" / "legal_insight" / "builder.py"
WRANGLER = Path.home() / ".npm-global" / "bin" / "wrangler"
SITE_URL = "https://harvester.cloud"
LOW_STOCK_THRESHOLD = 7

# SEO 프리플라이트 게이트 모드 — 기본은 shadow(관찰만, 절대 차단하지 않음).
# enforce 로 바꾸면 결정적 블로커(예: information_gain 근거 결측)에서만 fail-closed.
# docs/seo-preflight.md 참조 — search_intent/information_gain 은 아직 생성
# 파이프라인이 채우지 않는 선택 필드라, enforce 전환 전에는 그 필드를 채우는
# 별도 작업(Keyword Exposure Net/GSC 연동)이 선행돼야 한다.
SEO_PREFLIGHT_MODE = os.getenv("SEO_PREFLIGHT_MODE", "shadow").strip().lower()


def _build_seo_candidate(row: dict) -> dict:
    """curated_posts 행 → 프리플라이트 후보 dict.

    search_intent/information_gain 은 현재 스키마·생성기가 채우지 않는 선택
    필드라 거의 항상 결측이다 — shadow 모드에서는 그래서 관찰만 하고 절대
    발행을 막지 않는다. Keyword Exposure Net/GSC 연동이 채워주면 enforce
    전환이 가능해진다.
    """
    return {
        "title": row.get("title") or "",
        "meta_description": row.get("meta_description") or "",
        "search_intent": row.get("search_intent"),
        "information_gain": row.get("information_gain"),
    }


def _fetch_existing_corpus(conn: sqlite3.Connection, exclude_id: int) -> list[dict]:
    """이미 발행된(published) 다른 글들 — 존재가 보장된 URL만 internal-link 후보로 노출.

    SELECT * 를 쓰는 이유: meta_description 은 선택적으로 없을 수도 있는
    최소 스키마(예: 옛 테스트 DB)에서도 이 조회가 깨지지 않아야 하기 때문.
    """
    rows = conn.execute(
        "SELECT * FROM curated_posts WHERE status='published' AND id != ? ORDER BY id ASC",
        (exclude_id,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        out.append({
            "id": d["id"],
            "title": d["title"],
            "meta_description": d.get("meta_description") or "",
            "url": f"{SITE_URL}/post/{d['id']}/",
        })
    return out


def run_seo_preflight(conn: sqlite3.Connection, row: dict, cid: int, title: str) -> bool:
    """발행 전 SEO 프리플라이트 실행 + 감사 기록. True 면 (enforce 차단으로) 발행을 중단해야 한다.

    shadow(기본): 관찰·기록만 — 절대 발행을 막지 않는다.
    enforce: 결정적 블로커가 있을 때만 발행을 막는다(모델 자기보고 아님).
    """
    candidate = _build_seo_candidate(row)
    existing_corpus = _fetch_existing_corpus(conn, exclude_id=cid)
    report = seo_preflight.evaluate_candidate(candidate, existing_corpus)
    decision = seo_preflight.gate_decision(report, mode=SEO_PREFLIGHT_MODE)
    seo_audit_store.record_audit(DB_PATH, cid, decision["mode"], decision["blocked"], report)
    print(f"ℹ️ SEO preflight[{decision['mode']}]: status={report['status']} reasons={report['reasons']}")
    if decision["blocked"]:
        print(f"⛔ SEO 프리플라이트(enforce) 차단 — curated #{cid} «{title}»: {report['reasons']}")
        notify(
            f"⚠️ [법률맛집] SEO 프리플라이트 차단(enforce) — curated #{cid} «{title}». "
            f"reasons={report['reasons']}"
        )
        return True
    return False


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
    # SELECT * 를 쓰는 이유: meta_description 은 프리플라이트 후보에 반드시 실려야
    # 하지만(과거엔 컬럼 목록에서 누락돼 항상 빈 문자열로 취급됐다 — 회귀 버그),
    # meta_description 이 없는 최소 스키마(예: 옛 테스트 DB)에서도 이 조회가
    # 깨지지 않아야 한다(_fetch_existing_corpus 와 동일한 이유, 위 참조).
    row = conn.execute(
        "SELECT * FROM curated_posts "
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

    # 1.5) SEO 프리플라이트 — shadow(기본)는 관찰·기록만, enforce 는 결정적
    #      블로커에서만 fail-closed. 상태는 변경 전이므로 차단 시 아무 롤백도
    #      필요 없다(비축 큐에 그대로 남는다).
    if run_seo_preflight(conn, dict(row), cid, title):
        conn.close()
        sys.exit("❌ seo preflight blocked (enforce)")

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
