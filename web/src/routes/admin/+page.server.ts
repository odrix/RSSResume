import { fail } from '@sveltejs/kit';

import { REGIMES, libelleVoix, type ResumeProfil, type Securite, type Voix } from '#lib/profil.js';

import { ErreurApi, type CoutsPeriode, type CoutsProfil, type Retour } from '#lib/server/api-resume.js';

import { contexte } from '#lib/server/contexte.js';

import { exigerAdmin } from '#lib/server/garde.js';

import type { Actions, PageServerLoad } from './$types';

type Onglet = 'profils' | 'stats' | 'retours';

const ONGLETS: Onglet[] = ['profils', 'stats', 'retours'];

/** Les deux vues de la liste des profils : les chiffres d'usage d'un côté, les
 * informations du compte et du profil de l'autre. */
type Vue = 'usage' | 'info';

const VUES: Vue[] = ['usage', 'info'];

const LIBELLE_PERSONNALISE = 'Personnalisé';
const LIBELLE_SANS_GABARIT = 'N/A';

const MOTIF_DATE = /^\d{4}-\d{2}-\d{2}$/;

/** Une date AAAA-MM-JJ qui existe vraiment : 2026-13-40 est refusée, pas « normalisée ». */
function dateValide(date: string): boolean {
	if (!MOTIF_DATE.test(date)) return false;
	const [annee, mois, jour] = date.split('-').map(Number);
	const d = new Date(Date.UTC(annee, mois - 1, jour));
	return d.getUTCFullYear() === annee && d.getUTCMonth() === mois - 1 && d.getUTCDate() === jour;
}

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
	/** La voix choisie par le profil, nom du registre ; vide quand il n'a pas choisi
	 * (le run applique alors la voix de repli). */
	voix: string;
	journees7j: number;
	journees30j: number;
	couts7j: CoutsProfil['couts_7j'] | null;
	couts30j: CoutsProfil['couts_30j'] | null;
	/** Faux pour un compte dont l'adresse attend sa confirmation (purgé après sept jours). */
	confirme: boolean;
	/** Vrai quand le profil est désactivé (flag dans le document du profil, côté API) :
	 * plus de connexion, plus de digest ni d'envoi. */
	desactive: boolean;
}

/** Une part d'un camembert ou d'une barre : un libellé et le nombre de personnes. */
export interface Tranche {
	libelle: string;
	nombre: number;
}

/** Un poste de dépense agrégé sur tous les profils : la clé API et son libellé français.
 * Le coût est toujours un nombre : un poste absent ou au tarif inconnu compte 0. */
export interface PosteCout {
	typologie: string;
	libelle: string;
	cout: number;
}

// Les postes de dépense, dans l'ordre où ils sont engagés (comme TYPOLOGIES côté API),
// avec leur libellé affiché (LIBELLE_TYPOLOGIE côté API).
const LIBELLES_TYPOLOGIES: [string, string][] = [
	['scoring', 'scoring'],
	['resume', 'résumé'],
	['ephemeride', 'éphéméride'],
	['montage', 'montage'],
	['tts', 'synthèse vocale']
];

/** Profils de l'API et comptes du site, réunis par username. Les deux listes peuvent
 * différer : un profil créé à la main côté appli n'a pas de compte, un compte dont l'API a
 * perdu le profil n'a plus de profil, l'administrateur doit voir les deux cas. */

export const load: PageServerLoad = async ({ locals, url }) => {

	const admin = exigerAdmin(locals.utilisateur, url);
	const ctx = contexte();

	const ongletBrut = url.searchParams.get('onglet');
	const onglet: Onglet = (ONGLETS as string[]).includes(ongletBrut ?? '') ? (ongletBrut as Onglet) : 'profils';
	const vueBrute = url.searchParams.get('vue');
	const vue: Vue = (VUES as string[]).includes(vueBrute ?? '') ? (vueBrute as Vue) : 'usage';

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
		voix: '',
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
		ligne.confirme = compte.confirme;
		lignes.set(compte.username, ligne);
	}

	// L'usage (consultations, écoutes, retours) vit dans `profils.sqlite`, agrégé par l'API.
	// Les retours sont au nom du profil, pas du compte : un destinataire de la lettre vote
	// sans compte, et la ligne d'un profil sans compte les montre quand même.
	let usage: { username: string; consultations: number; ecoutes: number; retours: number }[] = [];
	try {
		usage = await ctx.api.lireUsage(7);
	} catch (cause) {
		if (!(cause instanceof ErreurApi)) throw cause;
	}
	const usageParNom = new Map(usage.map((u) => [u.username, u]));
	for (const ligne of lignes.values()) {
		const u = usageParNom.get(ligne.username);
		ligne.consultations7j = u?.consultations ?? 0;
		ligne.ecoutes7j = u?.ecoutes ?? 0;
		ligne.retours7j = u?.retours ?? 0;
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
			ligne.desactive = detail.desactive ?? false;
			ligne.securite = detail.securite;
			ligne.categoriesLibelles = detail.categories ?? null;
			ligne.voix = detail.voix ?? '';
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
	const couts7j = [...lignes.values()].map((ligne) => ligne.couts7j).filter(
		(couts): couts is CoutsProfil['couts_7j'] => couts !== null
	);
	const couts30j = [...lignes.values()].map((ligne) => ligne.couts30j).filter(
		(couts): couts is CoutsProfil['couts_30j'] => couts !== null
	);
	const coutTotalSemaine = couts7j.reduce((total, couts) => total + (couts.total ?? 0), 0);
	const deviseSemaine = couts7j.find((couts) => couts.devise)?.devise ?? null;
	const modelesSansTarifSemaine = [...new Set(couts7j.flatMap((couts) => couts.modeles_sans_tarif))];
	const coutTotal30j = couts30j.reduce((total, couts) => total + (couts.total ?? 0), 0);
	const devise30j = couts30j.find((couts) => couts.devise)?.devise ?? null;
	const modelesSansTarif30j = [...new Set(couts30j.flatMap((couts) => couts.modeles_sans_tarif))];

	// La répartition par poste additionne les `par_typologie` de chaque profil ; un poste
	// absent d'un profil compte 0, et un coût inconnu (tarif partiel) vaut 0 comme le total.
	const repartitionPostes = (periodes: CoutsPeriode[]): PosteCout[] => {
		const totaux = new Map<string, number>();
		for (const periode of periodes) {
			for (const [typologie, poste] of Object.entries(periode.par_typologie ?? {})) {
				totaux.set(typologie, (totaux.get(typologie) ?? 0) + (poste.cout ?? 0));
			}
		}
		const connus = LIBELLES_TYPOLOGIES.map(([typologie, libelle]) => ({
			typologie,
			libelle,
			cout: totaux.get(typologie) ?? 0
		}));
		// Une typologie inconnue de cette version du site est gardée plutôt que perdue.
		const inconnus = [...totaux.keys()]
			.filter((typologie) => !LIBELLES_TYPOLOGIES.some(([cle]) => cle === typologie))
			.sort()
			.map((typologie) => ({ typologie, libelle: typologie, cout: totaux.get(typologie) ?? 0 }));
		return [...connus, ...inconnus];
	};
	const repartitionCouts7j = repartitionPostes(couts7j);
	const repartitionCouts30j = repartitionPostes(couts30j);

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
	// Le registre des voix nomme les tranches du camembert et la colonne « Voix » : une
	// lecture qui échoue ne coûte que les libellés, les noms bruts restent affichés.
	let voixRegistre: Voix[] = [];
	try {
		voixRegistre = await ctx.api.listerVoix();
	} catch (cause) {
		if (!(cause instanceof ErreurApi)) throw cause;
	}
	// Un profil sans choix compte dans « Par défaut » : c'est la voix de repli qu'il recevra.
	const repartitionVoix = compter(avecProfil.map((ligne) => libelleVoix(voixRegistre, ligne.voix)));
	// Le catalogue des catégories proposées, pour y répartir les profils qui suivent tout :
	// un profil sans catégories cochées compte +1 dans chacune, jamais une tranche à part.
	// Un catalogue ouvert (rien à cocher) ou illisible laisse ces profils hors des stats.
	let catalogue: string[] = [];
	try {
		const proposees = await ctx.api.listerCategories(admin.username);
		if (!proposees.ouvert) catalogue = proposees.categories.map((categorie) => categorie.libelle);
	} catch (cause) {
		if (!(cause instanceof ErreurApi)) throw cause;
	}
	const parCategorie = compter(
		avecProfil.flatMap((ligne) => (ligne.categoriesLibelles === null ? catalogue : ligne.categoriesLibelles))
	);

	return {
		onglet,
		vue,
		lignes: [...lignes.values()].sort((a, b) => a.username.localeCompare(b.username)),
		erreur,
		inscriptions7j: comptesConfirmes.filter((compte) => compte.creeLe >= limite7).length,
		inscriptions30j: comptesConfirmes.filter((compte) => compte.creeLe >= limite30).length,
		coutTotalSemaine,
		deviseSemaine,
		modelesSansTarifSemaine,
		coutTotal30j,
		devise30j,
		modelesSansTarif30j,
		repartitionCouts7j,
		repartitionCouts30j,
		repartitionProfils,
		repartitionSecurite,
		repartitionVoix,
		voix: voixRegistre,
		parCategorie,
		retours,
		erreurRetours
	};
};

export const actions: Actions = {
	/** Désactive un compte (soft delete) : plus de connexion, sessions et jetons supprimés,
	 * mais la ligne et l'historique restent — le compte peut être réactivé. */
	desactiver: async ({ request, locals, url }) => {
		const admin = exigerAdmin(locals.utilisateur, url);
		const ctx = contexte();
		const username = String((await request.formData()).get('username') ?? '');
		const compte = ctx.comptes.parUsername(username);
		if (!compte) return fail(404, { message: `Aucun compte pour ${username}.` });
		if (compte.admin) return fail(403, { message: 'Un compte administrateur ne peut pas être désactivé.' });
		if (compte.username === admin.username) {
			return fail(403, { message: 'Vous ne pouvez pas désactiver votre propre compte.' });
		}
		// Le flag part dans le profil (la tournée ne servira plus le digest) ; les sessions
		// et jetons partent ici, en local : la déconnexion est immédiate.
		await ctx.api.definirDesactive(username, true);
		ctx.comptes.revoquerAcces(compte.id);
		return { desactive: username };
	},

	/** Réactive un compte désactivé. */
	reactiver: async ({ request, locals, url }) => {
		exigerAdmin(locals.utilisateur, url);
		const ctx = contexte();
		const username = String((await request.formData()).get('username') ?? '');
		const compte = ctx.comptes.parUsername(username);
		if (!compte) return fail(404, { message: `Aucun compte pour ${username}.` });
		let desactive = false;
		try {
			desactive = await ctx.api.estDesactive(username);
		} catch (cause) {
			if (!(cause instanceof ErreurApi)) throw cause;
		}
		if (!desactive) return fail(409, { message: `${username} n'est pas désactivé.` });
		await ctx.api.definirDesactive(username, false);
		return { reactive: username };
	},

	/** Annihile un compte et tout ce qui va avec : profil et fichiers de sortie côté API
	 * (c'est l'API qui efface le répertoire de sortie juste avant la ligne en base), puis
	 * la ligne du compte et ses données associées (sessions, jetons, historique, retours).
	 * En cas d'erreur, rien de plus n'est fait. Ni un administrateur, ni soi-même. */
	supprimer: async ({ request, locals, url }) => {
		const admin = exigerAdmin(locals.utilisateur, url);
		const ctx = contexte();

		const donnees = await request.formData();
		const username = String(donnees.get('username') ?? '');

		const compte = ctx.comptes.parUsername(username);
		if (compte?.admin) return fail(403, { message: 'Un compte administrateur ne peut pas être supprimé.' });
		if (compte && compte.username === admin.username) {
			return fail(403, { message: 'Vous ne pouvez pas supprimer votre propre compte.' });
		}

		// Le profil d'abord : l'API efface ses fichiers de sortie puis sa ligne en base.
		// Un profil absent (404) n'est pas une erreur : le compte peut exister sans profil.
		// Toute autre erreur : rien de plus, le compte est intact et l'action retentable.
		let profilSupprime = true;
		try {
			await ctx.api.supprimerProfil(username);
		} catch (cause) {
			if (!(cause instanceof ErreurApi)) throw cause;
			if (!cause.introuvable) {
				return fail(502, { message: `Le profil n'a pas pu être supprimé côté API : ${cause.message}` });
			}
			profilSupprime = false;
		}

		if (!compte && !profilSupprime) {
			return fail(404, { message: `Ni compte ni profil pour ${username}.` });
		}
		if (compte) ctx.comptes.supprimer(compte.id);
		return { supprime: username };
	},

	/** Refaire le digest d'une journée passée : l'API relit les articles lus et non lus,
	 * ne rescore que ce qui n'a pas de note en cache, refait le digest, et envoie la
	 * lettre si « envoyer » est cochée. Le travail tourne en arrière-plan côté API (202),
	 * cette action ne fait que le demander. Sans `username` : tous les profils. */
	redigest: async ({ request, locals, url }) => {
		exigerAdmin(locals.utilisateur, url);
		const ctx = contexte();

		const donnees = await request.formData();
		const date = String(donnees.get('date') ?? '').trim();
		const envoyer = donnees.get('envoyer') === 'on';
		const username = String(donnees.get('username') ?? '').trim();

		if (!dateValide(date)) {
			return fail(422, { message: '« date » est une date AAAA-MM-JJ à choisir dans le calendrier.' });
		}

		try {
			if (username) {
				await ctx.api.redigester(username, date, envoyer);
			} else {
				await ctx.api.redigesterTous(date, envoyer);
			}
		} catch (cause) {
			if (!(cause instanceof ErreurApi)) throw cause;
			return fail(cause.statut === 0 ? 502 : cause.statut, {
				message: `Re-digest du ${date} non lancé : ${cause.message}`
			});
		}
		return { redigest: { date, envoyer, username: username || null } };
	}
};
