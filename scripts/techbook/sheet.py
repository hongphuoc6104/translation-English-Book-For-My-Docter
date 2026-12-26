import sys
import pymupdf
from PIL import Image
d = pymupdf.open(sys.argv[1])
ps = [int(x) - 1 for x in sys.argv[2].split(",")]
ims = []
for p in ps:
    x = d[p].get_pixmap(dpi=int(sys.argv[4]) if len(sys.argv) > 4 else 75)
    ims.append(Image.frombytes("RGB", (x.width, x.height), x.samples))
w, h = max(i.width for i in ims), max(i.height for i in ims)
c = min(4, len(ims))
m = Image.new("RGB", (w * c, h * -(-len(ims) // c)), "gray")
for i, im in enumerate(ims):
    m.paste(im, (i % c * w, i // c * h))
m.save(sys.argv[3])
