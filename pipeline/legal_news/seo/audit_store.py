"""SEO 프리플라이트 감사 기록 — stdlib sqlite3 전용, 읽기/쓰기(read-back) 지원.

발행 파이프라인이 shadow/enforce 어느 모드로 돌았든, 프리플라이트가 무엇을
관찰하고 무엇을 결정했는지는 항상 영속화되어 나중에 조회할 수 있어야 한다 —
그 순간의 모델 자기보고를 그냥 신뢰하고 넘어가지 않기 위함이다.

테이블은 최초 기록 시 idempotent 하게(CREATE TABLE IF NOT EXISTS) 생성되므로,
스키마 마이그레이션 전의 임시/테스트 DB에서도 바로 동작한다.
"""

from __future__ import annotations

import json
import sqlite3

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS seo_preflight_audits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  curated_post_id INTEGER,
  mode TEXT NOT NULL,
  status TEXT NOT NULL,
  blocked INTEGER NOT NULL,
  report_json TEXT NOT NULL,
  created_at TEXT DEFAULT (datetime('now'))
);
"""


def _connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(_CREATE_SQL)
    return conn


def record_audit(db_path, curated_post_id, mode, blocked, report) -> int:
    conn = _connect(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO seo_preflight_audits "
            "(curated_post_id, mode, status, blocked, report_json) VALUES (?, ?, ?, ?, ?)",
            (
                curated_post_id,
                mode,
                report["status"],
                1 if blocked else 0,
                json.dumps(report, ensure_ascii=False),
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _row_to_dict(row):
    d = dict(row)
    d["blocked"] = bool(d["blocked"])
    d["report"] = json.loads(d.pop("report_json"))
    return d


def read_audit(db_path, audit_id):
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM seo_preflight_audits WHERE id = ?", (audit_id,)
        ).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        conn.close()


def read_latest_audit_for_post(db_path, curated_post_id):
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM seo_preflight_audits WHERE curated_post_id = ? "
            "ORDER BY id DESC LIMIT 1",
            (curated_post_id,),
        ).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        conn.close()
