# tri_glue.py — склейка 3-х видео с плавными переходами + музыка (MP4 1080x1920@30)
# Структура папок:
#   tri_in/
#     YYYY-MM-DD/
#       1/  -> 1.mp4 2.mp4 3.mp4
#       2/  -> 1.mp4 2.mp4 3.mp4
#       3/  -> 1.mp4 2.mp4 3.mp4
# Результат:
#   tri_out/YYYY-MM-DD/tri_YYYYmmdd_HHMMSS.mp4
#
# Примеры:
#   python tri_glue.py --today --set 1
#   python tri_glue.py --date 2025-09-27 --all
#
# Требуется ffmpeg/ffprobe в PATH (или imageio-ffmpeg в виртуальном окружении).

import os, sys, argparse, subprocess, json, datetime, random, math, tempfile, re, shutil
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

TRI_IN    = Path(os.getenv("TRI_IN" , "tri_in")).resolve()
TRI_OUT   = Path(os.getenv("TRI_OUT", "tri_out")).resolve()
MUSIC_DIR = Path(os.getenv("MUSIC_DIR", "bgm")).resolve()
FPS       = int(os.getenv("TRI_FPS", "30"))
TRANS_D   = float(os.getenv("TRI_TRANS_D", "0.6"))   # длительность перехода
V_PRESET  = os.getenv("TRI_PRESET", "medium")
A_BR      = os.getenv("TRI_ABR", "192k")

def _get_ffmpeg():
    try:
        import imageio_ffmpeg as ioff
    except Exception:
        ioff = None
    return shutil.which("ffmpeg") or (ioff.get_ffmpeg_exe() if ioff else None)

def _ffprobe_duration_seconds(path: str) -> float:
    ffmpeg = _get_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg не найден")
    ffprobe = ffmpeg.replace("ffmpeg", "ffprobe")
    out = subprocess.check_output(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_entries", "format=duration", path],
        text=True
    )
    return float(json.loads(out)["format"]["duration"])

def _pick_music(music_dir: str) -> str:
    music_dir = str(music_dir)
    files = []
    if os.path.isdir(music_dir):
        for n in os.listdir(music_dir):
            if n.lower().endswith((".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg")):
                files.append(os.path.join(music_dir, n))
    if not files:
        raise RuntimeError(f"В {music_dir} нет аудиофайлов")
    # легкая рандомизация, чтобы треки отличались
    random.seed(datetime.datetime.utcnow().timestamp())
    return random.choice(files)

def _pick_slot_video(in_dir: str, slot: int) -> str:
    """
    Возвращает путь к ролику для слота 1/2/3.
    Сначала пытается {slot}.mp4, потом {slot}.* (mov/webm/mkv/gif),
    потом — первый попавшийся видеофайл в папке.
    """
    # 1) строго {slot}.mp4
    preferred = os.path.join(in_dir, f"{slot}.mp4")
    if os.path.exists(preferred):
        return preferred

    # 2) {slot}.<допустимое расширение> или {slot}-*.*
    exts = (".mp4", ".mov", ".webm", ".mkv", ".gif")
    for name in sorted(os.listdir(in_dir)):
        low = name.lower()
        if any(low.endswith(ext) for ext in exts) and (low.startswith(f"{slot}.") or low.startswith(f"{slot}-")):
            return os.path.join(in_dir, name)

    # 3) первый попавшийся видеофайл
    for name in sorted(os.listdir(in_dir)):
        low = name.lower()
        if any(low.endswith(ext) for ext in exts):
            return os.path.join(in_dir, name)

    raise FileNotFoundError(f"Не найден видеофайл для слота {slot} в {in_dir}")


# ---- основная склейка ----
def glue_three_with_music(in_dir: str, out_dir: str, music_dir: str, cross: float = 0.6, set_num: int | None = None) -> str:
    """
    Склеивает 1.mp4+2.mp4+3.mp4 с кроссфейдами и музыкой (луп по итоговой длительности).
    Приводит к 1080x1920, CFR=FPS, yuv420p. Возвращает путь к итоговому mp4.
    """
    ffmpeg = _get_ffmpeg()
    assert ffmpeg, "ffmpeg не найден"

    v1 = _pick_slot_video(in_dir, 1)
    v2 = _pick_slot_video(in_dir, 2)
    v3 = _pick_slot_video(in_dir, 3)

    # Длительности исходников (приблизительно; нормализация по fps/размеру не сильно меняет)
    d1 = _ffprobe_duration_seconds(v1)
    d2 = _ffprobe_duration_seconds(v2)
    d3 = _ffprobe_duration_seconds(v3)

    min_need = cross + 0.2  # клип должен быть чуть длиннее перехода
    for name, dur in [("1", d1), ("2", d2), ("3", d3)]:
        if dur < min_need:
            raise RuntimeError(f"Клип {name} слишком короткий ({dur:.2f}s) для кроссфейда {cross}s")


    # Безопасные смещения для xfade
    cross = max(0.2, float(cross))
    off12 = max(0.01, d1 - cross)
    # Второй xfade накладывается на результат первого:
    # длительность v01 = d1 + d2 - cross → старт второго перехода в конце v01 минус cross:
    off23 = max(0.01, d1 + d2 - 2 * cross)
    total = max(0.2, d1 + d2 + d3 - 2 * cross)

    music = _pick_music(music_dir)

    os.makedirs(out_dir, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    suffix = f"_set{set_num}" if set_num is not None else ""
    out_path = os.path.join(out_dir, f"tri{suffix}_{ts}.mp4")

    # Нормализация видео: 1080x1920, fps, yuv420p, square pixels
    vnorm = (
        f"scale=1080:1920:force_original_aspect_ratio=increase,"
        f"crop=1080:1920,fps={FPS},format=yuv420p,setsar=1,setpts=PTS-STARTPTS"
    )

    # filter_complex:
    #  - нормализуем 3 видео потоками [v0],[v1],[v2]
    #  - xfade #1 между [v0] и [v1]
    #  - xfade #2 между промежуточным и [v2]
    #  - музыка: внешним -stream_loop; трим до total, плавные Fade In/Out, ресемпл
    fc = (
        f"[0:v]{vnorm}[v0];"
        f"[1:v]{vnorm}[v1];"
        f"[2:v]{vnorm}[v2];"
        f"[v0][v1]xfade=transition=fade:duration={cross}:offset={off12}[v01];"
        f"[v01][v2]xfade=transition=fade:duration={cross}:offset={off23}[vout];"
        f"[3:a]atrim=0:{total:.3f},"
        f"afade=t=in:st=0:d=0.5,afade=t=out:st={max(0.0, total-1.0):.3f}:d=1,"
        f"aresample=async=1:first_pts=0,pan=stereo|c0=c0|c1=c1,volume=1.0[aout]"
    )

    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        # входы: 3 видео + музыка (музыку лупим «внешним» ключом; длина с запасом)
        "-i", v1, "-i", v2, "-i", v3,
        "-stream_loop", "9999", "-t", f"{total+3:.2f}", "-i", music,
        "-filter_complex", fc,
        "-map", "[vout]", "-map", "[aout]",
        "-r", str(FPS),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", V_PRESET,
        "-c:a", "aac", "-b:a", A_BR,
        "-shortest", "-movflags", "+faststart",
        out_path
    ]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or p.stdout.strip())

    return out_path

# ---- алиас на всякий случай (совместимость с прежними вызовами) ----
def glue_three(in_dir: str, out_dir: str, music_dir: str, cross: float = 0.6):
    return glue_three_with_music(in_dir, out_dir, music_dir, cross)

# ---- удобная обёртка: дата + номер набора ----
def glue_for(date_str: str, set_num: int) -> str:
    """
    date_str: 'YYYY-MM-DD'
    set_num : 1 | 2 | 3
    Формирует пути tri_in/<date>/<set_num>/ и tri_out/<date>/, затем вызывает склейку.
    """
    in_dir  = (TRI_IN  / date_str / str(set_num))
    out_dir = (TRI_OUT / date_str)
    out_dir.mkdir(parents=True, exist_ok=True)
    return glue_three_with_music(str(in_dir), str(out_dir), str(MUSIC_DIR), cross=TRANS_D, set_num=set_num)

def main():
    ap = argparse.ArgumentParser(description="Glue 3 vertical videos with crossfades + music")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--date", help="YYYY-MM-DD")
    g.add_argument("--today", action="store_true", help="use today date")
    ap.add_argument("--set", type=int, choices=[1, 2, 3], help="which set (1..3)")
    ap.add_argument("--all", action="store_true", help="build all sets 1..3")
    args = ap.parse_args()

    date_str = args.date or datetime.date.today().strftime("%Y-%m-%d")
    sets = [1, 2, 3] if args.all else [args.set]
    if sets == [None]:
        print("Укажи --set 1..3 или --all", file=sys.stderr)
        sys.exit(2)

    built = []
    for s in sets:
        try:
            outp = glue_for(date_str, s)
            print(f"[OK] {outp}")
            built.append(outp)
        except Exception as e:
            print(f"[ERR] set {s}: {e}", file=sys.stderr)

    if not built:
        sys.exit(1)

if __name__ == "__main__":
    main()
