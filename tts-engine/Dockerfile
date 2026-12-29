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

# Code du serveur. La config pocket-tts est built-in (language="french_24l"),
# plus besoin de copier un fichier YAML custom.
COPY --chown=tts:tts server.py .

# ---------------------------------------------------------------------------
# Pré-téléchargement des poids du modèle DANS l'image.
#
# On utilise language="french_24l" (config built-in de pocket-tts) plutôt qu'un
# fichier de config custom : c'est ce qui débloque les voix prédéfinies du
# catalogue (« estelle » pour le français). Un config loaded depuis un chemin
# custom est considéré comme « custom weights » et pocket-tts refuse alors
# les voix prédéfinies.
#
# HF_HOME est positionné sur /app/models : huggingface_hub y déposera les poids,
# et au runtime il les relira depuis le même chemin. Ainsi le cold start Scaleway
# ne dépend d'aucun accès réseau sortant.
#
# Exécuté en tts (USER plus bas) : les fichiers sont écrits avec le bon
# propriétaire du premier coup, sans couche de chown.
# ---------------------------------------------------------------------------
ENV HF_HOME=/app/models
USER tts
RUN python -c "\
from pocket_tts import TTSModel; \
m = TTSModel.load_model(language='french_24l'); \
print(f'Modèle pré-téléchargé dans /app/models (sample_rate={m.sample_rate}).') \
"

# Pré-télécharger aussi l'état de la voix prédéfinie « estelle » (français).
# Sans cela, le premier appel devrait le télécharger depuis HF.
RUN python -c "\
from pocket_tts import TTSModel; \
m = TTSModel.load_model(language='french_24l'); \
s = m.get_state_for_audio_prompt('estelle'); \
print('Voix estelle pré-téléchargée.') \
"

ENV TTS_LANGUAGE=french_24l \
    TTS_VOICE=estelle \
    TTS_HOST=0.0.0.0 \
    TTS_PORT=8080 \
    HF_HOME=/app/models \
    PYTHONUNBUFFERED=1

EXPOSE 8080

# Scaleway Serverless Containers attend une application HTTP sur le port déclaré.
# Un seul worker : le modèle pocket-tts est lourd en RAM, le multiplier inutile.
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
