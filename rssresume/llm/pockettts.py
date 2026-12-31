"""Le dialecte pocket-tts, le moteur TTS auto-hébergé (Scaleway Serverless Container).

Ce fournisseur ne fait que de la synthèse vocale : il ne déclarera jamais les
actions de complétion (scoring, article, digest, éphéméride, montage). Si on
lui demande autre chose que de la synthèse, l'erreur est explicite.

Le serveur pocket-tts expose un endpoint `POST /audio/speech` qui renvoie
directement les octets audio (MP3 par défaut, WAV sur demande).

Authentification : le serveur tts-engine attend la clé dans le header
`X-API-Key` (et non `Authorization: Bearer` comme les fournisseurs cloud).
La clé est lue dans `POCKETTTS_API_KEY` (le nom du provider « pockettts » en
majuscules, selon la convention `{PROVIDER}_API_KEY`).

`requires_api_key` vaut `true` dans providers.json : sans `POCKETTTS_API_KEY`,
le provider est considéré non configuré et `for_action` rend `None` (retour
sur espeak). C'est volontaire : en production, ne jamais exposer le container
sans authentification. En local, toute valeur convient si le serveur local
tourne sans `TTS_API_KEY`.

En production, `base_url` DOIT être surchargée via `RSSRESUME_PROVIDERS_FILE`
avec l'URL Scaleway du container — le `localhost:8080` livreré ne fonctionne
qu'en dev local.

Pour le déploiement et les tests locaux, voir `tts-engine/README.md`.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Callable

from rssresume.llm.base import LLMProvider
from rssresume.llm.providers import Call, Voice
from rssresume.tools import console, http

logger = logging.getLogger(__name__)


class PocketTTsProvider(LLMProvider):
    """Synthèse vocale via une instance pocket-tts auto-hébergée.

    Le endpoint accepte le même payload qu'OpenAI (`model`, `input`, `voice`,
    `response_format`) et renvoie le fichier audio brut. Le champ `voice`/
    `voice_id` sélectionne la voix NOMMÉE dans le registre du container
    (voices.json côté tts-engine : louise, henri, estelle…) ; sans lui, le
    container utilise sa voix par défaut. Une voix inconnue renvoie une 400
    qui liste les voix disponibles.
    """

    NAME = "pockettts"

    def chat_payload(self, call: Call, system: str, user: str) -> dict:
        raise NotImplementedError(
            "pockettts ne fait que de la synthèse vocale (TTS), pas de complétion. "
            "Utilisez un autre fournisseur pour les actions de scoring, digest, etc."
        )

    def read_chat(self, response: dict) -> tuple[str, dict | None, bool]:
        raise NotImplementedError(
            "pockettts ne fait que de la synthèse vocale (TTS), pas de complétion."
        )

    def speech_payload(self, voice: Voice, text: str) -> dict:
        """Le payload attendu par le serveur tts-engine.

        On envoie `voice_id` (comme Mistral) plutôt que `voice` (comme OpenAI) :
        le serveur pocket-tts accepte les deux et les interprète comme le nom
        de la voix dans son registre (voices.json). La valeur vient de la
        config `tts.voice` du provider dans providers.json (« louise » par
        défaut) ; vide, le container applique sa voix par défaut.
        """
        return {
            "model": voice.model or "pocket-tts",
            "input": text,
            "voice_id": voice.voice or "",
            "response_format": voice.audio_format or "wav",
            "stream": False,
        }

    def read_speech(self, raw: bytes) -> bytes:
        """Le corps de la réponse *est* le fichier audio WAV."""
        return raw

    #: Les reprises de la sonde de pré-chauffage : un cold start de container
    #: scale-to-zero se compte en dizaines de secondes, en minutes au premier
    #: tirage de l'image. Dix tentatives au backoff de `http.retry` (1 s, 2 s,
    #: 4 s… plafonné à 30 s) absorbent ~2 min 30 d'attente, plus la durée de
    #: chaque sonde elle-même, que la passerelle Scaleway fait patienter.
    WARMUP_ATTEMPTS = 10
    #: Sonde publique du serveur tts-engine : `/health` ne répond qu'une fois le
    #: modèle chargé (le lifespan de server.py), donc un 200 dit « prêt à synthétiser ».
    HEALTH_PATH = "/health"

    #: Chaque sonde est bornée : si la passerelle laisse la connexion ouverte sans
    #: répondre, `urlopen` lève `TimeoutError` au bout de ce délai — rejoué par
    #: `http.retry` comme tout échec réseau — au lieu de pendre indéfiniment et de
    #: survivre au run dans son fil daemon.
    WARMUP_TIMEOUT = 30.0

    #: Le calendrier des reprises d'une synthèse : un 504 « activator request timeout »
    #: dit que la passerelle Scaleway a lâché la requête pendant que le container
    #: démarrait. Des reprises rapprochées tombent toutes dans la même fenêtre de
    #: démarrage ; espacées (3 s, 7 s, 15 s), elles laissent au cold start le temps de
    #: finir, et la dernière trouve le moteur chaud. Quatre tentatives, trois attentes.
    TTS_ATTEMPTS = 4
    TTS_DELAYS = (3.0, 7.0, 15.0)

    def warmup(self, sleep: Callable[[float], None] | None = None) -> None:
        """Réveille le container auto-hébergé pendant que le run tourne.

        Lancé dans un fil daemon par `cli.build_service` au démarrage du profil : le
        scoring et les résumés démarrent aussitôt, et quand la synthèse arrive des
        minutes plus tard, le cold start est déjà payé et le moteur chaud. La sonde
        est un GET `/health` sans clé — publique côté serveur — bornée par
        `WARMUP_TIMEOUT`, et ses reprises sont plus patientes que celles d'un appel :
        le but est d'absorber un cold start, pas de rendre la main vite. Un échec
        réseau au bout des tentatives ne fait pas échouer le run : il se journalise,
        et la synthèse portera ses propres reprises.

        `sleep` est injecté comme dans `http.retry` : c'est ce qui laisse un test
        remplacer l'attente sans patcher `time` ni dormir.
        """
        console.detail(
            f"{self.label} : pré-chauffage de {self._settings.base_url}{self.HEALTH_PATH}"
        )
        requete = urllib.request.Request(f"{self._settings.base_url}{self.HEALTH_PATH}")

        def _sonde() -> bytes:
            with urllib.request.urlopen(requete, timeout=self.WARMUP_TIMEOUT) as response:
                return response.read()

        try:
            http.retry(
                _sonde,
                f"{self.label} pré-chauffage",
                attempts=self.WARMUP_ATTEMPTS,
                sleep=sleep,
            )
        except OSError as exc:
            logger.warning("%s pré-chauffage impossible : %s", self.label, exc)
            console.detail(f"{self.label} : pré-chauffage impossible ({exc}), la synthèse réessaiera")

    def _post(self, path: str, payload: dict, label: str) -> bytes:
        """POST JSON avec la clé dans `X-API-Key`, pas dans `Authorization`.

        Le serveur tts-engine attend `X-API-Key` (voir `tts-engine/server.py`).
        Comme `requires_api_key` vaut `true`, ce provider n'est construit que
        si `POCKETTTS_API_KEY` est définie — le header est donc toujours envoyé.
        """
        headers = {"Content-Type": "application/json"}
        if self._settings.api_key:
            headers["X-API-Key"] = self._settings.api_key

        request = urllib.request.Request(
            f"{self._settings.base_url}{path}",
            data=json.dumps(payload).encode(),
            headers=headers,
        )

        def _envoyer() -> bytes:
            with urllib.request.urlopen(request) as response:
                return response.read()

        try:
            return http.retry(
                _envoyer,
                f"{self.label} {label}",
                attempts=self.TTS_ATTEMPTS,
                delays=self.TTS_DELAYS,
            )
        except urllib.error.HTTPError as exc:
            corps = exc.read().decode("utf-8", errors="replace")
            from rssresume.llm.base import LLMError
            # L'URL figure dans l'erreur : c'est ce qui distingue, dans les logs,
            # un mauvais routage (mauvaise base_url) d'un serveur qui ne répond pas.
            raise LLMError(
                f"{self.label} {label} : {exc.code} {corps} ({self._settings.base_url})"
            ) from exc
