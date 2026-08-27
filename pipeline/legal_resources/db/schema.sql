-- 법률 자료실 + 기관 정보 — SQLite 스키마
-- DB: output/db/legal_resources.db  (legal_news.db 와 분리 — 회귀 0)
-- 빌더(public_site/legal_insight/builder.py)가 read-only 로 읽어 SEO 페이지를 생성한다.

PRAGMA journal_mode = WAL;

-- ─────────────────────────────────────────────────────────
-- forms : 법원 등 공공기관 제공 PDF 양식 (자료실 /forms/)
-- ─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS forms (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    slug          TEXT UNIQUE NOT NULL,      -- URL 슬러그 (/forms/{slug}/)
    title         TEXT NOT NULL,             -- 양식명 (예: 지급명령신청서)
    category      TEXT NOT NULL DEFAULT 'etc', -- config.FORM_CATEGORIES 키
    source        TEXT NOT NULL DEFAULT 'scourt', -- config.SOURCE_LABELS 키
    summary       TEXT,                      -- 한 줄 요약 (검색결과 snippet)
    description_md TEXT,                      -- 랜딩 본문 (언제 쓰는지/작성법/유의사항/FAQ)
    keywords      TEXT,                       -- 콤마 구분 검색 키워드
    official_url  TEXT NOT NULL,             -- 공식 출처(다운로드/안내) URL — 항상 병기
    source_file_url TEXT,                     -- 원본 PDF 직링크 (있으면)
    mirror_url    TEXT,                       -- 자체 미러(R2) PDF URL
    mirror_key    TEXT,                       -- R2 object key
    file_ext      TEXT DEFAULT 'pdf',
    file_bytes    INTEGER,
    content_hash  TEXT,                       -- 원본 변경 감지(미러 재업로드 트리거)
    related_law   TEXT,                       -- 근거 법령/규칙
    status        TEXT NOT NULL DEFAULT 'ready_to_publish',
                  -- draft | ready_to_publish | published | hidden
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    published_at  TEXT,
    updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_forms_status   ON forms(status);
CREATE INDEX IF NOT EXISTS idx_forms_category ON forms(category);

-- ─────────────────────────────────────────────────────────
-- gov_contents : 기관 정보성 콘텐츠 (큐레이션 /info/)
--   법제처 판례·해석례, 검찰청 보도자료, 변협 안내 등 — 제목+요약+출처
-- ─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS gov_contents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    slug          TEXT UNIQUE NOT NULL,      -- /info/{slug}/
    title         TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT 'lawgo', -- config.SOURCE_LABELS 키
    source_type   TEXT,                       -- prec(판례)|expc(해석례)|news(보도)|notice(공지)|law
    category      TEXT,                        -- 분야 라벨(형사/민사/가사/행정…)
    summary       TEXT,                        -- 메타설명용 1~2줄 요약
    body_md       TEXT,                        -- 요약 본문(원문 전재 X, 요지+포인트)
    key_points    TEXT,                        -- JSON 배열(핵심 포인트) — GEO 인용성
    keywords      TEXT,
    official_url  TEXT NOT NULL,              -- 원문 출처 URL (rel=nofollow)
    external_id   TEXT,                        -- 출처 시스템 고유 ID(판례일련번호 등) — 중복방지
    published_date TEXT,                       -- 원문 게시/선고일
    status        TEXT NOT NULL DEFAULT 'ready_to_publish',
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    published_at  TEXT,
    UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_info_status ON gov_contents(status);
CREATE INDEX IF NOT EXISTS idx_info_source ON gov_contents(source);

-- ─────────────────────────────────────────────────────────
-- fetch_log : 크롤 실행 흔적 + 중복/증분 판단
-- ─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS fetch_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at      TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    source      TEXT NOT NULL,
    section     TEXT NOT NULL,    -- forms | info
    fetched     INTEGER DEFAULT 0,
    inserted    INTEGER DEFAULT 0,
    skipped     INTEGER DEFAULT 0,
    error       TEXT
);
