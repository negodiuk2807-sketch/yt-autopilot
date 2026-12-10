"""python main.py short|long [--now] [--dry-run]"""
import argparse, datetime as dt, json, shutil
from pathlib import Path
from zoneinfo import ZoneInfo

import script_gen, tts, upload, visuals

try:
    TZ = ZoneInfo("Europe/Kyiv")
except Exception:  # noqa: BLE001
    TZ = ZoneInfo("Europe/Kiev")
OUT = Path("out")
HISTORY = Path("data/history.json")
PUBLISH_HOUR = {"short": 18, "long": 14}


def load_history():
    try:
        return json.loads(HISTORY.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []


def save_history(h):
    HISTORY.parent.mkdir(exist_ok=True)
    HISTORY.write_text(json.dumps(h, ensure_ascii=False, indent=1), encoding="utf-8")


def publish_time(kind):
    now = dt.datetime.now(TZ)
    t = now.replace(hour=PUBLISH_HOUR[kind], minute=0, second=0, microsecond=0)
    return t if t > now + dt.timedelta(minutes=15) else None


def mmss(sec):
    m, s = divmod(int(sec), 60)
    return f"{m}:{s:02d}"


def hashtags(tags, n=3):
    return " ".join("#" + t.replace(" ", "").replace("-", "") for t in tags[:n])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["short", "long"])
    ap.add_argument("--now", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir()
    hist = load_history()
    print("== 1/4 Сценарий")
    script = script_gen.generate(a.kind, [h["title"] for h in hist])
    print("Тема:", script["title"])
    print("== 2/4 Озвучка")
    audio, words = tts.synthesize(script, a.kind, OUT)
    print(f"Длительность: {script['beats'][-1]['end']:.1f} с")
    print("== 3/4 Видео")
    video = OUT / f"{a.kind}.mp4"
    frames, fps = visuals.render(a.kind, script, audio, words, video)
    thumb = None
    if a.kind == "long":
        thumb = OUT / "thumb.jpg"
        visuals.make_thumbnail(script, frames, fps, thumb)
    title, tags = script["title"], script["tags"]
    if a.kind == "short":
        if len(title) + 8 <= 100:
            title += " #shorts"
        desc = f"{script['description']}\n\n#shorts {hashtags(tags)}"
    else:
        ch = [(b["start"], b["chap"]) for b in script["beats"] if b.get("chap")]
        chapters = "\n".join(f"{mmss(0 if k == 0 else s)} {t}" for k, (s, t) in enumerate(ch))
        desc = f"{script['description']}\n\nТаймкоды:\n{chapters}\n\n{hashtags(tags)}"
    (OUT / "description.txt").write_text(f"{title}\n\n{desc}", encoding="utf-8")
    shutil.rmtree(frames, ignore_errors=True)
    if a.dry_run:
        print("Dry-run: загрузка пропущена")
        return
    print("== 4/4 Загрузка на YouTube")
    when = None if a.now else publish_time(a.kind)
    vid = upload.upload_video(video, title, desc, tags, when, thumb)
    hist.append({"id": vid, "title": script["title"], "kind": a.kind, "date": dt.datetime.now(TZ).isoformat(timespec="minutes")})
    save_history(hist)


if __name__ == "__main__":
    main()
