import { fail, redirect } from '@sveltejs/kit';
import { contexte } from '#lib/server/contexte.js';
import { poserCookieSession } from '#lib/server/cookie.js';
import { destinationApresConnexion, destinationSure } from '#lib/server/garde.js';
import { normaliserEmail } from '#lib/server/validation.js';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = ({ locals, url }) => {
	if (locals.utilisateur) redirect(303, destinationSure(url.searchParams.get('suite')));
	return { confirme: url.searchParams.has('confirme'), reinitialise: url.searchParams.has('reinitialise') };
};

export const actions: Actions = {
	default: async ({ request, cookies, url, getClientAddress }) => {
		const donnees = await request.formData();
		const email = normaliserEmail(String(donnees.get('email') ?? ''));
		const motDePasse = String(donnees.get('motDePasse') ?? '');

		const ctx = contexte();
		const ip = getClientAddress();
		if (!ctx.limiteParEmail.autorise(email) || !ctx.limiteParIp.autorise(ip)) {
			const attente = Math.max(
				ctx.limiteParEmail.attenteSecondes(email),
				ctx.limiteParIp.attenteSecondes(ip)
			);
			return fail(429, {
				email,
				message: `Trop de tentatives. Réessayez dans ${Math.ceil(attente / 60)} minute(s).`
			});
		}

		// Plafonné pour qu'un mot de passe démesuré ne fasse pas travailler Argon2 pour rien.
		const utilisateur =
			email && motDePasse && motDePasse.length <= 1024
				? await ctx.comptes.authentifier(email, motDePasse)
				: null;
		if (!utilisateur) {
			ctx.limiteParEmail.noter(email);
			ctx.limiteParIp.noter(ip);
			// Adresse inconnue, mauvais mot de passe, compte désactivé : même message, pour
			// ne pas révéler qu'une adresse a un compte.
			return fail(400, { email, message: 'Adresse ou mot de passe incorrect.' });
		}

		ctx.limiteParEmail.oublier(email);
		if (!utilisateur.confirme) {
			// Seul le titulaire du mot de passe voit ce message : il ne révèle rien à un tiers.
			return fail(403, {
				email,
				nonConfirme: true,
				message: "Votre adresse n'est pas encore confirmée. Ouvrez le lien reçu par email."
			});
		}
		// Le flag `desactive` vit dans le profil, côté API (la tournée le lit aussi). Fail
		// closed : sans l'API, pas de connexion — et même message que les autres refus.
		let desactive = false;
		try {
			desactive = await ctx.api.estDesactive(utilisateur.username);
		} catch {
			desactive = true;
		}
		if (desactive) {
			return fail(400, { email, message: 'Adresse ou mot de passe incorrect.' });
		}
		const { jeton, expireLe } = ctx.sessions.ouvrir(utilisateur.id);
		poserCookieSession(cookies, jeton, expireLe);
		redirect(
			303,
			destinationApresConnexion(url.searchParams.get('suite'), () =>
				ctx.comptes.noterPremiereConnexion(utilisateur.id)
			)
		);
	}
};
