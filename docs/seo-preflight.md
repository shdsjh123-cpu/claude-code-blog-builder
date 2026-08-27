# SEO 프리플라이트 — shadow 롤아웃 가이드

`pipeline/legal_news/seo/preflight.py` + `audit_store.py` 는 harvester.cloud
법률 큐레이션 발행 파이프라인(`scripts/legal-daily-publish.py`)에 붙는
발행 전 결정적(deterministic) SEO 브리프/게이트다. 외부 API·LLM·실 SERP
호출은 0회 — 항상 호출자가 넘긴 데이터만으로 같은 입력에 같은 결과를 낸다.

## 무엇을 평가하는가

`preflight.evaluate_candidate(candidate, existing_corpus, ...)` 는 후보 글 하나를
평가해 아래를 담은 리포트를 반환한다.

- `observed_at` — 평가 시각, `source_basis` — 무엇에 근거해 판정했는지
- `existing_content_candidates` — 기존 코퍼스와의 **어휘적(제목/설명 토큰) 겹침**.
  이건 "후보 신호"일 뿐, 실제 검색결과(SERP) 겹침이 아니다.
- `serp_overlap.status` — 호출자가 명시적으로 잘 짜인 실측 근거(query +
  overlap_ratio)를 넘기지 않는 한 항상 `"not_measured"`. 이 필드가 실측 SERP
  겹침으로 둔갑하는 일은 없다.
- `information_gain` — 후보가 기존 콘텐츠 대비 어떤 새 근거(evidence)를
  제시하는지. 근거가 하나도 없으면 결정적 블로커.
- `internal_link_suggestions` — 실제로 존재하는(= `url` 이 있는) 기존 코퍼스
  항목에서만, 개수는 `internal_link_limit` 로 상한.

블로커(둘 다 결정적 규칙, 모델 자기보고 아님):
- `missing_search_intent` — 검색 의도 메타데이터 없음
- `missing_information_gain_evidence` — 정보이득 근거 없음
- `duplicate_title_exists` — 기존 코퍼스와 제목 완전 일치

## shadow vs enforce

`gate_decision(report, mode)` 가 실제 게이트 동작을 결정한다.

- **shadow (기본)** — 절대 발행을 막지 않는다. 리포트를 관찰·기록만 한다.
  `scripts/legal-daily-publish.py` 는 `SEO_PREFLIGHT_MODE` 환경변수 기본값이
  `"shadow"` 다.
- **enforce** — `report.status == "block"` 일 때만 fail-closed 로 발행을 막는다.
  발행 전(=`status='scheduled'` → `'published'` 전환 전)에 검사하므로, 막히면
  DB 상태 변경도, 빌드/배포 서브프로세스 호출도 전혀 일어나지 않는다 —
  롤백이 필요 없다.

모든 실행은 `audit_store.record_audit()` 로 `seo_preflight_audits` 테이블에
영속화되고, `read_audit()` / `read_latest_audit_for_post()` 로 다시 읽을 수
있다. 그 순간의 판정을 그냥 신뢰하고 넘어가지 않기 위한 최소한의 감사 흔적이다.

## 왜 지금은 shadow 인가

`curated_posts` 생성 파이프라인(`pipeline/legal_news/generator/*`)은 아직
`search_intent`/`information_gain` 을 채우지 않는다. 즉 오늘 시점에는 거의
모든 후보가 `missing_search_intent`/`missing_information_gain_evidence` 로
평가된다 — 이는 버그가 아니라 "아직 측정되지 않은 것을 측정됐다고 우기지
않는다"는 설계 의도다. shadow 모드는 이 관찰을 그대로 감사 기록에 남기되
발행을 막지 않는다.

## enforce 로 넘어가려면

1. 생성 파이프라인이 후보 dict 에 `search_intent`(예: `"informational"`)와
   `information_gain`(`{"claim": ..., "evidence": [...]}`)을 채우도록
   확장한다 — 지금은 이 저장소 범위 밖.
2. 실제 SERP 겹침을 측정할 수 있는 소스(예: 하베스터의 **Keyword Exposure
   Net** 자체 랭킹 관측, 또는 Google Search Console API 연동)가 준비되면,
   `serp_evidence={"query": ..., "overlap_ratio": ..., "top_results": [...],
   "provenance": "KEYWORD_EXPOSURE_NET|GSC", "observed_at": "ISO-8601"}`
   형태로 `evaluate_candidate()` 에 넘긴다. `query`·`provenance`·`observed_at`은
   비어 있지 않아야 하고 `overlap_ratio`는 유한한 0~1 숫자여야 한다. 형식을
   갖추지 못한 값은 무시되고 `not_measured`로 유지되므로, 실측이 아니면 절대
   실측인 척하지 않는다.
3. 이 두 입력이 안정적으로 채워진 뒤에야 `SEO_PREFLIGHT_MODE=enforce` 로
   운영 전환을 검토한다. 그 전에 enforce 로 켜면 모든 후보가 근거 결측으로
   막히는 게 정상 동작이다(fail-closed).
