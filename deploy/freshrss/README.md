# Déploiement FreshRSS + patch BL-021 (Dokploy)

`docker-compose.yml` ici reprend ton compose Dokploy actuel et ajoute un service
one-shot `af-readability-bootstrap` qui, **à chaque redéploiement** (`up -d`) :

1. télécharge le patch BL-021 depuis `odrix/RSSResume` (branche `main`, dépôt
   public) via `raw.githubusercontent.com` — aucun fichier à monter, le compose
   reste « en dur » dans Dokploy ;
2. installe l'extension `Niehztog/freshrss-af-readability` dans le volume
   `freshssext` si elle n'y est pas (BL-020) ;
3. applique le patch SSRF sur `vendor/readability.php` (idempotent, sauvegarde
   `.bak-bl021`) et joue les tests d'acceptation (`test_ssrf.php`, puis `php -l`).

Le service s'arrête ensuite (`restart: "no"`) ; il apparaîtra « exited » dans
Dokploy, c'est normal.

## Mise en place

1. **Pousser le patch** : commiter `deploy/freshrss/patch/` et `deploy/` sur
   `main` de `odrix/RSSResume` (le bootstrap télécharge depuis `main`).
2. Dans Dokploy, remplacer le compose en dur par celui de
   `deploy/freshrss/docker-compose.yml` et redéployer.
3. Vérifier les logs du service `af-readability-bootstrap` : doit finir par
   `BL-020/BL-021 OK`.

## Activation de l'extension (manuel, une fois — BL-020)

Dans l'UI FreshRSS : Extensions → activer `af_readability`, puis la restreindre
aux flux Next.ink et aux alertes Google (pas globalement : requêtes en série
sur ~60 flux = risque de limitations).

## Mise à jour de l'extension

Si l'extension est mise à jour (UI FreshRSS ou `composer update` dans le volume),
le vendor revient à l'origine : **relancer le bootstrap** — soit en redéployant
la stack dans Dokploy, soit à la main sur le VPS :

```bash
docker compose up af-readability-bootstrap   # rejoué, idempotent
# ou directement dans le conteneur :
docker exec <conteneur-freshrss> php /tmp/af-patch/replay_patch.php \
  /var/www/FreshRSS/extensions/af-readability/vendor/readability.php
```

## Alternative si le repo passait en privé

Si `odrix/RSSResume` devenait privé, `raw.githubusercontent.com` ne servirait
plus le patch : passer le service Dokploy en mode « Compose from Git » pointant
sur ce dépôt (chemin `deploy/freshrss`) et remplacer le téléchargement par un
bind mount `./../deploy/freshrss/patch:/patch:ro`, puis appeler
`php /patch/replay_patch.php ...`.
