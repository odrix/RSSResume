import { error } from '@sveltejs/kit';
import { SAMPLES_DIR } from '$app/env/private';
import { ExtraitIntrouvable, Extraits } from '#lib/server/extraits.js';
import type { RequestHandler } from './$types';

/**
 * GET /extraits/{nom}.mp3 : l'extrait de démonstration d'une voix, servi depuis le
 * volume du site. Public : le même texte est lu par toutes les voix, rien de personnel,
 * et c'est ce qui permet de choisir sa voix en connaissance de cause.
 *
 * Pas de plage `Range` : un extrait de vingt à trente secondes se télécharge d'une
 * traite, contrairement aux résumés dont le relais transmet les plages.
 */
export const GET: RequestHandler = async ({ params }) => {
	// Le suffixe .mp3 de l'URL n'est pas porté par le nom de la voix.
	const nom = params.nom.replace(/\.mp3$/, '');
	let octets: Uint8Array<ArrayBuffer>;
	try {
		octets = await new Extraits(SAMPLES_DIR).lire(nom);
	} catch (cause) {
		if (cause instanceof ExtraitIntrouvable) error(404, 'Extrait introuvable');
		throw cause;
	}
	return new Response(octets, {
		headers: {
			'content-type': 'audio/mpeg',
			'content-length': String(octets.byteLength),
			'cache-control': 'public, max-age=3600'
		}
	});
};
