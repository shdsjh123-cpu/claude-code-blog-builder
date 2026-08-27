"""법률-뉴스 큐레이션 발행 전 SEO 브리프/프리플라이트 — stdlib 전용, 결정적 규칙만.

이 모듈은 어떤 외부 API·LLM·실 SERP 데이터도 호출하지 않는다. 평가는 항상
호출자가 넘긴 candidate/existing_corpus/serp_evidence 딕셔너리만으로 이뤄지고,
같은 입력이면 항상 같은 결과를 낸다(결정적).

핵심 원칙 — 어휘 겹침 ≠ SERP 겹침:
  제목/주제의 문자열 토큰 겹침은 '기존 콘텐츠 후보 신호'일 뿐이며, 절대
  '실제 검색결과(SERP) 겹침 측정값'으로 라벨링되지 않는다. `serp_overlap.status`
  는 호출자가 명시적으로 잘 짜인 실측 근거(serp_evidence)를 넘기지 않는 한
  항상 "not_measured" 로 유지된다.

블로커(결정적, enforce 모드에서만 발행을 막을 수 있음):
  - missing_search_intent          : 후보가 검색 의도를 선언하지 않음
  - missing_information_gain_evidence : 정보이득 근거가 명시적으로 없음
  - duplicate_title_exists         : 기존 코퍼스와 제목이 완전히 동일

search_intent/information_gain 은 현재 생성 파이프라인이 아직 채우지 않는
선택 필드다(Keyword Exposure Net/GSC 연동 이전) — 그래서 shadow 모드는
이 블로커들을 '관찰'만 하고 발행을 막지 않는다. docs/seo-preflight.md 참조.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone

VALID_SEARCH_INTENTS = {"informational", "transactional", "navigational", "commercial"}
VALID_MODES = {"shadow", "enforce"}

_DEFAULT_INTERNAL_LINK_LIMIT = 5
_DEFAULT_OVERLAP_WARN_THRESHOLD = 0.5


def _tokens(text):
    return {w for w in re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}", text or "")}


def _overlap_ratio(a, b):
    if not a or not b:
        return 0.0
    union = len(a | b)
    if not union:
        return 0.0
    return len(a & b) / union


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _tie_break_key(entry_id):
    """정렬 tie-breaker 키 — 숫자 id 는 숫자로, 그 외는 문자열로 비교해 항상 결정적이게 한다."""
    if isinstance(entry_id, (int, float)) and not isinstance(entry_id, bool):
        return (0, entry_id, "")
    return (1, 0, str(entry_id))


def _is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_top_results(top_results):
    """있다면 공개 결과 식별자/URL 문자열 리스트여야 한다(없어도 됨)."""
    if top_results is None:
        return True
    if not isinstance(top_results, list):
        return False
    return all(_is_nonempty_str(r) for r in top_results)


def _validate_serp_evidence(evidence):
    """실측 SERP 근거의 형태·값·출처를 엄격히 검증한다.

    호출자의 자기보고(예: status="measured" 직접 주입)는 절대 신뢰하지 않고,
    query/overlap_ratio/provenance/observed_at 이 모두 유효할 때만 통과시킨다.
    """
    if not isinstance(evidence, dict):
        return False
    if not _is_nonempty_str(evidence.get("query")):
        return False
    if not _is_finite_number(evidence.get("overlap_ratio")):
        return False
    if not (0 <= evidence["overlap_ratio"] <= 1):
        return False
    if not _is_nonempty_str(evidence.get("provenance")):
        return False
    if not _is_nonempty_str(evidence.get("observed_at")):
        return False
    if "top_results" in evidence and not _valid_top_results(evidence.get("top_results")):
        return False
    return True


def evaluate_candidate(
    candidate,
    existing_corpus=None,
    *,
    serp_evidence=None,
    observed_at=None,
    internal_link_limit=_DEFAULT_INTERNAL_LINK_LIMIT,
    overlap_warn_threshold=_DEFAULT_OVERLAP_WARN_THRESHOLD,
):
    """발행 후보 하나를 평가해 기계가독 프리플라이트 리포트를 반환한다.

    candidate: {"title", "meta_description"?, "search_intent"?, "information_gain"?}
      information_gain (있다면): {"claim": str, "evidence": [str, ...]}
    existing_corpus: [{"id", "title", "meta_description"?, "url"?}, ...]
      url 이 없는 항목은 internal-link 제안 대상에서 제외된다(존재 미확인 링크 금지).
    serp_evidence: 실측 SERP 근거가 있을 때만 명시적으로 전달.
      {"query": 비공백 str, "overlap_ratio": [0,1] 유한 실수, "provenance": 비공백 str,
       "observed_at": 비공백 str, "top_results": (선택) 공개 결과 식별자/URL 문자열 리스트}
      이 형태·값·범위를 모두 만족해야 'measured' 로 인정된다. 하나라도 결측/타입
      불일치/범위초과면(자기보고 status 주입 포함) 전부 무시되고 'not_measured' 로
      유지되며 warnings 에 'serp_evidence_malformed_ignored' 가 남는다.
    """
    existing_corpus = existing_corpus or []
    title = (candidate.get("title") or "").strip()
    blockers = []
    warnings = []

    if not title:
        blockers.append("missing_title")

    intent = candidate.get("search_intent")
    if not intent:
        blockers.append("missing_search_intent")
    elif intent not in VALID_SEARCH_INTENTS:
        warnings.append(f"unrecognized_search_intent:{intent}")

    info_gain = candidate.get("information_gain") or {}
    evidence = [e for e in (info_gain.get("evidence") or []) if isinstance(e, str) and e.strip()]
    info_gain_present = bool(evidence)
    if not info_gain_present:
        blockers.append("missing_information_gain_evidence")

    cand_tokens = _tokens(title) | _tokens(candidate.get("meta_description"))
    scored = []
    for entry in existing_corpus:
        eid = entry.get("id")
        etitle = entry.get("title") or ""
        if eid is None or not etitle:
            continue
        if title.lower() == etitle.strip().lower():
            blockers.append("duplicate_title_exists")
        e_tokens = _tokens(etitle) | _tokens(entry.get("meta_description"))
        ratio = _overlap_ratio(cand_tokens, e_tokens)
        scored.append((ratio, entry))
    # 동률(overlap_ratio 동일) 후보는 입력 순서에 기대지 않고 id 를 명시적
    # tie-breaker 로 삼아 항상 같은 순서로 정렬한다(결정적).
    scored.sort(key=lambda pair: (-pair[0], _tie_break_key(pair[1].get("id"))))

    existing_content_candidates = [
        {
            "id": entry.get("id"),
            "title": entry.get("title"),
            "url": entry.get("url"),
            "overlap_ratio": round(ratio, 4),
            "signal": "lexical_title_overlap_candidate",
        }
        for ratio, entry in scored
        if ratio > 0
    ]

    if existing_content_candidates and existing_content_candidates[0]["overlap_ratio"] >= overlap_warn_threshold:
        warnings.append("high_lexical_overlap_candidate_not_serp_measured")

    internal_link_suggestions = [
        c for c in existing_content_candidates if c.get("url")
    ][:internal_link_limit]

    serp_overlap = {"status": "not_measured"}
    if serp_evidence is not None:
        if _validate_serp_evidence(serp_evidence):
            serp_overlap = {
                "status": "measured",
                "query": serp_evidence["query"],
                "overlap_ratio": serp_evidence["overlap_ratio"],
                "provenance": serp_evidence["provenance"],
                "observed_at": serp_evidence["observed_at"],
                "top_results": list(serp_evidence.get("top_results") or []),
            }
        else:
            warnings.append("serp_evidence_malformed_ignored")

    blockers = sorted(set(blockers))
    if blockers:
        status = "block"
    elif warnings:
        status = "warn"
    else:
        status = "ok"

    return {
        "observed_at": observed_at or _now_iso(),
        "source_basis": {
            "corpus_size": len(existing_corpus),
            "title_topic_overlap": "lexical_candidate_signal_only",
            "serp_overlap": serp_overlap["status"],
            "information_gain": "evidence_provided" if info_gain_present else "missing",
        },
        "status": status,
        "reasons": blockers + warnings,
        "blockers": blockers,
        "existing_content_candidates": existing_content_candidates,
        "internal_link_suggestions": internal_link_suggestions,
        "serp_overlap": serp_overlap,
        "information_gain": {
            "present": info_gain_present,
            "status": "evidence_provided" if info_gain_present else "missing",
            "claim": info_gain.get("claim"),
            "evidence": evidence,
        },
    }


def gate_decision(report, mode="shadow"):
    """리포트 + 모드 → 실제 발행 파이프라인이 따라야 할 결정.

    shadow(기본): 절대 차단하지 않는다 — 관찰·기록만.
    enforce: report["status"] == "block" 일 때만(결정적 블로커) 발행을 막는다.
      모델의 자기보고만으로는 절대 통과·차단되지 않는다 — 여기 도달한 status 는
      이미 evaluate_candidate() 의 규칙 기반 판정 결과다.
    """
    if mode not in VALID_MODES:
        raise ValueError(f"invalid preflight mode: {mode!r} (expected one of {sorted(VALID_MODES)})")
    would_block = report["status"] == "block"
    return {
        "mode": mode,
        "status": report["status"],
        "would_block": would_block,
        "blocked": mode == "enforce" and would_block,
        "reasons": report["reasons"],
    }
