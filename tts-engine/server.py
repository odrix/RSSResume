"""Serveur HTTP de synthèse vocale basé sur pocket-tts (kyutai-labs).

Expose un endpoint POST /audio/speech compatible avec le contrat LLMProvider
de RSSResume : le corps de la réponse est directement les octets audio (MP3).

Sécurité : si TTS_API_KEY est défini, chaque requête doit porter le header
X-API-Key avec la même valeur. Sans TTS_API_KEY, le serveur est ouvert (usage
local de test uniquement — ne pas déployer ainsi sur Scaleway).

Usage local (sans container) :
    python server.py

Usage avec uvicorn (production) :
    uvicorn server:app --host 0.0.0.0 --port 8080

Voix nommées :
    Le serveur embarque un registre de voix nommées (voices.json à côté de
    server.py) : chaque voix a une référence (fichier .safetensors/.wav, URL
    ou nom du catalogue pocket-tts comme « estelle ») et SA température.
    Toutes les voix sont pré-chargées au démarrage ; l'appelant choisit la
    voix à CHAQUE appel via le champ « voice » (ou « voice_id ») du JSON :
        {"input": "…", "voice": "louise"}
    Sans champ voice, la voix par défaut du registre est utilisée. GET /voices
    (auth requise) liste les voix disponibles ; /health les annonce aussi.

Variables d'environnement :
    TTS_LANGUAGE    : langue du modèle pocket-tts (défaut : french, le modèle
                      distillé retenu dans test_audio/SYNTHESE.md — french_24l
                      est 4× plus lent sans gain mesuré).
    TTS_VOICES_PATH : chemin du registre de voix JSON (défaut : voices.json à
                      côté de server.py). Format :
                      {"defaut": "louise", "voix": {"louise": {"reference":
                      "voix_v10177_10625.safetensors", "temperature": 0.3}, …}}
    TTS_VOICES_JSON : registre JSON en ligne, fusionné par-dessus le fichier
                      (modifiable par `scw container update
                      environment-variables`, sans rebuild).
    TTS_DEFAULT_VOICE : nom de la voix par défaut, remplace le « defaut » du
                      registre.
    TTS_VOICE       : RECHERCHE HISTORIQUE — sans registre voices.json, voix
                      unique (nom du catalogue, chemin ou URL) servie sous le
                      nom « default ». Avec un registre, seule sert de repli
                      pour les voix sans température déclarée (avec
                      TTS_TEMPERATURE).
    TTS_TEMPERATURE : température de repli (défaut : 0.5) pour les voix du
                      registre qui ne déclarent pas la leur, et pour le mode
                      historique mono-voix. Dans le registre, la température
                      se règle VOIX PAR VOIX (champ « temperature ») : elle
                      est appliquée à chaque génération (attribut temp du
                      modèle, lu au moment de générer — pas besoin de
                      recharger le modèle).
    TTS_SAMPLER_DECODE_STEPS : steps de décodage passés à load_model
                      (défaut : 1 ; 4/8 n'apportent rien et coûtent 30-45 % de
                      vitesse — SYNTHESE.md).
    TTS_NORMALIZE   : normalisation du texte avant synthèse (défaut : 1).
                      Règles déterministes, sans LLM — voir normalisation.py :
                      nombres/dates/ordinaux/unités en toutes lettres, lexique
                      de termes. SYNTHESE.md mesure un WER ×8 en texte brut.
    TTS_LEXICON_PATH : chemin du lexique JSON embarqué (défaut : lexique.json
                      à côté de server.py).
    TTS_LEXICON_URL  : URL http(s) d'un lexique JSON téléchargé au démarrage,
                      fusionné par-dessus le fichier (modifiable sans rebuild).
    TTS_LEXICON_JSON : lexique JSON en ligne, fusionné en dernier (modifiable
                      par `scw container update environment-variables`).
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
import json
import os
import pathlib
import re
import threading
import time
import wave
from contextlib import asynccontextmanager
from dataclasses import dataclass

import numpy as np
from fastapi import FastAPI, HTTPException, Security
from fastapi.responses import Response
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_HERE = pathlib.Path(__file__).parent

# Langue du modèle pocket-tts. « french » (distillé) est le modèle retenu dans
# test_audio/SYNTHESE.md : french_24l est 4× plus lent (0,6× contre 2,6× temps
# réel) sans gain mesuré, et clone très mal les voix hors distribution.
# Les états de voix .safetensors (henri, louise) ont été exportés avec ce
# modèle : il faut charger le même modèle pour les utiliser.
TTS_LANGUAGE = os.getenv("TTS_LANGUAGE", "french")

# température de repli (voix du registre sans température déclarée, mode
# historique mono-voix). Dans le registre shipped, chaque voix déclare la
# sienne : henri 0.5, louise 0.3, estelle 0.3.
TTS_TEMPERATURE = float(os.getenv("TTS_TEMPERATURE", "0.5"))
TTS_SAMPLER_DECODE_STEPS = int(os.getenv("TTS_SAMPLER_DECODE_STEPS", "1"))

# Normalisation du texte avant synthèse (nombres, dates, unités, lexique) —
# règles déterministes sans LLM, voir normalisation.py. Désactivable par
# TTS_NORMALIZE=0 le temps d'un diagnostic.
NORMALISER_ACTIF = os.getenv("TTS_NORMALIZE", "1").strip().lower() not in (
    "0", "false", "non", "no",
)

API_KEY = os.getenv("TTS_API_KEY", "").strip()
HOST = os.getenv("TTS_HOST", "0.0.0.0")
PORT = int(os.getenv("TTS_PORT", "8080"))

# ---------------------------------------------------------------------------
# Registre des voix nommées
# ---------------------------------------------------------------------------

@dataclass
class Voix:
    """Une voix du registre : référence pocket-tts + température + état chargé."""

    reference: str
    temperature: float
    state: object = None  # ModelState pocket-tts, rempli au démarrage


def _charger_registre_voix() -> tuple[str, dict[str, Voix]]:
    """Construit le registre (nom -> Voix) et le nom de la voix par défaut.

    Sources, par priorité décroissante :
      1. TTS_VOICES_JSON (JSON en ligne) fusionné par-dessus
      2. le fichier TTS_VOICES_PATH (défaut : voices.json à côté de server.py)
      3. à défaut de registre, mode historique mono-voix : TTS_VOICE servie
         sous le nom « default » (rétrocompatibilité des anciens containers).
    """
    registre: dict[str, Voix] = {}
    defaut = ""

    chemin = pathlib.Path(os.getenv("TTS_VOICES_PATH", str(_HERE / "voices.json")))
    brut: dict = {}
    if chemin.is_file():
        brut = json.loads(chemin.read_text(encoding="utf-8"))
    en_ligne = os.getenv("TTS_VOICES_JSON", "").strip()
    if en_ligne:
        surcouche = json.loads(en_ligne)
        # Fusion : « defaut » remplacé s'il est présent, « voix » fusionnée
        # nom par nom (une surcouche ne déclare que ce qu'elle change).
        if "defaut" in surcouche:
            brut["defaut"] = surcouche["defaut"]
        brut.setdefault("voix", {}).update(surcouche.get("voix", {}))

    if brut.get("voix"):
        for nom, cfg in brut["voix"].items():
            # Entrée complète (dict reference/temperature) ou simplifiée
            # (chaîne = la référence, température de repli).
            if isinstance(cfg, str):
                cfg = {"reference": cfg}
            reference = cfg.get("reference") or cfg.get("voix") or nom
            temperature = float(cfg.get("temperature", TTS_TEMPERATURE))
            registre[nom.strip().lower()] = Voix(
                reference=str(reference), temperature=temperature
            )
        defaut = str(brut.get("defaut") or "").strip().lower()
    else:
        # Mode historique : une seule voix, pilotée par TTS_VOICE.
        reference = os.getenv("TTS_VOICE", "voix_retenue_v928_486.safetensors")
        registre["default"] = Voix(reference=reference, temperature=TTS_TEMPERATURE)
        defaut = "default"

    # TTS_DEFAULT_VOICE remplace le « defaut » du registre.
    surcharge_defaut = os.getenv("TTS_DEFAULT_VOICE", "").strip().lower()
    if surcharge_defaut:
        defaut = surcharge_defaut

    if defaut not in registre:
        # Voix par défaut inconnue : on prend la première du registre plutôt
        # que de planter le démarrage (un warning dans les logs le signale).
        print(
            f"[tts-engine] Voix par défaut « {defaut} » absente du registre "
            f"({sorted(registre)}) : repli sur « {next(iter(registre))} ».",
            flush=True,
        )
        defaut = next(iter(registre))
    return defaut, registre


DEFAULT_VOICE, _registre = _charger_registre_voix()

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
# Chargement du modèle et des voix : au démarrage (lifespan), pas au premier
# appel.
#
# En container Scaleway, les poids sont déjà dans l'image (HF_HOME=/app/models),
# donc le chargement ne fait aucun accès réseau. Autant le payer au cold start
# plutôt qu'au premier appel utilisateur. Toutes les voix du registre sont
# pré-chargées ici : changer de voix à l'appel ne coûte alors rien.
# ---------------------------------------------------------------------------

_model = None
_voice_state = None  # état de la voix par défaut (rétrocompatibilité)
_voices: dict[str, Voix] = {}
_normaliseur = None

# generate_audio n'est pas thread-safe (doc pocket-tts) et la température se
# règle sur l'instance du modèle : un verrou sérialise température + génération.
_generation_lock = threading.Lock()


def _resoudre_reference_voix(ref: str) -> str:
    """Résout la référence d'une voix pour get_state_for_audio_prompt.

    - URL (hf://, https://…) : laissée telle quelle ;
    - chemin (absolu, ou relatif avec extension audio/.safetensors) : un chemin
      relatif est résolu contre le dossier du serveur ;
    - nom nu sans extension (« estelle ») : voix prédéfinie du catalogue,
      laissée telle quelle.
    """
    if "://" in ref:
        return ref
    chemin = pathlib.Path(ref)
    if chemin.is_absolute():
        return ref
    if chemin.suffix.lower() in (".safetensors", ".wav", ".mp3", ".flac", ".ogg"):
        return str(_HERE / ref)
    return ref


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _model, _voice_state, _voices, _normaliseur
    from pocket_tts import TTSModel

    if NORMALISER_ACTIF:
        from normalisation import normaliseur_depuis_env

        _normaliseur = normaliseur_depuis_env()
        print(
            f"[tts-engine] Normalisation active (lexique : "
            f"{len(_normaliseur.mots)} termes, {len(_normaliseur.unites)} unités).",
            flush=True,
        )

    # Le modèle est chargé avec la température de la voix par défaut ; elle
    # est de toute façon ré-appliquée à chaque génération (voir audio_speech).
    temp_defaut = _registre[DEFAULT_VOICE].temperature
    print(
        f"[tts-engine] Chargement du modèle (langue: {TTS_LANGUAGE}, "
        f"température: {temp_defaut}, steps: {TTS_SAMPLER_DECODE_STEPS}) …",
        flush=True,
    )
    _model = TTSModel.load_model(
        language=TTS_LANGUAGE,
        temp=temp_defaut,
        sampler_decode_steps=TTS_SAMPLER_DECODE_STEPS,
    )
    print(f"[tts-engine] Modèle chargé (sample_rate={_model.sample_rate})", flush=True)

    chargees: dict[str, Voix] = {}
    for nom, voix in _registre.items():
        reference = _resoudre_reference_voix(voix.reference)
        print(
            f"[tts-engine] Chargement de la voix « {nom} » ({voix.reference}, "
            f"temp {voix.temperature}) …",
            flush=True,
        )
        try:
            voix.state = _model.get_state_for_audio_prompt(reference)
        except Exception as exc:
            # Une voix en échec ne doit pas empêcher les autres de servir ;
            # si c'est la voix par défaut, en revanche, le container est
            # inutilisable : on laisse l'exception tuer le démarrage.
            print(f"[tts-engine] Voix « {nom} » en échec : {exc!r}", flush=True)
            if nom == DEFAULT_VOICE:
                raise
            continue
        chargees[nom] = voix
        print(f"[tts-engine] Voix « {nom} » prête.", flush=True)

    _voices = chargees
    _voice_state = _voices[DEFAULT_VOICE].state
    print(
        f"[tts-engine] {len(_voices)} voix disponibles : {sorted(_voices)} "
        f"(défaut : {DEFAULT_VOICE})",
        flush=True,
    )

    yield

    _model = None
    _voice_state = None
    _voices = {}
    _normaliseur = None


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
    « voice » (style OpenAI) et « voice_id » (style Mistral) sélectionnent la
    voix nommée du registre ; sans les deux, la voix par défaut est utilisée.
    """

    input: str
    model: str | None = None
    voice: str | None = None
    voice_id: str | None = None
    response_format: str | None = "mp3"
    stream: bool = False


def _voix_pour(requete: SpeechRequest) -> tuple[str, Voix]:
    """Résout la voix demandée par la requête (défaut si absente)."""
    demandee = (requete.voice or requete.voice_id or "").strip().lower()
    if not demandee:
        return DEFAULT_VOICE, _voices[DEFAULT_VOICE]
    if demandee not in _voices:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Voix « {demandee} » inconnue. Voix disponibles : "
                f"{sorted(_voices)} (défaut : {DEFAULT_VOICE})."
            ),
        )
    return demandee, _voices[demandee]


@app.get("/health")
def health() -> dict:
    """Sonde de vie Scaleway. Pas d'auth : l'orchestrateur doit pouvoir l'appeler."""
    return {
        "status": "ok",
        "engine": "pocket-tts",
        "model_loaded": _model is not None,
        "auth_required": bool(API_KEY),
        "default_voice": DEFAULT_VOICE,
        "voices": sorted(_voices),
    }


@app.get("/voices", dependencies=[Security(verify_api_key)])
def liste_voix() -> dict:
    """Liste les voix nommées disponibles (auth requise, comme /audio/speech)."""
    return {
        "defaut": DEFAULT_VOICE,
        "voix": {
            nom: {
                "reference": voix.reference,
                "temperature": voix.temperature,
                "chargee": voix.state is not None,
            }
            for nom, voix in sorted(_voices.items())
        },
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

    if _model is None or not _voices:
        raise HTTPException(status_code=503, detail="Modèle pas encore chargé.")

    nom_voix, voix = _voix_pour(req)

    # Tracé dès la réception : uvicorn ne journalise l'accès qu'à la completion,
    # donc sans cette ligne impossible de distinguer « la requête n'arrive pas »
    # d'« elle arrive mais la génération dépasse le timeout ».
    debut = time.monotonic()
    print(
        f"[tts-engine] Synthèse demandée : {len(text)} caractères "
        f"(voix « {nom_voix} », temp {voix.temperature})",
        flush=True,
    )

    # Normalisation (nombres, dates, unités, lexique) AVANT le découpage en
    # segments : le compte de tokens du découpage porte sur le texte verbalisé.
    # En cas d'erreur du normaliseur, on synthétise le texte brut plutôt que
    # de faire échouer la requête.
    if _normaliseur is not None:
        try:
            texte_norme = _normaliseur.normaliser(text)
            if texte_norme != text:
                print(f"[tts-engine] Texte normalisé : {texte_norme[:300]}", flush=True)
            text = texte_norme
        except Exception as exc:
            print(f"[tts-engine] Normalisation en échec, texte brut utilisé : {exc}", flush=True)

    # Découpe les segments trop longs pour éviter les mots sautés par pocket-tts.
    text = _raccourcir_les_segments(text)

    try:
        # La température est un attribut de l'instance TTSModel lu au moment
        # de générer (_run_flow_lm passe temp=self.temp) : on la positionne
        # par voix, sous le verrou qui sérialise aussi generate_audio (non
        # thread-safe d'après la doc pocket-tts).
        with _generation_lock:
            _model.temp = voix.temperature
            audio = _model.generate_audio(voix.state, text)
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
        f"{len(audio_data)} octets ({fmt}, voix « {nom_voix} »)",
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
    print(f"[tts-engine] Voix      : {sorted(_registre)} (défaut : {DEFAULT_VOICE})")
    print(f"[tts-engine] Steps     : {TTS_SAMPLER_DECODE_STEPS}")
    print(f"[tts-engine] Normalisation : {'active' if NORMALISER_ACTIF else 'désactivée'}")
    print(f"[tts-engine] Auth      : {'requise' if API_KEY else 'désactivée (local)'}")
    uvicorn.run(app, host=HOST, port=PORT)
