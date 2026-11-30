"""Starts the BazaarNet application server.

    python server.py            (settings come from config.ini)
    python server.py --port 8080 --https
    python server.py --open     (also opens the site in the browser)
"""
import argparse
import logging
import socket
import threading
import time
import webbrowser

from bazaarnet import tpc
from bazaarnet.app import create_app
from bazaarnet.config import load_settings


def open_when_ready(url, host, port, timeout=15):
    """Opens the browser once the server accepts connections."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                pass
        except OSError:
            time.sleep(0.2)
            continue
        if not webbrowser.open(url):
            print(f"Could not open the browser. Open {url} yourself.")
        return


def main():
    ap = argparse.ArgumentParser(description="BazaarNet application server")
    ap.add_argument("--config", help="path to config.ini")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    ap.add_argument("--https", action="store_true", help="serve over HTTPS (self-signed)")
    ap.add_argument("--open", action="store_true", help="open the site in the browser")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    settings = load_settings(args.config)
    host = args.host or settings.host
    port = args.port or settings.port
    https = args.https or settings.https

    app = create_app(settings)
    db = app.extensions["bazaar_db"]
    print("Database sites:", db.health())
    actions = tpc.recover(db)
    if actions:
        print("2PC recovery finished in-doubt transactions:", actions)

    scheme = "https" if https else "http"
    url = f"{scheme}://{'localhost' if host == '0.0.0.0' else host}:{port}"
    print(f"BazaarNet server running on {url}")
    if args.open:
        connect_host = "127.0.0.1" if host == "0.0.0.0" else host
        threading.Thread(target=open_when_ready, args=(url, connect_host, port),
                         daemon=True).start()
    app.run(host=host, port=port, threaded=True, ssl_context="adhoc" if https else None)


if __name__ == "__main__":
    main()
