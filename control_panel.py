# control_panel.py — простая настольная панель управления пайплайном
# Кнопки: пост 3 dance-промптов, склейка tri_glue, musicify последнего видео, генерация MJ-промпта и т.п.

import os, sys, subprocess, datetime, shutil, random, json, re, tempfile
from pathlib import Path
from dotenv import load_dotenv

# ---------- загрузка окружения ----------
ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

# где Python из venv
VENV_PY = ROOT / "venv" / "Scripts" / ("python.exe" if os.name == "nt" else "python")
PY = str(VENV_PY if VENV_PY.exists() else sys.executable)

# базовые папки
ASSETS   = ROOT / "assets"
OUT      = ROOT / "out"
BGM_DIR  = Path(os.getenv("MUSIC_DIR", "bgm"))
TRI_IN   = Path(os.getenv("TRI_IN", "tri_in"))
TRI_OUT  = Path(os.getenv("TRI_OUT", "tri_out"))

# дискорд вебхук (для постинга промптов)
PROMPTS_WEBHOOK = os.getenv("PROMPTS_WEBHOOK", "")

# ---------- ffmpeg helpers ----------
def _get_ffmpeg():
    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg as ioff
        return ioff.get_ffmpeg_exe()
    except Exception:
        return None

def _ffprobe_dur(path: str) -> float:
    ffmpeg = _get_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg не найден")
    ffprobe = ffmpeg.replace("ffmpeg", "ffprobe")
    out = subprocess.check_output(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_entries", "format=duration", path],
        text=True
    )
    return float(json.loads(out)["format"]["duration"])

def _latest_out_video() -> Path:
    OUT.mkdir(exist_ok=True)
    vids = [p for p in OUT.iterdir() if p.suffix.lower() in (".mp4", ".mov", ".webm")]
    if not vids:
        raise FileNotFoundError("В папке out/ нет видео")
    return max(vids, key=lambda p: p.stat().st_mtime)

def _pick_music(music_dir: Path) -> Path:
    if not music_dir.exists():
        raise FileNotFoundError(f"Папка музыки не найдена: {music_dir}")
    cand = [p for p in music_dir.iterdir() if p.suffix.lower() in (".mp3",".m4a",".aac",".wav",".flac",".ogg")]
    if not cand:
        raise FileNotFoundError(f"Нет аудиофайлов в {music_dir}")
    return random.choice(cand)

def musicify_video_sync(video_path: Path, music_dir: Path, target_sec: float | None = None) -> Path:
    """Заменяет аудио на зацикленный трек с fade-in/out, видео приводится к 1080x1920 yuv420p."""
    ffmpeg = _get_ffmpeg()
    assert ffmpeg, "ffmpeg не найден"
    OUT.mkdir(exist_ok=True)

    if target_sec is None or target_sec <= 0:
        try:
            target_sec = _ffprobe_dur(str(video_path))
        except Exception:
            target_sec = 10.0

    music = _pick_music(music_dir)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    aac_tmp = Path(tempfile.gettempdir()) / f"music_{ts}.aac"
    out_path = OUT / f"mix_{ts}.mp4"

    def run(cmd):
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(p.stderr.strip() or p.stdout.strip())

    # 1) Сборка аудиолоопа (ADTS AAC) — безопасно для последующего mux
    run([
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-stream_loop", "9999", "-t", f"{target_sec+3:.2f}", "-i", str(music),
        "-af", f"atrim=0:{target_sec+2:.2f},"
               f"afade=t=in:st=0:d=0.5,"
               f"afade=t=out:st={max(0.0, target_sec-1.0):.2f}:d=1,"
               f"aresample=async=1:first_pts=0",
        "-c:a", "aac", "-b:a", "192k",
        "-f", "adts", str(aac_tmp)
    ])

    # 2) Финальный mux: видео 1080x1920, стерео 48k
    run([
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-i", str(aac_tmp),
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,format=yuv420p",
        "-r", "30",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest", "-movflags", "+faststart",
        str(out_path)
    ])

    try:
        aac_tmp.unlink(missing_ok=True)
    except Exception:
        pass
    return out_path

# ---------- MJ prompt из анекдота ----------
ULTRA_STYLE = (
    "ultra realistic, photoreal, lifelike fur/skin, studio key light + soft rim light, "
    "shallow DOF (85mm f/1.8), subtle film grain, clean background, storytelling details"
)

SCENE_RULES = [
    (["доктор","врач","поликли","больниц"], "doctor office, daytime fluorescent", "doctor and patient", "awkward witty"),
    (["бар","кафе","официант","ресторан"], "cozy bar, warm tungsten lights", "two friends at a bar", "mischievous lively"),
    (["офис","начальник","совещ"], "modern office interior", "boss and employee", "deadpan corporate"),
    (["жена","муж","квартира","диван"], "home living room, evening lamp", "couple at home", "wholesome playful"),
]

def infer_scene(joke_ru: str):
    j = joke_ru.lower().replace("ё","е")
    for keys, setting, chars, mood in SCENE_RULES:
        if any(k in j for k in keys):
            return setting, chars, mood
    return "cozy interior", "two people", "witty playful"

def mj_prompt_from_joke(joke_ru: str) -> str:
    setting, chars, mood = infer_scene(joke_ru)
    base = " ".join(joke_ru.strip().split())
    scene = (
        f'A single photoreal cinematic still conveying the humor (no text): "{base}". '
        f"Setting: {setting}; characters: {chars}; mood: {mood}. {ULTRA_STYLE}"
    )
    tail = "--ar 9:16 --style raw --v 7 --s 40 --no cartoon, illustration, 3d, pixar, anime, clay, doll, toy, lineart, comic, smooth airbrushed skin, big eyes, text, watermark, logo, subtitles, speech bubble"
    return f"{scene} {tail}"

# ---------- discord webhook post ----------
def post_to_webhook(content: str):
    if not PROMPTS_WEBHOOK:
        raise RuntimeError("PROMPTS_WEBHOOK не задан в .env")
    try:
        import requests
        r = requests.post(PROMPTS_WEBHOOK, json={"content": content}, timeout=20)
        r.raise_for_status()
    except Exception as e:
        # аккуратный fallback без requests
        import urllib.request, urllib.error, json as _json
        req = urllib.request.Request(PROMPTS_WEBHOOK, data=_json.dumps({"content": content}).encode("utf-8"),
                                     headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"Webhook HTTP {resp.status}")

# ---------- Tk GUI ----------
import tkinter as tk
from tkinter import messagebox, filedialog

def run_dance_prompts():
    try:
        script = ROOT / "dance_daily.py"
        if not script.exists():
            raise FileNotFoundError("dance_daily.py не найден рядом с панелью")
        subprocess.Popen([PY, str(script)], cwd=str(ROOT))
        log("Отправляю 3 dance-prompts (см. #prompts)…")
    except Exception as e:
        messagebox.showerror("Ошибка", str(e))

def run_triglue(setnum: int):
    try:
        script = ROOT / "tri_glue.py"
        if not script.exists():
            raise FileNotFoundError("tri_glue.py не найден рядом с панелью")

        # preflight: проверим входные 3 файла
        date_str = datetime.date.today().strftime("%Y-%m-%d")
        in_dir = (TRI_IN / date_str / str(setnum)).resolve()
        need = [in_dir / "1.mp4", in_dir / "2.mp4", in_dir / "3.mp4"]
        missing = [str(p) for p in need if not p.exists()]
        if missing:
            messagebox.showerror("Нет исходников",
                                 "Не найдены файлы:\n" + "\n".join(missing) +
                                 f"\n\nОжидаем папку: {in_dir}")
            return

        # запускаем и ловим вывод
        cmd = [PY, str(script), "--today", "--set", str(setnum)]
        p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)

        if p.stdout.strip():
            log(p.stdout.strip())
        if p.returncode != 0:
            err = p.stderr.strip() or p.stdout.strip() or f"exit {p.returncode}"
            log(f"[tri_glue set {setnum}] ERROR:\n{err}")
            messagebox.showerror("tri_glue ошибка", err)
            return

        log(f"tri_glue set {setnum}: OK → смотри {TRI_OUT}")
        # по желанию — открыть папку выхода:
        # open_folder(TRI_OUT)

    except Exception as e:
        messagebox.showerror("Ошибка", str(e))


def do_musicify(last=True):
    try:
        vid = _latest_out_video() if last else Path(filedialog.askopenfilename(
            title="Выбери видео", filetypes=[("Video","*.mp4;*.mov;*.webm")]))
        if not vid or (not last and not vid.exists()):
            return
        outp = musicify_video_sync(vid, BGM_DIR, None)
        log(f"Musicified:\n{outp}")
        messagebox.showinfo("Готово", f"Сохранено:\n{outp}")
    except Exception as e:
        messagebox.showerror("Musicify error", str(e))

def do_remusicify():
    try:
        random.seed(datetime.datetime.utcnow().timestamp())
        vid = _latest_out_video()
        outp = musicify_video_sync(vid, BGM_DIR, None)
        log(f"Re-musicified:\n{outp}")
        messagebox.showinfo("Готово", f"Сохранено:\n{outp}")
    except Exception as e:
        messagebox.showerror("Ошибка", str(e))

def make_joke_prompt():
    txt = txt_joke.get("1.0", "end").strip()
    if not txt:
        messagebox.showwarning("Пусто", "Вставь текст анекдота")
        return
    prompt = mj_prompt_from_joke(txt)
    # показать и в буфер обмена
    txt_out.config(state="normal"); txt_out.delete("1.0","end"); txt_out.insert("1.0", prompt); txt_out.config(state="disabled")
    root.clipboard_clear(); root.clipboard_append(prompt); root.update()
    log("Промпт сгенерирован и скопирован в буфер")

def send_prompt_webhook():
    p = txt_out.get("1.0","end").strip()
    if not p:
        messagebox.showwarning("Пусто", "Сначала сгенерируй промпт")
        return
    try:
        post_to_webhook(f"**MJ Prompt:**\n```\n{p}\n```")
        log("Отправлено в #prompts через webhook")
    except Exception as e:
        messagebox.showerror("Webhook error", str(e))

def open_folder(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])

def log(s: str):
    txt_log.config(state="normal")
    txt_log.insert("end", f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {s}\n")
    txt_log.see("end")
    txt_log.config(state="disabled")

# ---------------- UI ----------------
root = tk.Tk()
root.title("Shorts Factory — Control Panel")
root.geometry("940x640")

frm_top = tk.Frame(root); frm_top.pack(fill="x", padx=10, pady=8)

tk.Button(frm_top, text="3 Dance-prompts → #prompts", width=28, command=run_dance_prompts).pack(side="left", padx=4)
tk.Button(frm_top, text="tri_glue: Set 1", command=lambda: run_triglue(1)).pack(side="left", padx=4)
tk.Button(frm_top, text="Set 2", command=lambda: run_triglue(2)).pack(side="left", padx=4)
tk.Button(frm_top, text="Set 3", command=lambda: run_triglue(3)).pack(side="left", padx=4)
tk.Button(frm_top, text="Musicify LAST", command=lambda: do_musicify(True)).pack(side="left", padx=12)
tk.Button(frm_top, text="Re-musicify LAST", command=do_remusicify).pack(side="left", padx=4)

frm_mid = tk.Frame(root); frm_mid.pack(fill="x", padx=10, pady=6)
tk.Button(frm_mid, text="Открыть assets", command=lambda: open_folder(ASSETS)).pack(side="left", padx=4)
tk.Button(frm_mid, text="Открыть out", command=lambda: open_folder(OUT)).pack(side="left", padx=4)
tk.Button(frm_mid, text="Открыть bgm", command=lambda: open_folder(BGM_DIR)).pack(side="left", padx=4)
tk.Button(frm_mid, text="Открыть tri_in", command=lambda: open_folder(TRI_IN)).pack(side="left", padx=12)
tk.Button(frm_mid, text="Открыть tri_out", command=lambda: open_folder(TRI_OUT)).pack(side="left", padx=4)

frm_split = tk.Frame(root); frm_split.pack(fill="both", expand=True, padx=10, pady=6)

# Левая колонка — анекдот -> промпт
frm_left = tk.LabelFrame(frm_split, text="MJ prompt из анекдота"); frm_left.pack(side="left", fill="both", expand=True, padx=6, pady=4)
tk.Label(frm_left, text="Анекдот (RU):").pack(anchor="w")
txt_joke = tk.Text(frm_left, height=6); txt_joke.pack(fill="x", padx=4, pady=4)
tk.Button(frm_left, text="Сгенерировать промпт (копировать в буфер)", command=make_joke_prompt).pack(anchor="w", padx=4, pady=4)
tk.Label(frm_left, text="Промпт:").pack(anchor="w")
txt_out = tk.Text(frm_left, height=8, state="disabled"); txt_out.pack(fill="both", expand=True, padx=4, pady=4)
tk.Button(frm_left, text="Отправить промпт в #prompts (webhook)", command=send_prompt_webhook).pack(anchor="e", padx=4, pady=4)

# Правая колонка — лог
frm_right = tk.LabelFrame(frm_split, text="Лог"); frm_right.pack(side="left", fill="both", expand=True, padx=6, pady=4)
txt_log = tk.Text(frm_right, state="disabled"); txt_log.pack(fill="both", expand=True, padx=4, pady=4)

log("Панель запущена. Убедись, что .env заполнен и ffmpeg доступен.")
root.mainloop()
