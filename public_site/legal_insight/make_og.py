#!/usr/bin/env python3
"""법률맛집 기본 OG 이미지 생성기 (2026-06-05).

홈/사이트 단위 공유(카톡·페북·트위터) 시 쓰이는 1200x630 기본 OG.
개별 글은 R2 썸네일을 쓰고, 썸네일 없을 때 이 이미지로 폴백한다.
브랜드: 다크 플럼 #2A1F2D 바탕 + 크림 #F5F1E8 타이틀 + 테라코타 #B8826B 액센트.
재생성: python3 make_og.py  → static/og-default.jpg
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "static"
OUT.mkdir(exist_ok=True)

W, H = 1200, 630
BG     = (42, 31, 45)      # #2A1F2D 다크 플럼
FG     = (245, 241, 232)   # #F5F1E8 크림
ACCENT = (184, 130, 107)   # #B8826B 테라코타
MUTED  = (190, 178, 188)

FONT_PATH = "/System/Library/Fonts/AppleSDGothicNeo.ttc"


def _font(size, bold=True):
    for idx in ([6, 5, 4, 3, 2, 1, 0] if bold else [0, 1, 2]):
        try:
            return ImageFont.truetype(FONT_PATH, size, index=idx)
        except Exception:
            continue
    return ImageFont.load_default()


def main():
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # 외곽 미세 보더 (크림 8% )
    d.rectangle([28, 28, W - 29, H - 29], outline=(70, 58, 72), width=2)

    pad = 96

    # 상단 라벨 (테라코타 소문자 트래킹)
    label = "L E G A L   T A S T E"
    fl = _font(30, bold=True)
    d.text((pad, pad), label, font=fl, fill=ACCENT)

    # 메인 타이틀 "법률맛집"
    ft = _font(150, bold=True)
    d.text((pad - 4, pad + 60), "법률맛집", font=ft, fill=FG)

    # 액센트 바
    by = pad + 248
    d.rounded_rectangle([pad, by, pad + 132, by + 12], radius=6, fill=ACCENT)

    # 서브 카피 (두 줄)
    fs = _font(38, bold=False)
    d.text((pad, by + 44), "변호사 3인의 공개 블로그를", font=fs, fill=MUTED)
    d.text((pad, by + 96), "미디어 시점에서 재해설하는 독립 큐레이션", font=fs, fill=MUTED)

    # 하단 도메인
    fd = _font(28, bold=True)
    d.text((pad, H - pad - 8), "harvester.cloud", font=fd, fill=(150, 140, 150))

    out = OUT / "og-default.jpg"
    img.save(out, "JPEG", quality=90, optimize=True)
    print(f"[+] OG image written: {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
