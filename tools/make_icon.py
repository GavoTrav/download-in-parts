"""Generate icon.ico (requires Pillow: pip install pillow)."""
import os
from PIL import Image, ImageDraw

S = 256
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((8, 8, S - 8, S - 8), radius=52, fill=(37, 99, 235, 255))

white = (255, 255, 255, 255)
d.rectangle((108, 40, 148, 120), fill=white)
d.polygon([(68, 112), (188, 112), (128, 172)], fill=white)

seg_w, gap, y0, y1 = 44, 10, 190, 214
x = (S - (4 * seg_w + 3 * gap)) // 2
for i in range(4):
    color = white if i < 3 else (147, 197, 253, 255)
    d.rounded_rectangle((x, y0, x + seg_w, y1), radius=6, fill=color)
    x += seg_w + gap

out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "icon.ico")
img.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("wrote", out)
