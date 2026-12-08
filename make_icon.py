r"""(Needs Pillow: python -m pip install pillow.) Makes the app icon from a logo image: assets/icon.png (window) and assets/16noni.ico (exe).
Usage: python make_icon.py path\to\logo.png   (then rebuild the app with crea_exe.bat)
Transparent margins are trimmed; a non-square logo is centred on a transparent square."""
import os
import sys

from PIL import Image

here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "logo.png")
im = Image.open(src).convert("RGBA")
im = im.crop(im.getbbox() or (0, 0, im.width, im.height))
os.makedirs(here, exist_ok=True)
if os.path.abspath(src) != os.path.abspath(os.path.join(here, "logo.png")):
    im.save(os.path.join(here, "logo.png"))
s = max(im.size)
sq = Image.new("RGBA", (s, s), (0, 0, 0, 0))
sq.paste(im, ((s - im.width) // 2, (s - im.height) // 2), im)
sq.resize((256, 256), Image.LANCZOS).save(os.path.join(here, "icon.png"))
sq.save(os.path.join(here, "16noni.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("Icon written to", here)
