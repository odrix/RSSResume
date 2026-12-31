import { error } from '@sveltejs/kit';
import { SAMPLES_DIR } from '$app/env/private';
import { ExtraitIntrouvable, Extraits } from '#lib/server/extraits.js';
import type { RequestHandler } from './$types';

/**
 * GET /extraits/{nom}.mp3 : l'extrait de démonstration d'une voix, servi depuis le
 * volume du site aux seules personnes connectées — l'extrait s'écoute depuis la page
 * profil, qui exige déjà une session.
 *
 * Un seul 404 pour tout ce qui n'est pas servi : non connecté, nom invalide, fichier
 * absent. La réponse ne dit rien de ce qui existe ni de ce qui est demandé, et une
 * route qui répond pareil à tout n'offre prise à aucune sonde. Pas de plage `Range` :
 * un extrait de vingt à trente secondes se télécharge d'une traite.
 */
export const GET: RequestHandler = async ({ locals, params }) => {
	if (!locals.utilisateur) error(404, 'Extrait introuvable');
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
			// « private » et non « public » : la réponse est réservée aux connectés, un
			// cache partagé ne doit pas la resservir à qui n'a pas de session.
			'cache-control': 'private, max-age=3600'
		}
	});
};
