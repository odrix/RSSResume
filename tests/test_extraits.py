"""Les extraits de démonstration des voix, générés depuis un même texte.

Ce que ces tests protègent : le bouton « Écouter un extrait » de la page profil joue un
fichier par voix du registre. Un fichier manquant se traduit par un message à l'écran,
pas par une voix muette sans explication ; une voix sans fournisseur configuré ne doit
pas empêcher les autres d'être écrites.
"""

import pathlib
import tempfile
import unittest
from unittest import mock

from rssresume.llm import providers
from rssresume.tools import extraits


def voix(nom, fournisseur="pockettts"):
    return providers.Voix(nom=nom, fournisseur=fournisseur, voice=nom, label=nom.capitalize())


class GenererTest(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.cible = pathlib.Path(self.dossier.name)

    def test_un_mp3_par_voix_du_registre_lu_depuis_le_meme_texte(self):
        registre = {"marie": voix("marie", "mistral"), "henri": voix("henri"), "louise": voix("louise")}
        with (
            mock.patch.object(providers, "registre_voix", return_value=registre),
            mock.patch.object(extraits.base, "for_action") as for_action,
        ):
            for_action.return_value.speak.return_value = b"MP3"
            ecrits = extraits.generer(self.cible)

        self.assertEqual(ecrits, ["marie", "henri", "louise"])
        for nom in registre:
            self.assertEqual((self.cible / f"{nom}.mp3").read_bytes(), b"MP3")
        # Le même texte part à toutes les voix : c'est ce qui permet de les comparer.
        for appel in for_action.return_value.speak.call_args_list:
            self.assertEqual(appel.args[0], extraits.TEXTE_EXTRAIT)
        # Chaque voix est demandée au fournisseur de synthèse, par son nom de registre.
        self.assertEqual(
            [appel.args for appel in for_action.call_args_list],
            [(providers.TTS, nom) for nom in registre],
        )

    def test_une_voix_sans_fournisseur_configure_est_sauvee_sans_empecher_les_autres(self):
        registre = {"marie": voix("marie", "mistral"), "estelle": voix("estelle")}

        def pour_voix(action, nom):
            return None if nom == "estelle" else mock.Mock(speak=mock.Mock(return_value=b"MP3"))

        with (
            mock.patch.object(providers, "registre_voix", return_value=registre),
            mock.patch.object(extraits.base, "for_action", side_effect=pour_voix),
        ):
            with self.assertLogs("rssresume.tools.extraits", level="WARNING") as journal:
                ecrits = extraits.generer(self.cible)

        self.assertEqual(ecrits, ["marie"])
        self.assertTrue((self.cible / "marie.mp3").exists())
        self.assertFalse((self.cible / "estelle.mp3").exists())
        self.assertTrue(any("estelle" in ligne for ligne in journal.output))

    def test_main_sans_aucune_voix_configuree_rend_1(self):
        with (
            mock.patch.object(providers, "registre_voix", return_value={"marie": voix("marie")}),
            mock.patch.object(extraits.base, "for_action", return_value=None),
        ):
            with self.assertLogs("rssresume.tools.extraits", level="ERROR"):
                self.assertEqual(extraits.main([str(self.cible)]), 1)

    def test_main_ecrit_les_extraits_et_rend_0(self):
        with (
            mock.patch.object(providers, "registre_voix", return_value={"henri": voix("henri")}),
            mock.patch.object(extraits.base, "for_action") as for_action,
        ):
            for_action.return_value.speak.return_value = b"MP3"
            self.assertEqual(extraits.main([str(self.cible)]), 0)
        self.assertTrue((self.cible / "henri.mp3").exists())


if __name__ == "__main__":
    unittest.main()
