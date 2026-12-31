"""Les ressources de l'API, une classe par forme d'URL.

La base porte ce qui est commun, reconnaître son URL, refuser une méthode qu'elle ne
sert pas, retrouver le profil nommé, ; chaque sous-classe ne redéfinit que les méthodes
HTTP qu'elle sert. Les routes ne parlent pas HTTP elles-mêmes : elles lèvent `ErreurApi`
et rendent des objets, la requête (`serveur.GestionnaireApi`) se charge du reste.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import urllib.parse
from typing import TYPE_CHECKING

from rssresume.annuaire_sqlite import (
    AnnuaireSqlite,
    CatalogueIllisible,
    Fiche,
    LimiteApercuAtteinte,
    ProfilDejaPris,
    ProfilInconnu,
)
from rssresume.apercu import ServiceApercu
from rssresume.api.sorties import Sorties, date_valide
from rssresume.desabonnement import Demande, Desabonnement, JetonInvalide
from rssresume.llm import providers as fournisseurs
from rssresume.profil import CLE_DESACTIVE, ChampInvalide, username_valide, valider_username
from rssresume.redigest import Redigesteur
from rssresume.retours import LIMITE_LISTE_RETOURS, JourneeVisee, LienRetour, Retour
from rssresume.scheduler import DailySchedule
from rssresume.tools import console

if TYPE_CHECKING:
    from rssresume.api.serveur import GestionnaireApi

PREFIXE = "/api/v1"


class ErreurApi(Exception):
    """Une réponse d'erreur : son statut, et le message rendu sous `{"erreur": …}`.

    `champ` nomme la clé du document en cause quand la validation la connaît : le site
    affiche alors le refus sous ce champ, au lieu de le deviner d'après le message.
    """

    def __init__(
        self,
        statut: int,
        message: str,
        entetes: dict[str, str] | None = None,
        champ: str | None = None,
    ):
        super().__init__(message)
        self.statut = statut
        self.message = message
        self.entetes = entetes or {}
        self.champ = champ

    @classmethod
    def refus(cls, exc: ValueError) -> "ErreurApi":
        """La réponse d'un document refusé : 422, avec sa clé fautive quand elle est connue.

        Un catalogue illisible n'est pas un refus de la saisie, mais une base à réparer : 500,
        journalisée pour l'exploitant, sans rien montrer à la personne qu'elle puisse corriger.
        """
        if isinstance(exc, CatalogueIllisible):
            console.error(f"API : catalogue des catégories illisible : {exc}")
            return cls(500, "Le catalogue des catégories est illisible.")
        return cls(422, str(exc), champ=exc.champ if isinstance(exc, ChampInvalide) else None)

    def corps(self) -> dict:
        """Le corps JSON de la réponse. `champ` n'y est que s'il est connu : un refus qui ne
        tient pas à une clé (un corps qui n'est pas un objet) n'a pas de case où s'afficher."""
        corps = {"erreur": self.message}
        if self.champ:
            corps["champ"] = self.champ
        return corps


class Route:
    """Une forme d'URL et les méthodes qu'elle sert.

    `motif` capture des segments bruts ; ils sont décodés ici, après le découpage, pour
    qu'un `%2F` reste à l'intérieur de son segment au lieu d'en créer un nouveau.
    """

    motif: re.Pattern
    methodes: tuple[str, ...] = ()

    def __init__(
        self,
        annuaire: AnnuaireSqlite,
        sorties: Sorties,
        passage: DailySchedule,
        gabarits=None,
        desabonnement: Desabonnement | None = None,
        lien_retour: LienRetour | None = None,
        redigesteur: Redigesteur | None = None,
        apercu: ServiceApercu | None = None,
    ):
        self.annuaire = annuaire
        self.sorties = sorties
        self.passage = passage
        self.gabarits = gabarits
        self.desabonnement = desabonnement
        self.lien_retour = lien_retour
        self.redigesteur = redigesteur
        self.apercu = apercu

    def parametres(self, chemin: str) -> list[str] | None:
        """Les segments variables décodés, si `chemin` est de cette forme ; sinon `None`."""
        correspondance = self.motif.fullmatch(chemin)
        if correspondance is None:
            return None
        try:
            return [
                urllib.parse.unquote(segment, errors="strict") for segment in correspondance.groups()
            ]
        except UnicodeDecodeError as exc:
            raise ErreurApi(400, "URL mal encodée.") from exc

    def get(self, requete: "GestionnaireApi", *parametres: str) -> None:
        raise self._non_servie()

    def post(self, requete: "GestionnaireApi", *parametres: str) -> None:
        raise self._non_servie()

    def put(self, requete: "GestionnaireApi", *parametres: str) -> None:
        raise self._non_servie()

    def delete(self, requete: "GestionnaireApi", *parametres: str) -> None:
        raise self._non_servie()

    def _non_servie(self) -> ErreurApi:
        return ErreurApi(
            405, "Méthode non autorisée sur cette ressource.", {"Allow": ", ".join(self.methodes)}
        )

    def fiche(self, username: str) -> Fiche:
        """Le profil nommé dans l'URL. Un nom invalide est un profil inconnu, pas une faute
        de saisie : rien ne peut exister sous ce nom."""
        if not username_valide(username):
            raise ErreurApi(404, f"Profil inconnu : « {username} ».")
        try:
            return self.annuaire.fiche(username)
        except ProfilInconnu as exc:
            raise ErreurApi(404, str(exc)) from exc
        except ValueError as exc:
            raise ErreurApi(422, str(exc)) from exc


#: La seule réponse d'un lien de désabonnement refusé, quelle qu'en soit la raison : qui
#: tient un jeton n'a pas à apprendre si le profil existe, ni si la signature était bonne.
LIEN_DESABONNEMENT_INVALIDE = "Lien de désabonnement invalide ou déjà utilisé."


class _RouteDesabonnement(Route):
    """Ce que les deux routes du désabonnement partagent : relire le jeton du corps.

    Le jeton voyage dans un corps JSON et non dans l'URL : les journaux d'accès notent
    les chemins, et un lien encore valable n'a rien à y faire.
    """

    methodes = ("POST",)

    def demande(self, requete: "GestionnaireApi") -> Demande:
        corps = requete.corps_json()
        jeton = corps.get("jeton") if isinstance(corps, dict) else None
        if not isinstance(jeton, str) or self.desabonnement is None:
            raise ErreurApi(404, LIEN_DESABONNEMENT_INVALIDE)
        try:
            return self.desabonnement.lire(jeton)
        except JetonInvalide as exc:
            raise ErreurApi(404, LIEN_DESABONNEMENT_INVALIDE) from exc


class RouteDesabonnementLecture(_RouteDesabonnement):
    """`/api/v1/desabonnements/lecture` : ce que le lien désabonnerait, sans rien changer.

    Un POST qui ne modifie rien, pour garder le jeton hors de l'URL. La page du site
    l'appelle à l'affichage : un antivirus de messagerie qui ouvre le lien ne doit pas
    désabonner à la place de la personne.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/desabonnements/lecture")

    def post(self, requete, *parametres):
        demande = self.demande(requete)
        try:
            fiche = self.annuaire.fiche_par_id(demande.profil_id)
            # Le parseur du travailleur, qui a signé le lien : une adresse écrite en chaîne
            # reste une adresse.
            emails = fiche.profil.emails if fiche else ()
        except ValueError:
            fiche, emails = None, ()
        if fiche is None or not demande.concerne(emails):
            raise ErreurApi(404, LIEN_DESABONNEMENT_INVALIDE)
        requete.repondre_json(200, {"username": fiche.username, "destinataires": len(emails)})


class RouteDesabonnements(_RouteDesabonnement):
    """`/api/v1/desabonnements` : vide les destinataires du profil que le lien désigne.

    Tout le profil et non une adresse : la lettre part en un seul envoi, à tous les
    destinataires ensemble, et rien ne dit lequel a cliqué.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/desabonnements")

    def post(self, requete, *parametres):
        fiche = self.annuaire.desabonner(self.demande(requete))
        if fiche is None:
            raise ErreurApi(404, LIEN_DESABONNEMENT_INVALIDE)
        requete.repondre_json(200, {"username": fiche.username})


#: La seule réponse d'un lien de vote refusé : altéré, d'une autre clé, ou d'un profil
#: disparu, qui tient le jeton n'a pas à apprendre lequel.
LIEN_RETOUR_INVALIDE = "Lien de vote invalide."


class _RouteRetourParLien(Route):
    """Ce que les deux routes du vote par lien partagent : relire le jeton du corps.

    Dans le corps et non dans l'URL, comme le désabonnement : les journaux d'accès notent
    les chemins. Le profil et la journée ne viennent que du jeton, un `profil_id` ou un
    `jour` glissés dans le corps ne sont pas lus.
    """

    def visee(self, corps: object) -> tuple[Fiche, JourneeVisee]:
        jeton = corps.get("jeton") if isinstance(corps, dict) else None
        if not isinstance(jeton, str) or self.lien_retour is None:
            raise ErreurApi(404, LIEN_RETOUR_INVALIDE)
        try:
            visee = self.lien_retour.lire(jeton)
        except JetonInvalide as exc:
            raise ErreurApi(404, LIEN_RETOUR_INVALIDE) from exc
        try:
            fiche = self.annuaire.fiche_par_id(visee.profil_id)
        except ValueError:
            fiche = None
        if fiche is None:
            raise ErreurApi(404, LIEN_RETOUR_INVALIDE)
        return fiche, visee


class RouteRetourLecture(_RouteRetourParLien):
    """`/api/v1/retours/lecture` : ce que le lien désigne, et le vote déjà donné, sans écrire.

    La page du site l'appelle à l'affichage : un antivirus de messagerie qui ouvre le lien
    ne doit pas voter à la place de la personne. Le vote existant est rendu pour que la
    page le pré-remplisse, sans lui, un second envoi effacerait en silence le commentaire
    laissé la première fois.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/retours/lecture")
    methodes = ("POST",)

    def post(self, requete, *parametres):
        fiche, visee = self.visee(requete.corps_json())
        retour = self.annuaire.retour(fiche.id, visee.jour)
        requete.repondre_json(
            200,
            {
                "username": fiche.username,
                "jour": visee.jour.isoformat(),
                "retour": retour.en_json() if retour else None,
            },
        )


class RouteRetours(_RouteRetourParLien):
    """`/api/v1/retours` : voter par le lien de la lettre (POST), lister les votes (GET).

    La liste n'a pas d'autre garde que le jeton de l'API : c'est le site qui la réserve à
    l'administration, comme il réserve déjà les journées à leur propriétaire.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/retours")
    methodes = ("GET", "POST")

    def get(self, requete, *parametres):
        requete.repondre_json(
            200, [retour.en_json() for retour in self.annuaire.retours(LIMITE_LISTE_RETOURS)]
        )

    def post(self, requete, *parametres):
        corps = requete.corps_json()
        fiche, visee = self.visee(corps)
        retour = _enregistrer(self.annuaire, fiche, visee.jour, corps)
        requete.repondre_json(
            200, {"username": fiche.username, "jour": visee.jour.isoformat(), "retour": retour.en_json()}
        )


class RouteRetourJournee(Route):
    """`/api/v1/profils/{username}/journees/{date}/retour` : le vote du site, pour qui est connecté.

    Le site a déjà vérifié que la personne connectée est le propriétaire du profil ; l'API
    ne vérifie pas que la journée existe sur le disque, le site non plus ne laisse voter
    que sur une journée qu'il vient d'afficher.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/journees/([^/]+)/retour")
    methodes = ("GET", "PUT")

    def get(self, requete, username, date):
        fiche = self.fiche(username)
        jour = _jour(date)
        retour = self.annuaire.retour(fiche.id, jour)
        if retour is None:
            raise ErreurApi(404, "Aucun retour pour cette journée.")
        requete.repondre_json(200, retour.en_json())

    def put(self, requete, username, date):
        fiche = self.fiche(username)
        jour = _jour(date)
        requete.repondre_json(200, _enregistrer(self.annuaire, fiche, jour, requete.corps_json()).en_json())


def _jour(date: str) -> dt.date:
    jour = date_valide(date)
    if jour is None:
        raise ErreurApi(404, "Journée introuvable.")
    return jour


def _enregistrer(annuaire: AnnuaireSqlite, fiche: Fiche, jour: dt.date, saisie: object) -> Retour:
    """Le vote validé puis écrit, sous le nom du profil. Saisie refusée : 422, avec son champ."""
    try:
        retour = Retour.saisi(fiche.id, jour, saisie)
    except ValueError as exc:
        raise ErreurApi.refus(exc) from exc
    return annuaire.enregistrer_retour(dataclasses.replace(retour, username=fiche.username))


class RouteProfils(Route):
    """`/api/v1/profils` : la liste, et la création."""

    motif = re.compile(re.escape(PREFIXE) + r"/profils")
    methodes = ("GET", "POST")

    def get(self, requete, *parametres):
        requete.repondre_json(200, [fiche.resume_json() for fiche in self.annuaire.fiches()])

    def post(self, requete, *parametres):
        saisie = requete.corps_json()
        if not isinstance(saisie, dict):
            raise ErreurApi(422, "Un profil est un objet JSON.")
        try:
            fiche = self.annuaire.creer(valider_username(saisie.get("username")), saisie)
        except ProfilDejaPris as exc:
            raise ErreurApi(409, str(exc)) from exc
        except ValueError as exc:
            raise ErreurApi.refus(exc) from exc
        requete.repondre_json(
            201, fiche.complet_json(), {"Location": f"{PREFIXE}/profils/{fiche.username}"}
        )


class RouteProfil(Route):
    """`/api/v1/profils/{username}` : lire, modifier (fusion), supprimer."""

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)")
    methodes = ("GET", "PUT", "DELETE")

    def get(self, requete, username):
        requete.repondre_json(200, self.fiche(username).complet_json())

    def put(self, requete, username):
        """Fusionne le corps dans le document stocké (`annuaire_sqlite.modifier`) : une clé
        absente garde sa valeur, un `null` remet à son défaut. L'id et le nom ne changent
        pas : les envoyer différents est refusé plutôt qu'ignoré."""
        actuelle = self.fiche(username)
        saisie = requete.corps_json()
        if not isinstance(saisie, dict):
            raise ErreurApi(422, "Un profil est un objet JSON.")
        if saisie.get("username", username) != username:
            raise ErreurApi(422, "Le nom d'un profil ne se change pas.")
        if saisie.get("id", actuelle.id) != actuelle.id:
            raise ErreurApi(422, "L'identifiant d'un profil ne se change pas.")
        try:
            fiche = self.annuaire.modifier(username, saisie)
        except ProfilInconnu as exc:
            raise ErreurApi(404, str(exc)) from exc
        except ValueError as exc:
            raise ErreurApi.refus(exc) from exc
        requete.repondre_json(200, fiche.complet_json())

    def delete(self, requete, username):
        """Retire le profil de la base, et ses sorties du disque juste avant : un profil
        supprimé ne génère plus rien, ses journées et audios n'ont plus de raison d'être.
        Si l'effacement des fichiers échoue, la ligne reste en base et la suppression est
        retentable."""
        fiche = self.fiche(username)
        try:
            self.sorties.supprimer(fiche.id)
        except OSError as exc:
            raise ErreurApi(500, f"Les sorties de « {username} » n'ont pas pu être effacées : {exc}")
        try:
            self.annuaire.supprimer(username)
        except ProfilInconnu as exc:
            raise ErreurApi(404, str(exc)) from exc
        requete.repondre_vide(204)


def _pagination(query: dict[str, list[str]]) -> tuple[int, int | None]:
    """Le couple `(decalage, limite)` lu dans la query string ; `ErreurApi(400)` sinon.

    Un entier positif exigé pour chacun : `decalage` vaut 0 et `limite` tout le reste quand
    il est absent, pour qu'un seul des deux suffise à demander un lot.
    """

    def entier(nom: str, defaut: int | None) -> int | None:
        valeurs = query.get(nom)
        if not valeurs:
            return defaut
        texte = valeurs[-1]
        if re.fullmatch(r"[0-9]+", texte) is None:
            raise ErreurApi(400, f"Paramètre « {nom} » : un entier positif est attendu.")
        return int(texte)

    decalage = entier("decalage", 0)
    limite = entier("limite", None)
    if limite is not None and limite < 1:
        raise ErreurApi(400, "Paramètre « limite » : 1 au moins est attendu.")
    return decalage, limite


class RouteApercu(Route):
    """`/api/v1/profils/{username}/apercu` : ce que la veille aurait retenu avec cette saisie.

    Le corps est celui d'un PUT de profil, la saisie en cours non enregistrée. L'aperçu
    est un scoring complet de la veille, facturé et limité par jour : lecture seule,
    aucun tag posé, rien marqué comme lu.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/apercu")
    methodes = ("POST",)

    def post(self, requete, username):
        self.fiche(username)
        if self.apercu is None or self.apercu.scorer is None:
            raise ErreurApi(409, "Aucun fournisseur de scoring n'est configuré, l'aperçu est indisponible.")
        saisie = requete.corps_json()
        if not isinstance(saisie, dict):
            raise ErreurApi(422, "Un profil est un objet JSON.")
        try:
            resultat = self.apercu.apercu(username, saisie)
        except LimiteApercuAtteinte as exc:
            raise ErreurApi(429, str(exc)) from exc
        except ValueError as exc:
            raise ErreurApi.refus(exc) from exc
        requete.repondre_json(200, resultat)


class RouteJournees(Route):
    """`/api/v1/profils/{username}/journees` : les journées produites, la plus récente d'abord.

    Avec `?decalage=N&limite=M` : un lot de la liste triée, plus `total`, le nombre de
    journées du profil. C'est le serveur qui découpe après le tri, l'appelant n'a ni à
    re-trier ni à filtrer. Sans paramètre de pagination : le tableau complet, comme avant.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/journees")
    methodes = ("GET",)

    def get(self, requete, username):
        fiche = self.fiche(username)
        query = requete.parametres_query()
        if not (query.get("decalage") or query.get("limite")):
            requete.repondre_json(200, [journee.en_json() for journee in self.sorties.journees(fiche.id)])
            return
        decalage, limite = _pagination(query)
        lot = self.sorties.journees(fiche.id, decalage=decalage, limite=limite)
        total = len(self.sorties.journees(fiche.id))
        requete.repondre_json(200, {"journees": [journee.en_json() for journee in lot], "total": total})


class RouteJournee(Route):
    """`/api/v1/profils/{username}/journees/{date}` : ce que la journée raconte."""

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/journees/([^/]+)")
    methodes = ("GET",)

    def get(self, requete, username, date):
        fiche = self.fiche(username)
        contenu = self.sorties.contenu(fiche.id, date)
        if contenu is None:
            raise ErreurApi(404, "Journée introuvable.")
        requete.repondre_json(200, contenu.en_json())


class RouteRedigest(Route):
    """`/api/v1/profils/{username}/journees/{date}/redigester` : refaire le digest d'une journée.

    Appelée par l'administration du site pour rejouer une journée passée : la tournée
    relit les articles lus et non lus, ne rescore que ce qui n'a pas de note en cache,
    refait le digest, et envoie la lettre quand le corps porte `{"envoyer": true}`.

    Le travail dure des minutes : la réponse part tout de suite (`202`), le re-digest
    tourne en arrière-plan. Un seul à la fois : `409` sinon. Un profil désactivé n'est
    pas rejoué : `409` aussi, la tournée ne le servirait plus de toute façon.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/journees/([^/]+)/redigester")
    methodes = ("POST",)

    def post(self, requete, username, date):
        fiche = self.fiche(username)
        jour = _jour(date)
        corps = requete.corps_json()
        if not isinstance(corps, dict):
            raise ErreurApi(422, "Un objet JSON est attendu.")
        envoyer = corps.get("envoyer")
        if not isinstance(envoyer, bool):
            raise ErreurApi(422, "« envoyer » est un booléen.")
        if fiche.document.get(CLE_DESACTIVE) is True:
            raise ErreurApi(409, f"Le profil « {username} » est désactivé, aucun re-digest.")
        if self.redigesteur is None or not self.redigesteur.lancer(username, jour, envoyer):
            raise ErreurApi(409, "Un re-digest est déjà en cours, réessayez dans quelques minutes.")
        requete.repondre_json(202, {"username": username, "jour": jour.isoformat(), "envoyer": envoyer})


class RouteRedigestTous(Route):
    """`/api/v1/journees/{date}/redigester` : refaire le digest d'une journée pour tous les profils.

    Même travail que `RouteRedigest`, mais pour tout l'annuaire en une seule tournée
    d'arrière-plan (« ReDigest Tous » de l'administration) : un seul verrou, et les
    profils sont servis les uns après les autres comme un passage ordinaire.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/journees/([^/]+)/redigester")
    methodes = ("POST",)

    def post(self, requete, date):
        jour = _jour(date)
        corps = requete.corps_json()
        if not isinstance(corps, dict):
            raise ErreurApi(422, "Un objet JSON est attendu.")
        envoyer = corps.get("envoyer")
        if not isinstance(envoyer, bool):
            raise ErreurApi(422, "« envoyer » est un booléen.")
        if self.redigesteur is None or not self.redigesteur.lancer(None, jour, envoyer):
            raise ErreurApi(409, "Un re-digest est déjà en cours, réessayez dans quelques minutes.")
        requete.repondre_json(202, {"jour": jour.isoformat(), "envoyer": envoyer, "tous": True})


class RoutePassage(Route):
    """`/api/v1/passage` : l'heure du passage quotidien, et le prochain.

    Servi par l'API parce que c'est elle qui partage l'environnement du travailleur : le
    site n'a pas à recopier un réglage qui, recopié, finirait par diverger.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/passage")
    methodes = ("GET",)

    def get(self, requete, *parametres):
        prochain = self.passage.next_run(dt.datetime.now(self.passage.timezone))
        requete.repondre_json(
            200,
            {
                "heure": self.passage.heure.isoformat("minutes"),
                "fuseau": str(self.passage.timezone),
                "prochain": prochain.isoformat(timespec="seconds"),
            },
        )


class RouteAudio(Route):
    """`/api/v1/profils/{username}/journees/{date}/audios/{nom}` : un audio, en flux."""

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/journees/([^/]+)/audios/([^/]+)")
    methodes = ("GET",)

    def get(self, requete, username, date, nom):
        fiche = self.fiche(username)
        audio = self.sorties.audio(fiche.id, date, nom)
        if audio is None:
            raise ErreurApi(404, "Audio introuvable.")
        requete.envoyer_audio(audio)


class RouteGabarits(Route):
    """`/api/v1/gabarits` : les modèles de profil proposés au site."""

    motif = re.compile(re.escape(PREFIXE) + r"/gabarits")
    methodes = ("GET",)

    def get(self, requete, *parametres):
        requete.repondre_json(200, [gabarit.en_json() for gabarit in self.gabarits])


class RouteVoix(Route):
    """`/api/v1/voix` : les voix que la page profil propose au choix.

    La liste vient du registre (`_voix` de providers.json), pas d'une liste
    dupliquée côté site : ajouter une voix au registre la rend choisissable
    partout, y compris dans la validation du document. Chaque entrée expose le
    nom (ce que la clé « voix » du profil porte), le libellé à afficher et le
    fournisseur qui la rend.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/voix")
    methodes = ("GET",)

    def get(self, requete, *parametres):
        registre = fournisseurs.registre_voix()
        requete.repondre_json(
            200,
            [
                {
                    "nom": voix.nom,
                    "label": voix.label,
                    "fournisseur": voix.fournisseur,
                    "defaut": voix.nom == fournisseurs.VOIX_DEFAUT,
                }
                for voix in registre.values()
            ],
        )


class RouteCategoriesProposees(Route):
    """`/api/v1/profils/{username}/categories` : les catégories que la page profil propose.

    Calculées ici, par `Catalogue.proposables`, et non filtrées par le site : la règle de
    visibilité est celle qui refusera l'enregistrement, et une catégorie privée d'autrui ne
    doit jamais quitter l'API, même pour être masquée.

    Le profil n'a pas besoin d'exister : la page s'affiche avant le premier enregistrement,
    qui le crée. Un nom invalide reste un 404, rien ne pouvant exister sous ce nom.
    """

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/categories")
    methodes = ("GET",)

    def get(self, requete, username):
        if not username_valide(username):
            raise ErreurApi(404, f"Profil inconnu : « {username} ».")
        try:
            catalogue = self.annuaire.catalogue()
        except CatalogueIllisible as exc:
            raise ErreurApi.refus(exc) from exc
        requete.repondre_json(
            200,
            {
                "ouvert": catalogue.ouvert,
                "categories": [entree.proposition_json() for entree in catalogue.proposables(username)],
            },
        )


class RouteCoutsProfil(Route):
    """`/api/v1/profils/{username}/couts` : les coûts relus des sorties sur sept et trente jours."""

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/couts")
    methodes = ("GET",)

    def get(self, requete, username):
        fiche = self.fiche(username)
        requete.repondre_json(200, self.sorties.couts(fiche.id, dt.date.today()))


class _RouteUsage(Route):
    """Une ressource d'usage sous `/api/v1/profils/{username}/…`, enregistrée par le site.

    Le site a déjà vérifié qui agit ; l'API ne connaît que le profil. Un profil inconnu
    est un 404, un corps mal formé un 422. L'enregistrement est idempotent (`INSERT OR
    IGNORE`) : rejouer une écriture ne compte pas deux fois.
    """

    def _fiche(self, username: str) -> Fiche:
        try:
            return self.fiche(username)
        except ProfilInconnu as exc:
            raise ErreurApi(404, str(exc)) from exc

    def _corps(self, requete) -> dict:
        corps = requete.corps_json()
        if not isinstance(corps, dict):
            raise ErreurApi(422, "Un objet JSON est attendu.")
        return corps

    def _jour(self, corps: dict, cle: str = "jour") -> str:
        jour = corps.get(cle)
        if not isinstance(jour, str) or date_valide(jour) is None:
            raise ErreurApi(422, f"« {cle} » est une date AAAA-MM-JJ.")
        return jour


class RouteConsultation(_RouteUsage):
    """`/api/v1/profils/{username}/consultations` : une consultation de la liste des résumés."""

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/consultations")
    methodes = ("POST",)

    def post(self, requete, username):
        fiche = self._fiche(username)
        jour = self._jour(self._corps(requete))
        self.annuaire.noter_consultation(fiche.username, jour)
        requete.repondre_json(200, {"username": fiche.username, "jour": jour})


class RouteEcoute(_RouteUsage):
    """`/api/v1/profils/{username}/ecoutes` : une écoute d'un audio servi par le site."""

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/ecoutes")
    methodes = ("POST",)

    def post(self, requete, username):
        fiche = self._fiche(username)
        corps = self._corps(requete)
        self.annuaire.noter_ecoute(fiche.username, self._jour(corps), self._jour(corps, "journee"))
        requete.repondre_json(200, {"username": fiche.username})


class RouteJourneesLues(_RouteUsage):
    """`/api/v1/profils/{username}/journees_lues` : les journées lues, et leur marquage."""

    motif = re.compile(re.escape(PREFIXE) + r"/profils/([^/]+)/journees_lues")
    methodes = ("GET", "POST")

    def get(self, requete, username):
        fiche = self._fiche(username)
        requete.repondre_json(200, {"dates": self.annuaire.journees_lues(fiche.username)})

    def post(self, requete, username):
        fiche = self._fiche(username)
        corps = self._corps(requete)
        origine = corps.get("origine")
        if origine not in ("pages", "audio"):
            raise ErreurApi(422, "« origine » vaut « pages » ou « audio ».")
        self.annuaire.noter_journee_lue(fiche.username, self._jour(corps, "date"), origine)
        requete.repondre_json(200, {"username": fiche.username})


class RouteUsage(Route):
    """`/api/v1/usage?jours=7` : l'usage agrégé par profil, pour l'administration du site."""

    motif = re.compile(re.escape(PREFIXE) + r"/usage")
    methodes = ("GET",)

    def get(self, requete, *parametres):
        valeurs = requete.parametres_query().get("jours")
        brut = valeurs[0] if valeurs else None
        try:
            fenetre = int(brut) if brut is not None else 7
        except ValueError:
            raise ErreurApi(422, "« jours » est un entier.")
        if not 1 <= fenetre <= 365:
            raise ErreurApi(422, "« jours » vaut entre 1 et 365.")
        requete.repondre_json(200, self.annuaire.usage(fenetre))


#: Les routes servies, dans l'ordre où elles sont essayées.
ROUTES = (
    RouteDesabonnementLecture,
    RouteDesabonnements,
    RouteRetourLecture,
    RouteRetours,
    RouteProfils,
    RouteProfil,
    RouteApercu,
    RouteJournees,
    RouteJournee,
    RouteRedigest,
    RouteRedigestTous,
    RouteRetourJournee,
    RouteCoutsProfil,
    RouteAudio,
    RoutePassage,
    RouteGabarits,
    RouteVoix,
    RouteCategoriesProposees,
    RouteConsultation,
    RouteEcoute,
    RouteJourneesLues,
    RouteUsage,
)
