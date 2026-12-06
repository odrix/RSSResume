"""L'aperçu du profil : la veille notée avec la saisie en cours, en lecture seule.

Ce que ces tests protègent : aucun tag posé ni rien marqué comme lu, la limite par
profil et par jour (un aperçu qui échoue ne la consomme pas), le coût journalisé à
part (table `apercus`, aucun journal de journée), le profil soumis bien passé au
noteur, et le contrat de la route API.
"""

import dataclasses
import datetime as dt
import pathlib
import sqlite3
import tempfile
import threading
import unittest
import zoneinfo

from rssresume import runlog
from rssresume.annuaire_sqlite import AnnuaireSqlite, LimiteApercuAtteinte
from rssresume.api.serveur import ApplicationApi
from rssresume.api.sorties import Sorties
from rssresume.apercu import ServiceApercu
from rssresume.models import Article
from rssresume.profil import ChampInvalide
from tests.support import (
    FakeCacheScoring,
    FakeFreshRSSClient,
    FakeScorer,
    make_config,
)
from tests.test_api import JETON, ServeurTestCase

FUSEAU = zoneinfo.ZoneInfo("Europe/Paris")

SAISIE = {
    "profil": "Nouveau texte de veille, non enregistré.",
    "stack": ["Traefik"],
    "email": ["moi@example.com"],
    "prenom": "Adrien",
    "securite": "exploitant",
}


def article(item_id, titre, categorie="Tech", flux="AI Feed"):
    return Article(
        item_id=item_id,
        category=categorie,
        title=titre,
        url=f"https://example.com/{item_id}",
        published_at=dt.datetime(2026, 8, 23, 8, 0, tzinfo=dt.timezone.utc),
        feed_title=flux,
        content_text=f"Extrait de « {titre} ».",
    )


def notes_de(scores):
    """Les notes rendues par la doublure de noteur, une par article reçu."""
    return [
        {"id": item_id, "score": score, "thematique": "cyber", "angle": f"Angle de {item_id}", "notee": True}
        for item_id, score in scores.items()
    ]


def veille_attendue():
    """La journée que le scheduler digérerait maintenant : la veille dans le fuseau."""
    return dt.datetime.now(FUSEAU).date() - dt.timedelta(days=1)


class ServiceApercuTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = pathlib.Path(self._tmp.name)
        self.annuaire = AnnuaireSqlite(self.tmpdir / "profils.sqlite3")
        self.annuaire.creer("moi", {"profil": "Veille tech.", "stack": [], "email": [], "prenom": ""})
        self.config = make_config(self.tmpdir / "output")
        self.articles = {
            "Tech": [
                article("item-1", "Faille critique"),
                article("item-2", "Nouveau framework"),
                article("item-3", "Rapport annuel"),
                article("item-4", "Test de casque"),
            ],
            "News": [article("news-1", "Élections", categorie="News", flux="Journal")],
        }
        self.freshrss = FakeFreshRSSClient(self.articles)
        self.cache = FakeCacheScoring()
        self.scorer = FakeScorer(
            notes=notes_de({"item-1": 9, "item-2": 8, "item-3": 6, "item-4": 4, "news-1": 5})
        )
        self.service = ServiceApercu(
            self.config, self.annuaire, self.scorer, 5, freshrss=self.freshrss, cache_scoring=self.cache
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_lecture_seule_aucun_tag_rien_marque_lu_rien_enregistre(self):
        self.service.apercu("moi", SAISIE)
        self.assertEqual([], self.freshrss.marked_as_read)
        self.assertEqual([], self.freshrss.digested)
        self.assertEqual([], self.cache.enregistrements)
        # Aucun journal de journée non plus : le coût va à la table `apercus` seule.
        self.assertEqual([], list(self.tmpdir.rglob("*.log.json")))
        self.assertEqual([], list(self.tmpdir.rglob("journee.json")))

    def test_le_profil_soumis_est_passe_au_noteur(self):
        self.service.apercu("moi", SAISIE)
        self.scorer.score_articles.assert_called()
        appel = self.scorer.score_articles.call_args
        self.assertEqual(SAISIE["profil"], appel.kwargs["profil"])
        self.assertIn("axes", appel.kwargs)

    def test_resultat_retenus_tries_seuil_juste_sous_le_seuil(self):
        resultat = self.service.apercu("moi", SAISIE)
        self.assertEqual("moi", resultat["username"])
        self.assertEqual(veille_attendue().isoformat(), resultat["jour"])
        self.assertEqual(1, resultat["rang_jour"])
        self.assertEqual(5, resultat["limite_jour"])
        self.assertEqual(5, resultat["articles_lus"])
        self.assertEqual(2, resultat["retenus"])

        tech = next(c for c in resultat["categories"] if c["categorie"] == "Tech")
        self.assertEqual(7, tech["seuil"])
        self.assertEqual(7, tech["seuil_applique"])
        self.assertFalse(tech["repliee"])
        # Triés par score décroissant, avec note et angle.
        self.assertEqual([9, 8], [a["score"] for a in tech["articles"]])
        self.assertEqual("Faille critique", tech["articles"][0]["titre"])
        self.assertEqual("AI Feed", tech["articles"][0]["source"])
        self.assertEqual("Angle de item-1", tech["articles"][0]["angle"])
        # Juste sous le seuil appliqué : score == seuil - 1.
        self.assertEqual([6], [a["score"] for a in tech["juste_sous_le_seuil"]])
        self.assertEqual("Rapport annuel", tech["juste_sous_le_seuil"][0]["titre"])

    def test_repli_quand_les_jours_sont_creux(self):
        config = dataclasses.replace(self.config, min_digest_items=5)
        service = ServiceApercu(
            config, self.annuaire, FakeScorer(notes=notes_de({"item-1": 6, "item-2": 6, "item-3": 6, "item-4": 4, "news-1": 5})),
            5, freshrss=self.freshrss, cache_scoring=self.cache,
        )
        resultat = service.apercu("moi", SAISIE)
        tech = next(c for c in resultat["categories"] if c["categorie"] == "Tech")
        self.assertEqual(7, tech["seuil"])
        self.assertEqual(5, tech["seuil_applique"])
        self.assertTrue(tech["repliee"])
        self.assertEqual([6, 6, 6], [a["score"] for a in tech["articles"]])
        # À seuil appliqué - 1 = 4 : le quatrième article.
        self.assertEqual([4], [a["score"] for a in tech["juste_sous_le_seuil"]])

    def test_les_categories_suivies_de_la_saisie_s_appliquent(self):
        resultat = self.service.apercu("moi", {**SAISIE, "categories": ["News"]})
        self.assertEqual(["News"], [c["categorie"] for c in resultat["categories"]])

    def test_categories_deterministes_exclues(self):
        self.freshrss._articles_by_category["1 - Alertes CERT-FR"] = [
            article("avis-1", "Avis CERT-FR", categorie="1 - Alertes CERT-FR")
        ]
        config = dataclasses.replace(self.config, certfr_categories=["1 - Alertes CERT-FR"])
        service = ServiceApercu(
            config, self.annuaire, self.scorer, 5, freshrss=self.freshrss, cache_scoring=self.cache
        )
        resultat = service.apercu("moi", SAISIE)
        self.assertNotIn("1 - Alertes CERT-FR", [c["categorie"] for c in resultat["categories"]])

    def test_limite_par_profil_et_par_jour(self):
        for rang in range(1, 6):
            resultat = self.service.apercu("moi", SAISIE)
            self.assertEqual(rang, resultat["rang_jour"])
        with self.assertRaises(LimiteApercuAtteinte):
            self.service.apercu("moi", SAISIE)

    def _compte_apercus(self):
        connexion = sqlite3.connect(self.tmpdir / "profils.sqlite3")
        try:
            return connexion.execute(
                "SELECT COUNT(*) FROM apercus WHERE username = 'moi'"
            ).fetchone()[0]
        finally:
            connexion.close()

    def test_echec_du_noteur_ne_consomme_pas_de_creneau(self):
        """Un aperçu qui lève après la réservation libère son créneau.

        La ligne de la table `apercus` est supprimée : la limite du jour permet
        toujours 5 aperçus réussis après des échecs, et le rang rendu à l'écran
        ne compte que les aperçus réussis.
        """
        etat = {"panne": True}

        def panne_puis_rend(articles, profil=None, axes=None):
            if etat["panne"]:
                raise RuntimeError("panne du noteur")
            return notes_de({"item-1": 9, "item-2": 8, "item-3": 6, "item-4": 4, "news-1": 5})

        scorer = FakeScorer(side_effect=panne_puis_rend)
        service = ServiceApercu(
            self.config, self.annuaire, scorer, 5, freshrss=self.freshrss, cache_scoring=self.cache
        )

        for _ in range(2):
            with self.assertRaises(RuntimeError):
                service.apercu("moi", SAISIE)
        # Les deux lignes de réservation ont été supprimées.
        self.assertEqual(0, self._compte_apercus())

        etat["panne"] = False
        # Toujours 5 aperçus réussis possibles, de rang 1 à 5.
        for rang in range(1, 6):
            resultat = service.apercu("moi", SAISIE)
            self.assertEqual(rang, resultat["rang_jour"])
        self.assertEqual(5, self._compte_apercus())
        with self.assertRaises(LimiteApercuAtteinte):
            service.apercu("moi", SAISIE)

    def test_echec_de_freshrss_ne_consomme_pas_de_creneau(self):
        def panne(categorie, jour):
            raise OSError("FreshRSS indisponible")

        self.freshrss.fetch_daily_articles = panne
        with self.assertRaises(OSError):
            self.service.apercu("moi", SAISIE)
        self.assertEqual(0, self._compte_apercus())

        # Le créneau est libéré : l'aperçu suivant réussit, de rang 1.
        articles = self.articles
        self.freshrss.fetch_daily_articles = lambda categorie, jour: articles[categorie]
        resultat = self.service.apercu("moi", SAISIE)
        self.assertEqual(1, resultat["rang_jour"])
        self.assertEqual(1, self._compte_apercus())

    def test_saisie_refusee_avec_son_champ(self):
        with self.assertRaises(ChampInvalide) as contexte:
            self.service.apercu("moi", {**SAISIE, "profil": "   "})
        self.assertEqual("profil", contexte.exception.champ)

    def test_cout_journalise_a_part_dans_la_table_apercus(self):
        # Un modèle de la grille de tarifs, pour que le coût soit un chiffre et non `None`.
        modele_tarife = "gpt-4o-mini"

        def record_et_rend(articles, profil=None, axes=None):
            runlog.record_chat("scoring", modele_tarife, {"prompt_tokens": 120, "completion_tokens": 30})
            return notes_de({"item-1": 9, "item-2": 8, "item-3": 6, "item-4": 4, "news-1": 5})

        scorer = FakeScorer(side_effect=record_et_rend)
        service = ServiceApercu(
            self.config, self.annuaire, scorer, 5, freshrss=self.freshrss, cache_scoring=self.cache
        )
        service.apercu("moi", SAISIE)

        connexion = sqlite3.connect(self.tmpdir / "profils.sqlite3")
        try:
            lignes = connexion.execute(
                "SELECT jour, cout, appels, tokens_entree, tokens_sortie, modele, articles_lus, retenus "
                "FROM apercus WHERE username = 'moi'"
            ).fetchall()
        finally:
            connexion.close()
        self.assertEqual(1, len(lignes))
        jour, cout, appels, entree, sortie, modele, lus, retenus = lignes[0]
        self.assertEqual(veille_attendue().isoformat(), jour)
        # Un appel de scoring par catégorie servie (Tech et News).
        self.assertEqual(2, appels)
        self.assertEqual(240, entree)
        self.assertEqual(60, sortie)
        self.assertIsNotNone(cout)
        self.assertGreater(cout, 0)
        self.assertEqual(modele_tarife, modele)
        self.assertEqual(5, lus)
        self.assertEqual(2, retenus)
        # Toujours aucun journal de journée écrit.
        self.assertEqual([], list(self.tmpdir.rglob("*.log.json")))

    def test_deux_apercus_simultanes_ne_melangent_pas_leurs_journaux(self):
        """Deux requêtes en même temps : chacune ne voit que son propre journal.

        Le serveur API sert chaque requête dans son thread (`ThreadingHTTPServer`) :
        avec un global de module, le second `capture()` écraserait le journal du
        premier et le coût de l'un atterrirait dans le journal de l'autre.
        """
        barriere = threading.Barrier(2)
        vus = {}

        def record_et_rend(articles, profil=None, axes=None):
            # Les deux requêtes sont dans leur `capture()` en même temps.
            barriere.wait(timeout=10)
            modele = f"modele-{threading.current_thread().name}"
            runlog.record_chat("scoring", modele, {"prompt_tokens": 10, "completion_tokens": 5})
            vus[threading.current_thread().name] = [c.model for c in runlog.active().calls]
            return notes_de({"item-1": 9, "item-2": 8, "item-3": 6, "item-4": 4})

        scorer = FakeScorer(side_effect=record_et_rend)
        service = ServiceApercu(
            self.config, self.annuaire, scorer, 5, freshrss=self.freshrss, cache_scoring=self.cache
        )
        saisie = {**SAISIE, "categories": ["Tech"]}

        fils = [
            threading.Thread(target=service.apercu, args=("moi", saisie), name="un"),
            threading.Thread(target=service.apercu, args=("moi", saisie), name="deux"),
        ]
        for fil in fils:
            fil.start()
        for fil in fils:
            fil.join(timeout=10)
            self.assertFalse(fil.is_alive())

        # Chaque fil n'a vu que son propre appel dans son propre journal actif.
        self.assertEqual(["modele-un"], vus["un"])
        self.assertEqual(["modele-deux"], vus["deux"])

        # Les deux aperçus sont bien journalisés à part, un appel de scoring chacun.
        connexion = sqlite3.connect(self.tmpdir / "profils.sqlite3")
        try:
            compte, appels = connexion.execute(
                "SELECT COUNT(*), SUM(appels) FROM apercus WHERE username = 'moi'"
            ).fetchone()
        finally:
            connexion.close()
        self.assertEqual(2, compte)
        self.assertEqual(2, appels)


class ApercuApiTests(ServeurTestCase):
    """`POST /api/v1/profils/{username}/apercu` : le contrat consommé par le site."""

    def setUp(self):
        super().setUp()
        self.annuaire.creer("moi", {"profil": "Veille tech.", "stack": [], "email": [], "prenom": ""})
        self.freshrss = FakeFreshRSSClient(
            {"Tech": [article("item-1", "Faille critique"), article("item-2", "Rapport", flux="Journal")]}
        )
        self.scorer = FakeScorer(notes=notes_de({"item-1": 9, "item-2": 5}))
        self._monter_apercu(5)

    def _monter_apercu(self, limite, scorer="noteur"):
        config = make_config(self.tmpdir / "output")
        service = ServiceApercu(
            config,
            self.annuaire,
            self.scorer if scorer == "noteur" else scorer,
            limite,
            freshrss=self.freshrss,
            cache_scoring=FakeCacheScoring(),
        )
        self.serveur.application = ApplicationApi(JETON, self.annuaire, Sorties(self.sortie), apercu=service)

    def test_apercu_200_avec_le_resultat(self):
        statut, corps = self.json("POST", "/api/v1/profils/moi/apercu", SAISIE)
        self.assertEqual(200, statut)
        self.assertEqual("moi", corps["username"])
        self.assertEqual(veille_attendue().isoformat(), corps["jour"])
        self.assertEqual(1, corps["rang_jour"])
        self.assertEqual(5, corps["limite_jour"])
        self.assertEqual(1, corps["retenus"])
        tech = corps["categories"][0]
        self.assertEqual("Tech", tech["categorie"])
        self.assertEqual([9], [a["score"] for a in tech["articles"]])
        # Seuil appliqué 7 : « juste sous le seuil » = score 6, l'article noté 5 est plus bas.
        self.assertEqual([], tech["juste_sous_le_seuil"])
        # Lecture seule : la doublure n'a rien marqué.
        self.assertEqual([], self.freshrss.marked_as_read)
        self.assertEqual([], self.freshrss.digested)

    def test_404_profil_inconnu(self):
        self.assertEqual(404, self.json("POST", "/api/v1/profils/inconnu/apercu", SAISIE)[0])

    def test_422_saisie_refusee_avec_champ(self):
        statut, corps = self.json("POST", "/api/v1/profils/moi/apercu", {**SAISIE, "profil": ""})
        self.assertEqual(422, statut)
        self.assertEqual("profil", corps["champ"])

    def test_422_corps_pas_un_objet(self):
        self.assertEqual(422, self.json("POST", "/api/v1/profils/moi/apercu", ["profil"])[0])

    def test_429_limite_atteinte(self):
        self._monter_apercu(1)
        self.assertEqual(200, self.json("POST", "/api/v1/profils/moi/apercu", SAISIE)[0])
        statut, corps = self.json("POST", "/api/v1/profils/moi/apercu", SAISIE)
        self.assertEqual(429, statut)
        self.assertIn("Limite d'aperçus atteinte", corps["erreur"])

    def test_409_sans_fournisseur_de_scoring(self):
        self._monter_apercu(5, scorer=None)
        self.assertEqual(409, self.json("POST", "/api/v1/profils/moi/apercu", SAISIE)[0])
        # Sans service du tout, pareil.
        self.serveur.application = ApplicationApi(JETON, self.annuaire, Sorties(self.sortie))
        self.assertEqual(409, self.json("POST", "/api/v1/profils/moi/apercu", SAISIE)[0])

    def test_409_sans_fournisseur_ne_reserve_pas_de_creneau(self):
        # La route refuse avant d'appeler le service : aucune ligne dans la table,
        # la limite du jour n'est pas consommée.
        self._monter_apercu(5, scorer=None)
        self.assertEqual(409, self.json("POST", "/api/v1/profils/moi/apercu", SAISIE)[0])

        connexion = sqlite3.connect(self.tmpdir / "profils.sqlite3")
        try:
            compte = connexion.execute(
                "SELECT COUNT(*) FROM apercus WHERE username = 'moi'"
            ).fetchone()[0]
        finally:
            connexion.close()
        self.assertEqual(0, compte)

    def test_405_en_get(self):
        self.assertEqual(405, self.appel("GET", "/api/v1/profils/moi/apercu")[0])
