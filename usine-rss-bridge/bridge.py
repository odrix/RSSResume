#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pont RSS navigateur pour L'Usine Digitale (antibot type DataDome).

Récupère le flux RSS avec un vrai Chromium headless (le défi antibot est
résolu par le moteur du navigateur), puis re-sert le XML en HTTP local
pour que FreshRSS puisse s'y abonner.
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright

FEED_URL = os.environ.get("FEED_URL", "https://www.usine-digitale.fr/arc/outboundfeeds/rss/")
TOKEN = os.environ.get("TOKEN", "CHANGE-MOI")
FEED_FILE = os.environ.get("FEED_FILE", "usine-digitale.xml")
INTERVAL = int(os.environ.get("INTERVAL", "1800"))
PORT = int(os.environ.get("PORT", "8080"))
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "5"))
UA = os.environ.get(
    "USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
)

state = {
    "xml": None,          # dernier XML valide (bytes)
    "last_success": 0,    # epoch de la dernière récupération réussie
    "last_attempt": 0,    # epoch de la dernière tentative
    "last_error": None,   # dernière erreur rencontrée
    "fetches_ok": 0,      # nombre total de récupérations réussies
}
lock = threading.Lock()


def log(msg: str) -> None:
    print(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg, flush=True)


def is_feed(data: bytes) -> bool:
    head = data[:4096].lstrip().lower()
    return b"<rss" in head or b"<feed" in head


def fetch_once() -> bool:
    """Une passe de récupération avec navigateur. Renvoie True si le flux a été rafraîchi."""
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        try:
            ctx = browser.new_context(
                user_agent=UA,
                locale="fr-FR",
                viewport={"width": 1366, "height": 900},
            )
            # Le site n'aime pas les navigateurs pilotés : on masque le flag webdriver.
            ctx.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            # On ne charge pas images / vidéos / polices : plus rapide, moins de surface antibot.
            ctx.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in ("image", "font", "media")
                else route.continue_(),
            )
            page = ctx.new_page()
            last_error = "aucune tentative"
            for attempt in range(1, MAX_ATTEMPTS + 1):
                try:
                    resp = page.goto(FEED_URL, wait_until="domcontentloaded", timeout=45000)
                    if resp is None:
                        last_error = "pas de réponse (redirection bizarre ?)"
                    elif resp.status == 200:
                        body = resp.body()
                        if is_feed(body):
                            with lock:
                                state["xml"] = body
                                state["last_success"] = time.time()
                                state["last_attempt"] = time.time()
                                state["last_error"] = None
                                state["fetches_ok"] += 1
                            log(f"Flux récupéré : {len(body)} octets (tentative {attempt})")
                            return True
                        last_error = f"HTTP 200 mais pas un flux ({len(body)} octets)"
                    else:
                        last_error = f"HTTP {resp.status}"
                except Exception as e:  # noqa: BLE001
                    last_error = f"{type(e).__name__}: {e}"
                # Le défi antibot exécute du JS qui pose un cookie puis recharge la page.
                # On garde le contexte (cookies conservés) et on laisse le défi finir.
                log(f"Tentative {attempt}/{MAX_ATTEMPTS} échouée ({last_error}), on attend…")
                try:
                    page.wait_for_timeout(4000 * attempt)
                except Exception:
                    time.sleep(4 * attempt)
            with lock:
                state["last_attempt"] = time.time()
                state["last_error"] = last_error
            return False
        finally:
            browser.close()


def fetcher_loop() -> None:
    while True:
        try:
            fetch_once()
        except Exception as e:  # noqa: BLE001
            log(f"Erreur inattendue du récupérateur : {e}")
        time.sleep(INTERVAL)


class Handler(BaseHTTPRequestHandler):
    server_version = "rss-bridge/1.0"

    def _send(self, code: int, content_type: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        if path == f"/{TOKEN}/{FEED_FILE}":
            with lock:
                xml = state["xml"]
            if xml:
                self._send(200, "application/rss+xml; charset=utf-8", xml)
            else:
                self._send(
                    503,
                    "text/plain; charset=utf-8",
                    f"Pas encore de flux récupéré. Dernière erreur : {state['last_error']}".encode(),
                )
        elif path == f"/{TOKEN}/status":
            with lock:
                snapshot = dict(state)
                snapshot["xml"] = len(state["xml"]) if state["xml"] else 0
                snapshot["cache_age_seconds"] = (
                    round(time.time() - state["last_success"]) if state["last_success"] else None
                )
                snapshot["interval_seconds"] = INTERVAL
                snapshot["feed_url"] = FEED_URL
            self._send(200, "application/json; charset=utf-8", json.dumps(snapshot).encode())
        else:
            self._send(404, "text/plain; charset=utf-8", b"Not found")

    def log_message(self, fmt, *args):  # access log silencieux
        pass


def main() -> None:
    log(f"Démarrage du pont pour {FEED_URL}")
    log(f"URL servie : http://<hôte>:{PORT}/{TOKEN}/{FEED_FILE}")
    threading.Thread(target=fetcher_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
