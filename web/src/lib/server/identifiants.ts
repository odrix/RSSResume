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
 * confirmation, l'ancienne adresse est retirée du profil côté API si elle y figurait,
 * et la nouvelle y est proposée — elle n'y entre qu'après le clic sur le lien de
 * confirmation envoyé à cette adresse, comme toute adresse de « Mon profil ». Les
 * autres adresses du profil sont conservées.
 */

import { ErreurApi, type ClientApiResume } from './api-resume.js';

import { CompteExistant, type Comptes, type Utilisateur } from './comptes.js';

import type { Destinataires } from './destinataires.js';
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
		private readonly api: ClientApiResume,
		private readonly destinataires: Destinataires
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
	 * destinataires dans « Mon profil ». `destinatairePropose` vaut vrai quand la
	 * nouvelle adresse a été mise en attente de confirmation de destinataire. */
	async confirmerAdresse(
		jeton: string,
		origine: string
	): Promise<{ ancienne: string; nouvelle: string; destinatairesARevoir: boolean; destinatairePropose: boolean }> {
		const lu = this.jetons.lire(jeton);
		const compte = lu?.objet === 'adresse' ? this.comptes.parId(lu.compteId) : null;
		if (!lu || !compte?.confirme) throw new ErreurConfirmation(LIEN_INVALIDE);
		if (compte.email === lu.email) {
			this.jetons.revoquerTous(compte.id, 'adresse');
			return { ancienne: lu.email, nouvelle: lu.email, destinatairesARevoir: false, destinatairePropose: false };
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
		const { aRevoir, propose } = await this.#mettreAJourDestinataires(compte, ancienne, lu.email, origine);
		const envoye = await this.courrier.signalerChangementAdresse(compte.username, compte.email, lu.email);
		if (!envoye) console.error(`Avis de changement d'adresse de ${compte.username} non envoyé.`);
		return { ancienne, nouvelle: lu.email, destinatairesARevoir: aRevoir, destinatairePropose: propose };
	}

	/** Retire l'ancienne adresse des destinataires du profil si elle y figurait, et propose
	 * la nouvelle par un mail de confirmation : elle n'est prise en compte qu'au clic sur ce
	 * lien, comme toute adresse ajoutée dans « Mon profil ». La liste écrite est dédoublonnée
	 * (comparaison normalisée). Un profil absent (404) n'a rien à mettre à jour. Toute autre
	 * panne de l'API ne défait pas le changement de compte : `aRevoir` vaut vrai, pour que la
	 * page dise de revoir les destinataires dans « Mon profil ». */
	async #mettreAJourDestinataires(
		compte: Utilisateur,
		ancienne: string,
		nouvelle: string,
		origine: string
	): Promise<{ aRevoir: boolean; propose: boolean }> {
		let profil;
		try {
			profil = await this.api.lireProfil(compte.username);
		} catch (erreur) {
			if (erreur instanceof ErreurApi && erreur.introuvable) return { aRevoir: false, propose: false };
			console.error(`Profil de ${compte.username} illisible lors du changement d'adresse :`, erreur);
			return { aRevoir: true, propose: false };
		}
		const ancienneNormalisee = normaliserEmail(ancienne);
		const nouvelleNormalisee = normaliserEmail(nouvelle);
		const emails = profil.email.map(normaliserEmail);
		// L'ancienne n'était pas destinataire : la nouvelle n'y entre pas pour autant.
		if (!emails.includes(ancienneNormalisee)) return { aRevoir: false, propose: false };
		const dejaDestinataire = emails.includes(nouvelleNormalisee);
		// Retire l'ancienne et dédoublonne : la nouvelle déjà présente n'apparaît qu'une fois.
		const vus = new Set<string>();
		const restantes = profil.email.filter((email) => {
			const normalise = normaliserEmail(email);
			if (normalise === ancienneNormalisee || vus.has(normalise)) return false;
			vus.add(normalise);
			return true;
		});
		try {
			await this.api.modifierProfil(compte.username, { ...profil, email: restantes });
		} catch (erreur) {
			if (erreur instanceof ErreurApi && erreur.introuvable) return { aRevoir: false, propose: false };
			console.error(`Destinataires du profil de ${compte.username} non mis à jour lors du changement d'adresse :`, erreur);
			return { aRevoir: true, propose: false };
		}
		// Déjà destinataire prouvée : rien à confirmer de plus.
		if (dejaDestinataire) return { aRevoir: false, propose: false };
		const envoye = await this.destinataires.proposerEnAttente(compte, nouvelle, origine);
		if (!envoye) console.error(`Lien de confirmation de destinataire non envoyé à ${nouvelle} (${compte.username}).`);
		return { aRevoir: false, propose: envoye };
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
