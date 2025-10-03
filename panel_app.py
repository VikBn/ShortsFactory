# panel_app.py
import threading, time, socket
import webview

# импортируем сервер панели как модуль
import tri_panel  # в нём должна быть def run_server(host, port)

HOST = "127.0.0.1"
PORT = 7860
URL  = f"http://{HOST}:{PORT}"

def _free_port(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return False
    except OSError:
        return True

def _start_server_bg():
    """
    Стартуем Flask/Waitress сервер панели в отдельном потоке.
    """
    tri_panel.run_server(HOST, PORT)

def main():
    # если порт свободен — поднимем сервер
    if _free_port(HOST, PORT):
        t = threading.Thread(target=_start_server_bg, daemon=True)
        t.start()
        # ждём пока сервер проснётся
        for _ in range(50):
            try:
                import urllib.request
                urllib.request.urlopen(URL, timeout=0.3).read()
                break
            except Exception:
                time.sleep(0.2)

    # окно приложения
    webview.create_window("Shorts Factory — Tri Glue", URL, width=1280, height=800)
    webview.start()

if __name__ == "__main__":
    main()
