"""Build one numbered image of a channel's recent thumbnails, so Claude can judge them in a single look (TH-2)."""
from __future__ import annotations

import io
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .web import UA

W, H = 320, 180


def _get(url: str):
    from PIL import Image

    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15) as r:
            data = r.read(2_000_000)
        return Image.open(io.BytesIO(data)).convert("RGB").resize((W, H))
    except Exception:
        return None


def tile(urls: list[str], out_path: Path, cols: int = 5) -> Path | None:
    """Thumbnails in a grid, numbered 1..n from newest. Returns the file, or None if too few loaded."""
    from PIL import Image, ImageDraw

    with ThreadPoolExecutor(5) as pool:
        imgs = list(pool.map(_get, urls))
    pairs = [(i + 1, im) for i, im in enumerate(imgs) if im is not None]
    if len(pairs) < 3:
        return None
    rows = (len(pairs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * W, rows * H), "white")
    draw = ImageDraw.Draw(sheet)
    for k, (num, im) in enumerate(pairs):
        x, y = (k % cols) * W, (k // cols) * H
        sheet.paste(im, (x, y))
        draw.rectangle([x, y, x + 34, y + 26], fill="black")
        draw.text((x + 8, y + 6), str(num), fill="white")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, "JPEG", quality=80)
    return out_path
