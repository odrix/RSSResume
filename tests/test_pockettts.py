"""Le pré-chauffage du moteur pocket-tts auto-hébergé, jugé sans réseau.

La sonde `/health` et ses reprises se décrivent avec une doublure d'`urlopen` :
aucun test ne touche le réseau, et l'attente est injectée donc aucun test ne dort.
"""

import io
import logging
import os
import unittest
import urllib.error
from unittest import mock

from rssresume.llm import providers
from rssresume.llm.mistral import MistralProvider
from rssresume.llm.pockettts import PocketTTsProvider

# Les reprises sont tracées là où elles comptent, pas déversées dans la sortie des tests.
logging.getLogger("rssresume.llm.pockettts").setLevel(logging.CRITICAL)
logging.getLogger("rssresume.tools.http").setLevel(logging.CRITICAL)

#: Les `HTTPError` fabriquées ici tiennent un flux ouvert et se plaignent en le perdant.
_ERREURS = []


def http_error(code):
    erreur = urllib.error.HTTPError(
        "http://localhost:8080/health", code, "erreur", {}, io.BytesIO(b"corps")
    )
    _ERREURS.append(erreur)
    return erreur


def tearDownModule():
    for erreur in _ERREURS:
        erreur.close()
    _ERREURS.clear()


class _Reponse:
    """Le contexte que rend `urlopen` : `with … as response: response.read()`."""

    def __init__(self, corps=b'{"status": "ok"}'):
        self._corps = corps

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._corps


def _pockettts() -> PocketTTsProvider:
    """Le provider tel que `for_action` le construirait, clé lue dans l'environnement."""
    with mock.patch.dict(os.environ, {"POCKETTTS_API_KEY": "cle-test"}, clear=True):
        return PocketTTsProvider(providers.settings("pockettts"))


class WarmupTests(unittest.TestCase):
    def test_warmup_probes_the_health_endpoint_without_a_key(self):
        """La sonde est un GET /health sur le base_url, sans en-tête d'authentification."""
        provider = _pockettts()
        with mock.patch("urllib.request.urlopen", return_value=_Reponse()) as urlopen:
            provider.warmup()

        requete = urlopen.call_args.args[0]
        self.assertEqual("http://localhost:8080/health", requete.full_url)
        self.assertEqual("GET", requete.get_method())
        self.assertNotIn("X-api-key", requete.headers)

    def test_warmup_rides_out_a_cold_start(self):
        """Des 504 de passerelle pendant le démarrage sont rejoués jusqu'au 200."""
        provider = _pockettts()
        reponses = [http_error(504), http_error(504), _Reponse()]
        delais = []
        with mock.patch("urllib.request.urlopen", side_effect=reponses) as urlopen:
            provider.warmup(sleep=delais.append)

        self.assertEqual(3, urlopen.call_count)
        self.assertEqual(2, len(delais))

    def test_warmup_never_fails_the_run(self):
        """Épuisé, le pré-chauffage journalise et rend la main : le run continue."""
        provider = _pockettts()
        with mock.patch(
            "urllib.request.urlopen", side_effect=urllib.error.URLError("éteint")
        ) as urlopen:
            provider.warmup(sleep=lambda _: None)  # ne doit pas lever

        self.assertEqual(PocketTTsProvider.WARMUP_ATTEMPTS, urlopen.call_count)

    def test_the_base_warmup_is_a_noop(self):
        """Un fournisseur sans coût de démarrage ne fait aucun appel au pré-chauffage."""
        with mock.patch.dict(os.environ, {"MISTRAL_API_KEY": "cle-test"}, clear=True):
            provider = MistralProvider(providers.settings("mistral"))
        with mock.patch("urllib.request.urlopen") as urlopen:
            provider.warmup()

        urlopen.assert_not_called()


class SpeechTests(unittest.TestCase):
    def test_speech_retries_are_spaced_out_for_a_cold_start(self):
        """Un 504 de cold start est rejoué sur le calendrier espacé (3 s, 7 s, 15 s),
        pas sur le backoff rapproché des autres fournisseurs."""
        provider = _pockettts()
        reponses = [http_error(504), http_error(504), http_error(504), _Reponse(b"audio")]
        with mock.patch("urllib.request.urlopen", side_effect=reponses) as urlopen:
            with mock.patch("time.sleep") as dormir:
                audio = provider.speak("Bonjour")

        self.assertEqual(b"audio", audio)
        self.assertEqual(4, urlopen.call_count)
        attentes = [appel.args[0] for appel in dormir.call_args_list]
        self.assertEqual(3, len(attentes))
        for attente, plafond in zip(attentes, PocketTTsProvider.TTS_DELAYS):
            self.assertGreaterEqual(attente, plafond / 2)
            self.assertLessEqual(attente, plafond)


if __name__ == "__main__":
    unittest.main()
