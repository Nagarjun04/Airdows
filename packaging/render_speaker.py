"""Regenerate the original Airdows illustration during design, never during startup."""

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from airdows.windows.artwork import RESAMPLE, _fade, rounded_top


def speaker_scene(width: int, height: int) -> Image.Image:
    """Draw a woven desktop speaker in a softly lit field of sound waves."""
    # Render in logical units. Use a fixed grid so the knit stays stable across DPIs.
    y, x = np.mgrid[:576, :1140].astype(np.float32) / 3
    x -= 190

    def glow(cx, cy, rx, ry):
        return np.exp(-(((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2))

    def mix(base, tint, strength):
        return base + (np.asarray(tint, dtype=np.float32) - base) * strength[..., None]

    def rgb(color):
        return Image.fromarray(np.clip(color, 0, 255).astype(np.uint8))

    bg = mix(np.full((*x.shape, 3), 235, np.float32), (140, 239, 211), glow(-116, 34, 140, 95))
    bg = mix(bg, (166, 196, 254), glow(145, 46, 145, 98))
    bg = mix(bg, (241, 218, 255), glow(46, 104, 116, 58))
    bg = mix(bg, (255, 255, 255), glow(0, 104, 100, 78))
    field = _fade(rgb(bg))
    waves = Image.new("RGBA", field.size)
    pen = ImageDraw.Draw(waves)
    for n in range(24):
        u = n / 23
        points = [
            (i, 3 * (84 + (u - 0.5) * 42 + 22 * np.sin(i / 97 + u * 3.8) + 8 * np.cos(i / 62)))
            for i in range(0, field.width + 4, 3)
        ]
        pen.line(points, fill=(255, 255, 255, 136), width=2)
    field.paste(waves, mask=waves)
    bg = np.array(field, dtype=np.float32)
    bg *= (1 - 0.18 * glow(3, 170, 67, 9) - 0.36 * glow(1, 168, 42, 4))[..., None]

    # Elliptical top and foot with a rounded-knit side wall, lit from the left.
    t = (y - 99) / 72
    r = 70 * (1 - 0.10 * t**2 - 0.16 * t**6)
    u = x / np.maximum(r, 1)
    front = np.sqrt(np.clip(1 - u * u, 0, 1))
    surface = (np.abs(u) < 1) & (y > 41 - 18 * front) & (y < 148 + 23 * front)
    light = 20 + 48 * glow(-35, 69, 50, 72) + 20 * glow(68, 83, 10, 54)
    light += 42 * np.exp(-(((y - 41 - 17 * front) / 12) ** 2)) + 16 * (1 - front)
    weave_x = np.arcsin(np.clip(u, -1, 1)) * 70
    weave_y = y - 16 * front
    a = np.cos((weave_x + weave_y) * 1.46)
    b = np.cos((weave_x - weave_y) * 1.46)
    light *= (0.82 + 0.22 * (a + b) - 0.11 * a * b) * np.clip((177 - y) / 40, 0.35, 1)
    body = light[..., None] * np.array([0.83, 0.97, 1.12], dtype=np.float32)
    body = mix(body, (137, 237, 216), 0.44 * glow(-69, 77, 10, 56))
    body = mix(body, (147, 181, 250), 0.38 * glow(69, 82, 9, 54))
    bg[surface] = body[surface]

    # Smoked glass, brushed silver rim and a reflected teal light.
    ring = np.hypot(x / 60, (y - 42) / 20)
    glass = mix(np.full_like(bg, 16), (69, 92, 116), glow(-30, 30, 52, 24))
    glass = mix(glass, (50, 247, 192), 0.87 * glow(-13, 43, 24, 6))
    glass = mix(glass, (74, 154, 255), 0.9 * glow(13, 41, 22, 7))
    glass = mix(glass, (201, 180, 255), 0.72 * glow(24, 44, 12, 4))
    glass = mix(glass, (206, 236, 241), 0.6 * np.exp(-(((ring - 0.986) / 0.015) ** 2)))
    bg[ring <= 1] = glass[ring <= 1]
    image = rgb(bg)
    pen = ImageDraw.Draw(image)
    pen.line((443, 126, 465, 126), fill="#d8e7ef", width=3)
    pen.line((675, 126, 697, 126), fill="#d8e7ef", width=3)
    pen.line((686, 121, 686, 131), fill="#d8e7ef", width=3)
    return rounded_top(image.resize((width, height), RESAMPLE), round(22 * width / 380))


if __name__ == "__main__":
    destination = Path(__file__).resolve().parents[1] / "src/airdows/windows/speaker.png"
    speaker_scene(760, 384).save(destination, optimize=True)
