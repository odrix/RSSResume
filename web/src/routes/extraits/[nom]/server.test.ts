import { isHttpError } from '@sveltejs/kit';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { describe, expect, it, vi } from 'vitest';

/* SAMPLES_DIR vient de $app/env/private, que le runtime remplit au démarrage et que les
 * tests ne font pas : la route reçoit le dossier des tests par un mock, posé avant
 * l'import de la route. */
const etat = vi.hoisted(() => ({ dossier: '' }));
vi.mock('$app/env/private', () => ({ SAMPLES_DIR: etat.dossier }));

etat.dossier = mkdtempSync(path.join(tmpdir(), 'extraits-'));
writeFileSync(path.join(etat.dossier, 'marie.mp3'), 'MP3-DE-MARIE');

const { GET } = await import('./+server.js');

/** L'événement de la route : `connecte` faux simule une requête sans session. La route ne
 * lit que la présence de `locals.utilisateur`, un objet minimale suffit. */
function evenement(nom: string, connecte = true) {
	return {
		params: { nom },
		locals: { utilisateur: connecte ? { username: 'bea' } : null }
	} as never;
}

async function leve(promesse: unknown): Promise<unknown> {
	try {
		await promesse;
	} catch (lancee) {
		return lancee;
	}
	throw new Error("rien n'a été levé");
}

describe('GET /extraits/[nom]', () => {
	it('sert le MP3 de la voix à une personne connectée, avec ou sans le suffixe .mp3', async () => {
		for (const nom of ['marie', 'marie.mp3']) {
			const reponse = (await GET(evenement(nom))) as Response;
			expect(reponse.status).toBe(200);
			expect(reponse.headers.get('content-type')).toBe('audio/mpeg');
			expect(reponse.headers.get('content-length')).toBe(String('MP3-DE-MARIE'.length));
			// Réservé aux connectés : un cache partagé ne doit pas resservir la réponse.
			expect(reponse.headers.get('cache-control')).toBe('private, max-age=3600');
			expect(Buffer.from(await reponse.arrayBuffer()).toString()).toBe('MP3-DE-MARIE');
		}
	});

	it('rend 404 à qui n’est pas connecté, même pour un fichier qui existe', async () => {
		// Le 404 ne dit pas si l'extrait existe : une sonde ne apprend rien en comparant.
		expect(isHttpError(await leve(GET(evenement('marie', false))), 404)).toBe(true);
		expect(isHttpError(await leve(GET(evenement('henri', false))), 404)).toBe(true);
	});

	it('rend 404 pour une voix sans fichier, un nom invalide ou un chemin', async () => {
		// « henri » n'a pas de fichier ; « Marie » n'est pas un nom de registre ; « ../comptes"
		// et le double suffixe ne doivent jamais sortir du dossier des extraits.
		for (const nom of ['henri', 'Marie', '../comptes', 'marie.mp3.mp3']) {
			expect(isHttpError(await leve(GET(evenement(nom))), 404)).toBe(true);
		}
	});
});
