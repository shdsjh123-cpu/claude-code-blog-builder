-- legal-news-curator schema (Design §4)
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS lawyers (
  slug TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  blog_url TEXT NOT NULL,
  rss_url TEXT NOT NULL,
  role TEXT NOT NULL,
  created_at TEXT DEFAULT (datetime('now')),
  is_active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS source_posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lawyer_slug TEXT NOT NULL REFERENCES lawyers(slug),
  blog_url TEXT NOT NULL UNIQUE,
  guid TEXT,
  title TEXT NOT NULL,
  content_text TEXT NOT NULL,
  content_raw TEXT,
  published_at TEXT,
  fetched_at TEXT DEFAULT (datetime('now')),
  last_modified TEXT,
  primary_category TEXT,
  secondary_categories TEXT,
  professional_role TEXT,
  keywords TEXT,
  summary_50char TEXT,
  content_hash TEXT,
  is_alive INTEGER DEFAULT 1,
  alive_checked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_source_posts_lawyer ON source_posts(lawyer_slug);
CREATE INDEX IF NOT EXISTS idx_source_posts_category ON source_posts(primary_category);
CREATE INDEX IF NOT EXISTS idx_source_posts_pub ON source_posts(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_source_posts_alive ON source_posts(is_alive);

CREATE TABLE IF NOT EXISTS clusters (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  format TEXT NOT NULL,
  member_post_ids TEXT NOT NULL,
  topic TEXT,
  similarity_score REAL,
  used_in_curated INTEGER,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_clusters_format ON clusters(format);
CREATE INDEX IF NOT EXISTS idx_clusters_used ON clusters(used_in_curated);

CREATE TABLE IF NOT EXISTS curated_posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cluster_id INTEGER REFERENCES clusters(id),
  format TEXT NOT NULL,
  title TEXT NOT NULL,
  meta_description TEXT,
  content_md TEXT NOT NULL,
  content_html TEXT NOT NULL,
  content_sanitized TEXT,
  jsonld TEXT,
  thumbnail_url TEXT,
  image_urls TEXT,
  image_prompts TEXT,
  ahadb_post_id INTEGER,
  ahadb_public_url TEXT,
  status TEXT DEFAULT 'draft',
  seo_score INTEGER,
  ad_check_passed INTEGER DEFAULT 0,
  ad_check_warnings TEXT,
  similarity_to_source REAL,
  char_count INTEGER,
  generation_cost_krw REAL,
  created_at TEXT DEFAULT (datetime('now')),
  published_at TEXT,
  hidden_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_curated_format ON curated_posts(format);
CREATE INDEX IF NOT EXISTS idx_curated_status ON curated_posts(status);
CREATE INDEX IF NOT EXISTS idx_curated_created ON curated_posts(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_curated_ahadb ON curated_posts(ahadb_post_id);

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job TEXT NOT NULL,
  started_at TEXT DEFAULT (datetime('now')),
  finished_at TEXT,
  status TEXT,
  metrics TEXT,
  error TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_job_started ON runs(job, started_at DESC);

-- SEO 프리플라이트 감사 기록 — pipeline/legal_news/seo/{preflight,audit_store}.py 참조.
-- audit_store.py 가 최초 기록 시 idempotent 하게 이 테이블을 만들기도 하므로,
-- 여기 있는 정의는 정식 migrate() 경로에서의 문서화 목적을 겸한다.
CREATE TABLE IF NOT EXISTS seo_preflight_audits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  curated_post_id INTEGER,
  mode TEXT NOT NULL,
  status TEXT NOT NULL,
  blocked INTEGER NOT NULL,
  report_json TEXT NOT NULL,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_seo_preflight_audits_post ON seo_preflight_audits(curated_post_id, id DESC);
