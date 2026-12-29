"""Original speaker illustration and in-memory, album-tinted player backgrounds."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

PAPER = "#f3f4f8"
INK = "#181b23"
MUTED = "#626875"
ACCENT = "#007657"
MINT = "#e2f6ee"
WHITE = "#ffffff"
AMBER = "#955512"
RULE = "#e7e8ed"
RESAMPLE = Image.Resampling.LANCZOS


def rounded(image: Image.Image, radius: int) -> Image.Image:
    """Mask only the outside corners, including at fractional Windows scales."""
    w, h = image.size
    mask = Image.new("L", (w * 2, h * 2))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1), radius * 2, fill=255)
    result = image.convert("RGBA")
    result.putalpha(mask.resize(image.size, RESAMPLE))
    return result


def _fade(image, surface=WHITE):
    w, h = image.size
    ramp = Image.linear_gradient("L").resize((w, h))
    mask = ramp.point(lambda n: min(255, max(0, (n - 100) * 1.8)))
    return Image.composite(Image.new("RGB", image.size, surface), image, mask)


def album_scene(cover: Image.Image, width: int, height: int, surface=WHITE) -> Image.Image:
    """Keep the original square thumbnail separate from the UI treatment."""
    small = ImageOps.fit(cover, (96, 48)).filter(ImageFilter.GaussianBlur(12))
    backdrop = Image.blend(small, Image.new("RGB", small.size, surface), 0.44)
    scene = _fade(backdrop.resize((width, height), Image.Resampling.BICUBIC), surface)
    unit = height / 184
    side = round(152 * unit)
    left, top = (width - side) // 2, round(16 * unit)
    radius = round(15 * unit)
    shade = Image.new("L", scene.size)
    ImageDraw.Draw(shade).rounded_rectangle(
        (left, top, left + side, top + side + round(5 * unit)), radius, fill=96
    )
    shadow = shade.filter(ImageFilter.GaussianBlur(7 * unit))
    scene.paste(INK, (0, 0, width, height), shadow)
    # Blend the last few pixels into the white title row.
    fade = round(10 * unit)
    mask = Image.linear_gradient("L").resize((width, fade))
    scene.paste(surface, (0, height - fade, width, height), mask)
    square = rounded(cover.resize((side, side), RESAMPLE), radius)
    scene.paste(square, (left, top), square)
    return rounded_top(scene, round(22 * unit))


def rounded_top(image, radius):
    result = rounded(image, radius)
    # The bottom edge joins the white text area of the card.
    result.paste(
        image.crop((0, image.height - radius, image.width, image.height)), (0, image.height - radius)
    )
    return result


def speaker_scene(width: int, height: int, surface=WHITE) -> Image.Image:
    with Image.open(Path(__file__).with_name("speaker.png")) as speaker:
        image = speaker.resize((width, height), RESAMPLE)
        if surface != WHITE:
            ramp = Image.linear_gradient("L").resize(image.size)
            mask = ramp.point(lambda n: min(255, max(0, (n - 199) * 5)))
            image.paste(surface, (0, 0, width, height), mask)
        return image
