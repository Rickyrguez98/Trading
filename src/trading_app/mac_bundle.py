"""Build ``Finance Bull.app``: a Mac app that opens the Finance Bull desk.

    python -m trading_app.mac_bundle              # -> ~/Applications/Finance Bull.app

The bundle is a thin launcher: its executable runs ``trading_app.desktop``
with this project's virtual environment and folder, so it always runs the
code you have checked out. Rebuild it if you move the project folder.
Nothing is installed outside the app bundle itself.
"""
from __future__ import annotations

import argparse
import math
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
BRAND = PROJECT / "src/trading_app/web/static/brand"
NAME = "Finance Bull"


def _bezier(p0, p1, p2, n=60):
    return [((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
             (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1]) for t in (i / n for i in range(n + 1))]


def app_icon(dest_png: Path) -> Path:
    """A 1024 px grayscale icon: a simple bull's head with a dollar sign, on the macOS icon grid.

    Drawn at 4x and scaled down for smooth edges. Charcoal plate (824 px,
    185 px corners), light-gray head, mid-gray horns and muzzle.
    """
    from PIL import Image, ImageDraw, ImageFont

    k = 4
    size = 1024 * k

    def pt(x, y):
        return (x * k, y * k)

    def mirror(points):
        return [(size - x, y) for x, y in points]

    def horn(base, ctrl, tip, width):
        pts = _bezier(base, ctrl, tip)
        left, right = [], []
        for i, (x, y) in enumerate(pts):
            a, b = pts[min(i + 1, len(pts) - 1)], pts[max(i - 1, 0)]
            dx, dy = a[0] - b[0], a[1] - b[1]
            length = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / length, dx / length
            w = width * (1 - i / (len(pts) - 1)) ** 0.8 / 2
            left.append(pt(x + nx * w, y + ny * w))
            right.append(pt(x - nx * w, y - ny * w))
        return left + right[::-1]

    def oval(cx, cy, rx, ry, rot):
        r = math.radians(rot)
        return [pt(cx + rx * math.cos(t) * math.cos(r) - ry * math.sin(t) * math.sin(r),
                   cy + rx * math.cos(t) * math.sin(r) + ry * math.sin(t) * math.cos(r))
                for t in (2 * math.pi * i / 90 for i in range(90))]

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    plate = Image.new("RGBA", (size, size))
    shade = ImageDraw.Draw(plate)
    for y in range(size):                                  # charcoal, lighter at the top
        v = int(78 - 46 * y / size)
        shade.line([(0, y), (size, y)], fill=(v, v, v, 255))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pt(100, 100), pt(924, 924)], radius=185 * k, fill=255)
    img.paste(plate, (0, 0), mask)
    rim = Image.new("L", (size, size), 0)
    ImageDraw.Draw(rim).rounded_rectangle([pt(100, 100), pt(924, 924)], radius=185 * k, outline=70, width=3 * k)
    img.paste((255, 255, 255, 255), (0, 0), rim)

    d = ImageDraw.Draw(img)
    light, mid, dark, ink = (236, 236, 236, 255), (196, 196, 196, 255), (150, 150, 150, 255), (44, 44, 44, 255)
    h = horn((420, 400), (236, 408), (244, 226), 96)        # out, then up
    d.polygon(h, fill=mid)
    d.polygon(mirror(h), fill=mid)
    ear = oval(318, 470, 72, 27, 24)
    d.polygon(ear, fill=dark)
    d.polygon(mirror(ear), fill=dark)
    head = [pt(*q) for q in _bezier((366, 388), (420, 352), (478, 352))] + [pt(512, 384)]   # brow with a tuft
    head += [pt(*q) for q in _bezier((546, 352), (604, 352), (658, 388))]
    head += [pt(*q) for q in _bezier((658, 388), (690, 540), (606, 676))]
    head += [pt(*q) for q in _bezier((606, 676), (512, 712), (418, 676))]
    head += [pt(*q) for q in _bezier((418, 676), (334, 540), (366, 388))]
    d.polygon(head, fill=light)
    d.ellipse([pt(404, 630), pt(620, 752)], fill=mid)       # muzzle, slanted nostrils
    nostril = oval(468, 694, 20, 11, 38)
    d.polygon(nostril, fill=ink)
    d.polygon(mirror(nostril), fill=ink)
    font = None
    for path in ("/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc",
                 "/Library/Fonts/Arial Bold.ttf", "DejaVuSans-Bold.ttf"):
        try:
            font = ImageFont.truetype(path, 214 * k)
            break
        except OSError:
            continue
    if font is not None:
        try:
            font.set_variation_by_name("Bold")
        except Exception:  # noqa: BLE001 - not a variable font: its own weight
            pass
        d.text(pt(512, 516), "$", font=font, fill=ink, anchor="mm")
    img.resize((1024, 1024), Image.LANCZOS).save(dest_png)
    return dest_png


def icns(png: Path, out: Path) -> bool:
    """Convert the 1024 px PNG to .icns with macOS's own sips and iconutil."""
    iconset = out.with_suffix(".iconset")
    shutil.rmtree(iconset, ignore_errors=True)
    iconset.mkdir(parents=True)
    try:
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                px = size * scale
                name = f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
                subprocess.run(["sips", "-z", str(px), str(px), str(png), "--out", str(iconset / name)],
                               check=True, capture_output=True)
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out)], check=True, capture_output=True)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False
    finally:
        shutil.rmtree(iconset, ignore_errors=True)


def build(dest_dir: Path, *, python: Path, root: Path) -> Path:
    app = dest_dir / f"{NAME}.app"
    contents = app / "Contents"
    if app.exists():
        shutil.rmtree(app)
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    png = app_icon(BRAND / "app-icon.png")
    has_icon = icns(png, contents / "Resources" / "FinanceBull.icns")
    plist = {
        "CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleIdentifier": "local.financebull.desk",
        "CFBundleExecutable": "FinanceBull", "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1", "LSMinimumSystemVersion": "11.0", "NSHighResolutionCapable": True,
    }
    if has_icon:
        plist["CFBundleIconFile"] = "FinanceBull"
    with (contents / "Info.plist").open("wb") as fh:
        plistlib.dump(plist, fh)
    log = root / "data" / "app" / "desktop.log"
    launcher = contents / "MacOS" / "FinanceBull"
    launcher.write_text(
        "#!/bin/bash\n"
        f"# Finance Bull launcher: runs the desk from {root}\n"
        f'mkdir -p "{log.parent}"\n'
        f'cd "{root}" || exit 1\n'
        f'exec "{python}" -m trading_app.desktop --root "{root}" >> "{log}" 2>&1\n',
        encoding="utf-8")
    launcher.chmod(0o755)
    return app


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=f"Build {NAME}.app")
    p.add_argument("--dest", default=str(Path.home() / "Applications"))
    p.add_argument("--root", default=str(PROJECT))
    p.add_argument("--python", default=sys.executable)
    args = p.parse_args(argv)
    if sys.platform != "darwin":
        print("This builds a macOS app; run it on a Mac.", file=sys.stderr)
        return 2
    dest = Path(args.dest).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    app = build(dest, python=Path(args.python), root=Path(args.root).resolve())
    print(f"Built {app}\nOpen it from Launchpad or Spotlight (\"{NAME}\"), or drag it to the Dock.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
