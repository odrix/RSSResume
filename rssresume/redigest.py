"""Refaire le digest d'une journée passée, à la demande de l'administration du site.

Le site admin appelle l'API (`POST …/journees/{date}/redigester`) pour rejouer une
journée : la tournée relit les articles **lus et non lus** (`include_read`), le scoring
n'est recalculé que pour ce qui n'a pas de note en cache, le digest est refait, et la
lettre part si l'admin l'a demandé. C'est le `python -m rssresume --date … --profil …
--include-read` du CLI, joué par le processus de l'API, qui partage le volume et
l'environnement du travailleur.

Le travail dure des minutes (scoring, résumés, synthèse vocale) : la requête HTTP
rend `202` tout de suite, et le re-digest tourne dans un fil. Un seul à la fois :
deux re-digests concurrents se gêneraient sur les mêmes tags FreshRSS et les mêmes
fichiers de sortie.
"""

from __future__ import annotations

import datetime as dt
import threading
from typing import Callable

from rssresume import cli
from rssresume.alerte import AlerteEchecs
from rssresume.config import AppConfig
from rssresume.external.freshrss import FreshRSSClient
from rssresume.profil import Annuaire
from rssresume.tools import console
from rssresume.tournee import Tournee

#: Lance un re-digest et rend les noms des profils en échec. `username` à `None` : tous
#: les profils de l'annuaire, comme un passage sans `--profil`.
Lanceur = Callable[[str | None, dt.date, bool], list[str]]


class Redigesteur:
    """Lance les re-digests en arrière-plan, un seul à la fois.

    `lanceur` est injecté pour les tests ; sans lui, c'est `_depuis_env`, qui lit la
    configuration et l'annuaire de l'environnement, comme le fait le CLI.
    """

    def __init__(self, lanceur: Lanceur | None = None):
        self._lanceur = lanceur or _depuis_env
        self._verrou = threading.Lock()

    def lancer(self, username: str | None, jour: dt.date, envoyer: bool) -> bool:
        """Lance le re-digest de `jour` ; `False` si un autre tourne déjà."""
        if not self._verrou.acquire(blocking=False):
            return False
        fil = threading.Thread(
            target=self._executer, args=(username, jour, envoyer), daemon=True, name=f"redigest-{username or 'tous'}-{jour}"
        )
        fil.start()
        return True

    def _executer(self, username: str | None, jour: dt.date, envoyer: bool) -> None:
        cible = f"« {username} »" if username else "tous les profils"
        try:
            echecs = self._lanceur(username, jour, envoyer)
            if echecs:
                console.error(f"Re-digest du {jour.isoformat()} : échec pour {', '.join(echecs)}.")
            else:
                console.log(
                    f"Re-digest du {jour.isoformat()} de {cible} terminé "
                    f"(envoi par email : {'oui' if envoyer else 'non'})."
                )
        except Exception as exc:  # noqa: BLE001, un re-digest perdu ne tue pas l'API
            console.error(f"Re-digest du {jour.isoformat()} de {cible} a échoué : {exc!r}")
        finally:
            self._verrou.release()


def _depuis_env(username: str | None, jour: dt.date, envoyer: bool) -> list[str]:
    """Refaire la journée depuis l'environnement, articles lus compris.

    `include_read` : une journée refaite ne dépend pas de l'état « lu » laissé par le
    premier passage. Le cache de scoring fait le reste : un article déjà noté n'est
    pas renoté.
    """
    config = AppConfig.from_env()
    annuaire = Annuaire.depuis_env()
    client = FreshRSSClient(config, include_read=True)
    # La même alerte que le CLI : un re-digest demandé avec envoi qui échoue prévient
    # l'exploitant comme un passage du matin.
    alerte = AlerteEchecs.depuis_config(config) if config.admin_email and envoyer else None
    tournee = Tournee(
        config,
        annuaire,
        client,
        lambda profil, client_freshrss: cli.build_service(profil, freshrss_client=client_freshrss),
        alerte=alerte,
    )
    return tournee.run(jour, username, send_email=envoyer, write_tags=True, mark_read=True)
