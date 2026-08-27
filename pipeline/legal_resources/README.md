# 법률 자료실 + 기관 정보 (legal_resources)

법원·검찰청·법제처 등 **공공기관 자료**를 수집해 `legal_insight` 정적사이트
(harvester.cloud)에 **구글 SEO 페이지**로 발행하는 파이프라인.

- `/forms/` — 법원 양식 자료실 (양식별 랜딩 + R2 미러 PDF + 공식 출처)
- `/info/`  — 기관 정보 큐레이션 (판례·법령해석례 제목 + 공식 요지 + 출처)
  - 1차 소스: **대법원 주요판결(판례속보)** — 키 불필요, 항상 우선 시도
  - 2차(선택) 소스: 법제처 OPEN API — `LAW_OC` 키가 있고 하루 상한을 1차로
    못 채웠을 때만 폴백. 상한(`LEGAL_RES_DAILY_LIMIT`)은 소스 합산 총량이다.

기존 `legal-news-curator`(변호사 블로그 큐레이션) 와 **소스가 다른 별도 수직 콘텐츠**이며,
같은 사이트·같은 빌더·별도 DB(`output/db/legal_resources.db`)로 공존(회귀 0).

> **요약은 LLM 으로 만들지 않는다.** 법제처 공식 판시사항·판결요지 등 원자료를
> 그대로 인용 → 비용 0 · 할루시네이션 0 · 출처 명확. (ANTHROPIC_API_KEY 직접 호출 0회)

---

## 구조

```
pipeline/legal_resources/
├── config.py              # 소스·경로·게이트 + .env 로더
├── orchestrator.py        # 매일 1건: 수집→발행→빌드→배포→텔레그램
├── db/{schema.sql, migrate.py}    # forms / gov_contents / fetch_log
├── fetchers/
│   ├── scourt_rulings.py  # 대법원 주요판결(판례속보) — /info/ 1차 소스, 키 불필요
│   ├── lawgo_api.py       # 법제처 OPEN API (prec 판례 / expc 해석례) — /info/ 2차(선택) 폴백, OC 키 필요
│   ├── scourt_forms.py    # 양식 시드 적재(upsert by slug)
│   └── spo_news.py        # 검찰청/변협 보도(확장 stub — URL 확정 후 채움)
├── data/forms_seed.json   # 법원 양식 시드(소장·지급명령·가압류·내용증명…) — 여기에 1개 추가하면 자동 적재
└── mirror/r2.py           # 공식 PDF → R2 미러 (wrangler, best-effort)

public_site/legal_insight/builder.py   # /forms/·/info/ 페이지 생성(추가됨)
ops/legal_resources/                    # launchd (install/uninstall + plist)
```

---

## 빠른 시작

```bash
# 1) DB 생성
python3 pipeline/legal_resources/db/migrate.py

# 2) 양식 시드 적재(전부) + 발행
python3 pipeline/legal_resources/fetchers/scourt_forms.py
sqlite3 output/db/legal_resources.db \
  "UPDATE forms SET status='published', published_at=datetime('now','localtime') WHERE status='ready_to_publish';"

# 3) 빌드 + 로컬 미리보기
python3 public_site/legal_insight/builder.py --serve --port 7710
#   → http://127.0.0.1:7710/forms/   ·   /info/

# 4) (선택) 수동 1회 전체 실행 — 수집+빌드+배포
LEGAL_RES_ENABLED=1 LEGAL_RES_AUTO_PUBLISH=1 \
  python3 pipeline/legal_resources/orchestrator.py --force
```

---

## 매일 자동화 (launchd)

```bash
bash ops/legal_resources/install.sh      # 매일 11:00 KST 등록 (게이트 ON)
/bin/launchctl start com.legal-resources.daily   # 지금 1회 테스트
tail -f ~/Library/Logs/legal-resources-daily.*.log
bash ops/legal_resources/uninstall.sh    # 해제
```

게이트(plist `EnvironmentVariables`):
- `LEGAL_RES_ENABLED=1` — 실행 on/off
- `LEGAL_RES_AUTO_PUBLISH=1` — 수집 즉시 발행(무인). `0` 이면 `ready_to_publish` 로만 적재(선검토).
- `LEGAL_RES_DAILY_LIMIT=1` — 하루 신규 건수

---

## 법제처 OC 키 (/info/ 2차 폴백에만 필요 — 선택)

`/forms/` 와 `/info/` 모두 키 없이 동작한다. `/info/`는 대법원 주요판결(판례속보)을
1차 소스로 항상 우선 사용하며, `LAW_OC` 는 1차 소스로 하루 상한을 채우지 못했을 때만
쓰이는 2차 폴백(판례·해석례)에 필요한 선택 키다.

1. https://open.law.go.kr → 회원가입 → 이메일 인증
2. 마이페이지에서 **OPEN API 활용 신청** → 발급되는 **OC(=이메일 ID)** 확인
3. 프로젝트 `.env` 에 추가:
   ```
   LAW_OC=your_oc_id
   ```
4. 확인: `python3 pipeline/legal_resources/fetchers/lawgo_api.py prec 임대차`

---

## 새 양식 추가

`data/forms_seed.json` 의 `forms` 배열에 1개 객체 추가 → 다음 일일 실행에서 자동 적재.
`source_file_url`(원본 PDF 직링크)을 채우면 R2 미러를 시도하고, 비워두면
랜딩 페이지 + 공식 출처 링크로만 동작(둘 다 정상).
구글이 색인하는 것은 PDF 가 아니라 **`description_md`(설명 랜딩)** 이므로 그 품질이 가장 중요.

---

## 저작권·안전

- 대상은 공공저작물(법원/정부 양식) 또는 공식 OPEN API 결과물.
- 양식 PDF 는 **자체 미러 + 공식 출처** 항상 병기, 미러 노트에 "제출 전 최신본 확인" 고지.
- 정보 페이지는 요약 + 원문 출처(`rel=nofollow`) 병기, "정확한 내용은 원문 확인" 고지.
- 크롤 매너: User-Agent 명시 + 요청 간 지연(`LEGAL_RES_DELAY`).
