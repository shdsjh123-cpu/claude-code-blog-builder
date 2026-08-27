# 법률 인사이트 — 독립 공개 사이트

`localhost:7700` 의 운영자 뷰어와 별도로, 발행된 큐레이션 글을 **인사이트 매거진 톤**으로 보여주는 정적 사이트입니다.

참조 디자인 (블로그자동화/Downloads):
- `blog.ehyun.co.kr` — 다크 와인 헤더 + 카테고리 칩
- `blog.sugar-legal` — 화이트 클린 카드 그리드
- `blog.ehyun.co.kr/becoming-lawyer-guide` — 좌측 TOC + 본문 + 작성자 카드

외부 의존: **0** (Python stdlib only)

---

## 빠른 시작

### 1. 빌드 + 로컬 미리보기
```bash
python public_site/legal_insight/builder.py --serve --port 7710
# → http://127.0.0.1:7710
```

### 2. 빌드만 (배포용)
```bash
python public_site/legal_insight/builder.py
# → public_site/legal_insight/dist/
```

산출물:
```
dist/
├── index.html                  # 메인 (Hero + 카드 그리드)
├── category/{news,compare,faq,weekly}/index.html
├── post/{id}/index.html        # 상세 (TOC + 본문 + 변호사 카드)
├── static/style.css
├── sitemap.xml
├── robots.txt
└── 404.html
```

---

## Cloudflare Pages 배포

### 옵션 A — wrangler CLI (recommended, 1분 배포)
```bash
# 최초 1회: wrangler 로그인
npx wrangler login

# 빌드 후 배포
python public_site/legal_insight/builder.py
npx wrangler pages deploy public_site/legal_insight/dist \
  --project-name legal-insight
```
첫 배포 시 프로젝트 이름을 묻습니다. `legal-insight` 추천.
→ `https://legal-insight.pages.dev` 자동 발급.

### 옵션 B — Cloudflare 대시보드 (GUI)
1. https://dash.cloudflare.com/?to=/:account/pages 접속
2. **Create application** → **Upload assets**
3. 프로젝트 이름: `legal-insight`
4. `public_site/legal_insight/dist` 폴더를 zip 으로 압축해서 업로드
5. 배포 완료 후 `legal-insight.pages.dev` 도메인 확인

### 옵션 C — Git 연동 자동 배포
1. GitHub repo 에 `public_site/legal_insight/dist` 를 푸시
2. Cloudflare Pages → **Connect to Git**
3. Build command: `python public_site/legal_insight/builder.py`
4. Output directory: `public_site/legal_insight/dist`
5. Environment variables: 없음 (DB 경로는 빌드 시점에 자동 해결)

> ⚠️ Git 연동 시 `output/db/legal_news.db` 도 함께 push 되어야 합니다.
> DB가 큰 경우 옵션 A/B가 더 깔끔합니다.

### 커스텀 도메인 연결
Cloudflare Pages 프로젝트 → **Custom domains** → 도메인 입력 → CNAME 추가.

---

## 매일 자동 빌드 (선택)

`legal-news-curator` 가 새 글을 발행한 후 자동으로 사이트를 다시 빌드하고 싶다면:

```bash
# ops/legal_news/run_format.sh 끝에 추가
python "$PROJ_ROOT/public_site/legal_insight/builder.py"
npx wrangler pages deploy "$PROJ_ROOT/public_site/legal_insight/dist" \
  --project-name legal-insight \
  --branch main 2>&1 | tee -a "$PROJ_ROOT/output/logs/pages-deploy.log"
```

또는 launchd 매일 새벽 1회:
```
~/Library/LaunchAgents/com.legal-insight.rebuild.plist
```

---

## 디자인 변경

색상 / 폰트 / 레이아웃: `static/style.css` 의 CSS 변수 (`:root`) 만 수정.

```css
:root {
  --c-header:     #2A1F2D;   /* 헤더 배경 (다크 와인) */
  --c-accent:     #B8826B;   /* 강조색 (warm brown) */
  --c-bg:         #FAFAF8;   /* 본문 배경 */
  ...
}
```

레이아웃 (그리드 컬럼 수, sticky TOC 폭 등) 도 같은 파일에서 조정.
빌더 (`builder.py`) 는 시멘틱 HTML만 생성하므로 CSS만 갈아끼우면 디자인 전면 변경 가능.

---

## 사이트 정보 변경

`builder.py` 상단:
```python
SITE_NAME = "법률 인사이트"
SITE_TAGLINE = "LEGAL INSIGHT"
SITE_DESC = "..."
SITE_URL = "https://legal-insight.pages.dev"   # 배포 후 실제 URL로 변경
```

`SITE_URL` 은 sitemap.xml 과 robots.txt 에 반영됩니다. 커스텀 도메인 연결 후 반드시 갱신.

---

## 한계 / 알려진 이슈

- 현재 변호사 아바타는 이니셜 원형 (실제 사진 없음). 사진 추가하려면 `lawyers` 테이블에 `avatar_url` 컬럼 추가 + `builder.py` 의 `author_box_html` 수정.
- 카카오톡 공유 버튼은 placeholder. 카카오 JavaScript SDK 통합 시 활성화 가능.
- 본문에 이미지가 거의 없는 글은 hero 이미지만 R2 썸네일을 사용 — 본문 내 이미지가 필요하면 `curated_posts.image_urls` 활용 패턴 추가 가능.
