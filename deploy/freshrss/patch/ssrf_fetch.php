<?php
/**
 * BL-021 — Durcissement SSRF de l'extension FreshRSS « freshrss-af-readability ».
 *
 * Remplace le fetch cURL naïf de extractContent() (FOLLOWLOCATION, sans filtrage)
 * par un fetch où :
 *  - seuls les protocoles http/https sont autorisés (aussi pour les redirections) ;
 *  - le DNS est résolu avant chaque requête et toute adresse privée/réservée est
 *    refusée (127/8, 10/8, 172.16/12, 192.168/16, 169.254/16, 0/8, 240/4, ::1,
 *    fc00::/7, etc. via FILTER_FLAG_NO_PRIV_RANGE | FILTER_FLAG_NO_RES_RANGE) ;
 *  - les redirections sont suivies manuellement et revalidées à chaque saut.
 *
 * Injecté dans vendor/readability.php par replay_patch.php (idempotent).
 */

if (!defined('AF_SSRF_PATCH')) {
    define('AF_SSRF_PATCH', 'bl-021-ssrf-v1');

    /**
     * Une IP est autorisée si elle est valide et hors plages privées/réservées.
     */
    function af_ssrf_ip_autorisee(string $ip): bool
    {
        if (filter_var($ip, FILTER_VALIDATE_IP) === false) {
            return false;
        }
        return filter_var(
            $ip,
            FILTER_VALIDATE_IP,
            FILTER_FLAG_NO_PRIV_RANGE | FILTER_FLAG_NO_RES_RANGE
        ) !== false;
    }

    /**
     * Résout le DNS de l'hôte et refuse si une adresse résolue est privée/réservée.
     * Accepte aussi un littéral IP (v4 ou v6, crochets retirés).
     */
    function af_ssrf_verifier_hote(string $hote): void
    {
        $hote = trim($hote, '[]');
        if ($hote === '') {
            throw new RuntimeException('SSRF: hôte vide');
        }
        if (filter_var($hote, FILTER_VALIDATE_IP) !== false) {
            $ips = [$hote];
        } else {
            $ips = gethostbynamel($hote);
            if ($ips === false || count($ips) === 0) {
                throw new RuntimeException("SSRF: résolution DNS impossible pour '$hote'");
            }
        }
        foreach ($ips as $ip) {
            if (!af_ssrf_ip_autorisee($ip)) {
                throw new RuntimeException("SSRF: adresse privée/réservée refusée ($ip) pour '$hote'");
            }
        }
    }

    /**
     * Résout une URL de redirection (Location) en URL absolue.
     */
    function af_ssrf_url_absolue(string $base, string $location): string
    {
        if (preg_match('#^https?://#i', $location)) {
            return $location;
        }
        $p = parse_url($base);
        $scheme = $p['scheme'] ?? 'http';
        $host = $p['host'] ?? '';
        $port = isset($p['port']) ? ':' . $p['port'] : '';
        if (strpos($location, '//') === 0) {
            return $scheme . ':' . $location;
        }
        $path = $p['path'] ?? '/';
        if (strpos($location, '/') === 0) {
            return "$scheme://$host$port$location";
        }
        $dir = preg_replace('#/[^/]*$#', '/', $path);
        return "$scheme://$host$port$dir$location";
    }

    /**
     * Fetch HTTP durci : http/https uniquement, DNS filtré avant la requête,
     * redirections suivies manuellement avec revalidation à chaque saut.
     */
    function af_ssrf_fetch(string $url, int $maxRedirections = 5): string
    {
        $courante = $url;
        for ($i = 0; $i <= $maxRedirections; $i++) {
            $p = parse_url($courante);
            $scheme = strtolower($p['scheme'] ?? '');
            if (!in_array($scheme, ['http', 'https'], true)) {
                throw new RuntimeException("SSRF: protocole refusé ('$scheme') pour '$courante'");
            }
            af_ssrf_verifier_hote($p['host'] ?? '');

            $ch = curl_init($courante);
            curl_setopt_array($ch, [
                CURLOPT_RETURNTRANSFER => true,
                CURLOPT_HEADER         => true,
                // Suivi manuel des redirections : chaque saut est revalidé (DNS + plages).
                CURLOPT_FOLLOWLOCATION   => false,
                CURLOPT_PROTOCOLS        => CURLPROTO_HTTP | CURLPROTO_HTTPS,
                CURLOPT_REDIR_PROTOCOLS  => CURLPROTO_HTTP | CURLPROTO_HTTPS,
                CURLOPT_CONNECTTIMEOUT   => 10,
                CURLOPT_TIMEOUT          => 30,
                CURLOPT_ENCODING         => '',
                CURLOPT_USERAGENT        => 'freshrss-af-readability (SSRF-hardened, BL-021)',
            ]);
            $raw = curl_exec($ch);
            if ($raw === false) {
                $err = curl_error($ch);
                curl_close($ch);
                throw new RuntimeException("SSRF: requête échouée vers '$courante' ($err)");
            }
            $code = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
            $headerSize = (int) curl_getinfo($ch, CURLINFO_HEADER_SIZE);
            curl_close($ch);

            $headers = substr($raw, 0, $headerSize);
            $body = substr($raw, $headerSize);

            if (in_array($code, [301, 302, 303, 307, 308], true)) {
                if (!preg_match('/^Location:\s*(.+)$/mi', $headers, $m)) {
                    throw new RuntimeException("SSRF: redirection HTTP $code sans en-tête Location");
                }
                $courante = af_ssrf_url_absolue($courante, trim($m[1]));
                continue; // revalidation DNS/plages au prochain tour
            }
            if ($code >= 400) {
                throw new RuntimeException("SSRF: HTTP $code pour '$courante'");
            }
            return $body;
        }
        throw new RuntimeException("SSRF: plus de $maxRedirections redirections pour '$url'");
    }
}
