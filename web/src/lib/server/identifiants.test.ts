import { describe, expect, it } from 'vitest';
import { ClientApiResume } from './api-resume.js';
import { ErreurIdentifiants, Identifiants, MOT_DE_PASSE_ACTUEL_INCORRECT } from './identifiants.js';
import { ErreurConfirmation } from './jetons-email.js';
import { jetonDuLien, JETON, monter, ORIGINE } from './outils-test.js';

const ACTUEL = 'une phrase de passe';
const NOUVEAU = 'un tout nouveau mot de passe';

describe('Identifiants : mot de passe', () => {
	it('refuse sans le bon mot de passe actuel, et ne change rien', async () => {
		const { identifiants, comptes, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');

		const refus = identifiants.changerMotDePasse(moi, 'pas le bon du tout', NOUVEAU, undefined);
		await expect(refus).rejects.toMatchObject({ champ: 'motDePasseActuel', message: MOT_DE_PASSE_ACTUEL_INCORRECT });
		expect(await comptes.authentifier('moi@example.com', ACTUEL)).not.toBeNull();
		expect(await comptes.authentifier('moi@example.com', NOUVEAU)).toBeNull();
	});

	it('la désactivation se vérifie à la connexion via le profil (pas ici)', async () => {
		// `authentifier` ne connaît que le hash : le flag desactive vit dans le profil,
		// côté API, et la route /connexion le vérifie après le mot de passe.
		const { comptes, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		comptes.revoquerAcces(moi.id);
		expect(await comptes.authentifier('moi@example.com', ACTUEL)).not.toBeNull();
	});

	it('refuse un nouveau mot de passe trop court', async () => {
		const { identifiants, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		await expect(identifiants.changerMotDePasse(moi, ACTUEL, 'court', undefined)).rejects.toMatchObject({
			champ: 'nouveauMotDePasse'
		});
	});

	it('change le mot de passe et ferme les autres sessions, pas la sienne', async () => {
		const { identifiants, comptes, sessions, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		const ici = sessions.ouvrir(moi.id);
		const ailleurs = sessions.ouvrir(moi.id);

		await identifiants.changerMotDePasse(moi, ACTUEL, NOUVEAU, ici.jeton);

		expect(await comptes.authentifier('moi@example.com', NOUVEAU)).not.toBeNull();
		expect(sessions.valider(ici.jeton)).not.toBeNull();
		expect(sessions.valider(ailleurs.jeton)).toBeNull();
	});

	it("révoque les liens de réinitialisation et d'adresse en circulation", async () => {
		const { identifiants, jetons, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		const reinitialisation = jetons.emettre(moi.id, 'moi@example.com', 'reinitialisation');
		const adresse = jetons.emettre(moi.id, 'inconnu@example.com', 'adresse');

		await identifiants.changerMotDePasse(moi, ACTUEL, NOUVEAU, undefined);

		expect(jetons.lire(reinitialisation)).toBeNull();
		expect(jetons.lire(adresse)).toBeNull();
	});
});

describe('Identifiants : adresse', () => {
	it("n'applique la nouvelle adresse qu'au clic sur le lien qu'elle reçoit, et prévient l'ancienne", async () => {
		const { identifiants, comptes, courrier, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');

		await identifiants.demanderChangementAdresse(moi, ACTUEL, 'Nouvelle@Example.com', ORIGINE);
		expect(comptes.parId(moi.id)?.email).toBe('moi@example.com');
		const lien = courrier.envoyes.at(-1)!;
		expect(lien.destinataire).toBe('nouvelle@example.com');

		const { nouvelle } = await identifiants.confirmerAdresse(jetonDuLien(lien.texte), ORIGINE);
		expect(nouvelle).toBe('nouvelle@example.com');
		expect(comptes.parId(moi.id)?.email).toBe('nouvelle@example.com');
		expect(await comptes.authentifier('nouvelle@example.com', ACTUEL)).not.toBeNull();
		expect(courrier.envoyes.at(-1)).toMatchObject({
			destinataire: 'moi@example.com',
			sujet: 'RSSResume : adresse du compte modifiée'
		});
		// Le lien ne sert qu'une fois.
		await expect(identifiants.confirmerAdresse(jetonDuLien(lien.texte), ORIGINE)).rejects.toBeInstanceOf(ErreurConfirmation);
	});

	it('une adresse mal tapée puis corrigée ne garde pas son lien', async () => {
		const { identifiants, comptes, courrier, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');

		await identifiants.demanderChangementAdresse(moi, ACTUEL, 'faute@example.com', ORIGINE);
		const fautif = jetonDuLien(courrier.envoyes.at(-1)!.texte);
		await identifiants.demanderChangementAdresse(moi, ACTUEL, 'bonne@example.com', ORIGINE);
		const bon = jetonDuLien(courrier.envoyes.at(-1)!.texte);
		await expect(identifiants.confirmerAdresse(fautif, ORIGINE)).rejects.toBeInstanceOf(ErreurConfirmation);

		await identifiants.confirmerAdresse(bon, ORIGINE);
		await expect(identifiants.confirmerAdresse(fautif, ORIGINE)).rejects.toBeInstanceOf(ErreurConfirmation);
		expect(comptes.parId(moi.id)?.email).toBe('bonne@example.com');
	});

	it('révoque à la confirmation les autres liens de changement du compte', async () => {
		const { identifiants, jetons, courrier, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		await identifiants.demanderChangementAdresse(moi, ACTUEL, 'nouvelle@example.com', ORIGINE);
		// Un lien vers une autre adresse, émis par une version antérieure du site.
		const reste = jetons.emettre(moi.id, 'inconnu@example.com', 'adresse');
		await identifiants.confirmerAdresse(jetonDuLien(courrier.envoyes.at(-1)!.texte), ORIGINE);
		expect(jetons.lire(reste)).toBeNull();
	});

	it('refuse sans le bon mot de passe, et sans rien envoyer', async () => {
		const { identifiants, courrier, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		await expect(
			identifiants.demanderChangementAdresse(moi, 'pas le bon du tout', 'nouvelle@example.com', ORIGINE)
		).rejects.toMatchObject({ champ: 'motDePasseActuel' });
		expect(courrier.envoyes).toEqual([]);
	});

	it("refuse une adresse invalide, identique ou déjà prise par un autre compte", async () => {
		const { identifiants, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		await creerConfirme('autre@example.com', 'autre');
		for (const adresse of ['pas une adresse', 'MOI@example.com', 'autre@example.com']) {
			const refus = identifiants.demanderChangementAdresse(moi, ACTUEL, adresse, ORIGINE);
			await expect(refus).rejects.toBeInstanceOf(ErreurIdentifiants);
			await expect(refus).rejects.toMatchObject({ champ: 'email' });
		}
	});

	it("refuse la confirmation quand l'adresse a été prise entre-temps, sans toucher aux destinataires", async () => {
		const { identifiants, comptes, courrier, fausseApi, api, destinataires, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		await identifiants.demanderChangementAdresse(moi, ACTUEL, 'nouvelle@example.com', ORIGINE);
		await api.creerProfil('moi', {
			profil: 'texte',
			stack: [],
			email: ['moi@example.com'],
			prenom: '',
			securite: 'exploitant'
		});

		await creerConfirme('nouvelle@example.com', 'rapide');

		await expect(identifiants.confirmerAdresse(jetonDuLien(courrier.envoyes.at(-1)!.texte), ORIGINE)).rejects.toBeInstanceOf(
			ErreurConfirmation
		);
		expect(comptes.parId(moi.id)?.email).toBe('moi@example.com');
		// Le refus a lieu avant toute mise à jour : profil intact, rien en attente, pas de second lien à la nouvelle adresse.
		expect(fausseApi.profils.get('moi')!.email).toEqual(['moi@example.com']);
		expect(destinataires.enAttente(moi.id)).toEqual([]);
		expect(courrier.envoyes.filter((e) => e.destinataire === 'nouvelle@example.com')).toHaveLength(1);
	});
});

describe('Identifiants : destinataires du digest', () => {

	it("retire l'ancienne adresse des destinataires et propose la nouvelle par un mail de confirmation", async () => {

		const { identifiants, destinataires, jetons, comptes, courrier, fausseApi, api, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		await api.creerProfil('moi', {
			profil: 'texte',
			stack: [],
			email: ['moi@example.com', 'autre@example.com'],
			prenom: '',
			securite: 'exploitant'
		});

		await identifiants.demanderChangementAdresse(moi, ACTUEL, 'nouvelle@example.com', ORIGINE);
		// Tant que le lien n'est pas cliqué, le profil garde l'ancienne adresse.
		expect(fausseApi.profils.get('moi')!.email).toEqual(['moi@example.com', 'autre@example.com']);

		const resultat = await identifiants.confirmerAdresse(jetonDuLien(courrier.envoyes.at(-1)!.texte), ORIGINE);

		expect(resultat).toMatchObject({
			ancienne: 'moi@example.com',
			nouvelle: 'nouvelle@example.com',
			destinatairesARevoir: false,
			destinatairePropose: true
		});
		expect(comptes.parId(moi.id)?.email).toBe('nouvelle@example.com');
		// L'ancienne adresse est retirée du profil ; la nouvelle n'y entre pas directement.
		expect(fausseApi.profils.get('moi')!.email).toEqual(['autre@example.com']);
		// Elle est mise en attente, avec un lien de confirmation envoyé à la nouvelle adresse.
		expect(destinataires.enAttente(moi.id)).toEqual(['nouvelle@example.com']);
		const envoi = courrier.envoyes.find(
			(e) => e.destinataire === 'nouvelle@example.com' && jetons.lire(jetonDuLien(e.texte))?.objet === 'destinataire'
		)!;
		expect(envoi).toBeDefined();
		// Au clic sur ce lien, elle devient destinataire.
		await destinataires.confirmer(jetonDuLien(envoi.texte));
		expect(fausseApi.profils.get('moi')!.email).toEqual(['autre@example.com', 'nouvelle@example.com']);
	});

	it("conserve les autres destinataires, et n'ajoute pas la nouvelle si l'ancienne n'y était pas", async () => {

		const { identifiants, destinataires, courrier, fausseApi, api, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		await api.creerProfil('moi', {
			profil: 'texte',
			stack: [],
			email: ['autre@example.com'],
			prenom: '',
			securite: 'exploitant'
		});

		await identifiants.demanderChangementAdresse(moi, ACTUEL, 'nouvelle@example.com', ORIGINE);
		const resultat = await identifiants.confirmerAdresse(jetonDuLien(courrier.envoyes.at(-1)!.texte), ORIGINE);

		expect(resultat.destinatairesARevoir).toBe(false);
		expect(resultat.destinatairePropose).toBe(false);
		expect(fausseApi.profils.get('moi')!.email).toEqual(['autre@example.com']);
		expect(destinataires.enAttente(moi.id)).toEqual([]);
	});

	it('ne produit pas de doublon quand la nouvelle adresse était déjà destinataire', async () => {
		const { identifiants, destinataires, comptes, courrier, fausseApi, api, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		await api.creerProfil('moi', {
			profil: 'texte',
			stack: [],
			email: ['moi@example.com', 'nouvelle@example.com', 'autre@example.com'],
			prenom: '',
			securite: 'exploitant'
		});

		await identifiants.demanderChangementAdresse(moi, ACTUEL, 'nouvelle@example.com', ORIGINE);
		const envoisAvant = courrier.envoyes.length;
		const resultat = await identifiants.confirmerAdresse(jetonDuLien(courrier.envoyes.at(-1)!.texte), ORIGINE);

		// La nouvelle était déjà destinataire prouvée : pas de lien de confirmation renvoyé.
		expect(resultat.destinatairePropose).toBe(false);
		expect(destinataires.enAttente(moi.id)).toEqual([]);
		expect(courrier.envoyes.slice(envoisAvant).map((e) => e.destinataire)).toEqual(['moi@example.com']);
		// L'ancienne est retirée, la nouvelle n'apparaît qu'une fois.
		expect(fausseApi.profils.get('moi')!.email).toEqual(['nouvelle@example.com', 'autre@example.com']);
		expect(comptes.parId(moi.id)?.email).toBe('nouvelle@example.com');
	});

	it("laisse le compte changé quand l'API est indisponible, et le signale", async () => {

		const { comptes, jetons, sessions, courrier, destinataires, creerConfirme } = monter();
		const moi = await creerConfirme('moi@example.com', 'moi');
		const apiEnPanne = new ClientApiResume({
			baseUrl: 'http://api.test/',
			jeton: JETON,
			fetch: () => Promise.reject(new Error('réseau coupé'))
		});
		const identifiants = new Identifiants(comptes, jetons, sessions, courrier, apiEnPanne, destinataires);

		await identifiants.demanderChangementAdresse(moi, ACTUEL, 'nouvelle@example.com', ORIGINE);
		const jeton = jetonDuLien(courrier.envoyes.at(-1)!.texte);
		const resultat = await identifiants.confirmerAdresse(jeton, ORIGINE);

		expect(resultat).toMatchObject({
			ancienne: 'moi@example.com',
			nouvelle: 'nouvelle@example.com',
			destinatairesARevoir: true
		});
		expect(comptes.parId(moi.id)?.email).toBe('nouvelle@example.com');
		// Le lien reste consommé une seule fois, comme avant la panne.
		await expect(identifiants.confirmerAdresse(jeton, ORIGINE)).rejects.toBeInstanceOf(ErreurConfirmation);
		// L'API étant illisible, on ne sait pas si l'ancienne était destinataire : rien n'est mis en attente.
		expect(destinataires.enAttente(moi.id)).toEqual([]);
		expect(courrier.envoyes.filter((e) => e.destinataire === 'nouvelle@example.com')).toHaveLength(1);
	});
});
