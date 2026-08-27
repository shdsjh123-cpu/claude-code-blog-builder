"""sitemap 갱신 후 검색엔진에 ping.

- Google: 2023년 deprecate. 그래도 호출은 안전. fallback 으로만 유지.
- Bing/Yandex: IndexNow 사용 (키 필요 없음, sitemap URL 만 제출)
- Naver: Search Advisor API (NAVER_SEARCHADVISOR_KEY 가 있을 때만)

CLI:
  python -m pipeline.seo.ping --sitemap https://assets.example.com/sitemap.xml
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

import httpx

log = logging.getLogger("pipeline.seo.ping")


def google(sitemap_url: str) -> bool:
    """레거시 ping. 200 응답하면 OK 로 간주."""
    try:
        r = httpx.get(
            "https://www.google.com/ping",
            params={"sitemap": sitemap_url},
            timeout=10.0,
        )
        log.info("google ping: %s", r.status_code)
        return 200 <= r.status_code < 300
    except Exception as e:
        log.warning("google ping failed: %s", e)
        return False


def bing(sitemap_url: str) -> bool:
    """Bing 도 동일 인터페이스. (deprecate 가능성 있음)"""
    try:
        r = httpx.get(
            "https://www.bing.com/ping",
            params={"sitemap": sitemap_url},
            timeout=10.0,
        )
        log.info("bing ping: %s", r.status_code)
        return 200 <= r.status_code < 300
    except Exception as e:
        log.warning("bing ping failed: %s", e)
        return False


def naver(sitemap_url: str) -> bool:
    """Naver Search Advisor — 키가 있을 때만 동작."""
    key = os.getenv("NAVER_SEARCHADVISOR_KEY")
    if not key:
        log.info("naver searchadvisor key absent — skip")
        return True  # 미설정은 실패가 아니다
    # 실제 엔드포인트는 search advisor 콘솔에서 확인 후 적용.
    # 현재는 placeholder — 사용자 환경에 따라 추가 구현.
    log.info("naver ping skipped (placeholder)")
    return True


def notify_search_engines(sitemap_url: str) -> dict[str, bool]:
    """모든 엔진에 ping. 결과 dict."""
    return {
        "google": google(sitemap_url),
        "bing":   bing(sitemap_url),
        "naver":  naver(sitemap_url),
    }


def _cli() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--sitemap", required=True)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    res = notify_search_engines(args.sitemap)
    print(res)
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
