"""Build ``Finance Bull.app``: a Mac app that opens the Finance Bull desk.

    python -m trading_app.mac_bundle              # -> ~/Applications/Finance Bull.app

The bundle is a thin launcher: its executable runs ``trading_app.desktop``
with this project's virtual environment and folder, so it always runs the
code you have checked out. Rebuild it if you move the project folder.
Nothing is installed outside the app bundle itself.
"""
from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
BRAND = PROJECT / "src/trading_app/web/static/brand"
NAME = "Finance Bull"


def app_icon(dest_png: Path) -> Path:
    """A square 1024 px icon: the Finance Bull badge centred on the logo's ivory."""
    from PIL import Image

    logo = Image.open(BRAND / "logo-full.webp").convert("RGBA")
    canvas = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    plate = Image.new("RGBA", (904, 904), (239, 233, 223, 255))
    mask = Image.new("L", (904, 904), 0)
    from PIL import ImageDraw

    ImageDraw.Draw(mask).rounded_rectangle((0, 0, 903, 903), radius=200, fill=255)
    canvas.paste(plate, (60, 60), mask)
    scale = 840 / logo.width
    logo = logo.resize((840, int(logo.height * scale)), Image.LANCZOS)
    canvas.alpha_composite(logo, ((1024 - logo.width) // 2, (1024 - logo.height) // 2))
    canvas.save(dest_png)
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
