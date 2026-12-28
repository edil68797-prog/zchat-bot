#!/usr/bin/env python3
"""Генератор баннеров Z CHAT: зимний фон + твой красный логотип Z справа.
Запуск: python make_banners.py  -> пересоздаст images/*.jpg"""
import math, random
from PIL import Image, ImageDraw, ImageFont, ImageFilter

SRC = "images/logo_original.png"
OUT = "images"
W, H = 1280, 640
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf"
BOLD2 = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

def font(path, size):
    try: return ImageFont.truetype(path, size)
    except Exception: return ImageFont.truetype(BOLD2, size)

def make_logo_circle(size=520):
    """Круглый аватар из исходного фото Z (без надписи CHAT внизу)."""
    im = Image.open(SRC).convert("RGB")
    # Кроп только самой Z (верхняя часть фото)
    crop = im.crop((105, 70, 535, 545)).resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    d.ellipse((4, 4, size-4, size-4), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(crop, (0, 0), mask)
    return out

def lerp(a, b, t): return tuple(int(a[i] + (b[i]-a[i])*t) for i in range(3))

def background(seed=7):
    random.seed(seed)
    img = Image.new("RGB", (W, H), (6, 8, 26))
    px = img.load()
    top, mid, bot = (7, 10, 38), (16, 22, 64), (58, 14, 32)
    for y in range(H):
        t = y / H
        c = lerp(top, mid, t*1.6) if t < .62 else lerp(mid, bot, (t-.62)/.38)
        for x in range(W):
            # красное свечение снизу-справа, синее слева
            r = c[0] + int(46 * max(0, (x/W-.45)) * (y/H)**2 * 2)
            b = c[2] + int(30 * max(0, (.6-x/W)) )
            px[x, y] = (min(255, r), c[1], min(255, b))
    # аврора
    aur = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    da = ImageDraw.Draw(aur)
    for i in range(5):
        pts = [(x, 90 + i*34 + int(46*math.sin(x/210 + i))) for x in range(0, W, 20)]
        da.line(pts, fill=(40, 180, 255, 26), width=26)
        da.line(pts, fill=(255, 60, 90, 14), width=10)
    img = Image.alpha_composite(img.convert("RGBA"), aur.filter(ImageFilter.GaussianBlur(8)))
    d = ImageDraw.Draw(img)
    # звёзды и снег
    for _ in range(260):
        x, y = random.randint(0, W), random.randint(0, int(H*.72))
        r = random.choice([1, 1, 2, 2, 3])
        d.ellipse((x-r, y-r, x+r, y+r), fill=(255, 255, 255, random.randint(90, 230)))
    # ёлки
    def tree(x, base, h, col):
        for k in range(4):
            tw = h*.34*(1-k*.17); ty = base - h*.28*k - h*.12
            d.polygon([(x-tw, ty), (x+tw, ty), (x, ty-h*.34)], fill=col)
        d.rectangle((x-6, base-4, x+6, base+h*.05), fill=(30, 18, 12, 255))
    tree(60, 560, 300, (10, 38, 52, 255)); tree(150, 580, 210, (16, 54, 66, 255))
    tree(330, 575, 230, (10, 38, 52, 255)); tree(700, 585, 190, (14, 48, 60, 255))
    tree(1215, 560, 280, (10, 38, 52, 255))
    # снег внизу
    d.ellipse((-200, 520, 700, 760), fill=(214, 228, 245, 255))
    d.ellipse((450, 545, 1450, 780), fill=(232, 240, 252, 255))
    d.ellipse((-100, 575, 900, 800), fill=(246, 249, 255, 255))
    for _ in range(180):
        x, y = random.randint(0, W), random.randint(480, H)
        r = random.choice([1, 2, 3]); d.ellipse((x-r, y-r, x+r, y+r), fill=(255, 255, 255, 255))
    # снежинка-звезда сверху по центру-леву
    cx, cy, rr = 300, 58, 26
    for ang in range(0, 180, 30):
        a = math.radians(ang)
        d.line((cx-rr*math.cos(a), cy-rr*math.sin(a), cx+rr*math.cos(a), cy+rr*math.sin(a)), fill=(255, 255, 255, 255), width=4)
    return img

def outlined_text(d, xy, text, fnt, fill=(255, 255, 255), outline=(150, 10, 40), w=5, anchor="la"):
    x, y = xy
    try: bbox = d.textbbox((0, 0), text, font=fnt)
    except Exception: bbox = (0, 0, 300, 60)
    tw, th = bbox[2]-bbox[0], bbox[3]-bbox[1]
    if anchor == "ma": x -= tw//2
    if anchor == "ra": x -= tw
    for dx in (-w, 0, w):
        for dy in (-w, 0, w):
            if dx or dy: d.text((x+dx, y+dy), text, font=fnt, fill=outline+(255,))
    d.text((x, y), text, font=fnt, fill=fill+(255,) if len(fill) == 3 else fill)
    return tw, th

def pill(d, cx, y, text, fnt, accent=(220, 20, 60), max_w=660):
    # авто-уменьшение шрифта, чтобы плашка не уезжала за края / под логотип
    size = fnt.size
    while size > 16:
        bbox = d.textbbox((0, 0), text, font=fnt)
        if bbox[2]-bbox[0] <= max_w: break
        size -= 2; fnt = font(BOLD2, size)
    bbox = d.textbbox((0, 0), text, font=fnt); tw = bbox[2]-bbox[0]; th = bbox[3]-bbox[1]
    cx = max(cx, tw//2 + 34); cx = min(cx, 720)
    pad_x, pad_y = 30, 16
    box = (cx-tw//2-pad_x, y, cx+tw//2+pad_x, y+th+pad_y*2)
    d.rounded_rectangle(box, radius=26, fill=(8, 8, 24, 205), outline=accent+(255,), width=4)
    d.rounded_rectangle((box[0]+10, box[1]+5, box[2]-10, box[1]+11), radius=3, fill=(255, 255, 255, 70))
    d.text((cx-tw//2, y+pad_y), text, font=fnt, fill=(255, 255, 255, 255))
    return box[3]

LOGO = None
def banner(filename, title, subtitle, brand="Z  CHAT", title_size=92, seed=7):
    global LOGO
    if LOGO is None: LOGO = make_logo_circle()
    img = background(seed)
    d = ImageDraw.Draw(img)
    # круглое свечение + неон-кольцо за логотипом (справа, где был кот)
    cx, cy, r = 985, 315, 255
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0)); gd = ImageDraw.Draw(glow)
    gd.ellipse((cx-r-34, cy-r-34, cx+r+34, cy+r+34), outline=(255, 40, 60, 150), width=42)
    gd.ellipse((cx-r-8, cy-r-8, cx+r+8, cy+r+8), outline=(70, 200, 255, 170), width=8)
    img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(6)))
    d = ImageDraw.Draw(img)
    tf = font(BOLD, title_size)
    while tf.size > 20:  # заголовок должен помещаться слева от логотипа (~700px)
        b = d.textbbox((0, 0), title, font=tf)
        if b[2]-b[0] <= 690: break
        tf = font(BOLD, tf.size - 4)
    outlined_text(d, (58, 168), title, tf, w=6)
    # подчёркивание-блик
    y2 = pill(d, 355, 292, subtitle, font(BOLD2, 31))
    outlined_text(d, (355, y2+22), brand, font(BOLD2, 34), fill=(255, 210, 90), outline=(120, 0, 20), w=3, anchor="ma")
    # логотип
    lg = LOGO.resize((r*2, r*2), Image.LANCZOS)
    img.paste(lg, (cx-r, cy-r), lg)
    img.convert("RGB").save(f"{OUT}/{filename}", quality=92)
    print("OK", f"{OUT}/{filename}")

if __name__ == "__main__":
    banner("catalog.jpg", "КАТАЛОГ", "ВЫБЕРИ ТОВАР ИЛИ УСЛУГУ", seed=11)
    banner("device.jpg", "ВЫБОР УСТРОЙСТВА", "ВЫБЕРИ ANDROID ИЛИ iOS", title_size=64, seed=23)
    banner("android.jpg", "ANDROID", "ZOLO ОТ 170 ₽  •  JARVIS ОТ 140 ₽", seed=31)
    banner("ios.jpg", "iOS", "УСТАНОВКА С ПК ИЛИ ПО СЕРТИФИКАТУ", seed=47)
    make_logo_circle(512).save(f"{OUT}/logo_z.png")
    print("OK logo_z.png")
