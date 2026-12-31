"""Valide que toutes les voix du registre voices.json se chargent avec le modèle.

Utilisé au build Docker (le build échoue si une voix est invalide — une voix
cassée doit sauter au build plutôt qu'au premier appel en production) et en
local après modification de voices.json :

    python valider_voix.py

La validation charge aussi les poids du modèle et télécharge en cache HF_HOME
les ressources des voix prédéfinies du catalogue (ex. « estelle ») : en
container, HF_HOME=/app/models, donc le cold start Scaleway n'a ensuite aucun
accès réseau à faire.
"""

from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).parent


def main() -> None:
    from pocket_tts import TTSModel

    registre = json.loads((HERE / "voices.json").read_text(encoding="utf-8"))
    voix = registre.get("voix") or {}
    if not voix:
        sys.exit("voices.json ne déclare aucune voix (« voix » vide ou absent).")

    # Résolution de référence identique à server.py (_resoudre_reference_voix).
    def resoudre(ref: str) -> str:
        if "://" in ref:
            return ref
        chemin = pathlib.Path(ref)
        if chemin.is_absolute():
            return ref
        if chemin.suffix.lower() in (".safetensors", ".wav", ".mp3", ".flac", ".ogg"):
            return str(HERE / ref)
        return ref

    print("Chargement du modèle (french) — télécharge les poids au 1er passage…", flush=True)
    modele = TTSModel.load_model(language="french", temp=0.3, sampler_decode_steps=1)
    print(f"Modèle chargé (sample_rate={modele.sample_rate}).", flush=True)

    echecs = []
    for nom, cfg in voix.items():
        if isinstance(cfg, str):
            cfg = {"reference": cfg}
        reference = cfg.get("reference") or nom
        print(f"Validation de la voix « {nom} » ({reference}) …", flush=True)
        try:
            modele.get_state_for_audio_prompt(resoudre(str(reference)))
        except Exception as exc:
            echecs.append(nom)
            print(f"  ÉCHEC : {exc!r}", flush=True)
        else:
            print(f"  OK (température {cfg.get('temperature', 'défaut')}).", flush=True)

    if echecs:
        sys.exit(f"Voix en échec : {echecs}")
    print(f"Toutes les voix du registre sont valides : {sorted(voix)}.")


if __name__ == "__main__":
    main()
