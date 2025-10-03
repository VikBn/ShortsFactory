# gui_panel.py — неоморфная панель в лилово-мятной гамме
# запуск:  python gui_panel.py

import os, sys, threading, subprocess, datetime
from pathlib import Path

import customtkinter as ctk

# ---------- пути/настройки ----------
ROOT = Path(__file__).resolve().parent
TRI_GLUE = ROOT / "tri_glue.py"         # наш скрипт склейки
TRI_IN   = ROOT / "tri_in"
TRI_OUT  = ROOT / "tri_out"

# ---------- цветовая схема (лайт неоморфик, лилово-мятная) ----------
PALETTE = {
    "bg":        "#F3F5F7",   # общий фон
    "card":      "#F9FAFB",   # карточки
    "shadow":    "#E4E7EB",   # мягкая тень
    "lilac":     "#9A8CFF",   # лиловый акцент
    "lilac_dim": "#8578E6",
    "mint":      "#AEE1D6",   # мятный акцент
    "text":      "#2C2E33",
    "muted":     "#6B7280",
    "success":   "#22C55E",
    "warn":      "#F59E0B",
    "danger":    "#EF4444",
}

ctk.set_default_color_theme("green")   # базовая тема (нам важны наши fg/bg)
ctk.set_appearance_mode("light")       # светлая тема

# ---------- утилиты ----------
def today_dir():
    return (TRI_IN / datetime.date.today().strftime("%Y-%m-%d")).resolve()

def set_dir(n: int):
    return today_dir() / str(n)

def count_mp4(p: Path) -> int:
    if not p.exists(): return 0
    return len([f for f in p.iterdir() if f.suffix.lower()==".mp4"])

def _startfile(path: Path):
    try:
        os.startfile(str(path))  # Windows
    except Exception:
        subprocess.Popen(["xdg-open", str(path)])  # *nix fallback

# ---------- оформление виджетов ----------
class Card(ctk.CTkFrame):
    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self.configure(
            fg_color=PALETTE["card"],
            corner_radius=22,
            border_width=0,
        )

class PillButton(ctk.CTkButton):
    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self.configure(
            fg_color=PALETTE["lilac"],
            hover_color=PALETTE["lilac_dim"],
            text_color="white",
            corner_radius=18,
            height=38
        )

class MintButton(ctk.CTkButton):
    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self.configure(
            fg_color=PALETTE["mint"],
            hover_color="#97D4C8",
            text_color=PALETTE["text"],
            corner_radius=18,
            height=38
        )

# ---------- основное окно ----------
class App(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("Shorts Factory — Tri Glue")
        self.geometry("980x620")
        self.minsize(900, 560)
        self.configure(fg_color=PALETTE["bg"])

        # ГРИД
        self.grid_columnconfigure(0, weight=1, uniform="a")
        self.grid_columnconfigure(1, weight=1, uniform="a")
        self.grid_rowconfigure(1, weight=1)

        # HEADER
        hdr = Card(self)
        hdr.grid(row=0, column=0, columnspan=2, padx=20, pady=(20,10), sticky="ew")
        hdr.grid_columnconfigure(3, weight=1)

        ctk.CTkLabel(hdr, text="Shorts Factory", font=ctk.CTkFont(size=22, weight="bold"),
                     text_color=PALETTE["text"]).grid(row=0, column=0, padx=18, pady=16, sticky="w")

        self.date_var = ctk.StringVar(value=datetime.date.today().strftime("%A, %d %b %Y"))
        ctk.CTkLabel(hdr, textvariable=self.date_var, font=ctk.CTkFont(size=15),
                     text_color=PALETTE["muted"]).grid(row=0, column=1, padx=10, sticky="w")

        PillButton(hdr, text="Открыть tri_in", command=lambda:_startfile(today_dir())).grid(row=0, column=2, padx=6)
        MintButton(hdr, text="Открыть tri_out", command=lambda:_startfile(TRI_OUT)).grid(row=0, column=3, padx=18, sticky="e")

        # ЛЕВАЯ КОЛОНКА — СЕТЫ
        left = Card(self)
        left.grid(row=1, column=0, padx=(20,10), pady=10, sticky="nsew")
        left.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(left, text="Сегодняшние наборы (tri_in)", anchor="w",
                     text_color=PALETTE["muted"]).grid(row=0, column=0, padx=18, pady=(18,8), sticky="ew")

        self.cards = []
        for i in range(1,4):
            self.cards.append(self._make_set_card(left, i, row=i))

        # ПРАВАЯ КОЛОНКА — ДЕЙСТВИЯ + ЛОГ
        right = Card(self)
        right.grid(row=1, column=1, padx=(10,20), pady=10, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(3, weight=1)

        ctk.CTkLabel(right, text="Действия", anchor="w",
                     text_color=PALETTE["muted"]).grid(row=0, column=0, padx=18, pady=(18,8), sticky="ew")

        row = 1
        PillButton(right, text="Склеить все (1→2→3)", command=self.run_all)\
            .grid(row=row, column=0, padx=18, pady=6, sticky="ew"); row += 1

        MintButton(right, text="Обновить статусы", command=self.refresh)\
            .grid(row=row, column=0, padx=18, pady=(6,14), sticky="ew"); row += 1

        ctk.CTkLabel(right, text="Лог", anchor="w",
                     text_color=PALETTE["muted"]).grid(row=row, column=0, padx=18, pady=(4,6), sticky="ew"); row += 1

        self.log = ctk.CTkTextbox(right, fg_color=PALETTE["card"], text_color=PALETTE["text"])
        self.log.grid(row=row, column=0, padx=18, pady=(0,18), sticky="nsew")

        self.refresh()

    # карточка одного сета
    def _make_set_card(self, parent, n: int, row: int):
        card = Card(parent)
        card.grid(row=row, column=0, padx=18, pady=10, sticky="ew")
        card.grid_columnconfigure(1, weight=1)

        title = ctk.CTkLabel(card, text=f"Set {n}", font=ctk.CTkFont(size=18, weight="bold"),
                             text_color=PALETTE["text"])
        title.grid(row=0, column=0, padx=16, pady=(14,4), sticky="w")

        status_var = ctk.StringVar(value="—")
        status = ctk.CTkLabel(card, textvariable=status_var, text_color=PALETTE["muted"])
        status.grid(row=1, column=0, padx=16, sticky="w")

        btns = ctk.CTkFrame(card, fg_color=PALETTE["card"])
        btns.grid(row=0, column=1, rowspan=2, padx=16, pady=12, sticky="e")
        PillButton(btns, text="Склеить", command=lambda:self.run_set(n)).grid(row=0, column=0, padx=6)
        MintButton(btns, text="Открыть папку", command=lambda:_startfile(set_dir(n))).grid(row=0, column=1, padx=6)
        return {"status_var": status_var}

    # обновление статусов
    def refresh(self):
        for i, card in enumerate(self.cards, start=1):
            p = set_dir(i)
            c = count_mp4(p)
            if not p.exists():
                txt = "Нет папки"
                color = PALETTE["danger"]
            elif c < 3:
                txt = f"Недостаточно клипов: {c}/3"
                color = PALETTE["warn"]
            else:
                txt = f"Готово к склейке: {c} файла"
                color = PALETTE["success"]
            card["status_var"].set(txt)
            # небольшой цвет в тексте
            # (CTkLabel не принимает dynamic color напрямую — оставим текст, цвет базовый)

    # Ютилита — запуск tri_glue.py без подвисания GUI
    def _spawn(self, *args):
        def run():
            self._log(f"$ {' '.join(args)}")
            try:
                p = subprocess.Popen(args, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                for line in p.stdout:
                    self._log(line.rstrip())
                rc = p.wait()
                if rc == 0:
                    self._log("✅ Готово.")
                else:
                    self._log(f"⚠️ Возврат {rc}")
            except Exception as e:
                self._log(f"❌ Ошибка запуска: {e}")
        threading.Thread(target=run, daemon=True).start()

    def _log(self, s: str):
        self.log.insert("end", s + "\n")
        self.log.see("end")

    # кнопки
    def run_set(self, n: int):
        py = sys.executable
        self._spawn(py, str(TRI_GLUE), "--today", "--set", str(n))

    def run_all(self):
        py = sys.executable
        self._spawn(py, str(TRI_GLUE), "--today", "--all")

if __name__ == "__main__":
    App().mainloop()
