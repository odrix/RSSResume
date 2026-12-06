"""Fusion des articles en sujets : URL exacte, puis similarité de titre."""

import datetime as dt
import unittest

from rssresume.dedoublonnage import fusionner
from rssresume.models import Article


def article(item_id, category="Tech", titre="Un titre", url="https://example.com/x"):
    return Article(
        item_id=item_id,
        category=category,
        title=titre,
        url=url,
        published_at=dt.datetime(2026, 8, 23, 8, 0, tzinfo=dt.timezone.utc),
        feed_title="Feed",
        content_text="Contenu.",
    )


class FusionParUrlTests(unittest.TestCase):
    def test_deux_articles_de_meme_url_ne_font_qu_un_sujet(self):
        """Le cas de l'item : le même lien dans deux catégories, raconté une fois."""
        tech = article("item-1", category="Tech", url="https://example.com/fait")
        news = article("item-2", category="News", url="https://example.com/fait")

        sujets = fusionner([tech, news])

        self.assertEqual(1, len(sujets))
        sujet = sujets[0]
        self.assertEqual({"item-1", "item-2"}, {a.item_id for a in sujet.articles})
        self.assertEqual(2, sujet.nb_sources)
        # Rattaché à la catégorie du premier article vu.
        self.assertEqual("Tech", sujet.categorie)
        self.assertEqual("https://example.com/fait", sujet.url)

    def test_un_article_sans_url_ne_fusionne_pas_par_url(self):
        sans_url_1 = article("item-1", titre="Premier sujet", url="")
        sans_url_2 = article("item-2", titre="Second sujet", url="")

        sujets = fusionner([sans_url_1, sans_url_2])

        self.assertEqual(2, len(sujets))


class FusionParTitreTests(unittest.TestCase):
    def test_deux_titres_proches_et_url_differentes_fusionnent(self):
        """Deux dépêches du même fait n'ont pas la même URL, mais le même titre."""
        a = article("item-1", titre="Nouvelle faille critique dans OpenSSL", url="https://a.test/1")
        b = article("item-2", titre="Nouvelle faille critique dans OpenSSL.", url="https://b.test/2")

        sujets = fusionner([a, b])

        self.assertEqual(1, len(sujets))
        self.assertEqual({"item-1", "item-2"}, {x.item_id for x in sujets[0].articles})

    def test_la_casse_et_la_ponctuation_ne_comptent_pas_dans_le_titre(self):
        a = article("item-1", titre="OpenSSL : une faille critique corrigée", url="https://a.test/1")
        b = article("item-2", titre="openssl, une faille critique corrigée !", url="https://b.test/2")

        self.assertEqual(1, len(fusionner([a, b])))

    def test_deux_sujets_distincts_ne_fusionnent_pas(self):
        a = article("item-1", titre="Bilan trimestriel du fournisseur cloud", url="https://a.test/1")
        b = article("item-2", titre="Test du casque audio sans fil", url="https://b.test/2")

        self.assertEqual(2, len(fusionner([a, b])))

    def test_un_titre_vide_ne_fusionne_rien(self):
        a = article("item-1", titre="", url="https://a.test/1")
        b = article("item-2", titre="", url="https://b.test/2")

        self.assertEqual(2, len(fusionner([a, b])))


class OrdreTests(unittest.TestCase):
    def test_les_sujets_restent_dans_l_ordre_de_lecture(self):
        articles = [
            article("item-1", titre="Premier sujet", url="https://a.test/1"),
            article("item-2", titre="Deuxième sujet", url="https://a.test/2"),
            article("item-3", category="News", titre="Troisième sujet", url="https://a.test/3"),
        ]

        sujets = fusionner(articles)

        self.assertEqual(["item-1", "item-2", "item-3"], [s.articles[0].item_id for s in sujets])

    def test_la_fusion_par_url_gagne_meme_avec_un_titre_different(self):
        """L'URL exacte est la règle la plus sûre : un article de même URL rejoint le
        sujet même quand son titre ne ressemble à rien, la similarité de titre n'y
        est pour rien."""
        a = article("item-1", titre="Le fait du jour en détail", url="https://a.test/fait")
        c = article("item-3", titre="Communiqué officiel", url="https://a.test/fait")

        sujets = fusionner([a, c])

        self.assertEqual(1, len(sujets))
        self.assertEqual({"item-1", "item-3"}, {x.item_id for x in sujets[0].articles})
        # Le sujet garde le titre de son premier article, qui le représente.
        self.assertEqual("Le fait du jour en détail", sujets[0].titre)


class PureteTests(unittest.TestCase):
    def test_la_fusion_ne_modifie_pas_l_entree_et_ne_partage_rien_entre_appels(self):
        """La lecture est partagée entre les profils d'une tournée : deux fusions sur
        les mêmes articles doivent rester indépendantes et sans effet sur l'entrée."""

        a = article("item-1", url="https://a.test/fait")
        b = article("item-2", category="News", url="https://a.test/fait")
        entree = [a, b]

        premier = fusionner(entree)
        second = fusionner(entree)

        # L'entrée n'a pas bougé, et les deux résultats sont des objets distincts.
        self.assertEqual([a, b], entree)
        self.assertIsNot(premier[0], second[0])
        self.assertEqual(premier[0].articles, second[0].articles)
        self.assertEqual(1, len(premier))
        self.assertEqual(1, len(second))


if __name__ == "__main__":
    unittest.main()
