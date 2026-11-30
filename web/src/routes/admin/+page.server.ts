import { rmSync } from 'node:fs';

import { resolve, sep } from 'node:path';

import { fail } from '@sveltejs/kit';

import { REGIMES, type ResumeProfil, type Securite } from '#lib/profil.js';

import { ErreurApi, type CoutsProfil, type Retour } from '#lib/server/api-resume.js';

import { contexte } from '#lib/server/contexte.js';

import { exigerAdmin } from '#lib/server/garde.js';

import { MOTIF_USERNAME } from '#lib/server/validation.js';

import type { Actions, PageServerLoad } from './$types';

type Onglet = 'profils' | 'stats' | 'retours';

const ONGLETS: Onglet[] = ['profils', 'stats', 'retours'];

const LIBELLE_PERSONNALISE = 'Personnalisé';
const LIBELLE_SANS_GABARIT = 'N/A';
const LIBELLE_TOUTES_CATEGORIES = 'Toutes les catégories';

interface LigneAdmin {
	username: string;
	prenom: string | null;
	emailsProfil: string[];
	modifieLe: string | null;
	emailCompte: string | null;
	admin: boolean;
	inscritLe: string | null;
	derniereConnexionLe: string | null;
	consultations7j: number;
	/** Écoutes des audios du profil servies par le site sur 7 jours. Zéro quand le profil n'a pas
	 * de compte : une écoute exige une session, elle n'est alors pas traçable. */
	ecoutes7j: number;
	/** Retours « utile / pas utile » du profil sur 7 jours, venus du lien de la lettre comme de
	 * la page des résumés. */
	retours7j: number;
	desabonne: boolean;
	/** Régime de sécurité du profil ; `null` sans profil. */
	securite: Securite | null;
	/** Libellés des catégories cochées ; `null` quand le profil suit tout le catalogue. */
	categoriesLibelles: string[] | null;
	/** Libellé du dernier gabarit appliqué pour construire le profil ; `null` quand le
	 * profil n'en porte pas (inscription « Autre », profil écrit à la main), affiché « N/A ». */
	profilChoisi: string | null;
	journees7j: number;
	journees30j: number;
	couts7j: CoutsProfil['couts_7j'] | null;
	couts30j: CoutsProfil['couts_30j'] | null;
	/** Faux pour un compte dont l'adresse attend sa confirmation (purgé après sept jours). */
	confirme: boolean;
	/** Vrai quand l'administrateur a supprimé le compte : la ligne reste, désactivée. */
	desactive: boolean;
}

/** Une part d'un camembert ou d'une barre : un libellé et le nombre de personnes. */
export interface Tranche {
	libelle: string;
	nombre: number;
}

/** Profils de l'API et comptes du site, réunis par username. Les deux listes peuvent
 * différer : un profil créé à la main côté appli n'a pas de compte, un compte dont l'API a
 * perdu le profil n'a plus de profil, l'administrateur doit voir les deux cas. */

export const load: PageServerLoad = async ({ locals, url }) => {

	exigerAdmin(locals.utilisateur, url);
	const ctx = contexte();

	const ongletBrut = url.searchParams.get('onglet');
	const onglet: Onglet = (ONGLETS as string[]).includes(ongletBrut ?? '') ? (ongletBrut as Onglet) : 'profils';

	let profils: ResumeProfil[] = [];
	let erreur: string | null = null;
	try {
		profils = await ctx.api.listerProfils();
	} catch (cause) {
		if (!(cause instanceof ErreurApi)) throw cause;
		erreur = cause.message;
	}

	const lignes = new Map<string, LigneAdmin>();

	const ligneVide = (username: string): LigneAdmin => ({
		username,
		prenom: null,
		emailsProfil: [],
		modifieLe: null,
		emailCompte: null,
		admin: false,
		inscritLe: null,
		derniereConnexionLe: null,
		consultations7j: 0,
		ecoutes7j: 0,
		retours7j: 0,
		desabonne: false,
		securite: null,
		categoriesLibelles: null,
		profilChoisi: null,
		journees7j: 0,
		journees30j: 0,
		couts7j: null,
		couts30j: null,
		confirme: true,
		desactive: false
	});

	for (const profil of profils) {
		lignes.set(profil.username, { ...ligneVide(profil.username), prenom: profil.prenom || null, emailsProfil: profil.email, modifieLe: profil.modifie_le });
	}
	for (const compte of ctx.comptes.lister()) {
		const ligne = lignes.get(compte.username) ?? ligneVide(compte.username);
		ligne.emailCompte = compte.email;
		ligne.admin = compte.admin;
		ligne.inscritLe = compte.creeLe;
		ligne.derniereConnexionLe = compte.derniereConnexionLe;
		ligne.consultations7j = ctx.comptes.consultationsSeptJours(compte.id);
		ligne.ecoutes7j = ctx.comptes.ecoutesSeptJours(compte.id);
		ligne.confirme = compte.confirme;
		ligne.desactive = compte.desactive;
		lignes.set(compte.username, ligne);
	}

	// Les retours sont gardés au nom du profil, pas du compte : un destinataire de la lettre
	// vote sans compte, et la ligne d'un profil sans compte les montre quand même.
	for (const ligne of lignes.values()) {
		ligne.retours7j = ctx.comptes.retoursSeptJours(ligne.username);
	}

	// Après `exigerAdmin`, et jamais avant : la liste ne part de l'API que pour qui a le droit
	// de la voir. Une erreur à part de celle des profils : l'une n'empêche pas l'autre.
	let retours: Retour[] = [];
	let erreurRetours: string | null = null;
	try {
		retours = await ctx.retours.lister();
	} catch (cause) {
		if (!(cause instanceof ErreurApi)) throw cause;
		erreurRetours = cause.message;
	}

	const maintenant = Date.now();
	const limite7 = new Date(maintenant - 6 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
	const limite30 = new Date(maintenant - 29 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);

	for (const ligne of lignes.values()) {
		ligne.desabonne = ligne.modifieLe !== null && ligne.emailsProfil.length === 0;
		if (ligne.modifieLe === null) continue;
		// Trois lectures par profil, en parallèle : le détail du profil (sécurité, catégories),
		// ses journées produites, et leurs coûts. Chacune peut échouer seule sans perdre les autres.
		const [detail, journees, couts] = await Promise.all([
			ctx.api.lireProfil(ligne.username).catch((cause: unknown) => {
				if (!(cause instanceof ErreurApi)) throw cause;
				return null;
			}),
			ctx.api.listerJournees(ligne.username).catch((cause: unknown) => {
				if (!(cause instanceof ErreurApi)) throw cause;
				return null;
			}),
			ctx.api.lireCouts(ligne.username).catch((cause: unknown) => {
				if (!(cause instanceof ErreurApi)) throw cause;
				return null;
			})
		]);
		if (detail) {
			ligne.securite = detail.securite;
			ligne.categoriesLibelles = detail.categories ?? null;
			// Le dernier gabarit appliqué est porté par le profil lui-même : plus besoin de
			// comparer les textes, un profil retouché garde le nom de son gabarit.
			ligne.profilChoisi = detail.gabarit?.libelle ?? null;
		}
		if (journees) {
			ligne.journees7j = journees.filter((journee) => journee.date >= limite7).length;
			ligne.journees30j = journees.filter((journee) => journee.date >= limite30).length;
		}
		if (couts) {
			ligne.couts7j = couts.couts_7j;
			ligne.couts30j = couts.couts_30j;
		}
	}

	const comptesConfirmes = ctx.comptes.lister().filter((compte) => compte.confirme);

	// Un coût inconnu vaut 0 plutôt qu'un « ? » : mieux que rien, et les quantités ne le comptent pas.
	const coutsComplets = [...lignes.values()].map((ligne) => ligne.couts7j).filter(
		(couts): couts is CoutsProfil['couts_7j'] => couts !== null
	);
	const coutTotalSemaine = coutsComplets.reduce((total, couts) => total + (couts.total ?? 0), 0);
	const deviseSemaine = coutsComplets.find((couts) => couts.devise)?.devise ?? null;
	const modelesSansTarifSemaine = [...new Set(coutsComplets.flatMap((couts) => couts.modeles_sans_tarif))];

	const avecProfil = [...lignes.values()].filter((ligne) => ligne.modifieLe !== null);

	const compter = (libelles: (string | null)[], libelleNul = LIBELLE_PERSONNALISE): Tranche[] => {
		const comptes = new Map<string, number>();
		for (const libelle of libelles) {
			const cle = libelle ?? libelleNul;
			comptes.set(cle, (comptes.get(cle) ?? 0) + 1);
		}
		return [...comptes.entries()]
			.map(([libelle, nombre]) => ({ libelle, nombre }))
			.sort((a, b) => b.nombre - a.nombre || a.libelle.localeCompare(b.libelle));
	};

	const repartitionProfils = compter(avecProfil.map((ligne) => ligne.profilChoisi), LIBELLE_SANS_GABARIT);
	const repartitionSecurite = compter(avecProfil.map((ligne) => ligne.securite));
	const parCategorie = compter(
		avecProfil.flatMap((ligne) => (ligne.categoriesLibelles === null ? [LIBELLE_TOUTES_CATEGORIES] : ligne.categoriesLibelles))
	);

	return {
		onglet,
		lignes: [...lignes.values()].sort((a, b) => a.username.localeCompare(b.username)),
		erreur,
		inscriptions7j: comptesConfirmes.filter((compte) => compte.creeLe >= limite7).length,
		inscriptions30j: comptesConfirmes.filter((compte) => compte.creeLe >= limite30).length,
		coutTotalSemaine,
		deviseSemaine,
		modelesSansTarifSemaine,
		repartitionProfils,
		repartitionSecurite,
		parCategorie,
		retours,
		erreurRetours
	};
};

/** Supprime le répertoire de sortie `output/{username}/` de l'appli de résumé.
 *
 * Le volume qui le porte n'est pas forcément monté dans le conteneur web : un chemin absent
 * n'est pas une erreur (`force`), et un échec est journalisé sans faire échouer la suppression,
 * qui a déjà désactivé le compte et supprimé le profil côté API. */
function supprimerRepertoireSortie(dossierSortie: string, username: string): void {
	// `username` vient d'un compte en base, donc du motif validé à l'inscription ; le garde-fou
	// reste contre un contournement futur du formulaire.
	if (!MOTIF_USERNAME.test(username)) return;
	const racine = resolve(dossierSortie);
	const chemin = resolve(racine, username);
	if (chemin !== racine && !chemin.startsWith(racine + sep)) return;
	try {
		rmSync(chemin, { recursive: true, force: true });
	} catch (erreur) {
		console.error(`Répertoire de sortie de ${username} non supprimé (${chemin}) :`, erreur);
	}
}

export const actions: Actions = {
	/** Supprime un compte : désactivation en base (plus de connexion, historique vidé),
	 * profil supprimé côté API de résumé (stoppe génération et envois), et répertoire de
	 * sortie vidé. Ni un administrateur, ni soi-même ne peuvent être supprimés. */
	supprimer: async ({ request, locals, url }) => {
		const admin = exigerAdmin(locals.utilisateur, url);
		const ctx = contexte();

		const donnees = await request.formData();
		const username = String(donnees.get('username') ?? '');

		const compte = ctx.comptes.parUsername(username);
		if (!compte) return fail(404, { message: `Aucun compte pour ${username}.` });
		if (compte.admin) return fail(403, { message: 'Un compte administrateur ne peut pas être supprimé.' });
		if (compte.username === admin.username) {
			return fail(403, { message: 'Vous ne pouvez pas supprimer votre propre compte.' });
		}

		// La désactivation d'abord : plus aucune connexion possible, même si l'API est en panne.
		ctx.comptes.desactiver(compte.id);

		// Le profil côté API ensuite : c'est lui qui stoppe la génération (le worker ne lit que
		// l'annuaire des profils) et les envois de lettre. Une API en panne laisse le compte
		// désactivé : l'action peut être retentée.
		try {
			await ctx.api.supprimerProfil(username);
		} catch (cause) {
			if (!(cause instanceof ErreurApi)) throw cause;
			return fail(502, { message: `Compte désactivé, mais le profil n'a pas pu être supprimé côté API : ${cause.message}` });
		}

		supprimerRepertoireSortie(ctx.dossierSortie, username);
		return { supprime: username };
	}
};
