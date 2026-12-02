# Patch BL-021 — Durcissement SSRF de `freshrss-af-readability`

L'extension `Niehztog/freshrss-af-readability` (installée par BL-020) fait, dans
`vendor/readability.php`, un cURL vers l'URL de l'article avec
`CURLOPT_FOLLOWLOCATION` et sans aucune restriction : un flux hostile peut donc
faire lire par le serveur FreshRSS des URL internes (`127.0.0.1`,
`169.254.169.254`, réseau privé…) ou des protocoles dangereux (`file://`,
`gopher://`), la réponse étant ensuite stockée comme contenu d'article — canal
d'exfiltration (SSRF).

## Contenu

| Fichier | Rôle |
|---|---|
| `ssrf_fetch.php` | Code PHP durci à injecter dans le vendor (protocoles http/https uniquement, DNS résolu et filtré avant chaque requête, plages privées/réservées refusées, redirections suivies manuellement et revalidées à chaque saut). |
| `replay_patch.php` | Script **rejouable et idempotent** qui applique le patch sur `vendor/readability.php` de l'extension (remplace le corps de `extractContent()`, injecte les helpers, sauvegarde en `.bak-bl021`). |
| `test_ssrf.php` | Tests d'acceptation automatisables localement. |

## Application (une fois)

Sur le serveur FreshRSS (ou dans le conteneur) :

```bash
# adapter le chemin selon l'installation
php replay_patch.php /var/www/FreshRSS/extensions/af-readability/vendor/readability.php
# ou en conteneur :
docker compose exec freshrss php /chemin/vers/replay_patch.php \
  /var/www/FreshRSS/extensions/af-readability/vendor/readability.php
```

## Rejouer après une mise à jour

Toute mise à jour de l'extension (re-téléchargement, `composer update`) remet
le vendor d'origine : **relancer la même commande** `replay_patch.php`. Le script
détecte le patch déjà présent et ne fait rien sinon (idempotent). En cas de
`function extractContent` introuvable ou de structure changée, le script s'arrête
avec un message : mettre à jour `ssrf_fetch.php`/`replay_patch.php` à la main.

## Tests d'acceptation (BL-021)

- [ ] `php test_ssrf.php` → exit 0 : `127.0.0.1`, `169.254.169.254`, `10/8`,
      `172.16/12`, `192.168/16`, `[::1]`, `localhost`, `file://`, `gopher://` tous refusés ;
- [ ] test manuel : un article dont l'URL redirige (301/302) vers
      `http://127.0.0.1/` ou `http://169.254.169.254/` est refusé (revalidation à chaque saut) ;
- [ ] ce patch + cette marche à suivre sont consignés dans le dépôt (ce dossier).

## SBOM

Le vendor de l'extension (`readability.php`, `masterminds/html5`, `league/uri`)
est déclaré dans `sbom/freshrss-af-readability.cdx.json` (versions exactes à
relever depuis le `composer.lock` de l'extension à chaque mise à jour).
