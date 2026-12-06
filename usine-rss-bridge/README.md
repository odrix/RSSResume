# usine-rss-bridge

Micro-service « pont » qui récupère le flux RSS de L'Usine Digitale
(`https://www.usine-digitale.fr/arc/outboundfeeds/rss/`, protégé par un antibot
type DataDome qui renvoie 403 à tout client non-navigateur) avec un Chromium
headless (Playwright), met le XML en cache, et le re-sert en HTTP sur le réseau
Docker interne pour que FreshRSS s'y abonne. FreshRSS ne parle plus jamais au
site bloquant.

## Principes de sécurité

- L'URL servie est protégée par un token secret : `/{TOKEN}/{FEED_FILE}`.
- Le serveur ne sert **que** le flux et l'endpoint `/{TOKEN}/status` ; 404 partout ailleurs.
- Aucun port publié par défaut : le pont n'est joignable que depuis le réseau Docker
  partagé avec FreshRSS.
- Le token ne doit jamais être commité : `.env` est dans `.gitignore`.

## Déploiement sur Dokploy (VPS)

### 1. Créer le `.env` sur le VPS (manuel, hors git)

Dans le dossier `usine-rss-bridge/` déployé sur le VPS :

```bash
cp .env.example .env
TOKEN=$(openssl rand -hex 24)   # token long et aléatoire
sed -i "s/^TOKEN=.*/TOKEN=$TOKEN/" .env
```

Conserver ce token : il figurera dans l'URL du flux côté FreshRSS.

### 2. Déployer le service

Dans Dokploy, créer une application de type **Compose** pointant sur ce dossier
(ou déployer via `docker compose up -d --build` directement sur le VPS).
En production, le compose référence l'image `ghcr.io/odrix/usine-rss-bridge:latest`
poussée par la CI : le webhook Dokploy redéploie donc la nouvelle version sans
étape manuelle.

Vérification :

```bash
docker compose up -d --build
docker logs -f usine-rss-bridge          # logs horodatés sur stdout
docker inspect --format='{{.State.Health.Status}}' usine-rss-bridge   # → healthy
```

### 3. Raccorder au réseau Docker de FreshRSS

Le pont doit être joignable par le conteneur FreshRSS. Repérer le réseau de
l'application FreshRSS dans Dokploy, puis :

```bash
docker network connect <reseau_freshrss> usine-rss-bridge
```

Pour rendre la connexion persistante au redémarrage, ajouter dans le compose de
l'application FreshRSS (ou via Dokploy) :

```yaml
networks:
  <reseau_freshrss>:
    external: true
```

et rattacher `usine-rss-bridge` à ce réseau externe.

### 4. Abonner FreshRSS au flux ponté

Dans FreshRSS, ajouter un flux de type **RSS/Atom** avec l'URL :

```
http://usine-rss-bridge:8080/{TOKEN}/usine-digitale.xml
```

(champs XPath vides). Les articles du site remontent alors dans FreshRSS.

## Endpoints

| URL | Rôle |
|---|---|
| `/{TOKEN}/{FEED_FILE}` | Dernier XML RSS valide en cache (503 tant qu'aucun succès) |
| `/{TOKEN}/status` | JSON : `last_success`, `last_attempt`, `last_error`, `fetches_ok`, `cache_age_seconds` |
| tout le reste | 404 |

Exemple de statut :

```bash
curl -s http://usine-rss-bridge:8080/$TOKEN/status | python -m json.tool
```

## Exposition publique optionnelle (déconseillée)

Par défaut aucun port n'est publié. Pour un test manuel depuis le VPS :

```bash
docker compose -f docker-compose.yml -f docker-compose.exposed.yml --profile exposed up -d
# puis : curl http://127.0.0.1:8300/$TOKEN/status
```

⚠️ Avec le profil `exposed`, le flux est joignable depuis l'extérieur : le contenu
est public mais l'URL reste secrète (token). Recommandé : pare-feu sur le port 8300
(`ufw deny 8300`) ou liaison sur `127.0.0.1` uniquement.

## CI / redéploiement automatique

Le workflow `.github/workflows/usine-rss-bridge.yml` se déclenche sur tout push
sur `main` touchant `usine-rss-bridge/**` : il build l'image, la pousse sur
`ghcr.io/odrix/usine-rss-bridge` (tags `latest` + SHA court), puis appelle le
webhook de déploiement Dokploy stocké dans le secret `DOKPLOY_WEBHOOK_URL`
(`curl -X POST`). Aucune intervention manuelle.

## Variables d'environnement

Voir `.env.example` : `FEED_URL`, `TOKEN`, `FEED_FILE`, `INTERVAL` (défaut 1800), `TZ`.
