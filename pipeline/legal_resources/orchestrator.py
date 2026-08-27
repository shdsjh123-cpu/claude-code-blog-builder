"""법률 자료실 + 기관 정보 — 매일 1건 오케스트레이터.

매 실행(launchd 1일 1회):
  1) 안전 게이트(LEGAL_RES_ENABLED) 확인
  2) forms : 시드에 새로 추가된 양식을 DAILY_LIMIT 건 적재·발행 + best-effort PDF 미러
  3) info  : 하루 총 DAILY_LIMIT 건(소스 합산) 수집 → 공식 요지 그대로 발행
             1차 대법원 주요판결(scourt, 키 불필요) 우선 시도 →
             상한 미달분만 2차 법제처 OPEN API(lawgo, LAW_OC 있을 때만)로 폴백.
             둘 다 실패/미설정이어도 forms·배포는 계속(우아한 skip).
  4) 변경분(신규 건수 > 0) 있을 때만 정적 재빌드 + Cloudflare Pages 배포 — 변경 없으면
     빌드·배포를 건너뛰어 불필요한 재배포를 억제한다(no-change suppression).
  5) 텔레그램 요약 알림

비용: ANTHROPIC_API_KEY 직접 호출 0회 (요약은 법제처 공식 요지 그대로). 메인 세션 토큰만.

사용:
    python3 pipeline/legal_resources/orchestrator.py            # 정식 1회
    python3 pipeline/legal_resources/orchestrator.py --dry-run  # 수집만, 배포 X
    python3 pipeline/legal_resources/orchestrator.py --no-deploy # 빌드까지만
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

PKG = Path(__file__).resolve().parent
sys.path.insert(0, str(PKG))
import config  # noqa: E402
from fetchers import scourt_forms  # noqa: E402
from fetchers import scourt_rulings  # noqa: E402
from fetchers import lawgo_api  # noqa: E402
from mirror import r2 as mirror_r2  # noqa: E402

WRANGLER = Path.home() / ".npm-global" / "bin" / "wrangler"

# 법제처 수집 다양화 — 날짜에 따라 타깃·질의를 회전(천편일률 방지)
INFO_ROTATION = [
    ("prec", "임대차"), ("prec", "손해배상"), ("prec", "상속"),
    ("prec", "부동산"), ("expc", ""), ("prec", "임금"),
    ("prec", "교통사고"), ("prec", "이혼"), ("expc", "건축"),
    ("prec", "사기"),
]


def _kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def log(msg: str) -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = f"[{_kst_now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    with open(config.LOG_DIR / "orchestrator.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def notify(text: str) -> None:
    import os
    token = os.getenv("TG_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
    chat = os.getenv("TG_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps({"chat_id": chat, "text": text}).encode(),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=15)
    except Exception as e:
        log(f"⚠️ 텔레그램 실패: {e}")


def _conn():
    c = sqlite3.connect(config.DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def _record_run(source, section, fetched, inserted, skipped, error=""):
    with _conn() as c:
        c.execute(
            "INSERT INTO fetch_log(source,section,fetched,inserted,skipped,error) "
            "VALUES (?,?,?,?,?,?)",
            (source, section, fetched, inserted, skipped, error),
        )
        c.commit()


# ─────────────────────────────────────────────────────────
# 2) forms
# ─────────────────────────────────────────────────────────
def run_forms(limit: int) -> int:
    res = scourt_forms.upsert_forms(limit=limit)
    log(f"forms upsert: +{res['inserted']} new, {res['updated']} updated "
        f"(seed {res['total_seed']})")
    _record_run("scourt", "forms", res["total_seed"], res["inserted"], res["skipped"])

    # best-effort: source_file_url 있는데 아직 미러 없는 published 양식 1~2건 미러
    mirrored = 0
    with _conn() as c:
        targets = c.execute(
            "SELECT id, slug, source_file_url FROM forms "
            "WHERE status='published' AND mirror_url IS NULL "
            "AND source_file_url IS NOT NULL AND source_file_url != '' LIMIT 2"
        ).fetchall()
    for t in targets:
        info = mirror_r2.mirror_pdf(t["slug"], t["source_file_url"])
        if info:
            with _conn() as c:
                c.execute(
                    "UPDATE forms SET mirror_url=?, mirror_key=?, file_bytes=?, "
                    "content_hash=? WHERE id=?",
                    (info["mirror_url"], info["mirror_key"], info["file_bytes"],
                     info["content_hash"], t["id"]),
                )
                c.commit()
            mirrored += 1
            log(f"  mirrored: {t['slug']} → {info['mirror_url']}")
    return res["inserted"] + mirrored


# ─────────────────────────────────────────────────────────
# 3) info (법제처)
# ─────────────────────────────────────────────────────────
def _existing_ids(source: str) -> set:
    with _conn() as c:
        return {r["external_id"] for r in c.execute(
            "SELECT external_id FROM gov_contents WHERE source=?", (source,))}


def _insert_info(row: dict) -> bool:
    status = "published" if config.auto_publish() else "ready_to_publish"
    pub = "datetime('now','localtime')" if status == "published" else "NULL"
    try:
        with _conn() as c:
            c.execute(
                f"""INSERT INTO gov_contents
                   (slug,title,source,source_type,category,summary,body_md,key_points,
                    keywords,official_url,external_id,published_date,status,published_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,{pub})""",
                (row["slug"], row["title"], row["source"], row["source_type"],
                 row.get("category"), row.get("summary"), row.get("body_md"),
                 row.get("key_points"), row.get("keywords"), row["official_url"],
                 row["external_id"], row.get("published_date"), status),
            )
            c.commit()
        return True
    except sqlite3.IntegrityError:
        return False  # 중복 slug/external_id


def _run_info_scourt(limit: int) -> int:
    """1차 소스: 대법원 주요판결(판례속보) — LAW_OC 키 불필요, 항상 시도한다."""
    have = _existing_ids("scourt")
    try:
        candidates = scourt_rulings.latest(limit=limit, existing_ids=have)
    except scourt_rulings.ScourtError as e:
        log(f"info(scourt) 수집 실패: {e}")
        _record_run("scourt", "info", 0, 0, 0, str(e)[:200])
        return 0

    inserted = 0
    for row in candidates:
        if inserted >= limit:
            break
        # scourt_rulings.latest 가 existing_ids 로 이미 걸러주지만, 같은 프로세스 내
        # 반복 호출(테스트·재시도)에서도 절대 중복 삽입하지 않도록 이중으로 확인한다.
        if row["external_id"] in have:
            continue
        if _insert_info(row):
            inserted += 1
            have.add(row["external_id"])
            log(f"  info(scourt) +1: {row['title'][:50]}")
    _record_run("scourt", "info", len(candidates), inserted, len(candidates) - inserted)
    return inserted


def _run_info_lawgo(limit: int) -> int:
    """2차(선택) 소스: 법제처 OPEN API — LAW_OC 키가 있고, 1차 소스로 상한을
    채우지 못했을 때만 폴백으로 호출한다."""
    if not config.LAW_OC:
        log("info(lawgo) skip: LAW_OC 미설정 — 대법원 소스만으로 진행")
        return 0

    doy = _kst_now().timetuple().tm_yday
    target, query = INFO_ROTATION[doy % len(INFO_ROTATION)]
    src = "scourt" if target == "prec" else "moleg"
    try:
        candidates = lawgo_api.latest(target, query, limit=20)
    except lawgo_api.LawGoError as e:
        log(f"info(lawgo) 수집 실패: {e}")
        _record_run("lawgo", "info", 0, 0, 0, str(e)[:200])
        notify(f"⚠️ [법률자료] 법제처 수집 실패: {e}")
        return 0

    have = _existing_ids(src)
    inserted = 0
    for row in candidates:
        if inserted >= limit:
            break
        if row["external_id"] in have:
            continue
        try:
            if target == "prec":
                row = lawgo_api.enrich_prec(row)
            else:
                row = lawgo_api.enrich_expc(row)
        except Exception as e:
            log(f"  enrich 실패({row['external_id']}): {e}")
            continue
        if not (row.get("summary") or row.get("body_md")):
            continue  # 요지 없는 건 skip
        if _insert_info(row):
            inserted += 1
            have.add(row["external_id"])
            log(f"  info(lawgo) +1: [{target}/{query or '최신'}] {row['title'][:50]}")
    _record_run("lawgo", "info", len(candidates), inserted, len(candidates) - inserted)
    return inserted


def run_info(limit: int) -> int:
    """정보(gov_contents) 하루 총 상한 = limit (소스 합산, 소스별 상한이 아니다).

    1차: 대법원 주요판결(scourt) — 키 불필요, 항상 우선 시도.
    2차: 법제처 OPEN API(lawgo) — LAW_OC 설정 시에만, 1차가 상한을 못 채웠을 때만 폴백.
    """
    config.load_env()
    inserted = _run_info_scourt(limit)
    remaining = limit - inserted
    if remaining <= 0:
        return inserted
    inserted += _run_info_lawgo(remaining)
    return inserted


# ─────────────────────────────────────────────────────────
# 4) 빌드 + 배포 (legal-daily-publish 와 동일 방식)
# ─────────────────────────────────────────────────────────
def rebuild_and_deploy(deploy: bool) -> bool:
    """iCloud DIST 를 절대 거치지 않고, 매 실행마다 고유한 비-iCloud 임시 디렉터리에
    직접 빌드(--output)한 뒤 그 스테이지를 그대로 배포한다. (legal-daily-publish.py 와 동일 방식)

    이전 방식(iCloud DIST 로 빌드 → 고정 /tmp 경로로 copytree)은 iCloud DIST 에 남은 충돌
    디렉터리를 shutil.copytree 가 스캔하다 멈추거나 'Errno 11 Resource deadlock avoided' 로
    실패하는 근본 원인이었다. 고정 경로도 동시 실행 시 경쟁이 나므로 mkdtemp 로 매번 고유하게 만든다.
    """
    stage = Path(tempfile.mkdtemp(prefix="legal-insight-dist-res-"))
    try:
        out = subprocess.run(
            [sys.executable, str(config.BUILDER), "--output", str(stage)],
            capture_output=True, text=True)
        if out.returncode != 0:
            log(f"❌ build 실패: {out.stderr[-300:]}")
            notify("❌ [법률자료] 빌드 실패 — 수동 확인 필요")
            return False
        log("✓ 정적 재빌드 완료")
        if not deploy:
            return True
        if not WRANGLER.exists():
            log(f"⚠️ wrangler 없음({WRANGLER}) — 배포 skip")
            return True
        import os
        out = subprocess.run(
            [str(WRANGLER), "pages", "deploy", str(stage),
             "--project-name=legal-insight", "--branch=main", "--commit-dirty=true"],
            capture_output=True, text=True, env=os.environ, timeout=300)
        if out.returncode != 0:
            log(f"❌ deploy 실패: {out.stderr[-300:]}")
            notify("❌ [법률자료] 배포 실패 — 수동 배포 필요")
            return False
        log("✓ Cloudflare Pages 배포 완료")
        return True
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="수집만, 빌드·배포 X")
    ap.add_argument("--no-deploy", action="store_true", help="빌드까지만, 배포 X")
    ap.add_argument("--force", action="store_true", help="게이트 무시")
    args = ap.parse_args()

    config.load_env()
    if not config.enabled() and not args.force:
        log("게이트 OFF (LEGAL_RES_ENABLED!=1) — 종료. (--force 로 무시 가능)")
        return

    log("=== 법률 자료실/정보 일일 실행 시작 ===")
    n_forms = run_forms(config.DAILY_LIMIT)
    n_info = run_info(config.DAILY_LIMIT)
    changed = (n_forms + n_info) > 0

    if args.dry_run:
        log(f"(dry-run) forms+{n_forms} / info+{n_info} — 빌드·배포 생략")
        return

    if changed or args.force:
        rebuild_and_deploy(deploy=not args.no_deploy)
    else:
        log("변경 없음 — 빌드·배포 생략")

    with _conn() as c:
        tot_f = c.execute("SELECT COUNT(*) n FROM forms WHERE status='published'").fetchone()["n"]
        tot_i = c.execute("SELECT COUNT(*) n FROM gov_contents WHERE status='published'").fetchone()["n"]
    msg = (f"✅ [법률자료] 일일 실행\n"
           f"신규: 양식 +{n_forms} / 정보 +{n_info}\n"
           f"누적: 양식 {tot_f}종 · 정보 {tot_i}건\n"
           f"{config.SITE_URL}/forms/  ·  {config.SITE_URL}/info/")
    if changed:
        notify(msg)
    log(f"=== 완료: 양식+{n_forms} 정보+{n_info} (누적 {tot_f}/{tot_i}) ===")


if __name__ == "__main__":
    main()
