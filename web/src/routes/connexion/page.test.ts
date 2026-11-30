import { describe, expect, it, vi } from 'vitest';

import { ClientApiResume } from '#lib/server/api-resume.js';
import { LimiteurTentatives } from '#lib/server/limiteur.js';
import { EMAIL_ADMIN, JETON, monter } from '#lib/server/outils-test.js';

/* Le contexte réel lit l'environnement et ouvre la base : la route reçoit à la place celui
 * des tests, monté sur la fausse API. */
const etat = vi.hoisted(() => ({ env: null as unknown }));
vi.mock('#lib/server/contexte.js', () => ({ contexte: () => etat.env }));

const { actions } = await import('./+page.server.js');

function requeteConnexion(email: string, motDePasse: string) {
	const donnees = new FormData();
	donnees.set('email', email);
	donnees.set('motDePasse', motDePasse);
	return {
		request: new Request('https://site.test/connexion', { method: 'POST', body: donnees }),
		cookies: { get: () => undefined, set: () => {}, delete: () => {} },
		url: new URL('https://site.test/connexion'),
		getClientAddress: () => '127.0.0.1'
	} as never;
}

describe('/connexion, le message de refus', () => {
	it("répond « Adresse ou mot de passe incorrect. » aussi pour un profil désactivé", async () => {
		const env = monter();
		etat.env = {
			...env,
			limiteParEmail: new LimiteurTentatives(5, 15 * 60_000),
			limiteParIp: new LimiteurTentatives(30, 15 * 60_000)
		};
		await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.creerConfirme('bea@example.com', 'bea');
		// Le flag desactive vit dans le profil, côté API.
		await env.api.creerProfil('bea', { profil: 'Veille', stack: [], email: ['bea@example.com'], prenom: '', securite: 'exploitant' });
		await env.api.definirDesactive('bea', true);

		const inconnu = (await actions.default(requeteConnexion('inconnu@example.com', 'x'))) as {
			status: number;
			data: { message: string };
		};
		const desactive = (await actions.default(requeteConnexion('bea@example.com', 'une phrase de passe'))) as {
			status: number;
			data: { message: string };
		};

		// Même statut, même message : rien ne dit que l'adresse a un compte désactivé.
		expect(desactive.status).toBe(inconnu.status);
		expect(desactive.data.message).toBe(inconnu.data.message);
		expect(desactive.data.message).toBe('Adresse ou mot de passe incorrect.');
	});

	it("fail closed : sans l'API, pas de connexion non plus (même message)", async () => {
		const env = monter();
		const apiEnPanne = new ClientApiResume({
			baseUrl: 'http://api.test/',
			jeton: JETON,
			fetch: () => Promise.reject(new TypeError('fetch failed'))
		});
		etat.env = {
			...env,
			api: apiEnPanne,
			limiteParEmail: new LimiteurTentatives(5, 15 * 60_000),
			limiteParIp: new LimiteurTentatives(30, 15 * 60_000)
		};
		await env.creerConfirme('bea@example.com', 'bea');

		const resultat = (await actions.default(requeteConnexion('bea@example.com', 'une phrase de passe'))) as {
			status: number;
			data: { message: string };
		};
		expect(resultat.status).toBe(400);
		expect(resultat.data.message).toBe('Adresse ou mot de passe incorrect.');
	});
});
