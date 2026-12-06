"""L'aperçu du profil : ce que la veille aurait retenu avec la saisie en cours.

Le bouton « Aperçu » de la page profil note les articles de la veille — déjà lus
compris — avec le profil **soumis**, non enregistré, et montre ceux qui passeraient
le seuil. C'est un scoring complet, facturé : il est limité par profil et par jour
(`RSSRESUME_APERCU_LIMITE_JOUR`), et son coût est journalisé à part, dans la table
`apercus` de la base, jamais dans un journal de journée. Un aperçu qui échoue en
cours de route (noteur, FreshRSS…) libère son créneau : il ne compte pas dans la
limite du jour.

**Lecture seule.** Aucun tag n'est posé dans FreshRSS, rien n'est marqué comme lu :
le cache de scoring est consulté sous l'empreinte du profil soumis, jamais écrit.
Un article déjà noté sous une autre empreinte est donc renoté pour l'occasion, et
cette note n'est enregistrée nulle part : le prochain passage la repiera.
"""

from __future__ import annotations

import datetime as dt
import os

from rssresume import runlog
from rssresume.annuaire_sqlite import AnnuaireSqlite, LimiteApercuAtteinte
from rssresume.cache_scoring import CacheScoringSqlite
from rssresume.config import AppConfig
from rssresume.digest import SCORING_EXCERPT_LENGTH
from rssresume.external.freshrss import FreshRSSClient
from rssresume.models import Article, Note
from rssresume.axes import CLE_AXES
from rssresume.profil import CLE_CATEGORIES, Lecteur, profil_depuis_dict
from rssresume.protocols import FreshRSSClientProtocol, ScorerProtocol, ScoringCacheProtocol
from rssresume.scheduler import ENV_DAYS_BACK, parse_days_back
from rssresume.tools import console


class ServiceApercu:
    """Note la veille d'un profil avec une saisie de profil non enregistrée.

    `config` est celle de l'installation (sans personne servie) ; la saisie soumise
    est appliquée par-dessus via `AppConfig.pour`, exactement comme le serait le
    document enregistré. `freshrss` et `cache_scoring` sont injectés pour les tests ;
    sans eux, le vrai client FreshRSS (articles lus compris) et le cache de la base
    des profils.
    """

    def __init__(
        self,
        config: AppConfig,
        annuaire: AnnuaireSqlite,
        scorer: ScorerProtocol | None,
        limite_jour: int,
        freshrss: FreshRSSClientProtocol | None = None,
        cache_scoring: ScoringCacheProtocol | None = None,
    ):
        self._config = config
        self._annuaire = annuaire
        self.scorer = scorer
        self._limite_jour = limite_jour
        self._freshrss = freshrss
        self._cache_scoring = cache_scoring

    def apercu(self, username: str, saisie: object) -> dict:
        """L'aperçu de la veille pour `username` avec cette saisie. `ValueError` si la
        saisie est refusée, `LimiteApercuAtteinte` si le jour a déjà ses aperçus. Si le
        scoring échoue après la réservation, le créneau est libéré (`annuler_apercu`)
        et l'exception repart telle quelle."""
        fiche = self._annuaire.fiche(username)
        catalogue = self._annuaire.catalogue()
        # Les catégories déjà suivies passent sans revérification, comme à
        # l'enregistrement : une catégorie retirée du catalogue depuis ne bloque pas
        # un aperçu qui la renvoie telle quelle.
        acquises = [
            categorie
            for categorie in (fiche.document.get(CLE_CATEGORIES) or [])
            if isinstance(categorie, str)
        ]
        # Une saisie `axes: []` signifie « revenir aux rubriques par défaut », comme dans
        # `annuaire_sqlite` à l'enregistrement : la clé est omise plutôt qu'une liste vide
        # envoyée, que `Axes.declares` refuserait (minimum 3 axes).
        if saisie.get(CLE_AXES) == []:
            saisie = {cle: valeur for cle, valeur in saisie.items() if cle != CLE_AXES}

        profil = profil_depuis_dict(saisie, username, catalogue, username, acquises)

        jour = self._jour_score()
        rang, ligne = self._annuaire.reserver_apercu(username, jour.isoformat(), self._limite_jour)
        console.log(
            f"Aperçu de « {username} » pour la veille du {jour.isoformat()} "
            f"({rang}ᵉ du jour, limite {self._limite_jour})"
        )

        try:
            # `Lecteur` exige un identifiant valide : celui du profil stocké, que la
            # saisie non enregistrée ne porte pas.
            profil.id = fiche.id
            config = self._config.pour(Lecteur(username, profil))

            client = self._freshrss or FreshRSSClient(self._config, include_read=True)
            cache = self._cache_scoring or CacheScoringSqlite(self._annuaire.chemin)
            empreinte = (
                self.scorer.scoring_fingerprint(profil.texte, profil.axes) if self.scorer else None
            )

            # Un journal actif qui n'écrit rien : le coût de ce scoring est journalisé
            # dans la table `apercus`, pas dans un `<categorie>.log.json` de journée.
            with runlog.capture() as journal:
                categories = [
                    categorie
                    for categorie in config.categories_servies(client.list_categories())
                    if not config.est_deterministe(categorie)
                ]
                blocs = [
                    self._apercu_categorie(client, cache, categorie, jour, config, profil.texte, profil.axes, empreinte)
                    for categorie in categories
                ]
            comptes = journal.cumul()

            articles_lus = sum(bloc["articles_lus"] for bloc in blocs)
            retenus = sum(len(bloc["articles"]) for bloc in blocs)
            self._annuaire.terminer_apercu(
                username,
                jour.isoformat(),
                ligne,
                cout=comptes.as_json()["total"],
                appels=len(comptes.calls),
                tokens_entree=sum(call.input_tokens for call in comptes.calls),
                tokens_sortie=sum(call.output_tokens for call in comptes.calls),
                modele=",".join(sorted({call.model for call in comptes.calls})) or None,
                articles_lus=articles_lus,
                retenus=retenus,
            )
        except BaseException as exc:
            # Un aperçu qui échoue après la réservation ne consomme pas le créneau :
            # la ligne est supprimée, elle ne compte plus dans la limite du jour et
            # le rang des aperçus réussis reste continu. L'échec est tracé sur la
            # sortie d'erreur, comme tout échec d'exécution.
            self._annuaire.annuler_apercu(username, jour.isoformat(), ligne)
            console.error(
                f"Aperçu de « {username} » pour la veille du {jour.isoformat()} échoué "
                f"({exc.__class__.__name__} : {exc}) : le créneau du jour est libéré."
            )
            raise

        return {
            "username": username,
            "jour": jour.isoformat(),
            "articles_lus": articles_lus,
            "retenus": retenus,
            "rang_jour": rang,
            "limite_jour": self._limite_jour,
            "categories": blocs,
        }

    def _jour_score(self) -> dt.date:
        """La journée scorée : la veille au sens du scheduler, dans le fuseau configuré.

        `RSSRESUME_SCHEDULE_DAYS_BACK` décide, comme pour le passage du matin : un
        aperçu demande ce que le digest de ce matin racontera, pas la journée en cours.
        """
        jours_back = parse_days_back(os.getenv(ENV_DAYS_BACK))
        return dt.datetime.now(self._config.timezone).date() - dt.timedelta(days=jours_back)

    def _apercu_categorie(
        self,
        client: FreshRSSClientProtocol,
        cache: ScoringCacheProtocol,
        categorie: str,
        jour: dt.date,
        config: AppConfig,
        profil: str,
        axes,
        empreinte: str | None,
    ) -> dict:
        """Une catégorie de l'aperçu : articles retenus par score décroissant, seuil
        appliqué, et ceux à un point sous le seuil."""
        articles = client.fetch_daily_articles(categorie, jour)
        notes = self._notes(cache, articles, profil, axes, empreinte)

        regle = config.selection_rule(categorie)
        selection = regle.appliquer(articles, lambda article: self._score(article, notes))

        def en_json(article: Article) -> dict:
            note = notes.get(article.item_id) or Note(score=0)
            return {
                "titre": article.title,
                "source": article.feed_title,
                "url": article.url,
                "score": note.score,
                "thematique": note.thematique,
                "angle": note.angle,
            }

        seuil = selection.seuil
        retenus_ids = {article.item_id for article in selection.retenus}
        juste_sous = [
            article
            for article in articles
            if article.item_id not in retenus_ids
            and self._score(article, notes) == seuil - 1
        ]
        return {
            "categorie": categorie,
            "seuil": regle.seuil,
            "seuil_applique": seuil,
            "repliee": selection.repliee,
            "articles_lus": len(articles),
            # `appliquer` a déjà trié par score décroissant.
            "articles": [en_json(article) for article in selection.retenus],
            "juste_sous_le_seuil": sorted(
                (en_json(article) for article in juste_sous),
                key=lambda entree: entree["score"],
                reverse=True,
            ),
        }

    def _notes(
        self,
        cache: ScoringCacheProtocol,
        articles: list[Article],
        profil: str,
        axes,
        empreinte: str | None,
    ) -> dict[str, Note]:
        """Les notes de la catégorie : relues du cache sous l'empreinte du profil soumis,
        calculées pour le reste. **Aucune n'est enregistrée** : l'aperçu est en lecture seule."""
        notes: dict[str, Note] = {}
        a_noter: list[Article] = []
        for article in articles:
            note = cache.note(article.item_id, empreinte) if empreinte is not None else None
            if note is not None and axes.contient(note.thematique):
                notes[article.item_id] = note
            else:
                a_noter.append(article)
        if a_noter and self.scorer is not None:
            calculees = self.scorer.score_articles(
                [
                    {
                        "id": article.item_id,
                        "title": article.title,
                        "summary": article.content_text[:SCORING_EXCERPT_LENGTH],
                        "source": article.feed_title,
                        "url": article.url,
                    }
                    for article in a_noter
                ],
                profil=profil,
                axes=axes,
            )
            for note in calculees:
                if note.get("notee", True):
                    notes[note["id"]] = Note(
                        score=note["score"], thematique=note["thematique"], angle=note["angle"]
                    )
        return notes

    @staticmethod
    def _score(article: Article, notes: dict[str, Note]) -> int:
        note = notes.get(article.item_id)
        return note.score if note else 0
