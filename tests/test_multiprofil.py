"""Plusieurs profils sur un même FreshRSS : qui est servi, où, sous quels tags, et quand
la journée est marquée lue.

Ce que ces tests protègent :

- la provenance des profils (`Annuaire`) : un nom de fichier qui ne peut pas nommer un
  répertoire ni un préfixe de tags est refusé, et deux sources posées ensemble aussi ;
- l'isolement : un profil en échec ne coûte pas la journée des suivants ;
- le piège du marquage lu : l'état « lu » est unique dans FreshRSS, et le premier profil
  qui marquerait viderait la journée de tous ceux qui le suivent.
"""

import dataclasses
import datetime as dt
import json
import os
import pathlib
import tempfile
import unittest
import uuid
from unittest import mock

from rssresume.axes import Axes, AxesParDefaut
from rssresume.categories import Catalogue, CategorieCatalogue
from rssresume.digest import DigestService
from rssresume.external.freshrss import LABEL_STREAM_PREFIX, Etiquettes, FreshRSSClient
from rssresume.models import Article
from rssresume.profil import (
    CLE_ID,
    ENV_PROFIL,
    ENV_PROFIL_FILE,
    ENV_PROFILES_DIR,
    Annuaire,
    AnnuaireDossier,
    AnnuaireFichier,
    AnnuaireVide,
    FluxExclus,
    Lecteur,
    Profil,
    Securite,
    charger_profil,
    id_valide,
    lister_profils,
    nouvel_id,
    profil_depuis_dict,
    username_valide,
    valider_username,
)
from rssresume.summaries import SummaryGenerator
from rssresume.tournee import Tournee
from tests.support import (
    FakeAudioGenerator,
    FakeEmailSender,
    FakeFreshRSSClient,
    FakeScorer,
    empreinte,
    make_config,
)

JOUR = dt.date(2026, 8, 23)
ID_BEA = "5f0c2d8e-7a1b-4c3d-9e8f-0a1b2c3d4e5f"
AXES_DEV = [
    {"slug": "qualite", "libelle": "Qualité", "description": "tests et fiabilité"},
    {"slug": "livraison", "libelle": "Livraison", "description": "outillage et déploiement"},
    {"slug": "experience", "libelle": "Expérience", "description": "usage et conception"},
]
AXES_JURISTE = [
    {"slug": "juridique", "libelle": "Juridique", "description": "jurisprudence et contrats"},
    {"slug": "fiscal", "libelle": "Fiscal", "description": "impôts et déclarations"},
    {"slug": "social", "libelle": "Social", "description": "droit du travail"},
]


def ecrire(dossier, nom, document):
    chemin = pathlib.Path(dossier) / nom
    contenu = document if isinstance(document, str) else json.dumps(document, ensure_ascii=False)
    chemin.write_text(contenu, encoding="utf-8")
    return chemin


def article(item_id, tags=()):
    # URL unique par article : deux articles de même URL sont un même sujet (BL-029).
    return Article(
        item_id=item_id,
        category="Tech",
        title=f"Titre {item_id}",
        url=f"https://example.com/{item_id}",
        published_at=dt.datetime(2026, 8, 23, 8, 0, tzinfo=dt.timezone.utc),
        feed_title="Feed",
        content_text="Contenu.",
        tags=tags,
    )


class UsernameTests(unittest.TestCase):
    def test_valid_names(self):
        for nom in ("adrien", "a1", "bea_martin", "x-2", "0abc"):
            self.assertTrue(username_valide(nom), nom)
            self.assertEqual(nom, valider_username(nom))

    def test_invalid_names(self):
        """Un nom devient un répertoire et un préfixe de label : ni majuscule, ni espace,
        ni point, ni séparateur en tête, et pas plus de 32 caractères."""
        for nom in ("a", "Adrien", "jean paul", "-adrien", "_x", "a.b", "a" * 33, "", None, 12):
            self.assertFalse(username_valide(nom), nom)
            with self.assertRaises(ValueError):
                valider_username(nom)


class ProfilDepuisDictTests(unittest.TestCase):
    """La validation publique, celle que le site appellera avant d'écrire un fichier."""

    def test_a_complete_document_is_read(self):
        profil = profil_depuis_dict(
            {"profil": " Veille ", "stack": ["Traefik"], "email": "a@example.com", "prenom": "Bea"}
        )

        self.assertIsInstance(profil, Profil)
        self.assertEqual("Veille", profil.texte)
        self.assertEqual(("a@example.com",), profil.emails)
        self.assertEqual("Bea", profil.prenom)
        self.assertEqual(1, len(profil.stack))

    def test_every_fault_is_a_value_error_with_the_origin(self):
        for document in (
            [],
            {"profil": ""},
            {"profil": "x", "email": "pas-une-adresse"},
            {"profil": "x", "prenom": 3},
            {"profil": "x", "stack": [{"alias": ["sans nom"]}]},
        ):
            with self.assertRaises(ValueError) as leve:
                profil_depuis_dict(document, origine="bea")
            self.assertIn("bea", str(leve.exception))


class IdentifiantTests(unittest.TestCase):
    """La clé `id` : un UUID canonique, qui nomme la sortie et que l'API partagera."""

    def test_a_new_id_is_a_canonical_uuid4(self):
        identifiant = nouvel_id()

        self.assertTrue(id_valide(identifiant))
        self.assertEqual(4, uuid.UUID(identifiant).version)
        self.assertNotEqual(identifiant, nouvel_id())

    def test_only_the_canonical_lowercase_form_is_valid(self):
        for valeur in (ID_BEA.upper(), "{" + ID_BEA + "}", ID_BEA.replace("-", ""), "x", 3, None):
            self.assertFalse(id_valide(valeur), valeur)

    def test_the_document_id_is_read_and_checked(self):
        self.assertEqual(ID_BEA, profil_depuis_dict({CLE_ID: ID_BEA, "profil": "B"}).id)
        self.assertEqual("", profil_depuis_dict({"profil": "B"}).id)
        with self.assertRaises(ValueError):
            profil_depuis_dict({CLE_ID: "pas-un-uuid", "profil": "B"})
        with self.assertRaises(ValueError):
            profil_depuis_dict({CLE_ID: ID_BEA.upper(), "profil": "B"})

    def test_a_missing_id_is_generated_and_written_back_keeping_the_other_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fichier = ecrire(tmpdir, "bea.json", {"profil": "Veille", "email": "b@example.com", "_note": "é"})

            premier = charger_profil(pathlib.Path(tmpdir), "bea")
            second = charger_profil(pathlib.Path(tmpdir), "bea")

            self.assertTrue(id_valide(premier.id))
            self.assertEqual(premier.id, second.id)
            texte = fichier.read_text(encoding="utf-8")
            relu = json.loads(texte)
            self.assertEqual(premier.id, relu[CLE_ID])
            self.assertEqual({CLE_ID, "profil", "email", "_note"}, set(relu))
            # Indenté, et lisible tel quel par qui édite le fichier à la main.
            self.assertIn('\n  "profil": "Veille"', texte)
            self.assertIn("é", texte)

    def test_a_plain_text_document_cannot_carry_an_id(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ecrire(tmpdir, "bea.json", "Un profil en texte brut")

            with self.assertRaises(ValueError) as leve:
                charger_profil(pathlib.Path(tmpdir), "bea")
            self.assertIn("JSON", str(leve.exception))

    def test_duplicate_ids_are_refused_on_both_sides(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ecrire(tmpdir, "adrien.json", {CLE_ID: ID_BEA, "profil": "A"})
            ecrire(tmpdir, "bea.json", {CLE_ID: ID_BEA, "profil": "B"})
            ecrire(tmpdir, "carl.json", {"profil": "C"})
            annuaire = AnnuaireDossier(pathlib.Path(tmpdir))

            for nom in ("adrien", "bea"):
                with self.assertRaises(ValueError):
                    annuaire.lecteur(nom)
            self.assertTrue(id_valide(annuaire.lecteur("carl").id))


class AnnuaireDossierTests(unittest.TestCase):
    def test_the_profiles_are_listed_sorted_and_other_files_ignored(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ecrire(tmpdir, "bea.json", {"profil": "B"})
            ecrire(tmpdir, "adrien.json", {"profil": "A"})
            ecrire(tmpdir, "README.md", "pas un profil")

            self.assertEqual(["adrien", "bea"], lister_profils(pathlib.Path(tmpdir)))
            self.assertEqual("B", charger_profil(pathlib.Path(tmpdir), "bea").texte)

    def test_a_json_file_with_an_invalid_name_is_reported_and_skipped(self):
        """Sauté : il ne coûte pas la journée des autres. Signalé une fois : sans un mot,
        il ferait disparaître une personne de la tournée."""
        with tempfile.TemporaryDirectory() as tmpdir:
            ecrire(tmpdir, "adrien.json", {"profil": "A"})
            ecrire(tmpdir, "Jean Paul.json", {"profil": "J"})
            annuaire = AnnuaireDossier(pathlib.Path(tmpdir))

            with mock.patch("rssresume.profil.console.error") as erreur:
                self.assertEqual(["adrien"], annuaire.usernames())
                self.assertEqual(["adrien"], annuaire.usernames())

            erreur.assert_called_once()
            message = erreur.call_args.args[0]
            self.assertIn("Jean Paul.json", message)
            self.assertIn("minuscules", message)

    def test_a_missing_directory_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(ValueError):
                lister_profils(pathlib.Path(tmpdir) / "absent")

    def test_an_empty_directory_serves_nobody(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertEqual([], lister_profils(pathlib.Path(tmpdir)))

    def test_a_faulty_document_fails_only_its_own_reading(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ecrire(tmpdir, "adrien.json", {"profil": "A"})
            ecrire(tmpdir, "bea.json", '{"profil": ')
            annuaire = AnnuaireDossier(pathlib.Path(tmpdir))

            self.assertEqual(["adrien", "bea"], annuaire.usernames())
            self.assertEqual("A", annuaire.lecteur("adrien").profil.texte)
            with self.assertRaises(ValueError):
                annuaire.lecteur("bea")

    def test_targeting_an_unknown_profile_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ecrire(tmpdir, "adrien.json", {"profil": "A"})
            annuaire = AnnuaireDossier(pathlib.Path(tmpdir))

            self.assertEqual(["adrien"], annuaire.cibles("adrien"))
            self.assertEqual(["adrien"], annuaire.cibles())
            with self.assertRaises(ValueError):
                annuaire.cibles("bea")


class DepuisEnvTests(unittest.TestCase):
    def test_the_directory_variable_selects_the_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(os.environ, {ENV_PROFILES_DIR: tmpdir}, clear=True):
                annuaire = Annuaire.depuis_env()
            self.assertIsInstance(annuaire, AnnuaireDossier)

    def test_the_single_file_is_the_only_profile_named_after_it(self):
        """Compatibilité : `input/adrien.json` sert `adrien`, sous `output/adrien/`."""
        with tempfile.TemporaryDirectory() as tmpdir:
            fichier = ecrire(tmpdir, "adrien.json", {"profil": "A", "email": "a@example.com"})
            with mock.patch.dict(os.environ, {ENV_PROFIL_FILE: str(fichier)}, clear=True):
                annuaire = Annuaire.depuis_env()

            self.assertIsInstance(annuaire, AnnuaireFichier)
            self.assertEqual(["adrien"], annuaire.usernames())
            self.assertEqual(("a@example.com",), annuaire.lecteur("adrien").profil.emails)

    def test_a_single_file_whose_name_is_not_a_username_is_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fichier = ecrire(tmpdir, "Mon Profil.json", {"profil": "A"})
            with mock.patch.dict(os.environ, {ENV_PROFIL_FILE: str(fichier)}, clear=True):
                with self.assertRaises(ValueError):
                    Annuaire.depuis_env()

    def test_nothing_declared_serves_nobody(self):
        """Plus de profil générique servi par défaut : pas d'action, pas de résumé."""
        with mock.patch.dict(os.environ, {}, clear=True):
            annuaire = Annuaire.depuis_env()

        self.assertIsInstance(annuaire, AnnuaireVide)
        self.assertEqual([], annuaire.usernames())
        self.assertEqual([], annuaire.cibles())
        with self.assertRaises(ValueError):
            annuaire.cibles("adrien")

    def test_an_inline_profile_is_refused_rather_than_ignored(self):
        """Ignorée, elle ferait cesser le digest d'une installation sans un mot."""
        with tempfile.TemporaryDirectory() as tmpdir:
            fichier = ecrire(tmpdir, "adrien.json", {"profil": "A"})
            for env in ({ENV_PROFIL: "texte"}, {ENV_PROFIL: "texte", ENV_PROFIL_FILE: str(fichier)}):
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaises(ValueError) as leve:
                        Annuaire.depuis_env()
                self.assertIn(ENV_PROFIL, str(leve.exception))

    def test_the_directory_and_a_single_profile_together_fail_at_launch(self):
        for unique in (ENV_PROFIL_FILE, ENV_PROFIL):
            with tempfile.TemporaryDirectory() as tmpdir:
                env = {ENV_PROFILES_DIR: tmpdir, unique: "input/adrien.json"}
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaises(ValueError) as leve:
                        Annuaire.depuis_env()
                self.assertIn(unique, str(leve.exception))


class ConfigPourTests(unittest.TestCase):
    def test_the_personal_part_comes_from_the_profile_and_the_output_descends(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lecteur = Lecteur(
                "bea", Profil("Profil B", emails=["b@example.com"], prenom="Bea", identifiant=ID_BEA)
            )

            config = make_config(tmpdir).pour(lecteur)

            self.assertEqual("bea", config.username)
            # Sous l'identifiant, pas sous le nom : renommer ne sépare pas des journées.
            self.assertEqual(pathlib.Path(tmpdir) / ID_BEA, config.output_dir)
            self.assertEqual("Profil B", config.profil)
            self.assertEqual(["b@example.com"], config.smtp_to)
            self.assertEqual("Bea", config.prenom)

    def test_pour_carries_the_security_regime_of_the_document(self):
        """Personnel comme la stack, donc lu dans le document de chacun, pas dans l'installation."""
        with tempfile.TemporaryDirectory() as tmpdir:
            installation = make_config(tmpdir)
            bea = Lecteur("bea", profil_depuis_dict({CLE_ID: ID_BEA, "profil": "B", "securite": "curieux"}))

            self.assertIs(Securite.EXPLOITANT, installation.securite)
            self.assertIs(Securite.CURIEUX, installation.pour(bea).securite)

    def test_pour_carries_the_excluded_feeds_of_the_profile(self):
        """Personnels comme le reste du document : l'installation n'en exclut aucun."""
        with tempfile.TemporaryDirectory() as tmpdir:
            installation = make_config(tmpdir)
            bea = Lecteur(
                "bea", profil_depuis_dict({CLE_ID: ID_BEA, "profil": "B", "flux_exclus": ["NoLimitSecu"]})
            )

            self.assertFalse(installation.flux_exclus)
            self.assertEqual(("NoLimitSecu",), installation.pour(bea).flux_exclus.titres)
            # La dataclass compare ses champs : les mêmes flux, écrits autrement et portés
            # par un autre objet, laissent la configuration égale à elle-même.
            config = installation.pour(bea)
            self.assertEqual(config, dataclasses.replace(config, flux_exclus=FluxExclus(["nolimitsecu"])))
            self.assertNotEqual(config, dataclasses.replace(config, flux_exclus=FluxExclus()))

    def test_pour_carries_the_axes_of_the_profile(self):
        """Ceux d'un gabarit ou écrits à la main : sans eux, la tournée notait chacun sur
        les axes de l'installation."""
        with tempfile.TemporaryDirectory() as tmpdir:
            installation = make_config(tmpdir)
            bea = Lecteur("bea", profil_depuis_dict({CLE_ID: ID_BEA, "profil": "B", "axes": AXES_DEV}))

            config = installation.pour(bea)

            self.assertIs(bea.profil.axes, config.axes)
            self.assertEqual(AXES_DEV, config.axes.en_document())
            self.assertIsInstance(installation.axes, AxesParDefaut)

    def test_a_profile_without_axes_keeps_the_default_axes(self):
        """Et la même empreinte : la correction ne renote pas qui n'a rien déclaré."""
        with tempfile.TemporaryDirectory() as tmpdir:
            installation = make_config(tmpdir)
            bea = Lecteur("bea", profil_depuis_dict({CLE_ID: ID_BEA, "profil": "B"}))

            config = installation.pour(bea)

            self.assertIsInstance(config.axes, AxesParDefaut)
            self.assertFalse(config.axes.sont_declares)
            self.assertEqual(Axes.par_defaut().en_document(), config.axes.en_document())
            # Avant la correction, la tournée notait avec les axes de l'installation :
            # c'est l'empreinte déjà en cache qu'il faut retrouver.
            self.assertEqual(empreinte("B", installation.axes), empreinte("B", config.axes))

    def test_applying_twice_is_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lecteur = Lecteur("bea", Profil("B", identifiant=ID_BEA))
            with self.assertRaises(ValueError):
                make_config(tmpdir).pour(lecteur).pour(lecteur)

    def test_a_reader_needs_an_identifier(self):
        with self.assertRaises(ValueError):
            Lecteur("bea", Profil("B"))


class EtiquettesTests(unittest.TestCase):
    def test_le_seul_tag_pose_est_digested_prefixed_par_le_username(self):
        """Le cache de scoring a quitté FreshRSS : plus de score-/theme-/scoring- ici."""
        tags = Etiquettes("adrien")

        self.assertEqual("adrien-digested", tags.digest)
        self.assertEqual("digested", Etiquettes().digest)


def posts(client, action):
    with mock.patch.object(FreshRSSClient, "_ensure_edit_token", return_value="t"):
        with mock.patch.object(FreshRSSClient, "_post_form") as post_form:
            action(client)
    return [fields[1] for _, fields in (call.args for call in post_form.call_args_list)]


class ClientParProfilTests(unittest.TestCase):
    def _client(self, tmpdir, username):
        config = make_config(tmpdir).pour(Lecteur(username, Profil("P", identifiant=nouvel_id())))
        return FreshRSSClient(config)

    def test_the_client_tags_digested_under_the_profile_name(self):
        """`digested` est le seul tag posé, préfixé par le nom de la personne servie."""
        with tempfile.TemporaryDirectory() as tmpdir:
            client = self._client(tmpdir, "adrien")

            labels = posts(client, lambda c: c.mark_digested(["item-1"]))

        self.assertEqual([("a", f"{LABEL_STREAM_PREFIX}adrien-digested")], labels)

    def test_a_derived_client_shares_the_readings_but_not_the_prefix(self):
        """Une tournée lit chaque catégorie une fois, quel que soit le nombre de profils."""
        with tempfile.TemporaryDirectory() as tmpdir:
            base = FreshRSSClient(make_config(tmpdir))
            appels = []

            def _json_get(self, path, params=None):
                appels.append(path)
                if path.endswith("subscription/list"):
                    return {"subscriptions": [{"categories": [{"id": "user/-/label/Tech", "label": "Tech"}]}]}
                return {"items": []}

            adrien, bea = base.pour("adrien"), base.pour("bea")
            with mock.patch.object(FreshRSSClient, "_json_get", _json_get):
                for client in (adrien, bea):
                    client.list_categories()
                    client.fetch_daily_articles("Tech", JOUR)

            self.assertEqual(2, len(appels))
            self.assertEqual("adrien-digested", adrien.etiquettes.digest)
            self.assertEqual("bea-digested", bea.etiquettes.digest)


class FreshRSSQuiOublieLesLus(FakeFreshRSSClient):
    """Comme le vrai : un article marqué lu n'est plus rendu par la lecture du jour."""

    def __init__(self, articles_by_category):
        super().__init__(articles_by_category)
        self.appels_marquage = 0

    def fetch_daily_articles(self, category, day):
        lus = {a.item_id for a in self.marked_as_read}
        return [a for a in super().fetch_daily_articles(category, day) if a.item_id not in lus]

    def mark_as_read(self, articles):
        self.appels_marquage += 1
        super().mark_as_read(articles)

    def pour(self, username):
        return self


def catalogue_public(*libelles):
    """Un catalogue où chaque libellé est public : tout le monde reçoit tout."""
    return Catalogue(CategorieCatalogue(libelle, f"Catégorie {libelle}", []) for libelle in libelles)


class AnnuaireDossierCatalogue(AnnuaireDossier):
    """Un dossier de profils muni d'un catalogue, que seule la base sait porter en vrai.

    Sans lui, la tournée de plusieurs profils refuserait de démarrer : ces tests jugent la
    tournée, pas l'absence de catalogue.
    """

    def __init__(self, dossier, catalogue):
        super().__init__(dossier)
        self._catalogue = catalogue

    def catalogue(self):
        return self._catalogue


class TourneeTests(unittest.TestCase):
    def _annuaire(self, tmpdir, documents):
        dossier = pathlib.Path(tmpdir) / "profils"
        dossier.mkdir()
        for nom, document in documents.items():
            ecrire(dossier, f"{nom}.json", document)
        return AnnuaireDossierCatalogue(dossier, catalogue_public("Tech", "News"))

    def _tournee(self, tmpdir, documents, echoue=()):
        """Une tournée sur trois articles ; les profils de `echoue` lèvent à l'assemblage."""
        client = FreshRSSQuiOublieLesLus(
            {"Tech": [article("item-1"), article("item-2")], "News": [article("item-3")]}
        )
        vus: dict[str, list[str]] = {}

        def assembleur(config, freshrss):
            if config.username in echoue:
                raise RuntimeError("fournisseur en panne")

            class Espion(DigestService):
                def run(service, day, **kwargs):
                    digests = DigestService.run(service, day, **kwargs)
                    vus[config.username] = [a.item_id for d in digests for a in d.articles]
                    return digests

            return Espion(
                config=config,
                freshrss_client=freshrss.pour(config.username),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
            )

        config = make_config(pathlib.Path(tmpdir) / "output")
        tournee = Tournee(config, self._annuaire(tmpdir, documents), client, assembleur)
        return tournee, client, vus

    DEUX = {"adrien": {"profil": "A"}, "bea": {"profil": "B"}}

    def test_every_profile_sees_the_whole_day_and_reading_is_marked_once_at_the_end(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client, vus = self._tournee(tmpdir, self.DEUX)

            echecs = tournee.run(JOUR, send_email=False)

            self.assertEqual([], echecs)
            attendus = ["item-1", "item-2", "item-3"]
            self.assertEqual({"adrien": attendus, "bea": attendus}, vus)
            self.assertEqual(1, client.appels_marquage)
            self.assertEqual(attendus, sorted(a.item_id for a in client.marked_as_read))

    def test_each_profile_writes_under_its_own_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, _, _ = self._tournee(tmpdir, self.DEUX)

            tournee.run(JOUR, send_email=False)

            for nom in ("adrien", "bea"):
                # L'identifiant a été généré au premier passage, et écrit dans le document.
                document = pathlib.Path(tmpdir) / "profils" / f"{nom}.json"
                identifiant = json.loads(document.read_text(encoding="utf-8"))[CLE_ID]
                self.assertTrue(
                    (pathlib.Path(tmpdir) / "output" / identifiant / JOUR.isoformat()).is_dir()
                )

    def test_two_profiles_sharing_an_id_are_both_skipped(self):
        """Ils écriraient dans le même répertoire : aucun des deux n'est servi."""
        with tempfile.TemporaryDirectory() as tmpdir:
            documents = {
                "adrien": {CLE_ID: ID_BEA, "profil": "A"},
                "bea": {CLE_ID: ID_BEA, "profil": "B"},
                "carl": {"profil": "C"},
            }
            tournee, client, vus = self._tournee(tmpdir, documents)

            self.assertEqual(["adrien", "bea"], tournee.run(JOUR, send_email=False))
            self.assertEqual(["carl"], list(vus))
            self.assertEqual(0, client.appels_marquage)

    def test_a_plain_text_document_fails_only_its_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, _, vus = self._tournee(
                tmpdir, {"adrien": "Un profil en texte brut", "bea": {"profil": "B"}}
            )

            self.assertEqual(["adrien"], tournee.run(JOUR, send_email=False))
            self.assertEqual(["bea"], list(vus))

    def test_a_failing_profile_does_not_stop_the_next_one_and_nothing_is_marked(self):
        """Le profil en échec doit pouvoir rejouer sa journée sans `--include-read`."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client, vus = self._tournee(tmpdir, self.DEUX, echoue=("adrien",))

            echecs = tournee.run(JOUR, send_email=False)

            self.assertEqual(["adrien"], echecs)
            self.assertIn("bea", vus)
            self.assertEqual(0, client.appels_marquage)

    def test_a_faulty_document_is_an_isolated_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, _, vus = self._tournee(
                tmpdir, {"adrien": '{"profil": ', "bea": {"profil": "B"}}
            )

            self.assertEqual(["adrien"], tournee.run(JOUR, send_email=False))
            self.assertIn("bea", vus)

    def test_a_targeted_run_does_not_mark_while_other_profiles_exist(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client, vus = self._tournee(tmpdir, self.DEUX)

            tournee.run(JOUR, "bea", send_email=False)

            self.assertEqual(["bea"], list(vus))
            self.assertEqual(0, client.appels_marquage)

    def test_a_targeted_run_marks_when_it_is_the_only_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client, _ = self._tournee(tmpdir, {"adrien": {"profil": "A"}})

            tournee.run(JOUR, "adrien", send_email=False)

            self.assertEqual(1, client.appels_marquage)

    def test_no_mark_read_is_honoured(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client, _ = self._tournee(tmpdir, self.DEUX)

            tournee.run(JOUR, send_email=False, mark_read=False)

            self.assertEqual(0, client.appels_marquage)

    def test_a_badly_named_file_does_not_stop_the_others_nor_the_marking(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            documents = {**self.DEUX, "Jean Paul": {"profil": "J"}}
            tournee, client, vus = self._tournee(tmpdir, documents)

            with mock.patch("rssresume.profil.console.error"):
                self.assertEqual([], tournee.run(JOUR, send_email=False))

            self.assertEqual(["adrien", "bea"], sorted(vus))
            self.assertEqual(1, client.appels_marquage)

    def test_an_empty_directory_serves_nobody_without_failing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client, vus = self._tournee(tmpdir, {})

            self.assertEqual([], tournee.run(JOUR, send_email=False))
            self.assertEqual({}, vus)
            self.assertEqual(0, client.appels_marquage)

    def _tournee_notee(self, tmpdir, documents):
        """Une tournée dont chaque profil a son noteur, sur un podcast et deux articles."""
        client = FreshRSSQuiOublieLesLus(
            {
                "Tech": [dataclasses.replace(article("podcast"), feed_title="NoLimitSecu"), article("item-2")],
                "News": [article("item-3")],
            }
        )
        self.noteurs = {}

        def assembleur(config, freshrss):
            self.noteurs[config.username] = FakeScorer(side_effect=noter_neuf)
            return DigestService(
                config=config,
                freshrss_client=freshrss.pour(config.username),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
                scorer=self.noteurs[config.username],
            )

        config = make_config(pathlib.Path(tmpdir) / "output")
        return Tournee(config, self._annuaire(tmpdir, documents), client, assembleur), client

    def _notes(self, nom):
        return sorted(
            a["id"] for appel in self.noteurs[nom].score_articles.call_args_list for a in appel.args[0]
        )

    def test_articles_excluded_by_one_profile_are_marked_read_once_by_the_tour(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            documents = {
                "adrien": {"profil": "A", "flux_exclus": ["NoLimitSecu"]},
                "bea": {"profil": "B", "flux_exclus": ["nolimitsecu"]},
            }
            tournee, client = self._tournee_notee(tmpdir, documents)

            self.assertEqual([], tournee.run(JOUR, send_email=False))

            self.assertEqual(1, client.appels_marquage)
            self.assertEqual(
                ["item-2", "item-3", "podcast"], sorted(a.item_id for a in client.marked_as_read)
            )

    def test_an_exclusion_is_personal_to_its_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            documents = {
                "adrien": {"profil": "A", "flux_exclus": ["NoLimitSecu"]},
                "bea": {"profil": "B"},
            }
            tournee, _ = self._tournee_notee(tmpdir, documents)

            tournee.run(JOUR, send_email=False)

            self.assertEqual(["item-2", "item-3"], self._notes("adrien"))
            self.assertEqual(["item-2", "item-3", "podcast"], self._notes("bea"))

    def test_each_scoring_receives_the_axes_of_its_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            documents = {
                "adrien": {"profil": "A", "axes": AXES_DEV},
                "bea": {"profil": "B", "axes": AXES_JURISTE},
            }
            tournee, _ = self._tournee_notee(tmpdir, documents)

            tournee.run(JOUR, send_email=False)

            for nom, axes in (("adrien", AXES_DEV), ("bea", AXES_JURISTE)):
                appels = self.noteurs[nom].score_articles.call_args_list
                self.assertTrue(appels, nom)
                attendus = [axe["slug"] for axe in axes]
                for appel in appels:
                    self.assertEqual(attendus, [axe.slug for axe in appel.kwargs["axes"]], nom)


class TourneeFusionParProfilTests(unittest.TestCase):
    """Fusion et bonus calculés par profil dans la tournée (revue PR BL-029).

    Deux profils aux catégories suivies différentes, un même sujet (même URL) en deux
    catégories : aucun article ne disparaît du digest d'aucun profil, et le bonus de
    sources n'est appliqué que chez le profil dont la fusion a plusieurs sources.
    """

    URL_COMMUNE = "https://example.com/fait"

    def _tournee(self, tmpdir, documents):
        dossier = pathlib.Path(tmpdir) / "profils"
        dossier.mkdir()
        for nom, document in documents.items():
            ecrire(dossier, f"{nom}.json", document)
        annuaire = AnnuaireDossierCatalogue(dossier, catalogue_public("Tech", "News"))
        tech = dataclasses.replace(article("item-tech"), url=self.URL_COMMUNE)
        news = dataclasses.replace(article("item-news"), category="News", url=self.URL_COMMUNE)
        client = FreshRSSQuiOublieLesLus({"Tech": [tech], "News": [news]})
        vus: dict[str, list[tuple[str, list[str], list[str]]]] = {}
        notes: dict[str, dict[str, int]] = {}
        noteurs: dict[str, FakeScorer] = {}

        def assembleur(config, freshrss):
            noteurs[config.username] = FakeScorer(side_effect=noter_neuf)

            class Espion(DigestService):
                def run(service, day, **kwargs):
                    digests = DigestService.run(service, day, **kwargs)
                    vus[config.username] = [
                        (
                            d.category,
                            sorted(a.item_id for a in d.articles),
                            sorted(a.item_id for a in d.selected),
                        )
                        for d in digests
                    ]
                    notes[config.username] = {
                        item_id: note.score
                        for d in digests
                        for item_id, note in (d.notes or {}).items()
                    }
                    return digests

            return Espion(
                config=config,
                freshrss_client=freshrss.pour(config.username),
                summary_generator=SummaryGenerator(None),
                audio_generator=FakeAudioGenerator(),
                email_sender=FakeEmailSender(),
                scorer=noteurs[config.username],
            )

        config = make_config(pathlib.Path(tmpdir) / "output")
        return Tournee(config, annuaire, client, assembleur), client, vus, notes, noteurs

    def test_un_sujet_en_deux_categories_ne_fait_disparaître_aucun_article(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client, vus, notes, noteurs = self._tournee(
                tmpdir,
                {
                    "adrien": {"profil": "A", "categories": ["Tech", "News"]},
                    "bea": {"profil": "B", "categories": ["Tech"]},
                },
            )

            self.assertEqual([], tournee.run(JOUR, send_email=False))

            # Adrien suit les deux catégories : le sujet est rattaché à Tech, qui retient
            # les deux articles ; News ne le reprend pas mais le garde dans ses lus.
            self.assertEqual(
                [("Tech", ["item-tech"], ["item-news", "item-tech"]), ("News", ["item-news"], [])],
                vus["adrien"],
            )
            # Bea ne suit que Tech : l'article de News n'entre pas dans sa passe de
            # fusion, son article à lui reste chez lui, non fusionné.
            self.assertEqual([("Tech", ["item-tech"], ["item-tech"])], vus["bea"])
            # Non-disparition : chaque profil retrouve tous les articles de ses
            # catégories servies dans son digest.
            self.assertEqual(
                {"item-tech", "item-news"},
                {item for _, articles, _ in vus["adrien"] for item in articles},
            )
            self.assertEqual(
                {"item-tech"}, {item for _, articles, _ in vus["bea"] for item in articles}
            )
            # Bonus par profil : +1 seulement chez Adrien, dont le sujet a deux sources.
            self.assertEqual({"item-tech": 10, "item-news": 10}, notes["adrien"])
            self.assertEqual({"item-tech": 9}, notes["bea"])
            # Le noteur n'a été appelé que pour le scoring, une fois par catégorie servie.
            self.assertEqual(1, noteurs["adrien"].score_articles.call_count)
            self.assertEqual(1, noteurs["bea"].score_articles.call_count)
            # Tout est marqué lu une seule fois, à la fin de la tournée.
            self.assertEqual(1, client.appels_marquage)
            self.assertEqual(
                {"item-tech", "item-news"}, {a.item_id for a in client.marked_as_read}
            )


def article_de(categorie, item_id):
    return dataclasses.replace(article(item_id), category=categorie)


class ResumeurEspion(SummaryGenerator):
    """Le résumé extractif, qui retient les catégories qu'on lui a fait résumer."""

    def __init__(self):
        super().__init__(None)
        self.categories = []

    def summarize(self, category, articles, notes=None):
        self.categories.append(category)
        return super().summarize(category, articles, notes)


def noter_neuf(articles, profil=None, axes=None):
    """Tout vaut 9 : chaque article lu est retenu, résumé et montré."""
    return [{"id": a["id"], "score": 9, "thematique": "cyber", "angle": ""} for a in articles]


class TourneeCatalogueTests(unittest.TestCase):
    """Le catalogue dans la tournée : qui reçoit quoi, et ce qui reste marqué lu."""

    JOURNEE = {
        "Tech": ["tech-1"],
        "Veille marché": ["veille-1"],
        "Orpheline": ["orpheline-1"],
        "Nouvelle": ["nouvelle-1"],
    }
    CATALOGUE = Catalogue(
        [
            CategorieCatalogue("Tech", "Tech.", ["developpeur"]),
            CategorieCatalogue("Veille marche", "Veille.", ["cto"], ["adrien"]),
            CategorieCatalogue("Orpheline", "Veille d'un absent.", [], ["zoe"]),
        ]
    )

    def _tournee(self, tmpdir, noms, catalogue, categories=()):
        """Une tournée sur `JOURNEE`, catégories découvertes dans FreshRSS sauf si
        `categories` les fixe ; `catalogue` à `None` laisse le dossier sans catalogue, donc
        ouvert."""
        dossier = pathlib.Path(tmpdir) / "profils"
        dossier.mkdir()
        for nom in noms:
            ecrire(dossier, f"{nom}.json", {"profil": nom.upper()})
        annuaire = AnnuaireDossier(dossier) if catalogue is None else AnnuaireDossierCatalogue(dossier, catalogue)
        client = FreshRSSQuiOublieLesLus(
            {categorie: [article_de(categorie, i) for i in ids] for categorie, ids in self.JOURNEE.items()}
        )
        self.espions = {}

        def assembleur(config, freshrss):
            espions = {
                "scorer": FakeScorer(side_effect=noter_neuf),
                "resumeur": ResumeurEspion(),
                "courrier": FakeEmailSender(),
            }
            self.espions[config.username] = espions
            return DigestService(
                config=config,
                freshrss_client=freshrss.pour(config.username),
                summary_generator=espions["resumeur"],
                audio_generator=FakeAudioGenerator(),
                email_sender=espions["courrier"],
                scorer=espions["scorer"],
            )

        config = dataclasses.replace(
            make_config(pathlib.Path(tmpdir) / "output"), categories=list(categories)
        )
        return Tournee(config, annuaire, client, assembleur), client

    def _notes(self, nom):
        return [a["id"] for appel in self.espions[nom]["scorer"].score_articles.call_args_list for a in appel.args[0]]

    def _courrier(self, nom):
        (sujet, texte, _, html), = self.espions[nom]["courrier"].messages
        return f"{sujet}\n{texte}\n{html}"

    def test_a_private_category_reaches_neither_the_scoring_nor_the_summary_nor_the_email_of_another_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, _ = self._tournee(tmpdir, ["adrien", "bea"], self.CATALOGUE)

            self.assertEqual([], tournee.run(JOUR))

            self.assertIn("veille-1", self._notes("adrien"))
            self.assertIn("Veille marché", self.espions["adrien"]["resumeur"].categories)
            self.assertIn("Titre veille-1", self._courrier("adrien"))

            self.assertEqual(["tech-1"], self._notes("bea"))
            self.assertEqual(["Tech"], self.espions["bea"]["resumeur"].categories)
            courrier = self._courrier("bea")
            self.assertIn("Titre tech-1", courrier)
            for trace in ("veille-1", "Veille march", "orpheline-1", "nouvelle-1"):
                self.assertNotIn(trace, courrier)

    def test_a_category_missing_from_the_catalogue_is_served_to_nobody_and_logged(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, _ = self._tournee(tmpdir, ["adrien", "bea"], self.CATALOGUE)

            with mock.patch("rssresume.tournee.console.log") as log:
                tournee.run(JOUR, send_email=False)

            for nom in ("adrien", "bea"):
                self.assertNotIn("nouvelle-1", self._notes(nom))
                self.assertNotIn("Nouvelle", self.espions[nom]["resumeur"].categories)
            messages = [appel.args[0] for appel in log.call_args_list]
            self.assertIn("Catalogue : hors catalogue, servies à personne : Nouvelle", messages)
            self.assertIn(
                "Catalogue : privées sans propriétaire servi, servies à personne : Orpheline", messages
            )

    def test_private_and_uncatalogued_categories_are_still_marked_read_once(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client = self._tournee(tmpdir, ["adrien", "bea"], self.CATALOGUE)

            tournee.run(JOUR, send_email=False)

            self.assertEqual(1, client.appels_marquage)
            self.assertEqual(
                ["nouvelle-1", "orpheline-1", "tech-1", "veille-1"],
                sorted(a.item_id for a in client.marked_as_read),
            )

    def test_a_targeted_run_marks_nothing_not_even_the_orphans(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client = self._tournee(tmpdir, ["adrien", "bea"], self.CATALOGUE)

            tournee.run(JOUR, "bea", send_email=False)

            self.assertEqual(0, client.appels_marquage)

    def test_a_failing_orphan_reading_is_logged_and_what_was_served_is_still_marked(self):
        """Les emails sont partis : lever ici laisserait tout non lu, et un rejeu les renverrait."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client = self._tournee(tmpdir, ["adrien", "bea"], self.CATALOGUE)
            lire = client.fetch_daily_articles

            def lecture(categorie, day):
                if categorie == "Nouvelle":
                    raise RuntimeError("FreshRSS injoignable")
                return lire(categorie, day)

            with mock.patch.object(client, "fetch_daily_articles", side_effect=lecture), \
                    mock.patch("rssresume.tournee.console.error") as erreur:
                self.assertEqual([], tournee.run(JOUR))

            self.assertEqual(1, client.appels_marquage)
            self.assertEqual(["tech-1", "veille-1"], sorted(a.item_id for a in client.marked_as_read))
            self.assertIn("FreshRSS injoignable", erreur.call_args.args[0])

    def test_a_run_that_will_not_mark_never_lists_the_categories_for_the_orphans(self):
        for options in ({"mark_read": False}, {"username": "bea"}):
            with self.subTest(**options), tempfile.TemporaryDirectory() as tmpdir:
                tournee, client = self._tournee(
                    tmpdir, ["adrien", "bea"], self.CATALOGUE, categories=self.JOURNEE
                )

                with mock.patch.object(client, "list_categories") as liste, \
                        mock.patch("rssresume.tournee.console.log") as log:
                    tournee.run(JOUR, send_email=False, **options)

                liste.assert_not_called()
                self.assertFalse(any("hors catalogue" in appel.args[0] for appel in log.call_args_list))

    def test_a_category_listing_failure_fails_each_profile_as_before(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client = self._tournee(tmpdir, ["adrien", "bea"], self.CATALOGUE)

            with mock.patch.object(client, "list_categories", side_effect=RuntimeError("panne")):
                self.assertEqual(["adrien", "bea"], tournee.run(JOUR, send_email=False))

            self.assertEqual(0, client.appels_marquage)

    def test_an_open_catalogue_refuses_several_profiles(self):
        """En mode dossier, le remède passe par la base : `importer-catalogue` seul l'exige."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client = self._tournee(tmpdir, ["adrien", "bea"], None)

            with self.assertRaises(ValueError) as leve:
                tournee.run(JOUR, send_email=False)

            message = str(leve.exception)
            self.assertIn("RSSRESUME_PROFILES_DB", message)
            self.assertIn("python -m rssresume.api importer <dossier>", message)
            self.assertIn("importer-catalogue", message)
            self.assertEqual({}, self.espions)
            self.assertEqual(0, client.appels_marquage)

    def test_an_open_catalogue_serves_a_single_profile_as_before(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client = self._tournee(tmpdir, ["adrien"], None)

            with mock.patch("rssresume.tournee.console.log") as log:
                self.assertEqual([], tournee.run(JOUR, send_email=False))

            self.assertEqual(sorted(self.JOURNEE), sorted(self.espions["adrien"]["resumeur"].categories))
            self.assertEqual(1, client.appels_marquage)
            self.assertEqual(4, len(client.marked_as_read))
            self.assertTrue(any("aucun" in appel.args[0] and "Catalogue" in appel.args[0]
                                for appel in log.call_args_list))

    def test_a_corrupted_catalogue_stops_the_tour_before_any_reading(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tournee, client = self._tournee(tmpdir, ["adrien", "bea"], self.CATALOGUE)
            with mock.patch.object(AnnuaireDossierCatalogue, "catalogue", side_effect=ValueError("ligne")):
                with self.assertRaises(ValueError):
                    tournee.run(JOUR)

            self.assertEqual({}, self.espions)


if __name__ == "__main__":
    unittest.main()
