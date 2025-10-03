# tri_panel.py — неоморфная панель управления склейкой (Flask) + выбор YouTube канала
import os, sys, subprocess, datetime, json, threading, webbrowser, pickle
import re
from pathlib import Path
from dotenv import load_dotenv
from flask import Flask, request, jsonify, Response

load_dotenv()

ROOT = Path(__file__).resolve().parent
TRI_IN    = Path(os.getenv("TRI_IN" , "tri_in")).resolve()
TRI_OUT   = Path(os.getenv("TRI_OUT", "tri_out")).resolve()
PY_EXE    = Path(os.getenv("PY_EXE" , sys.executable)).resolve()
GLUE_PY   = Path(os.getenv("GLUE_PY", ROOT / "tri_glue.py")).resolve()
HOST      = os.getenv("PANEL_HOST", "127.0.0.1")
PORT      = int(os.getenv("PANEL_PORT", "7860"))

# YouTube (включать только если настроишь OAuth)
YT_ENABLE          = os.getenv("YT_ENABLE", "0") == "1"
YT_CLIENT_SECRETS  = os.getenv("YT_CLIENT_SECRETS", "client_secret.json")
YT_PRIVACY         = os.getenv("YT_PRIVACY", "unlisted")  # public | unlisted | private
YT_CATEGORY        = os.getenv("YT_CATEGORY", "24")       # 24 = Entertainment
YT_TOKENS_DIR      = Path(os.getenv("YT_TOKENS_DIR", ".")).resolve()
YT_TOKEN_CHOICE_TXT= ROOT / "yt_token_choice.txt"  # сюда сохраняем текущий выбор токена

app = Flask(__name__)

UPLOAD_INDEX = Path("uploaded_index.json")
def _load_uploaded():
    if UPLOAD_INDEX.exists():
        try:
            return json.loads(UPLOAD_INDEX.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"by_path": {}, "recent": []}

def _save_uploaded(d):
    UPLOAD_INDEX.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------- helpers ----------
def _today_str():
    return datetime.date.today().strftime("%Y-%m-%d")

def _tri_out_day(date_str: str) -> Path:
    return (TRI_OUT / date_str)

def _pick_set_video(date_str: str, set_no: int) -> Path:
    """
    Ищет самый свежий MP4 только для данного сета в tri_out/<date>.
    Без фолбэка на tri_*.mp4, чтобы не путать сеты.
    """
    base = (TRI_OUT / date_str)
    if not base.exists():
        raise FileNotFoundError(f"Папка не найдена: {base}")

    pats = list(base.glob(f"tri_set{set_no}_*.mp4"))
    if pats:
        return max(pats, key=lambda p: p.stat().st_mtime)

    raise FileNotFoundError(
        f"Нет итоговых файлов для set {set_no} в {base}. "
        f"Сначала собери его кнопкой Glue (или CLI: --set {set_no})."
    )


def _get_ffmpeg():
    try:
        import imageio_ffmpeg as ioff
    except Exception:
        ioff = None
    import shutil as _sh
    return _sh.which("ffmpeg") or (ioff.get_ffmpeg_exe() if ioff else None)

def _ffprobe_dur(path: Path) -> float:
    ffmpeg = _get_ffmpeg()
    if not ffmpeg:
        return 0.0
    ffprobe = ffmpeg.replace("ffmpeg", "ffprobe")
    try:
        out = subprocess.check_output(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_entries", "format=duration", str(path)],
            text=True
        )
        return float(json.loads(out)["format"]["duration"])
    except Exception:
        return 0.0

def _build_meta_default(video_path: Path) -> dict:
    """Базовые англ. метаданные — универсально для shorts mashup."""
    dur = int(round(_ffprobe_dur(video_path)))
    title = f"Dynamic Shorts Mashup | {dur}s #Shorts"
    desc = (
        "Quick three-clip mashup with smooth transitions and beat-matched music.\n"
        "Comment which moment you liked most!\n\n"
        "#shorts #edit #transition #beat #mashup #viral #trending"
    )
    tags = [
        "shorts","viral","trending","edit","video","transition","smooth transitions",
        "beat","music","mashup","vertical video","1080x1920","fun","cool","aesthetic"
    ]
    return {
        "title": title[:95],
        "description": desc,
        "tags": tags,
        "categoryId": YT_CATEGORY,
        "privacyStatus": YT_PRIVACY,
        "selfDeclaredMadeForKids": False
    }

def _meta_path_for(video_path: Path) -> Path:
    return video_path.with_suffix(video_path.suffix + ".meta.json")

def today_folder(base: Path) -> Path:
    d = datetime.date.today().strftime("%Y-%m-%d")
    return base / d

def files_present(d: Path, i: int) -> list[bool]:
    slot = d / str(i)
    return [(slot / "1.mp4").exists(), (slot / "2.mp4").exists(), (slot / "3.mp4").exists()]

def open_folder(p: Path):
    try:
        if os.name == "nt":
            os.startfile(p)  # type: ignore
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
        return True, None
    except Exception as e:
        return False, str(e)

def run_glue_cli(args: list[str]) -> tuple[int,str,str]:
    cmd = [str(PY_EXE), str(GLUE_PY)] + args
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr

# ---------- YouTube token management ----------
def _list_tokens():
    """Ищем все token_*.json в корне проекта и в YT_TOKENS_DIR."""
    cands = []
    for base in {ROOT, YT_TOKENS_DIR}:
        for p in base.glob("token*.json"):
            cands.append(p.resolve())
    # без дублей
    uniq = []
    seen = set()
    for p in cands:
        if p not in seen:
            uniq.append(p)
            seen.add(p)
    return uniq

def _read_token_choice() -> Path|None:
    if YT_TOKEN_CHOICE_TXT.exists():
        try:
            p = Path(YT_TOKEN_CHOICE_TXT.read_text(encoding="utf-8").strip())
            return p if p.exists() else None
        except Exception:
            return None
    return None

def _write_token_choice(p: Path):
    YT_TOKEN_CHOICE_TXT.write_text(str(p), encoding="utf-8")

def _active_token_or_default() -> Path|None:
    """Возвращает выбранный токен или первый из списка."""
    chosen = _read_token_choice()
    if chosen and chosen.exists():
        return chosen
    toks = _list_tokens()
    return toks[0] if toks else None

# ---------- YouTube API ----------
def _yt_build_service(token_file: Path):
    from googleapiclient.discovery import build
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request

    SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
    creds = None
    if token_file.exists():
        try:
            with open(token_file, "rb") as f:
                creds = pickle.load(f)
        except Exception:
            creds = None
    if not creds or not getattr(creds, "valid", False):
        if creds and getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
            creds.refresh(Request())
        else:
            # первичная авторизация под client_secret
            flow = InstalledAppFlow.from_client_secrets_file(YT_CLIENT_SECRETS, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(token_file, "wb") as f:
            pickle.dump(creds, f)
    return build("youtube", "v3", credentials=creds)

def _yt_upload(video_path: Path, meta: dict, token_file: Path) -> str:
    from googleapiclient.http import MediaFileUpload
    yt = _yt_build_service(token_file)
    body = {
        "snippet": {
            "title": meta["title"],
            "description": meta["description"],
            "tags": meta.get("tags", []),
            "categoryId": meta.get("categoryId", "24")
        },
        "status": {
            "privacyStatus": meta.get("privacyStatus", "unlisted"),
            "selfDeclaredMadeForKids": meta.get("selfDeclaredMadeForKids", False)
        }
    }
    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
    return f"https://youtu.be/{resp['id']}"

def _yt_whoami(token_file: Path):
    yt = _yt_build_service(token_file)
    resp = yt.channels().list(part="snippet,statistics", mine=True).execute()
    item = (resp.get("items") or [{}])[0]
    snip = item.get("snippet", {})
    return {
        "title": snip.get("title"),
        "description": snip.get("description"),
        "customUrl": snip.get("customUrl"),
        "country": snip.get("country"),
    }

# ---------- HTML ----------
@app.get("/")
def index():
    # обычная строка (НЕ f-строка), чтобы не ломались {{ }}
    html = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Shorts Factory — Tri Glue</title>
<style>
:root{
  --bg:#eef3f1; --card:#f6f9f8; --text:#303446; --muted:#6b7280;
  --mint-500:#79dcc6; --mint-600:#5fc9b3; --mint-700:#4ab19c;
  --lilac:#9b8cf0; --lilac-2:#7f73dc; --radius:22px;
  --shadow-up: -6px -6px 14px rgba(255,255,255,0.9);
  --shadow-down:  8px  8px 16px rgba(140,167,160,0.35);
  --mint-shadow: 0 8px 18px rgba(121, 220, 198, .35), 0 2px 6px rgba(15,40,35,.12);
}
* { box-sizing: border-box; font-family: Inter, system-ui, -apple-system, Segoe UI, Roboto, 'Helvetica Neue', Arial; }
body { margin:0; background:var(--bg); color:var(--text); }
.container { max-width:1100px; margin:24px auto; padding:0 16px; }
.header { display:flex; align-items:center; justify-content:space-between; padding:18px 22px; border-radius:28px;
          background:var(--card); box-shadow:var(--shadow-up), var(--shadow-down); }
.title { font-size:28px; font-weight:800; }
.subtitle { color:var(--muted); font-weight:600; }
.header-right { display:flex; gap:12px; align-items:center; }
select, .pill { height:40px; border-radius:14px; padding:0 12px; border:1px solid rgba(0,0,0,.06); background:#fff; font-weight:700; }
.btn{ display:inline-flex; align-items:center; justify-content:center; gap:.5rem; height:44px; padding:0 18px;
      border:none; border-radius:16px; font-weight:800; letter-spacing:.2px; cursor:pointer; transition:.15s;
      box-shadow: 0 6px 14px rgba(0,0,0,.08); }
.btn-ghost{ background:linear-gradient(180deg,#f7faf9,#eef4f1); color:#3a3f4d; box-shadow:inset var(--shadow-up), inset var(--shadow-down);}
.btn-mint{ color:#06332b; background:linear-gradient(180deg, var(--mint-500), var(--mint-700)); box-shadow:var(--mint-shadow); border:1px solid rgba(255,255,255,.35);}
.btn-primary{ color:#fff; background:linear-gradient(180deg, var(--lilac), var(--lilac-2)); box-shadow: 4px 6px 12px rgba(123,105,235,.32), inset 0 1px 0 rgba(255,255,255,.35);}
.row { display:grid; grid-template-columns:1.1fr .9fr; gap:24px; margin-top:22px; }
.card { background:var(--card); border-radius:22px; box-shadow:var(--shadow-up), var(--shadow-down); padding:22px; }
.set { display:flex; align-items:center; justify-content:space-between; padding:16px 18px; margin-bottom:16px; border-radius:16px;
       background:linear-gradient(180deg,#f9fbfa,#eef5f2); box-shadow:inset var(--shadow-up), inset var(--shadow-down); }
.set h3{ margin:0; font-size:20px; }
.badge{ background:linear-gradient(180deg,#d7f3ea,#bfe9dd); color:#235e4b; padding:8px 12px; border-radius:14px; font-weight:800;
        box-shadow:inset var(--shadow-up), inset var(--shadow-down); }
.actions .btn{ width:100%; margin-bottom:14px; }
.log { min-height:160px; background:linear-gradient(180deg,#f9fbfa,#eef5f2); border-radius:16px; padding:14px; white-space:pre-wrap; overflow:auto;
       box-shadow:inset var(--shadow-up), inset var(--shadow-down); color:#445; }
.footer { margin-top:18px; text-align:center; color:var(--muted); font-size:12px; }
.info { font-size:12px; color:#666; margin-left:6px; }
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div>
      <div class="title">Shorts Factory</div>
      <div class="subtitle"><span id="clock"></span></div>
    </div>
    <div class="header-right">
      <button class="btn btn-ghost" onclick="openDir('in')">Open tri_in</button>
      <button class="btn btn-mint"  onclick="openDir('out')">Open tri_out</button>
      <span class="pill">Target channel:</span>
      <select id="tokenSelect" onchange="setToken()"></select>
      <button class="btn btn-primary" onclick="whoami()">Who am I?</button>
    </div>
  </div>

  <div class="row">
    <div class="card">
      <h2 style="margin:0 0 8px 2px;">Today’s sets (tri_in)</h2>
      <div id="sets"></div>
    </div>
    <div class="card">
      <h2 style="margin:0 0 8px 2px;">Actions</h2>
      <div class="actions">
        <button class="btn btn-primary" onclick="glueAll()">Glue all (1→2→3)</button>
        <button class="btn btn-mint" onclick="refresh()">Refresh status</button>
        <button class="btn btn-ghost" onclick="genMeta(1)">Meta for set 1</button>
        <button class="btn btn-ghost" onclick="genMeta(2)">Meta for set 2</button>
        <button class="btn btn-ghost" onclick="genMeta(3)">Meta for set 3</button>
        <button class="btn btn-primary" onclick="ytUpload(1)">YouTube set 1</button>
        <button class="btn btn-primary" onclick="ytUpload(2)">YouTube set 2</button>
        <button class="btn btn-primary" onclick="ytUpload(3)">YouTube set 3</button>
        <div class="info">YouTube upload uses selected token (Target channel)</div>
      </div>
      <h3 style="margin:14px 2px 8px;">Log</h3>
      <div id="log" class="log"></div>
    </div>
  </div>

  <div class="footer">Neumorphic UI · lilac & mint · v2</div>
</div>

<script>
function pad(n){return ('0'+n).slice(-2)}
function tick() {
  const d = new Date();
  document.getElementById('clock').textContent =
    d.toLocaleDateString('en-US', {weekday:'long', day:'2-digit', month:'short', year:'numeric'}) +
    ' · ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
}
setInterval(tick, 1000); tick();

function log(msg) {
  const el = document.getElementById('log');
  el.textContent += msg + "\\n";
  el.scrollTop = el.scrollHeight;
}
async function fetchJSON(url, opt={}) {
  const r = await fetch(url, opt);
  return await r.json();
}

async function loadTokens(){
  const j = await fetchJSON('/api/tokens');
  const sel = document.getElementById('tokenSelect');
  sel.innerHTML = '';
  j.tokens.forEach(t => {
    const opt = document.createElement('option');
    opt.value = t.path; opt.textContent = t.name + (t.active ? ' (active)' : '');
    if(t.active) opt.selected = true;
    sel.appendChild(opt);
  });
  if(j.tokens.length===0){
    const opt = document.createElement('option');
    opt.textContent = 'No token files found'; sel.appendChild(opt);
  }
}
async function setToken(){
  const val = document.getElementById('tokenSelect').value;
  const j = await fetchJSON('/api/set_token?path='+encodeURIComponent(val));
  if(j.ok){ log('✔ Token selected: '+j.path); loadTokens(); }
  else { log('✖ '+j.error); }
}
async function whoami(){
  const j = await fetchJSON('/api/whoami');
  if(j.ok){ log('YouTube channel: '+j.info.title+'  ('+(j.info.customUrl||'no url')+')'); }
  else { log('✖ whoami: '+j.error); }
}

async function refresh() {
  const j = await fetchJSON('/api/status');
  const root = document.getElementById('sets');
  root.innerHTML = '';
  [1,2,3].forEach(i => {
    const st = j['set'+i];
    const ok = st.present.filter(x=>x).length;
    const row = document.createElement('div');
    row.className = 'set';
    row.innerHTML = `
      <div>
        <h3>Set ${i}</h3>
        <small>Ready files: ${ok} / 3</small>
      </div>
      <div style="display:flex;gap:10px;align-items:center;">
        <span class="badge">${st.present.map((x,idx)=> x ? (idx+1) : '·').join(' ')}</span>
        <button class="btn btn-primary">Glue</button>
        <button class="btn btn-mint">Open</button>
      </div>`;
    row.querySelectorAll('button')[0].onclick = ()=> glueOne(i);
    row.querySelectorAll('button')[1].onclick = ()=> openSlot(i);
    root.appendChild(row);
  });
  log('Statuses refreshed.');
}

async function openDir(which) {
  const j = await fetchJSON('/api/open?dir='+which);
  if(!j.ok) log('⚠️ ' + j.err); else log('Opened folder: ' + which);
}
async function openSlot(i) {
  const j = await fetchJSON('/api/open_slot?set='+i);
  if(!j.ok) log('⚠️ ' + j.err); else log('Opened set folder ' + i);
}
async function glueOne(i) {
  log('▶ Glue set '+i+'…');
  const j = await fetchJSON('/api/glue?set='+i);
  if (j.ok) log('✅ ' + j.msg);
  else     log('❌ ' + j.err);
}
async function glueAll() {
  log('▶ Glue all sets…');
  const j = await fetchJSON('/api/glue_all');
  if (j.ok) log('✅ ' + j.msg); else log('❌ ' + j.err);
}
async function genMeta(i){
  log('📝 Generate meta for set '+i+'…');
  const j = await fetchJSON('/api/meta?set='+i);
  if(j.ok) log('✅ meta saved: '+j.meta);
  else log('❌ '+j.error);
}
async function ytUpload(i){
  log('⤴ Upload to YouTube (set '+i+')…');
  const j = await fetchJSON('/api/youtube?set='+i);
  if(j.ok) log('✅ uploaded: '+j.url);
  else log('❌ '+j.error);
}

// init
loadTokens();
refresh();
</script>
</body>
</html>"""
    return Response(html, mimetype="text/html")

# ---------- API ----------
@app.get("/api/status")
def api_status():
    d = today_folder(TRI_IN)
    data = {}
    for i in (1,2,3):
        present = files_present(d, i)
        data[f"set{i}"] = {"present": present}
    return jsonify(data)

@app.get("/api/open")
def api_open():
    which = request.args.get("dir","in")
    p = TRI_IN if which=="in" else TRI_OUT
    ok, err = open_folder(today_folder(p) if which=="in" else p)
    return jsonify({"ok": ok, "err": err})

@app.get("/api/open_slot")
def api_open_slot():
    try:
        i = int(request.args.get("set","1"))
        p = today_folder(TRI_IN) / str(i)
        p.mkdir(parents=True, exist_ok=True)
        ok, err = open_folder(p)
        return jsonify({"ok": ok, "err": err})
    except Exception as e:
        return jsonify({"ok": False, "err": str(e)})

@app.get("/api/glue")
def api_glue():
    try:
        i = int(request.args.get("set","1"))
        code,out,err = run_glue_cli(["--today","--set",str(i)])
        if code==0:
            return jsonify({"ok": True, "msg": out.strip() or f"set {i} done."})
        return jsonify({"ok": False, "err": (err or out).strip()})
    except Exception as e:
        return jsonify({"ok": False, "err": str(e)})

@app.get("/api/glue_all")
def api_glue_all():
    code,out,err = run_glue_cli(["--today","--all"])
    if code==0: return jsonify({"ok": True, "msg": out.strip() or "Done."})
    return jsonify({"ok": False, "err": (err or out).strip()})

# --- Meta
@app.get("/api/meta")
def api_meta():
    try:
        date_str = request.args.get("date") or _today_str()
        set_no  = int(request.args.get("set","1"))
        video   = _pick_set_video(date_str, set_no)
        meta_p  = _meta_path_for(video)

        meta = _build_meta_default(video)
        meta_p.parent.mkdir(parents=True, exist_ok=True)
        with open(meta_p, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        return jsonify({"ok": True, "video": str(video), "meta": str(meta_p), "data": meta})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})

# --- Tokens list / choose / whoami
@app.get("/api/tokens")
def api_tokens():
    toks = _list_tokens()
    active = _active_token_or_default()
    return jsonify({
        "tokens": [{"name": t.name, "path": str(t), "active": (active and t.samefile(active))} for t in toks]
    })

@app.get("/api/set_token")
def api_set_token():
    try:
        p = Path(request.args.get("path",""))
        if not p.exists():
            return jsonify({"ok": False, "error": "File not found"})
        _write_token_choice(p.resolve())
        return jsonify({"ok": True, "path": str(p.resolve())})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})

@app.get("/api/whoami")
def api_whoami():
    try:
        if not YT_ENABLE:
            return jsonify({"ok": False, "error": "YT_ENABLE=0 in .env"})
        tok = _active_token_or_default()
        if not tok:
            return jsonify({"ok": False, "error": "No token files found"})
        info = _yt_whoami(tok)
        return jsonify({"ok": True, "info": info, "token": str(tok)})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})

# --- YouTube upload
@app.get("/api/youtube")
def api_youtube():
    try:
        if not YT_ENABLE:
            return jsonify({"ok": False, "error": "YT_ENABLE=0. Enable in .env and put client_secret.json"})
        tok = _active_token_or_default()
        if not tok:
            return jsonify({"ok": False, "error": "No token files found. Authorize first to create token_*.json"})

        date_str = request.args.get("date") or _today_str()
        set_no  = int(request.args.get("set","1"))
        video   = _pick_set_video(date_str, set_no)
        meta_p  = _meta_path_for(video)

        if meta_p.exists():
            with open(meta_p, "r", encoding="utf-8") as f:
                meta = json.load(f)
        else:
            meta = _build_meta_default(video)

        idx = _load_uploaded()
        key = str(video.resolve())
        if key in idx["by_path"]:
            return {"ok": False, "error": f"Already uploaded at {idx['by_path'][key]}"}

        url = _yt_upload(video, meta, tok)
        idx["by_path"][key] = url
        idx["recent"] = (idx.get("recent") or [])[-199:] + [{"path": key, "url": url, "ts": datetime.datetime.utcnow().isoformat()+"Z"}]
        _save_uploaded(idx)
        return jsonify({"ok": True, "video": str(video), "url": url, "token": str(tok)})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})

# ---------- Serve ----------
def _open_browser():
    webbrowser.open(f"http://{HOST}:{PORT}", new=1, autoraise=True)

if __name__ == "__main__":
    print(f"Tri Panel → http://{HOST}:{PORT}")
    threading.Timer(0.8, _open_browser).start()
    app.run(host=HOST, port=PORT, debug=False)
