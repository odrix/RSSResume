import { isHttpError, isRedirect } from '@sveltejs/kit';
import { render } from 'svelte/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { GABARITS_DEMO, mp3Silencieux } from '../../../mock/faux-api.js';

import { ClientApiResume } from '#lib/server/api-resume.js';
import type { Utilisateur } from '#lib/server/comptes.js';
import { EMAIL_ADMIN, JETON, monter } from '#lib/server/outils-test.js';
import { Retours } from '#lib/server/retours.js';
import Page from './+page.svelte';

/* Le contexte réel lit l'environnement et ouvre la base : la route reçoit à la place celui
 * des tests, monté sur la fausse API. */
const etat = vi.hoisted(() => ({ env: null as unknown }));
vi.mock('#lib/server/contexte.js', () => ({ contexte: () => etat.env }));

const { load, actions } = await import('./+page.server.js');

type Env = ReturnType<typeof monter>;

function evenement(utilisateur: Utilisateur | null, recherche = '') {
	return { locals: { utilisateur }, url: new URL(`https://site.test/admin${recherche}`) } as never;
}

/** L'événement d'un POST de l'action `?/supprimer` avec le champ username. */
function evenementSuppression(utilisateur: Utilisateur | null, username: string) {
	const formulaire = new FormData();
	formulaire.set('username', username);
	const requete = new Request('https://site.test/admin?/supprimer', { method: 'POST', body: formulaire });
	return { request: requete, locals: { utilisateur }, url: new URL('https://site.test/admin') } as never;
}

/** L'événement d'un POST de l'action `?/redigest` avec les champs donnés. */
function evenementRedigest(utilisateur: Utilisateur | null, champs: Record<string, string>) {
	const formulaire = new FormData();
	for (const [cle, valeur] of Object.entries(champs)) formulaire.set(cle, valeur);
	const requete = new Request('https://site.test/admin?/redigest', { method: 'POST', body: formulaire });
	return { request: requete, locals: { utilisateur }, url: new URL('https://site.test/admin') } as never;
}

function rendre(data: unknown): string {
	return render(Page, { props: { data } } as unknown as Parameters<typeof render<typeof Page>>[1]).body;
}

async function leve(promesse: unknown): Promise<unknown> {
	try {
		await promesse;
	} catch (lancee) {
		return lancee;
	}
	throw new Error("rien n'a été levé");
}

/** Les demandes de la liste des retours que la fausse API a reçues. */
function listesDemandees(env: Env): number {
	return env.fausseApi.requetes.filter((r) => r.method === 'GET' && new URL(r.url).pathname === '/api/v1/retours')
		.length;
}

describe('/admin, les retours', () => {
	let env: Env;

	beforeEach(async () => {
		env = monter();
		for (const username of ['bea', 'cle']) {
			await env.api.creerProfil(username, { profil: 'Veille', stack: [], email: [], prenom: '', securite: 'exploitant' });
		}
		etat.env = env;
	});

	it("n'est pas montrée à un membre, ni demandée à l'API pour lui", async () => {
		const membre = await env.creerConfirme('bea@example.com', 'bea');

		expect(isHttpError(await leve(load(evenement(membre))), 404)).toBe(true);
		expect(isRedirect(await leve(load(evenement(null))))).toBe(true);
		expect(listesDemandees(env)).toBe(0);
	});

	it("liste les retours à l'admin, du plus récent au plus ancien", async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.api.voter('bea', '2026-11-20', 'utile', 'Premier.');
		await env.api.voter('cle', '2026-11-21', 'pas_utile', 'Deuxième.');
		await env.api.voter('bea', '2026-11-22', 'utile', 'Troisième.');

		const data = (await load(evenement(admin, '?onglet=retours'))) as { retours: { commentaire: string }[]; erreurRetours: null };

		expect(listesDemandees(env)).toBe(1);
		expect(data.erreurRetours).toBeNull();
		expect(data.retours.map((retour) => retour.commentaire)).toEqual(['Troisième.', 'Deuxième.', 'Premier.']);
		const html = rendre(data);
		expect(html).toContain('href="/resumes/cle/2026-11-21"');
		expect(html).toContain('Pas utile');
	});

	it('rend le commentaire échappé, jamais comme du balisage', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.api.voter('bea', '2026-11-22', 'pas_utile', '<script>alert(1)</script>\n<b>gras</b>');

		const html = rendre(await load(evenement(admin, '?onglet=retours')));

		expect(html).toMatch(/&lt;script(&gt;|>)alert\(1\)&lt;\/script(&gt;|>)/);
		expect(html).not.toContain('<script>alert');
		expect(html).not.toContain('<b>gras</b>');
		expect(html).toContain('class="commentaire');
	});

	it("garde les profils quand la liste des retours est indisponible", async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		const api = new ClientApiResume({
			baseUrl: 'http://api.test/',
			jeton: JETON,
			fetch: async (entree, init) => {
				const requete = new Request(entree, init);
				if (new URL(requete.url).pathname === '/api/v1/retours') {
					return new Response(JSON.stringify({ erreur: 'Erreur interne.' }), { status: 500 });
				}
				return env.fausseApi.traiter(requete);
			}
		});
		etat.env = { ...env, api, retours: new Retours(api, env.comptes) };

		const data = (await load(evenement(admin))) as { erreurRetours: string; lignes: unknown[] };

		expect(data.erreurRetours).toBe('Erreur interne.');
		expect(data.lignes.length).toBeGreaterThan(0);
	});
});

describe('/admin, les onglets', () => {
	let env: Env;

	beforeEach(async () => {
		env = monter();
		await env.api.creerProfil('bea', { profil: 'Veille', stack: [], email: [], prenom: '', securite: 'exploitant' });
		etat.env = env;
	});

	it('affiche la liste des profils par défaut et valide le paramètre onglet', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');

		const defaut = (await load(evenement(admin))) as { onglet: string };
		expect(defaut.onglet).toBe('profils');

		const stats = (await load(evenement(admin, '?onglet=stats'))) as { onglet: string };
		expect(stats.onglet).toBe('stats');

		const retours = (await load(evenement(admin, '?onglet=retours'))) as { onglet: string };
		expect(retours.onglet).toBe('retours');

		const inconnu = (await load(evenement(admin, '?onglet=bidon'))) as { onglet: string };
		expect(inconnu.onglet).toBe('profils');

		// La vue de la liste : usage par défaut, info sur demande, repli sur usage.
		expect((await load(evenement(admin))) as { vue: string }).toMatchObject({ vue: 'usage' });
		expect((await load(evenement(admin, '?vue=info'))) as { vue: string }).toMatchObject({ vue: 'info' });
		expect((await load(evenement(admin, '?vue=bidon'))) as { vue: string }).toMatchObject({ vue: 'usage' });

		const html = rendre(await load(evenement(admin, '?onglet=stats')));
		expect(html).toContain('href="/admin?onglet=retours"');
		expect(html).toContain('Profils choisis');
		expect(html).toContain('Types de sécurité');
		expect(html).toContain('Répartition des voix');
		expect(html).toContain('<svg');
	});
});

describe('/admin, les lignes et les stats', () => {
	let env: Env;

	const AUIJOURD_HUI = new Date().toISOString().slice(0, 10);
	const ilYa = (jours: number) => new Date(Date.now() - jours * 86_400_000).toISOString().slice(0, 10);

	beforeEach(async () => {
		env = monter();
		await env.api.creerProfil('bea', {
			profil: GABARITS_DEMO[0].profil,
			stack: [],
			email: ['bea@example.com'],
			prenom: 'Béa',
			securite: 'decideur',
			categories: ['Cybersécurité', 'Tech generaliste'],
			gabarit: { metier: GABARITS_DEMO[0].metier, libelle: GABARITS_DEMO[0].libelle }
		});
		await env.api.creerProfil('cle', {
			profil: 'Un texte écrit à la main.',
			stack: [],
			email: [],
			prenom: '',
			securite: 'curieux'
		});
		etat.env = env;
	});

	it('compte les journées sur 7 et 30 jours et nomme le profil choisi', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		for (const date of [AUIJOURD_HUI, ilYa(3), ilYa(10), ilYa(40)]) {
			env.fausseApi.ajouterAudio('bea', date, 'journee.mp3', mp3Silencieux(2));
		}

		const data = (await load(evenement(admin))) as {
			lignes: { username: string; journees7j: number; journees30j: number; profilChoisi: string | null; securite: string; categoriesLibelles: string[] }[];
		};
		const bea = data.lignes.find((ligne) => ligne.username === 'bea')!;
		expect(bea.journees7j).toBe(2);
		expect(bea.journees30j).toBe(3);
		expect(bea.profilChoisi).toBe('CTO, direction technique');
		expect(bea.securite).toBe('decideur');
		expect(bea.categoriesLibelles).toEqual(['Cybersécurité', 'Tech generaliste']);

		// Texte retouché après le gabarit : le profil garde le nom du gabarit choisi.
		await env.api.modifierProfil('bea', { profil: 'Texte réécrit à la main.', stack: [], email: [], prenom: '', securite: 'decideur' });
		const relu = (await load(evenement(admin))) as typeof data;
		expect(relu.lignes.find((ligne) => ligne.username === 'bea')!.profilChoisi).toBe('CTO, direction technique');

		const cle = data.lignes.find((ligne) => ligne.username === 'cle')!;
		// Pas de gabarit porté par le profil : « N/A », même si le texte colle à un gabarit.
		expect(cle.profilChoisi).toBeNull();
		expect(cle.journees7j).toBe(0);
	});

	it('met 0 quand le coût est inconnu et calcule le coût par résumé', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		env.fausseApi.ajouterAudio('bea', AUIJOURD_HUI, 'journee.mp3', mp3Silencieux(2));
		env.fausseApi.ajouterAudio('bea', ilYa(1), 'journee.mp3', mp3Silencieux(2));
		env.fausseApi.ajouterCouts('bea', {
			couts_7j: {
				devise: 'EUR',
				total: 0.9,
				tarification_complete: true,
				modeles_sans_tarif: [],
				par_typologie: {
					scoring: { appels: 2, tokens_entree: 100, tokens_sortie: 50, tokens_raisonnement: 0, cout: 0.1, modeles: ['modele-a'] },
					resume: { appels: 3, tokens_entree: 900, tokens_sortie: 300, tokens_raisonnement: 20, cout: 0.8, modeles: ['modele-a'] }
				}
			},
			couts_30j: {
				devise: 'EUR',
				total: null,
				tarification_complete: false,
				modeles_sans_tarif: ['modele-x'],
				par_typologie: {
					scoring: { appels: 5, tokens_entree: 250, tokens_sortie: 120, tokens_raisonnement: 0, cout: null, modeles: ['modele-x'] },
					tts: { appels: 1, tokens_entree: 0, tokens_sortie: 0, tokens_raisonnement: 0, cout: 0.05, modeles: ['tts-1'], caracteres: 1200 }
				}
			}
		});
		env.fausseApi.ajouterCouts('cle', {
			couts_7j: {
				devise: 'EUR',
				total: 0.1,
				tarification_complete: true,
				modeles_sans_tarif: [],
				par_typologie: {
					resume: { appels: 1, tokens_entree: 300, tokens_sortie: 100, tokens_raisonnement: 0, cout: 0.1, modeles: ['modele-b'] }
				}
			},
			couts_30j: {
				devise: 'EUR',
				total: 0.2,
				tarification_complete: true,
				modeles_sans_tarif: [],
				par_typologie: {
					montage: { appels: 1, tokens_entree: 0, tokens_sortie: 0, tokens_raisonnement: 0, cout: 0.2, modeles: ['modele-b'] }
				}
			}
		});

		const data = (await load(evenement(admin))) as {
			lignes: { username: string; couts7j: { total: number }; couts30j: { total: null; tarification_complete: boolean } }[];
		};
		const bea = data.lignes.find((ligne) => ligne.username === 'bea')!;
		expect(bea.couts7j.total).toBe(0.9);
		expect(bea.couts30j.tarification_complete).toBe(false);

		const html = rendre(data);
		// Le coût 30 j inconnu s'affiche 0, avec le modèle sans tarif signalé à côté.
		expect(html).toContain('0.000000 EUR');
		expect(html).toContain('tarif partiel : modele-x');
		// 0,9 EUR sur 2 journées : 0,45 par résumé.
		expect(html).toContain('0.450000 EUR');
		expect(html).not.toContain('? (');
	});

	it('agrège le coût total 30 jours et la répartition par poste sur 7 et 30 jours', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		env.fausseApi.ajouterCouts('bea', {
			couts_7j: {
				devise: 'EUR',
				total: 0.9,
				tarification_complete: true,
				modeles_sans_tarif: [],
				par_typologie: {
					scoring: { appels: 2, tokens_entree: 100, tokens_sortie: 50, tokens_raisonnement: 0, cout: 0.1, modeles: ['modele-a'] },
					resume: { appels: 3, tokens_entree: 900, tokens_sortie: 300, tokens_raisonnement: 20, cout: 0.8, modeles: ['modele-a'] }
				}
			},
			couts_30j: {
				devise: 'EUR',
				total: null,
				tarification_complete: false,
				modeles_sans_tarif: ['modele-x'],
				par_typologie: {
					scoring: { appels: 5, tokens_entree: 250, tokens_sortie: 120, tokens_raisonnement: 0, cout: null, modeles: ['modele-x'] },
					tts: { appels: 1, tokens_entree: 0, tokens_sortie: 0, tokens_raisonnement: 0, cout: 0.05, modeles: ['tts-1'], caracteres: 1200 }
				}
			}
		});
		env.fausseApi.ajouterCouts('cle', {
			couts_7j: {
				devise: 'EUR',
				total: 0.1,
				tarification_complete: true,
				modeles_sans_tarif: [],
				par_typologie: {
					resume: { appels: 1, tokens_entree: 300, tokens_sortie: 100, tokens_raisonnement: 0, cout: 0.1, modeles: ['modele-b'] }
				}
			},
			couts_30j: {
				devise: 'EUR',
				total: 0.2,
				tarification_complete: true,
				modeles_sans_tarif: [],
				par_typologie: {
					montage: { appels: 1, tokens_entree: 0, tokens_sortie: 0, tokens_raisonnement: 0, cout: 0.2, modeles: ['modele-b'] }
				}
			}
		});

		const data = (await load(evenement(admin, '?onglet=stats'))) as {
			coutTotalSemaine: number;
			coutTotal30j: number;
			deviseSemaine: string | null;
			devise30j: string | null;
			modelesSansTarifSemaine: string[];
			modelesSansTarif30j: string[];
			repartitionCouts7j: { typologie: string; libelle: string; cout: number }[];
			repartitionCouts30j: { typologie: string; libelle: string; cout: number }[];
		};

		// Totaux sur tous les profils ; un total inconnu (tarif partiel) compte 0.
		expect(data.coutTotalSemaine).toBeCloseTo(1.0);
		expect(data.coutTotal30j).toBeCloseTo(0.2); // bea à null (tarif partiel), cle à 0,2
		expect(data.deviseSemaine).toBe('EUR');
		expect(data.devise30j).toBe('EUR');
		expect(data.modelesSansTarifSemaine).toEqual([]);
		expect(data.modelesSansTarif30j).toEqual(['modele-x']);

		// Répartition par poste : les cinq postes sont toujours là, un poste absent vaut 0,
		// et un coût de poste inconnu (tarif partiel) est compté 0.
		expect(data.repartitionCouts7j.map((p) => p.libelle)).toEqual(['scoring', 'résumé', 'éphéméride', 'montage', 'synthèse vocale']);
		const poste7 = (typologie: string) => data.repartitionCouts7j.find((p) => p.typologie === typologie)!;
		expect(poste7('scoring').cout).toBeCloseTo(0.1);
		expect(poste7('resume').cout).toBeCloseTo(0.9); // 0,8 de bea + 0,1 de cle
		expect(poste7('ephemeride').cout).toBe(0);
		expect(poste7('montage').cout).toBe(0);
		expect(poste7('tts').cout).toBe(0);

		const poste30 = (typologie: string) => data.repartitionCouts30j.find((p) => p.typologie === typologie)!;
		expect(poste30('scoring').cout).toBe(0); // coût null de bea, compté 0
		expect(poste30('resume').cout).toBe(0);
		expect(poste30('montage').cout).toBeCloseTo(0.2);
		expect(poste30('tts').cout).toBeCloseTo(0.05);

		const html = rendre(data);
		expect(html).toContain('Coût total des 7 derniers jours : 1.000000 EUR');
		expect(html).toContain('Coût total des 30 derniers jours : 0.200000 EUR');
		expect(html).toContain('Répartition des coûts par poste');
		expect(html).toContain('synthèse vocale');
		expect(html).toContain('0.050000 EUR'); // tts sur 30 jours
		expect(html).toContain('0.200000 EUR'); // montage sur 30 jours
	});

	it('montre les écoutes et les retours des 7 derniers jours, admin seulement', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		const bea = await env.creerConfirme('bea@example.com', 'bea');
		const cle = await env.creerConfirme('cle@example.com', 'cle');
		await env.api.creerProfil('sanscompte', { profil: 'Veille', stack: [], email: [], prenom: '', securite: 'exploitant' });

		// Deux écoutes pour bea (deux journées), une pour cle, une vieille hors fenêtre.
		// L'usage est enregistré côté API, comme le fait le site.
		await env.api.noterEcoute('bea', ilYa(1), ilYa(1));
		await env.api.noterEcoute('bea', ilYa(2), ilYa(2));
		await env.api.noterEcoute('bea', ilYa(2), ilYa(2)); // même journée, même jour : une seule
		await env.api.noterEcoute('cle', AUIJOURD_HUI, AUIJOURD_HUI);
		await env.api.noterEcoute('bea', ilYa(10), ilYa(10));

		// Des retours venus du lien de la lettre, pour bea et pour un profil sans compte.
		await env.api.voter('bea', ilYa(1), 'utile', '');
		await env.api.voter('bea', ilYa(3), 'pas_utile', '');
		await env.api.voter('bea', ilYa(3), 'utile', ''); // remplacé : toujours une journée
		await env.api.voter('sanscompte', AUIJOURD_HUI, 'pas_utile', '');
		// Voté aujourd'hui sur une vieille lettre : le retour compte (fenêtre = date de vote).
		await env.api.voter('bea', ilYa(10), 'utile', '');

		const membre = await env.creerConfirme('membre@example.com', 'membre');
		expect(isHttpError(await leve(load(evenement(membre))))).toBe(true);

		const data = (await load(evenement(admin))) as {
			lignes: { username: string; ecoutes7j: number; retours7j: number }[];
		};
		const parNom = (username: string) => data.lignes.find((ligne) => ligne.username === username)!;
		expect(parNom('bea').ecoutes7j).toBe(2);
		expect(parNom('bea').retours7j).toBe(3);
		expect(parNom('cle').ecoutes7j).toBe(1);
		expect(parNom('cle').retours7j).toBe(0);
		expect(parNom('sanscompte').retours7j).toBe(1);
		expect(parNom('sanscompte').ecoutes7j).toBe(0);

		const html = rendre(data);
		expect(html).toContain('Écoutes 7 j');
		expect(html).toContain('Retours 7 j');
	});

	it('calcule les répartitions pour les stats', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');

		const data = (await load(evenement(admin, '?onglet=stats'))) as {
			repartitionProfils: { libelle: string; nombre: number }[];
			repartitionSecurite: { libelle: string; nombre: number }[];
			repartitionVoix: { libelle: string; nombre: number }[];
			parCategorie: { libelle: string; nombre: number }[];
		};

		expect(data.repartitionProfils).toEqual([
			{ libelle: 'CTO, direction technique', nombre: 1 },
			{ libelle: 'N/A', nombre: 1 }
		]);
		expect(data.repartitionSecurite).toEqual([
			{ libelle: 'curieux', nombre: 1 },
			{ libelle: 'decideur', nombre: 1 }
		]);
		// Aucun des deux profils n'a choisi de voix : tous deux au repli du registre.
		expect(data.repartitionVoix).toEqual([{ libelle: 'Par défaut — Marie (Mistral)', nombre: 2 }]);
		// « Toutes les catégories » n'est plus une tranche : le profil qui suit tout le
		// catalogue compte +1 dans chaque catégorie proposée (les publiques pour l'admin).
		expect(data.parCategorie).toEqual([
			{ libelle: 'Cybersécurité', nombre: 2 },
			{ libelle: 'Tech generaliste', nombre: 2 },
			{ libelle: '1 - Alertes et avis CERT-FR ANSSI', nombre: 1 },
			{ libelle: '11 - Qualite logicielle et tests', nombre: 1 },
			{ libelle: 'Réglementaire', nombre: 1 }
		]);

		const html = rendre(data);
		expect(html).toContain('Catégories suivies');
		expect(html).not.toContain('Toutes les catégories');
		expect(html).toContain('Décideur');
	});

	it('montre la voix de chaque profil dans la vue info et la répartit dans les stats', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.api.creerProfil('ada', {
			profil: 'Veille',
			stack: [],
			email: [],
			prenom: '',
			securite: 'exploitant',
			voix: 'henri'
		});

		const data = (await load(evenement(admin, '?vue=info'))) as {
			lignes: { username: string; voix: string }[];
		};
		expect(data.lignes.find((l) => l.username === 'ada')?.voix).toBe('henri');
		expect(data.lignes.find((l) => l.username === 'bea')?.voix).toBe('');

		const html = rendre(data);
		expect(html).toContain('Henri (pocket-tts)');
		expect(html).toContain('Par défaut — Marie (Mistral)');

		const stats = (await load(evenement(admin, '?onglet=stats'))) as {
			repartitionVoix: { libelle: string; nombre: number }[];
		};
		// Triées par nombre décroissant : les deux profils sans choix d'abord.
		expect(stats.repartitionVoix).toEqual([
			{ libelle: 'Par défaut — Marie (Mistral)', nombre: 2 },
			{ libelle: 'Henri (pocket-tts)', nombre: 1 }
		]);
	});

	it('rend la liste des profils sans la colonne destinataires, avec des en-têtes triables', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');

		const html = rendre(await load(evenement(admin)));

		expect(html).not.toContain('Destinataires');
		// Vue usage par défaut : 14 colonnes triables (toutes sauf Actions), aucune triée.
		expect(html.match(/tri-colonne/g)).toHaveLength(14);
		expect(html.match(/aria-sort="none"/g)).toHaveLength(14);
		expect(html).not.toContain('aria-sort="ascending"');
		// Sans tri, les lignes restent dans l'ordre du serveur (username croissant).
		expect(html.indexOf('>bea<')).toBeLessThan(html.indexOf('>cle<'));

		// Vue info : 10 colonnes triables, et le sélecteur mène aux deux vues.
		const htmlInfo = rendre(await load(evenement(admin, '?vue=info')));
		expect(htmlInfo.match(/tri-colonne/g)).toHaveLength(10);
		expect(htmlInfo).toContain('href="/admin?vue=usage"');
		expect(htmlInfo).toContain('href="/admin?vue=info"');
	});
});

describe('/admin, désactiver / réactiver / supprimer un compte', () => {
	let env: Env;

	beforeEach(async () => {
		env = monter();
		await env.api.creerProfil('bea', { profil: 'Veille', stack: [], email: ['bea@example.com'], prenom: '', securite: 'exploitant' });
		etat.env = env;
	});

	it('désactive un compte : flag dans le profil côté API, sessions révoquées en local', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		const bea = await env.creerConfirme('bea@example.com', 'bea');
		env.sessions.ouvrir(bea.id);
		await env.api.voter('bea', '2026-11-22', 'utile', '');

		const resultat = (await actions.desactiver(evenementSuppression(admin, 'bea'))) as { desactive: string };

		expect(resultat).toEqual({ desactive: 'bea' });
		// Le flag est dans le profil : la tournée ne servira plus, la connexion le lira.
		expect(await env.api.estDesactive('bea')).toBe(true);
		// Sessions révoquées en local : plus de session valide.
		expect(env.base.prepare('SELECT COUNT(*) AS n FROM sessions').get()).toEqual({ n: 0 });
		// La ligne du compte reste, le profil aussi (soft delete).
		expect(env.comptes.parUsername('bea')).not.toBeNull();
		expect((await env.api.listerProfils()).map((p) => p.username)).toContain('bea');
		// L'admin le voit désactivé dans la vue info, avec le bouton réactiver.
		const data = (await load(evenement(admin, '?vue=info'))) as { lignes: { username: string; desactive: boolean }[] };
		expect(data.lignes.find((l) => l.username === 'bea')?.desactive).toBe(true);
		const html = rendre(data);
		expect(html).toContain('désactivé');
		expect(html).toContain('?/reactiver');
	});

	it('réactive un compte désactivé', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.creerConfirme('bea@example.com', 'bea');
		await env.api.definirDesactive('bea', true);

		const resultat = (await actions.reactiver(evenementSuppression(admin, 'bea'))) as { reactive: string };

		expect(resultat).toEqual({ reactive: 'bea' });
		expect(await env.api.estDesactive('bea')).toBe(false);
	});

	it("réactiver refuse un compte qui n'est pas désactivé", async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.creerConfirme('bea@example.com', 'bea');
		expect(await actions.reactiver(evenementSuppression(admin, 'bea'))).toMatchObject({ status: 409 });
	});

	it('annihile un compte : profil et fichiers côté API, puis la ligne en base', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		const bea = await env.creerConfirme('bea@example.com', 'bea');
		env.sessions.ouvrir(bea.id);

		const resultat = (await actions.supprimer(evenementSuppression(admin, 'bea'))) as { supprime: string };

		expect(resultat).toEqual({ supprime: 'bea' });
		// Le profil est parti côté API (DELETE /profils/{username}, qui efface les sorties).
		expect((await env.api.listerProfils()).map((p) => p.username)).not.toContain('bea');
		expect(
			env.fausseApi.requetes.some((r) => r.method === 'DELETE' && new URL(r.url).pathname === '/api/v1/profils/bea')
		).toBe(true);
		// La ligne du compte est partie, sessions en cascade.
		expect(env.comptes.parUsername('bea')).toBeNull();
		expect(env.comptes.conflit('bea@example.com', 'bea')).toBeNull();
		expect(env.base.prepare('SELECT COUNT(*) AS n FROM sessions').get()).toEqual({ n: 0 });
	});

	it('supprime aussi un compte déjà désactivé, et un profil sans compte', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.creerConfirme('bea@example.com', 'bea');
		await env.api.definirDesactive('bea', true);

		expect((await actions.supprimer(evenementSuppression(admin, 'bea'))) as unknown as Record<string, string>).toEqual({ supprime: 'bea' });
		expect(env.comptes.parUsername('bea')).toBeNull();

		// Un profil sans compte se supprime aussi (bouton tant que le profil existe).
		await env.api.creerProfil('sanscompte', { profil: 'Veille', stack: [], email: [], prenom: '', securite: 'exploitant' });
		expect((await actions.supprimer(evenementSuppression(admin, 'sanscompte'))) as unknown as Record<string, string>).toEqual({ supprime: 'sanscompte' });
		expect((await env.api.listerProfils()).map((p) => p.username)).not.toContain('sanscompte');
	});

	it("en cas d’erreur API, rien de plus n'est fait : le compte reste intact", async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.creerConfirme('bea@example.com', 'bea');
		const apiEnPanne = new ClientApiResume({
			baseUrl: 'http://api.test/',
			jeton: JETON,
			fetch: async (entree, init) => {
				const requete = new Request(entree, init);
				if (requete.method === 'DELETE') {
					return new Response(JSON.stringify({ erreur: 'Erreur interne.' }), { status: 500 });
				}
				return env.fausseApi.traiter(requete);
			}
		});
		etat.env = { ...env, api: apiEnPanne };

		const resultat = (await actions.supprimer(evenementSuppression(admin, 'bea'))) as { status: number; data: { message: string } };

		expect(resultat.status).toBe(502);
		expect(resultat.data.message).toContain('Erreur interne.');
		// Rien de plus : ni désactivé, ni supprimé, le profil est toujours là.
		expect(await env.api.estDesactive('bea')).toBe(false);
		expect(env.comptes.parUsername('bea')).not.toBeNull();
		expect((await env.api.listerProfils()).map((p) => p.username)).toContain('bea');
	});

	it('refuse de supprimer ou désactiver un administrateur, et soi-même', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		const sousChef = await env.creerConfirme('souschef@example.com', 'souschef');
		env.base.prepare("UPDATE comptes SET role = 'admin' WHERE id = ?").run(sousChef.id);

		expect(await actions.supprimer(evenementSuppression(admin, 'souschef'))).toMatchObject({ status: 403 });
		expect(await actions.desactiver(evenementSuppression(admin, 'souschef'))).toMatchObject({ status: 403 });
		expect(await env.api.estDesactive('souschef')).toBe(false);

		expect(await actions.supprimer(evenementSuppression(admin, 'chef'))).toMatchObject({ status: 403 });
		expect(await actions.desactiver(evenementSuppression(admin, 'chef'))).toMatchObject({ status: 403 });
	});

	it('lance un re-digest pour un compte, avec la date et la case « envoyer »', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');

		const resultat = (await actions.redigest(evenementRedigest(admin, { username: 'bea', date: '2026-12-06', envoyer: 'on' }))) as {
			redigest: { date: string; envoyer: boolean; username: string };
		};

		expect(resultat).toEqual({ redigest: { date: '2026-12-06', envoyer: true, username: 'bea' } });
		expect(env.fausseApi.redigests).toEqual([{ username: 'bea', jour: '2026-12-06', envoyer: true }]);
		const requete = env.fausseApi.requetes.find((r) => r.url.includes('/redigester'))!;
		expect(requete.method).toBe('POST');
		expect(new URL(requete.url).pathname).toBe('/api/v1/profils/bea/journees/2026-12-06/redigester');
	});

	it('lance un re-digest sans envoi quand la case n’est pas cochée, et un « ReDigest Tous » sans username', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');

		await actions.redigest(evenementRedigest(admin, { username: 'bea', date: '2026-12-04' }));
		expect(env.fausseApi.redigests).toEqual([{ username: 'bea', jour: '2026-12-04', envoyer: false }]);

		const tous = (await actions.redigest(evenementRedigest(admin, { date: '2026-12-06', envoyer: 'on' }))) as {
			redigest: { username: null };
		};
		expect(tous.redigest.username).toBeNull();
		expect(env.fausseApi.redigests[1]).toEqual({ username: null, jour: '2026-12-06', envoyer: true });
		const requete = env.fausseApi.requetes.filter((r) => r.url.includes('/redigester'))[1];
		expect(new URL(requete.url).pathname).toBe('/api/v1/journees/2026-12-06/redigester');
	});

	it('refuse une date absente ou inexistante, sans appeler l’API', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');

		for (const date of ['', '6-dec', '2026-13-40', '2026-02-30']) {
			const resultat = (await actions.redigest(evenementRedigest(admin, { username: 'bea', date }))) as {
				status: number;
				data: { message: string };
			};
			expect(resultat.status).toBe(422);
			expect(resultat.data.message).toContain('AAAA-MM-JJ');
		}
		expect(env.fausseApi.redigests).toEqual([]);
	});

	it('remonte le refus de l’API (profil inconnu, re-digest déjà en cours)', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');

		const inconnu = (await actions.redigest(evenementRedigest(admin, { username: 'inconnu', date: '2026-12-06' }))) as {
			status: number;
			data: { message: string };
		};
		expect(inconnu.status).toBe(404);
		expect(inconnu.data.message).toContain('2026-12-06');
		expect(env.fausseApi.redigests).toEqual([]);

		await env.api.definirDesactive('bea', true);
		const desactive = (await actions.redigest(evenementRedigest(admin, { username: 'bea', date: '2026-12-06' }))) as {
			status: number;
			data: { message: string };
		};
		expect(desactive.status).toBe(409);
		expect(desactive.data.message).toContain('désactivé');
	});

	it("n'est pas ouvert à un membre", async () => {
		const membre = await env.creerConfirme('bea@example.com', 'bea');
		expect(isHttpError(await leve(actions.redigest(evenementRedigest(membre, { username: 'bea', date: '2026-12-06' }))), 404)).toBe(true);
		expect(isRedirect(await leve(actions.redigest(evenementRedigest(null, { date: '2026-12-06' }))))).toBe(true);
		expect(env.fausseApi.redigests).toEqual([]);
	});

	it('affiche le bouton ReDigest par ligne et « ReDigest Tous » sur la ligne du sélecteur de vue', async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		await env.api.creerProfil('sanscompte', { profil: 'Veille', stack: [], email: [], prenom: '', securite: 'exploitant' });

		const html = rendre(await load(evenement(admin)));

		expect(html).toContain('ReDigest Tous');
		expect(html).toContain('>ReDigest</button>');
		// « ReDigest Tous » partage la ligne de Usage/Infos, pas une ligne à part.
		expect(html).toContain('ligne-vues');
		// La popup n'est là qu'au clic : pas de formulaire ?/redigest avant.
		expect(html).not.toContain('?/redigest');

		// En vue Info, l'action n'a pas de sens : le bouton disparaît.
		const htmlInfo = rendre(await load(evenement(admin, '?vue=info')));
		expect(htmlInfo).not.toContain('ReDigest Tous');
		expect(htmlInfo).not.toContain('>ReDigest</button>');
	});

	it("refuse un compte inconnu, et n'est pas ouvert à un membre", async () => {
		const admin = await env.creerConfirme(EMAIL_ADMIN, 'chef');
		const membre = await env.creerConfirme('bea@example.com', 'bea');

		expect(await actions.desactiver(evenementSuppression(admin, 'inconnu'))).toMatchObject({ status: 404 });
		expect(isHttpError(await leve(actions.supprimer(evenementSuppression(membre, 'bea'))), 404)).toBe(true);
		expect(isRedirect(await leve(actions.supprimer(evenementSuppression(null, 'bea'))))).toBe(true);
		expect(env.comptes.parUsername('bea')).not.toBeNull();
	});
});
