"""Contrats implémentés par les collaborateurs de DigestService."""

from __future__ import annotations

import datetime as dt
import pathlib
from typing import Iterable, Protocol

from rssresume.axes import Axes
from rssresume.certfr import Revue, Stack
from rssresume.models import Article, CategoryDigest, EchecProfil, Ephemeride, Montage, Note


class FreshRSSClientProtocol(Protocol):
    def list_categories(self) -> list[str]:
        ...

    def fetch_daily_articles(self, category: str, day: dt.date) -> list[Article]:
        ...

    def mark_as_read(self, articles: list[Article]) -> None:
        ...

    def mark_digested(self, item_ids: list[str]) -> None:
        ...


class ScoringCacheProtocol(Protocol):
    """Ce que `DigestService` attend du cache de scoring : une note relue, ou enregistrée.

    La clé est le couple (item_id, empreinte) : deux profils au texte identique ont la
    même empreinte, donc partagent la même note, sans mutualisation par gabarit. L'angle
    est persisté avec la note. Toujours injecté : la base des profils est obligatoire,
    il n'y a plus de cas « pas de cache ».
    """

    def note(self, item_id: str, empreinte: str) -> Note | None:
        """La note de l'article sous cette empreinte, ou `None` si le cache ne la porte pas."""
        ...

    def enregistrer(self, item_id: str, empreinte: str, note: Note) -> None:
        ...


class ScorerProtocol(Protocol):
    """Ce que `DigestService` attend d'un noteur : un `LLMProvider`, ou une doublure."""

    def score_articles(self, articles: list[dict], profil: str | None = None, axes: Axes | None = None) -> list[dict]:
        ...

    def scoring_fingerprint(self, profil: str | None = None, axes: Axes | None = None) -> str:
        ...


class SummaryGeneratorProtocol(Protocol):
    def summarize(
        self, category: str, articles: list[Article], notes: dict[str, Note] | None = None
    ) -> str:
        ...


class MontageServiceProtocol(Protocol):
    """Ce que `DigestService` attend du montage : le texte d'un seul audio pour la journée.

    Jamais `None`, comme l'éphéméride : le service sait toujours quoi rendre, quitte à
    descendre sur l'assemblage local. Un `texte` vide, en revanche, veut dire qu'il n'y
    avait rien à dire, et c'est le seul cas où aucun audio n'est produit.
    """

    def ecrire(
        self, ephemeride: Ephemeride | None, digests: list[CategoryDigest]
    ) -> Montage:
        ...


class AudioGeneratorProtocol(Protocol):
    #: Extension du fichier écrit, imposée par le moteur de synthèse.
    @property
    def extension(self) -> str:
        ...

    def synthesize(self, text: str, output_path: pathlib.Path) -> pathlib.Path:
        ...


class EphemerideServiceProtocol(Protocol):
    """Ce que `DigestService` attend de l'éphéméride : une phrase pour cette date.

    Jamais `None` : le service sait toujours quoi rendre, quitte à descendre sur le
    calendrier. L'introduction de l'email n'a donc pas de cas « pas d'éphéméride » à
    traiter, ce qui est exactement la raison d'être du repli.
    """

    def of(self, day: dt.date) -> Ephemeride:
        ...


class CertfrServiceProtocol(Protocol):
    """Ce que `DigestService` attend du traitement déterministe des avis CERT-FR.

    Deux choses seulement, et la seconde n'est pas décorative : la journée triée, et la
    liste contre laquelle elle l'a été. C'est cette liste que le journal de la catégorie
    fixe, à la place de l'empreinte de scoring, qui n'a ici aucun sens, puisque aucun
    prompt n'a servi.
    """

    @property
    def stack(self) -> Stack:
        ...

    def lire(
        self, articles: list[Article], bonus_par_article: dict[str, int] | None = None
    ) -> Revue:
        """Trie la journée ; `bonus_par_article` ajoute des points à un avis (item_id)
        dont le sujet est couvert par plusieurs sources, sans appeler aucun modèle."""
        ...


class AlerteEchecsProtocol(Protocol):
    """Ce que `Tournee` et `DigestService` attendent de l'alerte : prévenir l'exploitant.

    Reçu de `cli.main` construit ou absent (`None`) : sans adresse d'exploitant, ni
    `--dry-run`, ni `--no-email`, la tournée tourne sans lui, comme avant. Le digest
    l'utilise aussi pour signaler qu'un digest partiel n'a pas été envoyé.
    """

    def notifier(self, day: dt.date, echecs: list[EchecProfil]) -> None:
        ...

    def notifier_digest_partiel(self, day: dt.date, categories: list[str]) -> None:
        """Le digest de `day` n'a pas été envoyé : ces catégories ont été interrompues."""
        ...


class EmailSenderProtocol(Protocol):
    def is_configured(self) -> bool:
        ...

    def send(
        self,
        subject: str,
        body: str,
        attachments: Iterable[pathlib.Path],
        html: str | None = None,
        desabonnement: str | None = None,
    ) -> None:
        """Envoie le message. `body` est le texte, `html` la version mise en page.

        Les deux, et pas l'un ou l'autre : le HTML porte la mise en page, le texte reste
        la seule version qu'un client en texte seul saura afficher. Un `html` à `None`
        envoie un message de texte pur, comme avant.

        `desabonnement` est l'URL du lien de désabonnement, et non des en-têtes tout
        faits : leur forme est une affaire de transport, le SMTP les écrit dans le
        message, Resend les reçoit dans son JSON. `None` : aucun en-tête.
        """
        ...
