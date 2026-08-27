"""legal-news-curator 진입점.

지원 동작:
  --job fetch       — 변호사 3인 RSS 폴링 + 본문 크롤 + DB 적재
  --job tag         — 미분류 글 카테고리·키워드 분류 (Claude Sonnet)
  --job cluster     — format 별 클러스터 생성
  --job status      — DB 통계 (lawyers / source_posts / clusters / curated_posts / runs)

CLI 예:
  python -m pipeline.legal_news.orchestrator --job fetch --lawyer shinminho --limit 5
  python -m pipeline.legal_news.orchestrator --job fetch --all --limit 10
  python -m pipeline.legal_news.orchestrator --job tag --limit 20
  python -m pipeline.legal_news.orchestrator --job cluster --format news
  python -m pipeline.legal_news.orchestrator --job status
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time

from pipeline.legal_news.config import DB_PATH, FORMAT_CONFIG
from pipeline.legal_news.db.migrate import get_conn
from pipeline.legal_news.db.migrate import run as run_migrate

log = logging.getLogger("legal_news.orchestrator")


def _record_run(job: str, started_at_iso: str, status: str, metrics: dict, error: str | None) -> None:
    conn = get_conn(DB_PATH)
    try:
        conn.execute(
            """
            INSERT INTO runs (job, started_at, finished_at, status, metrics, error)
            VALUES (?, ?, datetime('now'), ?, ?, ?)
            """,
            (job, started_at_iso, status, json.dumps(metrics, ensure_ascii=False), error),
        )
    finally:
        conn.close()


def job_fetch(*, lawyer: str | None, all_: bool, limit: int | None) -> dict:
    from pipeline.legal_news.fetcher.naver_blog import fetch_all, fetch_lawyer
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        if all_:
            results = fetch_all(limit_per_lawyer=limit)
        elif lawyer:
            results = [fetch_lawyer(lawyer, limit=limit)]
        else:
            raise ValueError("--lawyer or --all required")
        summary = {
            "total_new":     sum(r.new_posts     for r in results),
            "total_updated": sum(r.updated_posts for r in results),
            "total_skipped": sum(r.skipped_posts for r in results),
            "total_errors":  sum(len(r.errors)   for r in results),
            "per_lawyer":    [r.as_dict() for r in results],
        }
        _record_run("fetcher", started, "success", summary, None)
        return summary
    except Exception as e:
        _record_run("fetcher", started, "failed", {}, str(e))
        raise


def job_tag(*, limit: int) -> dict:
    from pipeline.legal_news.tagger.classify import classify_unprocessed
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        n = classify_unprocessed(limit)
        summary = {"classified": n}
        _record_run("tagger", started, "success", summary, None)
        return summary
    except Exception as e:
        _record_run("tagger", started, "failed", {}, str(e))
        raise


def _format_to_generator(format: str):
    """format → generate_for_cluster 함수 매핑."""
    if format == "news":
        from pipeline.legal_news.generator.news import generate_for_cluster
    elif format == "compare":
        from pipeline.legal_news.generator.compare import generate_for_cluster
    elif format == "faq":
        from pipeline.legal_news.generator.faq import generate_for_cluster
    elif format == "weekly":
        from pipeline.legal_news.generator.weekly import generate_for_cluster
    else:
        raise ValueError(f"unknown format: {format}")
    return generate_for_cluster


def job_generate(*, cluster_id: int | None, format: str, count: int) -> dict:
    """Generate curated drafts.

    --cluster-id 단일 클러스터: 그 클러스터의 format을 사용.
    --format + --count: 해당 format의 미사용 클러스터에서 N편.
    """
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        drafts = []
        if cluster_id is not None:
            # 클러스터의 format으로 generator 결정
            conn = get_conn(DB_PATH)
            try:
                row = conn.execute(
                    "SELECT format FROM clusters WHERE id = ?", (cluster_id,)
                ).fetchone()
                if row is None:
                    raise ValueError(f"cluster {cluster_id} not found")
                cluster_format = row["format"]
            finally:
                conn.close()
            gen_fn = _format_to_generator(cluster_format)
            drafts.append(gen_fn(cluster_id))
        else:
            conn = get_conn(DB_PATH)
            try:
                rows = conn.execute(
                    "SELECT id FROM clusters WHERE format = ? AND used_in_curated IS NULL "
                    "ORDER BY id LIMIT ?",
                    (format, count),
                ).fetchall()
                ids = [r["id"] for r in rows]
            finally:
                conn.close()
            gen_fn = _format_to_generator(format)
            for cid in ids:
                drafts.append(gen_fn(cid))
        summary = {"generated": len(drafts), "drafts": drafts}
        _record_run("generator", started, "success", summary, None)
        return summary
    except Exception as e:
        _record_run("generator", started, "failed", {}, str(e))
        raise


def job_cluster(*, format: str, threshold: float | None) -> dict:
    from pipeline.legal_news.cluster.similarity import cluster_for_format
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        clusters = cluster_for_format(format, threshold=threshold)
        summary = {
            "format": format,
            "clusters_created": len(clusters),
            "ids": [c["id"] for c in clusters],
        }
        _record_run("cluster", started, "success", summary, None)
        return summary
    except Exception as e:
        _record_run("cluster", started, "failed", {}, str(e))
        raise


def job_stock(*, format: str, count: int) -> dict:
    """비축 모드 — 채팅 세션 (구독)에서 N편 draft + image까지 일괄.

    각 편은 status='draft' 로 저장됨. 사용자가 viewer에서
    '발행 OK' 클릭 시 status='ready_to_publish' 로 변경.

    동작:
      1. (있으면) 미사용 cluster 1개 사용 / 없으면 새로 클러스터 1개 생성
      2. generate (해당 format) — retry 포함
      3. image 첨부
      4. status='draft' 유지 (사용자 검수 대기)
      5. count 만큼 반복
    """
    from pipeline.legal_news.cluster.similarity import cluster_for_format
    from pipeline.legal_news.image.select import select_image_for_post

    started = time.strftime("%Y-%m-%d %H:%M:%S")
    produced: list[dict] = []
    try:
        gen_fn = _format_to_generator(format)
        for i in range(count):
            # 미사용 클러스터
            conn = get_conn(DB_PATH)
            try:
                row = conn.execute(
                    "SELECT id FROM clusters WHERE format = ? AND used_in_curated IS NULL "
                    "ORDER BY id LIMIT 1",
                    (format,),
                ).fetchone()
            finally:
                conn.close()
            if row is None:
                created = cluster_for_format(format)
                if not created:
                    produced.append({"index": i, "status": "no_candidates"})
                    break
                cluster_id = created[0]["id"]
            else:
                cluster_id = row["id"]

            draft = gen_fn(cluster_id)
            post_id = draft.get("curated_post_id")
            if not post_id:
                produced.append({"index": i, "status": "generate_failed", "raw": draft})
                continue

            entry = {
                "index": i,
                "cluster_id": cluster_id,
                "curated_post_id": post_id,
                "ad_check_passed": bool(draft.get("ad_check", {}).get("passed")),
                "char_count": draft.get("char_count"),
                "cost_krw": draft.get("cost_krw"),
                "status": "draft",
            }
            try:
                img = select_image_for_post(post_id)
                entry["image_url"] = img.get("thumbnail_url")
            except Exception as e:
                log.warning("image fail post=%s: %s", post_id, e)
                entry["image_error"] = str(e)
            produced.append(entry)

        summary = {
            "format": format,
            "requested": count,
            "produced": len(produced),
            "items": produced,
        }
        _record_run("stock", started, "success", summary, None)
        return summary
    except Exception as e:
        _record_run("stock", started, "failed", {"produced": produced}, str(e))
        raise


def job_publish_pending(*, format: str) -> dict:
    """비축 모드 cron 진입점 — DB에서 가장 오래된 ready_to_publish 1편 발행.

    없으면 조용히 skip + 'no_pending' 반환 (사용자 결정 OQ-A1).
    """
    from pipeline.legal_news.publish.ahadb_legal import publish_post

    started = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        conn = get_conn(DB_PATH)
        try:
            row = conn.execute(
                "SELECT id, title FROM curated_posts "
                "WHERE format = ? AND status = 'ready_to_publish' "
                "ORDER BY created_at ASC LIMIT 1",
                (format,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            summary = {"format": format, "status": "no_pending",
                       "message": "no ready_to_publish post — silently skip"}
            _record_run("publish_pending", started, "success", summary, None)
            return summary
        post_id = row["id"]
        out = publish_post(post_id)
        summary = {
            "format": format,
            "status": "published",
            "curated_post_id": post_id,
            "ahadb_post_id": out.get("ahadb_post_id"),
            "url": out.get("url"),
            "title": row["title"],
        }
        _record_run("publish_pending", started, "success", summary, None)
        return summary
    except Exception as e:
        _record_run("publish_pending", started, "failed", {"format": format}, str(e))
        raise


def job_run_publish(*, format: str, auto_publish: bool, with_image: bool = True) -> dict:
    """End-to-end 1편 발행 사이클 — cron 진입점.

    1. 미사용 클러스터 1개 찾기 (없으면 cluster 호출하여 새로 생성)
    2. generate (해당 format)
    3. image 첨부
    4. publish (auto_publish=True 일 때만)

    auto_publish=False 면 draft + image까지만. 운영 도메인 연결 전 안전 모드.
    """
    from pipeline.legal_news.cluster.similarity import cluster_for_format
    from pipeline.legal_news.image.select import select_image_for_post
    from pipeline.legal_news.publish.ahadb_legal import publish_post

    started = time.strftime("%Y-%m-%d %H:%M:%S")
    metrics: dict = {"format": format, "auto_publish": auto_publish}
    try:
        # 1) 미사용 클러스터
        conn = get_conn(DB_PATH)
        try:
            row = conn.execute(
                "SELECT id FROM clusters WHERE format = ? AND used_in_curated IS NULL "
                "ORDER BY id LIMIT 1",
                (format,),
            ).fetchone()
        finally:
            conn.close()

        if row is None:
            log.info("no unused cluster for %s, creating...", format)
            created = cluster_for_format(format)
            if not created:
                metrics["status"] = "no_candidates"
                _record_run("run_publish", started, "partial", metrics, None)
                return metrics
            cluster_id = created[0]["id"]
        else:
            cluster_id = row["id"]
        metrics["cluster_id"] = cluster_id

        # 2) generate (format-dispatch)
        gen_fn = _format_to_generator(format)
        draft = gen_fn(cluster_id)
        post_id = draft.get("curated_post_id")
        if not post_id:
            raise RuntimeError(f"generate failed: {draft}")
        metrics["curated_post_id"] = post_id
        metrics["ad_check_passed"] = bool(draft.get("ad_check", {}).get("passed"))
        metrics["char_count"] = draft.get("char_count")
        metrics["cost_krw"] = draft.get("cost_krw")

        # 3) image
        if with_image:
            try:
                img = select_image_for_post(post_id)
                metrics["image_url"] = img.get("thumbnail_url")
            except Exception as e:
                log.warning("image fail post=%s: %s", post_id, e)
                metrics["image_error"] = str(e)

        # 4) publish (게이트)
        if auto_publish and metrics.get("ad_check_passed"):
            try:
                pub = publish_post(post_id)
                metrics["ahadb_post_id"] = pub.get("ahadb_post_id")
                metrics["ahadb_url"] = pub.get("url")
                metrics["status"] = "published"
            except Exception as e:
                log.warning("publish fail post=%s: %s", post_id, e)
                metrics["publish_error"] = str(e)
                metrics["status"] = "publish_failed"
        else:
            metrics["status"] = "draft_only"
            if not auto_publish:
                metrics["reason"] = "auto_publish disabled (LEGAL_NEWS_AUTO_PUBLISH != 1)"
            else:
                metrics["reason"] = "ad_check not passed"

        _record_run("run_publish", started, "success", metrics, None)
        return metrics
    except Exception as e:
        _record_run("run_publish", started, "failed", metrics, str(e))
        raise


def job_status() -> dict:
    conn = get_conn(DB_PATH)
    try:
        def one(sql: str, *args) -> int:
            r = conn.execute(sql, args).fetchone()
            return r[0] if r else 0
        per_lawyer = conn.execute(
            "SELECT lawyer_slug, COUNT(*) c FROM source_posts GROUP BY lawyer_slug"
        ).fetchall()
        per_cat = conn.execute(
            "SELECT primary_category, COUNT(*) c FROM source_posts "
            "WHERE primary_category IS NOT NULL GROUP BY primary_category"
        ).fetchall()
        per_fmt = conn.execute(
            "SELECT format, COUNT(*) c FROM clusters GROUP BY format"
        ).fetchall()
        recent = conn.execute(
            "SELECT job, started_at, status FROM runs ORDER BY id DESC LIMIT 5"
        ).fetchall()
        return {
            "lawyers": one("SELECT COUNT(*) FROM lawyers"),
            "source_posts": one("SELECT COUNT(*) FROM source_posts"),
            "source_posts_alive": one("SELECT COUNT(*) FROM source_posts WHERE is_alive=1"),
            "source_posts_classified": one(
                "SELECT COUNT(*) FROM source_posts WHERE primary_category IS NOT NULL"
            ),
            "per_lawyer":    {r["lawyer_slug"]: r["c"] for r in per_lawyer},
            "per_category":  {r["primary_category"]: r["c"] for r in per_cat},
            "clusters":      one("SELECT COUNT(*) FROM clusters"),
            "clusters_per_format": {r["format"]: r["c"] for r in per_fmt},
            "curated_posts": one("SELECT COUNT(*) FROM curated_posts"),
            "curated_published": one("SELECT COUNT(*) FROM curated_posts WHERE status='published'"),
            "recent_runs": [dict(r) for r in recent],
        }
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True,
                    choices=["fetch", "tag", "cluster", "generate", "image", "publish",
                             "regenerate", "run_publish", "stock", "publish_pending",
                             "status", "migrate"])
    ap.add_argument("--auto-publish", action="store_true",
                    help="run_publish: ad_check 통과 시 자동 ahaDB 발행")
    ap.add_argument("--skip-image", action="store_true",
                    help="run_publish: 이미지 단계 skip")
    ap.add_argument("--lawyer", help="fetch: 변호사 슬러그")
    ap.add_argument("--all", action="store_true", help="fetch: 전체 변호사")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--format", default="news", choices=list(FORMAT_CONFIG))
    ap.add_argument("--threshold", type=float, default=None)
    ap.add_argument("--cluster-id", type=int, default=None,
                    help="generate: 단일 클러스터 ID")
    ap.add_argument("--count", type=int, default=1, help="generate: 미사용 클러스터에서 N편")
    ap.add_argument("--post-id", type=int, default=None,
                    help="image/publish: curated_posts.id")
    ap.add_argument("--force", action="store_true", help="publish: ad_check 미통과도 발행")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s: %(message)s")

    if args.job == "migrate":
        run_migrate()
        return

    out: dict
    if args.job == "fetch":
        out = job_fetch(lawyer=args.lawyer, all_=args.all, limit=args.limit)
    elif args.job == "tag":
        out = job_tag(limit=args.limit or 20)
    elif args.job == "cluster":
        out = job_cluster(format=args.format, threshold=args.threshold)
    elif args.job == "generate":
        out = job_generate(cluster_id=args.cluster_id, format=args.format, count=args.count)
    elif args.job == "regenerate":
        # 기존 draft 삭제 후 같은 cluster로 재생성 (retry 로직 사용)
        if not args.cluster_id:
            raise SystemExit("--cluster-id required for regenerate")
        conn = get_conn(DB_PATH)
        try:
            conn.execute("DELETE FROM curated_posts WHERE cluster_id = ?", (args.cluster_id,))
            conn.execute("UPDATE clusters SET used_in_curated = NULL WHERE id = ?",
                         (args.cluster_id,))
        finally:
            conn.close()
        out = job_generate(cluster_id=args.cluster_id, format=args.format, count=1)
    elif args.job == "image":
        from pipeline.legal_news.image.select import select_image_for_post
        if not args.post_id:
            raise SystemExit("--post-id required for image")
        out = select_image_for_post(args.post_id)
    elif args.job == "publish":
        from pipeline.legal_news.publish.ahadb_legal import publish_post
        if not args.post_id:
            raise SystemExit("--post-id required for publish")
        out = publish_post(args.post_id, force=args.force)
    elif args.job == "run_publish":
        # auto_publish는 CLI flag 또는 환경변수 둘 중 하나로 활성화
        auto = args.auto_publish or (os.getenv("LEGAL_NEWS_AUTO_PUBLISH") == "1")
        out = job_run_publish(format=args.format, auto_publish=auto,
                              with_image=not args.skip_image)
    elif args.job == "stock":
        out = job_stock(format=args.format, count=args.count)
    elif args.job == "publish_pending":
        out = job_publish_pending(format=args.format)
    elif args.job == "status":
        out = job_status()
    else:
        raise SystemExit(f"unknown job: {args.job}")

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
