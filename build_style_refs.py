# build_style_refs.py
import os, json
from pathlib import Path
import requests
from dotenv import load_dotenv

load_dotenv()
WEBHOOK = os.getenv("STYLE_REFS_WEBHOOK") or os.getenv("PROMPTS_WEBHOOK")
if not WEBHOOK:
    raise SystemExit("STYLE_REFS_WEBHOOK (или PROMPTS_WEBHOOK) не задан в .env")

styles_dir = Path("style_refs")
if not styles_dir.is_dir():
    raise SystemExit("Папка style_refs/ не найдена")

imgs = [p for p in styles_dir.iterdir() if p.suffix.lower() in (".jpg",".jpeg",".png",".webp")]
if not imgs:
    raise SystemExit("В style_refs/ нет изображений (.jpg/.jpeg/.png/.webp)")

mapping = {}
for p in imgs:
    with open(p, "rb") as f:
        files = {"file1": (p.name, f, "application/octet-stream")}
        data  = {"payload_json": '{"content":"style-ref upload"}'}
        r = requests.post(WEBHOOK, files=files, data=data, timeout=60)
    r.raise_for_status()
    j = r.json()
    atts = j.get("attachments") or []
    if not atts:
        raise SystemExit(f"Webhook ответ без attachments для {p.name}")
    url = atts[0]["url"]
    mapping[p.name] = url
    print(f"[OK] {p.name} -> {url}")

out_path = styles_dir / "refs_map.json"
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(mapping, f, ensure_ascii=False, indent=2)
print(f"\nSaved {out_path} with {len(mapping)} refs.")
