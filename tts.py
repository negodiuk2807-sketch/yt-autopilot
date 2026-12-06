"""Озвучка edge-tts + пословные тайминги для субтитров."""
import asyncio
import os
import subprocess
from pathlib import Path

import edge_tts

VOICES = {"short": "ru-RU-DmitryNeural", "long": "ru-RU-SvetlanaNeural"}
RATES = {"short": "+8%", "long": "+0%"}
GAP = {"short": 0.0, "long": 0.5}  # пауза между разделами, сек


async def _synth(text, voice, rate, path):
    last = None
    for attempt in range(5):
        try:
            try:
                comm = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary")
            except TypeError:  # старые версии edge-tts
                comm = edge_tts.Communicate(text, voice, rate=rate)
            words = []
            with open(path, "wb") as f:
                async for ch in comm.stream():
                    if ch["type"] == "audio":
                        f.write(ch["data"])
                    elif ch["type"] == "WordBoundary":
                        a = ch["offset"] / 1e7
                        words.append((a, a + ch["duration"] / 1e7, ch["text"]))
            if os.path.getsize(path) > 1000:
                return words
        except Exception as e:  # noqa: BLE001
            last = e
            print("  tts retry:", e)
        await asyncio.sleep(3 * (attempt + 1))
    raise RuntimeError(f"edge-tts не сработал: {last}")


def _run(cmd):
    subprocess.run(cmd, check=True)


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)],
                       capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def _fallback_words(text, dur):
    toks = text.split()
    total = sum(len(t) + 1 for t in toks) or 1
    t, out = 0.0, []
    for tok in toks:
        d = dur * (len(tok) + 1) / total
        out.append((t, t + d * 0.9, tok))
        t += d
    return out


def synthesize(script, kind, out_dir):
    out_dir = Path(out_dir)
    voice = os.environ.get("TTS_VOICE") or VOICES[kind]
    rate = RATES[kind]
    words, sections, wavs = [], [], []
    cursor = 0.0
    n = len(script["sections"])
    for i, sec in enumerate(script["sections"]):
        mp3, wav = out_dir / f"seg{i}.mp3", out_dir / f"seg{i}.wav"
        w = asyncio.run(_synth(sec["text"], voice, rate, mp3))
        pad = GAP[kind] if i < n - 1 else 0.0
        _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3), "-ar", "24000", "-ac", "1",
              "-af", f"apad=pad_dur={pad}" if pad else "anull", str(wav)])
        dur = probe(wav)
        if not w:
            w = _fallback_words(sec["text"], dur - pad)
        for a, b, tx in w:
            words.append({"t0": cursor + a, "t1": cursor + b, "text": tx})
        sections.append({"start": cursor, "end": cursor + dur})
        cursor += dur
        wavs.append(wav)
        print(f"  озвучен раздел {i + 1}/{n}: {dur:.1f} с")
    lst = out_dir / "list.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in wavs))
    audio = out_dir / "audio.wav"
    _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
          "-i", str(lst), "-c", "copy", str(audio)])
    return audio, words, sections
