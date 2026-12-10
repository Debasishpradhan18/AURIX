"""Generate multi-resolution obsidian-cyan/violet AURIX.ico icon via Pillow."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw


def generate_aurix_icon(out_path: Path) -> Path:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer midnight dark sphere background
    draw.ellipse((12, 12, size - 12, size - 12), fill=(8, 13, 24, 255), outline=(0, 240, 255, 255), width=10)
    # Violet mid ring
    draw.ellipse((34, 34, size - 34, size - 34), outline=(139, 92, 246, 230), width=8)
    # Inner glowing cyan core
    draw.ellipse((68, 68, size - 68, size - 68), fill=(0, 240, 255, 220))
    draw.ellipse((96, 96, size - 96, size - 96), fill=(230, 249, 255, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return out_path


if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "aurix" / "ui" / "assets" / "AURIX.ico"
    print(f"Generated icon: {generate_aurix_icon(target)}")
