#!/usr/bin/env python3
"""Regenerate examples/demo.gif (dark -> light demo fade).

Maintainer tool, not part of the zero-dependency CLI: it
needs `rsvg-convert` (librsvg) to rasterize the demo SVG
and Pillow to blend/encode frames. The committed GIF is
640x336, 25 frames; tests guard its header, dimensions,
and trailer so accidental corruption is caught in CI even
though CI does not regenerate it (encoder output varies
by Pillow version, so byte-identity is not promised).

Usage: python3 examples/make_demo_gif.py
"""

import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRAME_COUNT = 25


def frame_alphas():
    """13 frames dark->light, 12 back: a 25-frame loop.
    Tests assert the committed GIF has this many frames."""
    steps = [i / 12 for i in range(13)] + \
        [i / 12 for i in range(11, -1, -1)]
    assert len(steps) == FRAME_COUNT
    return steps


def render(theme, directory):
    svg = os.path.join(directory, f"demo-{theme}.svg")
    png = os.path.join(directory, f"demo-{theme}.png")
    subprocess.run(
        [sys.executable, os.path.join(ROOT, "repofresco.py"),
         "--demo", "--theme", theme, "-o", svg],
        check=True)
    subprocess.run(
        ["rsvg-convert", "-w", "640", "-h", "336", svg,
         "-o", png],
        check=True)
    return png


def main():
    try:
        from PIL import Image
    except ImportError:
        sys.exit("Pillow is required: pip install pillow")
    with tempfile.TemporaryDirectory() as td:
        dark = Image.open(render("dark", td)).convert("RGB")
        light = Image.open(render("light", td)).convert("RGB")
        frames = []
        for alpha in frame_alphas():
            frames.append(Image.blend(dark, light, alpha))
        out = os.path.join(ROOT, "examples", "demo.gif")
        frames[0].save(out, save_all=True,
                       append_images=frames[1:],
                       duration=120, loop=0)
        print(f"wrote {out} ({len(frames)} frames)")


if __name__ == "__main__":
    main()
