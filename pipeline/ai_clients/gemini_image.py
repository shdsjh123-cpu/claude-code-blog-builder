"""Gemini 2.5 Flash Image — 트렌드 블로그 썸네일 (800x800).

원본: ~/automation/giwekwang/skills/ai_clients/gemini_image.py
v1.0 변경: build_prompt(topic, category) 헬퍼 추가.

CLI:
  python -m pipeline.ai_clients.gemini_image --prompt "..." --out /tmp/t.jpg
"""

from __future__ import annotations

import argparse
import logging
import sys
from io import BytesIO
from pathlib import Path

from google import genai
from google.genai import types
from PIL import Image

from pipeline.config import IMAGE_MODEL

log = logging.getLogger("pipeline.ai_clients.gemini_image")

_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        import os
        # 2026-08-11 비용 정책: Gemini 이미지 생성(장당 ≈₩55 과금) 기본 차단.
        if os.environ.get("GEMINI_IMAGE_ALLOW") != "1":
            raise RuntimeError(
                "Gemini 이미지 생성이 비용 정책으로 차단됨 — 의도된 실행이면 GEMINI_IMAGE_ALLOW=1 설정")
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY missing in env")
        _client = genai.Client(api_key=key)
    return _client


def _extract_image_bytes(resp) -> bytes | None:
    for cand in getattr(resp, "candidates", []) or []:
        content = getattr(cand, "content", None)
        if not content:
            continue
        for part in getattr(content, "parts", []) or []:
            inline = getattr(part, "inline_data", None)
            if inline and getattr(inline, "data", None):
                return inline.data
    return None


# 카테고리별 시각 톤 가이드 (프롬프트에 자동 주입)
CATEGORY_VISUAL = {
    "it":      "tech, futuristic, blue/cyan accents, minimal sci-fi feel",
    "economy": "financial, charts, gold/green accents, sober editorial mood",
    "society": "people, urban scenes, warm earth tones, photojournalism feel",
}


def build_prompt(topic: str, category: str, title: str | None = None) -> str:
    """오케스트레이터가 사용할 표준 프롬프트 생성."""
    visual = CATEGORY_VISUAL.get(category, "clean editorial style")
    title_part = f' (article title: "{title}")' if title else ""
    return (
        f"Create a blog thumbnail image for the topic: '{topic}'{title_part}. "
        f"Category: {category}. Visual style: {visual}. "
        "No text or letters overlaid on the image. Square 800x800. "
        "Vibrant but balanced colors, modern editorial photography or illustration. "
        "Avoid logos, brand marks, watermarks, real people's faces."
    )


def generate(prompt: str, out_path: Path | str, size: tuple[int, int] = (800, 800)) -> Path:
    """프롬프트 → 이미지 파일 저장. 실패 시 RuntimeError (1회 retry 후)."""
    out_path = Path(out_path)
    client = _get_client()
    full_prompt = (
        f"{prompt}\n\n"
        f"Style: modern blog thumbnail, clean, eye-catching, {size[0]}x{size[1]} square, "
        "no text overlays, vibrant but balanced colors."
    )

    last_err: Exception | None = None
    for attempt in (1, 2):
        try:
            resp = client.models.generate_content(
                model=IMAGE_MODEL,
                contents=full_prompt,
                config=types.GenerateContentConfig(response_modalities=["IMAGE", "TEXT"]),
            )
            data = _extract_image_bytes(resp)
            if not data:
                raise RuntimeError("gemini returned no image bytes")
            img = Image.open(BytesIO(data)).convert("RGB")
            if img.size != size:
                img = img.resize(size, Image.LANCZOS)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(out_path, format="JPEG", quality=90)
            return out_path
        except Exception as e:
            log.warning("gemini attempt %d failed: %s", attempt, e)
            last_err = e
    raise RuntimeError(f"gemini image generation failed: {last_err}")


def _cli() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--prompt", required=True)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    out = generate(args.prompt, args.out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
