"""80 端口转发器：captive portal 探测(80) → 8081 面板。纯标准库，TCP 双向泵。"""
import os
import socket, threading, sys

import envfile

envfile.load_env()

LISTEN = (os.environ.get("HOMEAPI_BIND", "0.0.0.0"), int(os.environ.get("HOMEAPI_PORTAL_PORT", "80")))
_panel_host = os.environ.get("HOMEAPI_BIND", "127.0.0.1")
TARGET = ("127.0.0.1" if _panel_host in ("0.0.0.0", "") else _panel_host,
          int(os.environ.get("HOMEAPI_PORT", "8081")))

def pump(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try: dst.shutdown(socket.SHUT_WR)
        except OSError: pass

def handle(client):
    try:
        up = socket.create_connection(TARGET, timeout=10)
    except OSError:
        client.close(); return
    up.settimeout(None)
    t1 = threading.Thread(target=pump, args=(client, up), daemon=True)
    t2 = threading.Thread(target=pump, args=(up, client), daemon=True)
    t1.start(); t2.start(); t1.join(); t2.join()
    client.close(); up.close()

def main():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(LISTEN); s.listen(64)
    print("HOMEAPI_PORTAL80_READY", flush=True)
    while True:
        c, _ = s.accept()
        threading.Thread(target=handle, args=(c,), daemon=True).start()

if __name__ == "__main__":
    main()
