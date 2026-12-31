"""Génère les extraits de démonstration des voix, joués par le bouton « Écouter un
extrait » de la page profil du site.

Un même texte court est lu par chaque voix du registre (section « _voix » de
providers.json) : entendre toutes les voix dire la même phrase est ce qui permet de les
comparer. Le script écrit un `<nom>.mp3` par voix dans le dossier donné, à déposer dans
ce que le site sert (`SAMPLES_DIR`, `/data-web/samples` en production).

Les clés des fournisseurs ne sont pas dans le dépôt : le script se lance là où
l'environnement les porte (MISTRAL_API_KEY, POCKETTTS_API_KEY, et
RSSRESUME_PROVIDERS_FILE pointant sur le providers.production.json qui donne l'URL
Scaleway du moteur pocket-tts), par exemple `set -a; . ./.env; set +a` avant l'appel.
Une voix dont le fournisseur n'est pas configuré est sautée avec un avertissement, les
autres sont écrites : sur une machine sans les clés, le script dit ce qui manque au lieu
d'échouer.

Usage : python -m rssresume.tools.extraits <dossier-de-sortie>
"""

from __future__ import annotations

import argparse
import logging
import pathlib

from rssresume.llm import base, providers

logger = logging.getLogger(__name__)

#: Le texte lu par toutes les voix : assez long pour juger le timbre et le débit (vingt
#: à trente secondes), assez court pour rester un extrait.
TEXTE_EXTRAIT = (
    "Bonjour, c'est votre résumé RSSResume. Voici l'essentiel de la veille : "
    "trois articles retenus ce matin. D'abord, la sécurité : une faille critique "
    "corrigée dans vos outils. Ensuite, côté développement, les tests et la qualité "
    "logicielle progressent. Enfin, un point réglementaire à surveiller cette semaine. "
    "Bonne écoute, et à demain pour une nouvelle synthèse."
)


def generer(dossier: pathlib.Path, texte: str = TEXTE_EXTRAIT) -> list[str]:
    """Écrit un MP3 par voix du registre dans `dossier` et rend les noms écrits.

    `for_action` rend `None` pour une voix dont le fournisseur n'a pas de clé : ce n'est
    pas une erreur, la voix est sautée et les autres partent quand même.
    """
    dossier.mkdir(parents=True, exist_ok=True)
    ecrits: list[str] = []
    for nom in providers.registre_voix():
        fournisseur = base.for_action(providers.TTS, nom)
        if fournisseur is None:
            logger.warning("Voix « %s » sautée : fournisseur non configuré (clé absente).", nom)
            continue
        audio = fournisseur.speak(texte)
        cible = dossier / f"{nom}.mp3"
        cible.write_bytes(audio)
        ecrits.append(nom)
        logger.info("Voix « %s » : %d octets dans %s.", nom, len(audio), cible)
    return ecrits


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(
        description="Génère les extraits MP3 de démonstration des voix, lus depuis le même texte."
    )
    analyseur.add_argument(
        "dossier",
        type=pathlib.Path,
        help="Dossier où écrire les <nom>.mp3 (le SAMPLES_DIR que sert le site).",
    )
    args = analyseur.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ecrits = generer(args.dossier)
    if not ecrits:
        logger.error("Aucun extrait écrit : aucune voix du registre n'a de fournisseur configuré.")
        return 1
    print(f"{len(ecrits)} extrait(s) écrit(s) dans {args.dossier} : {', '.join(ecrits)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
