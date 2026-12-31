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
from rssresume.llm.base import LLMError
from rssresume.llm.mistral import MistralProvider
from rssresume.llm.pockettts import PocketTTsProvider
from rssresume.llm.providers import Voice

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


    def test_each_probe_carries_an_explicit_timeout(self):
        """Une connexion qui pend est coupée au bout de `WARMUP_TIMEOUT`, pas indéfiniment."""
        provider = _pockettts()
        with mock.patch("urllib.request.urlopen", return_value=_Reponse()) as urlopen:
            provider.warmup()

        self.assertEqual(PocketTTsProvider.WARMUP_TIMEOUT, urlopen.call_args.kwargs["timeout"])


class PayloadTests(unittest.TestCase):
    def test_speech_payload_speaks_the_server_dialect(self):
        """`voice_id` (comme Mistral) plutôt que `voice`, et `response_format` :
        le serveur interprète voice_id comme le nom de la voix dans son
        registre (voices.json) — ici « louise », la voix de providers.json."""
        provider = _pockettts()

        payload = provider.speech_payload(provider.voice, "Bonjour")

        self.assertEqual("pocket-tts", payload["model"])
        self.assertEqual("Bonjour", payload["input"])
        self.assertEqual("louise", payload["voice_id"])
        self.assertEqual("mp3", payload["response_format"])
        self.assertFalse(payload["stream"])

    def test_speech_payload_honours_the_voice_settings(self):
        provider = _pockettts()
        voix = Voice(model="modele", voice="estelle", audio_format="wav")

        payload = provider.speech_payload(voix, "Bonjour")

        self.assertEqual("modele", payload["model"])
        self.assertEqual("estelle", payload["voice_id"])
        self.assertEqual("wav", payload["response_format"])


class SpeechTests(unittest.TestCase):
    def test_post_sends_the_key_in_x_api_key_not_authorization(self):
        """Le serveur tts-engine lit `X-API-Key` ; un `Authorization: Bearer` serait ignoré."""
        provider = _pockettts()
        with mock.patch("urllib.request.urlopen", return_value=_Reponse(b"audio")) as urlopen:
            provider.speak("Bonjour")

        requete = urlopen.call_args.args[0]
        self.assertEqual("cle-test", requete.headers["X-api-key"])
        self.assertNotIn("Authorization", requete.headers)
        self.assertEqual("application/json", requete.headers["Content-type"])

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

    def test_the_error_names_the_url_it_tried(self):
        """L'URL figure dans l'erreur finale : c'est ce qui distingue, à la lecture
        des logs, un mauvais routage (mauvaise `base_url`) d'un serveur muet."""
        provider = _pockettts()
        with mock.patch("urllib.request.urlopen", side_effect=http_error(504)):
            with mock.patch("time.sleep"):
                with self.assertRaises(LLMError) as leve:
                    provider.speak("Bonjour")

        self.assertIn("504", str(leve.exception))
        self.assertIn("http://localhost:8080", str(leve.exception))


if __name__ == "__main__":
    unittest.main()
