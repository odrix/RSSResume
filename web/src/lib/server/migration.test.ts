import { DatabaseSync } from 'node:sqlite';
import { describe, expect, it } from 'vitest';

import { ClientApiResume } from './api-resume.js';
import { migrer, ouvrirBase } from './base.js';
import { estMigree, migrerUsageVersApi } from './migration.js';
import { JETON, monter } from './outils-test.js';

/** Les dates d'usage sont relatives à aujourd'hui : la fausse API filtre `lireUsage(jours)`
 * sur une fenêtre glissante calculée depuis l'horloge réelle (mock/faux-api.js), et des dates
 * figées en sortiraient au bout de `jours` jours — le test casserait tout seul avec le temps. */
const il_y_a = (jours: number): string => new Date(Date.now() - jours * 86_400_000).toISOString().slice(0, 10);
const AUJOURD_HUI = il_y_a(0);
const HIER = il_y_a(1);

/** Une base à l'ancienne version (avant la table meta), avec de l'usage et un compte désactivé. */
function vieilleBase(): DatabaseSync {
	const base = new DatabaseSync(':memory:');
	migrer(base, 12); // la version 12 a desactive_le, pas encore meta
	base
		.prepare(
			`INSERT INTO comptes (email, username, hash, role, cree_le, confirme_le, desactive_le) VALUES ('bea@example.com', 'bea', 'x', 'membre', '${il_y_a(60)}', '${il_y_a(60)}', '${AUJOURD_HUI}')`
		)
		.run();
	base
		.prepare(
			`INSERT INTO comptes (email, username, hash, role, cree_le, confirme_le) VALUES ('cle@example.com', 'cle', 'x', 'membre', '${il_y_a(60)}', '${il_y_a(60)}')`
		)
		.run();
	base.prepare(`INSERT INTO consultations (compte_id, jour) VALUES (1, '${AUJOURD_HUI}')`).run();
	base.prepare(`INSERT INTO ecoutes (compte_id, jour, journee) VALUES (1, '${AUJOURD_HUI}', '${HIER}')`).run();
	base
		.prepare(`INSERT INTO journees_lues (compte_id, date, origine, lue_le) VALUES (1, '${HIER}', 'pages', '${AUJOURD_HUI}')`)
		.run();
	base.prepare(`INSERT INTO retours (username, journee, avis, vote_le) VALUES ('bea', '${HIER}', 'utile', '${AUJOURD_HUI}')`).run();
	return base;
}

function apiDe(env: ReturnType<typeof monter>): ClientApiResume {
	return env.api;
}

describe('la migration de l’usage vers l’API', () => {
	it("pousse l'usage et le flag desactive vers l'API, puis fait le ménage local", async () => {
		const env = monter();
		await env.api.creerProfil('bea', { profil: 'Veille', stack: [], email: ['bea@example.com'], prenom: '', securite: 'exploitant' });
		await env.api.creerProfil('cle', { profil: 'Veille', stack: [], email: [], prenom: '', securite: 'exploitant' });
		const base = vieilleBase();

		expect(estMigree(base)).toBe(false);
		await migrerUsageVersApi(base, apiDe(env));

		// Tout est arrivé côté API.
		expect(await env.api.estDesactive('bea')).toBe(true);
		expect(await env.api.estDesactive('cle')).toBe(false);
		expect(env.fausseApi.usage.get('bea')?.consultations).toEqual([AUJOURD_HUI]);
		expect(env.fausseApi.usage.get('bea')?.ecoutes).toEqual([`${AUJOURD_HUI}|${HIER}`]);
		expect(env.fausseApi.usage.get('bea')?.lues).toEqual([`${HIER}|pages`]);
		const usage = await env.api.lireUsage(30);
		const bea = usage.find((u) => u.username === 'bea')!;
		expect(bea.consultations).toBe(1);
		expect(bea.ecoutes).toBe(1);
		expect(bea.retours).toBe(1);

		// Ménage local : tables d'usage supprimées, colonne desactive_le supprimée, marqueur posé.
		expect(estMigree(base)).toBe(true);
		expect(base.prepare("SELECT name FROM sqlite_master WHERE name = 'consultations'").get()).toBeUndefined();
		expect(base.prepare("SELECT name FROM sqlite_master WHERE name = 'ecoutes'").get()).toBeUndefined();
		expect(base.prepare("SELECT name FROM sqlite_master WHERE name = 'journees_lues'").get()).toBeUndefined();
		expect(base.prepare("SELECT name FROM sqlite_master WHERE name = 'retours'").get()).toBeUndefined();
		const colonnes = (base.prepare('PRAGMA table_info(comptes)').all() as { name: string }[]).map((c) => c.name);
		expect(colonnes).not.toContain('desactive_le');
		// Les comptes restent.
		expect(base.prepare('SELECT username FROM comptes').all()).toHaveLength(2);

		// Idempotente : un second passage ne change rien.
		await migrerUsageVersApi(base, apiDe(env));
		expect((await env.api.lireUsage(30)).find((u) => u.username === 'bea')!.consultations).toBe(1);
	});

	it("ne marque rien si l'API est en panne : retentée au prochain démarrage", async () => {
		const env = monter();
		const enPanne = new ClientApiResume({
			baseUrl: 'http://api.test/',
			jeton: JETON,
			fetch: () => Promise.reject(new TypeError('fetch failed'))
		});
		const base = vieilleBase();

		await expect(migrerUsageVersApi(base, enPanne)).rejects.toThrow();
		expect(estMigree(base)).toBe(false);
		expect(base.prepare("SELECT name FROM sqlite_master WHERE name = 'consultations'").get()).toBeTruthy();

		// Au prochain démarrage, avec l'API revenue : la migration passe.
		await env.api.creerProfil('bea', { profil: 'Veille', stack: [], email: [], prenom: '', securite: 'exploitant' });
		await migrerUsageVersApi(base, apiDe(env));
		expect(estMigree(base)).toBe(true);
		expect(await env.api.estDesactive('bea')).toBe(true);
	});

	it('une base à jour (migration faite) ne fait rien', async () => {
		const env = monter();
		const base = ouvrirBase(':memory:');
		await migrerUsageVersApi(base, apiDe(env)); // première fois : rien à pousser, marqueur posé
		expect(estMigree(base)).toBe(true);
		const requetesAvant = env.fausseApi.requetes.length;
		await migrerUsageVersApi(base, apiDe(env));
		expect(env.fausseApi.requetes.length).toBe(requetesAvant);
	});
});
