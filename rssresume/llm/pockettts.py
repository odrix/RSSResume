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
import urllib.error
import urllib.request

from rssresume.llm.base import LLMProvider
from rssresume.llm.providers import Call, Voice
from rssresume.tools import http


class PocketTTsProvider(LLMProvider):
    """Synthèse vocale via une instance pocket-tts auto-hébergée.

    Le endpoint accepte le même payload qu'OpenAI (`model`, `input`, `voice`,
    `response_format`) et renvoie le fichier audio brut. Le champ `voice` est
    ignoré côté serveur : la voix est configurée par `TTS_VOICE_PATH` dans
    l'environnement du container.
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
        le serveur pocket-tts accepte les deux et les ignore de toute façon,
        la voix étant fixée au démarrage du container.
        """
        return {
            "model": voice.model or "pocket-tts",
            "input": text,
            "voice_id": voice.voice or "default",
            "response_format": voice.audio_format or "wav",
            "stream": False,
        }

    def read_speech(self, raw: bytes) -> bytes:
        """Le corps de la réponse *est* le fichier audio WAV."""
        return raw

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
            return http.retry(_envoyer, f"{self.label} {label}")
        except urllib.error.HTTPError as exc:
            corps = exc.read().decode("utf-8", errors="replace")
            from rssresume.llm.base import LLMError
            raise LLMError(f"{self.label} {label} : {exc.code} {corps}") from exc
