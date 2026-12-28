"""Test local du moteur TTS — sans Docker, sans Scaleway.

Lance le serveur pocket-tts en arrière-plan, envoie une requête de synthèse,
et sauvegarde le résultat dans un fichier WAV.

Usage :
    python test_local.py "Bonjour, ceci est un test de synthèse vocale."
    python test_local.py "Bonjour." --output mon_test.wav
    python test_local.py --server-url http://localhost:8080 "Texte à synthétiser"
    python test_local.py --api-key ma-cle-secrete "Texte"              # avec auth
    TTS_API_KEY=ma-cle python test_local.py "Texte"                     # avec auth (env)

Prérequis :
    pip install -r requirements.txt
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request
import urllib.error

_HERE = pathlib.Path(__file__).parent


def wait_for_server(url: str, timeout: int = 180) -> bool:
    """Attend que le endpoint /health réponde ET que le modèle soit chargé."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=5) as r:
                if r.status == 200:
                    body = json.loads(r.read().decode("utf-8"))
                    if body.get("model_loaded"):
                        return True
                    # Serveur up mais modèle pas encore chargé : on attend.
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(3)
    return False


def synthesize(server_url: str, text: str, output_path: pathlib.Path, api_key: str = "") -> None:
    """Envoie une requête de synthèse et sauvegarde le WAV résultant."""
    payload = json.dumps({
        "model": "pocket-tts",
        "input": text,
        "voice_id": "default",
        "response_format": "wav",
        "stream": False,
    }).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key

    req = urllib.request.Request(
        f"{server_url}/audio/speech",
        data=payload,
        headers=headers,
        method="POST",
    )

    print(f"[test] Synthèse de {len(text)} caractères…")
    with urllib.request.urlopen(req, timeout=300) as resp:
        audio_bytes = resp.read()

    output_path.write_bytes(audio_bytes)
    size_kb = len(audio_bytes) / 1024
    print(f"[test] OK — {output_path} ({size_kb:.1f} Ko)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Test local du moteur TTS pocket-tts")
    parser.add_argument("text", nargs="?", default="Bonjour, ceci est un test de synthèse vocale en français.",
                        help="Texte à synthétiser")
    parser.add_argument("--output", "-o", default="test_output.wav",
                        help="Fichier WAV de sortie (défaut : test_output.wav)")
    parser.add_argument("--server-url", default="http://localhost:8080",
                        help="URL du serveur TTS (défaut : http://localhost:8080)")
    parser.add_argument("--api-key", default=os.getenv("TTS_API_KEY", ""),
                        help="Clé API (défaut : variable TTS_API_KEY)")
    parser.add_argument("--no-start", action="store_true",
                        help="Ne pas démarrer le serveur (il doit déjà tourner)")
    args = parser.parse_args()

    output_path = pathlib.Path(args.output)
    server_url = args.server_url.rstrip("/")

    server_process = None
    if not args.no_start:
        print(f"[test] Démarrage du serveur sur {server_url} …")
        env = {**os.environ}
        if args.api_key:
            env["TTS_API_KEY"] = args.api_key
        server_process = subprocess.Popen(
            [sys.executable, str(_HERE / "server.py")],
            cwd=str(_HERE),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if not wait_for_server(server_url):
            print("[test] ERREUR : le serveur n'a pas démarré dans le délai imparti.")
            server_process.kill()
            return 1
        print("[test] Serveur prêt (modèle chargé).")

    try:
        synthesize(server_url, args.text, output_path, api_key=args.api_key)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"[test] ERREUR HTTP {exc.code} : {body}")
        return 1
    except Exception as exc:
        print(f"[test] ERREUR : {exc!r}")
        return 1
    finally:
        if server_process is not None:
            print("[test] Arrêt du serveur…")
            server_process.terminate()
            server_process.wait(timeout=10)

    print("[test] Terminé.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
