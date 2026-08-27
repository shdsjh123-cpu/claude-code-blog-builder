#!/usr/bin/env python3
"""법률맛집 파비콘 생성기 (2026-06-05).

브랜드: 다크 플럼 #2A1F2D 바탕 + 크림 #F5F1E8 "법" 모노그램 + 테라코타 #B8826B 액센트 바.
고해상도(1024) 마스터를 만든 뒤 LANCZOS 다운스케일 → ico/png 세트 출력.
재생성: python3 make_favicon.py
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "static"
OUT.mkdir(exist_ok=True)

BG     = (42, 31, 45, 255)     # #2A1F2D 다크 플럼 (헤더색)
FG     = (245, 241, 232, 255)  # #F5F1E8 크림
ACCENT = (184, 130, 107, 255)  # #B8826B 테라코타

FONT_PATH = "/System/Library/Fonts/AppleSDGothicNeo.ttc"
GLYPH = "법"
M = 1024  # 마스터 해상도

def master():
    img = Image.new("RGBA", (M, M), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # 둥근 사각형 배경 (radius ~22%)
    r = int(M * 0.22)
    d.rounded_rectangle([0, 0, M - 1, M - 1], radius=r, fill=BG)
    # 하단 액센트 바
    bar_h = int(M * 0.075)
    bar_w = int(M * 0.34)
    bx = (M - bar_w) // 2
    by = int(M * 0.80)
    d.rounded_rectangle([bx, by, bx + bar_w, by + bar_h],
                        radius=bar_h // 2, fill=ACCENT)
    # "법" 글리프 — AppleSDGothicNeo Bold(index 찾기), 중앙 정렬
    fsize = int(M * 0.62)
    font = None
    for idx in range(6):  # TTC 내 Bold 우선 탐색
        try:
            f = ImageFont.truetype(FONT_PATH, fsize, index=idx)
            name = (f.getname()[1] or "").lower()
            font = f
            if "bold" in name or "heavy" in name:
                break
        except Exception:
            continue
    if font is None:
        font = ImageFont.truetype(FONT_PATH, fsize)
    bbox = d.textbbox((0, 0), GLYPH, font=font)
    gw, gh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    gx = (M - gw) // 2 - bbox[0]
    gy = int(M * 0.40) - gh // 2 - bbox[1]  # 액센트 바 위쪽으로 약간 올림
    d.text((gx, gy), GLYPH, font=font, fill=FG)
    return img

def main():
    m = master()
    m.save(OUT / "icon-512.png", sizes=[(512, 512)])
    Image.Image.resize  # noqa
    for size, name in [(512, "icon-512.png"), (192, "icon-192.png"),
                       (180, "apple-touch-icon.png"),
                       (32, "favicon-32.png"), (16, "favicon-16.png")]:
        m.resize((size, size), Image.LANCZOS).save(OUT / name)
    # multi-size .ico
    m.resize((48, 48), Image.LANCZOS).save(
        OUT / "favicon.ico",
        sizes=[(16, 16), (32, 32), (48, 48)],
    )
    print("✓ favicon set →", OUT)
    for p in sorted(OUT.glob("favicon*")) + sorted(OUT.glob("icon-*")) + [OUT / "apple-touch-icon.png"]:
        if p.exists():
            print(f"   {p.name:24} {p.stat().st_size:>6} B")

if __name__ == "__main__":
    main()
