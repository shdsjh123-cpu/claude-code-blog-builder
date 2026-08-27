"""법제처 국가법령정보 공동활용 OPEN API 클라이언트.

판례(prec)·법령해석례(expc)·현행법령(law) 의 목록과 본문을 가져온다.

요약은 LLM 으로 생성하지 않는다 — 법제처가 제공하는 공식 '판시사항/판결요지/
법령해석 요지' 를 그대로 사용한다(공공저작물, 비용 0, 할루시네이션 0, 출처 명확).
요지가 없으면 본문 앞부분을 추출(extractive)한다.

OC 키: open.law.go.kr 이메일 가입 후 발급(무료). .env 의 LAW_OC 에 저장.

외부 의존: 0 (urllib).
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402


class LawGoError(RuntimeError):
    pass


def _get(url: str, params: dict) -> bytes:
    qs = urllib.parse.urlencode(params, encoding="utf-8")
    full = f"{url}?{qs}"
    req = urllib.request.Request(full, headers={"User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT) as r:
        return r.read()


def _json(url: str, params: dict) -> dict:
    raw = _get(url, params)
    txt = raw.decode("utf-8", "replace").strip()
    # OC 미발급/오류 시 법제처는 HTML 에러페이지를 돌려줄 수 있음 → 친절한 메시지로 변환
    if not txt or txt[0] not in "{[":
        snippet = re.sub(r"<[^>]+>", " ", txt)[:160].strip()
        raise LawGoError(
            f"JSON 아님(OC 키 확인 필요). 응답: {snippet or '(빈 응답)'}"
        )
    return json.loads(txt)


def _first(d: dict, *keys, default=""):
    """여러 후보 키 중 처음 존재하는 값. 법제처 키 표기 변동 대응."""
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return default


def _unwrap_list(payload: dict, target: str) -> list[dict]:
    """검색 응답에서 항목 리스트 추출. 응답 래퍼 키가 target 별로 달라 일반화."""
    # 보통 {"<XxxSearch>": {..., "<target>": [..] }} 형태
    container = None
    for v in payload.values():
        if isinstance(v, dict):
            container = v
            break
    if container is None:
        return []
    items = container.get(target)
    if items is None:
        # 컨테이너 안에서 첫 리스트 값
        for v in container.values():
            if isinstance(v, list):
                items = v
                break
    if items is None:
        return []
    if isinstance(items, dict):  # 결과 1건이면 dict 로 옴
        items = [items]
    return [x for x in items if isinstance(x, dict)]


# ─────────────────────────────────────────────────────────
# 검색
# ─────────────────────────────────────────────────────────
def search(target: str, query: str = "", display: int = 20, page: int = 1) -> list[dict]:
    """target: prec|expc|law. query 비우면 최신순 일부."""
    if not config.LAW_OC:
        raise LawGoError("LAW_OC 미설정 — open.law.go.kr 가입 후 .env 에 LAW_OC=<id> 추가")
    params = {
        "OC": config.LAW_OC, "target": target, "type": "JSON",
        "display": str(display), "page": str(page), "sort": "ddes",
    }
    if query:
        params["query"] = query
    payload = _json(config.LAW_SEARCH_URL, params)
    return _unwrap_list(payload, target)


def fetch_body(target: str, item_id: str) -> dict:
    if not config.LAW_OC:
        raise LawGoError("LAW_OC 미설정")
    params = {"OC": config.LAW_OC, "target": target, "type": "JSON", "ID": str(item_id)}
    time.sleep(config.REQUEST_DELAY_SEC)
    payload = _json(config.LAW_SERVICE_URL, params)
    for v in payload.values():
        if isinstance(v, dict):
            return v
    return {}


# ─────────────────────────────────────────────────────────
# 정규화 → gov_contents row dict
# ─────────────────────────────────────────────────────────
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def _clean(s: str) -> str:
    return _WS.sub(" ", _TAG.sub(" ", s or "")).strip()


def _slugify(source: str, ext_id: str) -> str:
    return f"{source}-{re.sub(r'[^a-zA-Z0-9가-힣]+', '-', str(ext_id)).strip('-')}"


def _extractive(text: str, n_sent: int = 3, limit: int = 400) -> str:
    text = _clean(text)
    sents = re.split(r"(?<=[.。])\s+", text)
    out = " ".join(sents[:n_sent])
    return out[:limit].rstrip()


def normalize_prec(item: dict) -> dict:
    """판례 검색결과 1건 → gov_contents row (body 는 fetch_body 로 보강)."""
    ext_id = str(_first(item, "판례일련번호", "판례정보일련번호", "id"))
    title = _clean(_first(item, "사건명", "title")) or "(사건명 미상)"
    court = _clean(_first(item, "법원명"))
    case_no = _clean(_first(item, "사건번호"))
    date = _clean(_first(item, "선고일자"))
    detail = _first(item, "판례상세링크")
    official = ("https://www.law.go.kr" + detail) if detail.startswith("/") else (
        detail or f"https://www.law.go.kr/precInfoP.do?precSeq={ext_id}")
    disp_title = f"{title}" + (f" ({court} {case_no})" if court and case_no else "")
    return {
        "slug": _slugify("scourt", ext_id),
        "title": disp_title[:180],
        "source": "scourt",
        "source_type": "prec",
        "category": None,
        "summary": None,
        "body_md": None,
        "key_points": None,
        "keywords": ", ".join(x for x in [court, "판례", title] if x),
        "official_url": official,
        "external_id": ext_id,
        "published_date": date,
    }


def enrich_prec(row: dict) -> dict:
    """판례 본문에서 판시사항/판결요지를 가져와 summary·body 채움(공식 요지 우선)."""
    body = fetch_body("prec", row["external_id"])
    issue = _clean(_first(body, "판시사항"))
    summary = _clean(_first(body, "판결요지"))
    content = _clean(_first(body, "판례내용"))
    points = [p for p in [issue, summary] if p]
    row["summary"] = (summary or issue or _extractive(content))[:280]
    md_parts = []
    if issue:
        md_parts.append(f"## 판시사항\n\n{issue}")
    if summary:
        md_parts.append(f"## 판결요지\n\n{summary}")
    if not md_parts and content:
        md_parts.append(f"## 판례 요지\n\n{_extractive(content, 6, 1200)}")
    row["body_md"] = "\n\n".join(md_parts)
    row["key_points"] = json.dumps(points, ensure_ascii=False) if points else None
    return row


def normalize_expc(item: dict) -> dict:
    ext_id = str(_first(item, "법령해석례일련번호", "안건일련번호", "id"))
    title = _clean(_first(item, "안건명", "title")) or "(안건명 미상)"
    org = _clean(_first(item, "질의기관명", "회신기관명"))
    date = _clean(_first(item, "회신일자", "등록일시"))
    detail = _first(item, "법령해석례상세링크")
    official = ("https://www.law.go.kr" + detail) if detail.startswith("/") else (
        detail or f"https://www.law.go.kr/expcInfoP.do?expcSeq={ext_id}")
    return {
        "slug": _slugify("moleg", ext_id),
        "title": title[:180],
        "source": "moleg",
        "source_type": "expc",
        "category": None,
        "summary": None,
        "body_md": None,
        "key_points": None,
        "keywords": ", ".join(x for x in [org, "법령해석"] if x),
        "official_url": official,
        "external_id": ext_id,
        "published_date": date,
    }


def enrich_expc(row: dict) -> dict:
    body = fetch_body("expc", row["external_id"])
    answer = _clean(_first(body, "회답"))
    reason = _clean(_first(body, "이유"))
    question = _clean(_first(body, "질의요지"))
    row["summary"] = (answer or question or _extractive(reason))[:280]
    md = []
    if question:
        md.append(f"## 질의요지\n\n{question}")
    if answer:
        md.append(f"## 회답\n\n{answer}")
    if reason:
        md.append(f"## 이유\n\n{_extractive(reason, 8, 1500)}")
    row["body_md"] = "\n\n".join(md)
    pts = [p for p in [question, answer] if p]
    row["key_points"] = json.dumps(pts, ensure_ascii=False) if pts else None
    return row


# ─────────────────────────────────────────────────────────
# 고수준: 새 항목 N건 (이미 있는 external_id 제외는 호출측 DB 에서)
# ─────────────────────────────────────────────────────────
def latest(target: str, query: str = "", limit: int = 10) -> list[dict]:
    raw = search(target, query=query, display=max(limit, 10))
    norm = {"prec": normalize_prec, "expc": normalize_expc}.get(target)
    if not norm:
        return []
    return [norm(it) for it in raw[:limit]]


if __name__ == "__main__":
    # 스모크 테스트: python3 fetchers/lawgo_api.py [target] [query]
    config.load_env()
    tgt = sys.argv[1] if len(sys.argv) > 1 else "prec"
    q = sys.argv[2] if len(sys.argv) > 2 else "임대차"
    try:
        rows = latest(tgt, q, limit=3)
        print(f"OC={'set' if config.LAW_OC else 'MISSING'} · {tgt} '{q}' → {len(rows)}건")
        for r in rows:
            print(f"  - {r['title']}  [{r['external_id']}]  {r['published_date']}")
        if rows and tgt == "prec":
            print("\n[enrich 테스트]")
            e = enrich_prec(rows[0])
            print("  summary:", (e["summary"] or "")[:120])
    except LawGoError as e:
        print(f"⚠️ {e}")
