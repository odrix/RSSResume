<?php
/**
 * BL-021 — Rejoue le patch SSRF sur extension.php de freshrss-af-readability (v0.6).
 *
 * Usage :
 *   php replay_patch.php /var/www/FreshRSS/extensions/af-readability/extension.php
 *
 * Effet : dans la méthode extractContent(), remplace le bloc cURL naïf
 * (CURLOPT_FOLLOWLOCATION sans filtrage d'IP) par un appel à af_ssrf_fetch(),
 * et injecte les helpers SSRF (ssrf_fetch.php, à côté de ce script).
 * Le bloc remplacé va de '$ch = curl_init();' à la ligne 'CURLINFO_RESPONSE_CODE'.
 * Sauvegarde l'original en '<cible>.bak-bl021'. Idempotent (marqueur AF_SSRF_PATCH).
 *
 * À rejouer après chaque mise à jour de l'extension.
 */

if ($argc < 2) {
    fwrite(STDERR, "Usage: php replay_patch.php <extension.php>\n");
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

// 1. Localiser le bloc cURL à remplacer : de '$ch = curl_init();' à 'CURLINFO_RESPONSE_CODE'.
$debut = strpos($src, '$ch = curl_init();');
if ($debut === false) {
    fwrite(STDERR, "Marqueur '\$ch = curl_init();' introuvable dans $cible — patch manuel nécessaire, voir README.\n");
    exit(2);
}
$fin = strpos($src, 'CURLINFO_RESPONSE_CODE', $debut);
if ($fin === false) {
    fwrite(STDERR, "Marqueur 'CURLINFO_RESPONSE_CODE' introuvable après le bloc cURL.\n");
    exit(2);
}
// Fin de la ligne contenant le marqueur de fin.
$finLigne = strpos($src, "\n", $fin);
if ($finLigne === false) {
    $finLigne = strlen($src);
}

// 2. Bloc de remplacement (mêmes tabulations que le fichier cible).
$remplacement = <<<'PHP'
		$fetch = af_ssrf_fetch($url);
		if (false === $fetch) {
			return false;
		}
		$url = $fetch['effectiveUrl'] ?: $url;
		$contentType = is_string($fetch['contentType']) ? $fetch['contentType'] : '';
		$httpCode = (int) $fetch['code'];
		$response = $fetch['body'];
PHP;

$src = substr($src, 0, $debut) . $remplacement . substr($src, $finLigne);

// 3. Injecter les helpers SSRF à la fin du fichier (déjà dans un bloc PHP).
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
