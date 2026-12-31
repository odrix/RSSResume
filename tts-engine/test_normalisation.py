"""Tests unitaires du normaliseur de texte (tts-engine/normalisation.py).

Usage : python -m unittest test_normalisation -v  (depuis tts-engine/)
"""

from __future__ import annotations

import json
import pathlib
import unittest

from normalisation import Normaliseur, charger_lexique

_HERE = pathlib.Path(__file__).parent


def normaliseur_defaut() -> Normaliseur:
    """Le normaliseur tel que le container le construit (lexique.json embarqué)."""
    return Normaliseur(charger_lexique(_HERE / "lexique.json"))


class TestNombres(unittest.TestCase):
    def setUp(self):
        self.n = normaliseur_defaut()

    def test_nombre_simple(self):
        self.assertEqual(self.n.normaliser("12 utilisateurs"), "douze utilisateurs")

    def test_milliers_espace(self):
        # Le cas mesuré dans SYNTHESE.md : « 3 200 » lu n'importe comment en brut.
        self.assertEqual(
            self.n.normaliser("3 200 utilisateurs"),
            "trois mille deux cents utilisateurs",
        )

    def test_milliers_insécable_et_fine(self):
        self.assertEqual(
            self.n.normaliser("1\u00a0000 et 1\u202f000\u202f000"),
            "mille et un million",
        )

    def test_annee(self):
        self.assertEqual(
            self.n.normaliser("pour le mois de mars 2027"),
            "pour le mois de mars deux mille vingt-sept",
        )

    def test_zero_initial(self):
        self.assertEqual(self.n.normaliser("05"), "cinq")

    def test_decimale_chiffre_par_chiffre(self):
        self.assertEqual(self.n.normaliser("3,5"), "trois virgule cinq")
        self.assertEqual(self.n.normaliser("3,55"), "trois virgule cinq cinq")
        # Point = composantes de version (voir test_decimale_point_lu_comme_version).

    def test_ordinaux(self):
        self.assertEqual(self.n.normaliser("le 1er mai"), "le premier mai")
        self.assertEqual(self.n.normaliser("la 1re fois"), "la première fois")
        self.assertEqual(self.n.normaliser("au 2e étage"), "au deuxième étage")
        self.assertEqual(self.n.normaliser("le 3ème jour"), "le troisième jour")
        self.assertEqual(self.n.normaliser("le 21e siècle"), "le vingt et unième siècle")

    def test_moins(self):
        self.assertEqual(self.n.normaliser("-5 °C"), "moins cinq degrés Celsius")
        self.assertEqual(self.n.normaliser("temperature de -12"), "temperature de moins douze")


class TestProtections(unittest.TestCase):
    """Ce qui ne doit PAS être transformé (identifiants, plages)."""

    def setUp(self):
        self.n = normaliseur_defaut()

    def test_identifiant_non_cve_inchange(self):
        # Seuls les identifiants CVE-... sont verbalisés (règle dédiée) ;
        # les autres identifiants à tirets restent protégés.
        texte = "ABC-2026-111497 reste ouvert"
        self.assertEqual(self.n.normaliser(texte), texte)

    def test_identifiant_alphanumerique(self):
        self.assertEqual(self.n.normaliser("B52 et H2O"), "B52 et H2O")

    def test_plage_inchangee(self):
        # « 10-15 » est protégé comme un identifiant : limitation assumée,
        # documentée dans normalisation.py.
        self.assertEqual(self.n.normaliser("pages 10-15"), "pages 10-15")

    def test_date_invalide_inchangee(self):
        self.assertEqual(self.n.normaliser("25/13/2027"), "25/13/2027")
        self.assertEqual(self.n.normaliser("25.13.2027"), "25.13.2027")

    def test_versions_verbalisees(self):
        # Mesuré : Whisper retranscrit « 2.13.4 », « 26.2.2 », « 128.0.3 »
        # à l'identique quand chaque composante est lue avec « point ».
        self.assertEqual(
            self.n.normaliser("Python 2.13.4"),
            "Python deux point treize point quatre",
        )
        self.assertEqual(
            self.n.normaliser("Firefox 128.0.3 est sorti"),
            "Firefox cent vingt-huit point zéro point trois est sorti",
        )
        self.assertEqual(self.n.normaliser("IOS XR 26.2.2"), "IOS XR vingt-six point deux point deux")

    def test_decimale_point_lu_comme_version(self):
        # Convention : point = composantes de version (« point »),
        # virgule = décimale (« virgule »).
        self.assertEqual(self.n.normaliser("pi vaut 3.14"), "pi vaut trois point quatorze")
        self.assertEqual(self.n.normaliser("3.5"), "trois point cinq")

    def test_cve_verbalise(self):
        # Mesuré sur le corpus output-dl : sans cette règle, WER 0,6-0,8
        # (chiffres bruts lus n'importe comment). « cé vé euh » comme le
        # lexique (« cé vé e » seul fusionne avec le mot suivant, mesuré).
        # Virgule entre l'année et le numéro : sans elle les groupes
        # fusionnent (« CVE-2026-1258 » entendu « CVE 20261258 » à l'écoute).
        self.assertEqual(
            self.n.normaliser("CVE-2026-82329 reste ouvert"),
            "cé vé euh deux mille vingt-six, quatre-vingt-deux mille trois cent vingt-neuf reste ouvert",
        )
        self.assertEqual(
            self.n.normaliser("l'avis CVE-2025-31277"),
            "l'avis cé vé euh deux mille vingt-cinq, trente et un mille deux cent soixante-dix-sept",
        )

    def test_cve_seul_passe_par_le_lexique(self):
        self.assertEqual(
            self.n.normaliser("4 CVE ce mois-ci"), "quatre cé vé euh ce mois-ci"
        )

    def test_sha_verbalise(self):
        # Validé par Whisper : « SHA-256 » retranscrit à l'identique.
        # La virgule évite la fusion « cha deux » → « chaque » (mesuré).
        self.assertEqual(
            self.n.normaliser("SHA-256 et SHA-1"),
            "cha, deux cent cinquante-six et cha, un",
        )
        self.assertEqual(
            self.n.normaliser("l'empreinte SHA-512"),
            "l'empreinte cha, cinq cent douze",
        )

    def test_courbe_crypto_verbalisee(self):
        self.assertEqual(
            self.n.normaliser("la courbe P-256"),
            "la courbe pé deux cent cinquante-six",
        )

    def test_version_avec_prefixe_v(self):
        # Validé par Whisper : « V18.95.0 » retranscrit à l'identique.
        self.assertEqual(
            self.n.normaliser("en v18.95.0"),
            "en vé dix-huit point quatre-vingt-quinze point zéro",
        )
        self.assertEqual(self.n.normaliser("v5.0"), "vé cinq point zéro")


class TestDates(unittest.TestCase):
    def setUp(self):
        self.n = normaliseur_defaut()

    def test_date_slash(self):
        self.assertEqual(
            self.n.normaliser("rendez-vous le 12/05/2027"),
            "rendez-vous le douze mai deux mille vingt-sept",
        )

    def test_date_tirets(self):
        self.assertEqual(
            self.n.normaliser("le 12-05-2027"), "le douze mai deux mille vingt-sept"
        )

    def test_date_points(self):
        self.assertEqual(
            self.n.normaliser("le 12.05.2027"), "le douze mai deux mille vingt-sept"
        )

    def test_premier_du_mois(self):
        self.assertEqual(
            self.n.normaliser("le 01/05/2027"), "le premier mai deux mille vingt-sept"
        )


class TestUnites(unittest.TestCase):
    def setUp(self):
        self.n = normaliseur_defaut()

    def test_pour_cent(self):
        self.assertEqual(self.n.normaliser("50 %"), "cinquante pour cent")
        self.assertEqual(self.n.normaliser("50%"), "cinquante pour cent")

    def test_euros_pluriel_et_singulier(self):
        self.assertEqual(self.n.normaliser("12 €"), "douze euros")
        self.assertEqual(self.n.normaliser("1 €"), "un euro")

    def test_autres_unites(self):
        self.assertEqual(self.n.normaliser("5 km"), "cinq kilomètres")
        self.assertEqual(self.n.normaliser("15 h 30"), "quinze heures trente")
        self.assertEqual(self.n.normaliser("10 Go"), "dix gigaoctets")
        self.assertEqual(self.n.normaliser("1 h"), "une heure")
        self.assertEqual(self.n.normaliser("1 km"), "un kilomètre")

    def test_unite_sans_nombre_inchangee(self):
        self.assertEqual(self.n.normaliser("le % du total"), "le % du total")


class TestLexique(unittest.TestCase):
    def setUp(self):
        self.n = normaliseur_defaut()

    def test_termes_des_essais(self):
        # Les remplacements écrits à la main dans test_audio/texte_normalise.txt.
        self.assertEqual(self.n.normaliser("le sigle ML-KEM"), "le sigle ème-el-ka-eu-ème")
        self.assertEqual(self.n.normaliser("publié par le NIST"), "publié par le niste")
        self.assertEqual(self.n.normaliser("le mot feedback"), "le mot fidebake")
        self.assertEqual(self.n.normaliser("covid-19"), "covid dix-neuf")

    def test_casse_respectee(self):
        self.assertEqual(self.n.normaliser("le nist"), "le nist")

    def test_terme_accole_non_remplace(self):
        self.assertEqual(self.n.normaliser("XNISTX"), "XNISTX")

    def test_nouvelles_entrees_mesurees_corpus_output_dl(self):
        # Entrées validées par synthèse pocket-tts + transcription Whisper
        # (test_audio/lexique_candidats.csv, variantes_lexique.csv,
        # variantes3_lexique.csv).
        attendus = {
            "G7": "g sept",
            "SBOM": "esse bom",
            "ENISA": "énisa",
            "S3": "esse trois",
            "AWS": "a double vé esse",
            "ASCII": "aski",
            "NIS2": "nis deux",
            "25H2": "vingt-cinq ache deux",
            "26H1": "vingt-six ache un",
            "Mythos": "mi toss",
            "Fire Ant": "faïeur ante",
            "CERT-FR": "ssert effe erre",
            "CNIL": "que nil",
        }
        for terme, attendu in attendus.items():
            with self.subTest(terme=terme):
                self.assertEqual(self.n.normaliser(terme), attendu)

    def test_nouvelles_entrees_mesurees_corpus_output(self):
        # Second corpus (output/, 304 jours) — variantes4/5_lexique.csv,
        # puis corrections à l'écoute de l'utilisateur (session du 2026-12-30).
        attendus = {
            "IIS": "deux, i, esse",
            "ONLYOFFICE": "onli office",
            "S3NS": "sansse",
            "Java4Shell": "java for shell",
            "F5": "effe cinq",
            "UI-TARS": "u i tarsse",
            "1Password": "one password",
            "Quad9": "quad neuf",
            "h2": "ache deux",
            "H2": "ache deux",
            "Jet2": "jette deux",
            "C#": "c sharp",
            "ANSSI": "anne ssi",
            "HX": "ache ixe",
            "ASP": "a esse pé",
            "ASP.NET": "a esse pé point net",
            ".NET": "point net",
            "OAuth2": "au ante deux",
            "SSO": "esse esse au",
            "DB": "dé bé",
            "SQL": "esse queue elle",
            "AI Act": "a i acte",
            "CLOUD Act": "klaoud acte",
            "eIDAS": "éidasse",
            "PEReN": "pé rène",
        }
        for terme, attendu in attendus.items():
            with self.subTest(terme=terme):
                self.assertEqual(self.n.normaliser(terme), attendu)

    def test_fusion_json_en_ligne_prioritaire(self):
        lex = charger_lexique(
            _HERE / "lexique.json",
            json_en_ligne=json.dumps({"mots": {"NIST": "niste custom", "RSS": "erre esse esse"}}),
        )
        n = Normaliseur(lex)
        self.assertEqual(n.normaliser("le NIST et le RSS"), "le niste custom et le erre esse esse")
        # Les autres entrées du fichier sont conservées.
        self.assertEqual(n.normaliser("ML-KEM"), "ème-el-ka-eu-ème")

    def test_unite_ajoutee_par_json_en_ligne(self):
        lex = charger_lexique(
            _HERE / "lexique.json",
            json_en_ligne=json.dumps({"unites": {"bits": "bits"}}),
        )
        n = Normaliseur(lex)
        self.assertEqual(n.normaliser("8 bits"), "huit bits")

    def test_fichier_absent_ignore(self):
        lex = charger_lexique(_HERE / "inexistant.json")
        self.assertEqual(lex, {"mots": {}, "unites": {}})

    def test_json_en_ligne_invalide_leve(self):
        with self.assertRaises(json.JSONDecodeError):
            charger_lexique(_HERE / "lexique.json", json_en_ligne="{pas du json")


class TestTexteDesEssais(unittest.TestCase):
    """Le texte brut des essais doit donner le texte normalisé écrit à la main."""

    def test_texte_normalise_des_essais(self):
        brut = (_HERE.parent / "test_audio" / "texte_brut.txt").read_text(encoding="utf-8")
        attendu = (_HERE.parent / "test_audio" / "texte_normalise.txt").read_text(encoding="utf-8")
        n = normaliseur_defaut()
        obtenu = n.normaliser(brut.strip())
        self.assertEqual(obtenu, attendu.strip())


if __name__ == "__main__":
    unittest.main()
