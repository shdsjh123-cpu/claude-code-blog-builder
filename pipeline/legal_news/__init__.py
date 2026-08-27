"""legal-news-curator pipeline.

변호사 3인 네이버 블로그 → 4종 큐레이션 포맷(news/compare/faq/weekly) → ahaDB 발행.

진입점: `python -m pipeline.legal_news.orchestrator --format news`
설계: docs/02-design/features/legal-news-curator.design.md
"""
