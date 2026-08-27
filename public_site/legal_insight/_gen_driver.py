#!/usr/bin/env python3
"""비용 0 생성 드라이버 (2026-06-08).

구독 세션(메인 Claude)이 직접 본문을 작성하고, 파이프라인의
render_html/jsonld/ad_check/save_draft 로직만 재사용한다.
API(call_claude) 호출을 작성 텍스트로 대체 → ANTHROPIC_API_KEY 비용 0.

사용:
  # 1) 클러스터 소스 프롬프트 출력 (작성용 컨텍스트)
  python _gen_driver.py show <cluster_id>

  # 2) 작성 텍스트 파일로 글 생성+저장 (status=draft, ad_check 반영)
  python _gen_driver.py apply <cluster_id> <text_file>

  # 3) 사용 가능한 미사용 클러스터 목록
  python _gen_driver.py clusters
"""
import sys, json, importlib
from pathlib import Path

PROJ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJ))

from pipeline.legal_news.config import DB_PATH
from pipeline.legal_news.db.migrate import get_conn

FMT_MODULE = {
    "news": "news", "compare": "compare", "faq": "faq", "weekly": "weekly",
}

def _cluster_format(cid: int) -> str:
    conn = get_conn(DB_PATH)
    try:
        row = conn.execute("SELECT format FROM clusters WHERE id=?", (cid,)).fetchone()
    finally:
        conn.close()
    if not row:
        sys.exit(f"cluster {cid} not found")
    return row["format"]

def cmd_clusters():
    conn = get_conn(DB_PATH)
    try:
        rows = conn.execute(
            "SELECT id, format, used_in_curated FROM clusters "
            "WHERE used_in_curated IS NULL ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    print(f"미사용 클러스터 {len(rows)}개:")
    for r in rows:
        print(f"  cluster {r['id']:>3} | {r['format']}")

def cmd_show(cid: int):
    fmt = _cluster_format(cid)
    mod = importlib.import_module(f"pipeline.legal_news.generator.{FMT_MODULE[fmt]}")
    from pipeline.legal_news.generator._base import load_cluster_sources
    cluster, posts = load_cluster_sources(cid)
    # 제너레이터 클래스 인스턴스로 프롬프트 빌드
    gen_cls = [v for k, v in vars(mod).items()
               if isinstance(v, type) and k.endswith("Generator") and v.__module__ == mod.__name__]
    gen = gen_cls[0]()
    print(f"### CLUSTER {cid} | format={fmt} | sources={len(posts)}\n")
    print(gen.build_prompt(posts, cluster))

def cmd_apply(cid: int, text_file: str):
    text = Path(text_file).read_text(encoding="utf-8")
    fmt = _cluster_format(cid)
    from pipeline.legal_news.generator import _base
    _base.call_claude = lambda prompt, **kw: (text, {"input_tokens": 0, "output_tokens": 0})
    mod = importlib.import_module(f"pipeline.legal_news.generator.{FMT_MODULE[fmt]}")
    out = mod.generate_for_cluster(cid, save=True)
    print(json.dumps(out, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if cmd == "clusters":
        cmd_clusters()
    elif cmd == "show":
        cmd_show(int(sys.argv[2]))
    elif cmd == "apply":
        cmd_apply(int(sys.argv[2]), sys.argv[3])
    else:
        sys.exit(f"unknown command: {cmd}")
