import { fail } from '@sveltejs/kit';
import {
	categoriesACocher,
	depuisGabarit,
	erreurSaisieProfil,
	gabaritOfficiel,
	lireFormulaireProfil,
	saisieAReafficher,
	type Apercu,
	type CategoriesProposees,
	type Gabarit,
	type Profil,
	type ProfilSaisi,
	type Voix
} from '#lib/profil.js';
import { hierUtc } from '#lib/journee.js';
import { ErreurApi } from '#lib/server/api-resume.js';
import { contexte } from '#lib/server/contexte.js';
import { ErreurDestinataire } from '#lib/server/destinataires.js';
import { exigerConnexion } from '#lib/server/garde.js';
import type { Actions, PageServerLoad } from './$types';

/** Une lecture dont l'échec ne doit coûter que sa section : la page reste utilisable pour
 * écrire son texte même si le catalogue ou les gabarits sont injoignables. Seule une
 * `ErreurApi` est rattrapée, une autre exception est un défaut du site. */
async function auMieux<T>(lecture: Promise<T>, defaut: T): Promise<T> {
	try {
		return await lecture;
	} catch (cause) {
		if (!(cause instanceof ErreurApi)) throw cause;
		return defaut;
	}
}

/** Le profil, ou la phrase qui dit pourquoi il manque. */
async function lireProfil(username: string): Promise<{ profil: Profil | null; erreur: string | null }> {
	try {
		return { profil: await contexte().api.lireProfil(username), erreur: null };
	} catch (cause) {
		if (!(cause instanceof ErreurApi)) throw cause;
		const erreur = cause.introuvable
			? "Votre profil n'existe pas encore côté service de résumé : l'enregistrer le créera."
			: cause.message;
		return { profil: null, erreur };
	}
}

export const load: PageServerLoad = async ({ locals, url }) => {
	const utilisateur = exigerConnexion(locals.utilisateur, url);
	const ctx = contexte();
	const [{ profil, erreur }, categories, gabarits, voix] = await Promise.all([
		lireProfil(utilisateur.username),
		auMieux<CategoriesProposees | null>(ctx.api.listerCategories(utilisateur.username), null),
		auMieux<Gabarit[]>(ctx.api.listerGabarits(), []),
		auMieux<Voix[]>(ctx.api.listerVoix(), [])
	]);

	// « Repartir d'un gabarit » : un simple GET, qui pré-remplit sans rien enregistrer.
	const gabarit = gabarits.find((candidat) => candidat.metier === url.searchParams.get('gabarit'));
	const depart: ProfilSaisi | null = gabarit ? depuisGabarit(profil, gabarit, categories) : profil;
	// Le bouton « Résumer du jour » n'a de sens que tant que la liste des résumés est vide :
	// un seul lot suffit à le savoir. Profil introuvable côté API = aucun résumé.
	const aAucunResume = await auMieux(
		ctx.api.listerJournees(utilisateur.username, { decalage: 0, limite: 1 }).then((lot) => lot.total === 0),
		true
	);
	return {
		profil,
		depart,
		aAucunResume,
		// `categories` dit si celles du gabarit ont été reprises : sans catégories à cocher,
		// le bandeau ne doit pas prétendre les avoir appliquées.
		gabaritApplique: gabarit
			? {
					metier: gabarit.metier,
					libelle: gabarit.libelle,
					categories: categoriesACocher(categories).length > 0
				}
			: null,
		erreur,
		enAttente: ctx.destinataires.enAttente(utilisateur.id),
		categories,
		voix,
		gabarits: gabarits.map(({ metier, libelle, profil: texte }) => ({ metier, libelle, profil: texte }))
	};
};

export const actions: Actions = {
	enregistrer: async ({ locals, request, url }) => {
		const utilisateur = exigerConnexion(locals.utilisateur, url);
		const donnees = await request.formData();
		const saisie = lireFormulaireProfil(donnees);
		// Ce que la page réaffiche après un refus : la saisie, sans les slugs fabriqués.
		const refusee = (statut: number, message: string, champ: string | null) =>
			fail(statut, { message, saisie: saisieAReafficher(saisie, donnees), champ });
		const refus = erreurSaisieProfil(saisie);
		if (refus) return refusee(422, refus.message, refus.champ);
		// Le gabarit envoyé n'est retenu que s'il est encore dans la liste officielle, et
		// c'est le libellé officiel qui est enregistré : l'administration n'affichera ainsi
		// que des libellés du catalogue, ou « N/A ».
		if (saisie.gabarit) {
			const gabarits = await auMieux<Gabarit[]>(contexte().api.listerGabarits(), []);
			const officiel = gabaritOfficiel(gabarits, saisie.gabarit.metier);
			if (!officiel) {
				return refusee(422, "Ce gabarit n'est plus proposé : enregistrez sans, ou choisissez-en un autre.", 'gabarit');
			}
			saisie.gabarit = officiel;
		}
		try {
			const { liensEnvoyes } = await contexte().destinataires.enregistrerProfil(
				utilisateur,
				saisie,
				url.origin
			);
			return { enregistre: true, liensEnvoyes };
		} catch (erreur) {
			if (erreur instanceof ErreurDestinataire) return refusee(422, erreur.message, erreur.champ);
			if (!(erreur instanceof ErreurApi)) throw erreur;
			// 422 : la validation de l'API, affichée sous le champ qu'elle nomme, la saisie conservée.
			const invalide = erreur.statut === 422;
			return refusee(invalide ? 422 : 502, erreur.message, invalide ? erreur.champ : null);
		}
	},

	/** « Résumer du jour » : même action que le re-digest de l'administration, mais pour
	 * l'utilisateur connecté seul et pour la veille — l'username vient de la session,
	 * jamais du formulaire, et la date est calculée ici, pas envoyée par le client. Le
	 * digest est demandé avec envoi : la personne n'a encore aucun résumé à consulter.
	 * Un seul lancement : refusé côté serveur dès que la liste des résumés n'est plus vide,
	 * même si le bouton a été forcé côté client. */
	redigest: async ({ locals, url }) => {
		const utilisateur = exigerConnexion(locals.utilisateur, url);
		const ctx = contexte();
		const hier = hierUtc();
		// Un seul lot suffit à le savoir : s'il y a déjà au moins un résumé, on refuse.
		const aDejaDesResumes = await auMieux(
			ctx.api.listerJournees(utilisateur.username, { decalage: 0, limite: 1 }).then((lot) => lot.total > 0),
			false
		);
		if (aDejaDesResumes) {
			return fail(409, {
				message: 'Vous avez déjà reçu un résumé : « Résumer du jour » ne se lance qu\'une fois.'
			});
		}
		try {
			await ctx.api.redigester(utilisateur.username, hier, true);
		} catch (cause) {
			if (!(cause instanceof ErreurApi)) throw cause;
			return fail(cause.statut === 0 ? 502 : cause.statut, {
				message: `Résumé du ${hier} non lancé : ${cause.message}`
			});
		}
		return { redigest: { date: hier } };
	},

	/** « Aperçu » : ce que la veille aurait retenu avec la saisie en cours, non enregistrée.
	 * Le résultat rend avec la saisie (`{ saisie, apercu }`) : les champs gardent ce qui a
	 * été tapé, sans JavaScript compris. Rien n'est enregistré dans le profil. */
	apercu: async ({ locals, request, url }) => {
		const utilisateur = exigerConnexion(locals.utilisateur, url);
		const donnees = await request.formData();
		const saisie = lireFormulaireProfil(donnees);
		const refusee = (statut: number, message: string, champ: string | null) =>
			fail(statut, { message, saisie: saisieAReafficher(saisie, donnees), champ });
		const refus = erreurSaisieProfil(saisie);
		if (refus) return refusee(422, refus.message, refus.champ);
		try {
			const apercu: Apercu = await contexte().api.apercu(utilisateur.username, saisie);
			return { saisie: saisieAReafficher(saisie, donnees), apercu };
		} catch (erreur) {
			if (!(erreur instanceof ErreurApi)) throw erreur;
			// 422 : la saisie refusée par l'API, sous le champ qu'elle nomme ; 429 : la limite
			// du jour atteinte, en tête de page ; le reste est une panne du service.
			const statut = erreur.statut === 422 ? 422 : erreur.statut === 429 ? 429 : 502;
			return refusee(statut, erreur.message, erreur.statut === 422 ? erreur.champ : null);
		}
	}
};
