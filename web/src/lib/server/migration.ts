/**
 * La migration de l'usage vers l'API, jouée à chaque démarrage tant qu'elle n'est pas
 * faite : `comptes.sqlite` ne garde que l'authentification, l'usage (consultations, écoutes,
 * journées lues, retours) et le flag `desactive` passent dans `profils.sqlite`, via les
 * routes de l'API.
 *
 * Idempotente et sans perte : tant que le marqueur `usage_vers_api` n'est pas posé dans
 * `meta`, les vieilles tables sont relues et poussées vers l'API, puis seulement supprimées.
 * Si l'API est injoignable, rien n'est marqué : la migration est retentée au prochain
 * démarrage.
 */

import type { DatabaseSync } from 'node:sqlite';

import { ErreurApi, type ClientApiResume } from './api-resume.js';

const MARQUEUR = 'usage_vers_api';

/** Vrai quand la migration a déjà été faite (marqueur posé). Une base d'avant la table
 * `meta` n'est pas migrée. */
export function estMigree(base: DatabaseSync): boolean {
	if (!tableExiste(base, 'meta')) return false;
	const ligne = base.prepare('SELECT valeur FROM meta WHERE cle = ?').get(MARQUEUR) as
		| { valeur: string }
		| undefined;
	return ligne?.valeur === '1';
}

function tableExiste(base: DatabaseSync, nom: string): boolean {
	return !!base.prepare("SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?").get(nom);
}

/** Pousse l'usage et les désactivations vers l'API, puis fait le ménage local et pose le
 * marqueur. Toute erreur API laisse la base telle quelle (marqueur non posé). */
export async function migrerUsageVersApi(base: DatabaseSync, api: ClientApiResume): Promise<void> {
	if (estMigree(base)) return;

	const comptes = base
		.prepare('SELECT id, username, desactive_le FROM comptes')
		.all() as { id: number; username: string; desactive_le: string | null }[];
	const usernameDe = new Map(comptes.map((c) => [c.id, c.username]));

	if (tableExiste(base, 'consultations')) {
		const lignes = base.prepare('SELECT compte_id, jour FROM consultations').all() as { compte_id: number; jour: string }[];
		for (const l of lignes) {
			const username = usernameDe.get(l.compte_id);
			if (username) await api.noterConsultation(username, l.jour);
		}
	}
	if (tableExiste(base, 'ecoutes')) {
		const lignes = base.prepare('SELECT compte_id, jour, journee FROM ecoutes').all() as { compte_id: number; jour: string; journee: string }[];
		for (const l of lignes) {
			const username = usernameDe.get(l.compte_id);
			if (username) await api.noterEcoute(username, l.jour, l.journee);
		}
	}
	if (tableExiste(base, 'journees_lues')) {
		const lignes = base.prepare('SELECT compte_id, date, origine FROM journees_lues').all() as {
			compte_id: number;
			date: string;
			origine: 'pages' | 'audio';
		}[];
		for (const l of lignes) {
			const username = usernameDe.get(l.compte_id);
			if (username) await api.noterJourneeLue(username, l.date, l.origine);
		}
	}
	if (tableExiste(base, 'retours')) {
		// Les retours du site rejoignent la table des retours de l'API (par profil).
		const lignes = base.prepare('SELECT username, journee, avis FROM retours').all() as {
			username: string;
			journee: string;
			avis: 'utile' | 'pas_utile';
		}[];
		for (const l of lignes) {
			try {
				await api.voter(l.username, l.journee, l.avis, '');
			} catch (erreur) {
				if (!(erreur instanceof ErreurApi && erreur.introuvable)) throw erreur;
			}
		}
	}
	// Les comptes désactivés dans l'ancienne colonne posent le flag dans leur profil.
	for (const c of comptes) {
		if (c.desactive_le !== null) await api.definirDesactive(c.username, true);
	}

	// Tout est poussé : ménage local et marqueur, en une transaction.
	base.exec('BEGIN');
	try {
		base.exec('CREATE TABLE IF NOT EXISTS meta (cle TEXT PRIMARY KEY, valeur TEXT NOT NULL)');
		for (const table of ['consultations', 'ecoutes', 'journees_lues', 'retours']) {
			if (tableExiste(base, table)) base.exec(`DROP TABLE ${table}`);
		}
		base.exec('ALTER TABLE comptes DROP COLUMN desactive_le');
		base.prepare('INSERT OR REPLACE INTO meta (cle, valeur) VALUES (?, ?)').run(MARQUEUR, '1');
		base.exec('COMMIT');
	} catch (erreur) {
		base.exec('ROLLBACK');
		throw erreur;
	}
}
