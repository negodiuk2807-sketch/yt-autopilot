"""Сценарии «факты + герой как пример + смешной финал» через бесплатные модели OpenRouter."""
import json, os, random, re, time
from functools import lru_cache
import requests

API = "https://openrouter.ai/api/v1"
NICHE = os.environ.get("CHANNEL_NICHE") or (
    "смешные абсурдные «что если» истории: что если все животные станут людьми, что если коты захватят мир, "
    "что если ты проснёшься в мультфильме. Весело, неожиданно, не скучно")
SEEDS = [
    "что если все животные вдруг станут людьми", "что если коты захватят мир", "что если собаки смогут говорить",
    "что если ты станешь бессмертным", "что если проснуться в видеоигре", "что если все люди станут котами",
    "что если Солнце забудет включиться", "что если рыбы начнут ходить на работу", "что если ты проспишь сто лет",
    "что если у тебя вырастут крылья как у голубя", "что если интернет исчезнет на неделю", "что если динозавры вернутся",
    "что если пингвины откроют ресторан", "что если вся еда станет живой", "что если ты уменьшишься до размера муравья",
    "что если время пойдёт назад", "что если все люди заговорят на языке птиц", "что если море станет из лимонада",
    "что если твой будильник оживёт", "что если Луна упадёт в твой огород"]
PREFERRED = ["llama-3.3-70b", "qwen3", "qwen-2.5-72b", "deepseek", "gpt-oss", "gemma-3-27b", "mistral", "llama"]
BAD = ("coder", "-vl", "vision", "embed", "guard", "safety", "audio", "image")

PLACES = ["street_dusk", "street_day", "night", "camp", "park", "sea", "space", "room"]
EMOS = ["normal", "shock", "happy", "sad", "angry", "think", "scared", "sleep"]
PROPS = ["none", "clock", "bulb", "rocket", "cake", "coffee", "coins", "phone", "book", "magnifier"]
FXS = ["none", "excl", "quest", "sweat", "sparkle", "zzz", "anger", "boom", "heart"]
ACTS = ["stand", "walk", "run"]
NPCS = ["none", "friend", "zombie"]
ENUMS = f"""place: {', '.join(PLACES)}
emo: {', '.join(EMOS)}
prop (иконка-пояснение): {', '.join(PROPS)}
fx (значок над головой): {', '.join(FXS)}
act: {', '.join(ACTS)}
npc (второй персонаж): {', '.join(NPCS)}"""


def _headers():
    return {"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}", "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com", "X-Title": "auto-youtube-pipeline"}


@lru_cache(maxsize=1)
def models():
    env = os.environ.get("OPENROUTER_MODEL", "").strip()
    if env:
        return [m.strip() for m in env.split(",") if m.strip()]
    try:
        r = requests.get(f"{API}/models", headers=_headers(), timeout=30)
        r.raise_for_status()
        free = [m for m in r.json()["data"] if m["id"].endswith(":free") and not any(b in m["id"].lower() for b in BAD)]

        def score(m):
            mid = m["id"].lower()
            return (next((i for i, k in enumerate(PREFERRED) if k in mid), len(PREFERRED)), -(m.get("context_length") or 0))

        free.sort(key=score)
        ids = [m["id"] for m in free][:8] + ["openrouter/free"]
        print("Модели:", ids)
        return ids
    except Exception as e:  # noqa: BLE001
        print("Список моделей недоступен:", e)
        return ["meta-llama/llama-3.3-70b-instruct:free", "qwen/qwen3-235b-a22b:free",
                "deepseek/deepseek-chat-v3-0324:free", "openrouter/free"]


def _clean(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    text = re.sub(r"[*_#`>~\[\]{}]", "", text)
    text = re.sub(r"[\U00010000-\U0010ffff]", "", text).replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _parse_json(txt):
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S).strip()
    a, b = txt.find("{"), txt.rfind("}")
    return json.loads(txt[a:b + 1])


def ask(messages, parse, validate, max_tokens=3000, temperature=0.9):
    last = None
    for model in models():
        for _ in range(2):
            try:
                time.sleep(3)
                r = requests.post(f"{API}/chat/completions", headers=_headers(), timeout=240,
                                  json={"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature})
                if r.status_code == 429:
                    time.sleep(20)
                    continue
                r.raise_for_status()
                val = parse(r.json()["choices"][0]["message"]["content"] or "")
                if validate(val):
                    return val
                last = f"{model}: ответ не прошёл проверку"
            except Exception as e:  # noqa: BLE001
                last = f"{model}: {e}"
            print("  retry:", last)
    raise RuntimeError(f"Все модели не справились: {last}")


def _pick(v, allowed, default):
    v = str(v or "").strip().lower()
    return v if v in allowed else default


def _beat(raw, sec=0, first=False, last=False):
    text = _clean(str(raw.get("text", "")))
    return {"text": text, "sec": sec,
            "place": _pick(raw.get("place"), PLACES, random.choice(PLACES)),
            "emo": _pick(raw.get("emo"), EMOS, "shock" if first else "normal"),
            "prop": _pick(raw.get("prop"), PROPS, "none"),
            "fx": _pick(raw.get("fx"), FXS, "excl" if first else ("boom" if last else "none")),
            "act": _pick(raw.get("act"), ACTS, "stand"),
            "npc": _pick(raw.get("npc"), NPCS, "none")}


def _tags(j):
    tags = [_clean(str(t)).lower() for t in (j.get("tags") or []) if str(t).strip()]
    return [t for t in tags if 1 < len(t) < 30][:10] or ["факты", "интересное", "что если"]


STYLE = f"""Героя зовут «ты»: молодой парень в красной кепке и очках-гогглах; он главный герой всей истории
(«представь, что ты...»). Стиль: как стендап. Короткие живые фразы, преувеличения, неожиданные сравнения,
нелепые неудачи героя, абсурд. Скучные «лекции» и сухие факты ЗАПРЕЩЕНЫ: если есть факт, подавай его смешно.
Каждый бит это одна сцена. Для каждого бита задай параметры из списков (используй РАЗНЫЕ значения):
{ENUMS}"""


def gen_short(prev):
    msgs = [{"role": "system", "content": "Ты сценарист вирусных YouTube Shorts на русском. Отвечай ТОЛЬКО валидным JSON."},
            {"role": "user", "content": f"""Тематика: {NICHE}.
Придумай НОВУЮ тему в формате «Что если...» (не скучную, а смешную и необычную).
Для вдохновения (НЕ копируй, придумай свою, ещё безумнее): {', '.join(random.sample(SEEDS, 3))}.
Уже были (не повторяй): {json.dumps(prev[-40:], ensure_ascii=False)}.
{STYLE}

Верни JSON:
{{"title": "цепляющий заголовок до 70 символов", "description": "1-2 предложения", "tags": ["5-8 тегов"],
 "beats": [{{"text": "реплика 12-22 слов", "place": "...", "emo": "...", "prop": "...", "fx": "...", "act": "...", "npc": "..."}}]}}

Ровно 6 битов, всего 95-120 слов в text. Бит 1: крючок («Что если...» с сильным удивлением).
Биты 2-5: развитие, каждый шаг смешнее и абсурднее предыдущего, герой попадает в нелепые ситуации.
Бит 6 ОБЯЗАТЕЛЬНО ПРИКОЛ: неожиданный абсурдный поворот или шутка-панчлайн, после неё одна короткая фраза с призывом подписаться.
Без эмодзи и ремарок, text это только речь диктора."""}]

    def ok(j):
        b = j.get("beats")
        return isinstance(b, list) and 5 <= len(b) <= 9 and all(isinstance(x, dict) and 5 <= len(str(x.get("text", "")).split()) <= 40 for x in b) \
            and 70 <= sum(len(str(x.get("text", "")).split()) for x in b) <= 150
    j = ask(msgs, _parse_json, ok)
    n = len(j["beats"])
    beats = [_beat(x, 0, k == 0, k == n - 1) for k, x in enumerate(j["beats"])]
    return {"kind": "short", "title": _clean(j.get("title", ""))[:80] or "Что если...", "description": _clean(j.get("description", ""))[:300],
            "tags": _tags(j), "beats": beats, "secs": []}


def gen_long(prev):
    msgs = [{"role": "system", "content": "Ты сценарист образовательных YouTube-видео на русском. Отвечай ТОЛЬКО валидным JSON."},
            {"role": "user", "content": f"""Тематика: {NICHE}.
Придумай НОВУЮ тему для видео на 8-10 минут в формате «Что если...» (смешную и необычную, с героем в главной роли).
Для вдохновения (НЕ копируй, придумай свою): {', '.join(random.sample(SEEDS, 3))}.
Уже были (не повторяй): {json.dumps(prev[-40:], ensure_ascii=False)}.
Верни JSON: {{"title": "до 80 символов", "description": "2-3 предложения", "tags": ["8-10 тегов"],
 "sections": [{{"title": "название до 45 символов", "idea": "о чём раздел одной фразой"}}]}}
Ровно 8 разделов. Первый: крючок и вступление. Последний: большая смешная развязка (ПРИКОЛ) и призыв подписаться."""}]
    o = ask(msgs, _parse_json, lambda j: isinstance(j.get("sections"), list) and 6 <= len(j["sections"]) <= 10 and isinstance(j.get("title"), str)
            and all(isinstance(s, dict) and s.get("title") for s in j["sections"]), max_tokens=2000)
    title = _clean(o["title"])[:90]
    plan = "\n".join(f"{i + 1}. {_clean(s['title'])}: {_clean(str(s.get('idea', '')))}" for i, s in enumerate(o["sections"]))
    n = len(o["sections"])
    beats, secs = [], []
    for i, s in enumerate(o["sections"]):
        stitle = _clean(s["title"])[:60]
        role = ("ВСТУПЛЕНИЕ: крючок, обозначь, что узнает зритель." if i == 0 else
                "ФИНАЛ: развязка и ГЛАВНЫЙ ПРИКОЛ всего видео (неожиданный абсурдный поворот), потом призыв подписаться." if i == n - 1 else
                "Середина: без приветствия и итогов, история становится всё абсурднее. Раздел ОБЯЗАТЕЛЬНО заканчивай приколом или нелепым поворотом.")
        mm = [{"role": "system", "content": "Ты пишешь закадровый текст видео на русском. Отвечай ТОЛЬКО валидным JSON."},
              {"role": "user", "content": f"""Видео: «{title}». План:
{plan}

Пиши раздел №{i + 1} «{stitle}». {role}
{STYLE}

Верни JSON: {{"beats": [{{"text": "реплика 25-45 слов", "place": "...", "emo": "...", "prop": "...", "fx": "...", "act": "...", "npc": "..."}}]}}
4-5 битов, всего 150-190 слов. Конкретные смешные ситуации с героем, без эмодзи и ремарок, text это только речь диктора."""}]

        def ok(j):
            b = j.get("beats")
            return isinstance(b, list) and 3 <= len(b) <= 7 and all(isinstance(x, dict) for x in b) \
                and 100 <= sum(len(str(x.get("text", "")).split()) for x in b) <= 280
        j = ask(mm, _parse_json, ok, max_tokens=2200, temperature=0.85)
        m = len(j["beats"])
        for k, x in enumerate(j["beats"]):
            beats.append(_beat(x, i, i == 0 and k == 0, i == n - 1 and k == m - 1))
        secs.append(stitle)
        print(f"  раздел {i + 1}/{n}: {sum(len(b['text'].split()) for b in beats if b['sec'] == i)} слов")
    print("Всего слов:", sum(len(b["text"].split()) for b in beats))
    return {"kind": "long", "title": title, "description": _clean(o.get("description", ""))[:600], "tags": _tags(o), "beats": beats, "secs": secs}


def generate(kind, prev_titles):
    return gen_short(prev_titles) if kind == "short" else gen_long(prev_titles)
