"""Cluster — 유사 글 묶음 생성. 외부 의존 0 (numpy 미사용, 표준 라이브러리만).

Design Ref: §3.4 M2-c.
Plan FR-4.

알고리즘:
1. 한국어 본문 → 띄어쓰기 + 2-gram 토큰
2. TF-IDF 가중치 (간단 버전)
3. 코사인 유사도 매트릭스
4. 임계값 ≥ 0.4 → 묶음 후보
5. format 별로 분리, 묶음 크기 강제

CLI:
  python -m pipeline.legal_news.cluster.similarity --format news
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from pipeline.legal_news.config import (
    CLUSTER_MAX_PER_LAWYER,
    DB_PATH,
    FORMAT_CONFIG,
    SIMILARITY_THRESHOLD,
)
from pipeline.legal_news.db.migrate import get_conn

log = logging.getLogger("legal_news.cluster.similarity")

# 한국어 불용어 (최소)
_STOPWORDS = {
    "그리고", "그러나", "하지만", "또한", "이것", "그것", "저것", "이런", "그런",
    "있는", "없는", "이라고", "라고", "에서", "으로", "에게", "으로서", "에서는",
    "있다", "없다", "있는데", "되는", "되어", "되었", "위해", "통해", "대해",
    "경우", "때문", "통해", "관련", "다른", "같은", "여러", "이러", "저러",
    "어떤", "어떻", "무엇", "누구", "어디",
}

# 한국어 조사·어미 (단어 끝에서 제거)
_PARTICLE_SUFFIXES = [
    "에서는", "으로는", "에서도", "에서의", "으로서", "에게서", "이라고", "라고는",
    "에서", "으로", "이라", "라고", "에게", "한테", "까지", "부터", "마다", "조차",
    "이나", "거나", "처럼", "보다", "이라", "에는", "하고", "이며", "하며", "하는",
    "할것", "한다", "하여", "되어", "되며", "있는", "없는",
    "을", "를", "은", "는", "이", "가", "의", "에", "도", "와", "과", "들",
]


def _strip_particles(word: str) -> str:
    """단어 끝의 조사·어미 제거 (greedy, 긴 것부터)."""
    for suf in _PARTICLE_SUFFIXES:
        if len(word) > len(suf) + 1 and word.endswith(suf):
            return word[: -len(suf)]
    return word


def _tokenize_ko(text: str) -> list[str]:
    """한국어 간단 토큰화: 공백 분할 → 조사 제거 → 2글자 이상 → bigram."""
    text = re.sub(r"[^\w가-힣\s]", " ", text)
    raw = [w for w in text.split() if len(w) >= 2]
    words: list[str] = []
    for w in raw:
        stripped = _strip_particles(w)
        if len(stripped) >= 2 and stripped not in _STOPWORDS:
            words.append(stripped)
    bigrams = [f"{words[i]}_{words[i+1]}" for i in range(len(words) - 1)]
    return words + bigrams


def _tokenize_with_keywords(title: str, content: str, keywords_json: str | None) -> list[str]:
    """Tagger가 추출한 keywords를 가중치 토큰으로 합산.

    keywords 1개를 본문 5회 등장과 동등하게 취급 — TF-IDF에서 강한 신호.
    """
    base = _tokenize_ko(title + " " + content[:2000])
    try:
        kws = json.loads(keywords_json) if keywords_json else []
    except json.JSONDecodeError:
        kws = []
    weighted: list[str] = list(base)
    for kw in kws:
        kw = (kw or "").strip()
        if len(kw) >= 2:
            weighted.extend([kw] * 5)
    return weighted


def _tf(tokens: list[str]) -> dict[str, float]:
    if not tokens:
        return {}
    counts = Counter(tokens)
    total = float(sum(counts.values()))
    return {k: v / total for k, v in counts.items()}


def _idf(corpus_tokens: list[list[str]]) -> dict[str, float]:
    n = len(corpus_tokens)
    df: Counter = Counter()
    for toks in corpus_tokens:
        for w in set(toks):
            df[w] += 1
    return {w: math.log((n + 1) / (c + 1)) + 1.0 for w, c in df.items()}


def _tfidf(tokens: list[str], idf: dict[str, float]) -> dict[str, float]:
    tf = _tf(tokens)
    return {w: f * idf.get(w, 1.0) for w, f in tf.items()}


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    if not common:
        return 0.0
    num = sum(a[w] * b[w] for w in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na == 0 or nb == 0:
        return 0.0
    return num / (na * nb)


# ──────────────────────────────────────────────
# 글 후보 로딩 (format별 필터)
# ──────────────────────────────────────────────


def _candidate_query(format: str) -> tuple[str, tuple]:
    """format별 후보 글 SQL."""
    base = """
    SELECT id, lawyer_slug, title, content_text, primary_category, keywords,
           published_at, summary_50char
      FROM source_posts
     WHERE is_alive = 1
       AND primary_category IS NOT NULL
       AND length(content_text) > 200
    """
    params: tuple = ()
    if format == "news":
        # 최근 발행 우선 (날짜 정렬은 클라이언트에서)
        return base, params
    if format == "compare":
        return base, params
    if format == "faq":
        return base, params
    if format == "weekly":
        # 지난 7일
        cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
        return base + " AND date(fetched_at) >= ?", (cutoff,)
    return base, params


def _load_candidates(format: str) -> list[dict]:
    conn = get_conn(DB_PATH)
    try:
        sql, params = _candidate_query(format)
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ──────────────────────────────────────────────
# Clustering 알고리즘 (greedy + format별 정책)
# ──────────────────────────────────────────────


def _post_concept_set(p: dict) -> set[str]:
    """글의 '컨셉 집합' = primary_category + secondary_categories + keywords.

    Tagger가 이미 도메인 의미를 추출했으므로 본문 BoW 보다 강한 신호.
    """
    out = set()
    if p.get("primary_category"):
        out.add(f"cat:{p['primary_category']}")
    try:
        for s in json.loads(p.get("secondary_categories") or "[]"):
            if s:
                out.add(f"cat:{s}")
    except (json.JSONDecodeError, TypeError):
        pass
    try:
        for k in json.loads(p.get("keywords") or "[]"):
            if k:
                # 키워드 정규화 — 핵심 명사만
                k2 = re.sub(r"[^\w가-힣]", "", str(k)).strip()
                if len(k2) >= 2:
                    out.add(f"kw:{k2}")
    except (json.JSONDecodeError, TypeError):
        pass
    return out


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _build_clusters(
    posts: list[dict],
    *,
    cluster_size: tuple[int, int],
    threshold: float,
    same_category: bool = True,
    max_per_lawyer: int = CLUSTER_MAX_PER_LAWYER,
) -> list[dict]:
    """하이브리드 클러스터링.

    1차: 컨셉 집합(카테고리 + 키워드) Jaccard ≥ threshold 매칭
    2차: 같은 primary_category 글이 ≥ 2건이면 fallback으로 묶음 (threshold 무시)
    cluster_size[1] 도달 시 종료. 같은 변호사 글 ≤ max_per_lawyer.
    """
    if not posts:
        return []
    tokens_list = [
        _tokenize_with_keywords(p["title"], p["content_text"], p.get("keywords"))
        for p in posts
    ]
    idf = _idf(tokens_list)
    vectors = [_tfidf(t, idf) for t in tokens_list]
    concept_sets = [_post_concept_set(p) for p in posts]

    used = set()
    clusters: list[dict] = []
    n = len(posts)
    lo, hi = cluster_size

    def _pair_score(i: int, j: int) -> float:
        """범주 매칭 강신호 + 키워드 자카드 보너스 + TF-IDF 코사인 미세.

        - primary_category 동일 → 0.5 (강신호)
        - 키워드 자카드 [0~1] → 최대 0.4 추가
        - TF-IDF 코사인 [0~1] → 최대 0.1 추가
        """
        pi, pj = posts[i], posts[j]
        cat_match = 0.5 if pi.get("primary_category") == pj.get("primary_category") else 0.0
        kw_i = {k for k in concept_sets[i] if k.startswith("kw:")}
        kw_j = {k for k in concept_sets[j] if k.startswith("kw:")}
        kw_jac = _jaccard(kw_i, kw_j) if (kw_i and kw_j) else 0.0
        cos = _cosine(vectors[i], vectors[j])
        return cat_match + 0.4 * kw_jac + 0.1 * cos

    for i in range(n):
        if i in used:
            continue
        seed = posts[i]
        member_idx = [i]
        member_lawyers: Counter = Counter([seed["lawyer_slug"]])

        # 유사도 내림차순으로 후보 정렬
        sims = []
        for j in range(n):
            if j == i or j in used:
                continue
            if same_category and posts[j]["primary_category"] != seed["primary_category"]:
                continue
            s = _pair_score(i, j)
            if s >= threshold:
                sims.append((s, j))
        sims.sort(reverse=True)

        # max_per_lawyer 룰
        for s, j in sims:
            if len(member_idx) >= hi:
                break
            lw = posts[j]["lawyer_slug"]
            if member_lawyers[lw] >= max_per_lawyer:
                continue
            member_idx.append(j)
            member_lawyers[lw] += 1

        # 글 수 부족 시 max_per_lawyer 완화 후 재시도 (글 수 < lo일 때만)
        if len(member_idx) < lo and member_lawyers:
            for s, j in sims:
                if len(member_idx) >= hi:
                    break
                if j in member_idx:
                    continue
                member_idx.append(j)
                member_lawyers[posts[j]["lawyer_slug"]] += 1

        if len(member_idx) >= lo:
            for j in member_idx:
                used.add(j)
            mean_sim = (
                sum(_pair_score(i, j) for j in member_idx[1:])
                / max(1, len(member_idx) - 1)
            ) if len(member_idx) > 1 else 1.0
            topic = seed["summary_50char"] or seed["title"][:50]
            clusters.append({
                "member_post_ids": [posts[j]["id"] for j in member_idx],
                "topic": topic,
                "similarity_score": round(mean_sim, 3),
                "primary_category": seed["primary_category"],
            })

    return clusters


# ──────────────────────────────────────────────
# 외부 API
# ──────────────────────────────────────────────


def cluster_for_format(format: str, *, threshold: float | None = None) -> list[dict]:
    if format not in FORMAT_CONFIG:
        raise ValueError(f"unknown format: {format}")
    cfg = FORMAT_CONFIG[format]
    posts = _load_candidates(format)
    log.info("format=%s candidates=%d", format, len(posts))

    threshold = threshold or SIMILARITY_THRESHOLD
    same_category = format != "weekly"   # weekly만 카테고리 무관
    clusters = _build_clusters(
        posts,
        cluster_size=cfg["cluster_size"],
        threshold=threshold,
        same_category=same_category,
    )

    # DB 저장
    conn = get_conn(DB_PATH)
    try:
        out = []
        for c in clusters:
            cur = conn.execute(
                "INSERT INTO clusters (format, member_post_ids, topic, similarity_score) "
                "VALUES (?, ?, ?, ?)",
                (format,
                 json.dumps(c["member_post_ids"]),
                 c["topic"],
                 c["similarity_score"]),
            )
            c["id"] = cur.lastrowid
            out.append(c)
        return out
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", choices=list(FORMAT_CONFIG), default="news")
    ap.add_argument("--threshold", type=float, default=None,
                    help="기본 SIMILARITY_THRESHOLD 보다 낮추면 더 많은 클러스터 생성")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    cs = cluster_for_format(args.format, threshold=args.threshold)
    print(json.dumps(cs, ensure_ascii=False, indent=2))
    print(f"\nTotal clusters: {len(cs)}")


if __name__ == "__main__":
    main()
