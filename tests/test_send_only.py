"""Le renvoi de l'email d'une journée déjà produite, depuis ses journaux.

Ce que ces tests protègent tient en une phrase : une journée coûte cher, et l'envoi seul
peut échouer longtemps après qu'elle est payée.
"""

import dataclasses
import datetime as dt
import json
import os
import pathlib
import re
import tempfile
import unittest
from unittest import mock

from rssresume import cli, ephemeride, runlog
from rssresume.config import AppConfig
from rssresume.digest import DigestService
from rssresume.profil import ENV_PROFIL_FILE
from tests.support import FakeAudioGenerator, FakeEmailSender, FakeFreshRSSClient, make_config

JOUR = dt.date(2026, 8, 29)


class FakeSender:
    def __init__(self, configured=True):
        self._configured = configured
        self.envois = []

    def is_configured(self):
        return self._configured

    def send(self, subject, body, attachments, html=None, desabonnement=None):
        self.envois.append(
            {
                "subject": subject,
                "body": body,
                "attachments": list(attachments),
                "html": html,
                "desabonnement": desabonnement,
            }
        )


def ecrire_journee(racine, avec_audio=True, resume="Le résumé de Tech."):
    """Une journée sur le disque, telle que `runlog` l'écrit."""
    day_dir = pathlib.Path(racine) / JOUR.isoformat()
    day_dir.mkdir(parents=True)
    if avec_audio:
        (day_dir / "1-tech.mp3").write_bytes(b"son")
    journal = {
        "categorie": "1 - Tech",
        "date": JOUR.isoformat(),
        "resume": resume,
        "resultat": {"statut": "audio", "audio": "1-tech.mp3" if avec_audio else None},
        "articles": [
            {
                "item_id": "b",
                "titre": "Second",
                "flux": "Flux B",
                "url": "https://exemple.test/b",
                "publie_le": "2026-08-29T09:00:00+02:00",
                "retenu": True,
                "rang_digest": 2,
            },
            {
                "item_id": "a",
                "titre": "Premier",
                "flux": "Flux A",
                "url": "https://exemple.test/a",
                "publie_le": None,
                "retenu": True,
                "rang_digest": 1,
            },
            {"item_id": "c", "titre": "Écarté", "url": "https://exemple.test/c", "retenu": False},
        ],
    }
    (day_dir / "1-tech.log.json").write_text(
        json.dumps(journal, ensure_ascii=False), encoding="utf-8"
    )
    return day_dir


class ReadDayTests(unittest.TestCase):
    def test_a_day_is_rebuilt_from_its_logs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            day_dir = ecrire_journee(tmpdir)

            digest, = runlog.read_day(day_dir)

            self.assertEqual("1 - Tech", digest.category)
            self.assertEqual("Le résumé de Tech.", digest.summary_text)
            self.assertEqual(day_dir / "1-tech.mp3", digest.audio_path)

    def test_only_the_selected_articles_come_back_in_digest_order(self):
        """L'ordre du digest, pas celui du journal : le journal classe par score."""
        with tempfile.TemporaryDirectory() as tmpdir:
            digest, = runlog.read_day(ecrire_journee(tmpdir))

            self.assertEqual(["Premier", "Second"], [link.title for link in digest.links])
            self.assertEqual(["Flux A", "Flux B"], [link.source for link in digest.links])

    def test_an_audio_deleted_since_does_not_break_the_replay(self):
        """Le journal nomme un fichier ; rien ne garantit qu'il soit encore là."""
        with tempfile.TemporaryDirectory() as tmpdir:
            day_dir = ecrire_journee(tmpdir)
            (day_dir / "1-tech.mp3").unlink()

            digest, = runlog.read_day(day_dir)

            self.assertIsNone(digest.audio_path)

    def test_a_missing_day_is_empty_rather_than_an_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertEqual([], runlog.read_day(pathlib.Path(tmpdir) / "2026-01-01"))

    def test_a_log_written_before_the_summary_was_kept_is_still_readable(self):
        """Les journées d'avant ce champ se relisent, sans le texte du résumé."""
        with tempfile.TemporaryDirectory() as tmpdir:
            day_dir = ecrire_journee(tmpdir)
            chemin = day_dir / "1-tech.log.json"
            ancien = json.loads(chemin.read_text(encoding="utf-8"))
            del ancien["resume"]
            chemin.write_text(json.dumps(ancien, ensure_ascii=False), encoding="utf-8")

            digest, = runlog.read_day(day_dir)

            self.assertEqual("", digest.summary_text)
            self.assertEqual(2, len(digest.links))


class SendOnlyTests(unittest.TestCase):
    def test_the_email_carries_the_summary_the_links_and_the_audio(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            day_dir = ecrire_journee(tmpdir)
            config = AppConfig(**{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)})
            sender = FakeSender()

            with mock.patch.object(cli.mail, "sender", return_value=sender):
                code = cli.send_only(config, JOUR)

            self.assertEqual(0, code)
            envoi, = sender.envois
            # L'objet porte la date en toutes lettres depuis que la lettre a un titre :
            # c'est ce qu'on lit dans une liste de messages, pas un horodatage ISO.
            self.assertIn("29 août 2026", envoi["subject"])
            self.assertIn("Le résumé de Tech.", envoi["body"])
            self.assertIn("https://exemple.test/a", envoi["body"])
            # L'article écarté n'a pas de score dans ce journal : hors de la fourchette
            # de veille, il n'entre dans aucune des deux listes.
            self.assertNotIn("https://exemple.test/c", envoi["body"])
            self.assertEqual([day_dir / "1-tech.mp3"], envoi["attachments"])
            self.assertIn("<html", envoi["html"])

    def test_a_hostile_url_read_from_the_logs_is_not_a_link(self):
        """Le journal garde l'URL telle que le flux l'a donnée : le renvoi filtre comme le jour."""
        with tempfile.TemporaryDirectory() as tmpdir:
            day_dir = ecrire_journee(tmpdir, resume="Le résumé parle du Premier article.")
            chemin = day_dir / "1-tech.log.json"
            journal = json.loads(chemin.read_text(encoding="utf-8"))
            journal["articles"][1]["url"] = "javascript:alert(1)"
            chemin.write_text(json.dumps(journal, ensure_ascii=False), encoding="utf-8")
            config = AppConfig(**{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)})
            sender = FakeSender()

            with mock.patch.object(cli.mail, "sender", return_value=sender):
                code = cli.send_only(config, JOUR)

            self.assertEqual(0, code)
            envoi, = sender.envois
            for rendu in (envoi["body"], envoi["html"]):
                self.assertNotIn("javascript:", rendu)
                self.assertIn("Premier", rendu)
                # Le voisin sain garde son lien.
                self.assertIn("https://exemple.test/b", rendu)

    def test_a_day_without_logs_sends_nothing_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = AppConfig(**{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)})
            sender = FakeSender()

            with mock.patch.object(cli.mail, "sender", return_value=sender):
                code = cli.send_only(config, JOUR)

            self.assertEqual(1, code)
            self.assertEqual([], sender.envois)

    def test_an_incomplete_configuration_sends_nothing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ecrire_journee(tmpdir)
            config = AppConfig(**{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)})
            sender = FakeSender(configured=False)

            with mock.patch.object(cli.mail, "sender", return_value=sender):
                code = cli.send_only(config, JOUR)

            self.assertEqual(1, code)
            self.assertEqual([], sender.envois)

    def test_a_partial_day_is_not_resent(self):
        """Une catégorie « interrompue » dans les journaux : le renvoi est refusé.

        Renvoyer un digest partiel enverrait une veille incomplète sans le dire ;
        le log nomme la catégorie, et aucun email ne part.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            day_dir = ecrire_journee(tmpdir)
            journal = {
                "categorie": "2 - News",
                "date": JOUR.isoformat(),
                "resume": "",
                "resultat": {"statut": "interrompu"},
                "articles": [],
            }
            (day_dir / "2-news.log.json").write_text(
                json.dumps(journal, ensure_ascii=False), encoding="utf-8"
            )
            config = AppConfig(**{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)})
            sender = FakeSender()

            with mock.patch.object(cli.mail, "sender", return_value=sender), \
                    mock.patch("rssresume.cli.console.error") as erreur:
                code = cli.send_only(config, JOUR)

            self.assertEqual(1, code)
            self.assertEqual([], sender.envois)
            lignes = " ".join(str(call.args[0]) for call in erreur.call_args_list)
            self.assertIn("partiel", lignes)
            self.assertIn("2 - News", lignes)


def ecrire_journee_certfr(racine):
    """Le journal d'une catégorie déterministe, tel que `runlog` l'écrit : sans audio,
    sans score, avec sa phrase et ses avis appariés."""
    day_dir = pathlib.Path(racine) / JOUR.isoformat()
    day_dir.mkdir(parents=True)
    journal = {
        "categorie": "1 - Alertes et avis CERT-FR ANSSI",
        "date": JOUR.isoformat(),
        "parametres": {"traitement": "certfr", "composants": 4, "empreinte_stack": "abc123def456"},
        "resume": "3 avis CERT-FR aujourd'hui, 1 touche la stack : Keycloak, "
        "exécution de code arbitraire à distance.",
        "resultat": {"statut": "deterministe", "articles": 3, "retenus": 1, "audio": None},
        "couts": {"devise": "USD", "total": 0.0, "appels": []},
        "articles": [
            {
                "item_id": "avis-1",
                "titre": "Multiples vulnérabilités dans Keycloak (29 août 2026)",
                "flux": "CERT-FR - Avis de securite",
                "url": "https://www.cert.ssi.gouv.fr/avis/avis-1/",
                "publie_le": "2026-08-29T06:00:00+02:00",
                "score": None,
                "retenu": True,
                "rang_digest": 1,
            },
            {
                "item_id": "avis-2",
                "titre": "Multiples vulnérabilités dans Google Chrome (29 août 2026)",
                "flux": "CERT-FR - Avis de securite",
                "url": "https://www.cert.ssi.gouv.fr/avis/avis-2/",
                "score": None,
                "retenu": False,
                "rang_digest": None,
            },
        ],
    }
    (day_dir / "1-alertes-et-avis-cert-fr-anssi.log.json").write_text(
        json.dumps(journal, ensure_ascii=False), encoding="utf-8"
    )
    return day_dir


class SendOnlyCertfrTests(unittest.TestCase):
    """Un journal déterministe se relit comme les autres, sans traitement particulier.

    C'est la contrainte qui a dicté la forme du journal : même nom de fichier, un
    `resume`, et `retenu` + `rang_digest` sur les avis appariés. Sans eux, le renvoi
    d'une journée CERT-FR arriverait avec une section vide de tout lien.
    """

    def test_the_deterministic_journal_replays_the_same_email(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ecrire_journee_certfr(tmpdir)
            config = AppConfig(
                **{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)}
            )
            sender = FakeSender()

            with mock.patch.object(cli.mail, "sender", return_value=sender):
                code = cli.send_only(config, JOUR)

            self.assertEqual(0, code)
            envoi, = sender.envois
            self.assertIn("1 touche la stack : Keycloak", envoi["body"])
            self.assertIn("https://www.cert.ssi.gouv.fr/avis/avis-1/", envoi["body"])
            # L'avis qui ne touche rien n'entre dans aucune des deux listes : son score
            # est nul, donc hors de la fourchette de veille.
            self.assertNotIn("https://www.cert.ssi.gouv.fr/avis/avis-2/", envoi["body"])
            # Aucun audio : ni pièce jointe, ni temps d'écoute annoncé.
            self.assertEqual([], envoi["attachments"])
            self.assertNotIn("d'écoute", envoi["subject"])


class MontageRelurTests(unittest.TestCase):
    """Renvoyer une journée produite en mode `global` : un seul audio, relu du journal.

    Le mode dans lequel la journée a été produite est écrit dans `journee.json` ; il ne
    se redemande pas à la configuration du jour, qui a pu changer depuis."""

    def _journee(self, racine, audio="journee.mp3", ecrire_le_fichier=True, par_categorie=False):
        # `par_categorie` laisse traîner le mp3 d'une exécution antérieure dans le même
        # répertoire : c'est ce qui arrive quand on rejoue une journée dans l'autre mode.
        ecrire_journee(racine, avec_audio=par_categorie)
        day_dir = pathlib.Path(racine) / JOUR.isoformat()
        if audio and ecrire_le_fichier:
            (day_dir / audio).write_bytes(b"son")
        (day_dir / "journee.json").write_text(
            json.dumps(
                {
                    "date": JOUR.isoformat(),
                    "montage": {
                        "texte": "Bonjour Adrien. Voici la journée.",
                        "audio": audio,
                        "origine": "montage",
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return day_dir

    def test_the_day_audio_is_the_only_attachment(self):
        """Même quand le mp3 d'une exécution par catégorie traîne encore à côté : rejouer
        la journée dans l'autre mode laisse les deux fichiers, et un seul doit partir."""
        with tempfile.TemporaryDirectory() as tmpdir:
            config = AppConfig(**{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)})
            self._journee(tmpdir, par_categorie=True)
            sender = FakeSender()

            with mock.patch.object(cli.mail, "sender", return_value=sender):
                code = cli.send_only(config, JOUR)

            self.assertEqual(0, code)
            envoi, = sender.envois
            self.assertEqual(["journee.mp3"], [c.name for c in envoi["attachments"]])
            self.assertIn("Pièce jointe : journee.mp3", envoi["body"])
            # Le résumé de la catégorie est toujours là : le montage ne l'a pas remplacé.
            self.assertIn("Le résumé de Tech.", envoi["body"])

    def test_an_audio_deleted_since_sends_the_letter_without_it(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = AppConfig(**{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)})
            self._journee(tmpdir, ecrire_le_fichier=False)
            sender = FakeSender()

            with mock.patch.object(cli.mail, "sender", return_value=sender):
                cli.send_only(config, JOUR)

            self.assertEqual([], sender.envois[0]["attachments"])

    def test_a_day_produced_by_category_has_no_montage_to_reread(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ecrire_journee(tmpdir)

            self.assertIsNone(runlog.read_montage(pathlib.Path(tmpdir) / JOUR.isoformat()))


class MemeLettreTests(unittest.TestCase):
    """Le renvoi rend la lettre du passage du jour : même pied, même lien de désabonnement.

    Les deux chemins composent chacun la lettre ; c'est ce test qui garantit qu'ils ne
    divergent pas, en comparant tout sauf l'heure de composition, seule à changer
    légitimement d'un envoi à l'autre."""

    PROFIL_ID = "0b6f7e0a-3c55-4a8e-9a43-1f2d0c9e8b71"

    @staticmethod
    def _sans_heure(texte):
        return re.sub(r"Composée le [^<\n]*", "", texte)

    def test_send_only_renders_the_letter_of_the_daily_run(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            day_dir = ecrire_journee(tmpdir)
            config = dataclasses.replace(
                make_config(tmpdir),
                output_dir=pathlib.Path(tmpdir),
                site_url="https://veille.example.com",
                cle_signature="k" * 48,
                username="bea",
                profil_id=self.PROFIL_ID,
            )
            renvoi = FakeSender()
            with mock.patch.object(cli.mail, "sender", return_value=renvoi):
                self.assertEqual(0, cli.send_only(config, JOUR))

            # Le passage du jour, sur la même journée et la même éphéméride : celle que le
            # renvoi recalcule, faute de `journee.json`.
            du_jour = FakeEmailSender()
            service = DigestService(config, FakeFreshRSSClient({}), mock.Mock(), FakeAudioGenerator(), du_jour)
            envoi = dt.datetime.now(config.timezone).date()
            service._send_email(
                JOUR, runlog.read_day(day_dir), ephemeride.pour_envoi(None, envoi)
            )

            rejoue, = renvoi.envois
            (sujet, corps, pieces, html), = du_jour.messages
            self.assertTrue(rejoue["desabonnement"].startswith("https://veille.example.com/desabonnement/"))
            self.assertEqual(rejoue["desabonnement"], du_jour.desabonnements[0])
            self.assertEqual(sujet, rejoue["subject"])
            self.assertEqual(pieces, rejoue["attachments"])
            self.assertEqual(self._sans_heure(corps), self._sans_heure(rejoue["body"]))
            self.assertEqual(self._sans_heure(html), self._sans_heure(rejoue["html"]))
            self.assertIn(f"Se désabonner : {rejoue['desabonnement']}", rejoue["body"])
            # Les liens de vote aussi : signés pour la même journée, ils sont identiques -
            # les égalités ci-dessus le prouvent, encore faut-il qu'ils y soient.
            for rendu in (corps, html, rejoue["body"], rejoue["html"]):
                self.assertIn(f"https://veille.example.com/retour/v1.{self.PROFIL_ID}.{JOUR.isoformat()}.", rendu)
                self.assertIn("?avis=utile", rendu)
                self.assertIn("?avis=pas_utile", rendu)


class SendOnlyArgumentsTests(unittest.TestCase):
    """Le renvoi court-circuite l'assemblage : aucun fournisseur n'est construit."""

    def test_send_only_never_builds_the_service(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = AppConfig(**{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)})
            # Le seul profil est celui du document, et sa sortie est à son nom : la
            # journée est écrite là où le renvoi la cherche.
            document = pathlib.Path(tmpdir) / "adrien.json"
            identifiant = "0b6f7e0a-3c55-4a8e-9a43-1f2d0c9e8b71"
            document.write_text(
                f'{{"id": "{identifiant}", "profil": "P", "email": "a@example.com"}}',
                encoding="utf-8",
            )
            ecrire_journee(pathlib.Path(tmpdir) / identifiant)
            with mock.patch.dict(os.environ, {ENV_PROFIL_FILE: str(document)}, clear=True), \
                    mock.patch.object(cli.AppConfig, "from_env", return_value=config):
                with mock.patch.object(cli, "build_service") as build:
                    with mock.patch.object(cli.mail, "sender", return_value=FakeSender()):
                        code = cli.main(["--send-only", "--date", JOUR.isoformat()])

            self.assertEqual(0, code)
            build.assert_not_called()

    def test_send_only_refuses_the_flags_that_contradict_it(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config = AppConfig(**{**make_config(tmpdir).__dict__, "output_dir": pathlib.Path(tmpdir)})
            with mock.patch.object(cli.AppConfig, "from_env", return_value=config):
                with mock.patch.object(cli, "send_only") as renvoi:
                    code = cli.main(["--send-only", "--no-email", "--date", JOUR.isoformat()])

            self.assertEqual(2, code)
            renvoi.assert_not_called()


if __name__ == "__main__":
    unittest.main()
