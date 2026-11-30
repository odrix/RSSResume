import { beforeEach, describe, expect, it } from 'vitest';

import type { Utilisateur } from './comptes.js';

import { EMAIL_ADMIN, monter } from './outils-test.js';

const JOUR = '2026-11-22';
const VEILLE = '2026-11-21';

/** L'enregistrement passe par l'API en arrière-plan : on attend qu'il soit parti. */
async function synchroniser() {
	await new Promise((resolve) => setImmediate(resolve));
	await new Promise((resolve) => setImmediate(resolve));
}

describe('JourneesLues', () => {
	let env: ReturnType<typeof monter>;
	let moi: Utilisateur;
	let autre: Utilisateur;
	let admin: Utilisateur;

	function luesEnregistrees(username: string): string[] {
		return env.fausseApi.usage.get(username)?.lues ?? [];
	}

	beforeEach(async () => {
		env = monter(() => Date.parse('2026-11-26T08:00:00Z'));
		moi = await env.creerConfirme('moi@example.com', 'moi');
		autre = await env.creerConfirme('autre@example.com', 'autre');
		admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.api.creerProfil('moi', { profil: 'Veille', stack: [], email: [], prenom: '', securite: 'exploitant' });
		await env.api.creerProfil('autre', { profil: 'Veille', stack: [], email: [], prenom: '', securite: 'exploitant' });
	});

	it('rend lue la journée marquée, et elle seule', async () => {
		expect(env.journeesLues.marquer(moi, 'moi', JOUR, 'pages')).toBe(true);
		await synchroniser();

		expect(await env.journeesLues.lues(moi, 'moi')).toEqual(new Set([JOUR]));
		expect(luesEnregistrees('moi')).toEqual([`${JOUR}|pages`]);
	});

	it("lire puis écouter ne compte qu'une fois, et la première origine reste", async () => {
		env.journeesLues.marquer(moi, 'moi', JOUR, 'pages');
		expect(env.journeesLues.marquer(moi, 'moi', JOUR, 'audio')).toBe(true);
		await synchroniser();

		expect(luesEnregistrees('moi')).toEqual([`${JOUR}|pages`]);
	});

	it("n'écrit rien sur la journée d'un autre, administrateur compris", async () => {
		expect(env.journeesLues.marquer(moi, 'autre', JOUR, 'pages')).toBe(false);
		expect(env.journeesLues.marquer(admin, 'moi', JOUR, 'audio')).toBe(false);
		await synchroniser();

		expect(luesEnregistrees('moi')).toEqual([]);
		expect(luesEnregistrees('autre')).toEqual([]);
	});

	it('dit sans écrire si la journée peut être marquée', () => {
		expect(env.journeesLues.peutMarquer(moi, 'moi', JOUR)).toBe(true);
		expect(env.journeesLues.peutMarquer(admin, 'moi', JOUR)).toBe(false);
		expect(env.journeesLues.peutMarquer(moi, 'moi', '../x')).toBe(false);
	});

	it('refuse un username ou une date mal formés', () => {
		expect(env.journeesLues.marquer(moi, 'moi', '../x', 'pages')).toBe(false);
		expect(env.journeesLues.marquer(moi, 'moi', '20261122', 'pages')).toBe(false);
	});

	it("ne montre à personne les lectures d'un autre", async () => {
		env.journeesLues.marquer(moi, 'moi', JOUR, 'pages');
		env.journeesLues.marquer(autre, 'autre', VEILLE, 'audio');
		await synchroniser();

		expect(await env.journeesLues.lues(autre, 'autre')).toEqual(new Set([VEILLE]));
		expect(await env.journeesLues.lues(moi, 'moi')).toEqual(new Set([JOUR]));
		expect(await env.journeesLues.lues(admin, 'moi')).toEqual(new Set());
		expect(await env.journeesLues.lues(autre, 'moi')).toEqual(new Set());
	});
});
