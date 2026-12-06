"""Генерация темы и текста через бесплатные модели OpenRouter (:free)."""
import json
import os
import random
import re
import time
from functools import lru_cache

import requests

API = "https://openrouter.ai/api/v1"
NICHE = os.environ.get("CHANNEL_NICHE") or (
    "удивительные научные факты, космос, технологии, психология, история изобретений"
)
PREFERRED = ["llama-3.3-70b", "qwen3", "qwen-2.5-72b", "deepseek", "gpt-oss",
             "gemma-3-27b", "mistral", "llama"]
BAD = ("coder", "-vl", "vision", "embed", "guard", "safety", "audio", "image")


def _headers():
    return {
        "Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com",
        "X-Title": "auto-youtube-pipeline",
    }


@lru_cache(maxsize=1)
def models():
    env = os.environ.get("OPENROUTER_MODEL", "").strip()
    if env:
        return [m.strip() for m in env.split(",") if m.strip()]
    try:
        r = requests.get(f"{API}/models", headers=_headers(), timeout=30)
        r.raise_for_status()
        free = [m for m in r.json()["data"]
                if m["id"].endswith(":free") and not any(b in m["id"].lower() for b in BAD)]

        def score(m):
            mid = m["id"].lower()
            pref = next((i for i, k in enumerate(PREFERRED) if k in mid), len(PREFERRED))
            return (pref, -(m.get("context_length") or 0))

        free.sort(key=score)
        ids = [m["id"] for m in free][:8] + ["openrouter/free"]
        print("Модели:", ids)
        return ids
    except Exception as e:  # noqa: BLE001
        print("Не удалось получить список моделей:", e)
        return ["meta-llama/llama-3.3-70b-instruct:free", "qwen/qwen3-235b-a22b:free",
                "deepseek/deepseek-chat-v3-0324:free", "openrouter/free"]


def _clean(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    text = re.sub(r"[*_#`>~\[\]{}]", "", text)
    text = re.sub(r"[\U00010000-\U0010ffff]", "", text)  # эмодзи
    text = text.replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _parse_json(txt):
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S).strip()
    a, b = txt.find("{"), txt.rfind("}")
    return json.loads(txt[a:b + 1])


def ask(messages, parse, validate, max_tokens=3000, temperature=0.9):
    """Перебирает модели, пока не получим валидный ответ."""
    last = None
    for model in models():
        for attempt in range(2):
            try:
                time.sleep(3)  # лимит бесплатного тарифа ~20 запросов/мин
                r = requests.post(
                    f"{API}/chat/completions", headers=_headers(), timeout=240,
                    json={"model": model, "messages": messages,
                          "max_tokens": max_tokens, "temperature": temperature})
                if r.status_code == 429:
                    time.sleep(20)
                    continue
                r.raise_for_status()
                txt = r.json()["choices"][0]["message"]["content"] or ""
                val = parse(txt)
                if validate(val):
                    return val
                last = f"{model}: ответ не прошёл проверку"
            except Exception as e:  # noqa: BLE001
                last = f"{model}: {e}"
            print("  retry:", last)
    raise RuntimeError(f"Все модели не справились. Последняя ошибка: {last}")


def _words(s):
    return len(s.split())


def _tags(j):
    tags = [_clean(str(t)).lower() for t in (j.get("tags") or []) if str(t).strip()]
    return [t for t in tags if 1 < len(t) < 30][:10] or ["факты", "интересное"]


def _pick_focus():
    parts = [p.strip() for p in NICHE.split(",") if p.strip()]
    return random.choice(parts) if parts else NICHE


def gen_short(prev):
    focus = _pick_focus()
    msgs = [
        {"role": "system", "content": "Ты сценарист вирусных YouTube Shorts на русском языке. "
         "Отвечай ТОЛЬКО валидным JSON без пояснений и без markdown."},
        {"role": "user", "content": f"""Тематика канала: {NICHE}. Сегодняшний фокус: {focus}.
Придумай НОВУЮ уникальную тему. Уже были (не повторяй): {json.dumps(prev[-40:], ensure_ascii=False)}.

Верни JSON строго такого вида:
{{"title": "цепляющий заголовок до 70 символов, без хэштегов и эмодзи",
 "text": "текст озвучки, 100-120 слов",
 "description": "1-2 предложения для описания",
 "tags": ["5-8 тегов без решётки"]}}

Требования к text: первая фраза — сильный крючок (шокирующий факт или вопрос); короткие живые предложения;
только факты, которые не вызывают сомнений; без эмодзи, списков, ремарок, markdown и обращений вида «привет, друзья»;
в конце одна короткая фраза с призывом подписаться. Это текст, который диктор читает вслух."""},
    ]
    j = ask(msgs, _parse_json,
            lambda j: isinstance(j.get("text"), str) and isinstance(j.get("title"), str)
            and 70 <= _words(j["text"]) <= 150)
    title = _clean(j["title"])[:80]
    return {"kind": "short", "title": title,
            "description": _clean(j.get("description", ""))[:300], "tags": _tags(j),
            "sections": [{"title": title, "bullets": [], "text": _clean(j["text"])}]}


def gen_long(prev):
    focus = _pick_focus()
    msgs = [
        {"role": "system", "content": "Ты сценарист образовательных YouTube-видео на русском языке. "
         "Отвечай ТОЛЬКО валидным JSON без пояснений и без markdown."},
        {"role": "user", "content": f"""Тематика канала: {NICHE}. Сегодняшний фокус: {focus}.
Придумай НОВУЮ уникальную тему для видео на 8-10 минут. Уже были (не повторяй): {json.dumps(prev[-40:], ensure_ascii=False)}.

Верни JSON строго такого вида:
{{"title": "цепляющий заголовок до 80 символов, без эмодзи",
 "description": "2-3 предложения для описания видео",
 "tags": ["8-10 тегов без решётки"],
 "sections": [{{"title": "название раздела до 45 символов", "bullets": ["тезис до 50 символов", "тезис", "тезис"]}}]}}

Ровно 8 разделов. Первый — вступление с крючком, последний — выводы и призыв подписаться.
В каждом разделе по 3 коротких тезиса (это текст на слайде)."""},
    ]
    outline = ask(msgs, _parse_json,
                  lambda j: isinstance(j.get("sections"), list) and 6 <= len(j["sections"]) <= 10
                  and isinstance(j.get("title"), str)
                  and all(isinstance(s, dict) and s.get("title") and isinstance(s.get("bullets"), list)
                          for s in j["sections"]),
                  max_tokens=2500)
    title = _clean(outline["title"])[:90]
    plan = "\n".join(f"{i + 1}. {_clean(s['title'])}" for i, s in enumerate(outline["sections"]))
    n = len(outline["sections"])
    sections = []
    for i, s in enumerate(outline["sections"]):
        bullets = [_clean(str(b))[:60] for b in s["bullets"] if str(b).strip()][:4]
        stitle = _clean(s["title"])[:60]
        role = ("Это ВСТУПЛЕНИЕ: начни с сильного крючка и обозначь, что узнает зритель."
                if i == 0 else
                "Это ФИНАЛ: сделай краткие выводы и в конце одной фразой призови подписаться."
                if i == n - 1 else
                "Это средняя часть: не приветствуй и не подводи итог, плавно продолжай рассказ.")
        mm = [
            {"role": "system", "content": "Ты пишешь закадровый текст для видео на русском языке."},
            {"role": "user", "content": f"""Тема видео: «{title}».
План:
{plan}

Пиши раздел №{i + 1} «{stitle}». Тезисы: {'; '.join(bullets)}.
{role}
Объём 160-190 слов. Живой разговорный стиль, конкретные факты и примеры.
Без заголовков, списков, markdown, эмодзи и ремарок. Верни ТОЛЬКО текст, который диктор читает вслух."""},
        ]
        text = ask(mm, _clean, lambda t: 110 <= _words(t) <= 280, max_tokens=1500, temperature=0.8)
        print(f"  раздел {i + 1}/{n}: {_words(text)} слов")
        sections.append({"title": stitle, "bullets": bullets, "text": text})
    total = sum(_words(s["text"]) for s in sections)
    print("Всего слов:", total)
    return {"kind": "long", "title": title,
            "description": _clean(outline.get("description", ""))[:600],
            "tags": _tags(outline), "sections": sections}


def generate(kind, prev_titles):
    return gen_short(prev_titles) if kind == "short" else gen_long(prev_titles)
