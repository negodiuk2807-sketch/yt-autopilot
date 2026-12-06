"""Генератор визуала кодом: Shorts 1080x1920 и Long 1920x1080.

Кадры рисуются Pillow+numpy в нескольких процессах и по трубе уходят в ffmpeg.
Long рендерится в 1280x720 и апскейлится до 1920x1080 (в 2 раза быстрее).
"""
import bisect
import math
import os
import random
import subprocess
import wave
from multiprocessing import Pool

import numpy as np
from PIL import Image, ImageDraw, ImageFont

WHITE = (255, 255, 255)
YELLOW = (255, 225, 60)
PALETTES = [  # (тёмный, средний, акцент)
    ((12, 10, 55), (110, 40, 170), (255, 95, 150)),
    ((5, 28, 58), (0, 115, 160), (90, 230, 205)),
    ((28, 8, 38), (165, 40, 80), (255, 175, 65)),
    ((8, 18, 34), (40, 70, 160), (125, 185, 255)),
    ((8, 32, 28), (20, 115, 90), (195, 255, 125)),
]
L = 1024
S = {}  # общее состояние рендера (наследуется воркерами при fork)


# ---------- утилиты ----------
def _first(paths):
    return next((p for p in paths if os.path.exists(p)), None)


BOLD = _first(["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
               "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"])
_FONTS = {}


def font(size):
    key = int(round(size))
    if key not in _FONTS:
        _FONTS[key] = ImageFont.truetype(BOLD, key) if BOLD else ImageFont.load_default()
    return _FONTS[key]


def clamp01(x):
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def ease_out(x):
    return 1 - (1 - clamp01(x)) ** 3


def wrap(text, f, maxw):
    lines, cur = [], ""
    for w in text.split():
        trial = (cur + " " + w).strip()
        if cur and f.getlength(trial) > maxw:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def build_palette(c0, c1, c2):
    s = np.linspace(0, 1, L, endpoint=False)
    t = ((1 - np.cos(2 * np.pi * s)) / 2)[:, None].astype(np.float32)
    c0, c1, c2 = (np.array(c, dtype=np.float32) for c in (c0, c1, c2))
    col = c0 * (1 - t) + c1 * t
    k = (t ** 4) * 0.55
    col = col * (1 - k) + c2 * k
    return col.clip(0, 255).astype(np.uint8)


def make_u(W, H):
    y = np.arange(H, dtype=np.float32)[:, None]
    x = np.arange(W, dtype=np.float32)[None, :]
    return ((y + 0.6 * x) / (H + 0.6 * W)).astype(np.float32)


def bg(u, pal, phase, cycles=1.0):
    idx = ((((u * cycles) + phase) % 1.0) * L).astype(np.int32)
    np.minimum(idx, L - 1, out=idx)
    return Image.fromarray(pal[idx])


def make_particles(n, W, H, seed):
    rng = random.Random(seed)
    return [dict(x=rng.uniform(0, W), y=rng.uniform(0, H), r=rng.uniform(5, 30) * W / 1080 + 3,
                 sp=rng.uniform(15, 70) * H / 1920 + 8, ph=rng.uniform(0, 6.28),
                 fr=rng.uniform(0.2, 0.8), a=rng.randint(25, 70)) for _ in range(n)]


def draw_particles(d, parts, t, W, H, acc, e=0.0):
    for p in parts:
        r = p["r"] * (1 + 0.25 * e)
        y = (p["y"] - p["sp"] * t) % (H + 2 * p["r"]) - p["r"]
        x = p["x"] + 40 * math.sin(p["ph"] + t * p["fr"] * 2)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(*acc, p["a"]))


def load_envelope(path, fps):
    with wave.open(str(path), "rb") as w:
        sr, ch = w.getframerate(), w.getnchannels()
        raw = w.readframes(w.getnframes())
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    spf = sr / fps
    n = int(len(x) / spf) + 1
    idx = np.minimum((np.arange(n) * spf).astype(np.int64), len(x) - 1)
    sums = np.add.reduceat(x * x, idx)
    cnt = np.maximum(np.diff(np.append(idx, len(x))), 1)
    env = np.sqrt(sums / cnt)
    env = np.clip(env / (np.percentile(env, 95) + 1e-6), 0, 1)
    k = np.array([0.2, 0.6, 1, 0.6, 0.2])
    env = np.convolve(env, k / k.sum(), mode="same")
    return env.astype(np.float32)


def chunk_words(words, max_words, max_chars, gap=0.45):
    chunks, cur = [], []
    for w in words:
        if cur:
            chars = sum(len(x["text"]) + 1 for x in cur) + len(w["text"])
            if (len(cur) >= max_words or chars > max_chars or w["t0"] - cur[-1]["t1"] > gap
                    or cur[-1]["text"][-1:] in ".!?…"):
                chunks.append(cur)
                cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return [{"t0": c[0]["t0"], "t1": c[-1]["t1"], "words": c} for c in chunks]


def layout(texts, f, maxw):
    space = f.getlength(" ")
    lines, cur = [[]], 0.0
    for k, tx in enumerate(texts):
        wl = f.getlength(tx)
        if lines[-1] and cur + space + wl > maxw:
            lines.append([])
            cur = 0.0
        cur += (space if lines[-1] else 0) + wl
        lines[-1].append((k, tx, wl))
    return lines, space


def fit_size(texts, maxw, start=116, minimum=60):
    size = start
    while size > minimum:
        if len(layout(texts, font(size), maxw)[0]) <= 2:
            return size
        size -= 8
    return minimum


def encode(W, H, fps, n_frames, frame_fn, audio, out, scale=None):
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-i", str(audio),
           "-af", "apad=pad_dur=3",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"]
    if scale:
        cmd += ["-vf", f"scale={scale[0]}:{scale[1]}:flags=bicubic"]
    cmd += ["-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    procs = os.cpu_count() or 2
    print(f"Рендер {n_frames} кадров в {procs} процессов...")
    with Pool(procs) as pool:
        for k, b in enumerate(pool.imap(frame_fn, range(n_frames), chunksize=4)):
            proc.stdin.write(b)
            if k % (fps * 30) == 0:
                print(f"  кадр {k}/{n_frames}", flush=True)
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg завершился с ошибкой")


# ---------- SHORTS ----------
def frame_short(i):
    W, H = 1080, 1920
    fps = S["fps"]
    t = i / fps
    env = S["env"]
    e = float(env[min(i, len(env) - 1)])
    acc = S["acc"]
    img = bg(S["u"], S["pal"], t * 0.035, 1.3)
    d = ImageDraw.Draw(img, "RGBA")
    draw_particles(d, S["parts"], t, W, H, acc, e)

    cx, cy = W // 2, int(H * 0.52)
    for k in range(3):
        ph = (t * 0.45 + k / 3) % 1.0
        r = 230 + ph * 430 + 70 * e
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(*acc, int(120 * (1 - ph))), width=7)
    r0 = 150 + 60 * e
    d.ellipse([cx - r0, cy - r0, cx + r0, cy + r0], fill=(*acc, 38))

    # заголовок
    tf = font(62)
    lines = S["title_lines"]
    bh = 40 + 76 * len(lines)
    d.rounded_rectangle([50, 110, W - 50, 110 + bh], radius=40, fill=(0, 0, 0, 110))
    for k, ln in enumerate(lines):
        d.text((W / 2, 110 + 20 + 38 + 76 * k), ln, font=tf, fill=WHITE, anchor="mm")

    # субтитры
    chunks, starts = S["chunks"], S["starts"]
    j = bisect.bisect_right(starts, t) - 1
    if j >= 0 and t <= chunks[j]["t1"] + 0.4:
        c = chunks[j]
        scale = 1 + 0.22 * max(0.0, 1 - (t - c["t0"]) / 0.14)
        size = c["size"] * scale
        f = font(size)
        lines_, space = layout([w["text"].upper() for w in c["words"]], f, W - 120)
        lh = size * 1.18
        y0 = H * 0.5 - lh * (len(lines_) - 1) / 2
        active = max([k for k, w in enumerate(c["words"]) if w["t0"] <= t], default=0)
        sw = max(4, int(size / 14))
        for li, line in enumerate(lines_):
            total = sum(w[2] for w in line) + space * (len(line) - 1)
            x = W / 2 - total / 2
            for k, tx, wl in line:
                d.text((x, y0 + li * lh), tx, font=f, fill=YELLOW if k == active else WHITE,
                       anchor="lm", stroke_width=sw, stroke_fill=(10, 10, 20))
                x += wl + space

    # эквалайзер
    nb, bw, gap = 26, 22, 14
    x0 = (W - (nb * (bw + gap) - gap)) / 2
    for k in range(nb):
        ei = float(env[max(0, min(i - k * 2, len(env) - 1))])
        h = 16 + 200 * ei * (0.55 + 0.45 * abs(math.sin(t * 3 + k * 0.7)))
        x = x0 + k * (bw + gap)
        d.rounded_rectangle([x, 1760 - h / 2, x + bw, 1760 + h / 2], radius=10, fill=(*acc, 210))

    # прогресс
    d.rectangle([0, H - 14, W, H], fill=(255, 255, 255, 40))
    d.rectangle([0, H - 14, W * min(1.0, t / S["total"]), H], fill=(*acc, 255))
    return img.tobytes()


# ---------- LONG: графики ----------
def chart_bars(d, box, tl, t, e, acc, seed):
    x0, y0, x1, y1 = box
    rng = random.Random(seed * 7 + 1)
    n = 7
    vals = [rng.uniform(0.25, 0.95) for _ in range(n)]
    for g in range(5):
        y = y1 - (y1 - y0) * g / 4
        d.line([x0, y, x1, y], fill=(255, 255, 255, 40), width=1)
    w = (x1 - x0) / n
    for k, v in enumerate(vals):
        pk = ease_out((tl - 0.4 - k * 0.15) / 1.6)
        h = min((y1 - y0) * v * pk * (1 + 0.05 * math.sin(t * 1.6 + k)) + 18 * e * pk, y1 - y0)
        if h < 3:
            continue
        bx = x0 + k * w + w * 0.15
        d.rounded_rectangle([bx, y1 - h, bx + w * 0.7, y1], radius=8, fill=(*acc, 200))


def chart_line(d, box, tl, t, e, acc, seed):
    x0, y0, x1, y1 = box
    rng = random.Random(seed * 11 + 3)
    n, v, pts = 26, 0.25, []
    for _ in range(n):
        v = min(0.95, max(0.08, v + rng.uniform(-0.12, 0.2)))
        pts.append(v)
    for g in range(5):
        y = y1 - (y1 - y0) * g / 4
        d.line([x0, y, x1, y], fill=(255, 255, 255, 40), width=1)
    p = ease_out((tl - 0.4) / 3.0) * (n - 1)
    xs = [x0 + (x1 - x0) * k / (n - 1) for k in range(n)]
    ys = [y1 - (y1 - y0) * (pts[k] + 0.03 * math.sin(t * 1.5 + k)) for k in range(n)]
    last = int(p)
    fr = p - last
    poly = [(xs[k], ys[k]) for k in range(last + 1)]
    if last < n - 1:
        poly.append((xs[last] + (xs[last + 1] - xs[last]) * fr, ys[last] + (ys[last + 1] - ys[last]) * fr))
    if len(poly) >= 2:
        d.polygon(poly + [(poly[-1][0], y1), (poly[0][0], y1)], fill=(*acc, 45))
        d.line(poly, fill=(*acc, 255), width=5, joint="curve")
    ex, ey = poly[-1]
    r = 9 + 4 * math.sin(t * 5) + 6 * e
    d.ellipse([ex - r, ey - r, ex + r, ey + r], fill=(255, 255, 255, 255))


def chart_donut(d, box, tl, t, e, acc, seed):
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    R = min(x1 - x0, y1 - y0) / 2 - 6
    rng = random.Random(seed * 5 + 2)
    vals = [rng.uniform(0.5, 2) for _ in range(4)]
    tot = sum(vals)
    p = ease_out((tl - 0.4) / 2.5)
    start = -90 + t * 6
    for k, v in enumerate(vals):
        sweep = 360 * v / tot
        d.arc([cx - R, cy - R, cx + R, cy + R], start, start + max(sweep * p - 3, 0.1),
              fill=(*acc, 255 - k * 45), width=46)
        start += sweep
    r = R - 80 + 10 * e
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*acc, 40))


def chart_network(d, box, tl, t, e, acc, seed):
    x0, y0, x1, y1 = box
    rng = random.Random(seed * 3 + 9)
    n = 9
    nodes = [(x0 + rng.uniform(.05, .95) * (x1 - x0), y0 + rng.uniform(.05, .95) * (y1 - y0))
             for _ in range(n)]
    p = ease_out((tl - 0.3) / 2.0)
    edges = []
    for a in range(n):
        ds = sorted(range(n), key=lambda b: (nodes[a][0] - nodes[b][0]) ** 2 + (nodes[a][1] - nodes[b][1]) ** 2)
        for b in ds[1:3]:
            if (a, b) not in edges and (b, a) not in edges:
                edges.append((a, b))
    for ei, (a, b) in enumerate(edges):
        (ax, ay), (bx, by) = nodes[a], nodes[b]
        d.line([ax, ay, bx, by], fill=(*acc, int(110 * p)), width=2)
        f = (t * 0.35 + ei * 0.23) % 1
        px, py = ax + (bx - ax) * f, ay + (by - ay) * f
        d.ellipse([px - 4, py - 4, px + 4, py + 4], fill=(255, 255, 255, int(230 * p)))
    for k, (nx, ny) in enumerate(nodes):
        r = (10 + 4 * math.sin(t * 2 + k) + 5 * e) * p
        if r < 1:
            continue
        d.ellipse([nx - r, ny - r, nx + r, ny + r], fill=(*acc, 255))
        d.ellipse([nx - r - 8, ny - r - 8, nx + r + 8, ny + r + 8], outline=(*acc, 90), width=2)


def chart_radar(d, box, tl, t, e, acc, seed):
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    R = min(x1 - x0, y1 - y0) / 2 - 6
    p = ease_out((tl - 0.3) / 1.5)
    for k in range(1, 5):
        r = R * k / 4 * p
        if r > 1:
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255, 60), width=2)
    ang = t * 1.2
    for k in range(14):
        a2 = ang - k * 0.05
        d.line([cx, cy, cx + R * p * math.cos(a2), cy + R * p * math.sin(a2)],
               fill=(*acc, int(255 * (1 - k / 14)) if k else 255), width=4)
    rng = random.Random(seed * 13 + 5)
    for _ in range(7):
        a, rr = rng.uniform(0, 2 * math.pi), rng.uniform(0.25, 0.95)
        diff = (ang - a) % (2 * math.pi)
        al = int(255 * max(0.0, 1 - diff / 2.5) * p)
        px, py = cx + R * rr * math.cos(a), cy + R * rr * math.sin(a)
        d.ellipse([px - 8, py - 8, px + 8, py + 8], fill=(255, 255, 255, al))


CHARTS = [chart_bars, chart_line, chart_donut, chart_network, chart_radar]


def draw_waves(d, t, W, H, acc, e):
    base = H * 0.86
    for k in range(3):
        amp = 14 + 40 * e + k * 6
        pts = [(x, base + amp * math.sin(x / (110 + k * 40) + t * (1.2 + k * 0.5) + k))
               for x in range(0, W + 1, 16)]
        d.line(pts, fill=(*acc, 75 - k * 18), width=3)


def render_section(s, tl, t):
    W, H = 1280, 720
    sec = S["secs"][s]
    pal, acc = S["pals"][s % len(S["pals"])]
    env = S["env"]
    e = float(env[min(int(t * S["fps"]), len(env) - 1)])
    img = bg(S["u"], pal, t * 0.02 + s * 0.13, 1.1)
    d = ImageDraw.Draw(img, "RGBA")
    draw_particles(d, S["parts"], t, W, H, acc, e)
    draw_waves(d, t, W, H, acc, e)

    d.text((64, 30), f"{s + 1:02d} / {len(S['secs']):02d}", font=font(22), fill=(*acc, 235))
    tf = font(44)
    y = 66
    for ln in wrap(sec["title"], tf, 1120)[:2]:
        d.text((64, y), ln, font=tf, fill=WHITE)
        y += 54
    d.rectangle([64, y + 4, 64 + int(260 * ease_out(tl / 0.9)), y + 9], fill=(*acc, 255))

    bf = font(30)
    by = y + 40
    n = max(len(sec["bullets"]), 1)
    gap = max(sec["end"] - sec["start"] - 3.0, 3.0) / n
    for k, b in enumerate(sec["bullets"][:4]):
        a = ease_out((tl - (0.9 + k * gap)) / 0.6)
        lines = wrap(b, bf, 560)[:2]
        if a > 0:
            ox, al = (1 - a) * 50, int(255 * a)
            d.ellipse([64 + ox, by + 10, 78 + ox, by + 24], fill=(*acc, al))
            for j, ln in enumerate(lines):
                d.text((92 + ox, by + j * 38), ln, font=bf, fill=(255, 255, 255, al))
        by += 38 * len(lines) + 26

    px0, py0, px1, py1 = 700, 170, 1230, 560
    d.rounded_rectangle([px0, py0, px1, py1], radius=24, fill=(0, 0, 0, 80), outline=(*acc, 90), width=2)
    CHARTS[s % len(CHARTS)](d, (px0 + 30, py0 + 30, px1 - 30, py1 - 30), tl, t, e, acc, s)
    return img


def frame_long(i):
    W, H = 1280, 720
    t = i / S["fps"]
    secs = S["secs"]
    s = max(0, min(bisect.bisect_right(S["sec_starts"], t) - 1, len(secs) - 1))
    tl = t - secs[s]["start"]
    img = render_section(s, tl, t)
    TR = 0.6
    if s > 0 and tl < TR:
        prev = secs[s - 1]
        pimg = render_section(s - 1, (prev["end"] - prev["start"]) + tl, t)
        img = Image.blend(pimg, img, ease_out(tl / TR))
    d = ImageDraw.Draw(img, "RGBA")

    chunks, starts = S["chunks"], S["starts"]
    j = bisect.bisect_right(starts, t) - 1
    if j >= 0 and t <= chunks[j]["t1"] + 0.5:
        f = font(30)
        lines = wrap(" ".join(w["text"] for w in chunks[j]["words"]), f, 1120)[:2]
        bh = 22 + 38 * len(lines)
        y1 = 700
        d.rounded_rectangle([60, y1 - bh, 1220, y1], radius=18, fill=(0, 0, 0, 150))
        for li, ln in enumerate(lines):
            d.text((640, y1 - bh + 30 + li * 38), ln, font=f, fill=WHITE, anchor="mm")

    d.rectangle([0, 710, W, H], fill=(255, 255, 255, 40))
    d.rectangle([0, 710, W * min(1.0, t / S["total"]), H], fill=(*S["pals"][s % len(S["pals"])][1], 255))
    return img.tobytes()


# ---------- публичные функции ----------
def render(kind, script, audio, words, sections, out):
    rng = random.Random(script["title"])
    S.clear()
    total = sections[-1]["end"]
    S["total"] = total
    if kind == "short":
        W, H, fps = 1080, 1920, 30
        c0, c1, c2 = rng.choice(PALETTES)
        S.update(fps=fps, pal=build_palette(c0, c1, c2), acc=c2, u=make_u(W, H),
                 parts=make_particles(40, W, H, rng.random()),
                 title_lines=wrap(script["title"], font(62), W - 160)[:3])
        S["chunks"] = chunk_words(words, 3, 24)
        for c in S["chunks"]:
            c["size"] = fit_size([w["text"].upper() for w in c["words"]], W - 220)
        fn, scale = frame_short, None
    else:
        W, H, fps = 1280, 720, 24
        pals = PALETTES[:]
        rng.shuffle(pals)
        S.update(fps=fps, pals=[(build_palette(*p), p[2]) for p in pals], u=make_u(W, H),
                 parts=make_particles(34, W, H, rng.random()))
        S["chunks"] = chunk_words(words, 10, 70)
        S["secs"] = [{"title": sec["title"], "bullets": sec["bullets"],
                      "start": tm["start"], "end": tm["end"]}
                     for sec, tm in zip(script["sections"], sections)]
        S["sec_starts"] = [s["start"] for s in S["secs"]]
        fn, scale = frame_long, (1920, 1080)
    S["starts"] = [c["t0"] for c in S["chunks"]]
    S["env"] = load_envelope(audio, fps)
    n_frames = int((total + 0.8) * fps)
    encode(W, H, fps, n_frames, fn, audio, out, scale)


def make_thumbnail(script, path):
    W, H = 1280, 720
    rng = random.Random(script["title"])
    c0, c1, c2 = rng.choice(PALETTES)
    img = bg(make_u(W, H), build_palette(c0, c1, c2), 0.2, 1.0)
    d = ImageDraw.Draw(img, "RGBA")
    draw_particles(d, make_particles(30, W, H, 1), 3.0, W, H, c2, 0.3)
    text = script["title"].upper()
    size = 112
    while size > 48:
        lines = wrap(text, font(size), 1120)
        if len(lines) * size * 1.2 <= 600:
            break
        size -= 8
    f = font(size)
    y = H / 2 - (len(lines) - 1) * size * 1.2 / 2
    for ln in lines:
        d.text((W / 2, y), ln, font=f, fill=YELLOW if ln is lines[0] else WHITE, anchor="mm",
               stroke_width=max(4, size // 14), stroke_fill=(10, 10, 20))
        y += size * 1.2
    d.rectangle([0, H - 18, W, H], fill=(*c2, 255))
    img.convert("RGB").save(path, "JPEG", quality=90)
