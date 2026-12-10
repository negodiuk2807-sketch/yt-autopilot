"""Рендер роликов с персонажем: страница engine.html рисуется Chromium, кадры собирает ffmpeg."""
import html, json, os, shutil, subprocess, sys, wave
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
ENGINE = HERE / "engine.html"
BOLD = next((p for p in ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"] if os.path.exists(p)), None)
# short: 1080x1920 (сцена 900x1600), long: 1600x900 -> апскейл в 1920x1080
MODES = {"short": dict(vw=1080, vh=1920, w=900, h=1600, fps=30, scale=None),
         "long": dict(vw=1600, vh=900, w=1600, h=900, fps=20, scale=(1920, 1080))}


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
    return np.convolve(env, k / k.sum(), mode="same").astype(np.float32)


def _worker(args):
    cfg, mode, frames_dir, a, b = args
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        br = p.chromium.launch(args=["--disable-dev-shm-usage", "--no-sandbox"])
        pg = br.new_page(viewport={"width": mode["vw"], "height": mode["vh"]})
        pg.goto(ENGINE.as_uri())
        pg.evaluate("c=>init(c)", cfg)
        for k in range(a, b):
            pg.evaluate(f"renderAt({k / mode['fps']})")
            pg.screenshot(path=str(Path(frames_dir) / f"f{k:06d}.jpg"), type="jpeg", quality=90)
        br.close()
    return b - a


def render(kind, script, audio, words, out, env=None):
    mode = MODES[kind]
    fps = mode["fps"]
    beats = script["beats"]
    beats[-1]["end"] += 0.6
    total = beats[-1]["end"]
    if env is None:
        env = load_envelope(audio, fps)
    cfg = dict(seed=sum(map(ord, script['title'])) % 2, kind=kind, w=mode["w"], h=mode["h"], fps=fps, total=total, env=[round(float(v), 3) for v in env],
               words=[dict(t0=w["t0"], t1=w["t1"], text=html.escape(w["text"])) for w in words],
               beats=[{k: b.get(k) for k in ("start", "end", "place", "emo", "prop", "fx", "act", "npc", "chap")} for b in beats])
    for c in cfg["beats"]:
        c["chap"] = html.escape(c["chap"]) if c.get("chap") else None
    n = int(total * fps)
    frames = Path(out).parent / f"frames_{kind}"
    shutil.rmtree(frames, ignore_errors=True)
    frames.mkdir(parents=True)
    nproc = max(1, min(4, os.cpu_count() or 2))
    step = -(-n // nproc)
    cfg_path = Path(out).parent / f"cfg_{kind}.json"
    cfg_path.write_text(json.dumps(dict(cfg=cfg, mode=mode)), encoding="utf-8")
    ranges = [(i * step, min(n, (i + 1) * step)) for i in range(nproc) if i * step < n]
    print(f"Рендер {n} кадров в {len(ranges)} процессах...", flush=True)
    procs = [subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker", str(cfg_path), str(frames), str(a), str(b)])
             for a, b in ranges]
    for pr in procs:
        if pr.wait() != 0:
            raise RuntimeError("рендер кадров завершился с ошибкой")
    if len(list(frames.glob("f*.jpg"))) < n:
        raise RuntimeError("не все кадры отрисованы")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(frames / "f%06d.jpg"), "-i", str(audio),
           "-af", "apad=pad_dur=3", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p"]
    if mode["scale"]:
        cmd += ["-vf", f"scale={mode['scale'][0]}:{mode['scale'][1]}:flags=lanczos"]
    cmd += ["-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    return frames, fps


def make_thumbnail(script, frames, fps, path):
    src = Path(frames) / f"f{int(2.0 * fps):06d}.jpg"
    im = Image.open(src).convert("RGB").resize((1280, 720))
    d = ImageDraw.Draw(im, "RGBA")
    d.rectangle([0, 0, 1280, 720], fill=(0, 0, 0, 70))
    text, size = script["title"].upper(), 96
    from textwrap import wrap as tw
    while size > 44:
        f = ImageFont.truetype(BOLD, size)
        lines = [""]
        for w in text.split():
            t = (lines[-1] + " " + w).strip()
            if f.getlength(t) <= 560 or not lines[-1]:
                lines[-1] = t
            else:
                lines.append(w)
        if len(lines) * size * 1.15 <= 600:
            break
        size -= 6
    y = 360 - len(lines) * size * 1.15 / 2
    for k, ln in enumerate(lines):
        d.text((40, y), ln, font=f, fill=(255, 225, 58) if k == 0 else (255, 255, 255), stroke_width=max(4, size // 12), stroke_fill=(13, 10, 18))
        y += size * 1.15
    im.save(path, "JPEG", quality=90)


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--worker":
    data = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    _worker((data["cfg"], data["mode"], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])))
