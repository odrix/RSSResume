# tts-engine — Moteur TTS pocket-tts pour RSSResume

Serveur HTTP de synthèse vocale basé sur [pocket-tts](https://github.com/kyutai-labs/pocket-tts)
(kyutai-labs), packagé pour tourner en **Scaleway Serverless Container** ou en local pour les tests.

Le serveur expose un endpoint `POST /audio/speech` compatible avec le contrat
`LLMProvider` de RSSResume : il reçoit du JSON et renvoie directement les octets
audio MP3 (conversion WAV→MP3 par lameenc côté serveur).

**Configuration retenue** (après 90 essais mesurés, voir `../test_audio/SYNTHESE.md`) :
modèle `french` (distillé), `sampler-decode-steps 1`. Le serveur embarque un
**registre de voix nommées** (`voices.json`), chacune avec sa température,
et l'appelant **choisit la voix à chaque appel** (champ `voice` du JSON) :

| Voix | Origine | Température |
|---|---|---|
| `louise` (défaut) | v10177_10625 (CML-TTS fr, CC BY 4.0), voix femme en essai | 0.3 |
| `henri` | v928_486 (CML-TTS fr, CC BY 4.0), voix homme retenue des 90 essais | 0.5 |
| `estelle` | voix prédéfinie du catalogue pocket-tts (french) | 0.3 |

Crédit à afficher : « Synthèse vocale : Kyutai Pocket TTS (CC BY 4.0) — voix :
CML-TTS Dataset (CC BY 4.0), via kyutai/tts-voices ».

> **Déploiement et exploitation** : voir **[EXPLOITATION.md](EXPLOITATION.md)** pour le
> guide complet (déploiement Scaleway, mise à jour, supervision, coûts, checklist).

## Fichiers

| Fichier | Rôle |
|---|---|
| `server.py` | Serveur FastAPI qui wrappe pocket-tts, avec auth par clé API et conversion MP3 |
| `normalisation.py` | Normalisation du texte avant synthèse (nombres, dates, unités, lexique) — règles sans LLM |
| `lexique.json` | Dictionnaire de termes et d'unités, extensible sans rebuild (voir plus bas) |
| `voices.json` | Registre des voix nommées (référence + température par voix, voix par défaut), surchargeable sans rebuild via `TTS_VOICES_JSON` |
| `voix_v10177_10625.safetensors` | Voix « louise » : v10177_10625 (CML-TTS fr, CC BY 4.0), exportée en safetensors avec le modèle `french` |
| `voix_retenue_v928_486.safetensors` | Voix « henri » : v928_486 (CML-TTS fr, CC BY 4.0), exportée en safetensors — voir `../test_audio/SYNTHESE.md` |
| `valider_voix.py` | Valide au build (et en local) que toutes les voix du registre se chargent avec le modèle |
| `requirements.txt` | Dépendances Python |
| `Dockerfile` | Image pour Scaleway Serverless Container (poids pré-téléchargés) |
| `.dockerignore` | Exclusions du build Docker |
| `test_local.py` | Script de test local (sans Docker) |
| `test_normalisation.py` | Tests unitaires du normaliseur (`python -m unittest test_normalisation`) |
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
| `TTS_LANGUAGE` | `french` | Langue/modèle pocket-tts (config built-in). `french` = modèle distillé retenu (SYNTHESE.md) |
| `TTS_VOICES_PATH` | `voices.json` | Chemin du registre de voix nommées (JSON : `defaut` + `voix` avec `reference` et `temperature` par voix) |
| `TTS_VOICES_JSON` | _(vide)_ | Registre JSON en ligne, fusionné par-dessus le fichier (modifiable sans rebuild) |
| `TTS_DEFAULT_VOICE` | _(vide)_ | Nom de la voix par défaut, remplace le `defaut` du registre |
| `TTS_VOICE` | `voix_retenue_v928_486.safetensors` | **Historique** : sans registre `voices.json`, voix unique servie sous le nom `default`. Avec un registre, sans effet (sauf repli de température avec `TTS_TEMPERATURE`) |
| `TTS_TEMPERATURE` | `0.5` | Température de repli pour les voix du registre sans `temperature` déclarée, et du mode historique mono-voix. Dans le registre, la température se règle **voix par voix** |
| `TTS_SAMPLER_DECODE_STEPS` | `1` | Steps de décodage passés à `load_model` (4/8 n'apportent rien et coûtent 30-45 % de vitesse) |
| `TTS_NORMALIZE` | `1` | Normalisation du texte avant synthèse (nombres, dates, unités, lexique — voir section dédiée). `0` pour désactiver |
| `TTS_LEXICON_PATH` | `lexique.json` | Chemin du lexique JSON embarqué dans l'image |
| `TTS_LEXICON_URL` | _(vide)_ | URL http(s) d'un lexique JSON téléchargé au démarrage, fusionné par-dessus le fichier |
| `TTS_LEXICON_JSON` | _(vide)_ | Lexique JSON en ligne, fusionné en dernier (le plus prioritaire) |
| `TTS_API_KEY` | _(vide)_ | Clé secrète exigée dans le header `X-API-Key`. Vide = pas d'auth (local uniquement) |
| `TTS_HOST` | `0.0.0.0` | Interface d'écoute |
| `TTS_PORT` | `8080` | Port d'écoute |
| `HF_HOME` | `~/.cache/huggingface` | Cache HuggingFace. En container : `/app/models` (poids dans l'image) |

### Choisir la voix à chaque appel

Toutes les voix du registre sont pré-chargées au démarrage. L'appelant choisit
la voix **par requête**, via le champ `voice` (ou `voice_id`) du JSON ; sans
champ, la voix par défaut du registre est utilisée :

```bash
curl -X POST http://localhost:8080/audio/speech \
  -H "Content-Type: application/json" \
  -d '{"input": "Bonjour, ceci est un test.", "voice": "henri"}' \
  --output test.wav

# Lister les voix disponibles (auth requise, comme /audio/speech) :
curl http://localhost:8080/voices -H "X-API-Key: <cle>"
# /health annonce aussi les voix chargées et la voix par défaut, sans auth.
```

Une voix inconnue renvoie une `400` qui liste les voix disponibles. Chaque voix
a **sa température** (champ `temperature` du registre), appliquée à la
génération — pas besoin de recharger le modèle pour en changer.

### Ajouter ou modifier une voix

Dans `voices.json`, chaque entrée déclare une `reference` (nom prédéfini du
catalogue comme `estelle`, chemin relatif au dossier du serveur, chemin absolu
ou URL vers un `.safetensors` exporté / `.wav` de référence) et sa
`temperature`. Sans rebuild, surchargez le registre par variable d'environnement :

```bash
TTS_VOICES_JSON='{"voix":{"ma_voix":{"reference":"ma_voix.safetensors","temperature":0.3}}}' python server.py
```

Pour une voix exportée depuis un extrait audio :

```bash
pocket-tts export-voice ma_voix.wav ma_voix.safetensors --language french
```

Attention : un état `.safetensors` est lié au modèle avec lequel il a été
exporté — rechargez-le avec le même `TTS_LANGUAGE` (ici `french`). Validez le
registre après modification : `python valider_voix.py` (le build Docker
l'exécute aussi et échoue si une voix ne se charge pas).

### Normalisation du texte (règles, sans LLM)

Avant chaque synthèse, `normalisation.py` réécrit le texte pour pocket-tts.
C'est ce qui avait été fait **à la main** dans les essais
(`../test_audio/texte_normalise.txt`) ; SYNTHESE.md mesure un WER ×8 entre
texte brut (~17 %) et normalisé (~2 %). Trois passes :

1. **lexique « mots »** : termes entiers remplacés (sigles, anglicismes…) ;
2. **identifiants CVE** : « CVE-2026-82329 » → « cé vé euh deux mille vingt-six,
   quatre-vingt-deux mille trois cent vingt-neuf » (règle dédiée, sinon les
   chiffres partaient bruts — mesuré WER 0,6-0,8 sur le corpus output-dl ;
   virgule entre l'année et le numéro, sinon les groupes fusionnent à la
   lecture) ;
   **empreintes SHA** : « SHA-256 » → « cha, deux cent cinquante-six »
   (virgule obligatoire, sinon « cha deux » fusionne en « chaque ») ;
   **courbes crypto** : « P-256 » → « pé deux cent cinquante-six » ;
3. **dates** `JJ/MM/AAAA` (aussi avec `-` ou `.`) → « douze mai deux mille
   vingt-sept » ;
4. **versions à points** : « 2.13.4 » → « deux point treize point quatre »,
   « v18.95.0 » → « vé dix-huit point quatre-vingt-quinze point zéro »
   (chaque composante lue comme un nombre) ;
5. **nombres** → toutes lettres (num2words) : milliers (espaces insécables
   compris), décimales à virgule lues chiffre par chiffre (« 3,55 » →
   « trois virgule cinq cinq »), ordinaux (`1er`, `2e`, `3ème`), signe moins,
   et unité éventuelle (« 50 % » → « cinquante pour cent », « 1 € » →
   « un euro », « 1 h » → « une heure »).

Convention : le **point** sépare des composantes de version (« point »), la
**virgule** marque une décimale (« virgule »).

**Protections** : identifiants hors CVE (`ABC-2026-111497`), plages (`10-15`)
et dates invalides sont laissés tels quels ; un chiffre accolé à une lettre
ou un tiret n'est pas transformé par la passe nombres. La normalisation est
désactivable par `TTS_NORMALIZE=0`, et le texte normalisé est journalisé
(« Texte normalisé : … ») — c'est la première chose à regarder si la
prononciation surprend.

Le lexique embarqué contient les termes validés par mesure sur les corpus
`output-dl` et `output` (synthèse pocket-tts + transcription Whisper, voir
`../test_audio/lexique_candidats*.csv` et `variantes*_lexique.csv`), puis
corrigés à l'écoute par l'utilisateur : CVE, CERT-FR, CNIL, G7, SBOM, ENISA,
S3, AWS, ASCII, NIS2, 25H2, 26H1, Mythos, Fire Ant, ML-KEM, NIST, feedback,
covid-19, IIS, ONLYOFFICE, S3NS, Java4Shell, F5, UI-TARS, 1Password, Quad9,
h2/H2, Jet2, C#, ANSSI, HX, ASP, ASP.NET, .NET, OAuth2, SSO, DB, SQL.
Limites connues : à temp 0.5 l'épellation de petites séquences de lettres
reste instable d'un tirage à l'autre — **IIS, C#, SQL et OAuth2 sont à
réécouter** sur un digest réel (validation Whisper : [lexique_corrections.csv](file:///D:/Projets/RSSResume/test_audio/lexique_corrections.csv)) ;
IIS2Bleed n'a pas trouvé de variante satisfactory.

**Étendre le dictionnaire sans rebuild de l'image** — le lexique fusionne
trois sources, de la moins à la plus prioritaire :

| Source | Variable | Mise à jour |
|---|---|---|
| Fichier embarqué `lexique.json` | `TTS_LEXICON_PATH` | rebuild de l'image |
| URL distante (JSON) | `TTS_LEXICON_URL` | éditer le fichier à l'URL — retéléchargé à chaque démarrage (cold start) |
| JSON en ligne | `TTS_LEXICON_JSON` | `scw container container update` (voir EXPLOITATION.md) — pas de rebuild, juste un redémarrage du container |

Format du JSON (sections optionnelles) :

```json
{
  "mots": { "ML-KEM": "ème-el-ka-eu-ème", "NIST": "niste" },
  "unites": { "%": "pour cent", "€": "euros" }
}
```

- `mots` : termes entiers remplacés (bornes de mot, sensible à la casse) —
  pour les sigles, anglicismes, et identifiants à verbaliser (`covid-19` →
  `covid dix-neuf`) ;
- `unites` : ne s'applique qu'immédiatement après un nombre.

Tests : `python -m unittest test_normalisation` (30 tests, dont la
reproduction exacte du texte normalisé des essais).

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

### 4. Changer de voix (optionnel)

Les voix `louise`, `henri` et `estelle` sont embarquées dans l'image et
sélectionnables à chaque appel (champ `voice`). Pour changer la voix par
défaut ou en ajouter une **sans rebuild**, mettez à jour les variables
d'environnement du container (voir EXPLOITATION.md) :

```
TTS_DEFAULT_VOICE=henri
TTS_VOICES_JSON={"voix":{"ma_voix":{"reference":"hf://votre-username/vos-voix/ma_voix.safetensors","temperature":0.3}}}
```

ou rebuildez l'image avec le fichier dans `tts-engine/` (voir EXPLOITATION.md).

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

- Vérifiez que la voix demandée (champ `voice`, défaut `louise`) est une voix de
  bonne qualité — `GET /voices` liste le registre, `/health` les voix chargées.
  `henri` (v928_486) est la voix retenue après 90 essais mesurés
  (`../test_audio/SYNTHESE.md`), `louise` (v10177_10625) est en essai.
- Vérifiez la température de la voix dans `voices.json` (louise 0.3, henri 0.5,
  estelle 0.3) et que le modèle est bien `french` : un état `.safetensors`
  exporté avec `french` donne de l'audio incohérent avec `french_24l`
- La normalisation du texte est **active par défaut** dans ce serveur
  (`normalisation.py`) : vérifiez `TTS_NORMALIZE=1` et la ligne de log
  « Texte normalisé : … ». En texte brut, le WER passe de ~2 % à ~17 % et
  les chiffres sont lus n'importe comment (SYNTHESE.md). Pour un terme mal
  prononcé, ajoutez-le au lexique (`TTS_LEXICON_JSON`) plutôt que de
  désactiver la normalisation
