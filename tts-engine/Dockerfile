# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# tts-engine — Scaleway Serverless Container
#
# Pourquoi python:3.11-slim et pas alpine comme RSSResume ?
#   pocket-tts dépend de torch, scipy, numpy, tokenizers… qui ont des extensions
#   natives compilées pour glibc (manylinux). Alpine utilise musl libc, et ces
#   wheels n'existent pas pour musl. RSSResume n'a que la stdlib + tzdata, donc
#   Alpine lui suffit ; pas nous.
#
# Taille de l'image : cible ≤ 2 Go, car en scale-to-zero chaque réveil sur un
# nœud froid re-télécharge l'image depuis le registry — au-delà de ~300 s de
# pull, l'activateur Scaleway rend un 504 au client avant que le container
# ne démarre. Trois leviers appliqués ici :
#   1. torch CPU-only (index pytorch) au lieu du build CUDA par défaut,
#      qui embarquait 14 paquets nvidia-* (~6 Go installés) ;
#   2. pas de ffmpeg : la conversion MP3 se fait par lameenc (wheel qui
#      embarque libmp3lame), ffmpeg et ses codecs pesaient ~500 Mo ;
#   3. l'utilisateur tts est créé AVANT les téléchargements de poids et les
#      poids sont écrits directement en tts : un `chown -R` final dupliquait
#      les ~700 Mo de /app/models dans une couche supplémentaire.
#
# Les poids du modèle sont téléchargeables AU BUILD dans /app/models, et HF_HOME
# est positionné dessus : au cold start Scaleway, aucun téléchargement réseau,
# le modèle charge depuis le disque local de l'image (~30 s au lieu de 2 min).
#
# Build local :
#   docker build -t tts-engine .
#
# Push vers Scaleway Container Registry :
#   docker tag tts-engine rg.fr-par.scw.cloud/<namespace>/tts-engine:latest
#   docker push rg.fr-par.scw.cloud/<namespace>/tts-engine:latest
#
# Déploiement Serverless Container (CLI Scaleway) :
#   scw container container create \
#     name=tts-engine \
#     namespace-id=<namespace-id> \
#     image-uri=rg.fr-par.scw.cloud/<namespace>/tts-engine:latest \
#     port=8080 \
#     memory=4096 \
#     min-scale=0 max-scale=1 \
#     timeout=300 \
#     environment-variables TTS_API_KEY=<votre-secret>
# ---------------------------------------------------------------------------

FROM python:3.11-slim

# libsndfile : décodage des fichiers audio de référence (voice cloning).
# git        : requis par huggingface_hub pour résoudre les réfs hf:// avec hash.
# PAS de ffmpeg : voir note de tête, la conversion MP3 passe par lameenc.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libsndfile1 \
        git \
    && rm -rf /var/lib/apt/lists/*

# Créé tôt : les poids seront écrits directement en tts (voir plus bas), ce qui
# évite un `chown -R` final qui dupliquerait /app/models dans une nouvelle couche.
RUN useradd -m -u 10001 tts

WORKDIR /app
RUN chown tts:tts /app

# Dépendances Python d'abord : elles changent rarement, le cache Docker est préservé.
COPY requirements.txt .

# torch CPU-only d'abord : pip verra ensuite torch déjà satisfait dans
# requirements.txt et ne tirera pas le build CUDA par défaut.
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements.txt

# Code du serveur, normalisation du texte, registre des voix nommées.
# La config pocket-tts est built-in (language="french"), plus besoin de copier
# un fichier YAML custom.
# voices.json déclare les voix embarquées, chacune avec SA température :
#   - louise  = v10177_10625 (CML-TTS fr, CC BY 4.0), voix femme en essai,
#     temp 0.3 — voix par défaut du container :
#   - henri   = v928_486 (CML-TTS fr, CC BY 4.0), voix homme retenue après
#     les 90 essais mesurés (test_audio/SYNTHESE.md), temp 0.5 ;
#   - estelle = voix prédéfinie du catalogue pocket-tts (french), temp 0.3.
# L'appelant choisit la voix à chaque requête (champ « voice » du JSON).
# normalisation.py + lexique.json : nombres/dates/unités en toutes lettres
# (règles sans LLM) ; le lexique est extensible sans rebuild via
# TTS_LEXICON_URL / TTS_LEXICON_JSON (voir normalisation.py).
COPY --chown=tts:tts server.py normalisation.py lexique.json voices.json valider_voix.py .
COPY --chown=tts:tts voix_retenue_v928_486.safetensors voix_v10177_10625.safetensors .

# ---------------------------------------------------------------------------
# Pré-téléchargement des poids du modèle DANS l'image + validation de TOUTES
# les voix du registre.
#
# On utilise language="french" (config built-in de pocket-tts, modèle distillé
# retenu dans test_audio/SYNTHESE.md) : c'est le modèle avec lequel les états
# de voix safetensors de louise (v10177_10625) et henri (v928_486) ont été
# exportés et testés.
#
# HF_HOME est positionné sur /app/models : huggingface_hub y déposera les poids
# et la voix prédéfinie « estelle » (résolue en hf://…/estelle.safetensors),
# et au runtime il les relira depuis le même chemin. Ainsi le cold start
# Scaleway ne dépend d'aucun accès réseau sortant.
#
# valider_voix.py échoue le build si une voix ne se charge pas : un état
# exporté avec un autre modèle (ex. french_24l) donnerait de l'audio
# incohérent, et l'erreur doit sauter au build plutôt qu'au premier appel.
#
# Exécuté en tts (USER plus bas) : les fichiers sont écrits avec le bon
# propriétaire du premier coup, sans couche de chown.
# ---------------------------------------------------------------------------
ENV HF_HOME=/app/models
USER tts
RUN python valider_voix.py

# La voix par défaut et les températures viennent de voices.json (champ
# « defaut » et « temperature » par voix) ; TTS_DEFAULT_VOICE / TTS_VOICES_JSON
# permettent de les surcharger sans rebuild.
ENV TTS_LANGUAGE=french \
    TTS_SAMPLER_DECODE_STEPS=1 \
    TTS_HOST=0.0.0.0 \
    TTS_PORT=8080 \
    HF_HOME=/app/models \
    PYTHONUNBUFFERED=1

EXPOSE 8080

# Scaleway Serverless Containers attend une application HTTP sur le port déclaré.
# Un seul worker : le modèle pocket-tts est lourd en RAM, le multiplier inutile.
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
