"""La lettre du jour : ce que l'email montre, en HTML comme en texte.

Un seul endroit compose l'email, et il le compose deux fois, une version HTML, qui
porte la mise en page, et une version texte, qui reste lisible partout. Les deux
partent dans le même message : le client choisit celle qu'il sait afficher, et un
lecteur en texte seul reçoit toujours quelque chose de complet.

Ce qu'une lettre porte, dans l'ordre :

    Veille du 30 août 2026                            <- le titre : la date du CONTENU
    6 catégories, 21 min d'écoute                     <- le sous-titre, détaillé en info-bulle
    Écouter la journée : https://veille…/audio/…      <- le lien audio, si le réglage est posé
    Dimanche 31 août 2026, saint Aristide. 1991 -…    <- l'introduction : le jour de l'ENVOI
    ┌ Cybersécurité technique, 5 min ──────────────┐
    │ le texte du résumé, celui qu'a lu la voix     │
    │ À lire : les articles retenus                 │
    │ À surveiller : ceux qui ont failli l'être     │
    └───────────────────────────────────────────────┘
    …                                                 <- une section par catégorie
    le pied de page

Deux dates cohabitent, et elles ne sont pas interchangeables. Le titre et l'objet
nomment la journée que la lettre RACONTE ; l'introduction ouvre sur le jour de
l'ENVOI, avec sa fête. Le passage de 7 h résume la veille : les confondre datait la
lettre d'un jour dans la boîte de son lecteur.

La composition est ici et non dans `digest.py` parce qu'elle sert deux chemins : la
journée qu'on vient de produire, et celle qu'on renvoie depuis ses journaux
(`--send-only`). Les deux passent par `Lettre.compose`, deux façons d'écrire le même
email finiraient par ne plus dire pareil, et c'est déjà arrivé une fois.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import email.utils
import html
import pathlib
import urllib.parse
from typing import TYPE_CHECKING

from rssresume import ancres
from rssresume.desabonnement import OBJET_DESABONNEMENT, Desabonnement, Signataire
from rssresume.liens import lien_sur
from rssresume.models import CategoryDigest, Ephemeride, Link, Montage
from rssresume.retours import OBJET_RETOUR, Avis, LienRetour
from rssresume.tools import duration
from rssresume.tools.text import cle_tri_naturel

if TYPE_CHECKING:
    from rssresume.config import AppConfig
    from rssresume.protocols import EmailSenderProtocol

#: Les jours et les mois en toutes lettres. Écrits ici plutôt que demandés à `locale` :
#: la locale française n'est installée ni dans l'image Docker ni sur un poste Windows,
#: et une date qui bascule en anglais selon la machine est un défaut qu'on ne voit qu'en
#: production.
JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MOIS = (
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)

#: En dessous, on n'annonce pas de minutes : « 0 min » se lit comme une erreur, et
#: arrondir vingt secondes à une minute serait faux dans l'autre sens.
SECONDES_MIN = 45

#: Le nom qui signe la lettre quand `SMTP_FROM` n'a pas de nom d'affichage : une lettre
#: d'un inconnu doit au moins dire de quel service elle vient.
NOM_SERVICE = "RSSResume"

#: Nom affiché en titre de la lettre, avant la date.
TITRE = "Veille"

#: L'étiquette qui annonce le fichier audio d'une catégorie. Le même mot que celui du
#: client mail : c'est sous ce nom que le lecteur va le chercher en bas du message.
PIECE_JOINTE = "Pièce jointe :"

#: L'étiquette du lien vers la page de la journée sur le site, posée en tête de lettre
#: quand le réglage le demande : la page porte le lecteur audio et rend les écoutes
#: comptables.
LIEN_AUDIO = "Écouter la journée"

#: L'étiquette de l'URL directe du mp3, pour le lecteur embarqué dans le HTML. La route
#: `/audio/…` est authentifiée : le fichier n'est lu que pour un compte connecté.
FICHIER_AUDIO = "Fichier audio direct"

#: La mention qui accompagne le lecteur embarqué et l'URL directe : la route audio du
#: site exige une session, un client mail sans cookie du site ne lira rien.
NOTE_CONNEXION = "connexion à votre compte sur le site requise"

#: La question qui précède les deux liens de vote, au pied.
QUESTION_AVIS = "Cette journée vous a-t-elle été utile ?"


def quantieme(day: dt.date) -> str:
    """`1er` le premier du mois, le nombre nu les autres jours."""
    return "1er" if day.day == 1 else str(day.day)


def date_longue(day: dt.date) -> str:
    """`samedi 30 août 2026`. Sans zéro devant le quantième, comme on l'écrit."""
    return f"{JOURS[day.weekday()]} {quantieme(day)} {MOIS[day.month - 1]} {day.year}"


def date_courte(day: dt.date) -> str:
    """`30 août 2026`, pour le titre et l'objet, où le jour de la semaine encombre."""
    return f"{quantieme(day)} {MOIS[day.month - 1]} {day.year}"


def duree(secondes: float | None) -> str | None:
    """`5 min`, `1 h 12`, ou `moins d'1 min`. `None` quand la durée est inconnue.

    `None` et non `0 min` : une durée qu'on n'a pas su mesurer se tait, elle ne se
    déclare pas nulle. C'est ce qui fait disparaître la mention plutôt que d'afficher
    un chiffre faux.
    """
    if secondes is None:
        return None
    if secondes < SECONDES_MIN:
        return "moins d'1 min"
    minutes = round(secondes / 60) or 1
    heures, reste = divmod(minutes, 60)
    return f"{heures} h {reste:02d}" if heures else f"{minutes} min"


@dataclasses.dataclass(frozen=True)
class Section:
    """Une catégorie, telle que la lettre la présente.

    Objet de lecture et non de calcul : tout y est déjà résolu, la durée est mesurée,
    les liens sont dérivés. Les deux rendus n'ont plus qu'à le parcourir, ce qui est la
    seule façon de garantir qu'ils disent la même chose.
    """

    category: str
    summary_text: str
    #: Les articles que le résumé a racontés, dans son ordre de lecture.
    links: list[Link]
    #: Ceux qui ont failli être retenus : lus, notés, mais sous le seuil.
    watchlist: list[Link]
    audio_path: pathlib.Path | None = None
    #: Durée mesurée de l'audio, `None` si le fichier manque ou n'est pas lisible.
    secondes: float | None = None
    #: Vrai quand la catégorie a vraiment été racontée. Faux pour celle qui n'avait
    #: aucun article, et pour celle dont rien n'a passé le seuil : leur `summary_text`
    #: est une phrase d'explication, pas un résumé. C'est ce qui distingue les deux
    #: nombres du sous-titre.
    racontee: bool = False

    @classmethod
    def from_digest(cls, digest: CategoryDigest) -> "Section":
        return cls(
            category=digest.category,
            summary_text=digest.summary_text,
            links=digest.links,
            watchlist=digest.watchlist_links,
            audio_path=digest.audio_path,
            # Mesurée sur le fichier, et au moment de composer : c'est le seul instant
            # où l'audio est certainement écrit, aussi bien après une exécution qu'au
            # renvoi d'une journée passée.
            secondes=duration.seconds(digest.audio_path),
            # Sur `selected` et non sur l'audio : un fichier effacé depuis ne doit pas
            # faire passer une catégorie racontée pour une catégorie vide. C'est aussi
            # ce que la relecture d'un journal reconstruit, article par article.
            racontee=bool(digest.selected),
        )

    @property
    def ecoute(self) -> str | None:
        """Le temps d'écoute affiché, `None` pour une catégorie qui n'a rien à dire."""
        return duree(self.secondes)

    @property
    def audio_name(self) -> str | None:
        """Le nom du fichier joint, `None` quand la catégorie n'en a pas.

        Le message porte un mp3 par catégorie, tous dans le même bandeau de pièces
        jointes, et rien ne disait lequel allait avec quoi : il fallait rapprocher un
        slug d'un titre de catégorie soi-même. Le nommer dans la section fait ce
        rapprochement, et se lit dans les deux sens, de la section vers le fichier
        comme du fichier vers la section.

        Le nom seul, sans le chemin : c'est ainsi que le client mail l'affiche.
        """
        return self.audio_path.name if self.audio_path else None


@dataclasses.dataclass(frozen=True)
class LienPied:
    """Un lien du pied de page : ce qu'on lit, et où il mène."""

    libelle: str
    url: str


@dataclasses.dataclass(frozen=True)
class Abonnement:
    """Ce que le pied dit à un lecteur qui ne connaît pas le service : qui écrit, pourquoi
    à lui, et comment régler ou arrêter.

    Un objet à part de la `Lettre` parce qu'il ne dépend pas de la journée mais de la
    personne servie et de l'installation : le passage du jour et `--send-only` le
    construisent de la même configuration, par le même `depuis_config`, et rendent donc
    le même pied.
    """

    #: Le nom qui signe la lettre.
    expediteur: str
    #: L'adresse du site, sans `/` final.
    site_url: str
    #: Le profil dont les destinataires reçoivent la lettre.
    username: str
    #: `None` quand il manque de quoi le signer : la lettre garde ses autres liens.
    lien_desabonnement: str | None = None
    #: L'identifiant du profil, que signent les liens de vote.
    profil_id: str = ""
    #: `None` quand il manque la clé ou l'identifiant : la lettre part sans demander d'avis.
    retour: LienRetour | None = None
    #: Le lien vers l'audio de la journée sur le site, en tête de lettre. Réglage de
    #: l'installation : `false` par défaut, la lettre ne porte aucun lien sur l'audio.
    audio_lien: bool = False
    #: Le fichier audio part-il en pièce jointe. `True` par défaut, comme avant la
    #: variable `RSSRESUME_AUDIO_FILE` ; `False` : la lettre ne joint plus rien.
    audio_file: bool = True

    def lien_audio(self, day: dt.date, nom: str) -> str:
        """L'URL de la route audio authentifiée du site pour ce fichier de la journée.

        La route est `/audio/[username]/[date]/[nom]` (voir `web/src/routes/audio/…`
        et `web/src/lib/lecteur.svelte.ts`) : les trois segments sont encodés comme le
        fait le site avec `encodeURIComponent`, un nom de profil ou de fichier qui
        porte un espace ou un accent ne doit pas couper l'URL.
        """
        return "{}/audio/{}/{}/{}".format(
            self.site_url,
            urllib.parse.quote(self.username, safe=""),
            urllib.parse.quote(day.isoformat(), safe=""),
            urllib.parse.quote(nom, safe=""),
        )

    def lien_journee(self, day: dt.date) -> str:
        """L'URL de la page de la journée sur le site : `/resumes/[username]/[date]`.

        C'est vers elle que la lettre renvoie : la page porte le lecteur audio et tout
        le contenu de la journée, sans exiger de route dédiée dans le client mail.
        """
        return "{}/resumes/{}/{}".format(
            self.site_url,
            urllib.parse.quote(self.username, safe=""),
            urllib.parse.quote(day.isoformat(), safe=""),
        )

    def liens_avis(self, day: dt.date) -> list[LienPied]:
        """« Utile » et « Pas utile » pour la journée `day`, ou rien sans de quoi les signer.

        Une méthode et non un champ : le pied de la personne ne dépend pas de la journée,
        ses liens de vote si. L'abonnement se construit une fois, la lettre lui donne sa date.
        """
        if self.retour is None or not self.profil_id:
            return []
        jeton = self.retour.jeton(self.profil_id, day)
        return [LienPied(avis.libelle, LienRetour.lien(self.site_url, jeton, avis)) for avis in Avis]

    @property
    def lien_resumes(self) -> str:
        return f"{self.site_url}/resumes"

    @property
    def lien_profil(self) -> str:
        return f"{self.site_url}/profil"

    @property
    def liens(self) -> list[LienPied]:
        liens = [
            LienPied("Mes résumés", self.lien_resumes),
            LienPied("Modifier mon profil", self.lien_profil),
        ]
        if self.lien_desabonnement:
            liens.append(LienPied("Se désabonner", self.lien_desabonnement))
        return liens

    @classmethod
    def depuis_config(cls, config: "AppConfig") -> "Abonnement | None":
        """L'abonnement de la personne servie, ou `None` quand il n'y a pas de site à citer.

        `None` sans `site_url`, une installation sans site n'a nulle part où renvoyer -
        et sans `username` : la configuration de l'installation n'est encore celle de
        personne. Le lien de désabonnement exige en plus la clé, l'identifiant et des
        destinataires ; s'il en manque un, la lettre part sans lui plutôt que sans pied.
        Les liens de vote n'exigent que la clé et l'identifiant : ils ne portent pas les
        adresses. Le lien vers l'audio de la journée n'exige que `site_url` : c'est la
        route authentifiée du site, pas un lien signé.
        """
        if not config.site_url or not config.username:
            return None
        lien = None
        if config.cle_signature and config.profil_id and config.smtp_to:
            desabonnement = Desabonnement(Signataire(config.cle_signature, OBJET_DESABONNEMENT))
            lien = desabonnement.lien(
                config.site_url, desabonnement.jeton(config.profil_id, config.smtp_to)
            )
        retour = None
        if config.cle_signature and config.profil_id:
            retour = LienRetour(Signataire(config.cle_signature, OBJET_RETOUR))
        nom, _ = email.utils.parseaddr(config.smtp_from or "")
        return cls(
            expediteur=nom.strip() or NOM_SERVICE,
            site_url=config.site_url.rstrip("/"),
            username=config.username,
            lien_desabonnement=lien,
            profil_id=config.profil_id or "",
            retour=retour,
            audio_lien=config.audio_lien,
            audio_file=config.audio_file,
        )


@dataclasses.dataclass(frozen=True)
class Lettre:
    """L'email d'une journée, prêt à partir sous ses deux formes."""

    #: La journée que la lettre raconte. C'est elle que le titre et l'objet nomment.
    day: dt.date
    sections: list[Section]
    ephemeride: Ephemeride | None = None
    #: L'heure de composition, dans le pied de page. Passée plutôt que lue à l'affichage :
    #: `text` et `html` doivent rendre deux fois la même chose sur le même objet.
    generated_at: dt.datetime | None = None
    #: Le jour de l'envoi, sur lequel l'introduction s'ouvre. Distinct de `day` tous les
    #: matins, puisque le passage de 7 h raconte la veille.
    sent_on: dt.date | None = None
    #: L'audio unique de la journée, en mode `global`. `None` en mode `category`, où ce
    #: sont les sections qui portent chacune le leur. Les deux ne coexistent jamais.
    montage: Montage | None = None
    #: Durée mesurée de cet audio, `None` si le fichier manque ou n'est pas lisible.
    montage_secondes: float | None = None
    #: Qui écrit et comment régler ou arrêter, au pied. `None` : un pied sans liens, celui
    #: que montre le site, qui n'a pas à se renvoyer à lui-même.
    abonnement: Abonnement | None = None

    @classmethod
    def compose(
        cls,
        day: dt.date,
        digests: list[CategoryDigest],
        ephemeride: Ephemeride | None = None,
        generated_at: dt.datetime | None = None,
        montage: Montage | None = None,
        abonnement: Abonnement | None = None,
    ) -> "Lettre":
        """Compose la lettre. `day` est la journée racontée, pas celle de l'envoi.

        Le jour de l'envoi est celui de l'éphéméride, et non un second paramètre :
        elle porte déjà la fête et le fait de cette date, et les trois doivent parler
        du même jour. Sans éphéméride, c'est le moment de la composition qui fait foi.

        `montage` est le seul paramètre qui change la forme de la lettre : avec lui, une
        seule pièce jointe et une seule durée, annoncées une fois sous l'introduction.
        Les sections gardent tout le reste, leur texte, leurs ancres, leurs deux listes.

        Les sections suivent le tri naturel de leur catégorie, « 2 … » avant « 11 … » -
        parce que le site relit cette même lettre pour afficher la journée : un ordre
        différent entre l'email et la page serait un ordre dont on ne sait plus lequel
        est le bon. C'est aussi le seul point de tri, ce qui couvre l'email du jour,
        le `--send-only` et le site d'un seul geste.
        """
        moment = generated_at or dt.datetime.now().astimezone()
        # Les liens sont dédoublonnés par URL sur la lettre entière, la première
        # occurrence gardée : un même sujet ne se répète pas d'une section à l'autre.
        vus: set[str] = set()
        sections = []
        for digest in sorted(digests, key=lambda d: cle_tri_naturel(d.category)):
            section = Section.from_digest(digest)
            sections.append(
                dataclasses.replace(
                    section,
                    links=_dedoublonner_liens(section.links, vus),
                    watchlist=_dedoublonner_liens(section.watchlist, vus),
                )
            )
        return cls(
            day=day,
            sections=sections,
            ephemeride=ephemeride,
            generated_at=moment,
            sent_on=ephemeride.jour if ephemeride else moment.date(),
            montage=montage,
            # Mesurée ici pour la même raison que celle des sections : c'est le seul
            # instant où le fichier est certainement écrit, après une exécution comme
            # au renvoi d'une journée passée.
            montage_secondes=duration.seconds(montage.audio_path if montage else None),
            abonnement=abonnement,
        )

    def envoyer(self, sender: "EmailSenderProtocol") -> None:
        """Confie la lettre à l'expéditeur, sous ses deux formes et avec son désabonnement.

        Ici et non dans chacun des deux chemins d'envoi : l'URL des en-têtes
        `List-Unsubscribe` doit être celle du pied, et un seul appel garantit qu'elles ne
        divergent pas.
        """
        sender.send(
            subject=self.subject,
            body=self.text,
            attachments=self.attachments,
            html=self.html,
            desabonnement=self.abonnement.lien_desabonnement if self.abonnement else None,
        )

    # -- l'audio de la journée, quand il n'y en a qu'un ----------------------

    @property
    def montage_path(self) -> pathlib.Path | None:
        """Le fichier de l'audio de journée, `None` s'il n'y en a pas ou plus."""
        return self.montage.audio_path if self.montage else None

    @property
    def _lien_audio_actif(self) -> bool:
        """Le bloc audio de tête existe-t-il : réglage posé et montage présent.

        En mode `global` seulement (quand il y a un montage) et seulement quand
        l'installation a posé `RSSRESUME_AUDIO_LIEN` : en mode `category`, aucun bloc
        n'est ajouté. La pièce jointe, elle, ne part que si `audio_file` est vrai.
        """
        return (
            self.abonnement is not None
            and self.abonnement.audio_lien
            and self.montage_path is not None
        )

    @property
    def lien_journee_haut(self) -> str | None:
        """Le lien vers la page de la journée sur le site, `None` quand il n'y en a pas.

        C'est le lien annoncé en tête de lettre : la page `/resumes/…` porte le lecteur
        et le contenu, et ne dépend pas d'une route lue depuis le client mail.
        """
        if not self._lien_audio_actif:
            return None
        return self.abonnement.lien_journee(self.day)

    @property
    def lien_audio_haut(self) -> str | None:
        """L'URL directe du mp3 de la journée, `None` quand il n'y en a pas.

        C'est la source du lecteur audio embarqué dans le HTML : la route `/audio/…`
        du site ne sert le fichier qu'à un compte connecté, la lettre le dit.
        """
        if not self._lien_audio_actif:
            return None
        return self.abonnement.lien_audio(self.day, self.montage_path.name)

    @property
    def montage_ecoute(self) -> str | None:
        return duree(self.montage_secondes)

    @property
    def _joint_audio(self) -> bool:
        """Le fichier audio part-il en pièce jointe. `True` sans abonnement, comme avant
        le réglage : le site relit la lettre sans abonnement et garde ses mentions."""
        return self.abonnement is None or self.abonnement.audio_file

    @property
    def _annonce_audio(self) -> str | None:
        """`Pièce jointe : journee.mp3, 12 min`, la seule mention du fichier.

        Une ligne pour la lettre entière, et non une par section : en mode `global` le
        message ne porte qu'un fichier, et le nommer sous chaque catégorie donnerait six
        fois le même nom sans rien apprendre. La durée y est jointe parce que c'est ici
        qu'elle sert, juste avant de décider d'écouter. Aucun fichier joint, aucune
        annonce : ce qui n'est pas joint ne doit pas être nommé comme s'il l'était.
        """
        if not self._joint_audio:
            return None
        nom = self.montage_path.name if self.montage_path else None
        if not nom:
            return None
        ecoute = self.montage_ecoute
        return f"{PIECE_JOINTE} {nom}" + (f", {ecoute}" if ecoute else "")

    # -- ce que l'expéditeur demande ----------------------------------------

    @property
    def subject(self) -> str:
        """L'objet : la date, et le temps que la lettre coûte à écouter.

        Le temps d'écoute est là parce que c'est là qu'il sert, dans la liste des
        messages, avant d'ouvrir, quand on décide si on a le temps maintenant. Le
        décompte des catégories, lui, n'y est pas : il ne change pas cette décision, et
        un objet chargé se fait couper par le client avant d'être lu. Il reste dans le
        sous-titre, où on le lit une fois la lettre ouverte.
        """
        if not self.sections:
            return f"{TITRE} du {date_courte(self.day)}, aucun article"
        total = duree(self.total_secondes)
        return f"{TITRE} du {date_courte(self.day)}" + (f", {total} d'écoute" if total else "")

    @property
    def attachments(self) -> list[pathlib.Path]:
        """Les fichiers joints : celui de la journée, ou ceux des catégories.

        Jamais les deux : un mode produit l'un, l'autre mode produit les autres. La
        condition porte donc sur le montage, et les sections restent la règle générale.
        Aucun fichier quand l'installation a posé `RSSRESUME_AUDIO_FILE=false` : la
        lettre part alors sans pièce jointe du tout.
        """
        if not self._joint_audio:
            return []
        if self.montage_path:
            return [self.montage_path]
        return [section.audio_path for section in self.sections if section.audio_path]

    # -- les chiffres du sous-titre et du pied ------------------------------

    @property
    def total_secondes(self) -> float | None:
        """La durée d'écoute annoncée, `None` si rien n'a pu être mesuré.

        En mode `global` c'est celle du seul fichier ; sinon la somme des catégories.
        Dans les deux cas, c'est le temps que la lettre coûte à écouter en entier, ce
        que l'objet promet, et ce sur quoi on décide de l'ouvrir maintenant ou plus tard.
        """
        if self.montage:
            return self.montage_secondes
        mesurees = [s.secondes for s in self.sections if s.secondes is not None]
        return sum(mesurees) if mesurees else None

    @property
    def racontees(self) -> int:
        """Le nombre de catégories qui ont vraiment quelque chose à raconter."""
        return sum(1 for section in self.sections if section.racontee)

    @property
    def _decompte(self) -> str:
        """`4/5 catégories` : ce qui est raconté, sur ce qui a été relevé.

        Les deux nombres et pas seulement le second : une journée où deux catégories
        sur six ont produit un résumé n'est pas la même qu'une journée pleine, et le
        seul total le cachait. L'écart se lit d'un coup d'œil, et c'est lui qui dit
        s'il faut aller regarder un seuil.
        """
        total = len(self.sections)
        return f"{self.racontees}/{total} catégorie{'s' if total > 1 else ''}"

    @property
    def _detail_ecoute(self) -> str:
        """Le temps d'écoute catégorie par catégorie, la matière de l'info-bulle."""
        return " · ".join(
            f"{section.category} {section.ecoute}"
            for section in self.sections
            if section.ecoute
        )

    @property
    def _sous_titre(self) -> str:
        total = duree(self.total_secondes)
        return self._decompte + (f" · {total} d'écoute" if total else "")

    @property
    def _ouverture(self) -> str:
        """La première ligne de l'introduction : le jour de l'envoi, et sa fête.

        La fête est en apposition derrière la date, « Vendredi 28 août 2026, saint
        Augustin. », parce que c'est ainsi qu'une page de calendrier se lit, et que la
        tournure marche aussi bien pour un saint que pour la Toussaint ou Noël.
        """
        jour = self.sent_on or self.day
        fete = (self.ephemeride.fete if self.ephemeride else "").strip()
        return date_longue(jour).capitalize() + (f", {fete}." if fete else ".")

    @property
    def _fait(self) -> str:
        """La seconde ligne : ce qui s'est passé à cette date. Vide s'il n'y a rien."""
        return (self.ephemeride.texte if self.ephemeride else "").strip()

    @property
    def _introduction(self) -> list[str]:
        """L'introduction, une ligne par idée, et la coupure décidée ici.

        Deux lignes et non un paragraphe : d'un seul tenant, la date, la fête et le
        fait se suivaient sans respiration et le retour à la ligne tombait au hasard de
        la largeur, au milieu de la date sur un téléphone. En les séparant, la seule
        coupure imposée est celle qu'on a choisie ; les lignes peuvent encore se replier
        sur un écran étroit, mais chacune dans son coin.
        """
        return [ligne for ligne in (self._ouverture, self._fait) if ligne]

    @property
    def _pied(self) -> list[str]:
        """Les lignes du pied de page, dans l'ordre, déjà décidées mais pas encore mises en forme."""
        retenus = sum(len(section.links) for section in self.sections)
        surveilles = sum(len(section.watchlist) for section in self.sections)
        lignes = [
            f"{self._decompte} · {retenus} article{'s' if retenus > 1 else ''} retenu"
            f"{'s' if retenus > 1 else ''} · {surveilles} à surveiller"
        ]
        if self.attachments:
            nombre = len(self.attachments)
            lignes.append(
                f"{nombre} résumé{'s' if nombre > 1 else ''} audio en pièce"
                f"{'s' if nombre > 1 else ''} jointe{'s' if nombre > 1 else ''}."
            )
        if self.generated_at:
            lignes.append(f"Composée le {self.generated_at.strftime('%d/%m/%Y à %H:%M')}.")
        if self.abonnement:
            # Qui écrit, et pourquoi à cette adresse : ce qu'un lecteur qui n'a rien
            # demandé lui-même, un destinataire ajouté par un autre, cherche d'abord,
            # avant de décider si c'est un indésirable.
            lignes.append(f"Envoyée par {self.abonnement.expediteur}, {self.abonnement.site_url}.")
            lignes.append(
                "Vous la recevez parce que cette adresse est destinataire du profil "
                f"« {self.abonnement.username} »."
            )
        return lignes

    @property
    def _liens_pied(self) -> list[LienPied]:
        """Les liens du pied, à part des lignes : le HTML en fait des ancres, le texte des URL."""
        return self.abonnement.liens if self.abonnement else []

    @property
    def _liens_avis(self) -> list[LienPied]:
        """« Utile » et « Pas utile » pour la journée racontée, `day`, pas `sent_on` : c'est
        la journée du titre qu'on juge, et c'est elle que `/resumes` affiche."""
        return self.abonnement.liens_avis(self.day) if self.abonnement else []

    @property
    def _pied_texte(self) -> str:
        """Le pied en texte seul : ses lignes, la question et ses deux liens, puis une URL par ligne.

        Une URL par ligne et en entier : c'est ce qu'un client texte rend cliquable.
        """
        avis = self._liens_avis
        lignes = [
            *self._pied,
            *([QUESTION_AVIS] if avis else []),
            *(f"{lien.libelle} : {lien.url}" for lien in [*avis, *self._liens_pied]),
        ]
        # Un bloc et non des blocs : ses lignes se suivent, là où les sections respirent.
        # Trois lignes espacées auraient l'air de trois sections.
        return "-" * 60 + "\n" + "\n".join(lignes)

    @property
    def _pied_html(self) -> str:
        lignes = "<br>".join(_e(ligne) for ligne in self._pied)
        avis = " · ".join(_lien_pied_html(lien) for lien in self._liens_avis)
        liens = " · ".join(_lien_pied_html(lien) for lien in self._liens_pied)
        return (
            lignes
            + (f"<br>{_e(QUESTION_AVIS)} {avis}" if avis else "")
            + (f"<br>{liens}" if liens else "")
        )

    # -- rendu texte ---------------------------------------------------------

    @property
    def text(self) -> str:
        """La lettre en texte seul : le repli, et la seule version que l'audio résume.

        Volontairement pauvre en décor, deux ou trois filets, aucune tentative de
        reproduire la mise en page. Un client texte n'a pas besoin d'un dessin, il a
        besoin que les liens soient sur leur propre ligne et que les titres se voient.
        """
        # L'introduction garde ses deux lignes ici aussi : c'est la même coupure que
        # celle du HTML, et un client texte n'a pas de largeur connue non plus.
        introduction = "\n".join(self._introduction)
        if not self.sections:
            # Le pied aussi : une journée vide part chez les mêmes lecteurs, qui doivent
            # pouvoir l'arrêter tout autant. La date en toutes lettres, comme le titre.
            entete = f"{TITRE.upper()} DU {date_courte(self.day).upper()}"
            if self.lien_journee_haut:
                entete += (
                    f"\n\n{LIEN_AUDIO} : {self.lien_journee_haut}"
                    f"\n{FICHIER_AUDIO} ({NOTE_CONNEXION}) : {self.lien_audio_haut}"
                )
            return (
                f"{entete}\n\n"
                f"{introduction}\n\nAucun article trouvé pour le {date_longue(self.day)}.\n\n"
                f"{self._pied_texte}\n"
            )
        blocs = [
            f"{TITRE.upper()} DU {date_courte(self.day).upper()}",
            self._sous_titre + (f"\n{self._detail_ecoute}" if self._detail_ecoute else ""),
        ]

        # Le lien vers la page de la journée sur le site, posé après le bloc titre et
        # avant l'introduction : c'est la première chose à voir. Le fichier audio direct
        # est donné à côté, avec la mention de connexion requise : la route /audio/… du
        # site ne sert qu'un compte connecté. La pièce jointe ne part que si
        # `audio_file` est vrai.
        if self.lien_journee_haut:
            blocs.append(
                f"{LIEN_AUDIO} : {self.lien_journee_haut}\n"
                f"{FICHIER_AUDIO} ({NOTE_CONNEXION}) : {self.lien_audio_haut}"
            )
        blocs.append(introduction)
        # L'audio de la journée s'annonce une fois, ici, avant les sections : il ne
        # relève d'aucune d'elles. En mode par catégorie, la ligne n'existe pas et
        # chaque section nomme son fichier comme avant.
        if self._annonce_audio:
            blocs.append(self._annonce_audio)
        blocs.extend(self._section_texte(section) for section in self.sections)
        blocs.append(self._pied_texte)
        return "\n\n".join(blocs).rstrip() + "\n"

    def _section_texte(self, section: Section) -> str:
        titre = section.category.upper()
        if section.ecoute:
            titre += f", {section.ecoute}"
        lignes = ["=" * 60, titre]
        # Un résumé vide n'ouvre pas un blanc : les journaux écrits avant que le texte
        # du résumé y soit conservé se renvoient sans lui, et la section n'a alors plus
        # que ses liens à montrer.
        if section.summary_text.strip():
            lignes.extend(["", section.summary_text.strip()])
        for entete, liens in (("À lire :", section.links), ("À surveiller :", section.watchlist)):
            if liens:
                lignes.extend(["", entete])
                lignes.extend(_lien_texte(lien) for lien in liens)
        if section.audio_name and self._joint_audio:
            # En dernier : c'est une référence, pas du contenu. Elle ferme la section.
            # Pas de fichier joint, pas de mention : la section ne nomme que ce qui part.
            lignes.extend(["", f"{PIECE_JOINTE} {section.audio_name}"])
        return "\n".join(lignes)

    # -- rendu HTML ----------------------------------------------------------

    @property
    def html(self) -> str:
        """La lettre en HTML, styles en ligne : aucun client mail ne lit une feuille externe.

        Largeur bornée, une colonne, pas de flottant ni de grille, ce qui traverse
        Outlook comme Gmail comme un téléphone. Le bloc `<style>` ne sert qu'au mode
        sombre, que les clients qui l'ignorent ignorent sans dommage.
        """
        corps = "\n".join(self._section_html(section) for section in self.sections) or _vide(
            self.day
        )
        return _DOCUMENT.format(
            titre=_e(f"{TITRE} du {date_courte(self.day)}"),
            entete=self._entete_html(),
            lien_audio=self._lien_audio_html(),
            introduction=self._introduction_html(),
            sections=corps,
            pied=self._pied_html,
        )

    def _lien_audio_html(self) -> str:
        """Le bloc audio de tête, entre l'en-tête et l'introduction.

        Un bouton vers la page de la journée, un lecteur `<audio>` dont la source est
        l'URL directe du mp3, et la mention de connexion : la route `/audio/…` ne sert
        le fichier qu'à un compte connecté au site, un client mail sans session ne lira
        rien. Vide quand le bloc du haut n'existe pas.
        """
        if not self.lien_journee_haut:
            return ""
        return _LIEN_AUDIO.format(
            url_page=_e(self.lien_journee_haut),
            url_audio=_e(self.lien_audio_haut),
            libelle=_e(LIEN_AUDIO),
            note=_e(f"{FICHIER_AUDIO} : {NOTE_CONNEXION}."),
        )

    def _entete_html(self) -> str:
        """Le titre au-dessus de la boîte, le sous-titre et les durées dedans.

        Le titre est sorti du bandeau : posé sur le fond de la page, en encre sombre, il
        se lit comme le nom du message et non comme le premier élément d'un encart. Le
        bandeau ne porte plus que ce qui décrit la livraison du jour, combien de
        catégories parlent, et pour combien de temps d'écoute.

        Le détail des durées est à la fois en info-bulle et en pastilles, et pas l'un ou
        l'autre : `title` ne survit ni au téléphone ni à la plupart des clients mail,
        les pastilles se lisent partout. L'attribut est le supplément de ceux qui
        survolent, jamais le support de l'information.
        """
        detail = self._detail_ecoute
        infobulle = f' title="{_e(detail)}"' if detail else ""
        pastilles = "".join(
            _PASTILLE.format(texte=_e(f"{section.category} · {section.ecoute}"))
            for section in self.sections
            if section.ecoute
        )
        return _ENTETE.format(
            titre=_e(f"{TITRE} du {date_courte(self.day)}"),
            sous_titre=_e(self._sous_titre),
            infobulle=infobulle,
            pastilles=f'<div style="margin-top:14px;line-height:2.1;">{pastilles}</div>'
            if pastilles
            else "",
        )

    def _introduction_html(self) -> str:
        """L'introduction, une ligne par bloc, et la date rendue insécable.

        Les espaces de la date sont remplacées par des espaces insécables : sur un
        téléphone, « Vendredi 28 août 2026 » coupé entre le mois et l'année se lit
        comme une erreur de composition. La fête, elle, reste sécable, « sainte Thérèse
        de l'Enfant-Jésus » déborderait un écran étroit si on la liait tout entière.
        """
        lignes = []
        for rang, ligne in enumerate(self._introduction):
            corps = _e(ligne)
            if rang == 0:
                # La première ligne commence par la date : on ne lie que jusqu'à la
                # virgule qui introduit la fête, s'il y en a une.
                date, virgule, reste = corps.partition(",")
                corps = date.replace(" ", "&nbsp;") + virgule + reste
            lignes.append(_INTRODUCTION_LIGNE.format(corps=corps, style=_INTRO_STYLES[rang > 0]))
        if self._annonce_audio:
            # Sous l'introduction et non dans une section : le fichier porte la journée
            # entière. Même traitement qu'ailleurs, le nom en chasse fixe, jamais un
            # lien, aucun client mail n'ouvrant une pièce jointe depuis le corps.
            lignes.append(_ANNONCE_AUDIO.format(texte=_e(self._annonce_audio)))
        return "".join(lignes)

    def _section_html(self, section: Section) -> str:
        badge = (
            _BADGE.format(texte=_e(section.ecoute))
            if section.ecoute
            else ""
        )
        return _SECTION.format(
            categorie=_e(section.category),
            badge=badge,
            # Les liens retenus SEULEMENT : ce sont eux que le résumé raconte, et un
            # article dont il n'a pas parlé n'a aucun mot à quoi s'accrocher.
            resume=_resume_html(section.summary_text, section.links),
            liens=self._liens_html("À lire", section.links, "#1a4fa0")
            + self._liens_html("À surveiller", section.watchlist, "#6b7280"),
            # Pas un lien : aucun client mail n'ouvre une pièce jointe depuis le corps
            # du message, et un lien inerte se lit comme un lien cassé. Le nom seul
            # suffit à faire le rapprochement avec le bandeau des pièces jointes. Pas de
            # fichier joint, pas de mention.
            audio=_AUDIO.format(etiquette=_e(PIECE_JOINTE), fichier=_e(section.audio_name))
            if section.audio_name and self._joint_audio
            else "",
        )

    @staticmethod
    def _liens_html(entete: str, liens: list[Link], couleur: str) -> str:
        """Une liste de liens sous son en-tête, rien du tout si la liste est vide.

        Les deux listes ont la même forme et deux couleurs : ce qui a été raconté et ce
        qui ne l'a pas été doivent se distinguer d'un coup d'œil, sans qu'on ait à lire
        l'en-tête pour savoir dans laquelle on se trouve.
        """
        if not liens:
            return ""
        items = "".join(_lien_html(lien, couleur) for lien in liens)
        return _LISTE.format(entete=_e(entete), items=items, couleur=couleur)


# -- gabarits ----------------------------------------------------------------
#
# Des chaînes à trous et non un moteur de gabarits : le HTML d'un email est figé, pas
# de boucle, pas de condition, pas d'héritage, et une dépendance de plus pour six
# blocs ne se justifierait pas. Les styles sont en ligne parce que Gmail supprime tout
# ce qui vit dans un `<style>`, à l'exception notable des requêtes média.


def _e(value: str) -> str:
    """Échappement HTML. Titres et sources viennent des flux : ils sont hostiles par défaut."""
    return html.escape(value or "", quote=True)


def _dedoublonner_liens(liens: list[Link], vus: set[str]) -> list[Link]:
    """Les liens dont l'URL n'a pas encore été vue, la première occurrence gardée.

    `vus` est partagée par toute la lettre : un même sujet peut apparaître dans deux
    sections (un article retenu dans une catégorie, le même lien en « à surveiller »
    d'une autre, ou un renvoi d'une journée produite avant le dédoublonnage), et
    l'email ne le montre qu'une fois. Un lien sans URL n'est pas dédoublonné, il n'a
    pas de clé à partager.
    """
    resultat = []
    for lien in liens:
        if lien.url:
            if lien.url in vus:
                continue
            vus.add(lien.url)
        resultat.append(lien)
    return resultat


def _lien_texte(lien: Link) -> str:
    """Un article de la version texte : son URL en dessous, si elle mène à une page web.

    Un client mail rend cliquable une URL nue aussi bien qu'un `href` : la version texte
    passe par le même filtre que le HTML, sinon elle resterait la porte de derrière.
    Titre et source sont ramenés à une ligne pour la même raison : un saut de ligne venu
    du flux y glisserait une URL nue, que le client rendrait cliquable.
    """
    ligne = f"- {_une_ligne(lien.title)} ({_une_ligne(lien.source)})"
    url = lien_sur(lien.url)
    return f"{ligne}\n  {url}" if url else ligne


def _une_ligne(texte: str) -> str:
    return " ".join((texte or "").split())


def _lien_html(lien: Link, couleur: str) -> str:
    """Un article de liste ; son titre seul quand son URL n'est pas une page web.

    Le titre reste : l'article a été retenu, le lecteur doit savoir qu'il existe. Seul
    le lien saute, un `javascript:` venu d'un flux traverse l'échappement HTML intact.
    """
    url = lien_sur(lien.url)
    gabarit = _LIEN if url else _LIEN_SANS_URL
    return gabarit.format(
        url=_e(url or ""), titre=_e(lien.title), source=_e(lien.source), couleur=couleur
    )


def _lien_pied_html(lien: LienPied) -> str:
    return (
        f'<a href="{_e(lien.url)}" style="color:#6b7280;text-decoration:underline;">'
        f"{_e(lien.libelle)}</a>"
    )


def _resume_html(texte: str, liens: list[Link] | None = None) -> str:
    """Le résumé, ses paragraphes en `<p>`, ses retours simples en `<br>`, ses liens posés.

    Le texte vient du modèle et part aussi en synthèse vocale : il est écrit pour être
    lu à voix haute, sans balisage. Sa seule structure est le passage à la ligne, et
    c'est celle-là qu'on transpose.

    Les liens des articles retenus sont posés dessus après coup, sur le groupe de mots
    qui rappelle leur titre (`ancres.py`). Le texte n'est pas modifié d'un caractère -
    la voix lit le même, et l'URL vient de la sélection : un lien mal placé reste un
    lien juste. Ceux qui ne trouvent pas où se poser restent dans la liste « À lire ».

    Les articles à URL refusée sont écartés avant l'ancrage et non au rendu : sinon l'un
    d'eux pourrait prendre le groupe de mots qu'un article sain aurait obtenu, et le
    résumé perdrait un lien juste pour ne rien poser à la place.
    """
    surs = [lien for lien in liens or [] if lien_sur(lien.url)]
    segments = ancres.ancrer((texte or "").strip(), surs)
    return "".join(
        f'<p style="margin:0 0 14px;font-size:15px;line-height:1.62;color:#1f2937;">'
        f"{''.join(_segment_html(segment) for segment in bloc)}</p>"
        for bloc in _blocs(segments)
    )


def _blocs(segments: list[ancres.Segment]) -> list[list[ancres.Segment]]:
    """Les segments regroupés en paragraphes, sur les lignes vides du texte nu.

    Le découpage en paragraphes vient après l'ancrage et non avant : les liens se
    placent sur le résumé entier, et c'est seulement une fois qu'ils sont placés qu'on
    sait où couper sans passer au travers de l'un d'eux. Un segment qui porte un lien
    n'est jamais coupé, l'ancre ne traverse pas une ligne vide, par construction.
    """
    blocs: list[list[ancres.Segment]] = [[]]
    for segment in segments:
        if segment.url:
            blocs[-1].append(segment)
            continue
        morceaux = segment.texte.split("\n\n")
        blocs[-1].append(ancres.Segment(morceaux[0]))
        blocs.extend([ancres.Segment(morceau)] for morceau in morceaux[1:])
    return [_rogne(bloc) for bloc in blocs if "".join(s.texte for s in bloc).strip()]


def _rogne(bloc: list[ancres.Segment]) -> list[ancres.Segment]:
    """Le paragraphe sans ses blancs de bord, ceux que la coupe vient de laisser."""
    tete, *reste = bloc
    bloc = [dataclasses.replace(tete, texte=tete.texte.lstrip()), *reste] if not tete.url else bloc
    queue = bloc[-1]
    if not queue.url:
        bloc = [*bloc[:-1], dataclasses.replace(queue, texte=queue.texte.rstrip())]
    return [segment for segment in bloc if segment.texte or segment.url]


def _segment_html(segment: ancres.Segment) -> str:
    """Un morceau de résumé, échappé, et enveloppé d'un lien s'il en porte un.

    L'échappement se fait ici et pas avant : le découpage travaille sur le texte brut,
    ce qui lui évite d'avoir à reconnaître une entité HTML au milieu d'un nom propre.
    """
    corps = _e(segment.texte).replace(chr(10), "<br>")
    if not segment.url:
        return corps
    return (
        f'<a href="{_e(segment.url)}" '
        f'style="color:#1a4fa0;text-decoration:underline;'
        f'text-underline-offset:2px;text-decoration-thickness:1px;">{corps}</a>'
    )


def _vide(day: dt.date) -> str:
    return (
        f'<p style="margin:0;padding:28px 0;text-align:center;color:#6b7280;font-size:15px;">'
        f"Aucun article trouvé pour le {_e(date_longue(day))}.</p>"
    )


_PASTILLE = (
    '<span style="display:inline-block;padding:4px 11px;margin:0 6px 0 0;'
    'border:1px solid rgba(255,255,255,0.28);border-radius:999px;'
    'font-size:12px;color:#e8eefc;white-space:nowrap;">{texte}</span>'
)

_BADGE = (
    '<span style="display:inline-block;padding:3px 10px;margin-left:10px;'
    'background:#eef2f9;border-radius:999px;font-size:12px;font-weight:500;'
    'color:#41577f;vertical-align:middle;white-space:nowrap;">{texte}</span>'
)

_LIEN = (
    '<li style="margin:0 0 9px;">'
    '<a href="{url}" style="color:{couleur};text-decoration:none;font-weight:500;">{titre}</a>'
    '<span style="color:#9ca3af;font-size:13px;">, {source}</span>'
    "</li>"
)

_LIEN_SANS_URL = (
    '<li style="margin:0 0 9px;">'
    '<span style="color:{couleur};font-weight:500;">{titre}</span>'
    '<span style="color:#9ca3af;font-size:13px;">, {source}</span>'
    "</li>"
)

_LISTE = (
    '<div style="margin:18px 0 0;">'
    '<div style="font-size:11px;font-weight:700;letter-spacing:0.09em;'
    'text-transform:uppercase;color:{couleur};margin-bottom:9px;">{entete}</div>'
    '<ul style="margin:0;padding-left:19px;font-size:14px;line-height:1.5;">{items}</ul>'
    "</div>"
)

#: Le fichier audio de la catégorie, en pied de section. Le nom en chasse fixe : c'est
#: une référence à retrouver à l'identique dans le bandeau des pièces jointes, pas une
#: phrase à lire. Un filet léger le détache du contenu sans ouvrir une nouvelle section.
_AUDIO = (
    '<div style="margin:18px 0 0;padding-top:13px;border-top:1px solid #eef1f6;'
    'font-size:12px;color:#9ca3af;">{etiquette} '
    '<span style="font-family:ui-monospace,SFMono-Regular,Consolas,monospace;'
    'color:#6b7280;">{fichier}</span></div>'
)

#: L'audio de la journée, annoncé sous l'introduction. Discret : c'est une référence à
#: retrouver dans le bandeau des pièces jointes, pas un titre.
_ANNONCE_AUDIO = (
    '<p style="margin:14px 0 0;font-size:12px;color:#9ca3af;'
    'font-family:ui-monospace,SFMono-Regular,Consolas,monospace;">{texte}</p>'
)

#: Le bloc audio de tête, entre l'en-tête et l'introduction : un bouton vers la page
#: de la journée, puis un lecteur embarqué dont la source est l'URL directe du mp3
#: (route authentifiée /audio/…), et la mention de connexion requise. La pièce jointe
#: reste attachée à côté, son nom n'est pas un lien.
_LIEN_AUDIO = """
      <tr><td style="padding:0 4px 18px;">
        <a href="{url_page}" style="display:block;background:#1a4fa0;border-radius:10px;
           padding:13px 18px;text-align:center;color:#ffffff;font-size:15px;
           font-weight:600;text-decoration:none;">{libelle}</a>
        <audio controls preload="none" src="{url_audio}"
               style="display:block;width:100%;margin-top:10px;"></audio>
        <p style="margin:8px 0 0;font-size:12px;line-height:1.5;color:#8a93a5;">{note}</p>
      </td></tr>"""

_SECTION = """
      <tr><td style="padding:0 0 14px;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
               style="background:#ffffff;border:1px solid #e3e8ef;border-radius:10px;">
          <tr><td style="padding:22px 24px 24px;">
            <h2 style="margin:0 0 14px;font-size:17px;font-weight:600;color:#0f1b33;">
              {categorie}{badge}
            </h2>
            {resume}{liens}{audio}
          </td></tr>
        </table>
      </td></tr>"""

#: Les deux lignes de l'introduction. La première porte la date et la fête, en encre
#: pleine ; la seconde le fait, en retrait et en italique. Deux blocs et non un `<br>` :
#: la marge se règle alors entre eux, et chacun se replie pour son compte.
_INTRO_STYLES = {
    False: "margin:0 0 5px;font-size:15px;line-height:1.5;color:#2b3648;font-weight:600;",
    True: "margin:0;font-size:15px;line-height:1.6;color:#5a6478;font-style:italic;",
}

_INTRODUCTION_LIGNE = '<p style="{style}">{corps}</p>'

_ENTETE = """
      <tr><td style="padding:0 2px 16px;">
        <h1 style="margin:0;font-size:26px;font-weight:600;color:#0f1b33;
                   letter-spacing:-0.3px;line-height:1.2;">
          {titre}
        </h1>
      </td></tr>
      <tr><td style="background:#0f1b33;border-radius:10px;padding:18px 22px;">
        <div{infobulle} style="margin:0;font-size:14px;color:#c3d1ea;">{sous_titre}</div>
        {pastilles}
      </td></tr>"""

_DOCUMENT = """<!DOCTYPE html>
<html lang="fr"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<meta name="supported-color-schemes" content="light">
<title>{titre}</title>
</head>
<body style="margin:0;padding:0;background:#eef1f6;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="background:#eef1f6;">
  <tr><td align="center" style="padding:24px 12px 32px;">
    <table role="presentation" width="640" cellpadding="0" cellspacing="0" border="0"
           style="width:100%;max-width:640px;font-family:-apple-system,BlinkMacSystemFont,
                  'Segoe UI',Roboto,Helvetica,Arial,sans-serif;">
{entete}
{lien_audio}
      <tr><td style="padding:20px 4px 22px;">{introduction}</td></tr>
{sections}
      <tr><td style="padding:22px 6px 0;border-top:1px solid #dde3ec;">
        <p style="margin:0;font-size:12px;line-height:1.75;color:#8a93a5;">{pied}</p>
      </td></tr>
    </table>
  </td></tr>
</table>
</body></html>
"""
