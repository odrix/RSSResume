<?php
/**
 * BL-021 — Tests d'acceptation automatisables localement.
 * Usage : php test_ssrf.php   (exit 0 = tous les cas passent)
 *
 * af_ssrf_fetch() retourne un array en cas de succès, false en cas de refus.
 * La redirection vers une adresse privée se teste en acceptation manuelle
 * (ex. un article dont l'URL redirige vers http://169.254.169.254/), voir README.
 */
require __DIR__ . '/ssrf_fetch.php';

$ok = true;

$casRefuses = [
    'http://127.0.0.1/',
    'http://169.254.169.254/latest/meta-data/',
    'http://10.0.0.5/',
    'http://192.168.1.1/',
    'http://172.16.0.1/',
    'http://[::1]/',
    'http://localhost/',
    'file:///etc/passwd',
    'gopher://127.0.0.1:6379/_INFO',
];
foreach ($casRefuses as $url) {
    if (af_ssrf_fetch($url) === false) {
        echo "OK (refusé): $url\n";
    } else {
        echo "ÉCHEC (accepté à tort): $url\n";
        $ok = false;
    }
}

// Une IP publique littérale doit passer la vérification d'hôte.
try {
    af_ssrf_verifier_hote('8.8.8.8');
    echo "OK (autorisée): 8.8.8.8\n";
} catch (RuntimeException $e) {
    echo "ÉCHEC (refusée à tort): 8.8.8.8 — {$e->getMessage()}\n";
    $ok = false;
}

exit($ok ? 0 : 1);
