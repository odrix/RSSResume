/**
 * Ce qui permet de se connecter, changé depuis l'espace connecté : le mot de passe, et
 * l'adresse du compte.
 *
 * Les deux exigent le mot de passe actuel : une session laissée ouverte sur un poste
 * partagé ne doit pas suffire à s'approprier le compte. La nouvelle adresse, elle, n'est
 * appliquée qu'au clic sur le lien qu'elle reçoit, même règle qu'à l'inscription : on ne
 * se connecte qu'avec une adresse dont on a prouvé être le titulaire.
 *
 * Le changement d'adresse met aussi à jour les destinataires du digest : à la
 * confirmation, l'ancienne adresse est remplacée par la nouvelle dans le profil
 * côté API, si elle y figurait. Les autres adresses du profil sont conservées, et
 * se gèrent sinon dans « Mon profil ».
 */

import { ErreurApi, type ClientApiResume } from './api-resume.js';

import { CompteExistant, type Comptes, type Utilisateur } from './comptes.js';
import type { Courrier } from './courrier.js';
import { ErreurConfirmation, LIEN_INVALIDE, lienConfirmation, type JetonsEmail } from './jetons-email.js';
import type { Sessions } from './sessions.js';
import { erreurEmail, erreurMotDePasse, normaliserEmail } from './validation.js';

export type ChampIdentifiants = 'motDePasseActuel' | 'nouveauMotDePasse' | 'email' | 'general';

export class ErreurIdentifiants extends Error {
	constructor(
		readonly champ: ChampIdentifiants,
		message: string
	) {
		super(message);
	}
}

export const MOT_DE_PASSE_ACTUEL_INCORRECT = 'Le mot de passe actuel est incorrect.';

export class Identifiants {
	constructor(
		private readonly comptes: Comptes,
		private readonly jetons: JetonsEmail,
		private readonly sessions: Sessions,
		private readonly courrier: Courrier,
		private readonly api: ClientApiResume
	) {}

	/** Change le mot de passe et ferme les autres sessions du compte ; `jetonSession` est
	 * celle d'où la personne agit, qui reste ouverte. */
	async changerMotDePasse(
		utilisateur: Utilisateur,
		actuel: string,
		nouveau: string,
		jetonSession: string | undefined
	): Promise<void> {
		await this.#verifierActuel(utilisateur, actuel);
		const refus = erreurMotDePasse(nouveau);
		if (refus) throw new ErreurIdentifiants('nouveauMotDePasse', refus);
		await this.comptes.changerMotDePasse(utilisateur.id, nouveau);
		this.sessions.fermerToutes(utilisateur.id, jetonSession);
		// Un lien demandé avant, par la personne ou par qui tenait le compte : ne doit pas
		// rouvrir ce que le nouveau mot de passe vient de fermer.
		this.jetons.revoquerTous(utilisateur.id, 'reinitialisation', 'adresse');
	}

	/** Envoie le lien à la nouvelle adresse ; le compte garde l'ancienne jusqu'au clic. */
	async demanderChangementAdresse(
		utilisateur: Utilisateur,
		motDePasse: string,
		nouvelle: string,
		origine: string
	): Promise<string> {
		await this.#verifierActuel(utilisateur, motDePasse);
		const email = normaliserEmail(nouvelle);
		const refus = erreurEmail(email);
		if (refus) throw new ErreurIdentifiants('email', refus);
		if (email === utilisateur.email) {
			throw new ErreurIdentifiants('email', "C'est déjà l'adresse du compte.");
		}
		// L'inscription dit déjà qu'une adresse est prise : le taire ici ne cacherait rien.
		if (this.comptes.parEmail(email)) {
			throw new ErreurIdentifiants('email', new CompteExistant('email').message);
		}
		if (!this.courrier.disponible) {
			throw new ErreurIdentifiants(
				'general',
				"Impossible de changer d'adresse pour l'instant : l'email de confirmation ne peut pas partir."
			);
		}
		// Seule la dernière demande vaut : une adresse mal tapée puis corrigée ne garde pas son lien.
		this.jetons.revoquerTous(utilisateur.id, 'adresse');
		const jeton = this.jetons.emettre(utilisateur.id, email, 'adresse');
		if (!(await this.courrier.confirmerAdresse(utilisateur.username, email, lienConfirmation(origine, jeton)))) {
			this.jetons.revoquerTous(utilisateur.id, 'adresse');
			throw new ErreurIdentifiants(
				'general',
				"L'email de confirmation n'a pas pu être envoyé. Réessayez dans quelques minutes."
			);
		}
		return email;
	}

	/** Applique la nouvelle adresse, met à jour les destinataires du profil côté API,
	 * puis prévient l'ancienne. `destinatairesARevoir` vaut vrai quand l'API n'a pas
	 * pu être mise à jour : le compte a changé quand même, la personne revoit les
	 * destinataires dans « Mon profil ». */
	async confirmerAdresse(
		jeton: string
	): Promise<{ ancienne: string; nouvelle: string; destinatairesARevoir: boolean }> {
		const lu = this.jetons.lire(jeton);
		const compte = lu?.objet === 'adresse' ? this.comptes.parId(lu.compteId) : null;
		if (!lu || !compte?.confirme) throw new ErreurConfirmation(LIEN_INVALIDE);
		if (compte.email === lu.email) {
			this.jetons.revoquerTous(compte.id, 'adresse');
			return { ancienne: lu.email, nouvelle: lu.email, destinatairesARevoir: false };
		}
		if (!this.jetons.consommer(jeton)) throw new ErreurConfirmation(LIEN_INVALIDE);
		const ancienne = compte.email;
		try {
			this.comptes.changerEmail(compte.id, lu.email);
		} catch (erreur) {
			// Une inscription a pris l'adresse entre la demande et le clic.
			if (erreur instanceof CompteExistant) throw new ErreurConfirmation(erreur.message);
			throw erreur;
		}
		// L'adresse a changé : aucun autre lien de changement ne doit pouvoir la déplacer encore.
		this.jetons.revoquerTous(compte.id, 'adresse');
		const destinatairesARevoir = await this.#mettreAJourDestinataires(compte.username, ancienne, lu.email);
		const envoye = await this.courrier.signalerChangementAdresse(compte.username, compte.email, lu.email);
		if (!envoye) console.error(`Avis de changement d'adresse de ${compte.username} non envoyé.`);
		return { ancienne, nouvelle: lu.email, destinatairesARevoir };
	}

	/** Remplace l'ancienne adresse par la nouvelle dans les destinataires du profil, si
	 * l'ancienne y figurait ; les autres sont conservées telles quelles. La nouvelle vient
	 * d'être prouvée par le lien : elle n'a pas à repasser par la file d'attente de
	 * `Destinataires`. Un profil absent (404) n'a rien à mettre à jour. Toute autre panne de
	 * l'API ne défait pas le changement de compte : elle renvoie vrai, pour que la page dise
	 * de revoir les destinataires dans « Mon profil ». */
	async #mettreAJourDestinataires(username: string, ancienne: string, nouvelle: string): Promise<boolean> {
		let profil;
		try {
			profil = await this.api.lireProfil(username);
		} catch (erreur) {
			if (erreur instanceof ErreurApi && erreur.introuvable) return false;
			console.error(`Profil de ${username} illisible lors du changement d'adresse :`, erreur);
			return true;
		}
		const ancienneNormalisee = normaliserEmail(ancienne);
		if (!profil.email.map(normaliserEmail).includes(ancienneNormalisee)) return false;
		const remplacees = profil.email.map((email) =>
			normaliserEmail(email) === ancienneNormalisee ? nouvelle : email
		);
		try {
			await this.api.modifierProfil(username, { ...profil, email: remplacees });
		} catch (erreur) {
			if (erreur instanceof ErreurApi && erreur.introuvable) return false;
			console.error(`Destinataires du profil de ${username} non mis à jour lors du changement d'adresse :`, erreur);
			return true;
		}
		return false;
	}

	async #verifierActuel(utilisateur: Utilisateur, motDePasse: string): Promise<void> {
		// Le même plafond qu'à la connexion : Argon2 ne travaille pas pour un texte démesuré.
		const verifie =
			motDePasse && motDePasse.length <= 1024
				? await this.comptes.authentifier(utilisateur.email, motDePasse)
				: null;
		if (verifie?.id !== utilisateur.id) {
			throw new ErreurIdentifiants('motDePasseActuel', MOT_DE_PASSE_ACTUEL_INCORRECT);
		}
	}
}
