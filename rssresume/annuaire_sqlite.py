"""Les profils en base SQLite : la source qu'éditent le site et l'API.

Le dossier de `{username}.json` suffisait tant qu'une personne éditait ses fichiers à la
main. Dès qu'un site les écrit pendant que la tournée les lit, il faut ce qu'un dossier ne
donne pas : une écriture qui se voit entière ou pas du tout, un nom qui ne peut pas être
pris deux fois, et une date de modification qu'on n'a pas à déduire du disque.

SQLite et non un serveur de base : le projet tourne sur la bibliothèque standard, et la
base vit dans le même volume que la sortie. Deux processus y accèdent, le travailleur
quotidien qui lit, l'API qui écrit, d'où le mode WAL : un lecteur n'y bloque jamais un
écrivain, ni l'inverse.

Le document stocké est celui que `profil_depuis_dict` accepte, `id` compris : il est validé
à l'écriture, pour que l'API refuse ce que la tournée refuserait, et de nouveau à la
lecture, parce qu'une base se modifie aussi à la main.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import json
import pathlib
import sqlite3
from typing import TYPE_CHECKING, Iterable, Iterator

from rssresume.axes import CLE_AXES
from rssresume.categories import Catalogue, CatalogueOuvert
from rssresume.certfr.stack import CLE_STACK
from rssresume.profil import (
    CLE_CATEGORIES,
    CLE_DESACTIVE,
    CLE_GABARIT,
    CLE_EMAIL,
    CLE_FLUX_EXCLUS,
    CLE_GABARIT,
    CLE_ID,
    CLE_PRENOM,
    CLE_PROFIL,
    CLE_SECURITE,
    CLE_VOIX,
    SECURITE_PAR_DEFAUT,
    Annuaire,
    Profil,
    id_valide,
    nouvel_id,
    profil_depuis_dict,
    valider_username,
)
from rssresume.retours import Avis, Retour

if TYPE_CHECKING:
    from rssresume.desabonnement import Demande

#: Attente maximale d'un verrou d'écriture, en millisecondes. Une écriture de l'API dure
#: quelques millisecondes ; cinq secondes couvrent une rafale sans laisser une requête
#: pendre indéfiniment.
ATTENTE_VERROU_MS = 5000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS profils (
    id         TEXT PRIMARY KEY NOT NULL,
    username   TEXT NOT NULL UNIQUE,
    document   TEXT NOT NULL,
    cree_le    TEXT NOT NULL,
    modifie_le TEXT NOT NULL
)
"""

#: Le catalogue des catégories, une ligne par libellé FreshRSS. Le document est l'entrée
#: sous sa forme d'échange (`CategorieCatalogue.en_document`), comme `profils.document` :
#: une seule validation, `Catalogue.depuis_document`, pour le fichier et pour la base.
_SCHEMA_CATEGORIES = """
CREATE TABLE IF NOT EXISTS categories (
    libelle  TEXT PRIMARY KEY NOT NULL,
    document TEXT NOT NULL
)
"""

#: Les retours sur les journées, un par profil et par journée : la clé primaire est ce qui
#: fait qu'un second vote remplace le premier. Sans clé étrangère vers `profils` : le
#: retour d'un profil supprimé a été donné, il reste lisible dans `/admin`.
_SCHEMA_RETOURS = """
CREATE TABLE IF NOT EXISTS retours (
    profil_id   TEXT NOT NULL,
    jour        TEXT NOT NULL,
    avis        TEXT NOT NULL CHECK (avis IN ('utile', 'pas_utile')),
    commentaire TEXT NOT NULL DEFAULT '',
    vote_le     TEXT NOT NULL,
    PRIMARY KEY (profil_id, jour)
)
"""

#: La lecture des retours, avec le nom du profil quand il existe encore.
_SELECT_RETOURS = """
SELECT retours.profil_id, retours.jour, retours.avis, retours.commentaire, retours.vote_le,
       profils.username
FROM retours LEFT JOIN profils ON profils.id = retours.profil_id
"""

#: L'usage du site, enregistré par l'API à la demande du site : une consultation, une
#: écoute d'audio, une journée lue. Keyed par `profil_id` comme les retours, avec clé
#: étrangère : un profil supprimé emporte son usage avec lui (annihilation).
_SCHEMA_USAGE = """
CREATE TABLE IF NOT EXISTS consultations (
    profil_id TEXT NOT NULL REFERENCES profils (id) ON DELETE CASCADE,
    jour      TEXT NOT NULL,
    PRIMARY KEY (profil_id, jour)
);
CREATE TABLE IF NOT EXISTS ecoutes (
    profil_id TEXT NOT NULL REFERENCES profils (id) ON DELETE CASCADE,
    jour      TEXT NOT NULL,
    journee   TEXT NOT NULL,
    PRIMARY KEY (profil_id, jour, journee)
);
CREATE TABLE IF NOT EXISTS journees_lues (
    profil_id TEXT NOT NULL REFERENCES profils (id) ON DELETE CASCADE,
    date      TEXT NOT NULL,
    origine   TEXT NOT NULL CHECK (origine IN ('pages', 'audio')),
    lue_le    TEXT NOT NULL,
    PRIMARY KEY (profil_id, date)
);
"""


#: Les aperçus du profil demandés depuis la page « Mon profil » : un par clic sur
#: « Aperçu », limité par profil et par jour. La réservation insère la ligne, la fin
#: renseigne ce qu'il a coûté ; si le scoring échoue entre les deux, la ligne est
#: supprimée (`annuler_apercu`) : un aperçu qui échoue ne consomme pas la limite du
#: jour. Pas de clé étrangère vers `profils` : un aperçu d'un profil supprimé a été
#: payé, il reste lisible, comme les retours.
_SCHEMA_APERCUS = """
CREATE TABLE IF NOT EXISTS apercus (
    username      TEXT NOT NULL,
    jour          TEXT NOT NULL,
    heure         TEXT NOT NULL,
    cout          REAL,
    appels        INTEGER,
    tokens_entree INTEGER,
    tokens_sortie INTEGER,
    modele        TEXT,
    articles_lus INTEGER,
    retenus       INTEGER
)
"""


def _maintenant() -> str:
    """L'horodatage des écritures, en UTC : la base est partagée, le fuseau ne l'est pas."""
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class ProfilInconnu(ValueError):
    """Le nom ne désigne aucun profil de la base.

    `ValueError` pour que la tournée et `--profil` le traitent comme un nom inconnu du
    dossier ; une classe à part pour que l'API en fasse un 404 et non un 422.
    """


class ProfilDejaPris(ValueError):
    """Le nom ou l'identifiant est déjà celui d'un autre profil."""


class LimiteApercuAtteinte(ValueError):
    """Le profil a déjà eu sa limite d'aperçus pour ce jour.

    `ValueError` pour que la route en fasse un 429 ; une classe à part pour que le
    message dise la limite, pas seulement « refusé ».
    """

    def __init__(self, username: str, jour: str, limite: int):
        super().__init__(
            f"Limite d'aperçus atteinte pour « {username} » le {jour} "
            f"({limite} par jour)."
        )
        self.username = username
        self.jour = jour
        self.limite = limite


class CatalogueIllisible(ValueError):
    """Le catalogue en base ne se relit plus : une ligne corrigée à la main et devenue fautive.

    `ValueError` pour que la tournée échoue au lancement comme avant ; une classe à part
    pour que l'API en fasse une erreur d'exploitation (500, journalisée) et non un refus de
    la saisie (422) : la personne qui enregistre son profil n'y est pour rien.
    """


class Fiche:
    """Un profil de la base : le document, et ce que la base sait de lui.

    Le document est gardé sous sa forme normalisée, les cinq clés du format, rien
    d'autre, pour que ce que l'API rend soit exactement ce que la tournée lit.
    """

    def __init__(
        self, id: str, username: str, document: dict, cree_le: str, modifie_le: str
    ):
        self.id = id
        self.username = username
        self.document = document
        self.cree_le = cree_le
        self.modifie_le = modifie_le

    @property
    def profil(self) -> Profil:
        """Le profil validé. Un document modifié à la main et devenu fautif : `ValueError`."""
        return profil_depuis_dict(self.document, self.username)

    def resume_json(self) -> dict:
        """Ce qu'une liste de profils montre : de quoi reconnaître une personne."""
        return {
            "id": self.id,
            "username": self.username,
            "prenom": self.document.get(CLE_PRENOM, ""),
            "email": list(self.document.get(CLE_EMAIL, [])),
            "modifie_le": self.modifie_le,
        }

    def complet_json(self) -> dict:
        """Le profil entier, tel que le site l'édite."""
        corps = {
            "id": self.id,
            "username": self.username,
            "profil": self.document.get(CLE_PROFIL, ""),
            "stack": list(self.document.get(CLE_STACK, [])),
            "email": list(self.document.get(CLE_EMAIL, [])),
            "prenom": self.document.get(CLE_PRENOM, ""),
            # Un document écrit avant la clé ne la porte pas : il est servi au défaut, et
            # c'est le défaut que le site doit montrer.
            "securite": self.document.get(CLE_SECURITE, SECURITE_PAR_DEFAUT.value),
            # Toujours servie : vide quand le profil ne choisit pas, c'est le repli
            # (« marie ») que le run appliquera, et le site montre « par défaut ».
            "voix": self.document.get(CLE_VOIX, ""),
            # Toujours servie, `null` quand le profil n'a pas été construit d'un gabarit :
            # l'administration affiche alors « N/A » plutôt qu'un libellé trompeur.
            "gabarit": self.document.get(CLE_GABARIT),
            # Toujours servie : la connexion du site la lit pour refuser un profil désactivé.
            "desactive": self.document.get(CLE_DESACTIVE) is True,
            "modifie_le": self.modifie_le,
        }
        if CLE_AXES in self.document:
            corps[CLE_AXES] = list(self.document[CLE_AXES])
        if CLE_CATEGORIES in self.document:
            corps[CLE_CATEGORIES] = list(self.document[CLE_CATEGORIES])
        if CLE_FLUX_EXCLUS in self.document:
            corps[CLE_FLUX_EXCLUS] = list(self.document[CLE_FLUX_EXCLUS])
        return corps


#: Les clés du format que la fusion considère, hors `id` : c'est tout ce qu'un corps
#: de POST ou PUT peut porter, validé ensuite par `profil_depuis_dict`.
CLEFS_DU_FORMAT = (
    CLE_PROFIL, CLE_STACK, CLE_EMAIL, CLE_PRENOM, CLE_SECURITE, CLE_AXES, CLE_CATEGORIES,
    CLE_FLUX_EXCLUS, CLE_GABARIT, CLE_DESACTIVE, CLE_VOIX,

)


def fusionner(stocke: dict | None, saisie: dict) -> dict:
    """Le document de base d'un `PUT` : clés du format absentes du corps prises du stocké,
    clés présentes remplacées, un `null` explicitement remis au défaut.

    Fusion et non remplacement : le site n'envoie dans son `PUT` que les clés qu'il édite,
    remplacer le document entier effacerait donc en silence un réglage déclaré par l'API ou
    par un gabarit, `flux_exclus`, et toute clé à venir. Le `null`, présent dans le corps
,    remet la clé à son défaut, c'est-à-dire à l'absence dans le document : c'est ce que le
    site envoie pour « tout le catalogue ». Seules les clés du format voyagent : une clé
    étrangère du corps reste ignorée, comme avant la fusion.
    """
    fusion = {}
    for cle in CLEFS_DU_FORMAT:
        if cle in saisie:
            if saisie[cle] is not None:
                fusion[cle] = saisie[cle]
        elif stocke is not None and cle in stocke:
            fusion[cle] = stocke[cle]
    return fusion


def _document_stocke(stocke: str) -> dict | None:
    """Le document stocké décodé, ou `None` s'il ne se relit plus.

    Un document illisible n'a rien qu'on puisse garder : la saisie est alors validée
    entière, comme une création.
    """
    try:
        document = json.loads(stocke)
    except json.JSONDecodeError:
        return None
    return document if isinstance(document, dict) else None


def document_normalise(
    saisie: object,
    id: str,
    origine: str,
    catalogue: "Catalogue | None" = None,
    acquises: Iterable[str] = (),
) -> dict:
    """Le document à écrire, validé : `ValueError` avec le message de `profil_depuis_dict`.

    Seules les clés du format sont gardées : une clé de plus ne serait lue par personne,
    et un document qui ne se relit pas tel qu'on l'a écrit trompe celui qui l'édite. Une
    valeur `null` pour une clé du format est traitée comme une remise au défaut, les
    lecteurs servent absence et `null` pareil, la retirer avant la validation le dit à
    la validation aussi, et un texte exigé (le profil) reste refusé au même message
    qu'une clé absente. Les adresses sont rangées en liste et le texte rogné, ce que
    la lecture ferait de toute façon, pour que le site relise ce que la tournée servira.
    `acquises` : les catégories que le document stocké suit déjà, que le catalogue ne
    revérifie pas (voir `modifier`).
    """
    if not isinstance(saisie, dict):
        raise ValueError(f"{origine} : un profil est un objet JSON, pas {type(saisie).__name__}.")
    brut = {
        cle: saisie[cle]
        for cle in CLEFS_DU_FORMAT
        if cle in saisie and saisie[cle] is not None
    }
    # Un formulaire vidé envoie une liste vide là où un fichier omettait la clé : c'est
    # le même « aucun destinataire », et le document écrit omet la clé comme le fichier.
    if brut.get(CLE_EMAIL) == []:
        del brut[CLE_EMAIL]
    # Une saisie vide signifie « revenir aux axes historiques », comme email vide
    # signifie retirer les destinataires : on omet la clé plutôt que d'inventer une liste.
    if brut.get(CLE_AXES) == []:
        del brut[CLE_AXES]
    if brut.get(CLE_CATEGORIES) == []:
        del brut[CLE_CATEGORIES]
    # N'exclure aucun flux est l'état ordinaire : le document l'écrit en omettant la clé.
    if brut.get(CLE_FLUX_EXCLUS) == []:
        del brut[CLE_FLUX_EXCLUS]
    brut[CLE_ID] = id
    profil = profil_depuis_dict(brut, origine, catalogue, origine, acquises)
    if not id_valide(profil.id):
        raise ValueError(f"{origine} : identifiant de profil invalide (« {id} »).")
    document = {CLE_ID: id, CLE_PROFIL: profil.texte, CLE_STACK: list(brut.get(CLE_STACK) or [])}
    if profil.emails:
        document[CLE_EMAIL] = list(profil.emails)
    document[CLE_PRENOM] = profil.prenom
    document[CLE_SECURITE] = profil.securite.value
    # La voix s'omet quand le profil ne choisit pas : le run appliquera le repli.
    if profil.voix:
        document[CLE_VOIX] = profil.voix
    if profil.axes.sont_declares:
        document[CLE_AXES] = profil.axes.en_document()
    if profil.categories is not None:
        document[CLE_CATEGORIES] = list(profil.categories)
    if profil.flux_exclus:
        document[CLE_FLUX_EXCLUS] = profil.flux_exclus.en_document()
    # Le gabarit ne va pas dans `Profil` (la tournée ne le lit pas) : il est repris du brut
    # validé, rogné, pour que le document stocké dise de quel gabarit vient le profil.
    gabarit = brut.get(CLE_GABARIT)
    if gabarit is not None:
        document[CLE_GABARIT] = {
            "metier": gabarit["metier"].strip(),
            "libelle": gabarit["libelle"].strip(),
        }
    # La désactivation est dans le brut validé tel quel : c'est un booléen, pas un texte.
    if brut.get(CLE_DESACTIVE) is not None:
        document[CLE_DESACTIVE] = brut[CLE_DESACTIVE]

    return document


class AnnuaireSqlite(Annuaire):
    """Les profils d'une base SQLite, une ligne par personne.

    Une connexion par opération, fermée aussitôt : l'API sert chaque requête dans son
    propre fil, et une connexion SQLite ne se partage pas entre fils. L'ouverture coûte
    moins qu'une requête HTTP, et rien ne reste verrouillé entre deux.

    Relue à chaque appel, comme le dossier : ce que le site écrit à 3 h 59 est servi à 4 h.
    """

    def __init__(self, chemin: pathlib.Path):
        self.chemin = pathlib.Path(chemin)
        with self._connexion():
            pass

    @contextlib.contextmanager
    def _connexion(self) -> Iterator[sqlite3.Connection]:
        """Une connexion en autocommit, WAL posé, schéma garanti.

        Autocommit pour que chaque écriture ouvre elle-même sa transaction, en
        `BEGIN IMMEDIATE` : le verrou d'écriture est pris d'emblée, et deux écrivains
        concurrents attendent leur tour au lieu de se découvrir en conflit au commit.
        """
        self.chemin.parent.mkdir(parents=True, exist_ok=True)
        connexion = sqlite3.connect(
            self.chemin, timeout=ATTENTE_VERROU_MS / 1000, isolation_level=None
        )
        try:
            connexion.execute(f"PRAGMA busy_timeout = {ATTENTE_VERROU_MS}")
            connexion.execute("PRAGMA journal_mode = WAL")
            connexion.execute(_SCHEMA)
            connexion.execute(_SCHEMA_CATEGORIES)
            connexion.execute(_SCHEMA_RETOURS)
            connexion.executescript(_SCHEMA_USAGE)
            connexion.execute(_SCHEMA_APERCUS)
            yield connexion
        finally:
            connexion.close()

    @contextlib.contextmanager
    def _ecriture(self) -> Iterator[sqlite3.Connection]:
        """Une transaction d'écriture : tout est écrit, ou rien."""
        with self._connexion() as connexion:
            connexion.execute("BEGIN IMMEDIATE")
            try:
                yield connexion
            except BaseException:
                connexion.execute("ROLLBACK")
                raise
            connexion.execute("COMMIT")

    # --- Ce que la tournée lit ------------------------------------------------------

    def usernames(self) -> list[str]:
        with self._connexion() as connexion:
            lignes = connexion.execute("SELECT username FROM profils ORDER BY username").fetchall()
        return [username for (username,) in lignes]

    def profil(self, username: str) -> Profil:
        return self.fiche(username).profil

    # --- Ce que l'API lit et écrit ----------------------------------------------------

    def fiches(self) -> list[Fiche]:
        """Toutes les fiches, triées par nom.

        Les documents n'y sont pas revalidés : un profil devenu fautif doit rester
        visible dans la liste, c'est là qu'on viendra le corriger.
        """
        with self._connexion() as connexion:
            lignes = connexion.execute(
                "SELECT id, username, document, cree_le, modifie_le FROM profils ORDER BY username"
            ).fetchall()
        return [self._fiche(ligne) for ligne in lignes]

    def fiche(self, username: str) -> Fiche:
        """La fiche de `username`. Absente : `ProfilInconnu`."""
        with self._connexion() as connexion:
            ligne = connexion.execute(
                "SELECT id, username, document, cree_le, modifie_le FROM profils WHERE username = ?",
                (username,),
            ).fetchone()
        if ligne is None:
            raise ProfilInconnu(f"Profil inconnu : « {username} ».")
        return self._fiche(ligne)

    def fiche_par_id(self, id: str) -> Fiche | None:
        """La fiche d'identifiant `id`, ou `None` : l'import s'en sert pour se reconnaître."""
        with self._connexion() as connexion:
            ligne = connexion.execute(
                "SELECT id, username, document, cree_le, modifie_le FROM profils WHERE id = ?",
                (id,),
            ).fetchone()
        return None if ligne is None else self._fiche(ligne)

    def creer(self, username: str, saisie: object, id: str | None = None) -> Fiche:
        """Écrit un nouveau profil. Nom invalide ou document fautif : `ValueError`.

        Nom ou identifiant déjà pris : `ProfilDejaPris`. C'est la contrainte d'unicité qui
        tranche, et non une lecture préalable : deux créations simultanées du même nom ne
        peuvent pas passer toutes les deux.
        """
        username = valider_username(username)
        id = id or nouvel_id()
        document = document_normalise(saisie, id, username, self.catalogue())
        horodatage = _maintenant()
        try:
            with self._ecriture() as connexion:
                connexion.execute(
                    "INSERT INTO profils (id, username, document, cree_le, modifie_le) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (id, username, _json(document), horodatage, horodatage),
                )
        except sqlite3.IntegrityError as exc:
            raise ProfilDejaPris(f"Le profil « {username} » existe déjà.") from exc
        return Fiche(id, username, document, horodatage, horodatage)

    def modifier(self, username: str, saisie: object) -> Fiche:
        """Fusionne le corps dans le document de `username`, son id et son nom gardés.
        Absent : `ProfilInconnu`.

        Fusion, pas remplacement : le site n'envoie que les clés qu'il édite, remplacer
        le document entier effacerait donc en silence un réglage déclaré ailleurs, un
        `flux_exclus` posé par l'API ou par un gabarit. `fusionner` donne le document de
        base (clés absentes du corps prises du stocké, un `null` remis au défaut), que la
        normalisation valide et écrit ensuite comme toujours. La fusion se fait dans la
        transaction d'écriture : un enregistrement du site ne peut pas se glisser entre
        la lecture du stocké et l'écriture.

        Le catalogue est vérifié pour les catégories **ajoutées** : sans lui, un PUT ferait
        suivre une catégorie inconnue ou la catégorie privée d'un autre, ce que `creer`
        refuse. Celles que le document stocké suit déjà passent sans revérification : une
        catégorie retirée du catalogue, ou devenue privée d'autrui, bloquerait sinon tout
        enregistrement qui la renvoie, la confirmation d'une adresse, la page qui n'a pas pu
        montrer les catégories, alors que la tournée la refiltre de toute façon
        (`AppConfig.categories_servies`) et qu'elle ne sert donc plus rien à personne.

        Le catalogue est lu avant la transaction, pour ne pas ouvrir une lecture sous le
        verrou d'écriture.
        """
        catalogue = self.catalogue()
        with self._ecriture() as connexion:
            ligne = connexion.execute(
                "SELECT id, cree_le, document FROM profils WHERE username = ?", (username,)
            ).fetchone()
            if ligne is None:
                raise ProfilInconnu(f"Profil inconnu : « {username} ».")
            id, cree_le, stocke = ligne
            # Une saisie qui n'est pas un objet passe telle quelle : la normalisation
            # la refuse au même message qu'avant.
            corps = fusionner(_document_stocke(stocke), saisie) if isinstance(saisie, dict) else saisie
            document = document_normalise(corps, id, username, catalogue, _categories_suivies(stocke))
            horodatage = _maintenant()
            connexion.execute(
                "UPDATE profils SET document = ?, modifie_le = ? WHERE id = ?",
                (_json(document), horodatage, id),
            )
        return Fiche(id, username, document, cree_le, horodatage)

    def desabonner(self, demande: "Demande") -> Fiche | None:
        """Retire les destinataires du profil que vise `demande`, si l'un d'eux a reçu la lettre.

        `None` quand le profil n'existe plus ou qu'aucune des adresses de la lettre n'en est
        encore destinataire, en particulier quand elles viennent d'être retirées : c'est ce
        qui fait qu'un lien ne sert qu'une fois.

        La vérification et l'écriture tiennent dans la même transaction, verrou pris
        d'emblée : deux clics simultanés ne peuvent pas passer tous les deux, ni un
        enregistrement du site se glisser entre la lecture et l'écriture.

        Seule la clé `email` part : le document reste celui que `document_normalise`
        écrirait sans destinataire, qui omet la clé plutôt que d'écrire une liste vide.
        """
        with self._ecriture() as connexion:
            ligne = connexion.execute(
                "SELECT id, username, document, cree_le, modifie_le FROM profils WHERE id = ?",
                (demande.profil_id,),
            ).fetchone()
            if ligne is None:
                return None
            try:
                fiche = self._fiche(ligne)
                # Lues par le même parseur que le travailleur, qui a signé le lien : une
                # adresse seule, écrite en chaîne à la main, reste une adresse et ne se
                # découpe pas en caractères.
                emails = fiche.profil.emails
            except ValueError:
                return None
            if not demande.concerne(emails):
                return None
            document = {cle: valeur for cle, valeur in fiche.document.items() if cle != CLE_EMAIL}
            horodatage = _maintenant()
            connexion.execute(
                "UPDATE profils SET document = ?, modifie_le = ? WHERE id = ?",
                (_json(document), horodatage, fiche.id),
            )
        return Fiche(fiche.id, fiche.username, document, fiche.cree_le, horodatage)

    def supprimer(self, username: str) -> None:
        """Retire le profil de la base, et de la tournée, et tout son usage : retours
        compris (annihilation — plus de clé étrangère volontaire), les tables d'usage
        partant en cascade. Ses sorties sont effacées par la route appelante, juste
        avant cette ligne."""
        with self._ecriture() as connexion:
            fiche = connexion.execute(
                "SELECT id FROM profils WHERE username = ?", (username,)
            ).fetchone()
            if fiche is None:
                raise ProfilInconnu(f"Profil inconnu : « {username} ».")
            connexion.execute("DELETE FROM retours WHERE profil_id = ?", (fiche[0],))
            supprimees = connexion.execute(
                "DELETE FROM profils WHERE username = ?", (username,)
            ).rowcount
        if not supprimees:
            raise ProfilInconnu(f"Profil inconnu : « {username} ».")

    # --- La tournée : les profils désactivés ne sont pas servis -------------------------

    def cibles(self, username: str | None = None) -> list[str]:
        """Comme la base, moins les profils dont le document porte `desactive` : un profil
        désactivé ne reçoit plus ni digest ni envoi. Demandé explicitement (`--profil`),
        il est servi quand même : un diagnostic ne dépend pas du flag."""
        if username is not None:
            return super().cibles(username)
        with self._connexion() as connexion:
            lignes = connexion.execute(
                "SELECT username, document FROM profils ORDER BY username"
            ).fetchall()
        return [
            username
            for username, document in lignes
            if not _desactive(document)
        ]

    # --- Les retours sur les journées ------------------------------------------------

    def enregistrer_retour(self, retour: Retour) -> Retour:
        """Écrit le vote de `retour.profil_id` sur `retour.jour`, en remplaçant le précédent.

        Un `INSERT … ON CONFLICT` et non une lecture suivie d'une écriture : deux votes
        simultanés sur la même journée laissent une ligne, celle du dernier.
        """
        horodatage = _maintenant()
        with self._ecriture() as connexion:
            connexion.execute(
                "INSERT INTO retours (profil_id, jour, avis, commentaire, vote_le) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (profil_id, jour) DO UPDATE SET avis = excluded.avis, "
                "commentaire = excluded.commentaire, vote_le = excluded.vote_le",
                (
                    retour.profil_id,
                    retour.jour.isoformat(),
                    retour.avis.value,
                    retour.commentaire,
                    horodatage,
                ),
            )
        return dataclasses.replace(retour, vote_le=horodatage)

    def retour(self, profil_id: str, jour: dt.date) -> Retour | None:
        """Le vote du profil sur cette journée, ou `None` s'il n'y en a pas."""
        with self._connexion() as connexion:
            ligne = connexion.execute(
                _SELECT_RETOURS + "WHERE retours.profil_id = ? AND retours.jour = ?",
                (profil_id, jour.isoformat()),
            ).fetchone()
        return None if ligne is None else _retour(ligne)

    def retours(self, limite: int) -> list[Retour]:
        """Les `limite` votes les plus récents, du plus récent au plus ancien."""
        with self._connexion() as connexion:
            lignes = connexion.execute(
                _SELECT_RETOURS + "ORDER BY retours.vote_le DESC, retours.rowid DESC LIMIT ?",
                (limite,),
            ).fetchall()
        return [_retour(ligne) for ligne in lignes]

    # --- L'usage enregistré par le site -------------------------------------------------

    def noter_consultation(self, username: str, jour: str) -> None:
        """Une consultation de la liste des résumés, une fois par profil et par jour."""
        fiche = self.fiche(username)
        with self._ecriture() as connexion:
            connexion.execute(
                "INSERT OR IGNORE INTO consultations (profil_id, jour) VALUES (?, ?)",
                (fiche.id, jour),
            )

    def noter_ecoute(self, username: str, jour: str, journee: str) -> None:
        """Une écoute d'un audio servi, une fois par profil, jour d'écoute et journée."""
        fiche = self.fiche(username)
        with self._ecriture() as connexion:
            connexion.execute(
                "INSERT OR IGNORE INTO ecoutes (profil_id, jour, journee) VALUES (?, ?, ?)",
                (fiche.id, jour, journee),
            )

    def noter_journee_lue(self, username: str, date: str, origine: str) -> None:
        """Une journée lue (pages ou audio) : la première origine lue est celle qui reste."""
        fiche = self.fiche(username)
        with self._ecriture() as connexion:
            connexion.execute(
                "INSERT OR IGNORE INTO journees_lues (profil_id, date, origine, lue_le) VALUES (?, ?, ?, ?)",
                (fiche.id, date, origine, _maintenant()),
            )

    def journees_lues(self, username: str) -> list[str]:
        """Les dates de journées lues par ce profil, pour les marquer dans la liste."""
        fiche = self.fiche(username)
        with self._connexion() as connexion:
            lignes = connexion.execute(
                "SELECT date FROM journees_lues WHERE profil_id = ? ORDER BY date DESC",
                (fiche.id,),
            ).fetchall()
        return [ligne[0] for ligne in lignes]

    def usage(self, jours: int) -> list[dict]:
        """L'usage agrégé par profil sur les `jours` derniers jours, pour l'administration :
        consultations, écoutes et votes (par date de vote). Trié par nom."""
        limite = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=jours - 1)).date().isoformat()
        with self._connexion() as connexion:
            lignes = connexion.execute(
                """
                SELECT profils.username AS username,
                    (SELECT COUNT(*) FROM consultations c
                      WHERE c.profil_id = profils.id AND c.jour >= :limite) AS consultations,
                    (SELECT COUNT(*) FROM ecoutes e
                      WHERE e.profil_id = profils.id AND e.jour >= :limite) AS ecoutes,
                    (SELECT COUNT(*) FROM retours r
                      WHERE r.profil_id = profils.id AND r.vote_le >= :limite) AS retours
                FROM profils ORDER BY profils.username
                """,
                {"limite": limite},
            ).fetchall()
        return [
            {"username": username, "consultations": consultations, "ecoutes": ecoutes, "retours": retours}
            for username, consultations, ecoutes, retours in lignes
        ]

    # --- Les aperçus du profil -------------------------------------------------------

    def reserver_apercu(self, username: str, jour: str, limite: int) -> tuple[int, int]:
        """Réserve un créneau d'aperçu pour (`username`, `jour`) ; rend (rang, ligne).

        Le rang est le « Nᵉ aperçu aujourd'hui » dit à l'écran ; la ligne (le `rowid`
        inséré) identifie la réservation pour `terminer_apercu` et `annuler_apercu` —
        l'heure, horodatée à la seconde, ne l'identifierait pas : deux réservations
        dans la même seconde auraient la même. Le comptage et l'insert tiennent dans
        la même transaction, verrou pris d'emblée : deux clics simultanés ne peuvent
        pas réserver le dernier créneau tous les deux. `LimiteApercuAtteinte` quand le
        jour a déjà ses `limite` aperçus.
        """
        with self._ecriture() as connexion:
            compte = connexion.execute(
                "SELECT COUNT(*) FROM apercus WHERE username = ? AND jour = ?",
                (username, jour),
            ).fetchone()[0]
            if compte >= limite:
                raise LimiteApercuAtteinte(username, jour, limite)
            curseur = connexion.execute(
                "INSERT INTO apercus (username, jour, heure) VALUES (?, ?, ?)",
                (username, jour, _maintenant()),
            )
        return compte + 1, curseur.lastrowid

    def terminer_apercu(
        self,
        username: str,
        jour: str,
        ligne: int,
        *,
        cout: float | None,
        appels: int,
        tokens_entree: int,
        tokens_sortie: int,
        modele: str | None,
        articles_lus: int,
        retenus: int,
    ) -> None:
        """Renseigne le coût de la réservation `ligne` : c'est la ligne qui le journalise."""
        with self._ecriture() as connexion:
            connexion.execute(
                "UPDATE apercus SET cout = ?, appels = ?, tokens_entree = ?, tokens_sortie = ?, "
                "modele = ?, articles_lus = ?, retenus = ? "
                "WHERE username = ? AND jour = ? AND rowid = ?",
                (
                    cout,
                    appels,
                    tokens_entree,
                    tokens_sortie,
                    modele,
                    articles_lus,
                    retenus,
                    username,
                    jour,
                    ligne,
                ),
            )

    def annuler_apercu(self, username: str, jour: str, ligne: int) -> None:
        """Supprime la réservation `ligne` : l'aperçu a échoué, son créneau est libéré.

        Appelé quand le scoring échoue après la réservation : sans cela, la ligne
        resterait et compterait dans la limite du jour alors que la personne n'a
        rien obtenu. Le comptage de `reserver_apercu` ne voit plus la ligne, et le
        rang des aperçus réussis du jour reste continu.
        """
        with self._ecriture() as connexion:
            connexion.execute(
                "DELETE FROM apercus WHERE username = ? AND jour = ? AND rowid = ?",
                (username, jour, ligne),
            )

    # --- Le catalogue des catégories -------------------------------------------------

    def catalogue(self) -> Catalogue:
        """Le catalogue en base, revalidé à chaque lecture. Table vide : `CatalogueOuvert`.

        Revalidé pour la même raison que les profils : une base se modifie aussi à la
        main, et une ligne devenue fautive doit faire échouer la tournée au lancement
        plutôt que de servir une catégorie privée à qui n'en est pas propriétaire.
        """
        with self._connexion() as connexion:
            lignes = connexion.execute(
                "SELECT libelle, document FROM categories ORDER BY libelle"
            ).fetchall()
        if not lignes:
            return CatalogueOuvert()
        document = {}
        for libelle, contenu in lignes:
            try:
                document[libelle] = json.loads(contenu)
            except json.JSONDecodeError as exc:
                raise CatalogueIllisible(
                    f"Catalogue {self.chemin}, « {libelle} » : document JSON illisible en base ({exc})."
                ) from exc
        try:
            return Catalogue.depuis_document(document, str(self.chemin))
        except ValueError as exc:
            raise CatalogueIllisible(str(exc)) from exc

    def remplacer_catalogue(self, catalogue: Catalogue) -> None:
        """Remplace tout le catalogue, dans une transaction.

        Remplacer et non fusionner : le fichier importé est la source de vérité, et une
        catégorie qu'on en retire doit cesser d'être servie, fusionnée, une catégorie
        privée retirée resterait en base sans que personne ne s'en souvienne.
        """
        with self._ecriture() as connexion:
            connexion.execute("DELETE FROM categories")
            connexion.executemany(
                "INSERT INTO categories (libelle, document) VALUES (?, ?)",
                [(entree.libelle, _json(entree.en_document())) for entree in catalogue.entrees()],
            )

    @staticmethod
    def _fiche(ligne: tuple) -> Fiche:
        id, username, document, cree_le, modifie_le = ligne
        try:
            contenu = json.loads(document)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{username} : document JSON illisible en base ({exc}).") from exc
        if not isinstance(contenu, dict) or contenu.get(CLE_ID) != id:
            raise ValueError(f"{username} : le document en base ne porte pas l'identifiant {id}.")
        return Fiche(id, username, contenu, cree_le, modifie_le)


def _desactive(document: str) -> bool:
    """Vrai si le document porte `desactive: true`. Illisible : `False`, le profil est
    servi et c'est `lecteur` qui lèvera proprement, isolément, à la lecture."""
    try:
        return json.loads(document).get(CLE_DESACTIVE) is True
    except (json.JSONDecodeError, AttributeError):
        return False


def _categories_suivies(stocke: str) -> list[str]:
    """Les catégories du document stocké ; aucune s'il ne se relit pas.

    Un document illisible n'a rien d'acquis : sa saisie est alors vérifiée entière, comme
    une création.
    """
    document = _document_stocke(stocke)
    categories = document.get(CLE_CATEGORIES) if document is not None else None
    if not isinstance(categories, list):
        return []
    return [categorie for categorie in categories if isinstance(categorie, str)]


def _json(document: dict) -> str:
    return json.dumps(document, ensure_ascii=False, sort_keys=True)


def _retour(ligne: tuple) -> Retour:
    profil_id, jour, avis, commentaire, vote_le, username = ligne
    return Retour(
        profil_id=profil_id,
        jour=dt.date.fromisoformat(jour),
        avis=Avis(avis),
        commentaire=commentaire,
        vote_le=vote_le,
        username=username,
    )
