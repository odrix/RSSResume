import { describe, expect, it, vi } from 'vitest';

import { LimiteurTentatives } from '#lib/server/limiteur.js';
import { EMAIL_ADMIN, monter } from '#lib/server/outils-test.js';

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
	it("répond « Adresse ou mot de passe incorrect. » aussi pour un compte désactivé", async () => {
		const env = monter();
		etat.env = {
			...env,
			limiteParEmail: new LimiteurTentatives(5, 15 * 60_000),
			limiteParIp: new LimiteurTentatives(30, 15 * 60_000)
		};
		await env.creerConfirme(EMAIL_ADMIN, 'chef');
		const bea = await env.creerConfirme('bea@example.com', 'bea');
		env.comptes.desactiver(bea.id);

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
});
