import { fail, redirect } from '@sveltejs/kit';
import { contexte } from '#lib/server/contexte.js';
import { ErreurConfirmation, LIEN_INVALIDE, type JetonLu } from '#lib/server/jetons-email.js';
import type { Actions, PageServerLoad } from './$types';

/** Un lien de réinitialisation a sa propre page : ici, il ne confirme rien. */
function lireConfirmation(jeton: string): JetonLu | null {
	const lu = contexte().jetons.lire(jeton);
	return lu?.objet === 'reinitialisation' ? null : lu;
}

/** Afficher la page ne confirme rien : un antivirus de messagerie qui ouvre le lien ne doit
 * pas le consommer. Seul le bouton (POST, protégé du CSRF) confirme. */
export const load: PageServerLoad = ({ params }) => {
	const lu = lireConfirmation(params.jeton);
	return lu ? { objet: lu.objet, email: lu.email, invalide: null } : { objet: null, email: null, invalide: LIEN_INVALIDE };
};

export const actions: Actions = {
	default: async ({ params, request, url }) => {
		const ctx = contexte();
		const lu = lireConfirmation(params.jeton);
		// Le mot de passe n'est proposé que pour une inscription : les autres liens ne
		// touchent pas aux identifiants de connexion, leur corps n'est pas lu.
		let motDePasse = '';
		if (lu?.objet === 'inscription') {
			const donnees = await request.formData();
			motDePasse = String(donnees.get('motDePasse') ?? '');
		}
		try {
			if (lu?.objet === 'destinataire') {
				const { email } = await ctx.destinataires.confirmer(params.jeton);
				return { confirme: `${email} recevra désormais le résumé quotidien.` };
			}
			if (lu?.objet === 'adresse') {
				const { nouvelle, destinatairesARevoir, destinatairePropose } = await ctx.identifiants.confirmerAdresse(
					params.jeton,
					url.origin
				);
				return {
					confirme:
						`Votre compte se connecte désormais avec ${nouvelle}.` +
						(destinatairePropose ? ` Un lien de confirmation vient d'être envoyé à ${nouvelle} pour qu'elle reçoive le digest.` : ''),
					destinatairesARevoir
				};
			}
			await ctx.inscription.confirmer(params.jeton, url.origin, motDePasse);
		} catch (erreur) {
			if (erreur instanceof ErreurConfirmation) {
				// Lien d'inscription encore valide : le formulaire est réaffiché pour retenter,
				// par exemple après un mot de passe refusé.
				return fail(400, { message: erreur.message, reafficher: lu?.objet === 'inscription' });
			}
			throw erreur;
		}
		redirect(303, '/connexion?confirme=1');
	}
};
