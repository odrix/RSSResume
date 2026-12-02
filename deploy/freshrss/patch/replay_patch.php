<?php
/**
 * BL-021 — Rejoue le patch SSRF sur le vendor de freshrss-af-readability.
 *
 * Usage :
 *   php replay_patch.php /chemin/vers/freshrss/data/extensions/freshrss-af-readability/vendor/readability.php
 *
 * Effet : remplace le corps de `function extractContent(...)` par un appel à
 * `af_ssrf_fetch()` et injecte les helpers SSRF (ssrf_fetch.php, situé à côté
 * de ce script). Sauvegarde l'original en `<cible>.bak-bl021`.
 * Idempotent : ne fait rien si le marqueur AF_SSRF_PATCH est déjà présent.
 *
 * À rejouer après chaque mise à jour de l'extension (composer update, etc.).
 */

if ($argc < 2) {
    fwrite(STDERR, "Usage: php replay_patch.php <vendor/readability.php>\n");
    exit(1);
}
$cible = $argv[1];
if (!is_file($cible)) {
    fwrite(STDERR, "Fichier introuvable: $cible\n");
    exit(1);
}

$src = file_get_contents($cible);
if ($src === false) {
    fwrite(STDERR, "Lecture impossible: $cible\n");
    exit(1);
}
if (strpos($src, 'AF_SSRF_PATCH') !== false) {
    echo "Déjà patché (BL-021 présent), rien à faire.\n";
    exit(0);
}

// 1. Localiser `function extractContent` et la fin de son corps (accolades équilibrées).
$pos = strpos($src, 'function extractContent');
if ($pos === false) {
    fwrite(STDERR, "function extractContent introuvable dans $cible — patch manuel nécessaire, voir README.\n");
    exit(2);
}
$ouv = strpos($src, '{', $pos);
if ($ouv === false) {
    fwrite(STDERR, "Accolade ouvrante introuvable après extractContent.\n");
    exit(2);
}
$prof = 0;
$fin = -1;
$len = strlen($src);
for ($i = $ouv; $i < $len; $i++) {
    $c = $src[$i];
    if ($c === '{') {
        $prof++;
    } elseif ($c === '}') {
        $prof--;
        if ($prof === 0) {
            $fin = $i;
            break;
        }
    }
}
if ($fin === -1) {
    fwrite(STDERR, "Fin de la fonction extractContent introuvable.\n");
    exit(2);
}

// 2. Remplacer le corps par un appel à la version durcie (signature conservée).
$signature = substr($src, $pos, $ouv - $pos);
$nouvelleFonction = $signature . "{ return af_ssrf_fetch(\$url); }";
$src = substr($src, 0, $pos) . $nouvelleFonction . substr($src, $fin + 1);

// 3. Injecter les helpers SSRF à la fin du fichier (déjà dans un bloc <?php).
$helpers = file_get_contents(__DIR__ . '/ssrf_fetch.php');
if ($helpers === false) {
    fwrite(STDERR, 'ssrf_fetch.php introuvable à côté de replay_patch.php' . "\n");
    exit(2);
}
if (strpos($helpers, '<?php') === 0) {
    $helpers = substr($helpers, strlen('<?php'));
}
$src = rtrim($src) . "\n\n" . $helpers . "\n";

// 4. Sauvegarde puis écriture.
if (!copy($cible, $cible . '.bak-bl021')) {
    fwrite(STDERR, "Sauvegarde impossible, abandon.\n");
    exit(2);
}
if (file_put_contents($cible, $src) === false) {
    fwrite(STDERR, "Écriture impossible: $cible\n");
    exit(2);
}
echo "Patch BL-021 appliqué sur $cible (sauvegarde: $cible.bak-bl021)\n";
