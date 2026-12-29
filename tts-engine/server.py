"""Serveur HTTP de synthèse vocale basé sur pocket-tts (kyutai-labs).

Expose un endpoint POST /audio/speech compatible avec le contrat LLMProvider
de RSSResume : le corps de la réponse est directement les octets audio (WAV).

Sécurité : si TTS_API_KEY est défini, chaque requête doit porter le header
X-API-Key avec la même valeur. Sans TTS_API_KEY, le serveur est ouvert (usage
local de test uniquement — ne pas déployer ainsi sur Scaleway).

Usage local (sans container) :
    python server.py

Usage avec uvicorn (production) :
    uvicorn server:app --host 0.0.0.0 --port 8080

Variables d'environnement :
    TTS_LANGUAGE    : langue du modèle pocket-tts (défaut : french_24l).
                      Doit être une config built-in pour que les voix
                      prédéfinies fonctionnent.
    TTS_VOICE       : nom de la voix prédéfinie du catalogue (défaut : estelle).
                      Voix françaises : estelle (seule voix FR du catalogue).
    TTS_API_KEY     : clé secrète exigée dans le header X-API-Key.
                      Vide = pas d'authentification (local uniquement).
    TTS_PORT        : port d'écoute (défaut : 8080)
    TTS_HOST        : interface d'écoute (défaut : 0.0.0.0)
    HF_HOME         : cache HuggingFace (défaut : ~/.cache/huggingface).
                      En container, positionné sur /app/models pour que les
                      poids pré-téléchargés au build y soient trouvés.
"""

from __future__ import annotations

import io
import os
import pathlib
import re
import time
import wave
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI, HTTPException, Security
from fastapi.responses import Response
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_HERE = pathlib.Path(__file__).parent

# Langue du modèle pocket-tts. Utiliser la config built-in (pas un fichier
# custom) est requis pour que les voix prédéfinies du catalogue fonctionnent.
# Voir : pocket_tts/models/tts_model.py → get_state_for_audio_prompt()
TTS_LANGUAGE = os.getenv("TTS_LANGUAGE", "french_24l")

# Voix prédéfinie du catalogue pocket-tts. Pour le français : « estelle ».
# Autres voix françaises disponibles : aucune autre dans le catalogue par
# défaut (estelle est la seule voix française prédéfinie).
# Pour utiliser une voix custom (voice cloning), il faut les poids
# « with voice cloning » qui nécessitent d'accepter les conditions HF.
TTS_VOICE = os.getenv("TTS_VOICE", "estelle")

API_KEY = os.getenv("TTS_API_KEY", "").strip()
HOST = os.getenv("TTS_HOST", "0.0.0.0")
PORT = int(os.getenv("TTS_PORT", "8080"))

# ---------------------------------------------------------------------------
# Authentification par clé API (header X-API-Key)
# ---------------------------------------------------------------------------

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def verify_api_key(key: str | None = Security(_api_key_header)) -> None:
    """Exige la clé TTS_API_KEY si elle est configurée côté serveur.

    En local (TTS_API_KEY vide), tout passe : c'est fait pour les tests.
    Sur Scaleway, TTS_API_KEY doit être défini, sinon le endpoint est public.
    """
    if not API_KEY:
        return  # Mode ouvert (local uniquement).
    if key != API_KEY:
        raise HTTPException(status_code=403, detail="Clé API absente ou incorrecte.")


# ---------------------------------------------------------------------------
# Chargement du modèle : au démarrage (lifespan), pas au premier appel.
#
# En container Scaleway, les poids sont déjà dans l'image (HF_HOME=/app/models),
# donc le chargement ne fait aucun accès réseau. Autant le payer au cold start
# plutôt qu'au premier appel utilisateur.
# ---------------------------------------------------------------------------

_model = None
_voice_state = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _model, _voice_state
    from pocket_tts import TTSModel

    print(f"[tts-engine] Chargement du modèle (langue: {TTS_LANGUAGE}) …", flush=True)
    _model = TTSModel.load_model(language=TTS_LANGUAGE)
    print(f"[tts-engine] Modèle chargé (sample_rate={_model.sample_rate})", flush=True)

    print(f"[tts-engine] Chargement de la voix prédéfinie « {TTS_VOICE} » …", flush=True)
    _voice_state = _model.get_state_for_audio_prompt(TTS_VOICE)
    print("[tts-engine] Voix prête.", flush=True)

    yield

    _model = None
    _voice_state = None


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

app = FastAPI(
    title="tts-engine",
    description="Synthèse vocale pocket-tts pour RSSResume",
    lifespan=lifespan,
)


class SpeechRequest(BaseModel):
    """Corps de requête accepté par POST /audio/speech.

    On accepte les champs que RSSResume envoie (model, input, voice_id,
    response_format, stream) et on ignore ceux qui ne nous concernent pas.
    """

    input: str
    model: str | None = None
    voice_id: str | None = None
    response_format: str | None = "mp3"
    stream: bool = False


@app.get("/health")
def health() -> dict:
    """Sonde de vie Scaleway. Pas d'auth : l'orchestrateur doit pouvoir l'appeler."""
    return {
        "status": "ok",
        "engine": "pocket-tts",
        "model_loaded": _model is not None,
        "auth_required": bool(API_KEY),
    }


def _wav_bytes(samples: np.ndarray, sample_rate: int) -> bytes:
    """Convertit des échantillons float en WAV 16 bits PCM."""
    samples = np.clip(samples, -1.0, 1.0)
    pcm = (samples * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _wav_to_mp3(wav_data: bytes, sample_rate: int) -> bytes:
    """Convertit un WAV en MP3 via lameenc (libmp3lame embarquée dans la wheel).

    Bitrate 64k mono : largement suffisant pour de la parole, et deux fois
    plus léger que du 128k stéréo pour des pièces jointes email. lameenc
    remplace ffmpeg, qui pesait ~500 Mo dans l'image avec ses codecs.
    """
    import lameenc

    with wave.open(io.BytesIO(wav_data)) as wf:
        pcm = wf.readframes(wf.getnframes())

    encodeur = lameenc.Encoder()
    encodeur.set_bit_rate(64)
    encodeur.set_in_sample_rate(sample_rate)
    encodeur.set_channels(1)
    encodeur.set_quality(2)
    # lameenc rend des bytearray ; Starlette exige des bytes pour le corps.
    return bytes(encodeur.encode(pcm) + encodeur.flush())


# ---------------------------------------------------------------------------
# Découpage des segments trop longs.
#
# pocket-tts génère par chunks de MAX_TOKEN_PER_CHUNK (50) tokens. Son chunker
# sait sous-découper une phrase longue aux virgules, mais un segment qui dépasse
# seul la limite — identifiants CVE qui tokenisent en beaucoup de tokens,
# énumération sans virgule… — déclenche « Chunk has N tokens (max 50),
# generation may skip words » : des mots sont alors réellement omis de l'audio.
# On découpe donc en amont, à la ponctuation faible d'abord puis aux mots, en
# terminant chaque morceau par un point pour que le chunker interne le traite
# comme une phrase à part entière. Le seuil garde une marge sous les 50 tokens
# (le prepare_text_prompt de pocket-tts retire des caractères après nous).
# ---------------------------------------------------------------------------

_SEUIL_TOKENS_SEGMENT = 45
# Les mêmes ponctuations que le sous-découpage interne de pocket-tts (, ; :).
# Surtout pas le tiret : il casserait les identifiants (CVE-2026-111497).
_PONCTUATION_FAIBLE = ",;:"
_PONCTUATION_TERMINALE = ".!?…"


def _nb_tokens(texte: str) -> int:
    """Le compte de tokens du tokenizer du modèle — la même unité que le chunker."""
    return len(_model.flow_lm.conditioner.tokenizer(texte)[0].tolist())


def _decouter_segment(segment: str, seuil: int) -> list[str]:
    """Découpe un segment en morceaux de ≤ seuil tokens, sans couper les mots."""
    if _nb_tokens(segment) <= seuil or len(segment.split()) <= 1:
        # Un mot seul qui dépasse ne se découpe pas : on le laisse tel quel.
        return [segment]
    morceaux = [m for m in re.split(r"(?<=[,;:])\s*", segment) if m.strip()]
    if len(morceaux) == 1:
        # Pas de ponctuation faible : coupe aux mots, en respectant le seuil.
        morceaux, courant = [], ""
        for mot in segment.split():
            proposition = f"{courant} {mot}".strip()
            if courant and _nb_tokens(proposition) > seuil:
                morceaux.append(courant)
                courant = mot
            else:
                courant = proposition
        if courant:
            morceaux.append(courant)
    # Un morceau issu d'une virgule peut encore dépasser (suite de CVE…) : récursif.
    resultat = []
    for m in morceaux:
        resultat.extend(_decouter_segment(m, seuil) if _nb_tokens(m) > seuil else [m])
    return resultat


def _raccourcir_les_segments(text: str) -> str:
    """Réécrit le texte pour qu'aucun segment ne dépasse le seuil de tokens."""
    morceaux = []
    for phrase in re.split(r"(?<=[.!?…])\s+", text.strip()):
        if not phrase.strip():
            continue
        for m in _decouter_segment(phrase, _SEUIL_TOKENS_SEGMENT):
            m = m.strip().rstrip(_PONCTUATION_FAIBLE + " ")
            if m and m[-1] not in _PONCTUATION_TERMINALE:
                m += "."
            if m:
                morceaux.append(m)
    return " ".join(morceaux)


@app.post("/audio/speech", dependencies=[Security(verify_api_key)])
def audio_speech(req: SpeechRequest) -> Response:
    """Synthétise `input` et renvoie les octets audio (MP3 ou WAV selon `response_format`)."""
    text = (req.input or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Le champ 'input' est vide.")

    if _model is None or _voice_state is None:
        raise HTTPException(status_code=503, detail="Modèle pas encore chargé.")

    # Tracé dès la réception : uvicorn ne journalise l'accès qu'à la completion,
    # donc sans cette ligne impossible de distinguer « la requête n'arrive pas »
    # d'« elle arrive mais la génération dépasse le timeout ».
    debut = time.monotonic()
    print(f"[tts-engine] Synthèse demandée : {len(text)} caractères", flush=True)

    # Découpe les segments trop longs pour éviter les mots sautés par pocket-tts.
    text = _raccourcir_les_segments(text)

    try:
        audio = _model.generate_audio(_voice_state, text)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Erreur de synthèse : {exc}") from exc

    # audio est un tenseur numpy/torch ; on le convertit d'abord en WAV PCM.
    samples = audio.numpy() if hasattr(audio, "numpy") else np.asarray(audio)
    wav_data = _wav_bytes(samples, _model.sample_rate)

    fmt = (req.response_format or "mp3").strip().lower()
    if fmt == "mp3":
        try:
            audio_data = _wav_to_mp3(wav_data, _model.sample_rate)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Conversion MP3 impossible : {exc}") from exc
        media_type = "audio/mpeg"
        filename = "speech.mp3"
    elif fmt == "wav":
        audio_data = wav_data
        media_type = "audio/wav"
        filename = "speech.wav"
    else:
        raise HTTPException(
            status_code=400,
            detail=f"Format '{fmt}' non supporté. Acceptés : mp3, wav.",
        )

    print(
        f"[tts-engine] Synthèse terminée en {time.monotonic() - debut:.1f}s : "
        f"{len(audio_data)} octets ({fmt})",
        flush=True,
    )
    return Response(
        content=audio_data,
        media_type=media_type,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Point d'entrée local
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    print(f"[tts-engine] Démarrage sur http://{HOST}:{PORT}")
    print(f"[tts-engine] Langue    : {TTS_LANGUAGE}")
    print(f"[tts-engine] Voix      : {TTS_VOICE}")
    print(f"[tts-engine] Auth      : {'requise' if API_KEY else 'désactivée (local)'}")
    uvicorn.run(app, host=HOST, port=PORT)
