import { render } from 'svelte/server';
import { describe, expect, it, vi } from 'vitest';
import { REGIMES, type Apercu, type CategoriesProposees, type Profil, type ProfilSaisi, type Voix } from '#lib/profil.js';
import { monter } from '#lib/server/outils-test.js';
import Page from './+page.svelte';

const PROFIL: Profil = {
	id: '3f2b8c1e-7d4a-4e9b-a0c5-1b2d3e4f5a6b',
	username: 'moi',
	profil: 'Développeuse back-end.',
	stack: [],
	email: ['moi@example.com'],
	prenom: '',
	securite: 'exploitant',
	voix: '',
	modifie_le: '2026-11-23T07:00:00+00:00'
};

/** Le registre des voix tel que `GET /api/v1/voix` le rend. */
const VOIX: Voix[] = [
	{ nom: 'marie', label: 'Marie (Mistral)', fournisseur: 'mistral', defaut: true },
	{ nom: 'henri', label: 'Henri (pocket-tts)', fournisseur: 'pockettts', defaut: false },
	{ nom: 'louise', label: 'Louise (pocket-tts)', fournisseur: 'pockettts', defaut: false }
];

const CATEGORIES: CategoriesProposees = {
	ouvert: false,
	categories: [
		{ libelle: 'Tech', description: "L'actualité technique.", privee: false },
		{ libelle: 'Qualité', description: 'Tests et outillage.', privee: false },
		{ libelle: 'Veille concurrentielle', description: 'Les mouvements des concurrents.', privee: true }
	]
};

function rendre(data: Record<string, unknown>, form: unknown = null): string {
	const props = {
		data: {
			profil: PROFIL,
			depart: PROFIL,
			gabaritApplique: null,
			erreur: null,
			enAttente: [],
			categories: CATEGORIES,
			voix: VOIX,
			gabarits: [],
			...data
		},
		form
	};
	// La page n'attend que `data` et `form` ; le reste des props de SvelteKit n'y sert pas.
	// Les marqueurs d'hydratation et les retours à la ligne du source sont retirés : les
	// assertions portent sur le texte lu, pas sur la mise en page du composant.
	return render(Page, { props } as unknown as Parameters<typeof render<typeof Page>>[1])
		.body.replace(/<!--[\s\S]*?-->/g, '')
		.replace(/\s+/g, ' ');
}

/** Les champs `<input>` du rendu dont le nom est `nom`. */
function champs(html: string, nom: string): string[] {
	return (html.match(/<input[^>]*>/g) ?? []).filter((balise) => balise.includes(`name="${nom}"`));
}

function cochees(html: string): string[] {
	return champs(html, 'categories')
		.filter((balise) => /\schecked(=""|\s|>|\/)/.test(balise))
		.map((balise) => /value="([^"]*)"/.exec(balise)![1]);
}

/** Le bloc repliable `<details>` qui contient `texte`. */
function section(html: string, texte: string): string {
	return (html.match(/<details[\s\S]*?<\/details>/g) ?? []).find((details) => details.includes(texte)) ?? '';
}

/** Un aperçu tel que l'action nommée `apercu` le rend : deux catégories, un repli,
 * des retenus triés et un « juste sous le seuil ». */
const APERCU: Apercu = {
	username: 'moi',
	jour: '2026-11-22',
	articles_lus: 7,
	retenus: 3,
	rang_jour: 2,
	limite_jour: 5,
	categories: [
		{
			categorie: 'Cybersécurité',
			seuil: 7,
			seuil_applique: 7,
			repliee: false,
			articles_lus: 4,
			articles: [
				{
					titre: 'Faille critique',
					source: 'CERT-FR',
					url: 'https://example.com/a',
					score: 9,
					thematique: 'cyber',
					angle: 'Touche votre stack.'
				},
				{
					titre: 'Campagne de phishing',
					source: 'ANSSI',
					url: 'https://example.com/b',
					score: 8,
					thematique: 'cyber',
					angle: ''
				}
			],
			juste_sous_le_seuil: [
				{
					titre: 'Mise à jour de routine',
					source: 'Vendor',
					url: 'https://example.com/c',
					score: 6,
					thematique: 'autre',
					angle: ''
				}
			]
		},
		{
			categorie: 'Tech generaliste',
			seuil: 7,
			seuil_applique: 5,
			repliee: true,
			articles_lus: 3,
			articles: [
				{
					titre: 'Nouveau framework',
					source: 'Blog tech',
					url: 'https://example.com/d',
					score: 6,
					thematique: 'stack',
					angle: 'À évaluer pour le prochain sprint.'
				}
			],
			juste_sous_le_seuil: []
		}
	]
};

/** Le bloc `<fieldset>` qui contient `texte`. */
function bloc(html: string, texte: string): string {
	return (html.match(/<fieldset[\s\S]*?<\/fieldset>/g) ?? []).find((fieldset) => fieldset.includes(texte)) ?? '';
}

describe('page Mon profil', () => {
	it('ne propose que les catégories autorisées, avec leur description', async () => {
		const { api } = monter();
		const html = rendre({ categories: await api.listerCategories('moi') });
		const proposees = champs(html, 'categories').map((balise) => /value="([^"]*)"/.exec(balise)![1]);
		expect(proposees).toContain('Veille concurrentielle');
		expect(proposees).toContain('Cybersécurité');
		// La catégorie privée d'une autre personne n'arrive jamais jusqu'à la page.
		expect(html).not.toContain('Veille interne');
		expect(html).toContain('Les mouvements des concurrents.');
		expect(html).toContain('privée, montrée à vous seul');
	});

	it('coche les catégories suivies, et toutes quand le profil n’en déclare pas', () => {
		expect(cochees(rendre({ depart: { ...PROFIL, categories: ['Qualité'] } }))).toEqual(['Qualité']);
		// Tri naturel des libellés, le même que celui de la journée et de l'email.
		expect(cochees(rendre({}))).toEqual(['Qualité', 'Tech', 'Veille concurrentielle']);
		expect(rendre({})).toContain('vous suivrez aussi les catégories ajoutées plus tard');
	});

	it('dit que tout est suivi quand le catalogue est ouvert, sans rien à cocher', () => {
		const html = rendre({ categories: { ouvert: true, categories: [] } });
		expect(champs(html, 'categories')).toEqual([]);
		expect(champs(html, 'categories_editees')).toEqual([]);
		expect(html).toContain('toutes les catégories sont suivies');
	});

	it("affiche l'erreur de validation sous le champ concerné", () => {
		const message = 'moi : catégorie « Veille interne » inconnue du catalogue.';
		const saisie: ProfilSaisi = { ...PROFIL, categories: ['Tech'] };
		const html = rendre({}, { message, saisie, champ: 'categories' });
		const categories = section(html, 'Catégories suivies');
		expect(categories).toContain(message);
		expect(champs(categories, 'categories').every((balise) => balise.includes('aria-invalid="true"'))).toBe(true);
		// Le bandeau en tête renvoie au champ sans répéter le message ; la saisie est conservée.
		expect(html.split(message)).toHaveLength(2);
		expect(cochees(html)).toEqual(['Tech']);

		const regime = rendre({}, { message: 'securite : refusé', saisie: PROFIL, champ: 'securite' });
		expect(bloc(regime, 'Régime de sécurité')).toContain('securite : refusé');
		expect(bloc(regime, 'Régime de sécurité')).toContain('aria-invalid="true"');
	});

	it('montre en tête une erreur dont le champ n’est pas sur la page', () => {
		const html = rendre({}, { message: 'flux_exclus : refusé', saisie: PROFIL, champ: 'flux_exclus' });
		expect(html).toMatch(/role="alert"[^>]*>\s*flux_exclus : refusé/);
		// Les adresses de réception ne sont plus sur la page : leur erreur reste en tête.
		const email = rendre({}, { message: 'email : refusé', saisie: PROFIL, champ: 'email' });
		expect(email).toMatch(/role="alert"[^>]*>\s*email : refusé/);
	});

	it('met le prénom en haut du formulaire, toujours visible', () => {
		const html = rendre({ depart: { ...PROFIL, prenom: 'Adrien' } });
		const prenom = html.indexOf('name="prenom"');
		expect(prenom).toBeGreaterThan(-1);
		expect(prenom).toBeLessThan(html.indexOf('name="profil"'));
		expect(champs(html, 'prenom')[0]).toContain('value="Adrien"');
	});

	it('propose le choix de la voix, « Par défaut » sélectionné sans choix du profil', () => {
		const html = rendre({});
		const select = /<select[^>]*name="voix"[\s\S]*?<\/select>/.exec(html);
		expect(select).not.toBeNull();
		const options = select![0].match(/<option[^>]*>[^<]*<\/option>/g) ?? [];
		// « Par défaut » porte le libellé de la voix de repli, puis chaque voix du registre.
		expect(options[0]).toContain('value=""');
		expect(options[0]).toContain('selected');
		expect(options[0]).toContain('Marie (Mistral)');
		expect(options.map((o) => /value="([^"]*)"/.exec(o)![1])).toEqual(['', 'henri', 'louise']);
		expect(options.filter((o) => /\sselected/.test(o))).toHaveLength(1);
	});

	it('sélectionne la voix du profil quand il en a choisie une', () => {
		const html = rendre({ depart: { ...PROFIL, voix: 'louise' } });
		const select = /<select[^>]*name="voix"[\s\S]*?<\/select>/.exec(html)![0];
		const selectionnees = select.match(/<option[^>]*selected[^>]*>/g) ?? [];
		expect(selectionnees).toHaveLength(1);
		expect(selectionnees[0]).toContain('value="louise"');
	});

	it('place le choix de la voix en dernier, après la stack et avant les boutons', () => {
		const html = rendre({});
		const voix = html.indexOf('name="voix"');
		expect(voix).toBeGreaterThan(html.indexOf('name="stack_nom"'));
		expect(voix).toBeLessThan(html.indexOf('>Enregistrer</button>'));
	});

	it('propose « Écouter un extrait » à côté de la liste, sur la voix affichée', () => {
		const html = rendre({ depart: { ...PROFIL, voix: 'louise' } });
		const select = html.indexOf('name="voix"');
		const bouton = html.indexOf('Écouter un extrait');
		expect(bouton).toBeGreaterThan(select);
		// Le lecteur porte la source de la voix affichée, sans rien télécharger (preload).
		expect(html).toContain('src="/extraits/louise.mp3"');
		expect(html).toContain('preload="none"');
	});

	it('joue l’extrait de la voix de repli quand « Par défaut » est choisi', () => {
		const html = rendre({});
		expect(html).toContain('src="/extraits/marie.mp3"');
		expect(html).toContain('Écouter un extrait');
	});

	it('garde le régime de sécurité visible, juste après le profil de veille', () => {
		const html = rendre({});
		const profil = html.indexOf('name="profil"');
		const securite = html.indexOf('name="securite"');
		expect(profil).toBeGreaterThan(-1);
		expect(securite).toBeGreaterThan(profil);
		// Toujours visible : pas dans un bloc repliable.
		expect(bloc(html, 'Régime de sécurité')).not.toHaveLength(0);
		expect(section(html, 'Régime de sécurité')).toHaveLength(0);
		// Et avant les trois sections repliables.
		expect(securite).toBeLessThan(html.indexOf('Catégories suivies'));
	});

	it('explique chaque régime de sécurité en une ligne', () => {
		const html = rendre({ depart: { ...PROFIL, securite: 'decideur' } });
		expect(champs(html, 'securite')).toHaveLength(REGIMES.length);
		for (const regime of REGIMES) expect(html).toContain(regime.explication);
		const coche = champs(html, 'securite').filter((balise) => /\schecked/.test(balise));
		expect(coche).toHaveLength(1);
		expect(coche[0]).toContain('value="decideur"');
	});

	it('avertit en régime « aucun » quand seules les catégories 1 et 2 sont cochées', () => {
		const numerotees: CategoriesProposees = {
			ouvert: false,
			categories: [
				{ libelle: '1 - Alertes et avis CERT-FR ANSSI', description: 'Avis du CERT-FR.', privee: false },
				{ libelle: '2 - Alertes et avis officiels', description: 'Les autres avis officiels.', privee: false },
				{ libelle: '6 - Tech generaliste', description: "L'actualité technique.", privee: false }
			]
		};
		const avertissement = 'votre digest serait vide';

		// Régime « aucun » + catégories 1 et 2 seules : l'avertissement s'affiche.
		const seulAlertes = rendre({
			categories: numerotees,
			depart: { ...PROFIL, securite: 'aucun', categories: ['1 - Alertes et avis CERT-FR ANSSI', '2 - Alertes et avis officiels'] }
		});
		expect(seulAlertes).toContain(avertissement);

		// Dès qu'une autre catégorie est cochée, plus d'avertissement.
		const avecAutre = rendre({
			categories: numerotees,
			depart: { ...PROFIL, securite: 'aucun', categories: ['1 - Alertes et avis CERT-FR ANSSI', '6 - Tech generaliste'] }
		});
		expect(avecAutre).not.toContain(avertissement);

		// Un autre régime avec les mêmes catégories : pas d'avertissement non plus.
		const autreRegime = rendre({
			categories: numerotees,
			depart: { ...PROFIL, securite: 'curieux', categories: ['1 - Alertes et avis CERT-FR ANSSI'] }
		});
		expect(autreRegime).not.toContain(avertissement);
	});

	it('cache les adresses de réception, resoumises telles quelles pour être conservées', () => {
		const html = rendre({ enAttente: ['nouvelle@example.com'] });
		// Pas de champ visible : pas de textarea, un seul input caché.
		expect(html).not.toContain('<textarea name="email"');
		const email = champs(html, 'email');
		expect(email).toHaveLength(1);
		expect(email[0]).toContain('type="hidden"');
		expect(email[0]).toContain('moi@example.com');
		expect(email[0]).toContain('nouvelle@example.com');
	});

	it('replie par défaut les catégories, les rubriques et la stack', () => {
		const html = rendre({ depart: { ...PROFIL, categories: ['Tech'], stack: ['PostgreSQL'] } });
		for (const titre of ['Catégories suivies', 'Rubriques du résumé', 'Stack surveillée']) {
			const blocRepliable = section(html, titre);
			expect(blocRepliable).not.toHaveLength(0);
			expect(blocRepliable).not.toMatch(/<details[^>]*\sopen/);
		}
		// Un refus rouvre seulement la section concernée.
		const refuse = rendre({}, { message: 'stack : refusé', saisie: PROFIL, champ: 'stack' });
		expect(section(refuse, 'Stack surveillée')).toMatch(/<details[^>]*\sopen/);
		expect(section(refuse, 'Catégories suivies')).not.toMatch(/<details[^>]*\sopen/);
		expect(section(refuse, 'Rubriques du résumé')).not.toMatch(/<details[^>]*\sopen/);
	});

	it('explique ce que sont les rubriques du résumé, et les distingue du profil et des catégories', () => {

		const html = rendre({});
		const rubrique = section(html, 'Rubriques du résumé');
		// Ce que la rubrique montre, et comment elle structure le digest.
		expect(rubrique).toContain("c'est ce rangement qui structure votre digest");
		expect(rubrique).toContain('regroupés par rubrique, le meilleur score en tête de chaque groupe');
		expect(rubrique).toContain('La dernière rubrique attrape ce qui ne va nulle part ailleurs');
		// La différence avec le profil de veille et les catégories suivies.
		expect(rubrique).toContain("Ce n'est ni le profil de veille ni les catégories suivies");
		expect(rubrique).toContain('dans quel chapitre du résumé chacun atterrit');
		expect(rubrique).toContain('reglementaire, cyber, marche, stack, autre');
		// La distinction est aussi dite depuis le profil de veille et les catégories.
		expect(html).toContain('À ne pas confondre avec les rubriques du résumé plus bas');
		expect(section(html, 'Catégories suivies')).toContain(
			"les rubriques du résumé décident de l'ordre dans lequel vous les lirez"
		);
	});

	it('réaffiche les rubriques modifiées telles quelles après un refus', () => {

		const saisie: ProfilSaisi = {
			...PROFIL,
			axes: [{ slug: 'qualite', libelle: 'Qualité', description: 'tests, revue de code' }]
		};
		const html = rendre({}, { message: 'axes : refusé', saisie, champ: 'axes' });
		const rubrique = section(html, 'Rubriques du résumé');
		expect(rubrique).toContain('value="Qualité"');
		expect(rubrique).toContain('value="tests, revue de code"');
	});

	it('présente la stack comme facultative, sans CERT-FR ni Keycloak', () => {
		const html = rendre({});
		expect(html).toContain('si vous exploitez des serveurs ou des logiciels');
		expect(html).toContain('ex. PostgreSQL');
		for (const interne of ['CERT-FR', 'Keycloak', 'RH-SSO']) expect(html).not.toContain(interne);
	});

	it("propose de repartir d'un gabarit en dessous du bouton Enregistrer", () => {
		const gabarits = [
			{ metier: 'qa', libelle: 'QA', profil: 'Testeuse.' },
			{ metier: 'rssi', libelle: 'RSSI', profil: 'RSSI.' }
		];
		const html = rendre({ gabarits, gabaritApplique: { metier: 'rssi', libelle: 'RSSI', categories: true } });
		expect(html).toContain('Repartir d');
		expect(html).toMatch(/<option value="rssi" selected/);
		expect(html).toContain('pré-rempli avec le gabarit « RSSI » : texte, régime, rubriques et catégories.');
		expect(html).toContain('Exemple : le gabarit « RSSI »');
		expect(html).toMatch(/<form method="POST" action="\/profil\?\/enregistrer"/);
		const enregistrer = html.indexOf('>Enregistrer</button>');
		expect(enregistrer).toBeGreaterThan(-1);
		expect(html.indexOf('Repartir d')).toBeGreaterThan(enregistrer);
	});

	it('ne prétend pas appliquer les catégories du gabarit quand elles sont masquées', () => {
		const gabarits = [{ metier: 'rssi', libelle: 'RSSI', profil: 'RSSI.' }];
		const html = rendre({
			gabarits,
			categories: null,
			gabaritApplique: { metier: 'rssi', libelle: 'RSSI', categories: false }
		});
		expect(html).toContain('texte, régime et rubriques ; vos catégories ne changent pas.');
		expect(html).not.toContain('rubriques et catégories de tout votre profil');
		expect(html).toContain('les rubriques de tout votre profil sont remplacés');
		expect(champs(html, 'categories_editees')).toEqual([]);
	});

	it("met en garde sur le gabarit : remise à zéro, rien d'écrasé avant « Enregistrer »", () => {
		const html = rendre({ gabarits: [{ metier: 'rssi', libelle: 'RSSI', profil: 'RSSI.' }] });
		const repartir = html.slice(html.indexOf('Repartir d'));
		expect(repartir).toContain('remise à zéro');
		expect(repartir).toContain('comme si vous recommenciez votre inscription de zéro');
		expect(repartir).toContain("Tant que vous n'avez pas cliqué sur « Enregistrer », rien n'est écrasé");
	});

	it('présente le bouton Aperçu avec sa limite de 5 aperçus par jour', () => {
		const html = rendre({});
		expect(html).toContain('sans rien enregistrer');
		expect(html).toContain('5 aperçus maximum par jour');
	});

	it('affiche « Résumer du jour » seulement quand la liste des résumés est vide', () => {
		expect(rendre({ aAucunResume: true })).toContain('Résumer du jour</button>');
		expect(rendre({ aAucunResume: true })).toMatch(/formaction="\/profil\?\/redigest"/);
		expect(rendre({ aAucunResume: false })).not.toContain('Résumer du jour');
		expect(rendre({})).not.toContain('Résumer du jour');
	});

	it('confirme le lancement du résumé du jour après l\'action redigest', () => {
		const html = rendre({}, { redigest: { date: '2026-11-22' } });
		expect(html).toContain('Le résumé du 2026-11-22 est en cours de génération');
	});
});

describe('bloc aperçu de la veille', () => {
	it('s’affiche au-dessus du formulaire, avec son en-tête complet', () => {
		const html = rendre({}, { saisie: PROFIL, apercu: APERCU });
		const bloc = html.indexOf('Aperçu de la veille du 2026-11-22');
		expect(bloc).toBeGreaterThan(-1);
		expect(bloc).toBeLessThan(html.indexOf('<form method="POST"'));
		expect(html).toContain('3 article(s) retenu(s) sur 7 lu(s)');
		expect(html).toContain('score minimum pour être retenu est de 7');
		expect(html).toContain('score de repli est 5');
		expect(html).toContain("2ᵉ aperçu aujourd'hui, limite 5 par jour");
	});

	it('garde la saisie en cours dans les champs du formulaire', () => {
		const saisie: ProfilSaisi = { ...PROFIL, profil: 'Texte en cours de rédaction' };
		const html = rendre({}, { saisie, apercu: APERCU });
		expect(html).toContain('Texte en cours de rédaction');
		expect(html).toContain('Aperçu de la veille du 2026-11-22');
	});

	it('un bloc repliable par catégorie, portant le seuil appliqué et la mention « repli »', () => {
		const html = rendre({}, { saisie: PROFIL, apercu: APERCU });
		const cyber = section(html, 'Cybersécurité');
		expect(cyber).not.toHaveLength(0);
		expect(cyber).toContain('seuil appliqué 7');
		expect(cyber).not.toContain('(repli)');
		const tech = section(html, 'Tech generaliste');
		expect(tech).toContain('seuil appliqué 5');
		expect(tech).toContain('(repli)');
	});

	it('ouvre les blocs à deux catégories au plus, les replie au-delà', () => {
		const deux = rendre({}, { saisie: PROFIL, apercu: APERCU });
		expect(section(deux, 'Cybersécurité')).toMatch(/<details[^>]*\sopen/);
		const troisieme: Apercu = {
			...APERCU,
			categories: [
				...APERCU.categories,
				{
					categorie: 'Réglementaire',
					seuil: 7,
					seuil_applique: 7,
					repliee: false,
					articles_lus: 0,
					articles: [],
					juste_sous_le_seuil: []
				}
			]
		};
		const trois = rendre({}, { saisie: PROFIL, apercu: troisieme });
		expect(section(trois, 'Cybersécurité')).not.toMatch(/<details[^>]*\sopen/);
		expect(section(trois, 'Réglementaire')).not.toMatch(/<details[^>]*\sopen/);
	});

	it('trie les retenus par score décroissant, avec note, source et angle', () => {
		const html = rendre({}, { saisie: PROFIL, apercu: APERCU });
		const bloc = section(html, 'Cybersécurité');
		expect(bloc.indexOf('Faille critique')).toBeGreaterThan(-1);
		expect(bloc.indexOf('Faille critique')).toBeLessThan(bloc.indexOf('Campagne de phishing'));
		expect(bloc).toContain('9/10');
		expect(bloc).toContain('(CERT-FR)');
		expect(bloc).toContain('Touche votre stack.');
	});

	it('montre le bloc « juste sous le seuil » de chaque catégorie', () => {
		const html = rendre({}, { saisie: PROFIL, apercu: APERCU });
		expect(html).toContain('Juste sous le seuil (1)');
		expect(html).toContain('Mise à jour de routine');
		expect(html).toContain('6/10');
	});

	it('met le bouton « Enregistrer » avant « Aperçu » sur la même ligne, l’aperçu postant vers l’action nommée', () => {
		const html = rendre({});
		const enregistrer = html.indexOf('>Enregistrer</button>');
		const apercu = html.indexOf('formaction="/profil?/apercu"');
		expect(enregistrer).toBeGreaterThan(-1);
		expect(apercu).toBeGreaterThan(enregistrer);
		expect(html).toContain('Aperçu</button>');
	});
});

const etat = vi.hoisted(() => ({ env: null as unknown }));
vi.mock('#lib/server/contexte.js', () => ({ contexte: () => etat.env }));

describe('action redigest, un seul lancement', () => {

	function requeteRedigest(utilisateur: unknown) {
		return {
			locals: { utilisateur },
			request: new Request('https://site.test/profil?/redigest', { method: 'POST' }),
			url: new URL('https://site.test/profil')
		} as never;
	}

	it('lance le résumé du jour quand la liste est vide, et le refuse (409) quand elle ne l’est plus', async () => {
		const env = monter();
		etat.env = env;
		const { actions } = await import('./+page.server.js');
		const utilisateur = await env.creerConfirme('moi@example.com', 'moi');
		// Le profil doit exister côté fausse API pour que `redigester` accepte.
		env.fausseApi.profils.set('moi', {
			id: '3f2b8c1e-7d4a-4e9b-a0c5-1b2d3e4f5a6b',
			username: 'moi',
			profil: 'Développeuse back-end.',
			stack: [],
			email: ['moi@example.com'],
			prenom: '',
			securite: 'exploitant',
			voix: '',
			gabarit: null,
			desactive: false,
			modifie_le: '2026-11-23T07:00:00+00:00'
		});

		// Aucun résumé : le re-digest est lancé.
		const lance = (await actions.redigest(requeteRedigest(utilisateur))) as { redigest: { date: string } };
		expect(lance.redigest.date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
		expect(env.fausseApi.redigests).toHaveLength(1);
		expect(env.fausseApi.redigests[0]).toMatchObject({ username: 'moi', envoyer: true });

		// Un résumé existe désormais : refus 409, aucun nouvel appel à l'API.
		env.fausseApi.journees.set('moi', [{ date: '2026-11-22', audios: [] }]);
		const refus = (await actions.redigest(requeteRedigest(utilisateur))) as {
			status: number;
			data: { message: string };
		};
		expect(refus.status).toBe(409);
		expect(refus.data.message).toContain('déjà reçu un résumé');
		expect(env.fausseApi.redigests).toHaveLength(1);
	});
});

describe('action enregistrer, la vérification du gabarit', () => {
	function requete(utilisateur: unknown, donnees: FormData) {
		return {
			locals: { utilisateur },
			request: new Request('https://site.test/profil', { method: 'POST', body: donnees }),
			url: new URL('https://site.test/profil')
		} as never;
	}

	function formulaireGabarit(metier: string, libelle: string): FormData {
		const donnees = new FormData();
		donnees.set('profil', 'Veille.');
		donnees.set('gabarit_metier', metier);
		donnees.set('gabarit_libelle', libelle);
		return donnees;
	}

	it("n'enregistre que le libellé officiel du gabarit, et refuse un métier plus proposé", async () => {
		const env = monter();
		etat.env = env;
		const { actions } = await import('./+page.server.js');
		const utilisateur = await env.creerConfirme('moi@example.com', 'moi');

		// Le libellé envoyé avec le formulaire est ignoré : c'est celui du catalogue qui part.
		await actions.enregistrer(requete(utilisateur, formulaireGabarit('cto', 'Libellé bidon')));
		expect(env.fausseApi.profils.get('moi')?.gabarit).toEqual({
			metier: 'cto',
			libelle: 'CTO, direction technique'
		});

		// Un métier qui n'est plus dans la liste officielle est refusé, rien n'est enregistré.
		const refus = (await actions.enregistrer(requete(utilisateur, formulaireGabarit('inconnu', 'X')))) as {
			status: number;
			data: { champ: string; message: string };
		};
		expect(refus.status).toBe(422);
		expect(refus.data.champ).toBe('gabarit');
		expect(env.fausseApi.profils.get('moi')?.gabarit).toEqual({
			metier: 'cto',
			libelle: 'CTO, direction technique'
		});
	});
});
