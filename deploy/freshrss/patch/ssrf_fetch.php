<?php
/**
 * BL-021 — Durcissement SSRF de l'extension FreshRSS « af_readability » (v0.6).
 *
 * La v0.6 limite déjà les protocoles à http/https (CURLOPT_PROTOCOLS) mais suit
 * les redirections aveuglément (FOLLOWLOCATION) et ne filtre aucune adresse :
 * un flux hostile peut faire lire par le serveur des URL internes (127.0.0.1,
 * 169.254.169.254, réseau privé…), la réponse étant ensuite traitée comme
 * contenu d'article — canal d'exfiltration (SSRF).
 *
 * Ce fichier fournit af_ssrf_fetch() : http/https uniquement (aussi pour les
 * redirections), DNS résolu et filtré avant chaque requête (plages privées et
 * réservées refusées), redirections suivies manuellement et revalidées à
 * chaque saut. Injecté dans extension.php par replay_patch.php (idempotent).
 */

if (!defined('AF_SSRF_PATCH')) {
    define('AF_SSRF_PATCH', 'bl-021-ssrf-v2');

    function af_ssrf_log(string $message): void
    {
        if (class_exists('Minz_Log')) {
            Minz_Log::warning('af-readability SSRF: ' . $message);
        } else {
            error_log('af-readability SSRF: ' . $message);
        }
    }

    /**
     * Une IP est autorisée si elle est valide et hors plages privées/réservées
     * (127/8, 10/8, 172.16/12, 192.168/16, 169.254/16, 0/8, 240/4, ::1, fc00::/7…).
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
     */
    function af_ssrf_verifier_hote(string $hote): void
    {
        $hote = trim($hote, '[]');
        if ($hote === '') {
            throw new RuntimeException('hôte vide');
        }
        if (filter_var($hote, FILTER_VALIDATE_IP) !== false) {
            $ips = [$hote];
        } else {
            $ips = gethostbynamel($hote);
            if ($ips === false || count($ips) === 0) {
                throw new RuntimeException("résolution DNS impossible pour '$hote'");
            }
        }
        foreach ($ips as $ip) {
            if (!af_ssrf_ip_autorisee($ip)) {
                throw new RuntimeException("adresse privée/réservée refusée ($ip) pour '$hote'");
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
     * Fetch HTTP durci.
     *
     * @return array{body: string, code: int, contentType: string, effectiveUrl: string}|false
     */
    function af_ssrf_fetch(string $url, int $maxRedirections = 5)
    {
        $courante = $url;
        for ($i = 0; $i <= $maxRedirections; $i++) {
            $p = parse_url($courante);
            $scheme = strtolower($p['scheme'] ?? '');
            if (!in_array($scheme, ['http', 'https'], true)) {
                af_ssrf_log("protocole refusé ('$scheme') pour '$courante'");
                return false;
            }
            try {
                af_ssrf_verifier_hote($p['host'] ?? '');
            } catch (RuntimeException $e) {
                af_ssrf_log($e->getMessage() . " — '$courante'");
                return false;
            }

            $ch = curl_init($courante);
            if (false === $ch) {
                return false;
            }
            curl_setopt($ch, CURLOPT_RETURNTRANSFER, true);
            curl_setopt($ch, CURLOPT_HEADER, true);
            // Suivi manuel des redirections : chaque saut est revalidé (DNS + plages).
            curl_setopt($ch, CURLOPT_FOLLOWLOCATION, false);
            // Bitmask : CURLOPT_PROTOCOLS_STR n'existe pas en PHP 8.1.
            curl_setopt($ch, CURLOPT_PROTOCOLS, CURLPROTO_HTTP | CURLPROTO_HTTPS);
            curl_setopt($ch, CURLOPT_REDIR_PROTOCOLS, CURLPROTO_HTTP | CURLPROTO_HTTPS);
            curl_setopt($ch, CURLOPT_USERAGENT, defined('FRESHRSS_USERAGENT') ? FRESHRSS_USERAGENT : 'freshrss-af-readability (SSRF-hardened, BL-021)');
            curl_setopt($ch, CURLOPT_HTTPHEADER, [
                'Accept: text/*',
                'Content-Type: text/html',
            ]);
            curl_setopt($ch, CURLOPT_ACCEPT_ENCODING, '');
            curl_setopt($ch, CURLOPT_TIMEOUT, 15);
            curl_setopt($ch, CURLOPT_MAXFILESIZE, 1024 * 1024 * 2);

            $raw = curl_exec($ch);
            if (false === $raw) {
                af_ssrf_log('requête échouée vers ' . $courante . ': ' . curl_error($ch));
                curl_close($ch);
                return false;
            }
            $code = (int) curl_getinfo($ch, CURLINFO_RESPONSE_CODE);
            $contentType = curl_getinfo($ch, CURLINFO_CONTENT_TYPE);
            $headerSize = (int) curl_getinfo($ch, CURLINFO_HEADER_SIZE);
            curl_close($ch);

            $headers = substr($raw, 0, $headerSize);
            $body = substr($raw, $headerSize);

            if (in_array($code, [301, 302, 303, 307, 308], true)) {
                if (!preg_match('/^Location:\s*(.+)$/mi', $headers, $m)) {
                    af_ssrf_log("redirection HTTP $code sans en-tête Location pour '$courante'");
                    return false;
                }
                $courante = af_ssrf_url_absolue($courante, trim($m[1]));
                continue; // revalidation DNS/plages au prochain tour
            }

            return [
                'body' => $body,
                'code' => $code,
                'contentType' => is_string($contentType) ? $contentType : '',
                'effectiveUrl' => $courante,
            ];
        }
        af_ssrf_log("plus de $maxRedirections redirections pour '$url'");
        return false;
    }
}
