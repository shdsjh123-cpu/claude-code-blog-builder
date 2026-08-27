"""검찰청·대한변협 등 기관 보도/안내 콘텐츠 페처 — 확장 프레임(stub).

현재 상태: 검찰청(spo.go.kr) 보도자료 보드는 RSS 미제공 + 게시판이 동적 렌더라
실 URL·DOM 구조 확정이 필요하다(2026-06-25 확인). 깨진 스크래퍼를 넣지 않기 위해
프레임만 두고, 확정 후 fetch() 본문을 채운다.

확장 방법:
  1) 대상 보드의 실제 목록 URL/파라미터를 확인 (가능하면 RSS·OpenAPI 우선)
  2) 항목별 {slug,title,source,source_type='news',summary,body_md,official_url,
     external_id,published_date} dict 로 정규화 (lawgo_api 의 normalize_* 참고)
  3) orchestrator.run_info 에 소스 라운드로빈으로 추가

법제처 OPEN API(lawgo_api) 가 판례·해석례를 안정적으로 커버하므로 /info/ 는
이 모듈 없이도 운영 가능. 본 모듈은 보도자료·안내 다양화용 선택 확장이다.
"""

from __future__ import annotations


def fetch(limit: int = 1) -> list[dict]:
    """검찰청/변협 보도·안내 → gov_contents row 리스트. (URL 확정 전까지 [])"""
    return []
