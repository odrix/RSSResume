import { describe, expect, it } from 'vitest';
import { GABARITS_DEMO, VOIX_DEMO } from '../../mock/faux-api.js';
import {
	categoriesACocher,
	depuisGabarit,
	depuisLignes,
	depuisLignesAxes,
	erreurSaisieProfil,
	gabaritOfficiel,
	libelleVoix,
	lireFormulaireProfil,
	neSuitQueDesAlertes,
	PROFIL_PAR_DEFAUT,
	REGIMES,
	saisieAReafficher,
	slugAxe,
	versLignes,
	versLignesAxes,
	type CategoriesProposees,
	type ProfilSaisi
} from './profil.js';

/** Un formulaire qui montre les catégories et les axes, comme la page quand l'API les sert. */
function formulaireComplet(cochees: string[], axes: [string, string, string][]): FormData {
	const donnees = new FormData();
	donnees.set('profil', 'QA');
	donnees.set('categories_editees', '1');
	for (const libelle of ['Tech', 'Cybersécurité', 'Veille concurrentielle']) {
		donnees.append('categories_proposees', libelle);
	}
	for (const libelle of cochees) donnees.append('categories', libelle);
	donnees.set('axes_edites', '1');
	for (const [slug, libelle, description] of axes) {
		donnees.append('axe_slug', slug);
		donnees.append('axe_libelle', libelle);
		donnees.append('axe_description', description);
	}
	return donnees;
}

describe('catégories et axes du formulaire de profil', () => {
	it('relit les catégories cochées et les axes, en ignorant les lignes vides', () => {
		const saisie = lireFormulaireProfil(
			formulaireComplet(
				['Tech', 'Veille concurrentielle'],
				[
					['tests', ' Tests ', ' outillage, méthodes '],
					['', '', ''],
					['', 'Qualité', 'revue de code'],
					['', '  ', '  ']
				]
			)
		);
		expect(saisie.categories).toEqual(['Tech', 'Veille concurrentielle']);
		expect(saisie.axes).toEqual([
			{ slug: 'tests', libelle: 'Tests', description: 'outillage, méthodes' },
			{ slug: 'qualite', libelle: 'Qualité', description: 'revue de code' }
		]);
	});

	it("n'envoie ni axes ni catégories quand la page ne les a pas montrés", () => {
		const donnees = new FormData();
		donnees.set('profil', 'QA');
		// Sans marqueur, une case égarée ne suffit pas à réécrire l'abonnement.
		donnees.append('categories', 'Tech');
		const saisie = lireFormulaireProfil(donnees);
		expect(saisie).not.toHaveProperty('axes');
		expect(saisie).not.toHaveProperty('categories');
	});

	it('relit le gabarit d’où part le formulaire, et sinon ne le touche pas', () => {
		const donnees = formulaireComplet(['Tech'], []);
		donnees.set('gabarit_metier', 'rssi');
		donnees.set('gabarit_libelle', 'RSSI');
		expect(lireFormulaireProfil(donnees).gabarit).toEqual({ metier: 'rssi', libelle: 'RSSI' });
		// Sans les champs cachés, `undefined` : l'enregistrement garde celui du profil.
		expect(lireFormulaireProfil(formulaireComplet(['Tech'], []))).not.toHaveProperty('gabarit');
	});

	it('tout coché : la clé est retirée, pour suivre aussi les catégories futures', () => {
		const saisie = lireFormulaireProfil(formulaireComplet(['Tech', 'Cybersécurité', 'Veille concurrentielle'], []));
		expect(saisie.categories).toBeNull();
		expect(saisie.axes).toEqual([]);
		expect(erreurSaisieProfil(saisie)).toBeNull();
	});

	it('refuse aucune catégorie cochée, que l’API lirait comme « tout »', () => {
		const saisie = lireFormulaireProfil(formulaireComplet([], []));
		expect(saisie.categories).toEqual([]);
		expect(erreurSaisieProfil(saisie)).toMatchObject({ champ: 'categories' });
	});

	it('garde le slug d’un axe existant, même renommé, et en fabrique un distinct pour un nouveau', () => {
		expect(
			depuisLignesAxes([
				{ slug: 'qualite', libelle: 'Qualité logicielle', description: 'tests' },
				{ slug: '', libelle: 'Qualité', description: 'revue' },
				{ slug: '', libelle: 'Qualité', description: 'outillage' }
			]).map((axe) => axe.slug)
		).toEqual(['qualite', 'qualite-2', 'qualite-3']);
		for (const [libelle, attendu] of [
			['Sécurité & conformité', 'securite-conformite'],
			['5G', 'axe-5g'],
			['Q', 'axe-q'],
			['', 'axe'],
			['Une rubrique au nom vraiment très long', 'une-rubrique-au-nom-vrai']
		]) {
			const slug = slugAxe(libelle);
			expect(slug).toBe(attendu);
			// Le motif exact de `rssresume/axes.py`.
			expect(slug).toMatch(/^[a-z][a-z0-9-]{1,23}$/);
		}
		expect(slugAxe('Une rubrique au nom vraiment très long', ['une-rubrique-au-nom-vrai'])).toBe(
			'une-rubrique-au-nom-vr-2'
		);
	});

	it('complète les axes du profil par des lignes libres, jusqu’à six', () => {
		const lignes = versLignesAxes([{ slug: 'tests', libelle: 'Tests', description: 'outillage' }]);
		expect(lignes).toHaveLength(6);
		expect(lignes[0]).toEqual({ slug: 'tests', libelle: 'Tests', description: 'outillage' });
		expect(lignes[5]).toEqual({ slug: '', libelle: '', description: '' });
	});

	it('ne retient du gabarit que le libellé de la liste officielle', () => {
		expect(gabaritOfficiel(GABARITS_DEMO, 'rssi')).toEqual({
			metier: 'rssi',
			libelle: GABARITS_DEMO.find((g) => g.metier === 'rssi')!.libelle
		});
		// Un métier qui n'est plus proposé ne passe pas : ce serait un libellé hors catalogue.
		expect(gabaritOfficiel(GABARITS_DEMO, 'inconnu')).toBeNull();
		expect(gabaritOfficiel([], 'rssi')).toBeNull();
	});

	it('repartir d’un gabarit remplace texte, régime, axes et catégories, et garde le reste', () => {
		const rssi = GABARITS_DEMO.find((gabarit) => gabarit.metier === 'rssi')!;
		expect(depuisGabarit(ACTUEL, rssi, proposees(...rssi.categories, 'Tech'))).toEqual({
			profil: rssi.profil,
			stack: ['PostgreSQL'],
			email: ['moi@example.com'],
			prenom: 'Camille',
			securite: rssi.securite,
			// Le gabarit ne change pas la voix : celle du profil est gardée.
			voix: 'louise',
			axes: rssi.axes,
			categories: rssi.categories,
			gabarit: { metier: rssi.metier, libelle: rssi.libelle }
		});
		expect(depuisGabarit(null, rssi, null)).toMatchObject({ stack: [], email: [], prenom: '', profil: rssi.profil });
	});

	it('ne reprend du gabarit que les catégories proposées, sous leur libellé proposé', () => {
		const gabarit = { ...GABARITS_DEMO[0], categories: ['cybersecurite', 'Veille interne', 'Inconnue'] };
		expect(depuisGabarit(ACTUEL, gabarit, proposees('Tech', 'Cybersécurité')).categories).toEqual([
			'Cybersécurité'
		]);
		// Aucune visible : tout coché plutôt que rien, que l'enregistrement refuserait.
		const sansVisible = depuisGabarit(ACTUEL, gabarit, proposees('Tech'));
		expect(sansVisible.categories).toBeNull();
	});

	it('garde les catégories du profil quand la page ne peut pas les montrer', () => {
		const rssi = GABARITS_DEMO.find((gabarit) => gabarit.metier === 'rssi')!;
		for (const masquees of [null, { ouvert: true, categories: [] }, proposees()]) {
			expect(depuisGabarit(ACTUEL, rssi, masquees).categories).toEqual(['Tech']);
			expect(depuisGabarit({ ...ACTUEL, categories: undefined }, rssi, masquees).categories).toBeUndefined();
		}
	});

	it('après un refus, ne réaffiche que les slugs des axes existants', () => {
		const donnees = formulaireComplet(
			['Tech'],
			[
				['tests', 'Tests', 'outillage'],
				['', 'Qualté', 'revue de code']
			]
		);
		const saisie = lireFormulaireProfil(donnees);
		// Le slug fabriqué part à l'API…
		expect(saisie.axes?.map((axe) => axe.slug)).toEqual(['tests', 'qualte']);
		// … mais pas dans la page réaffichée : il serait sinon figé au prochain envoi.
		const reaffichee = saisieAReafficher(saisie, donnees);
		expect(reaffichee.axes?.map((axe) => axe.slug)).toEqual(['tests', '']);
		expect(reaffichee.categories).toEqual(['Tech']);

		const corrige = formulaireComplet(
			['Tech'],
			reaffichee.axes!.map((axe): [string, string, string] => [
				axe.slug,
				axe.libelle === 'Qualté' ? 'Qualité' : axe.libelle,
				axe.description
			])
		);
		expect(lireFormulaireProfil(corrige).axes?.map((axe) => axe.slug)).toEqual(['tests', 'qualite']);
	});
});

const ACTUEL: ProfilSaisi = {
	profil: 'Mon texte',
	stack: ['PostgreSQL'],
	email: ['moi@example.com'],
	prenom: 'Camille',
	securite: 'curieux',
	voix: 'louise',
	axes: [{ slug: 'a', libelle: 'A', description: 'a' }],
	categories: ['Tech']
};

function proposees(...libelles: string[]): CategoriesProposees {
	return {
		ouvert: false,
		categories: libelles.map((libelle) => ({ libelle, description: `${libelle}.`, privee: false }))
	};
}

describe('categoriesACocher', () => {
	it('rend les catégories à cocher triées naturellement, comme la journée et l’email', () => {
		expect(
			categoriesACocher(proposees('Cybersécurité', '11 - Veille', '2 - Alertes')).map(
				(c) => c.libelle
			)
		).toEqual(['2 - Alertes', '11 - Veille', 'Cybersécurité']);
	});

	it('rend rien quand le catalogue est ouvert ou absent', () => {
		expect(categoriesACocher({ ouvert: true, categories: [] })).toEqual([]);
		expect(categoriesACocher(null)).toEqual([]);
	});
});

describe('formulaire de profil', () => {
	it('relit texte, prénom, adresses et stack', () => {
		const donnees = new FormData();
		donnees.set('profil', '  CTO d’un SaaS  ');
		donnees.set('prenom', ' Adrien ');
		donnees.set('email', 'a@example.com\nb@example.com, c@example.com;');
		donnees.set('securite', 'decideur');
		donnees.set('voix', 'henri');
		for (const [nom, alias] of [
			['Traefik', ''],
			['Keycloak', 'RH-SSO, Red Hat SSO'],
			['', 'ignoré sans nom']
		]) {
			donnees.append('stack_nom', nom);
			donnees.append('stack_alias', alias);
		}
		expect(lireFormulaireProfil(donnees)).toEqual({
			profil: 'CTO d’un SaaS',
			prenom: 'Adrien',
			email: ['a@example.com', 'b@example.com', 'c@example.com'],
			stack: ['Traefik', { nom: 'Keycloak', alias: ['RH-SSO', 'Red Hat SSO'] }],
			securite: 'decideur',
			voix: 'henri'
		});
	});

	it('rend des champs vides quand rien n’est saisi', () => {
		expect(lireFormulaireProfil(new FormData())).toEqual({
			profil: '',
			prenom: '',
			email: [],
			stack: [],
			securite: 'exploitant',
			voix: ''
		});
	});

	it('fait l’aller-retour entre la stack et les lignes de l’éditeur', () => {
		const stack = ['Traefik', { nom: 'Keycloak', alias: ['RH-SSO'] }, { nom: 'Nginx' }];
		expect(versLignes(stack)).toEqual([
			{ nom: 'Traefik', alias: '' },
			{ nom: 'Keycloak', alias: 'RH-SSO' },
			{ nom: 'Nginx', alias: '' }
		]);
		expect(depuisLignes(versLignes(stack))).toEqual(['Traefik', { nom: 'Keycloak', alias: ['RH-SSO'] }, 'Nginx']);
	});
});

describe('REGIMES', () => {
	it('propose quatre régimes, dont la valeur « aucun »', () => {
		expect(REGIMES.map((regime) => regime.valeur)).toEqual([
			'exploitant',
			'decideur',
			'curieux',
			'aucun'
		]);
		const aucun = REGIMES.find((regime) => regime.valeur === 'aucun')!;
		expect(aucun.libelle).toBe('Aucun');
		expect(aucun.explication).toContain('aucune CVE');
	});
});

describe('neSuitQueDesAlertes', () => {
	const alertes = ['1 - Alertes et avis CERT-FR ANSSI', '2 - Alertes et avis officiels'];

	it('vrai quand seules les catégories 1 et/ou 2 sont cochées', () => {
		expect(neSuitQueDesAlertes([alertes[0]])).toBe(true);
		expect(neSuitQueDesAlertes([alertes[1]])).toBe(true);
		expect(neSuitQueDesAlertes(alertes)).toBe(true);
	});

	it('faux dès qu’une autre catégorie est cochée, ou sans numéro de catégorie', () => {
		expect(neSuitQueDesAlertes([alertes[0], '6 - Tech generaliste'])).toBe(false);
		expect(neSuitQueDesAlertes(['Tech generaliste'])).toBe(false);
		expect(neSuitQueDesAlertes(['11 - Qualité logicielle et tests'])).toBe(false);
	});

	it('faux quand aucune catégorie n’est cochée : c’est le refus « aucune catégorie » qui parle', () => {
		expect(neSuitQueDesAlertes([])).toBe(false);
	});
});

describe('PROFIL_PAR_DEFAUT', () => {
	it('décrit un profil tech général, sans axe cyber en tête ni exemple de failles', () => {
		const sansAccents = PROFIL_PAR_DEFAUT.normalize('NFD')
			.replace(/[̀-ͯ]/g, '')
			.toLowerCase();
		expect(sansAccents).toContain('tech');
		expect(sansAccents).not.toContain('failles');
		expect(sansAccents).not.toContain('incidents');
		const premierAxe = sansAccents.split('\n').find((ligne) => ligne.startsWith('- '));
		expect(premierAxe).toBeDefined();
		expect(premierAxe).not.toContain('cyber');
	});
});

describe('libelleVoix', () => {
	it('nomme la voix choisie par son label du registre, le nom brut si le registre ne la connaît plus', () => {
		expect(libelleVoix(VOIX_DEMO, 'henri')).toBe('Henri (pocket-tts)');
		expect(libelleVoix(VOIX_DEMO, 'voix-retiree')).toBe('voix-retiree');
	});

	it('dit « Par défaut » avec le label de la voix de repli quand le profil n’a pas choisi', () => {
		expect(libelleVoix(VOIX_DEMO, '')).toBe('Par défaut — Marie (Mistral)');
		expect(libelleVoix([], '')).toBe('Par défaut');
	});
});
