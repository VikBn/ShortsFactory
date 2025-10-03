# bot.py — Dancing pipeline
# - Слушает #prompts: вытаскивает [DANCE:YYYYMMDD-i], животное и outfit (если есть "wearing ...")
# - Слушает #mj-output: сохраняет апскейлы/видео (attachments+embeds), постит превью в #previews
# - Реакции в #previews:
#     👍  -> собрать музыкальную версию (HQ), сохранить в out/, в чат только имя файла
#     👎  -> перегенерить с другим треком, сохранить в out/
#     📝  -> сгенерировать title/description/tags, сохранить *.meta.json и показать в чате
#     ✅  -> (опционально) загрузить в YouTube Shorts (если YT_ENABLE=1)
#     🗑️  -> удалить превью и локальный файл

import os, asyncio, datetime, shutil, json, re, random
import aiohttp
from urllib.parse import urlparse
import discord
from discord.ext import commands
from dotenv import load_dotenv

# ========= .env =========
load_dotenv()

def require_env(name: str) -> str:
    v = os.getenv(name)
    if not v:
        raise RuntimeError(f"Отсутствует переменная {name} в .env")
    return v

def require_id(name: str) -> int:
    return int(require_env(name))

META_EMOJIS = {"📝", "🧾", "✍️", "✏️"}

TOKEN = require_env("DISCORD_TOKEN")
CH_PROMPTS = require_id("DISCORD_CHANNEL_PROMPTS_ID")
CH_MJ      = require_id("DISCORD_CHANNEL_MJ_OUTPUT_ID")
CH_PREV    = require_id("DISCORD_CHANNEL_PREVIEWS_ID")
CH_OK      = require_id("DISCORD_CHANNEL_OK_ID")
CH_LOGS    = require_id("DISCORD_CHANNEL_LOGS_ID")

# Музыка и длина танца
MUSIC_DIR = os.getenv("MUSIC_DIR", "bgm")
DANCE_TARGET_SEC = float(os.getenv("DANCE_TARGET_SEC", "0"))   # 0 = оставить длину MJ-видео

# YouTube (опционально)
YT_ENABLE = os.getenv("YT_ENABLE", "0") == "1"
YT_CLIENT_SECRETS = os.getenv("YT_CLIENT_SECRETS", "client_secret.json")
YT_TOKEN_FILE = os.getenv("YT_TOKEN_FILE", "token.json")
YT_PRIVACY = os.getenv("YT_PRIVACY", "unlisted")
YT_CATEGORY = os.getenv("YT_CATEGORY", "24")  # 24 = Entertainment

# ========= Discord =========
intents = discord.Intents.default()
intents.message_content = True
intents.reactions = True
bot = commands.Bot(command_prefix="!", intents=intents)

# === Три клипа -> один ролик с переходами + музыка ==========================
TRI_BASE_DIR = os.getenv("TRI_BASE_DIR", "tri_in")
TRI_OUT_DIR  = os.getenv("TRI_OUT_DIR", "out")

def _pick_music(music_dir: str) -> str:
    files = []
    if os.path.isdir(music_dir):
        for n in os.listdir(music_dir):
            if n.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg")):
                files.append(os.path.join(music_dir, n))
    if not files:
        raise RuntimeError(f"В {music_dir} нет аудио-файлов")
    return random.choice(files)

def _xfade_offsets(d0: float, d1: float, d2: float, cf: float) -> tuple[float, float, float]:
    # оффсеты для xfade по времени итогового таймлайна
    off1 = max(0.01, d0 - cf)
    off2 = max(cf, d0 + d1 - 2*cf)
    total = max(0.5, d0 + d1 + d2 - 2*cf)
    return off1, off2, total

def compose_triptych_sync(day_dir: str, music_dir: str, out_dir: str, crossfade_sec: float = 1.0) -> str:
    """
    Склеивает day_dir/1.mp4+2.mp4+3.mp4 (в этом порядке) с плавными переходами и музыкой.
    Приводит видео к 1080x1920 @ 30fps. Возвращает путь к готовому .mp4.
    """
    import subprocess

    ffmpeg = _get_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg не найден.")

    v1 = os.path.join(day_dir, "1.mp4")
    v2 = os.path.join(day_dir, "2.mp4")
    v3 = os.path.join(day_dir, "3.mp4")
    for p in (v1, v2, v3):
        if not os.path.exists(p):
            raise RuntimeError(f"Не найден файл: {p}")

    d0 = _ffprobe_duration_seconds(v1)
    d1 = _ffprobe_duration_seconds(v2)
    d2 = _ffprobe_duration_seconds(v3)
    off1, off2, total = _xfade_offsets(d0, d1, d2, crossfade_sec)

    music = _pick_music(music_dir)
    os.makedirs(out_dir, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(out_dir, f"tri_{ts}.mp4")

    # 0,1,2 -> видео; 3 -> музыка (зациклим через -stream_loop)
    vchain = (
        "scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,fps=30,format=yuv420p,setpts=PTS-STARTPTS"
    )

    filter_complex = (
        f"[0:v]{vchain}[v0];"
        f"[1:v]{vchain}[v1];"
        f"[v0][v1]xfade=transition=fade:duration={crossfade_sec}:offset={off1}[v01];"
        f"[2:v]{vchain}[v2];"
        f"[v01][v2]xfade=transition=fade:duration={crossfade_sec}:offset={off2}[vout];"
        f"[3:a]atrim=0:{total:.2f},afade=t=in:st=0:d=0.6,afade=t=out:st={max(0.0,total-1.0):.2f}:d=1,"
        f"aresample=async=1:first_pts=0,pan=stereo|c0=c0|c1=c1[aout]"
    )

    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", v1, "-i", v2, "-i", v3,
        "-stream_loop", "9999", "-i", music,
        "-filter_complex", filter_complex,
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        out_path
    ]

    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        # запасной путь без кроссфейдов (простой concat) — если у кого-то старый ffmpeg
        safe = os.path.join(out_dir, f"tri_simple_{ts}.mp4")
        cmd2 = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", v1, "-i", v2, "-i", v3,
            "-stream_loop", "9999", "-i", music,
            "-filter_complex",
            f"[0:v]{vchain}[a];[1:v]{vchain}[b];[2:v]{vchain}[c];"
            f"[a][b][c]concat=n=3:v=1:a=0[vcat];"
            f"[3:a]atrim=0:{(d0+d1+d2):.2f},afade=t=in:st=0:d=0.6,afade=t=out:st={max(0.0,d0+d1+d2-1.0):.2f}:d=1,aresample=async=1:first_pts=0[aout]",
            "-map", "[vcat]", "-map", "[aout]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            safe
        ]
        p2 = subprocess.run(cmd2, capture_output=True, text=True)
        if p2.returncode != 0:
            err = p.stderr.strip() or p.stdout.strip() or p2.stderr.strip() or p2.stdout.strip()
            raise RuntimeError(f"FFmpeg error: {err[:1200]}")
        return safe

    return out_path

def _resolve_tri_day(day_str: str) -> str:
    # принимает YYYY-MM-DD или YYYYMMDD, возвращает абсолютный путь к папке дня
    ds = day_str.strip().replace("/", "-").replace(".", "-")
    if len(ds) == 8 and ds.isdigit():
        ds = f"{ds[:4]}-{ds[4:6]}-{ds[6:]}"
    path = os.path.join(TRI_BASE_DIR, ds)
    if not os.path.isdir(path):
        raise RuntimeError(f"Нет папки дня: {path}")
    return path

def _latest_tri_day() -> str:
    if not os.path.isdir(TRI_BASE_DIR):
        raise RuntimeError(f"TRI_BASE_DIR не существует: {TRI_BASE_DIR}")
    cands = [d for d in os.listdir(TRI_BASE_DIR) if os.path.isdir(os.path.join(TRI_BASE_DIR, d))]
    if not cands:
        raise RuntimeError("В tri_in нет папок с датами")
    # сортируем как даты/имена
    cands.sort(reverse=True)
    return os.path.join(TRI_BASE_DIR, cands[0])

@bot.command()
async def tri(ctx, day: str):
    """
    Склеить 3 видео из TRI_BASE_DIR/<YYYY-MM-DD>/1.mp4,2.mp4,3.mp4,
    подложить музыку из MUSIC_DIR, отправить превью в #previews.
    Пример: !tri 2025-09-28  или  !tri 20250928
    """
    await ctx.reply("🎬 Склеиваю три клипа с переходами + музыка…")
    try:
        day_dir = _resolve_tri_day(day)
        out_path = await asyncio.to_thread(compose_triptych_sync, day_dir, MUSIC_DIR, TRI_OUT_DIR, 1.0)
        if (previews := bot.get_channel(CH_PREV)):
            await previews.send(content=f"✅ TRI готово: {os.path.basename(out_path)}", file=discord.File(out_path))
        else:
            await ctx.send(f"✅ Готово: {out_path}")
    except Exception as e:
        await ctx.reply(f"⚠️ TRI error: {e}")

@bot.command()
async def tri_last(ctx):
    """Взять самую свежую папку в TRI_BASE_DIR и собрать три клипа."""
    await ctx.reply("🎬 Ищу последнюю папку и склеиваю…")
    try:
        day_dir = _latest_tri_day()
        out_path = await asyncio.to_thread(compose_triptych_sync, day_dir, MUSIC_DIR, TRI_OUT_DIR, 1.0)
        if (previews := bot.get_channel(CH_PREV)):
            await previews.send(content=f"✅ TRI готово: {os.path.basename(out_path)}", file=discord.File(out_path))
        else:
            await ctx.send(f"✅ Готово: {out_path}")
    except Exception as e:
        await ctx.reply(f"⚠️ TRI error: {e}")


# ========= FFmpeg helpers =========
def _get_ffmpeg():
    try:
        import imageio_ffmpeg as ioff
    except Exception:
        ioff = None
    import shutil as _sh
    return _sh.which("ffmpeg") or (ioff.get_ffmpeg_exe() if ioff else None)

def _ffprobe_duration_seconds(path: str) -> float:
    import subprocess, json as _json, re as _re
    ffmpeg = _get_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg не найден.")
    ffprobe = ffmpeg.replace("ffmpeg", "ffprobe")
    try:
        out = subprocess.check_output(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_entries", "format=duration", path],
            text=True
        )
        return float(_json.loads(out)["format"]["duration"])
    except Exception:
        out = subprocess.check_output([ffmpeg, "-i", path, "-hide_banner"], stderr=subprocess.STDOUT, text=True)
        m = _re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", out)
        if not m:
            raise
        h, m_, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
        return h*3600 + m_*60 + s

# ========= Musicify (высокое качество, не отправляет в Discord) =========
def _pick_music_with_bpm(music_dir: str) -> tuple[str, int]:
    import re as _re
    files = []
    if os.path.isdir(music_dir):
        for n in os.listdir(music_dir):
            if n.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg")):
                files.append(os.path.join(music_dir, n))
    if not files:
        raise RuntimeError(f"В {music_dir} не найдено музыкальных файлов")
    path = random.choice(files)
    m = _re.search(r"(\d{2,3})\s*bpm", os.path.basename(path), re.I)
    bpm = int(m.group(1)) if m else 120
    return path, bpm

# --- helpers for previews attachment handling ---
async def _ensure_local_attachment(att: discord.Attachment, prefer_dir="out") -> str:
    """Гарантирует локальный файл и возвращает путь. Скачает, если нет."""
    os.makedirs(prefer_dir, exist_ok=True)
    # путь в out/
    dst = os.path.join(prefer_dir, att.filename)
    if os.path.exists(dst):
        return dst
    # если раньше стаскивали в assets/
    alt = os.path.join("assets", att.filename)
    if os.path.exists(alt):
        return alt
    # скачиваем во out/
    data = await att.read()
    with open(dst, "wb") as f:
        f.write(data)
    return dst

async def _resolve_preview_video_path(msg: discord.Message) -> str:
    """Возвращает локальный путь к видео из сообщения в #previews (attach или gif/mp4)."""
    if msg.attachments:
        # берём первое видео-вложение
        for att in msg.attachments:
            name = att.filename.lower()
            if name.endswith((".mp4", ".mov", ".webm", ".gif")):
                return await _ensure_local_attachment(att, prefer_dir="out")
    # на всякий: иногда Discord кладёт mp4 как embed->video.url
    for emb in msg.embeds:
        vd = emb.to_dict().get("video") or {}
        url = vd.get("url")
        if url and any(url.lower().endswith(ext) for ext in (".mp4",".mov",".webm",".gif")):
            # скачиваем сами
            import aiohttp, tempfile
            os.makedirs("out", exist_ok=True)
            fname = os.path.basename(url.split("?")[0])
            dst = os.path.join("out", fname)
            async with aiohttp.ClientSession() as s:
                async with s.get(url) as r:
                    r.raise_for_status()
                    with open(dst, "wb") as f:
                        f.write(await r.read())
            return dst
    raise RuntimeError("В сообщении нет видео-вложения (mp4/mov/webm/gif).")

def _safe_duration(path: str) -> float:
    try:
        return max(0.1, _ffprobe_duration_seconds(path))
    except Exception:
        return 10.0  # дефолт


def musicify_video_sync(video_path: str, out_dir="out", target_sec=10.0) -> str:
    """
    Складывает видео + музыку: делает луп аудио до target_sec с плавными fade-in/out,
    приводит видео к 1080x1920, аудио к stereo/48k, экспортирует MP4 (AAC).
    Возвращает путь к итоговому файлу.
    """
    import subprocess, tempfile, datetime, os, random, re

    ffmpeg = _get_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg не найден.")
    os.makedirs(out_dir, exist_ok=True)

    # --- выбрать музыку (любой файл в MUSIC_DIR; BPM по имени не обязателен) ---
    music_dir = os.getenv("MUSIC_DIR", "bgm")
    files = [os.path.join(music_dir, n) for n in os.listdir(music_dir)
             if n.lower().endswith((".mp3",".wav",".m4a",".aac",".flac",".ogg"))]
    if not files:
        raise RuntimeError(f"В {music_dir} нет музыкальных файлов")
    music = random.choice(files)

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(out_dir, f"dance_{ts}.mp4")

    # Промежуточная аудиодорожка (.aac, ADTS), чтобы исключить странные контейнеры
    aout = os.path.join(tempfile.gettempdir(), f"music_{ts}.aac")

    def run(cmd):
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(p.stderr.strip() or p.stdout.strip())
        return p

    # --- Сборка музыкального лупа (попытка 1: stream_loop; попытка 2: apad) ---
    loop_cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-stream_loop", "9999", "-t", f"{target_sec+3:.2f}", "-i", music,
        "-af", (
            f"atrim=0:{target_sec+2:.2f},"
            f"afade=t=in:st=0:d=0.5,"
            f"afade=t=out:st={max(0.0, target_sec-1.0):.2f}:d=1,"
            f"aresample=async=1:first_pts=0"
        ),
        "-c:a", "aac", "-b:a", "192k",
        "-f", "adts", aout
    ]
    try:
        run(loop_cmd)
    except Exception as e1:
        fallback_cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", music,
            "-af", (
                f"apad=pad_dur={target_sec+3:.2f},"
                f"atrim=0:{target_sec+2:.2f},"
                f"afade=t=in:st=0:d=0.5,"
                f"afade=t=out:st={max(0.0, target_sec-1.0):.2f}:d=1,"
                f"aresample=async=1:first_pts=0"
            ),
            "-c:a", "aac", "-b:a", "192k",
            "-f", "adts", aout
        ]
        try:
            run(fallback_cmd)
        except Exception as e2:
            raise RuntimeError(f"music loop failed: {e1}\nfallback failed: {e2}")

    # --- Финальный мукс: видео + нормализованное аудио ---
    # Примечание: видео не лупим — используем исходную длительность. Если нужно жёстко target_sec,
    # можно добавить '-t target_sec' на выход, но обычно берём длительность ролика MJ.
    vfilter = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,format=yuv420p"
    afilter = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume=0.95"

    mux_cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", video_path,     # 0:v
        "-i", aout,           # 1:a (AAC ADTS)
        "-filter_complex", f"[0:v]{vfilter}[v];[1:a]{afilter}[a]",
        "-map", "[v]", "-map", "[a]",
        "-r", "30",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest", "-movflags", "+faststart",
        out_path
    ]
    run(mux_cmd)

    return out_path


# ========= Индекс и теги =========
INDEX_PATH = "dance_index.json"

def _load_idx():
    if os.path.exists(INDEX_PATH):
        try:
            with open(INDEX_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"tags":{}, "videos":{}, "last_music":{}}

def _save_idx(d):
    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)

def _set_tag_context(tag, animal=None, outfit=None, prompt=None):
    idx = _load_idx()
    ctx = idx["tags"].get(tag, {})
    if animal: ctx["animal"] = animal
    if outfit: ctx["outfit"] = outfit
    if prompt: ctx["prompt"] = prompt
    idx["tags"][tag] = ctx
    _save_idx(idx)

def _bind_video_to_tag(filename, tag):
    idx = _load_idx()
    v = idx["videos"].get(filename, {})
    v["tag"] = tag
    idx["videos"][filename] = v
    _save_idx(idx)

def _parse_dance_tag(text: str) -> str|None:
    if not text: return None
    m = re.search(r"\[DANCE:([^\]]+)\]", text, re.I)
    return m.group(1).strip() if m else None

def _gen_metadata_for(tag: str, video_path: str) -> dict:
    idx = _load_idx()
    ctx = idx["tags"].get(tag, {})
    animal = ctx.get("animal", "Animal")
    outfit = ctx.get("outfit", "stylish outfit")
    dur = 0
    try:
        dur = int(round(_ffprobe_duration_seconds(video_path)))
    except Exception:
        pass
    title = f"{animal.capitalize()} Dancing in {outfit} | {dur}s #Shorts"
    desc = (
        f"{animal.capitalize()} dancing in {outfit}. "
        f"Daily dancing animals.\n\n#shorts #dance #animals #funny #cute"
    )
    tags = [animal, "dancing", "dance", "animals", "funny", "cute", "shorts"]
    return {"title": title[:95], "description": desc, "tags": tags, "categoryId": YT_CATEGORY, "privacyStatus": YT_PRIVACY}

# ========= (опционально) YouTube Upload =========
def _youtube_build():
    from googleapiclient.discovery import build
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    import pickle

    SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
    creds = None
    if os.path.exists(YT_TOKEN_FILE):
        try:
            with open(YT_TOKEN_FILE, "rb") as token:
                creds = pickle.load(token)
        except Exception:
            creds = None
    if not creds or not getattr(creds, "valid", False):
        if creds and getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(YT_CLIENT_SECRETS, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(YT_TOKEN_FILE, "wb") as token:
            pickle.dump(creds, token)
    return build("youtube", "v3", credentials=creds)

def youtube_upload(video_path: str, meta: dict) -> str:
    from googleapiclient.http import MediaFileUpload
    yt = _youtube_build()
    body = {
        "snippet": {
            "title": meta["title"],
            "description": meta["description"],
            "tags": meta.get("tags", []),
            "categoryId": meta.get("categoryId", "24")
        },
        "status": {
            "privacyStatus": meta.get("privacyStatus", "unlisted"),
            "selfDeclaredMadeForKids": False
        }
    }
    media = MediaFileUpload(video_path, chunksize=-1, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
    return f"https://youtu.be/{resp['id']}"

# ========= Скачивание вложений/эмбедов MJ =========
async def _download_to(path: str, url: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    async with aiohttp.ClientSession() as sess:
        async with sess.get(url) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status} for {url}")
            with open(path, "wb") as f:
                f.write(await resp.read())

def _ext_from_url(url: str) -> str:
    p = urlparse(url)
    return os.path.splitext(p.path)[1].lower()

async def process_mj_message(message: discord.Message) -> dict:
    """Сохраняет апскейлы и анимации из MidJourney (attachments + embeds) и пушит превью в #previews."""
    if message.channel.id != CH_MJ or not message.author.bot:
        return {"img_saved": 0, "vid_saved": 0, "pushed": 0}
    os.makedirs("assets", exist_ok=True)
    os.makedirs("out", exist_ok=True)
    ts = datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    img_saved = 0
    vid_saved = 0
    pushed = 0

    # 1) attachments
    for i, att in enumerate(message.attachments, start=1):
        fname = att.filename
        lower = fname.lower()
        data = await att.read()

        if lower.endswith((".png", ".jpg", ".jpeg")):
            path = f"assets/mj_{ts}_a{i}_{fname}"
            with open(path, "wb") as f:
                f.write(data)
            img_saved += 1

        elif lower.endswith((".mp4", ".mov", ".webm", ".gif")):
            ext = os.path.splitext(fname)[1].lower()
            asset_path = os.path.join("assets", f"mjvid_{ts}_a{i}{ext}")
            with open(asset_path, "wb") as f:
                f.write(data)

            # Для mp4 — дублируем в out/ с “читабельным” именем и это имя отправляем как превью
            if ext == ".mp4":
                out_name = f"short_mj_{ts}_a{i}.mp4"
                out_path = os.path.join("out", out_name)
                shutil.copy2(asset_path, out_path)
                send_path, send_name = out_path, out_name
            else:
                send_path, send_name = asset_path, os.path.basename(asset_path)

            # привязка к [DANCE:tag]
            tag = _parse_dance_tag(message.content or "")
            if tag:
                _bind_video_to_tag(send_name, tag)

            # превью в #previews
            if (previews := bot.get_channel(CH_PREV)):
                await previews.send(content=f"🎞️ Видео от MJ: {send_name}", file=discord.File(send_path))
                pushed += 1
            vid_saved += 1

    # 2) embeds (если MJ кидает видео ссылкой)
    for j, emb in enumerate(message.embeds, start=1):
        data = emb.to_dict()
        candidates = []
        if isinstance(data.get("video"), dict) and data["video"].get("url"):
            candidates.append(data["video"]["url"])
        if data.get("url"):
            candidates.append(data["url"])
        if isinstance(data.get("image"), dict) and data["image"].get("url"):
            candidates.append(data["image"]["url"])
        if isinstance(data.get("thumbnail"), dict) and data["thumbnail"].get("url"):
            candidates.append(data["thumbnail"]["url"])

        downloaded = False
        for url in candidates:
            ext = _ext_from_url(url)
            if ext not in (".mp4", ".mov", ".webm", ".gif"):
                continue
            asset_path = os.path.join("assets", f"mjvid_{ts}_e{j}{ext or '.mp4'}")
            try:
                await _download_to(asset_path, url)
            except Exception:
                continue

            if ext == ".mp4":
                out_name = f"short_mj_{ts}_e{j}.mp4"
                out_path = os.path.join("out", out_name)
                shutil.copy2(asset_path, out_path)
                send_path, send_name = out_path, out_name
            else:
                send_path, send_name = asset_path, os.path.basename(asset_path)

            tag = _parse_dance_tag(message.content or "")
            if tag:
                _bind_video_to_tag(send_name, tag)

            if (previews := bot.get_channel(CH_PREV)):
                await previews.send(content=f"🎞️ Видео от MJ: {send_name}", file=discord.File(send_path))
                pushed += 1
            vid_saved += 1
            downloaded = True
            break

    if (img_saved or vid_saved) and (log_ch := bot.get_channel(CH_LOGS)):
        await log_ch.send(f"📥 (MJ) Извлечено: {img_saved} img, {vid_saved} vid. В #previews: {pushed}.")
    return {"img_saved": img_saved, "vid_saved": vid_saved, "pushed": pushed}

# === BGM diagnostics ===
def _bgm_dir():
    return os.getenv("MUSIC_DIR", "bgm")

def _bgm_files():
    d = _bgm_dir()
    if not os.path.isdir(d):
        return []
    exts = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg")
    return [os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(exts)]

def _bgm_ffprobe(path):
    ffmpeg = _get_ffmpeg()
    if not ffmpeg:
        return {"ok": False, "err": "ffmpeg not found"}
    ffprobe = ffmpeg.replace("ffmpeg", "ffprobe")
    import subprocess, json as _json
    try:
        out = subprocess.check_output(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
            text=True
        )
        j = _json.loads(out)
        fmt = j.get("format", {})
        streams = j.get("streams", [])
        dur = float(fmt.get("duration")) if fmt.get("duration") else None
        acodec = next((s.get("codec_name") for s in streams if s.get("codec_type") == "audio"), None)
        return {"ok": True, "dur": dur, "codec": acodec, "bitrate": fmt.get("bit_rate")}
    except Exception as e:
        return {"ok": False, "err": str(e)}

def _bgm_try_loop(path, seconds=10.0):
    ffmpeg = _get_ffmpeg()
    if not ffmpeg:
        return {"ok": False, "err": "ffmpeg not found"}
    import subprocess, tempfile
    tmp = os.path.join(tempfile.gettempdir(), "bgmtest.aac")

    # Попытка 1: безопасный loop большим числом (совместимее, чем -1)
    cmd1 = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-stream_loop", "9999", "-t", f"{seconds+2:.2f}", "-i", path,
        "-af", f"atrim=0:{seconds+1:.2f},aresample=async=1:first_pts=0",
        "-c:a", "aac", "-b:a", "192k", tmp
    ]
    p1 = subprocess.run(cmd1, capture_output=True, text=True)
    if p1.returncode == 0:
        return {"ok": True, "mode": "loop"}

    # Попытка 2 (fallback): apad + atrim (без реального лупа)
    cmd2 = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", path,
        "-af", f"apad=pad_dur={seconds+2:.2f},atrim=0:{seconds+1:.2f},aresample=async=1:first_pts=0",
        "-c:a", "aac", "-b:a", "192k", tmp
    ]
    p2 = subprocess.run(cmd2, capture_output=True, text=True)
    if p2.returncode == 0:
        return {"ok": True, "mode": "apad"}

    err = (p1.stderr or p1.stdout or "") + "\n---\n" + (p2.stderr or p2.stdout or "")
    return {"ok": False, "err": err.strip()[:1200]}

@bot.command()
async def bgmtest(ctx, pattern: str = None):
    """
    Проверка треков в папке bgm/ (или MUSIC_DIR из .env).
    Примеры:
      !bgmtest            -> тест первых 5 треков
      !bgmtest 120bpm     -> тест файлов, где в имени есть '120bpm'
    """
    files = _bgm_files()
    if not files:
        return await ctx.reply(f"В папке **{_bgm_dir()}** нет аудио. Положи .mp3/.wav и повтори.")

    if pattern:
        files = [f for f in files if pattern.lower() in os.path.basename(f).lower()]
        if not files:
            return await ctx.reply(f"Файлы по маске `{pattern}` не найдены в **{_bgm_dir()}**.")

    files = sorted(files)[:5]
    lines = [f"🎧 Проверяю {len(files)} файл(ов) из **{_bgm_dir()}**:"]
    for p in files:
        info = _bgm_ffprobe(p)
        name = os.path.basename(p)
        if not info["ok"]:
            lines.append(f"• `{name}` — ffprobe ❌: {info['err']}")
            continue
        dur = f"{info['dur']:.2f}s" if info.get("dur") else "—"
        lines.append(f"• `{name}` — {info.get('codec') or '?'} / {dur}")
        test = _bgm_try_loop(p, seconds=10.0)
        if test["ok"]:
            mode = test.get("mode", "ok")
            lines.append(f"   ↳ loop test: ✅ ({mode})")
        else:
            lines.append(f"   ↳ loop test: ❌\n```\n{test['err']}\n```")

    msg = "\n".join(lines)
    if len(msg) > 1900:
        msg = msg[:1850] + "…"
    await ctx.reply(msg)


# ========= События =========
@bot.command()
async def meta(ctx, message_link_or_id: str = None):
    """
    Сгенерировать метаданные для видео из #previews.
    Использование:
      !meta              -> берёт последнее сообщение с видео в #previews
      !meta <ссылка>     -> ссылка на сообщение в #previews
      !meta <message_id> -> ID сообщения в #previews
    """
    ch = bot.get_channel(CH_PREV)
    if not ch:
        return await ctx.reply("Не вижу #previews")

    msg = None
    # 1) если ссылка
    if message_link_or_id and "discord.com/channels/" in message_link_or_id:
        try:
            parts = message_link_or_id.rstrip("/").split("/")
            channel_id = int(parts[-2]); message_id = int(parts[-1])
            if channel_id != CH_PREV:
                return await ctx.reply("Ссылка не из #previews.")
            msg = await ch.fetch_message(message_id)
        except Exception as e:
            return await ctx.reply(f"Не удалось открыть сообщение: {e}")
    # 2) если ID
    elif message_link_or_id and message_link_or_id.isdigit():
        try:
            msg = await ch.fetch_message(int(message_link_or_id))
        except Exception as e:
            return await ctx.reply(f"Не удалось открыть сообщение: {e}")
    # 3) иначе — поиск последнего сообщения с видео
    else:
        async for m in ch.history(limit=50, oldest_first=False):
            if m.attachments and any(a.filename.lower().endswith((".mp4",".mov",".webm",".gif")) for a in m.attachments):
                msg = m
                break
        if not msg:
            return await ctx.reply("Не нашёл недавних видео в #previews.")

    att = msg.attachments[0]
    filename = att.filename
    src = os.path.join("out", filename)
    if not os.path.exists(src):
        alt = os.path.join("assets", filename)
        if os.path.exists(alt): src = alt
    if not os.path.exists(src):
        # скачиваем
        data = await att.read()
        os.makedirs("out", exist_ok=True)
        with open(src, "wb") as f:
            f.write(data)

    # добываем tag (если привязывали)
    idx = _load_idx()
    vinfo = idx["videos"].get(filename, {})
    tag = vinfo.get("tag") or None

    try:
        meta = _gen_metadata_for(tag or "DANCE", src)
        meta_path = src + ".meta.json"
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        await ctx.reply(
            "📝 Метаданные сгенерированы:\n"
            f"**Title:** {meta['title']}\n"
            f"**Tags:** {', '.join(meta['tags'])}\n"
            f"**Privacy:** {meta['privacyStatus']}\n"
            f"_Сохранено:_ `{os.path.basename(meta_path)}`"
        )
    except Exception as e:
        await ctx.reply(f"⚠️ Meta error: {e}")

@bot.event
async def on_ready():
    if (logs := bot.get_channel(CH_LOGS)):
        await logs.send(f"✅ Бот запущен как **{bot.user}**. AUTO musicify = вручную по 👍/👎")
    print("Bot is ready:", bot.user)

@bot.event
async def on_message(message: discord.Message):
    # команды
    await bot.process_commands(message)

    # контекст из #prompts с [DANCE:YYYYMMDD-i]
    if message.channel.id == CH_PROMPTS and message.content:
        tag = _parse_dance_tag(message.content)
        if tag:
            low = message.content.lower()
            animals = ["cat","dog","hedgehog","squirrel","fox","raccoon","crocodile","penguin","rabbit","owl"]
            found_animal = next((a for a in animals if a in low), None)
            outfit = None
            m = re.search(r"wearing\s+([^;]+)", message.content, re.I)
            if m: outfit = m.group(1).strip()
            _set_tag_context(tag, found_animal, outfit, message.content)

    # MJ контент
    await process_mj_message(message)

@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    await process_mj_message(after)

@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    if payload.user_id == bot.user.id:
        return
    if payload.channel_id != CH_PREV:
        return


    emoji_str = str(payload.emoji)
    allowed = {"✅", "🗑️", "👍", "👎"} | META_EMOJIS
    if emoji_str not in allowed:
        return

    channel = bot.get_channel(payload.channel_id)
    if not channel: return
    try:
        msg = await channel.fetch_message(payload.message_id)
    except:
        return
    if not msg.attachments: return

    att = msg.attachments[0]
    if not att.filename.lower().endswith((".mp4",".mov",".webm",".gif")): return

    # локальная копия файла
    src = os.path.join("out", att.filename)
    if not os.path.exists(src):
        alt = os.path.join("assets", att.filename)
        if os.path.exists(alt): src = alt
    if not os.path.exists(src):
        data = await att.read()
        os.makedirs("out", exist_ok=True)
        with open(src, "wb") as f:
            f.write(data)

    # связанный tag
    idx = _load_idx()
    vinfo = idx["videos"].get(att.filename, {})
    tag = vinfo.get("tag") or _parse_dance_tag(getattr(msg, "content", "") or "")

    if emoji_str == "🗑️":
        try: await msg.delete()
        except: pass
        try:
            if os.path.exists(src): os.remove(src)
        except: pass
        await channel.send(f"🗑️ Удалено: {att.filename}")
        return

    # 👍 — собрать финал с музыкой (HQ), сохранить в out/, в чат — имя файла
    if emoji_str == "👍":
        try:
            src_path = await _resolve_preview_video_path(msg)
            dur = _safe_duration(src_path)
            target = float(os.getenv("DANCE_TARGET_SEC", str(dur))) or dur
            final_path = musicify_video_sync(src_path, out_dir="out", target_sec=target)

            # запишем в индекс, чтобы !meta взял правильный файл
            idx = _load_idx()
            v = idx["videos"].get(att.filename, {})
            v["musicified"] = os.path.basename(final_path)
            if tag: v["tag"] = tag
            idx["videos"][att.filename] = v
            _save_idx(idx)

            await channel.send(f"🎵 Musicified (saved): `{os.path.basename(final_path)}` (≈{target:.1f}s)")
        except Exception as e:
            if (log_ch := bot.get_channel(CH_LOGS)):
                await log_ch.send(f"⚠️ Musicify error (👍): {e}")
        return

    # 👎 — пересобрать с другим треком (не прикрепляем, только имя файла)
    if emoji_str == "👎":
        try:
            src_path = await _resolve_preview_video_path(msg)
            dur = _safe_duration(src_path)
            random.seed(datetime.datetime.utcnow().timestamp())  # новый выбор трека
            final_path = musicify_video_sync(src_path, out_dir="out", target_sec=dur)

            idx = _load_idx()
            v = idx["videos"].get(att.filename, {})
            v["musicified"] = os.path.basename(final_path)
            if tag: v["tag"] = tag
            idx["videos"][att.filename] = v
            _save_idx(idx)

            await channel.send(f"🔁 Re-musicified (saved): `{os.path.basename(final_path)}`")
        except Exception as e:
            if (log_ch := bot.get_channel(CH_LOGS)):
                await log_ch.send(f"⚠️ Re-musicify error: {e}")
        return

    if emoji_str in META_EMOJIS:
        try:
            vi = _load_idx()["videos"].get(att.filename, {})
            base_video = os.path.join("out", vi.get("musicified") or att.filename)
            meta = _gen_metadata_for(tag or "DANCE", base_video)
            meta_path = base_video + ".meta.json"
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
            await channel.send(
                "📝 Метаданные сгенерированы:\n"
                f"**Title:** {meta['title']}\n"
                f"**Tags:** {', '.join(meta['tags'])}\n"
                f"**Privacy:** {meta['privacyStatus']}\n"
                f"_Сохранено:_ `{os.path.basename(meta_path)}`"
            )
        except Exception as e:
            await channel.send(f"⚠️ Meta error: {e}")
        return

    if emoji_str == "✅":
        if not YT_ENABLE:
            await channel.send("⚠️ YT_ENABLE=0. Включи YouTube в .env и установи зависимости.")
            return
        try:
            idx = _load_idx()
            vi = idx["videos"].get(att.filename, {})
            base_video = os.path.join("out", vi.get("musicified") or att.filename)
            meta_path = base_video + ".meta.json"
            if os.path.exists(meta_path):
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
            else:
                meta = _gen_metadata_for(tag or "DANCE", base_video)
            url = await asyncio.to_thread(youtube_upload, base_video, meta)
            vi["youtube_url"] = url
            if tag: vi["tag"] = tag
            idx["videos"][att.filename] = vi
            _save_idx(idx)
            if (ok_ch := bot.get_channel(CH_OK)):
                await ok_ch.send(f"✅ Uploaded: {os.path.basename(base_video)}\n{url}")
            await channel.send(f"✅ Загружено: {url}")
        except Exception as e:
            await channel.send(f"⚠️ YouTube upload error: {e}")
        return

# ========= Команды =========
@bot.command()
async def ping(ctx):
    await ctx.reply("pong")

@bot.command()
async def chk(ctx):
    try:
        import imageio_ffmpeg
        await ctx.reply(f"imageio-ffmpeg OK: {imageio_ffmpeg.get_ffmpeg_exe()}")
    except Exception as e:
        await ctx.reply(f"Import error: {e}")

@bot.command()
async def catch(ctx, limit: int = 30):
    """Просканировать последние N сообщений в #mj-output и подтянуть пропущенные видео."""
    ch = bot.get_channel(CH_MJ)
    if not ch:
        return await ctx.reply("Не вижу канал #mj-output (проверь ID).")
    caught = 0
    async for msg in ch.history(limit=limit, oldest_first=False):
        if msg.author.bot:
            res = await process_mj_message(msg)
            caught += res.get("vid_saved", 0)
    await ctx.reply(f"Готово. Поймано видео: {caught} (просмотрено: {limit}).")

# ========= Старт =========
bot.run(TOKEN)
