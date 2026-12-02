"""Icônes d'application de Jarvis, d'après le dessin de favicon.svg (anneau coupé, cœur bleu, point blanc).
- deploy/mac/jarvis-icon.png : 1024 px, forme d'icône macOS (carré arrondi de 824 px, marge autour), pour Jarvis.app ;
- src/jarvis/static/jarvis-maskable-512.png : plein cadre, dessin dans la zone sûre, pour l'application installée du navigateur.
Lancer, depuis la racine du dépôt : uv run --with pillow python deploy/mac/icone.py ."""
import math, sys
from pathlib import Path
from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(sys.argv[1])
SS = 2  # suréchantillonnage


def background(size: int) -> Image.Image:
    """Bleu nuit, plus clair en haut : dégradé vertical et halo central discret."""
    top, mid, low = (12, 44, 104), (0, 18, 53), (0, 8, 28)
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(size):
        t = y / (size - 1)
        a, b, u = (top, mid, t / .45) if t < .45 else (mid, low, (t - .45) / .55)
        row = tuple(round(a[i] + (b[i] - a[i]) * u) for i in range(3))
        for x in range(size):
            px[x, y] = row
    return img


def mark(size: int, scale: float) -> Image.Image:
    """Le dessin, centré : scale = pixels par unité du favicon (64 unités de large)."""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    c, r, w = size / 2, 22 * scale, 7 * scale
    start, end = -60, -60 + 360 * 104 / (2 * math.pi * 22)
    d.arc([c - r - w / 2, c - r - w / 2, c + r + w / 2, c + r + w / 2], start, end, fill=(92, 225, 255, 255), width=round(w))
    for angle in (start, end):  # bouts arrondis
        x, y = c + r * math.cos(math.radians(angle)), c + r * math.sin(math.radians(angle))
        d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=(92, 225, 255, 255))
    d.ellipse([c - 7 * scale, c - 7 * scale, c + 7 * scale, c + 7 * scale], fill=(51, 51, 235, 255))
    d.ellipse([c - 3.5 * scale, c - 3.5 * scale, c + 3.5 * scale, c + 3.5 * scale], fill=(255, 255, 255, 255))
    return layer


def compose(size: int, scale: float) -> Image.Image:
    img = background(size).convert("RGBA")
    m = mark(size, scale)
    glow = m.filter(ImageFilter.GaussianBlur(size / 28))
    glow.putalpha(glow.getchannel("A").point(lambda a: round(a * .55)))
    img.alpha_composite(glow)
    img.alpha_composite(m)
    return img


def mac_icon() -> Image.Image:
    size, box, radius = 1024 * SS, 824 * SS, 185 * SS
    art = compose(box, box * .70 / 64)
    edge = ImageDraw.Draw(art)  # filet clair, comme une arête éclairée par le haut
    edge.rounded_rectangle([SS, SS, box - SS - 1, box - SS - 1], radius=radius, outline=(140, 190, 255, 60), width=2 * SS)
    mask = Image.new("L", (box, box), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, box - 1, box - 1], radius=radius, fill=255)
    art.putalpha(ImageChops.multiply(art.getchannel("A"), mask))
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    off = (size - box) // 2
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([off, off + 10 * SS, off + box, off + box + 10 * SS], radius=radius, fill=(0, 0, 0, 90))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(12 * SS)))
    canvas.alpha_composite(art, (off, off))
    return canvas.resize((1024, 1024), Image.LANCZOS)


def maskable() -> Image.Image:
    size = 512 * SS
    return compose(size, size * .56 / 64).convert("RGB").resize((512, 512), Image.LANCZOS)


mac_icon().save(ROOT / "deploy" / "mac" / "jarvis-icon.png", optimize=True)
maskable().save(ROOT / "src" / "jarvis" / "static" / "jarvis-maskable-512.png", optimize=True)
