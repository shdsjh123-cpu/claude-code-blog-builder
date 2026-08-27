"""법원 양식 적재기 — data/forms_seed.json → forms 테이블 (upsert by slug).

풀스크랩 대신 시드 목록+증분 방식: 새 양식은 forms_seed.json 에 1개 추가하면
다음 일일 실행에서 자동 적재된다. 구글이 색인하는 것은 PDF 가 아니라 양식별
설명(랜딩) 페이지이므로, description_md 가 핵심 SEO 자산이다.

미러(R2 PDF 업로드)는 orchestrator 가 별도로(best-effort) 수행한다.

외부 의존: 0.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402


def load_seed() -> list[dict]:
    data = json.loads(config.SEED_FORMS_PATH.read_text(encoding="utf-8"))
    return [f for f in data.get("forms", []) if f.get("slug") and f.get("title")]


def upsert_forms(limit: int | None = None) -> dict:
    """시드의 양식을 forms 테이블에 upsert. 새로 들어온 slug 만 inserted 카운트.

    limit: 한 번에 새로 넣을 최대 건수(일일 1건 요구 충족용). None=전부.
    """
    seed = load_seed()
    inserted, updated, skipped = 0, 0, 0
    with sqlite3.connect(config.DB_PATH) as c:
        c.row_factory = sqlite3.Row
        existing = {r["slug"] for r in c.execute("SELECT slug FROM forms")}
        status = "published" if config.auto_publish() else "ready_to_publish"
        for f in seed:
            slug = f["slug"]
            if slug in existing:
                # 메타 변경분만 갱신(상태·미러는 보존)
                c.execute(
                    """UPDATE forms SET title=?, category=?, source=?, summary=?,
                       description_md=?, keywords=?, official_url=?, related_law=?,
                       source_file_url=COALESCE(NULLIF(?,''), source_file_url),
                       updated_at=datetime('now','localtime')
                       WHERE slug=?""",
                    (f["title"], f.get("category", "etc"), f.get("source", "scourt"),
                     f.get("summary"), f.get("description_md"), f.get("keywords"),
                     f["official_url"], f.get("related_law"),
                     f.get("source_file_url", ""), slug),
                )
                updated += 1
                continue
            if limit is not None and inserted >= limit:
                skipped += 1
                continue
            c.execute(
                """INSERT INTO forms
                   (slug, title, category, source, summary, description_md, keywords,
                    official_url, source_file_url, related_law, status,
                    published_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,
                           CASE WHEN ?='published' THEN datetime('now','localtime') ELSE NULL END)""",
                (slug, f["title"], f.get("category", "etc"), f.get("source", "scourt"),
                 f.get("summary"), f.get("description_md"), f.get("keywords"),
                 f["official_url"], f.get("source_file_url", ""), f.get("related_law"),
                 status, status),
            )
            inserted += 1
        c.commit()
    return {"inserted": inserted, "updated": updated, "skipped": skipped,
            "total_seed": len(seed)}


if __name__ == "__main__":
    config.load_env()
    lim = int(sys.argv[1]) if len(sys.argv) > 1 else None
    print(upsert_forms(limit=lim))
