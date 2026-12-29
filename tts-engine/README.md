# tts-engine — Moteur TTS pocket-tts pour RSSResume

Serveur HTTP de synthèse vocale basé sur [pocket-tts](https://github.com/kyutai-labs/pocket-tts)
(kyutai-labs), packagé pour tourner en **Scaleway Serverless Container** ou en local pour les tests.

Le serveur expose un endpoint `POST /audio/speech` compatible avec le contrat
`LLMProvider` de RSSResume : il reçoit du JSON et renvoie directement les octets
audio MP3 (conversion WAV→MP3 par lameenc côté serveur).

> **Déploiement et exploitation** : voir **[EXPLOITATION.md](EXPLOITATION.md)** pour le
> guide complet (déploiement Scaleway, mise à jour, supervision, coûts, checklist).

## Fichiers

| Fichier | Rôle |
|---|---|
| `server.py` | Serveur FastAPI qui wrappe pocket-tts, avec auth par clé API et conversion MP3 |
| `french_24l.yml` | Configuration du modèle pocket-tts français (24 kHz) |
| `requirements.txt` | Dépendances Python |
| `Dockerfile` | Image pour Scaleway Serverless Container (poids pré-téléchargés) |
| `.dockerignore` | Exclusions du build Docker |
| `test_local.py` | Script de test local (sans Docker) |
| `README.md` | Ce fichier — présentation et test local |
| `EXPLOITATION.md` | Guide de déploiement Scaleway, mise à jour, supervision |

## Test en local (sans Docker)

### Prérequis

```bash
cd tts-engine
pip install -r requirements.txt
```

> **Note** : pocket-tts télécharge les poids du modèle (~100M paramètres) depuis
> Hugging Face au premier lancement. Comptez quelques minutes et plusieurs centaines
> de Mo. En container Docker, les poids sont pré-téléchargés au build (voir Dockerfile).

### Option A : script de test tout-en-un

```bash
python test_local.py "Bonjour, ceci est un test de synthèse vocale en français."
# → produit test_output.wav
```

Le script démarre le serveur, attend que le modèle soit chargé, envoie la requête,
sauvegarde le WAV, puis arrête le serveur.

### Option B : serveur + requêtes manuelles

```bash
# Terminal 1 : démarrer le serveur
python server.py
# → écoute sur http://localhost:8080

# Terminal 2 : tester avec curl
curl -X POST http://localhost:8080/audio/speech \
  -H "Content-Type: application/json" \
  -d '{"input": "Bonjour, ceci est un test."}' \
  --output test.wav

# Vérifier que le serveur tourne et que le modèle est chargé
curl http://localhost:8080/health
# → {"status":"ok","engine":"pocket-tts","model_loaded":true,"auth_required":false}
```

### Variables d'environnement

| Variable | Défaut | Description |
|---|---|---|
| `TTS_CONFIG_PATH` | `french_24l.yml` | Chemin vers la config YAML pocket-tts |
| `TTS_VOICE_PATH` | voix kyutai par défaut | Fichier audio de référence pour le voice cloning (chemin local ou `hf://…`) |
| `TTS_API_KEY` | _(vide)_ | Clé secrète exigée dans le header `X-API-Key`. Vide = pas d'auth (local uniquement) |
| `TTS_HOST` | `0.0.0.0` | Interface d'écoute |
| `TTS_PORT` | `8080` | Port d'écoute |
| `HF_HOME` | `~/.cache/huggingface` | Cache HuggingFace. En container : `/app/models` (poids dans l'image) |

### Utiliser votre propre voix

Enregistrez 5 à 30 secondes de parole claire, puis :

```bash
TTS_VOICE_PATH=/chemin/vers/ma_voix.wav python server.py
```

### Tester avec authentification

```bash
# Générer une clé
python -c "import secrets; print(secrets.token_urlsafe(32))"

# Démarrer le serveur avec auth
TTS_API_KEY=ma-cle-secrete python server.py

# Tester avec la clé
curl -X POST http://localhost:8080/audio/speech \
  -H "Content-Type: application/json" \
  -H "X-API-Key: ma-cle-secrete" \
  -d '{"input": "Bonjour."}' \
  --output test.wav

# Sans la clé → 403 Forbidden
curl -X POST http://localhost:8080/audio/speech \
  -H "Content-Type: application/json" \
  -d '{"input": "Bonjour."}'
```

## Déploiement sur Scaleway Serverless Container

### Pourquoi python:3.11-slim et pas alpine ?

pocket-tts dépend de `torch`, `scipy`, `numpy`, `tokenizers`… qui ont des extensions
natives compilées pour **glibc** (manylinux). Alpine utilise **musl libc**, et ces
wheels n'existent pas pour musl. RSSResume n'a que la stdlib + tzdata, donc Alpine
lui suffit ; pas nous.

### Les poids du modèle sont dans l'image

Le Dockerfile télécharge les poids **au build** dans `/app/models` (via `HF_HOME`).
Au cold start Scaleway, le modèle charge depuis le disque local — aucun accès réseau
requis, ~30 s au lieu de 2 min. C'est critique en serverless où le container peut
être dépourvu de connectivité sortante à son réveil.

### 1. Build et push de l'image

```bash
cd tts-engine

# Build (télécharge les poids du modèle, ~500 Mo, prévoyez quelques minutes)
docker build -t tts-engine .

# Tag pour le registry Scaleway (remplacer <namespace> par le vôtre)
docker tag tts-engine rg.fr-par.scw.cloud/<namespace>/tts-engine:latest

# Login au registry Scaleway
docker login rg.fr-par.scw.cloud -u nologin -p <secret-key>

# Push
docker push rg.fr-par.scw.cloud/<namespace>/tts-engine:latest
```

### 2. Créer le container serverless

Avec la CLI Scaleway :

```bash
# Générer d'abord une clé secrète partagée
python -c "import secrets; print(secrets.token_urlsafe(32))"

scw container container create \
  name=tts-engine \
  namespace-id=<votre-namespace-id> \
  image-uri=rg.fr-par.scw.cloud/<namespace>/tts-engine:latest \
  port=8080 \
  memory=4096 \
  min-scale=0 \
  max-scale=1 \
  timeout=300 \
  cpu=1000 \
  environment-variables "TTS_API_KEY=<votre-cle-secrete>"
```

Ou via la console : [console.scaleway.com/containers](https://console.scaleway.com/containers)

**Paramètres recommandés :**

| Paramètre | Valeur | Pourquoi |
|---|---|---|
| Memory | 4096 MB | pocket-tts + torch ont besoin de ~2-3 Go |
| min-scale | 0 | Facturation à l'usage, le container s'éteint sans trafic |
| max-scale | 1 | Une seule instance suffit pour un usage personnel |
| timeout | 300 s | Le cold start (chargement modèle depuis l'image) prend ~30 s |
| port | 8080 | Port exposé par le serveur |
| `TTS_API_KEY` | _votre secret_ | **Obligatoire en production** — sans lui, le endpoint est public |

### 3. Sécurité : la clé API partagee

Le serveur exige le header `X-API-Key` sur `POST /audio/speech` quand `TTS_API_KEY`
est défini. Côté RSSResume, la même valeur va dans `POCKETTTS_API_KEY`.

```
Scaleway (container)                    RSSResume (Dokploy/local)
┌─────────────────────┐                ┌─────────────────────┐
│ TTS_API_KEY=abc123  │◄── X-API-Key ──│ POCKETTTS_API_KEY=   │
│                     │   abc123       │   abc123            │
└─────────────────────┘                └─────────────────────┘
```

> **Note** : `/health` reste accessible sans auth — c'est nécessaire pour que
> l'orchestrateur Scaleway puisse sonder le container.

### 4. Configurer le voice cloning (optionnel)

Pour utiliser votre propre voix, ajoutez une variable d'environnement au container :

```
TTS_VOICE_PATH=hf://votre-username/vos-voix/ma_voix.wav
```

### 5. Récupérer l'URL du container

Une fois déployé, Scaleway donne une URL du type :
```
https://tts-engine-<namespace>.fr-par.scw.cloud
```

### 6. Configurer RSSResume

Dans `.env.local` (ou le fichier d'environnement de production) :

```bash
# La même clé que TTS_API_KEY côté Scaleway
POCKETTTS_API_KEY=<votre-cle-secrete>

# Router le profil « adrib » vers pocket-tts, les autres restent sur Mistral
RSSRESUME_TTS_PROVIDER_MAP=adrib:pockettts

# Pointer pockettts vers l'URL Scaleway (via un fichier de surcharge)
RSSRESUME_PROVIDERS_FILE=providers.production.json
```

Et dans `providers.production.json` :

```json
{
  "pockettts": {
    "base_url": "https://tts-engine-<namespace>.fr-par.scw.cloud"
  }
}
```

## Cycle de vie en serverless (min-scale=0)

```
┌─────────┐    1re requête    ┌──────────────┐    synthèse    ┌─────────────┐
│  0 €    │ ────────────────► │ Cold start   │ ──────────────► │ Container   │
│ endormi │                   │ (~30 s, poids│                 │ actif       │
│         │                   │  dans image) │                 │ (facturé)   │
└─────────┘                   └──────────────┘                 └──────┬──────┘
       ▲                                                              │
       │                  après ~5 min sans trafic                    │
       └──────────────────────────────────────────────────────────────┘
```

Pour un usage « 1-2 h par jour » (quelques synthèses le matin), vous ne payez que
les minutes de synthèse réelle. Le reste du temps, le container est éteint.

## Intégration dans RSSResume

Le provider `pockettts` est déclaré dans `rssresume/llm/providers.json` avec
`requires_api_key: false` (l'URL suffit pour être « configuré » ; la clé API est
optionnelle et lue dans `POCKETTTS_API_KEY`).

Le routage par profil se fait via `RSSRESUME_TTS_PROVIDER_MAP` :

```
RSSRESUME_TTS_PROVIDER_MAP=adrib:pockettts
```

- Le profil `adrib` → synthesis via pocket-tts (votre container Scaleway)
- Tous les autres profils → synthesis via Mistral (inchangé)

Le choix est fait dans `cli.py` au moment de construire le `DigestService`, via
`llm.for_action(providers.TTS, username=config.username)`.

## Dépannage

### Le container Scaleway timeout au démarrage

Les poids sont dans l'image, le cold start devrait prendre ~30 s. Si ça timeout :
- Vérifiez que le build a bien pré-téléchargé les poids (`docker build` affiche
  « Modèle pré-téléchargé dans /app/models »)
- Augmentez le `timeout` à 600 s
- Vérifiez les logs du container dans la console Scaleway

### Erreur `403 Forbidden` sur `/audio/speech`

- `TTS_API_KEY` est défini côté Scaleway mais `POCKETTTS_API_KEY` est vide ou
  différent côté RSSResume
- Vérifiez que les deux valeurs sont identiques

### Erreur `Out of memory`

Augmentez la mémoire du container à 8192 MB. pocket-tts avec torch peut être
gourmand au chargement.

### La synthèse est lente

pocket-tts tourne sur CPU. Comptez environ 1-3 secondes d'audio généré par seconde
de calcul. Pour un digest de 2 minutes, attendez 1-2 minutes de synthèse. C'est le
compromis du serverless CPU.

### Le son est de mauvaise qualité

- Vérifiez que `TTS_VOICE_PATH` pointe vers un enregistrement de bonne qualité
- Essayez d'augmenter `--sampler-decode-steps` dans la config pocket-tts
- Le modèle `french_24l` est un modèle lightweight ; pour plus de qualité, il
  faudrait un modèle plus gros (non supporté par pocket-tts)
