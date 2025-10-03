# dance_daily.py
import os, random, datetime, json, io, requests
from dotenv import load_dotenv

# --- env ---
load_dotenv()
WEBHOOK = os.getenv("PROMPTS_WEBHOOK")
if not WEBHOOK:
    raise SystemExit("PROMPTS_WEBHOOK is not set in .env")

# --- данные ---
ANIMALS = [
    "cat", "dog", "hedgehog", "squirrel", "fox", "raccoon",
    "crocodile", "penguin", "rabbit", "owl"
]
OUTFITS = [
    "royal embroidered costume with jewelry",
    "Bollywood sari with ornate accessories",
    "hip-hop streetwear (hoodie, chains, sneakers)",
    "ballet tutu with ribbons",
    "classic tuxedo with bow tie",
    "traditional kimono with obi",
    "Carnival costume with feathers and sequins",
    "neon cyberpunk outfit with glowing trims"
]

NEGATIVE = (
    "--no cartoon, illustration, lineart, 2d, 3d, pixar, anime, clay, doll, toy, plush, "
    "comic, chibi, kawaii, smooth airbrushed skin, big eyes, text, watermark, logo, subtitles, speech bubble, caption"
)
TAIL = "--ar 9:16 --style raw --v 7 --s 120 " + NEGATIVE

STYLE_REF_FILE = os.getenv("STYLE_REF_FILE", "style_refs.json")
STYLE_REFS_DIR = os.getenv("STYLE_REFS_DIR", "style_refs")
STYLE_REFS_WEBHOOK = os.getenv("STYLE_REFS_WEBHOOK", "")  # webhook в #style-refs
MAX_SREFS = int(os.getenv("DANCE_MAX_SREFS", "4"))

STYLE_MAP_CACHE = "style_refs_cache.json"  # локальный кэш: { "studio_light.jpg": "https://cdn.discordapp...jpg", ... }

# === utils для стайл-рефов ===
def _load_style_cfg() -> dict:
    """Читает style_refs.json (имена файлов и/или уже готовые URL)."""
    cfg = {"default": []}
    if os.path.exists(STYLE_REF_FILE):
        try:
            with open(STYLE_REF_FILE, "r", encoding="utf-8") as f:
                j = json.load(f)
                for k, v in j.items():
                    if isinstance(v, list):
                        cfg[k.lower()] = [str(x).strip() for x in v if str(x).strip()]
        except Exception:
            pass
    return cfg

def _load_style_cache() -> dict:
    if os.path.exists(STYLE_MAP_CACHE):
        try:
            with open(STYLE_MAP_CACHE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def _save_style_cache(d: dict):
    with open(STYLE_MAP_CACHE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)

def _is_url(s: str) -> bool:
    return s.startswith("http://") or s.startswith("https://")

def _split_spec(spec: str) -> tuple[str, str | None]:
    """
    Разбирает 'filename.jpg::2' -> ('filename.jpg', '2')
            или 'https://..png::1.5' -> (url, '1.5')
            или просто 'filename.jpg' -> ('filename.jpg', None)
    """
    part = spec.strip()
    if "::" in part:
        base, w = part.rsplit("::", 1)
        return base.strip(), w.strip()
    return part, None

def _upload_style_file(local_name: str) -> str:
    """
    Загружает файл из STYLE_REFS_DIR в Discord webhook (с wait=true) и возвращает CDN URL.
    Кэширует маппинг локальное имя -> URL.
    """
    if not STYLE_REFS_WEBHOOK:
        raise RuntimeError("STYLE_REFS_WEBHOOK не задан в .env")
    path = os.path.join(STYLE_REFS_DIR, local_name)
    if not os.path.isfile(path):
        raise RuntimeError(f"Style file not found: {path}")
    url = STYLE_REFS_WEBHOOK
    if "?" in url:
        url_wait = url + "&wait=true"
    else:
        url_wait = url + "?wait=true"

    with open(path, "rb") as f:
        files = {"file": (os.path.basename(path), f, "application/octet-stream")}
        data = {"content": f"[style-ref] {local_name}"}
        r = requests.post(url_wait, files=files, data=data, timeout=60)
        r.raise_for_status()
        j = r.json()
        atts = j.get("attachments") or []
        if not atts:
            raise RuntimeError("Discord webhook did not return attachments (нельзя получить CDN URL)")
        return atts[0].get("url")

def _ensure_style_url(spec_token: str) -> str:
    """
    Принимает токен из config (имя файла или уже URL с/без ::веса),
    возвращает итоговый 'URL' или 'URL::вес'.
    """
    base, weight = _split_spec(spec_token)

    # если уже URL
    if _is_url(base):
        return base + (f"::{weight}" if weight else "")

    # иначе это локальное имя файла — берём из кэша или заливаем
    cache = _load_style_cache()
    if base in cache:
        url = cache[base]
    else:
        url = _upload_style_file(base)
        cache[base] = url
        _save_style_cache(cache)

    return url + (f"::{weight}" if weight else "")

def _sref_for_local(animal: str) -> str:
    """
    Собирает '--sref ...' из локальных имён согласно style_refs.json и кэшу Discord CDN.
    Порядок: default + animal; ограничение MAX_SREFS; без дублей.
    """
    cfg = _load_style_cfg()
    bag = []
    bag.extend(cfg.get("default", []))
    if animal:
        bag.extend(cfg.get(animal.lower(), []))

    out = []
    seen = set()
    for tok in bag:
        try:
            resolved = _ensure_style_url(tok)
        except Exception:
            continue
        # уберём дубликаты по самой ссылке без веса
        base_no_w, _ = _split_spec(resolved)
        if base_no_w in seen:
            continue
        seen.add(base_no_w)
        out.append(resolved)
        if len(out) >= MAX_SREFS:
            break

    return f"--sref {' '.join(out)}" if out else ""

# ===== style-refs support =====
from pathlib import Path

REFS_MAP_PATH = Path("style_refs/refs_map.json")

def _load_refs_map():
    if REFS_MAP_PATH.exists():
        with open(REFS_MAP_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def sref_for_animal(animal: str) -> str:
    """
    Выбирает 1–4 URL из refs_map под животное + универсальные подсказки
    и собирает строку '--sref url1 url2::2 ...'.
    """
    m = _load_refs_map()
    if not m:
        return ""
    name = (animal or "").lower()
    urls = []

    # приоритет — файлы, где в имени встречается животное
    for k, u in m.items():
        if name and name in k.lower():
            urls.append(u)

    # добираем универсальные: свет, текстуры, поза, мех
    keys = ("studio", "light", "lighting", "fabric", "texture", "pose", "fur", "hair")
    for key in keys:
        for k, u in m.items():
            if key in k.lower() and u not in urls:
                urls.append(u)
            if len(urls) >= 4:
                break
        if len(urls) >= 4:
            break

    if not urls:
        urls = list(m.values())[:2]

    if len(urls) >= 2:
        return f"--sref {urls[0]} {urls[1]}::2" + (f" {urls[2]}" if len(urls) > 2 else "") + (f" {urls[3]}" if len(urls) > 3 else "")
    return f"--sref {urls[0]}"

def build_prompt(animal: str, outfit: str, tag: str) -> str:
    body = (
        f"{animal} dancing to music, full body, lively expressive pose, natural motion blur hints, "
        f"wearing {outfit}, ornate textiles and accessories; high-detail fur/skin, "
        f"studio key light + soft rim light, shallow DOF, subtle film grain, clean background; "
        f"elegant fashion styling, correct anatomy, no text"
    )
    sref = sref_for_animal(animal)
    return f"/imagine prompt {body} {sref} {TAIL} [DANCE:{tag}]"



def generate_three():
    today = datetime.date.today().strftime("%Y%m%d")
    rnd = random.Random(); rnd.seed(today)
    animals = rnd.sample(ANIMALS, 3)
    outfits = rnd.choices(OUTFITS, k=3)
    items = []
    for i, (a, o) in enumerate(zip(animals, outfits), start=1):
        tag = f"{today}-{i}"
        items.append({
            "title": f"DANCE {tag}: {a}",
            "prompt": build_prompt(a, o, tag),
            "animal": a, "outfit": o, "tag": tag
        })
    return items

# --------- отправка в вебхук с учётом лимитов Discord ---------
MAX_LEN = 2000
SAFE_CHUNK = 1900  # берём запас под форматирование

def _post_json(content: str):
    r = requests.post(WEBHOOK, json={"content": content}, timeout=30)
    r.raise_for_status()

def _post_file_with_caption(caption: str, filename: str, data_bytes: bytes):
    # multipart: payload_json + file
    files = {
        "file": (filename, data_bytes, "text/markdown; charset=utf-8")
    }
    payload = {"content": caption}
    r = requests.post(WEBHOOK, data={"payload_json": json.dumps(payload)}, files=files, timeout=30)
    r.raise_for_status()

def _split_and_post(long_text: str):
    """Режем на блоки ≤ SAFE_CHUNK по пустым строкам/строкам, чтобы не рвать код-блоки."""
    if len(long_text) <= MAX_LEN:
        _post_json(long_text)
        return
    parts = []
    buf = []
    cur_len = 0

    def flush():
        if buf:
            parts.append("\n".join(buf))

    for line in long_text.splitlines():
        add = len(line) + 1  # +\n
        if cur_len + add > SAFE_CHUNK:
            flush()
            buf.clear()
            cur_len = 0
        buf.append(line)
        cur_len += add
    flush()

    for i, chunk in enumerate(parts, start=1):
        header = f"**🎵 Daily Dancing Animals — part {i}/{len(parts)}**\n"
        # гарантируем, что не превысим лимит с заголовком
        if len(header) + len(chunk) > MAX_LEN:
            # если вдруг один кусок всё равно огромный (маловероятно) — просто отправим без заголовка
            _post_json(chunk[:MAX_LEN])
        else:
            _post_json(header + chunk)

def post_to_webhook(items):
    # Соберём «красивый» длинный пост (возможно >2000)
    header = [
        "**🎵 Daily Dancing Animals — 3 prompts**",
        "_Скопируйте строку после /imagine → вставьте в поле **prompt**._",
        "После апскейла нажмите **Animate** → **Extend** (до ~10 с)."
    ]
    blocks = []
    for it in items:
        blocks.append(f"\n**{it['title']}**\n```{it['prompt']}```")

    full_text = "\n".join(header + blocks)

    # 1) Если помещается — отправим одним сообщением
    if len(full_text) <= MAX_LEN:
        _post_json(full_text)
    else:
        # 2) Иначе — порежем на несколько сообщений
        _split_and_post(full_text)

    # 3) Прикрепим ещё и .md-файл с полным содержимым
    fname = f"prompts_{datetime.date.today().strftime('%Y%m%d')}_dance.md"
    md = "# Dancing animals prompts\n\n" + "\n".join(
        [f"## {it['title']}\n\n```\n{it['prompt']}\n```\n" for it in items]
    )
    _post_file_with_caption("📎 Full prompts as Markdown:", fname, md.encode("utf-8"))

if __name__ == "__main__":
    items = generate_three()
    post_to_webhook(items)
    print("Posted prompts to Discord (with .md attachment).")
