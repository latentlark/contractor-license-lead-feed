"""LatentLark-style logo for US Contractor License Lead Feed: deep-teal tile, white license card with a hard-hat
badge and text lines, gold 'new' bell badge = new-licensee alerts."""
from PIL import Image, ImageDraw, ImageFont
S = 4; W = 512 * S
TEAL, DEEP, GOLD, WHITE, LINE, SLATE = (0, 128, 128), (6, 78, 84), (242, 178, 32), (255, 255, 255), (198, 226, 226), (33, 42, 45)
im = Image.new('RGBA', (W, W), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
d.rounded_rectangle([16*S, 16*S, 496*S, 496*S], radius=96*S, fill=DEEP)
d.rounded_rectangle([62*S, 130*S, 450*S, 400*S], radius=30*S, fill=WHITE)
# photo / badge area: hard hat
cx, cy = 150*S, 262*S
d.ellipse([cx-62*S, cy-62*S, cx+62*S, cy+62*S], fill=LINE)
d.pieslice([cx-46*S, cy-40*S, cx+46*S, cy+52*S], 180, 360, fill=GOLD)
d.rounded_rectangle([cx-58*S, cy+2*S, cx+58*S, cy+18*S], radius=8*S, fill=GOLD)
d.rectangle([cx-6*S, cy-40*S, cx+6*S, cy-2*S], fill=(214, 150, 20))
# text lines
for i, (w, col, h) in enumerate([(200, SLATE, 22), (160, TEAL, 16), (180, LINE, 16), (120, LINE, 16)]):
    y = 196*S + i * 40*S
    d.rounded_rectangle([236*S, y, (236 + w)*S, y + h*S], radius=8*S, fill=col)
# check mark row = verified license
d.line([(240*S, 352*S), (256*S, 368*S), (286*S, 336*S)], fill=TEAL, width=12*S, joint='curve')
d.rounded_rectangle([300*S, 346*S, 410*S, 362*S], radius=8*S, fill=LINE)
# gold "new" badge
bx, by, r = 404*S, 124*S, 62*S
d.ellipse([bx-r-10*S, by-r-10*S, bx+r+10*S, by+r+10*S], fill=DEEP)
d.ellipse([bx-r, by-r, bx+r, by+r], fill=GOLD)
f = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 40*S)
d.text((bx, by), 'NEW', font=f, fill=DEEP, anchor='mm')
im.resize((512, 512), Image.LANCZOS).save('assets/logo-contractor-license-lead-feed.png')
im.resize((512, 512), Image.LANCZOS).convert('RGB').save('assets/logo-contractor-license-lead-feed.jpg', quality=95)
print('ok')
