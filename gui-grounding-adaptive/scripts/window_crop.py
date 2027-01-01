#!/usr/bin/env python3
"""window_crop.py <window_id> <out_png>
Screenshot the FULL screen with scrot, then crop exactly to the window's
geometry from xwininfo (X, Y clamped to >=0, W, H). Prints offset + crop size.
The grounding model must receive THIS crop (not the full screen) so that
normalized 0..1000 coords map to the window, not to the whole desktop.
Usage: python3 window_crop.py 0x04000003 /tmp/crop.png
"""
import subprocess, sys
from PIL import Image

def main():
    wid, out = sys.argv[1], sys.argv[2]
    out_full = "/tmp/full_screen_tmp.png"
    subprocess.run(["scrot", "-d", "20", "-o", out_full], check=True)
    txt = subprocess.run(["xwininfo", "-id", wid], capture_output=True, text=True, check=True).stdout
    def field(name):
        for line in txt.splitlines():
            if line.strip().startswith(name):
                return int(line.split(":")[1].strip())
        raise SystemExit(f"field {name} not found in xwininfo")
    x, y, w, h = field("Absolute upper-left X"), field("Absolute upper-left Y"), field("Width"), field("Height")
    y = max(y, 0)  # titlebar may be above screen edge (Y=-10)
    im = Image.open(out_full)
    crop = im.crop((x, y, min(x + w, im.width), min(y + h, im.height)))
    crop.save(out)
    print(f"offset=({x},{y}) crop={crop.size} -> {out}")

if __name__ == "__main__":
    main()
