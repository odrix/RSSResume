import { copyFileSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { CATALOGUE_DEMO, FausseApi, GABARITS_DEMO } from '../../../mock/faux-api.js';
import { PROFIL_PAR_DEFAUT } from '#lib/profil.js';
import { ClientApiResume } from './api-resume.js';
import { ouvrirBase } from './base.js';
import { Comptes } from './comptes.js';
import { CourrierAbsent, CourrierJournal } from './courrier.js';
import { Inscription, ErreurInscription, type SaisieInscription } from './inscription.js';
import { DUREE_JETON_EMAIL_MS, ErreurConfirmation, JetonsEmail } from './jetons-email.js';
import { EMAIL_ADMIN, FauxHacheur, JETON, ORIGINE, jetonDuLien, monter } from './outils-test.js';

const SAISIE: SaisieInscription = {
	email: 'Moi@Example.com',
	prenom: ' Adrien ',
	profil: '',
	metier: 'autre'
};

/** Le gabarit `decideur` de la fausse API : régime, axes et catégories qui diffèrent tous
 * du profil d'avant. */
const CTO = GABARITS_DEMO.find((gabarit) => gabarit.metier === 'cto')!;

const SUJET_BIENVENUE = 'Bienvenue sur RSSResume';

async function echec<E extends Error>(promesse: Promise<unknown>, type: new (...a: never[]) => E): Promise<E> {
	try {
		await promesse;
	} catch (erreur) {
		expect(erreur).toBeInstanceOf(type);
		return erreur as E;
	}
	throw new Error("l'appel n'a pas échoué");
}

describe('Inscription', () => {
	it("crée un compte en attente et envoie le lien, sans profil ni alerte", async () => {
		const { inscription, comptes, courrier, fausseApi } = monter();
		const utilisateur = await inscription.inscrire(SAISIE, ORIGINE);

		expect(utilisateur.confirme).toBe(false);
		expect(comptes.lister()).toHaveLength(1);
		expect(fausseApi.requetes).toHaveLength(0);
		expect(courrier.envoyes).toHaveLength(1);
		const [lien] = courrier.envoyes;
		expect(lien.destinataire).toBe('moi@example.com');
		expect(lien.texte).toContain(`${ORIGINE}/confirmer/`);
		expect(jetonDuLien(lien.texte)).toMatch(/^[A-Za-z0-9_-]{43}$/);
	});

	it('à la confirmation, crée le profil, confirme le compte et alerte l’administrateur', async () => {
		const { inscription, comptes, courrier, fausseApi } = monter();
		await inscription.inscrire(SAISIE, ORIGINE);
		const jeton = jetonDuLien(courrier.envoyes[0].texte);

		const confirme = await inscription.confirmer(jeton, ORIGINE);
		expect(confirme.confirme).toBe(true);
		expect(fausseApi.profils.get('moi')).toMatchObject({
			profil: PROFIL_PAR_DEFAUT,
			stack: [],
			email: ['moi@example.com'],
			prenom: 'Adrien'
		});
		expect(comptes.brouillon(confirme.id)).toEqual({ profil: '', prenom: '', gabarit: null });
		const alertes = courrier.envoyes.filter((m) => m.destinataire === EMAIL_ADMIN);
		expect(alertes).toHaveLength(1);
		expect(alertes[0].sujet).toContain('moi');

		// Usage unique.
		await echec(inscription.confirmer(jeton, ORIGINE), ErreurConfirmation);
	});

	it('garde le texte de profil saisi jusqu’à la confirmation', async () => {
		const { inscription, courrier, fausseApi } = monter();
		await inscription.inscrire({ ...SAISIE, profil: 'RSSI' }, ORIGINE);
		await inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE);
		expect(fausseApi.profils.get('moi')?.profil).toBe('RSSI');
	});

	it('à la confirmation, crée le profil du gabarit choisi : texte, axes, catégories, régime, stack', async () => {
		const { inscription, courrier, fausseApi } = monter();
		// Les gabarits livrés n'ont pas encore de stack ; l'API l'expose pourtant.
		const stack = ['Traefik', { nom: 'Keycloak', alias: ['RH-SSO'] }];
		fausseApi.gabarits = GABARITS_DEMO.map((gabarit) => (gabarit.metier === 'cto' ? { ...gabarit, stack } : gabarit));
		await inscription.inscrire({ ...SAISIE, metier: 'cto' }, ORIGINE);
		// Rien côté API avant la confirmation, sinon la lecture des gabarits.
		expect(fausseApi.requetes.map((r) => `${r.method} ${new URL(r.url).pathname}`)).toEqual([
			'GET /api/v1/gabarits'
		]);
		await inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE);

		expect(fausseApi.profils.get('moi')).toMatchObject({
			profil: CTO.profil,
			stack,
			securite: 'decideur',
			axes: CTO.axes,
			categories: CTO.categories,
			email: ['moi@example.com'],
			prenom: 'Adrien'
		});
		const creation = fausseApi.requetes.find((r) => r.method === 'POST')!;
		// Le métier choisi n'est pas une propriété du profil : il ne part pas à l'API,
		// mais le gabarit, si, pour que l'administration nomme le profil.
		expect(await creation.json()).not.toHaveProperty('metier');
		expect(fausseApi.profils.get('moi')!.gabarit).toEqual({ metier: 'cto', libelle: CTO.libelle });
	});

	it('met le gabarit à null quand le métier choisi a disparu du catalogue entre-temps', async () => {
		const env = monter();
		const { courrier, fausseApi } = env;
		// Sans cache des gabarits : le catalogue relu à la confirmation est le nouveau.
		const apiSansCache = new ClientApiResume({
			baseUrl: 'http://api.test/',
			jeton: JETON,
			fetch: fausseApi.traiter,
			dureeGabaritsMs: 0
		});
		const inscription = new Inscription(env.comptes, env.jetons, apiSansCache, courrier);
		await inscription.inscrire({ ...SAISIE, metier: 'cto' }, ORIGINE);
		// Le catalogue des gabarits a changé depuis l'inscription.
		fausseApi.gabarits = GABARITS_DEMO.filter((gabarit) => gabarit.metier !== 'cto');
		await inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE);
		expect(fausseApi.profils.get('moi')!.gabarit).toBeNull();
	});

	it('garde le texte retouché, avec les réglages du gabarit', async () => {
		const { inscription, courrier, fausseApi } = monter();
		await inscription.inscrire({ ...SAISIE, metier: 'cto', profil: ' CTO, surtout la donnée. ' }, ORIGINE);
		await inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE);
		expect(fausseApi.profils.get('moi')).toMatchObject({
			profil: 'CTO, surtout la donnée.',
			securite: 'decideur',
			axes: CTO.axes,
			categories: CTO.categories
		});
	});

	it('« Autre » crée le profil d’avant : texte par défaut, sans axes ni catégories', async () => {
		const { inscription, courrier, fausseApi } = monter();
		await inscription.inscrire(SAISIE, ORIGINE);
		// « Autre » n'a rien à vérifier : l'API n'est pas appelée.
		expect(fausseApi.requetes).toHaveLength(0);
		await inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE);

		const profil = fausseApi.profils.get('moi')!;
		expect(profil).toMatchObject({ profil: PROFIL_PAR_DEFAUT, securite: 'exploitant' });
		expect(profil).not.toHaveProperty('axes');
		expect(profil).not.toHaveProperty('categories');
		const corps = await fausseApi.requetes.find((r) => r.method === 'POST')!.json();
		expect(corps).not.toHaveProperty('axes');
		expect(corps).not.toHaveProperty('categories');
	});

	it.each([
		['astronaute', 'inconnu'],
		['', 'vide']
	])('refuse un métier inconnu, sans rien créer (%s, %s)', async (metier) => {
		const { inscription, comptes, courrier } = monter();
		const erreur = await echec(inscription.inscrire({ ...SAISIE, metier }, ORIGINE), ErreurInscription);
		expect(erreur.champ).toBe('metier');
		expect(comptes.lister()).toHaveLength(0);
		expect(courrier.envoyes).toHaveLength(0);
	});

	it('refuse l’inscription quand les gabarits sont injoignables', async () => {
		const { comptes, jetons, courrier } = monter();
		const enPanne = new ClientApiResume({
			baseUrl: 'http://api.test',
			jeton: 'x',
			fetch: () => Promise.reject(new TypeError('fetch failed'))
		});
		const inscription = new Inscription(comptes, jetons, enPanne, courrier);
		const erreur = await echec(inscription.inscrire({ ...SAISIE, metier: 'cto' }, ORIGINE), ErreurInscription);
		expect(erreur.champ).toBe('general');
		expect(erreur.message).toMatch(/indisponible/);
		expect(comptes.lister()).toHaveLength(0);
		expect(courrier.envoyes).toHaveLength(0);
	});

	it('envoie la bienvenue une seule fois, à la confirmation', async () => {
		const { inscription, comptes, jetons, courrier } = monter();
		await inscription.inscrire({ ...SAISIE, metier: 'cto' }, ORIGINE);
		const bienvenues = () => courrier.envoyes.filter((m) => m.sujet === SUJET_BIENVENUE);
		expect(bienvenues()).toHaveLength(0);

		const jeton = jetonDuLien(courrier.envoyes[0].texte);
		const confirme = await inscription.confirmer(jeton, ORIGINE);
		expect(bienvenues()).toHaveLength(1);
		const [bienvenue] = bienvenues();
		expect(bienvenue.destinataire).toBe('moi@example.com');
		expect(bienvenue.texte).toContain(`${ORIGINE}/profil`);
		expect(bienvenue.texte).toContain('04:00');
		expect(bienvenue.texte).toContain(CTO.libelle);

		// Le même lien ne sert plus ; un nouveau lien sur un compte déjà confirmé n'écrit rien.
		const avant = courrier.envoyes.length;
		await echec(inscription.confirmer(jeton, ORIGINE), ErreurConfirmation);
		const reemis = jetons.emettre(confirme.id, 'moi@example.com', 'inscription');
		expect((await inscription.confirmer(reemis, ORIGINE)).confirme).toBe(true);
		expect(courrier.envoyes).toHaveLength(avant);
		expect(comptes.parId(confirme.id)?.confirme).toBe(true);
	});

	it('la bienvenue part sans heure quand le passage est injoignable', async () => {
		const { comptes, jetons, courrier, fausseApi } = monter();
		const sansPassage = new ClientApiResume({
			baseUrl: 'http://api.test',
			jeton: JETON,
			fetch: (entree, init) =>
				String(entree).endsWith('/api/v1/passage')
					? Promise.reject(new TypeError('fetch failed'))
					: fausseApi.traiter(entree, init)
		});
		const inscription = new Inscription(comptes, jetons, sansPassage, courrier);
		await inscription.inscrire(SAISIE, ORIGINE);
		await inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE);

		const bienvenue = courrier.envoyes.find((m) => m.sujet === SUJET_BIENVENUE)!;
		expect(bienvenue.texte).toContain('après le passage quotidien');
		expect(bienvenue.texte).not.toContain('04:00');
		expect(fausseApi.profils.has('moi')).toBe(true);
	});

	it('la bienvenue part sans heure quand le passage renvoie un corps illisible', async () => {
		const { comptes, jetons, courrier, fausseApi } = monter();
		const passageIllisible = new ClientApiResume({
			baseUrl: 'http://api.test',
			jeton: JETON,
			fetch: async (entree, init) =>
				String(entree).endsWith('/api/v1/passage')
					? new Response('<html>passerelle</html>', { status: 200 })
					: fausseApi.traiter(entree, init)
		});
		const inscription = new Inscription(comptes, jetons, passageIllisible, courrier);
		await inscription.inscrire(SAISIE, ORIGINE);
		// Le compte est confirmé et le jeton consommé avant la lecture de l'heure : une erreur
		// ici serait une 500 sans bienvenue, jamais rattrapée.
		const confirme = await inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE);

		expect(confirme.confirme).toBe(true);
		const bienvenue = courrier.envoyes.find((m) => m.sujet === SUJET_BIENVENUE)!;
		expect(bienvenue.texte).toContain('après le passage quotidien');
	});

	it('refuse un lien expiré au bout de 24 heures', async () => {
		const h = { t: 1_800_000_000_000 };
		const { inscription, courrier, fausseApi } = monter(() => h.t);
		await inscription.inscrire(SAISIE, ORIGINE);
		h.t += DUREE_JETON_EMAIL_MS;
		await echec(inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE), ErreurConfirmation);
		expect(fausseApi.profils.size).toBe(0);
	});

	it('refuse un jeton inconnu, ou celui d’un destinataire', async () => {
		const { inscription, jetons, creerConfirme } = monter();
		await echec(inscription.confirmer('inconnu', ORIGINE), ErreurConfirmation);
		const moi = await creerConfirme('moi@example.com', 'moi');
		const autreObjet = jetons.emettre(moi.id, 'moi@example.com', 'destinataire');
		await echec(inscription.confirmer(autreObjet, ORIGINE), ErreurConfirmation);
	});

	it('garde le lien utilisable quand l’API est indisponible', async () => {
		const { comptes, jetons, courrier, inscription, fausseApi } = monter();
		await inscription.inscrire(SAISIE, ORIGINE);
		const jeton = jetonDuLien(courrier.envoyes[0].texte);
		const enPanne = new ClientApiResume({
			baseUrl: 'http://api.test',
			jeton: 'x',
			fetch: () => Promise.reject(new TypeError('fetch failed'))
		});
		await echec(new Inscription(comptes, jetons, enPanne, courrier).confirmer(jeton, ORIGINE), ErreurConfirmation);
		expect(comptes.lister()[0].confirme).toBe(false);

		await inscription.confirmer(jeton, ORIGINE);
		expect(fausseApi.profils.has('moi')).toBe(true);
	});

	it('ne confirme pas quand le username est déjà pris côté API', async () => {
		const { inscription, api, courrier, comptes } = monter();
		await api.creerProfil('moi', { profil: 'déjà là', stack: [], email: [], prenom: '', securite: 'exploitant' });
		await inscription.inscrire(SAISIE, ORIGINE);
		const erreur = await echec(
			inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE),
			ErreurConfirmation
		);
		expect(erreur.message).toMatch(/déjà utilisé/);
		expect(comptes.lister()[0].confirme).toBe(false);
	});

	it('un 409 sur un compte confirmé entre-temps rend le succès et consomme le jeton', async () => {
		const { inscription, api, comptes, jetons, courrier, fausseApi } = monter();
		await inscription.inscrire({ ...SAISIE, metier: 'cto' }, ORIGINE);
		const jeton = jetonDuLien(courrier.envoyes[0].texte);
		const compte = comptes.parEmail('moi@example.com')!;

		// Le premier envoi simultané a abouti pendant que le second était en vol vers l'API :
		// le profil existe déjà côté API, et le compte vient de passer confirmé.
		await api.creerProfil('moi', { profil: 'déjà là', stack: [], email: [], prenom: '', securite: 'exploitant' });
		const enCourse = new ClientApiResume({
			baseUrl: 'http://api.test',
			jeton: JETON,
			fetch: (entree, init) => {
				const requete = new Request(entree, init);
				if (requete.method === 'POST' && new URL(requete.url).pathname === '/api/v1/profils') {
					comptes.confirmer(compte.id);
				}
				return fausseApi.traiter(entree, init);
			}
		});
		const perdant = new Inscription(comptes, jetons, enCourse, courrier);

		const resultat = await perdant.confirmer(jeton, ORIGINE);
		expect(resultat.confirme).toBe(true);
		expect(fausseApi.profils.has('moi')).toBe(true);

		// Le jeton est consommé : le lien ne sert plus.
		expect(jetons.lire(jeton)).toBeNull();
		await echec(perdant.confirmer(jeton, ORIGINE), ErreurConfirmation);

		// L'envoi perdant n'a rien renvoyé : ni alerte à l'administrateur, ni bienvenue,
		// partis une seule fois avec le premier envoi.
		expect(courrier.envoyes.filter((m) => m.destinataire === EMAIL_ADMIN)).toHaveLength(0);
		expect(courrier.envoyes.filter((m) => m.sujet === SUJET_BIENVENUE)).toHaveLength(0);
		expect(courrier.envoyes).toHaveLength(1);
	});

	it('à la confirmation, écarte une catégorie du gabarit disparue du catalogue', async () => {
		const { inscription, courrier, fausseApi } = monter();
		await inscription.inscrire({ ...SAISIE, metier: 'cto' }, ORIGINE);

		// Le catalogue est réimporté entre-temps, sans « Cybersécurité ».
		fausseApi.catalogue = CATALOGUE_DEMO.filter((categorie) => categorie.libelle !== 'Cybersécurité');

		const confirme = await inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE);
		expect(confirme.confirme).toBe(true);
		expect(fausseApi.profils.get('moi')?.categories).toEqual(['Tech generaliste']);

		// Deux POST : le premier refusé (422), le second avec les catégories restantes.
		const posts = fausseApi.requetes.filter((r) => r.method === 'POST');
		expect(posts).toHaveLength(2);
		expect(await posts[0].json()).toMatchObject({ categories: CTO.categories });
		expect(await posts[1].json()).toMatchObject({ categories: ['Tech generaliste'] });
	});

	it('à la confirmation, sans plus aucune catégorie servie, crée le profil sans clé categories', async () => {
		const { inscription, courrier, fausseApi } = monter();
		await inscription.inscrire({ ...SAISIE, metier: 'cto' }, ORIGINE);

		// Toutes les catégories du gabarit ont disparu du catalogue réimporté.
		fausseApi.catalogue = CATALOGUE_DEMO.filter((categorie) => !CTO.categories.includes(categorie.libelle));

		const confirme = await inscription.confirmer(jetonDuLien(courrier.envoyes[0].texte), ORIGINE);
		expect(confirme.confirme).toBe(true);
		// Profil sans catégories : il suivra tout le catalogue.
		expect(fausseApi.profils.get('moi')).not.toHaveProperty('categories');

		const posts = fausseApi.requetes.filter((r) => r.method === 'POST');
		expect(posts).toHaveLength(2);
		expect(await posts[1].json()).not.toHaveProperty('categories');
	});

	it('refuse une saisie invalide sans rien créer', async () => {
		const { inscription, comptes, courrier } = monter();
		const erreur = await echec(
			inscription.inscrire({ ...SAISIE, email: 'pas-une-adresse' }, ORIGINE),
			ErreurInscription
		);
		expect(erreur.champ).toBe('email');
		expect(comptes.lister()).toHaveLength(0);
		expect(courrier.envoyes).toHaveLength(0);
	});

	it('refuse une adresse déjà réservée, même en attente', async () => {
		const { inscription } = monter();
		await inscription.inscrire(SAISIE, ORIGINE);
		const erreur = await echec(
			inscription.inscrire({ ...SAISIE, email: 'MOI@example.com' }, ORIGINE),
			ErreurInscription
		);
		expect(erreur.champ).toBe('email');
	});

	it("dérive le username de la partie locale de l'email, normalisée et rendue unique", async () => {
		const { inscription, comptes } = monter();
		const premier = await inscription.inscrire(SAISIE, ORIGINE);
		expect(premier.username).toBe('moi');

		// Même partie locale, autre domaine : un suffixe rend le username unique.
		const autre = await inscription.inscrire({ ...SAISIE, email: 'Moi@autre.fr' }, ORIGINE);
		expect(autre.username).toBe('moi1');

		// Majuscules, points, « + » : ramenés aux caractères autorisés.
		const dernier = await inscription.inscrire({ ...SAISIE, email: 'Jean.Dupont+veille@Example.com' }, ORIGINE);
		expect(dernier.username).toBe('jean-dupont-veille');
		expect(comptes.lister().map((c) => c.username).sort()).toEqual(['jean-dupont-veille', 'moi', 'moi1']);
	});

	it('crée le compte sans mot de passe : la connexion se fera par lien magique tant qu’aucun n’est choisi', async () => {
		const { inscription, comptes } = monter();
		await inscription.inscrire(SAISIE, ORIGINE);
		expect(await comptes.authentifier('moi@example.com', 'une phrase de passe')).toBeNull();
	});

	it('définit le mot de passe choisi à la confirmation', async () => {
		const { inscription, comptes, courrier } = monter();
		await inscription.inscrire(SAISIE, ORIGINE);
		const jeton = jetonDuLien(courrier.envoyes[0].texte);
		await inscription.confirmer(jeton, ORIGINE, 'une phrase de passe très longue');
		expect(await comptes.authentifier('moi@example.com', 'une phrase de passe très longue')).not.toBeNull();
		expect(await comptes.authentifier('moi@example.com', 'un autre mot de passe')).toBeNull();
	});

	it('refuse un mot de passe trop court à la confirmation, sans confirmer ni consommer le lien', async () => {
		const { inscription, comptes, courrier, fausseApi } = monter();
		await inscription.inscrire(SAISIE, ORIGINE);
		const jeton = jetonDuLien(courrier.envoyes[0].texte);

		const erreur = await echec(inscription.confirmer(jeton, ORIGINE, 'court'), ErreurConfirmation);
		expect(erreur.message).toMatch(/12 caractères/);
		expect(comptes.lister()[0].confirme).toBe(false);
		expect(fausseApi.profils.size).toBe(0);

		// Le lien reste utilisable.
		const confirme = await inscription.confirmer(jeton, ORIGINE);
		expect(confirme.confirme).toBe(true);
	});

	it("libère l'adresse d'un compte abandonné depuis sept jours", async () => {
		const h = { t: 1_800_000_000_000 };
		const { inscription, comptes } = monter(() => h.t);
		await inscription.inscrire(SAISIE, ORIGINE);
		h.t += 7 * 24 * 60 * 60 * 1000 + 1;
		await inscription.inscrire({ ...SAISIE, email: 'nouveau@example.com' }, ORIGINE);
		expect(comptes.lister().map((c) => c.username)).toEqual(['nouveau']);
	});

	it('refuse l’inscription en production sans transport d’email', async () => {
		const { comptes, jetons, api } = monter();
		const fermee = new Inscription(comptes, jetons, api, new CourrierAbsent(EMAIL_ADMIN));
		const erreur = await echec(fermee.inscrire(SAISIE, ORIGINE), ErreurInscription);
		expect(erreur.champ).toBe('general');
		expect(erreur.message).toMatch(/fermées/);
		expect(comptes.lister()).toHaveLength(0);
	});

	it("supprime le compte quand le lien n'a pas pu partir", async () => {
		const { comptes, jetons, api } = monter();
		class CourrierEnPanne extends CourrierJournal {
			protected override async transmettre(): Promise<boolean> {
				return false;
			}
		}
		const inscription = new Inscription(comptes, jetons, api, new CourrierEnPanne(EMAIL_ADMIN, false));
		const erreur = await echec(inscription.inscrire(SAISIE, ORIGINE), ErreurInscription);
		expect(erreur.champ).toBe('general');
		expect(comptes.lister()).toHaveLength(0);
	});

	it('renvoie un nouveau lien à un compte en attente, et rien aux autres', async () => {
		const { inscription, courrier, creerConfirme } = monter();
		await inscription.inscrire(SAISIE, ORIGINE);
		const premier = jetonDuLien(courrier.envoyes[0].texte);
		await inscription.renvoyer('MOI@example.com', ORIGINE);
		expect(courrier.envoyes).toHaveLength(2);
		const second = jetonDuLien(courrier.envoyes[1].texte);

		// Seul le dernier lien fonctionne.
		await echec(inscription.confirmer(premier, ORIGINE), ErreurConfirmation);
		await inscription.confirmer(second, ORIGINE);

		await creerConfirme('autre@example.com', 'autre');
		const avant = courrier.envoyes.length;
		await inscription.renvoyer('autre@example.com', ORIGINE);
		await inscription.renvoyer('inconnu@example.com', ORIGINE);
		await inscription.renvoyer('moi@example.com', ORIGINE);
		expect(courrier.envoyes).toHaveLength(avant);
	});

	it("sur une base fichier, garde le compte en attente et son lien dans le .sqlite principal (redémarrage brutal simulé)", async () => {
		// Base fichier, pas :memory: : le sidecar -wal existe vraiment.
		const dossier = mkdtempSync(join(tmpdir(), 'rssresume-inscription-'));
		const chemin = join(dossier, 'comptes.sqlite');
		const base = ouvrirBase(chemin);
		const comptes = new Comptes(base, EMAIL_ADMIN, new FauxHacheur());
		const jetons = new JetonsEmail(base);
		const fausseApi = new FausseApi(JETON);
		const api = new ClientApiResume({ baseUrl: 'http://api.test/', jeton: JETON, fetch: fausseApi.traiter });
		const courrier = new CourrierJournal(EMAIL_ADMIN, false);
		const inscription = new Inscription(comptes, jetons, api, courrier);

		await inscription.inscrire(SAISIE, ORIGINE);
		const jeton = jetonDuLien(courrier.envoyes[0].texte);

		// Redémarrage brutal simulé : le process meurt sans fermer la base, et le sidecar
		// -wal est perdu. Seul le fichier .sqlite principal, copié à ce moment, est conservé.
		const copie = join(dossier, 'copie.sqlite');
		copyFileSync(chemin, copie);
		base.close();
		rmSync(`${chemin}-wal`, { force: true });
		rmSync(`${chemin}-shm`, { force: true });

		// À froid, sur le .sqlite seul : le compte en attente est là, et le lien reçu
		// confirme toujours le compte.
		const baseRelue = ouvrirBase(copie);
		const comptesRelus = new Comptes(baseRelue, EMAIL_ADMIN, new FauxHacheur());
		const inscriptionRelue = new Inscription(comptesRelus, new JetonsEmail(baseRelue), api, courrier);
		expect(comptesRelus.parEmail('moi@example.com')?.confirme).toBe(false);
		const confirme = await inscriptionRelue.confirmer(jeton, ORIGINE);
		expect(confirme.confirme).toBe(true);
		expect(fausseApi.profils.has('moi')).toBe(true);
		baseRelue.close();
	});
});
