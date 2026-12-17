"""สร้างไอคอนจาก mod/web/icon.svg (ต้นฉบับตัวเดียว)

    python scripts/make_icon.py

- mod/web/icon.ico  — ไอคอนของ shortcut Windows (16/20/24/32/40/48/64/256 px วาดจาก SVG ทีละขนาด ไม่ย่อจากรูปใหญ่)
- mod/web/index.html — แทนบรรทัด <link rel="icon"> ด้วย SVG แบบ data URI (หน้าเว็บกับหน้าต่าง Edge ใช้เป็นไอคอน)

วาดด้วย Edge ผ่าน Playwright (เครื่องนี้ไม่มี Chromium ของ Playwright) · ต้องมี playwright + Pillow
ใช้ตอนพัฒนาเท่านั้น — ปลั๊กอินไม่เรียกไฟล์นี้
"""
from __future__ import annotations

import base64
import io
import os
import re
import sys
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "mod", "web")
SVG = os.path.join(WEB, "icon.svg")
ICO = os.path.join(WEB, "icon.ico")
HTML = os.path.join(WEB, "index.html")
SIZES = (16, 20, 24, 32, 40, 48, 64, 256)
LINK = re.compile(r'<link rel="icon"[^>]*>')


def minify(svg: str) -> str:
    svg = re.sub(r"<!--.*?-->", "", svg, flags=re.S)
    return re.sub(r">\s+<", "><", svg).strip()


def favicon_link(svg: str) -> str:
    # ไม่เข้ารหัส / = : ช่องว่าง ให้ยังอ่านออกใน HTML · " ต้องเข้ารหัสเพราะอยู่ใน href="…"
    return f'<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{urllib.parse.quote(minify(svg), safe="/=: ")}">'


def render(svg: str) -> dict:
    from playwright.sync_api import sync_playwright

    uri = "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode()
    out = {}
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge")
        for s in SIZES:
            pg = b.new_page(viewport={"width": s, "height": s}, device_scale_factor=1)
            pg.set_content(f'<html><body style="margin:0;background:transparent">'
                           f'<img src="{uri}" width="{s}" height="{s}" style="display:block"></body></html>')
            pg.wait_for_function("document.images[0].complete && document.images[0].naturalWidth > 0")
            out[s] = pg.screenshot(omit_background=True, clip={"x": 0, "y": 0, "width": s, "height": s})
            pg.close()
        b.close()
    return out


def main() -> None:
    from PIL import Image

    with open(SVG, encoding="utf-8") as f:
        svg = f.read()
    imgs = [Image.open(io.BytesIO(png)).convert("RGBA") for png in render(svg).values()]
    big = imgs[-1]
    big.save(ICO, format="ICO", sizes=[(s, s) for s in SIZES], append_images=imgs[:-1])

    with open(HTML, encoding="utf-8", newline="") as f:
        html = f.read()
    if len(LINK.findall(html)) != 1:
        sys.exit(f"หา <link rel=\"icon\"> ใน {HTML} ไม่เจอ หรือเจอมากกว่าหนึ่ง")
    new = LINK.sub(lambda _: favicon_link(svg), html)
    if new != html:
        with open(HTML, "w", encoding="utf-8", newline="") as f:
            f.write(new)
    print(f"{ICO} ({len(SIZES)} ขนาด) · favicon ใน index.html " + ("อัปเดตแล้ว" if new != html else "ตรงอยู่แล้ว"))


if __name__ == "__main__":
    main()
