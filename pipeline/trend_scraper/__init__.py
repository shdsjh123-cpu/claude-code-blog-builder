"""트렌드 수집 모듈.

3개 소스(Google Trends / Naver DataLab / Naver+Daum 뉴스 메인)를 합쳐
카테고리 화이트리스트 필터를 거친 Top N 토픽을 반환한다.

원본: ~/automation/giwekwang/skills/web_scraper/
v1.0 변경: aggregate_topics.aggregate(category, top_n) — 카테고리 필터 추가.
"""
