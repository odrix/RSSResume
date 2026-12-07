import dataclasses
import datetime as dt
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from rssresume import certfr, runlog
from rssresume.config import AppConfig
from rssresume.digest import DigestService
from rssresume.models import ORIGINE_MONTAGE, Article, CategoryDigest, Link, Montage
from rssresume.newsletter import Lettre
from rssresume.profil import FluxExclus, Securite
from rssresume.summaries import SummaryGenerator
from rssresume.tools.text import all_excluded_message, all_merged_message
from tests.support import (
    FakeAudioGenerator,
    FakeCacheScoring,
    FakeEmailSender,
    FakeFreshRSSClient,
    FakeScorer,
    make_config,
)

DAY = dt.date(2026, 8, 23)


def make_article(category="Tech", title="Nouveau modèle", item_id="item-1"):
    # URL unique par article : deux articles de même URL sont un même sujet (BL-029).
    return Article(
        item_id=item_id,
        category=category,
        title=title,
        url=f"https://example.com/{item_id}",
        published_at=dt.datetime(2026, 8, 23, 8, 0, tzinfo=dt.timezone.utc),
        feed_title="AI Feed",
        content_text="Un nouveau modèle améliore les performances.",
    )


class EnrichissementCveTests(unittest.TestCase):
    """La page d'un avis est lue UNE fois, et son texte reste dans les articles retenus.

    Elle a trois lecteurs, le résumé de la catégorie, l'appariement sur la stack, et
    l'audio de journée. Lue au moment du résumé, elle était rechargée pour chacun, et
    surtout les deux autres travaillaient sur le seul titre.
    """

    def _run(self, articles):
        avis = Article(
            item_id="cve-1",
            category="Tech",
            title="CVE-2026-1234 : RCE dans X",
            url="https://example.com/avis",
            published_at=dt.datetime(2026, 8, 23, 8, 0, tzinfo=dt.timezone.utc),
            feed_title="Alertes",
            content_text="Un avis.",
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            service = DigestService(
                config=make_config(tmpdir),
                freshrss_client=FakeFreshRSSClient({"Tech": articles or [avis], "News": []}),
                cache_scoring=FakeCacheScoring(),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
            )
            return service.run(DAY, send_email=False)

    def test_the_advisory_page_is_read_once_and_kept_on_the_article(self):
        from rssresume.tools import cve

        with mock.patch.object(
            cve, "fetch_detail", return_value="Versions 1.0 à 1.4 touchées."
        ) as fetch:
            digests = self._run(None)

        fetch.assert_called_once_with("https://example.com/avis")
        self.assertIn("Versions 1.0 à 1.4 touchées.", digests[0].selected[0].content_text)

    def test_an_article_without_a_cve_is_left_alone(self):
        from rssresume.tools import cve

        with mock.patch.object(cve, "fetch_detail") as fetch:
            self._run([make_article()])

        fetch.assert_not_called()


class MarkAsReadTests(unittest.TestCase):
    def _run(self, articles_by_category, **kwargs):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = make_config(tmpdir)
            client = FakeFreshRSSClient(articles_by_category)
            service = DigestService(
                config=config,
                freshrss_client=client,
                cache_scoring=FakeCacheScoring(),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
            )
            service.run(DAY, **kwargs)
            return client

    def test_processed_articles_are_marked_as_read(self):
        articles = [make_article(item_id="item-1"), make_article(item_id="item-2")]
        client = self._run({"Tech": articles, "News": []}, send_email=False)

        self.assertEqual(["item-1", "item-2"], [article.item_id for article in client.marked_as_read])

    def test_dry_run_does_not_mark_articles_as_read(self):
        client = self._run({"Tech": [make_article()], "News": []}, send_email=False, write_tags=False, mark_read=False)

        self.assertEqual([], client.marked_as_read)

    def test_empty_categories_trigger_no_marking(self):
        client = self._run({"Tech": [], "News": []}, send_email=False)

        self.assertEqual([], client.marked_as_read)

    def test_digested_articles_are_tagged(self):
        articles = [make_article(item_id="item-1"), make_article(item_id="item-2")]
        client = self._run({"Tech": articles, "News": []}, send_email=False)

        self.assertEqual(["item-1", "item-2"], client.digested)

    def test_dry_run_does_not_tag_digested_articles(self):
        client = self._run({"Tech": [make_article()], "News": []}, send_email=False, write_tags=False, mark_read=False)

        self.assertEqual([], client.digested)

    def test_empty_categories_are_not_tagged(self):
        client = self._run({"Tech": [], "News": []}, send_email=False)

        self.assertEqual([], client.digested)


class DigestServiceTests(unittest.TestCase):
    def test_run_generates_one_audio_per_non_empty_category_and_sends_email(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = make_config(tmpdir)
            email_sender = FakeEmailSender()
            service = DigestService(
                config=config,
                freshrss_client=FakeFreshRSSClient({"Tech": [make_article()], "News": []}),
                cache_scoring=FakeCacheScoring(),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=email_sender,
            )

            digests = service.run(DAY)

            self.assertEqual(["Tech", "News"], [digest.category for digest in digests])
            self.assertIn("Nouveau modèle", digests[0].summary_text)
            self.assertIn("Aucun nouvel article", digests[1].summary_text)
            self.assertEqual(1, len(email_sender.messages))
            self.assertEqual([pathlib.Path(tmpdir) / "2026-08-23" / "tech.wav"], email_sender.messages[0][2])

    def test_email_body_carries_the_links_the_audio_cannot(self):
        """L'audio ne cite aucune URL ; l'email est le seul endroit pour retrouver l'article."""
        with tempfile.TemporaryDirectory() as tmpdir:
            config = make_config(tmpdir)
            email_sender = FakeEmailSender()
            DigestService(
                config=config,
                freshrss_client=FakeFreshRSSClient({"Tech": [make_article()], "News": []}),
                cache_scoring=FakeCacheScoring(),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=email_sender,
            ).run(DAY)

            subject, body, _, html = email_sender.messages[0]

            self.assertIn("À lire :", body)
            self.assertIn("Nouveau modèle (AI Feed)", body)
            self.assertIn("https://example.com/item-1", body)
            # La catégorie sans article n'ajoute pas de bloc de liens vide.
            self.assertEqual(1, body.count("À lire :"))
            # Le même lien est cliquable dans la version mise en page.
            self.assertIn('href="https://example.com/item-1"', html)
            self.assertIn("Veille du 23 août 2026", subject)

    def test_run_writes_one_directory_per_day(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = make_config(tmpdir)
            service = DigestService(
                config=config,
                freshrss_client=FakeFreshRSSClient({"Tech": [make_article()], "News": []}),
                cache_scoring=FakeCacheScoring(),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
            )

            digests = service.run(DAY, send_email=False)

            day_dir = pathlib.Path(tmpdir) / "2026-08-23"
            self.assertEqual(day_dir, digests[0].audio_path.parent)
            self.assertEqual(day_dir, digests[1].marker_path.parent)

    def test_run_writes_empty_marker_instead_of_audio_for_empty_category(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = make_config(tmpdir)
            service = DigestService(
                config=config,
                freshrss_client=FakeFreshRSSClient({"Tech": [], "News": []}),
                cache_scoring=FakeCacheScoring(),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
            )

            digests = service.run(DAY, send_email=False)

            marker = digests[0].marker_path
            self.assertIsNone(digests[0].audio_path)
            self.assertEqual(pathlib.Path(tmpdir) / "2026-08-23" / "tech.no-article", marker)
            self.assertTrue(marker.exists())
            self.assertEqual(0, marker.stat().st_size)

    def test_run_never_calls_generators_for_empty_categories(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_generator = mock.Mock()
            audio_generator = mock.Mock()
            service = DigestService(
                config=make_config(tmpdir),
                freshrss_client=FakeFreshRSSClient({"Tech": [], "News": []}),
                cache_scoring=FakeCacheScoring(),
                summary_generator=summary_generator,
                audio_generator=audio_generator,
                email_sender=FakeEmailSender(),
            )

            service.run(DAY, send_email=False)

            summary_generator.summarize.assert_not_called()
            audio_generator.synthesize.assert_not_called()

    def test_run_uses_discovered_categories_when_not_configured(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = make_config(tmpdir)
            config = AppConfig(**{**config.__dict__, "categories": []})
            email_sender = FakeEmailSender()
            service = DigestService(
                config=config,
                freshrss_client=FakeFreshRSSClient({"Culture": []}),
                cache_scoring=FakeCacheScoring(),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=email_sender,
            )

            digests = service.run(DAY, send_email=False)

            self.assertEqual(["Culture"], [digest.category for digest in digests])
            self.assertEqual([], email_sender.messages)

    def test_run_skips_excluded_categories(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = make_config(tmpdir)
            config = AppConfig(**{**config.__dict__, "categories": [], "excluded_categories": ["non classé"]})
            service = DigestService(
                config=config,
                freshrss_client=FakeFreshRSSClient({"Tech": [], "Non classé": []}),
                cache_scoring=FakeCacheScoring(),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
            )

            digests = service.run(DAY, send_email=False)

            self.assertEqual(["Tech"], [digest.category for digest in digests])


class LinksTests(unittest.TestCase):
    """`CategoryDigest.links` est dérivé de la sélection, jamais saisi à part."""

    def test_links_follow_the_reading_order_of_the_summary(self):
        selected = [
            make_article(title="Premier", item_id="item-1"),
            make_article(title="Second", item_id="item-2"),
        ]
        digest = CategoryDigest(
            category="Tech", articles=selected, summary_text="résumé", selected=selected
        )

        self.assertEqual(
            [
                Link("Premier", "AI Feed", "https://example.com/item-1"),
                Link("Second", "AI Feed", "https://example.com/item-2"),
            ],
            digest.links,
        )

    def test_an_article_without_url_yields_no_link(self):
        selected = [dataclasses.replace(make_article(), url="")]
        digest = CategoryDigest(
            category="Tech", articles=selected, summary_text="résumé", selected=selected
        )

        self.assertEqual([], digest.links)

    def test_a_category_without_selection_has_no_link(self):
        digest = CategoryDigest(category="Tech", articles=[], summary_text="aucun article")

        self.assertEqual([], digest.links)


class CertfrRoutingTests(unittest.TestCase):
    """Une catégorie routée quitte le pipeline LLM en entier, et rien ne l'y ramène.

    C'est toute la promesse du traitement déterministe : volume élevé, format
    répétitif, mauvais rendu audio. Un scoring, un résumé ou une synthèse qui
    repasserait par là annulerait l'économie sans que rien ne le dise, sinon la facture.
    """

    CATEGORIE = "1 - Alertes et avis CERT-FR ANSSI"

    def _avis(self, titre, contenu="", item_id="avis-1"):
        return dataclasses.replace(
            make_article(category=self.CATEGORIE, title=titre, item_id=item_id),
            content_text=contenu,
            url=f"https://www.cert.ssi.gouv.fr/avis/{item_id}/",
            feed_title="CERT-FR - Avis de securite",
        )

    def _service(self, tmpdir, articles, routees=None, securite=None, **collaborateurs):
        config = make_config(tmpdir)
        config = AppConfig(
            **{
                **config.__dict__,
                "categories": [self.CATEGORIE],
                "certfr_categories": [self.CATEGORIE if routees is None else routees],
                **({"securite": securite} if securite is not None else {}),
            }
        )
        client = FakeFreshRSSClient({self.CATEGORIE: articles})
        service = DigestService(
            config=config,
            freshrss_client=client,
            cache_scoring=FakeCacheScoring(),
            summary_generator=collaborateurs.get("summary_generator") or SummaryGenerator(None),
            audio_generator=collaborateurs.get("audio_generator") or FakeAudioGenerator(),
            email_sender=FakeEmailSender(),
            scorer=collaborateurs.get("scorer"),
            certfr_service=certfr.CertfrService(
                certfr.Stack([certfr.Composant("Keycloak", ["RH-SSO"])])
            ),
        )
        return service, client

    def test_a_routed_category_never_calls_the_scorer_the_summarizer_or_the_tts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            scorer, summary_generator, audio_generator = mock.Mock(), mock.Mock(), mock.Mock()
            service, _ = self._service(
                tmpdir,
                [self._avis("Multiples vulnérabilités dans Keycloak (25 août 2026)")],
                scorer=scorer,
                summary_generator=summary_generator,
                audio_generator=audio_generator,
            )

            digest, = service.run(DAY, send_email=False)

            scorer.score_articles.assert_not_called()
            summary_generator.summarize.assert_not_called()
            audio_generator.synthesize.assert_not_called()
            self.assertIsNone(digest.audio_path)

    def test_every_advisory_of_a_routed_category_is_marked_as_read(self):
        """« Les autres avis sont marqués lus sans être résumés » : ils sont tous dans `articles`."""
        with tempfile.TemporaryDirectory() as tmpdir:
            service, client = self._service(
                tmpdir,
                [
                    self._avis("Multiples vulnérabilités dans Keycloak (25 août 2026)"),
                    self._avis(
                        "Multiples vulnérabilités dans Google Chrome (26 août 2026)",
                        item_id="avis-2",
                    ),
                ],
            )

            service.run(DAY, send_email=False)

            self.assertEqual(
                ["avis-1", "avis-2"], [article.item_id for article in client.marked_as_read]
            )

    def test_only_the_advisories_touching_the_stack_reach_the_email_links(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            service, _ = self._service(
                tmpdir,
                [
                    self._avis("Multiples vulnérabilités dans Google Chrome (26 août 2026)"),
                    self._avis(
                        "Multiples vulnérabilités dans RH-SSO (25 août 2026)",
                        "Elles permettent une exécution de code arbitraire à distance.",
                        item_id="avis-2",
                    ),
                ],
            )

            digest, = service.run(DAY, send_email=False)

            self.assertEqual(2, len(digest.articles))
            self.assertEqual(["avis-2"], [article.item_id for article in digest.selected])
            self.assertIn("Keycloak, exécution de code arbitraire à distance", digest.summary_text)

    def test_the_category_is_routed_even_when_the_variable_drops_the_accents(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            service, _ = self._service(
                tmpdir,
                [self._avis("Multiples vulnérabilités dans Keycloak (25 août 2026)")],
                routees="1 - alertes et avis cert-fr anssi",
                summary_generator=mock.Mock(),
            )

            digest, = service.run(DAY, send_email=False)

            self.assertIn("avis CERT-FR aujourd'hui", digest.summary_text)

    def test_an_unrouted_category_keeps_the_llm_pipeline(self):
        """Le garde-fou symétrique : sans la variable, rien ne change pour personne."""
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_generator = mock.Mock()
            summary_generator.summarize.return_value = "Le résumé."
            service, _ = self._service(
                tmpdir,
                [self._avis("Multiples vulnérabilités dans Keycloak (25 août 2026)")],
                routees="Une autre catégorie",
                summary_generator=summary_generator,
            )

            service.run(DAY, send_email=False)

            summary_generator.summarize.assert_called_once()

    def test_a_routed_category_without_any_advisory_writes_the_usual_marker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            service, _ = self._service(tmpdir, [], summary_generator=mock.Mock())

            digest, = service.run(DAY, send_email=False)

            self.assertTrue(digest.marker_path.exists())
            self.assertIn("Aucun nouvel article", digest.summary_text)

    def test_regime_aucun_leaves_the_routed_category_out_of_the_day(self):
        """En régime « aucun », la catégorie CERT-FR n'est pas traitée du tout :
        aucun avis de sécurité ne doit apparaître dans la journée."""
        with tempfile.TemporaryDirectory() as tmpdir:
            service, _ = self._service(
                tmpdir,
                [self._avis("Multiples vulnérabilités dans Keycloak (25 août 2026)")],
                securite=Securite.AUCUN,
            )

            self.assertEqual([], service.run(DAY, send_email=False))

    def test_another_regime_serves_the_routed_category_normally(self):
        """Le garde-fou symétrique : hors du régime « aucun », la catégorie routée
        est traitée comme avant, par le pipeline déterministe."""
        with tempfile.TemporaryDirectory() as tmpdir:
            service, _ = self._service(
                tmpdir,
                [self._avis("Multiples vulnérabilités dans Keycloak (25 août 2026)")],
                securite=Securite.EXPLOITANT,
            )

            digest, = service.run(DAY, send_email=False)

            self.assertEqual(self.CATEGORIE, digest.category)
            self.assertIn("avis CERT-FR aujourd'hui", digest.summary_text)


class AudioGlobalTests(unittest.TestCase):
    """Ce que ces tests protègent : en mode `global`, un seul fichier est écrit, celui
    de la journée, et aucune catégorie n'en produit plus. Les deux modes ne doivent
    jamais coexister dans un même répertoire, sans quoi l'email joindrait les deux."""

    def _run(self, articles_by_category, mode, montage_service=None, **kwargs):
        tmpdir = tempfile.mkdtemp()
        config = dataclasses.replace(make_config(tmpdir), audio_mode=mode)
        sender = FakeEmailSender()
        service = DigestService(
            config=config,
            freshrss_client=FakeFreshRSSClient(articles_by_category),
            cache_scoring=FakeCacheScoring(),
            summary_generator=SummaryGenerator(None),
            audio_generator=FakeAudioGenerator(),
            email_sender=sender,
            montage_service=montage_service,
        )
        digests = service.run(DAY, **kwargs)
        return pathlib.Path(tmpdir) / DAY.isoformat(), digests, sender

    def test_by_category_each_category_keeps_its_own_file(self):
        jour, digests, _ = self._run(
            {"Tech": [make_article()], "News": [make_article(category="News", item_id="item-news", title="Une autre nouvelle")]},
            "category",
            send_email=False,
        )

        self.assertEqual(["tech.wav", "news.wav"], [d.audio_path.name for d in digests])
        self.assertFalse((jour / "journee.wav").exists())

    def test_globally_a_single_file_carries_the_whole_day(self):
        jour, digests, _ = self._run(
            {"Tech": [make_article()], "News": [make_article(category="News", item_id="item-news", title="Une autre nouvelle")]},
            "global",
            send_email=False,
        )

        self.assertEqual([None, None], [d.audio_path for d in digests])
        self.assertTrue((jour / "journee.wav").exists())
        # Aucun fichier de catégorie n'a été écrit à côté.
        self.assertEqual([], sorted(jour.glob("tech.wav")))

    def test_the_summaries_are_still_produced_for_the_email(self):
        """Le montage ne les remplace pas : l'email continue de les montrer."""
        _, digests, _ = self._run(
            {"Tech": [make_article()], "News": []}, "global", send_email=False
        )

        self.assertTrue(digests[0].summary_text.strip())

    def test_the_single_file_is_the_only_attachment(self):
        _, _, sender = self._run(
            {"Tech": [make_article()], "News": [make_article(category="News", item_id="item-news", title="Une autre nouvelle")]}, "global"
        )

        _, _, attachments, _ = sender.messages[0]
        self.assertEqual(["journee.wav"], [chemin.name for chemin in attachments])

    def test_a_day_with_nothing_to_say_writes_no_file_at_all(self):
        """Une salutation suivie d'un silence serait pire qu'une pièce jointe absente."""
        jour, _, _ = self._run({"Tech": [], "News": []}, "global", send_email=False)

        self.assertFalse((jour / "journee.wav").exists())

    def test_the_montage_sees_every_category_once(self):
        montage = mock.Mock()
        montage.ecrire.return_value = Montage(texte="Bonjour. Voici la journée.")

        self._run(
            {"Tech": [make_article()], "News": [make_article(category="News", item_id="item-news", title="Une autre nouvelle")]},
            "global",
            montage_service=montage,
            send_email=False,
        )

        montage.ecrire.assert_called_once()
        _, digests = montage.ecrire.call_args.args
        self.assertEqual(["Tech", "News"], [digest.category for digest in digests])

    def test_a_summarized_category_is_not_logged_as_a_failure(self):
        """« sans-audio » dit qu'on attendait un fichier et qu'il manque. Ici il ne
        manque rien : il est dans celui de la journée, et le statut doit le dire."""
        jour, _, _ = self._run(
            {"Tech": [make_article()], "News": []}, "global", send_email=False
        )

        journal = json.loads((jour / "tech.log.json").read_text(encoding="utf-8"))
        self.assertEqual("monte", journal["resultat"]["statut"])
        self.assertIsNone(journal["resultat"]["audio"])
        self.assertEqual("global", journal["parametres"]["audio"])

    def test_by_category_the_status_is_unchanged(self):
        jour, _, _ = self._run(
            {"Tech": [make_article()], "News": []}, "category", send_email=False
        )

        journal = json.loads((jour / "tech.log.json").read_text(encoding="utf-8"))
        self.assertEqual("audio", journal["resultat"]["statut"])
        self.assertEqual("tech.wav", journal["resultat"]["audio"])

    def test_the_day_journal_keeps_the_text_that_was_read_aloud(self):
        montage = mock.Mock()
        montage.ecrire.return_value = Montage(texte="Bonjour Adrien. Voici la journée.")

        jour, _, _ = self._run(
            {"Tech": [make_article()], "News": []},
            "global",
            montage_service=montage,
            send_email=False,
        )

        journal = json.loads((jour / "journee.json").read_text(encoding="utf-8"))
        self.assertEqual("Bonjour Adrien. Voici la journée.", journal["montage"]["texte"])
        self.assertEqual("journee.wav", journal["montage"]["audio"])
        self.assertEqual(ORIGINE_MONTAGE, journal["montage"]["origine"])


class LimitArticlesTests(unittest.TestCase):
    def test_limit_applies_before_scoring_and_summary(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            articles = [
                make_article(item_id=f"item-{numero}", title=f"Article {numero}")
                for numero in range(1, 6)
            ]
            notes = [
                {
                    "id": article.item_id,
                    "score": 9,
                    "thematique": "tech",
                    "angle": "Pourquoi cet article compte.",
                    "notee": True,
                }
                for article in articles[:3]
            ]
            config = dataclasses.replace(make_config(tmpdir), limite_articles=3, categories_surcharge=["Tech"])
            scorer = FakeScorer(notes)
            summary = mock.Mock()
            summary.summarize.return_value = "Résumé limité"
            service = DigestService(
                config=config,
                freshrss_client=FakeFreshRSSClient({"Tech": articles}),
                cache_scoring=FakeCacheScoring(),
                summary_generator=summary,
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
                scorer=scorer,
            )

            digests = service.run(DAY, send_email=False)

            payload = scorer.score_articles.call_args.args[0]
            self.assertEqual(["item-1", "item-2", "item-3"], [article["id"] for article in payload])
            self.assertEqual(5, len(digests[0].articles))
            summary.summarize.assert_called_once()
            self.assertEqual(
                ["item-1", "item-2", "item-3", "item-4", "item-5"],
                [article.item_id for article in service._freshrss_client.marked_as_read],
            )


def article_du_flux(item_id, flux, category="Tech"):
    return dataclasses.replace(make_article(category=category, item_id=item_id), feed_title=flux)


def noter_neuf(articles, profil=None, axes=None):
    """Tout vaut 9 : chaque article noté est retenu et résumé."""
    return [
        {"id": a["id"], "score": 9, "thematique": "cyber", "angle": "", "notee": True}
        for a in articles
    ]


class FluxExclusTests(unittest.TestCase):
    """Les flux exclus du profil : ni notés ni résumés, mais marqués lus avec le reste."""

    def _run(self, articles_by_category, flux_exclus=(), **config):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = dataclasses.replace(
                make_config(tmpdir), flux_exclus=FluxExclus(flux_exclus), **config
            )
            self.scorer = FakeScorer(side_effect=noter_neuf)
            self.summary = mock.Mock()
            self.summary.summarize.return_value = "Résumé"
            self.client = FakeFreshRSSClient(articles_by_category)
            service = DigestService(
                config=config,
                freshrss_client=self.client,
                cache_scoring=FakeCacheScoring(),
                summary_generator=self.summary,
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
                scorer=self.scorer,
            )
            digests = service.run(DAY, send_email=False)
            journal = pathlib.Path(tmpdir) / DAY.isoformat() / "tech.log.json"
            self.journal = json.loads(journal.read_text(encoding="utf-8")) if journal.exists() else None
            # Ce que `--send-only` relit : les digests reconstruits des seuls journaux.
            self.relus = runlog.read_day(pathlib.Path(tmpdir) / DAY.isoformat())
            return digests

    def _notes(self):
        return [a["id"] for appel in self.scorer.score_articles.call_args_list for a in appel.args[0]]

    def _resumes(self):
        return [a.item_id for appel in self.summary.summarize.call_args_list for a in appel.args[1]]

    JOURNEE = {
        "Tech": [
            article_du_flux("podcast", "NoLimitSecu"),
            article_du_flux("article", "Le Monde Informatique"),
            article_du_flux("version", "FreshRSS releases"),
        ],
        "News": [],
    }

    def test_an_article_from_an_excluded_feed_reaches_neither_scoring_nor_summary(self):
        self._run(self.JOURNEE, ["nolimitsecu", "FreshRSS Releases"])

        self.assertEqual(["article"], self._notes())
        self.assertEqual(["article"], self._resumes())

    def test_a_category_made_only_of_excluded_feeds_calls_no_model(self):
        digests = self._run(
            {"Tech": [article_du_flux("podcast", "NoLimitSecu")], "News": []}, ["NoLimitSecu"]
        )

        self.scorer.score_articles.assert_not_called()
        self.summary.summarize.assert_not_called()
        self.assertIsNotNone(digests[0].marker_path)
        self.assertEqual(["podcast"], [a.item_id for a in digests[0].articles])

    def test_a_category_made_only_of_excluded_feeds_says_so_rather_than_empty(self):
        """« Aucun nouvel article » mentirait : le journal, lui, en compte deux."""
        attendu = "2 article(s) aujourd'hui dans la catégorie Tech, tous de flux exclus du résumé."
        digests = self._run(
            {"Tech": [article_du_flux("podcast", "NoLimitSecu"), article_du_flux("version", "FreshRSS releases")],
             "News": []},
            ["NoLimitSecu", "FreshRSS releases"],
        )

        self.assertEqual(attendu, digests[0].summary_text)
        self.assertEqual(2, self.journal["resultat"]["articles"])
        self.assertEqual(attendu, self.journal["resume"])
        # L'email du jour et celui de `--send-only` disent la même chose.
        self.assertIn(attendu, Lettre.compose(DAY, digests).text)
        relu, = self.relus
        self.assertIn(attendu, Lettre.compose(DAY, [relu]).text)
        self.assertNotIn("Aucun nouvel article", Lettre.compose(DAY, [relu]).text)

    def test_an_empty_category_still_says_there_was_no_article(self):
        digests = self._run({"Tech": [], "News": []}, ["NoLimitSecu"])

        self.assertEqual("Aucun nouvel article aujourd'hui dans la catégorie Tech.", digests[0].summary_text)

    def test_an_excluded_article_is_still_marked_read(self):
        self._run(self.JOURNEE, ["NoLimitSecu", "FreshRSS releases"])

        self.assertEqual(
            ["podcast", "article", "version"], [a.item_id for a in self.client.marked_as_read]
        )

    def test_a_category_named_like_an_excluded_feed_is_still_scored(self):
        self._run(
            {"NoLimitSecu": [article_du_flux("article", "Le Monde Informatique", "NoLimitSecu")]},
            ["NoLimitSecu"],
            categories=["NoLimitSecu"],
        )

        self.assertEqual(["article"], self._notes())

    def test_without_excluded_feeds_every_article_is_scored(self):
        self._run(self.JOURNEE)

        self.assertEqual(["podcast", "article", "version"], self._notes())
        self.assertEqual({"podcast", "article", "version"}, set(self._resumes()))

    def test_the_exclusion_applies_before_the_limit(self):
        """`--limit` borne ce qui serait traité, pas des articles écartés de toute façon."""
        self._run(self.JOURNEE, ["NoLimitSecu"], limite_articles=1)

        self.assertEqual(["article"], self._notes())

    def test_the_category_log_names_the_excluded_feeds(self):
        """Un journal qui note moins d'articles qu'il n'en reçoit doit dire pourquoi."""
        self._run(self.JOURNEE, ["NoLimitSecu"])

        self.assertEqual(["NoLimitSecu"], self.journal["parametres"]["flux_exclus"])


class SujetsInterCategoriesTests(unittest.TestCase):
    """Deux articles de même URL dans deux catégories ne forment qu'un sujet (BL-029)."""

    URL_COMMUNE = "https://example.com/fait"

    def test_un_sujet_de_meme_url_est_rattache_a_une_seule_categorie(self):
        tech = dataclasses.replace(
            make_article(item_id="item-tech", title="Le fait du jour"),
            url=self.URL_COMMUNE,
        )
        news = dataclasses.replace(
            make_article(category="News", item_id="item-news", title="Le fait du jour, ailleurs"),
            url=self.URL_COMMUNE,
        )
        notes = [
            {"id": "item-tech", "score": 9, "thematique": "cyber", "angle": "a", "notee": True},
            {"id": "item-news", "score": 9, "thematique": "cyber", "angle": "a", "notee": True},
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            client = FakeFreshRSSClient({"Tech": [tech], "News": [news]})
            service = DigestService(
                config=make_config(tmpdir),
                freshrss_client=client,
                summary_generator=mock.Mock(summarize=mock.Mock(return_value="résumé")),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
                scorer=FakeScorer(notes),
                cache_scoring=FakeCacheScoring(),
            )

            digests = service.run(DAY, send_email=False)

            jour = pathlib.Path(tmpdir) / DAY.isoformat()
            # Le sujet est rattaché à Tech, la première catégorie : News ne le reprend pas.
            self.assertEqual({"item-tech", "item-news"}, {a.item_id for a in digests[0].selected})
            self.assertEqual([], digests[1].selected)
            self.assertEqual(all_merged_message("News", 1), digests[1].summary_text)
            self.assertIsNotNone(digests[1].marker_path)
            # Les deux articles sont bien marqués lus, même celui rattaché à l'autre catégorie.
            self.assertEqual(
                {"item-tech", "item-news"}, {a.item_id for a in client.marked_as_read}
            )
            # L'email ne montre le lien du sujet qu'une fois.
            self.assertEqual(1, Lettre.compose(DAY, digests).text.count(self.URL_COMMUNE))
            # Le journal de la catégorie porte le rattachement au sujet.
            journal = json.loads((jour / "tech.log.json").read_text(encoding="utf-8"))
            self.assertEqual(
                {"Le fait du jour"}, {entree["sujet"] for entree in journal["articles"]}
            )
            # Non-disparition : la fusion ne fait perdre aucun article au digest,
            # l'article de News est retenu dans Tech, sa catégorie d'accueil.
            self.assertEqual(
                {"item-tech", "item-news"},
                {a.item_id for d in digests for a in d.articles},
            )
            self.assertEqual(
                {"item-tech", "item-news"},
                {a.item_id for d in digests for a in d.selected},
            )


class FusionRestreinteAuProfilTests(unittest.TestCase):
    """La passe de fusion ne porte que sur les catégories servies au profil (revue PR).

    Hors catégorie non suivie par le profil, hors catégorie déterministe CERT-FR et
    hors flux exclus : un article qui n'entre pas dans la passe ne peut ni y ancrer un
    sujet ni y être entraîné, il reste dans sa catégorie d'origine.
    """

    URL_COMMUNE = "https://example.com/fait"

    def _service(self, tmpdir, articles_by_category, client=None, **overrides):
        config = dataclasses.replace(make_config(tmpdir), **overrides)
        return DigestService(
            config=config,
            freshrss_client=client or FakeFreshRSSClient(articles_by_category),
            summary_generator=mock.Mock(summarize=mock.Mock(return_value="résumé")),
            audio_generator=FakeAudioGenerator(),
            email_sender=FakeEmailSender(),
            scorer=FakeScorer(
                [
                    {"id": "item-tech", "score": 9, "thematique": "cyber", "angle": "a"},
                    {"id": "item-news", "score": 9, "thematique": "cyber", "angle": "a"},
                ]
            ),
            cache_scoring=FakeCacheScoring(),
        )

    def test_un_article_de_flux_exclu_ne_participe_pas_a_la_fusion(self):
        """Même URL qu'un article d'un autre flux : il n'y entraîne personne, il reste
        dans sa catégorie (écarté du scoring ensuite, mais conservé et marqué lu)."""
        exclu = dataclasses.replace(
            make_article(item_id="item-tech", title="Le fait du jour"),
            url=self.URL_COMMUNE,
            feed_title="FeedExclu",
        )
        news = dataclasses.replace(
            make_article(category="News", item_id="item-news", title="Le fait du jour, ailleurs"),
            url=self.URL_COMMUNE,
        )
        client = FakeFreshRSSClient({"Tech": [exclu], "News": [news]})

        with tempfile.TemporaryDirectory() as tmpdir:
            service = self._service(
                tmpdir,
                None,
                client=client,
                flux_exclus=FluxExclus(["FeedExclu"]),
            )
            digests = service.run(DAY, send_email=False)

            # Aucune fusion journalisée (le fichier n'existe que s'il a quelque chose
            # à dire) : le sujet de News reste rattaché à News.
            journee_path = pathlib.Path(tmpdir) / DAY.isoformat() / "journee.json"
            fusions = (
                json.loads(journee_path.read_text(encoding="utf-8"))["fusions"]
                if journee_path.exists()
                else []
            )
            self.assertEqual([], fusions)
            self.assertEqual(["item-news"], [a.item_id for a in digests[1].selected])
            # Tech n'a que des articles de flux exclus : message dédié, article conservé.
            self.assertEqual(all_excluded_message("Tech", 1), digests[0].summary_text)
            self.assertEqual(["item-tech"], [a.item_id for a in digests[0].articles])
            self.assertEqual(
                {"item-tech", "item-news"}, {a.item_id for a in client.marked_as_read}
            )

    def test_une_categorie_non_suivie_par_le_profil_n_entre_pas_dans_la_passe(self):
        """Clé `categories` du profil : News n'est pas servie, son article de même URL
        n'est ni lu ni fusionné — il n'entre tout simplement pas dans la passe."""
        tech = dataclasses.replace(make_article(item_id="item-tech"), url=self.URL_COMMUNE)
        news = dataclasses.replace(
            make_article(category="News", item_id="item-news"), url=self.URL_COMMUNE
        )
        client = FakeFreshRSSClient({"Tech": [tech], "News": [news]})

        with tempfile.TemporaryDirectory() as tmpdir:
            service = self._service(
                tmpdir,
                None,
                client=client,
                categories_abonnees=("Tech",),
            )
            digests = service.run(DAY, send_email=False)

            # Seule Tech est servie au profil : un seul digest, pas de fusion.
            self.assertEqual(["Tech"], [d.category for d in digests])
            self.assertEqual(["item-tech"], [a.item_id for a in digests[0].selected])
            journee_path = pathlib.Path(tmpdir) / DAY.isoformat() / "journee.json"
            fusions = (
                json.loads(journee_path.read_text(encoding="utf-8"))["fusions"]
                if journee_path.exists()
                else []
            )
            self.assertEqual([], fusions)


class CategorieInterrompueTests(unittest.TestCase):
    """L'échec d'une catégorie n'empêche pas les autres d'aboutir (BL-029)."""

    def test_un_echec_de_lecture_produit_un_digest_interrompu_et_continue(self):
        class ClientQuiCasse(FakeFreshRSSClient):
            def fetch_daily_articles(self, category, day):
                if category == "News":
                    raise RuntimeError("FreshRSS injoignable")
                return super().fetch_daily_articles(category, day)

        with tempfile.TemporaryDirectory() as tmpdir:
            client = ClientQuiCasse(
                {"Tech": [make_article(item_id="item-tech")], "News": [make_article(category="News", item_id="item-news", title="Une autre nouvelle")]}
            )
            service = DigestService(
                config=make_config(tmpdir),
                freshrss_client=client,
                summary_generator=mock.Mock(summarize=mock.Mock(return_value="résumé")),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
                scorer=FakeScorer(
                    [{"id": "item-tech", "score": 9, "thematique": "cyber", "angle": "a"}]
                ),
                cache_scoring=FakeCacheScoring(),
            )

            digests = service.run(DAY, send_email=False)

            jour = pathlib.Path(tmpdir) / DAY.isoformat()
            self.assertEqual(["Tech", "News"], [d.category for d in digests])
            # La catégorie saine a abouti jusqu'à l'audio.
            self.assertIsNotNone(digests[0].audio_path)
            self.assertEqual(["item-tech"], [a.item_id for a in digests[0].selected])
            # La catégorie en échec rend un digest « interrompu », journalisé comme tel.
            self.assertEqual([], digests[1].articles)
            self.assertIn("interrompue", digests[1].summary_text)
            journal = json.loads((jour / "news.log.json").read_text(encoding="utf-8"))
            self.assertEqual("interrompu", journal["resultat"]["statut"])
            # Ses articles ne sont pas marqués lus : ils seront repris au prochain passage.
            self.assertEqual(["item-tech"], [a.item_id for a in client.marked_as_read])


class DigestPartielPasEnvoyeTests(unittest.TestCase):
    """Un digest partiel ne part jamais par email : log des catégories + alerte admin.

    Une catégorie interrompue rend la journée incomplète ; envoyer quand même les
    catégories saines ferait croire à une veille complète. Le marqueur « interrompu »
    reste dans le journal de la catégorie, mais l'email, lui, ne part pas.
    """

    class ClientQuiCasse(FakeFreshRSSClient):
        def fetch_daily_articles(self, category, day):
            if category == "News":
                raise RuntimeError("FreshRSS injoignable")
            return super().fetch_daily_articles(category, day)

    def _run(self, tmpdir, alerte=None, client=None, send_email=True):
        if client is None:
            client = self.ClientQuiCasse(
                {"Tech": [make_article(item_id="item-tech")], "News": []}
            )
        email = FakeEmailSender()
        service = DigestService(
            config=make_config(tmpdir),
            freshrss_client=client,
            summary_generator=mock.Mock(summarize=mock.Mock(return_value="résumé")),
            audio_generator=FakeAudioGenerator(),
            email_sender=email,
            scorer=FakeScorer(
                [
                    {"id": "item-tech", "score": 9, "thematique": "cyber", "angle": "a"},
                    {"id": "item-news", "score": 9, "thematique": "cyber", "angle": "a"},
                ]
            ),
            cache_scoring=FakeCacheScoring(),
            alerte=alerte,
        )
        with mock.patch("rssresume.digest.console.error") as erreur:
            digests = service.run(DAY, send_email=send_email)
        return digests, email, erreur, client

    def test_un_digest_partiel_n_appelle_pas_l_envoi_d_email(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            alerte = mock.Mock()

            digests, email, erreur, client = self._run(tmpdir, alerte=alerte)

            # Aucun envoi : le digest est partiel.
            self.assertEqual([], email.messages)
            # Le log dit quelles catégories ont échoué.
            lignes = " ".join(str(call.args[0]) for call in erreur.call_args_list)
            self.assertIn("non envoyé", lignes)
            self.assertIn("News", lignes)
            # L'avertissement à l'exploitant est émis, avec les mêmes catégories.
            alerte.notifier_digest_partiel.assert_called_once_with(DAY, ["News"])
            # Le marqueur « interrompu » reste dans le journal de la catégorie.
            journal = json.loads(
                (pathlib.Path(tmpdir) / DAY.isoformat() / "news.log.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual("interrompu", journal["resultat"]["statut"])

    def test_sans_alerte_configuree_le_log_suffit(self):
        """Sans adresse d'exploitant, pas de collaborateur : la journée ne plante pas."""
        with tempfile.TemporaryDirectory() as tmpdir:
            digests, email, erreur, client = self._run(tmpdir, alerte=None)

            self.assertEqual([], email.messages)
            lignes = " ".join(str(call.args[0]) for call in erreur.call_args_list)
            self.assertIn("News", lignes)

    def test_une_journee_complete_envoie_l_email(self):
        """Le garde-fou symétrique : sans catégorie interrompue, l'email part."""
        with tempfile.TemporaryDirectory() as tmpdir:
            client = FakeFreshRSSClient(
                {
                    "Tech": [make_article(item_id="item-tech")],
                    "News": [make_article(category="News", item_id="item-news")],
                }
            )
            alerte = mock.Mock()

            digests, email, erreur, client = self._run(tmpdir, alerte=alerte, client=client)

            self.assertEqual(1, len(email.messages))
            alerte.notifier_digest_partiel.assert_not_called()


class CertfrHorsFusionTests(unittest.TestCase):
    """La catégorie déterministe CERT-FR est gérée à part : hors de la passe de fusion.

    Elle ouvre le digest et l'email (première dans l'ordre), mais un avis CERT-FR et un
    article de veille de même URL ne fusionnent pas : chacun reste dans sa catégorie,
    aucun des deux ne disparaît derrière l'autre.
    """

    CATEGORIE = "1 - Alertes et avis CERT-FR ANSSI"
    URL_COMMUNE = "https://example.com/faille"

    def _avis(self, titre, contenu="", item_id="avis-1", url=None):
        return dataclasses.replace(
            make_article(category=self.CATEGORIE, title=titre, item_id=item_id),
            content_text=contenu,
            url=url or f"https://www.cert.ssi.gouv.fr/avis/{item_id}/",
            feed_title="CERT-FR - Avis de securite",
        )

    def _service(self, tmpdir, articles_by_category):
        base = make_config(tmpdir)
        config = AppConfig(
            **{
                **base.__dict__,
                "categories": ["Tech", "News", self.CATEGORIE],
                "certfr_categories": [self.CATEGORIE],
            }
        )
        return DigestService(
            config=config,
            freshrss_client=FakeFreshRSSClient(articles_by_category),
            cache_scoring=FakeCacheScoring(),
            summary_generator=mock.Mock(summarize=mock.Mock(return_value="résumé")),
            audio_generator=FakeAudioGenerator(),
            email_sender=FakeEmailSender(),
            certfr_service=certfr.CertfrService(
                certfr.Stack([certfr.Composant("Keycloak", ["RH-SSO"])])
            ),
        )

    def test_la_categorie_deterministe_ouvre_le_digest_sans_fusionner(self):
        """Même URL qu'un article Tech : l'avis reste en CERT-FR, l'article en Tech."""
        avis = self._avis(
            "Multiples vulnérabilités dans Keycloak (25 août 2026)",
            url=self.URL_COMMUNE,
        )
        tech = dataclasses.replace(make_article(item_id="item-tech"), url=self.URL_COMMUNE)

        with tempfile.TemporaryDirectory() as tmpdir:
            service = self._service(
                tmpdir, {"Tech": [tech], "News": [], self.CATEGORIE: [avis]}
            )

            digests = service.run(DAY, send_email=False)

            # Toujours première dans le digest, mais hors de la passe de fusion.
            self.assertEqual(
                [self.CATEGORIE, "Tech", "News"], [d.category for d in digests]
            )
            self.assertEqual([avis.item_id], [a.item_id for a in digests[0].selected])
            self.assertEqual(["item-tech"], [a.item_id for a in digests[1].selected])
            # Aucune fusion inter-catégories n'est journalisée (le fichier n'existe
            # que s'il a quelque chose à dire, d'où le repli sur une liste vide).
            journee_path = pathlib.Path(tmpdir) / DAY.isoformat() / "journee.json"
            fusions = (
                json.loads(journee_path.read_text(encoding="utf-8"))["fusions"]
                if journee_path.exists()
                else []
            )
            self.assertEqual([], fusions)

    def test_deux_avis_certfr_de_meme_url_ne_fusionnent_pas(self):
        """Gérée à part, la catégorie déterministe n'est pas fusionnée, même en interne."""
        avis_1 = self._avis(
            "Multiples vulnérabilités dans Keycloak (25 août 2026)",
            item_id="avis-1",
            url=self.URL_COMMUNE,
        )
        avis_2 = self._avis(
            "Autres vulnérabilités dans Keycloak (26 août 2026)",
            item_id="avis-2",
            url=self.URL_COMMUNE,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            service = self._service(
                tmpdir, {"Tech": [], "News": [], self.CATEGORIE: [avis_1, avis_2]}
            )

            digests = service.run(DAY, send_email=False)

            self.assertEqual(
                {"avis-1", "avis-2"}, {a.item_id for a in digests[0].articles}
            )


class FusionsDansLaJourneeTests(unittest.TestCase):
    """Les fusions inter-catégories sont tracées dans le `journee.json` de la journée.

    Un article retiré d'une catégorie parce que son sujet est raconté dans une autre
    y figure, avec la catégorie de rattachement et l'URL canonique du sujet.
    """

    URL_COMMUNE = "https://example.com/fait"

    def test_le_json_de_la_journee_indique_la_categorie_de_rattachement(self):
        tech = dataclasses.replace(
            make_article(item_id="item-tech", title="Le fait du jour"),
            url=self.URL_COMMUNE,
        )
        news = dataclasses.replace(
            make_article(category="News", item_id="item-news", title="Le fait du jour, ailleurs"),
            url=self.URL_COMMUNE,
        )
        notes = [
            {"id": "item-tech", "score": 9, "thematique": "cyber", "angle": "a", "notee": True},
            {"id": "item-news", "score": 9, "thematique": "cyber", "angle": "a", "notee": True},
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            service = DigestService(
                config=make_config(tmpdir),
                freshrss_client=FakeFreshRSSClient({"Tech": [tech], "News": [news]}),
                summary_generator=mock.Mock(summarize=mock.Mock(return_value="résumé")),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
                scorer=FakeScorer(notes),
                cache_scoring=FakeCacheScoring(),
            )

            service.run(DAY, send_email=False)

            jour = pathlib.Path(tmpdir) / DAY.isoformat()
            journee = json.loads((jour / "journee.json").read_text(encoding="utf-8"))

            fusions = journee["fusions"]
            self.assertEqual(1, len(fusions))
            fusion = fusions[0]
            self.assertEqual("item-news", fusion["item_id"])
            self.assertEqual("News", fusion["categorie"])
            self.assertEqual("Tech", fusion["fusionne_dans_categorie"])
            self.assertEqual("Le fait du jour", fusion["sujet"])
            self.assertEqual(self.URL_COMMUNE, fusion["sujet_url"])


class CacheScoringObligatoireTests(unittest.TestCase):
    """BL-102 : le cache de scoring est toujours présent, il n'y a plus de cas `None`.

    La base des profils (`RSSRESUME_PROFILES_DB`) est obligatoire pour la tournée :
    `DigestService` exige un cache au constructeur, sans valeur par défaut.
    """

    def test_sans_cache_le_service_ne_se_construit_pas(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(TypeError):
                DigestService(
                    config=make_config(tmpdir),
                    freshrss_client=FakeFreshRSSClient({"Tech": []}),
                    summary_generator=SummaryGenerator(None),
                    audio_generator=FakeAudioGenerator(),
                    email_sender=FakeEmailSender(),
                )


if __name__ == "__main__":
    unittest.main()
