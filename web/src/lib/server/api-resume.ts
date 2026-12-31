/**
 * Le client de l'API de résumé : le seul endroit du site qui connaît ses chemins et son jeton.
 *
 * Le contrat est écrit dans `web/API.md`. Le tenir dans une seule classe, c'est pouvoir le
 * relire d'un coup d'œil quand l'API change, et c'est surtout s'assurer que le jeton ne
 * part que d'ici : le module est sous `server/`, que SvelteKit refuse d'envoyer au
 * navigateur.
 */

import type { ContenuJournee, Passage } from '#lib/journee.js';
import type { Apercu, CategoriesProposees, Gabarit, Profil, ProfilSaisi, ResumeProfil, Voix } from '#lib/profil.js';
import type { Avis } from '#lib/retour.js';

export interface AudioJournee {
	nom: string;
	taille: number;
}

export interface Journee {
	date: string;
	audios: AudioJournee[];
}

/** Un lot de la liste des journées, rendu quand `decalage`/`limite` sont passés : le serveur
 * a découpé après le tri, `total` est le nombre de journées du profil. */
export interface LotJournees {
	journees: Journee[];
	total: number;
}

/** Ce qu'un lien de désabonnement désigne, avant qu'on l'applique. */
export interface DemandeDesabonnement {
	username: string;
	destinataires: number;
}

/** Un vote sur une journée, tel que l'API le garde. `username` est `null` quand le profil a
 * été supprimé depuis : le retour reste. */
export interface Retour {
	username: string | null;
	jour: string;
	avis: Avis;
	commentaire: string;
	vote_le: string | null;
}

/** Ce qu'un lien de vote désigne, et le vote déjà donné sur cette journée. */
export interface LectureRetour {
	username: string;
	jour: string;
	retour: Retour | null;
}

/** Une réponse d'erreur de l'API, ou son absence.
 *
 * `statut` vaut 0 quand l'API n'a pas répondu du tout : la page doit pouvoir dire « le
 * service est indisponible » sans confondre ce cas avec un 404. `champ` nomme la clé du
 * profil refusée quand l'API la connaît : la page affiche le refus sous ce champ. */
export class ErreurApi extends Error {
	constructor(
		readonly statut: number,
		message: string,
		readonly champ: string | null = null
	) {
		super(message);
		this.name = 'ErreurApi';
	}

	get introuvable(): boolean {
		return this.statut === 404;
	}
}

/** Les seuls champs qu'un corps POST/PUT porte. Recopiés un à un plutôt qu'étalés : un
 * `Profil` complet passé par erreur n'enverrait ni `id` ni `modifie_le`, que l'API seule
 * attribue.
 *
 * En `PUT` (`fusion`), le serveur n'applique que les clés présentes dans le corps, une
 * clé absente garde sa valeur stockée, un `null` explicite remet à son défaut (web/API.md).
 * Le client n'envoie donc que ce qu'il édite : `axes` absent garde ceux du profil, et le
 * `categories: null` de « tout est coché » part tel quel, car omettre la clé ne veut plus
 * dire « tout le catalogue » mais « garder l'abonnement actuel ». En `POST`, `null` reste
 * omis : absent y vaut défaut, comme avant. */
function corpsProfil(saisie: ProfilSaisi, fusion: boolean): ProfilSaisi {
	const corps: ProfilSaisi = {
		profil: saisie.profil,
		stack: saisie.stack,
		email: saisie.email,
		prenom: saisie.prenom,
		securite: saisie.securite
	};
	// Envoyée quand la saisie la porte : vide remet la voix au repli, absente la garde.
	if (saisie.voix !== undefined) corps.voix = saisie.voix;
	if (saisie.axes !== undefined) corps.axes = saisie.axes;
	if (saisie.gabarit !== undefined && (fusion || saisie.gabarit !== null)) {
		corps.gabarit = saisie.gabarit;
	}
	if (fusion) {
		if (saisie.categories !== undefined) corps.categories = saisie.categories;
	} else if (saisie.categories != null) {
		corps.categories = saisie.categories;
	}
	return corps;
}

export interface OptionsClient {
	baseUrl: string;
	jeton: string;
	/** Injecté pour les tests ; le `fetch` global sinon. */
	fetch?: typeof fetch;
	/** Délai des appels JSON. L'audio n'en a pas : un flux long n'est pas une panne. */
	delaiMs?: number;
	/** Durée de vie de la liste des gabarits en mémoire. */
	dureeGabaritsMs?: number;
	/** Injectée pour les tests ; `Date.now` sinon. */
	maintenant?: () => number;
}

export class ClientApiResume {
	readonly #base: string;
	readonly #jeton: string;
	readonly #fetch: typeof fetch;
	readonly #delaiMs: number;
	readonly #dureeGabaritsMs: number;
	readonly #maintenant: () => number;
	#gabarits: { liste: Gabarit[]; expireLe: number } | null = null;

	constructor(options: OptionsClient) {
		this.#base = options.baseUrl.replace(/\/+$/, '');
		this.#jeton = options.jeton;
		this.#fetch = options.fetch ?? fetch;
		this.#delaiMs = options.delaiMs ?? 10_000;
		this.#dureeGabaritsMs = options.dureeGabaritsMs ?? 5 * 60 * 1000;
		this.#maintenant = options.maintenant ?? Date.now;
	}

	listerProfils(): Promise<ResumeProfil[]> {
		return this.#json('GET', '/api/v1/profils');
	}

	creerProfil(username: string, saisie: ProfilSaisi): Promise<Profil> {
		return this.#json('POST', '/api/v1/profils', { username, ...corpsProfil(saisie, false) });
	}

	lireProfil(username: string): Promise<Profil> {
		return this.#json('GET', this.#profil(username));
	}

	modifierProfil(username: string, saisie: ProfilSaisi): Promise<Profil> {
		return this.#json('PUT', this.#profil(username), corpsProfil(saisie, true));
	}

	/** L'aperçu de la veille avec la saisie en cours (non enregistrée) : un scoring complet
	 * de la veille, facturé et limité par profil et par jour. Le travail dure des minutes,
	 * d'où un délai relevé. */
	apercu(username: string, saisie: ProfilSaisi): Promise<Apercu> {
		return this.#json('POST', `${this.#profil(username)}/apercu`, corpsProfil(saisie, true), 120_000);
	}

	/** Pose ou retire la désactivation d'un profil (admin seulement côté site). Le flag vit
	 * dans le document du profil : c'est aussi la tournée qui le lit pour ne plus servir. */
	definirDesactive(username: string, desactive: boolean): Promise<Profil> {
		return this.#json('PUT', this.#profil(username), { desactive });
	}

	noterConsultation(username: string, jour: string): Promise<void> {
		return this.#json('POST', `${this.#profil(username)}/consultations`, { jour }).then(() => undefined);
	}

	noterEcoute(username: string, jour: string, journee: string): Promise<void> {
		return this.#json('POST', `${this.#profil(username)}/ecoutes`, { jour, journee }).then(() => undefined);
	}

	noterJourneeLue(username: string, date: string, origine: 'pages' | 'audio'): Promise<void> {
		return this.#json('POST', `${this.#profil(username)}/journees_lues`, { date, origine }).then(() => undefined);
	}

	lireJourneesLues(username: string): Promise<string[]> {
		return this.#json<{ dates: string[] }>('GET', `${this.#profil(username)}/journees_lues`).then((r) => r.dates);
	}

	/** Vrai si le profil est désactivé par l'administration. Un profil absent (404) n'est pas
	 * désactivé : un compte peut exister avant son profil. L'API en panne propage l'erreur :
	 * l'appelant décide (la connexion refuse plutôt que de laisser entrer sans vérifier). */
	async estDesactive(username: string): Promise<boolean> {
		try {
			const profil = await this.lireProfil(username);
			return profil.desactive ?? false;
		} catch (erreur) {
			if (erreur instanceof ErreurApi && erreur.introuvable) return false;
			throw erreur;
		}
	}

	/** L'usage agrégé par profil sur `jours` jours, pour l'administration. */
	lireUsage(jours: number): Promise<{ username: string; consultations: number; ecoutes: number; retours: number }[]> {
		return this.#json('GET', `/api/v1/usage?jours=${jours}`);
	}

	async supprimerProfil(username: string): Promise<void> {
		await this.#json('DELETE', this.#profil(username));
	}

	/** Sans options : le tableau complet, comme avant. Avec `decalage`/`limite` : ils partent
	 * dans la query string et l'API rend un lot plus le total (`LotJournees`, web/API.md). */
	listerJournees(username: string): Promise<Journee[]>;
	listerJournees(username: string, options: { decalage?: number; limite?: number }): Promise<LotJournees>;
	listerJournees(
		username: string,
		options?: { decalage?: number; limite?: number }
	): Promise<Journee[] | LotJournees> {
		let chemin = `${this.#profil(username)}/journees`;
		if (options) {
			const query = new URLSearchParams();
			if (options.decalage !== undefined) query.set('decalage', String(options.decalage));
			if (options.limite !== undefined) query.set('limite', String(options.limite));
			chemin += `?${query.toString()}`;
		}
		return this.#json('GET', chemin);
	}

	lireJournee(username: string, date: string): Promise<ContenuJournee> {
		return this.#json('GET', `${this.#profil(username)}/journees/${encodeURIComponent(date)}`);
	}

	lirePassage(): Promise<Passage> {
		return this.#json('GET', '/api/v1/passage');
	}

	/** Les catégories que `username` peut cocher. Pas de cache, contrairement aux gabarits :
	 * la liste dépend de la personne, et seule « Mon profil » la demande. */
	listerCategories(username: string): Promise<CategoriesProposees> {
		return this.#json('GET', `${this.#profil(username)}/categories`);
	}

	/** Ce que le lien de désabonnement viderait, sans rien changer. Le jeton part dans le
	 * corps et non dans l'URL : l'API journalise les chemins, pas les corps. */
	lireDesabonnement(jeton: string): Promise<DemandeDesabonnement> {
		return this.#json('POST', '/api/v1/desabonnements/lecture', { jeton });
	}

	/** Vide les destinataires du profil que le jeton désigne. 404 s'il est invalide ou déjà
	 * servi : l'API ne distingue pas les deux, et le site n'a pas à le faire. */
	desabonner(jeton: string): Promise<{ username: string }> {
		return this.#json('POST', '/api/v1/desabonnements', { jeton });
	}

	/** Ce que le lien de vote désigne, et le vote déjà donné, sans rien écrire. Le jeton
	 * part dans le corps, comme celui du désabonnement. */
	lireRetourParLien(jeton: string): Promise<LectureRetour> {
		return this.#json('POST', '/api/v1/retours/lecture', { jeton });
	}

	/** Le vote du lien de la lettre : le profil et la journée viennent du jeton seul. */
	voterParLien(jeton: string, avis: Avis, commentaire: string): Promise<LectureRetour> {
		return this.#json('POST', '/api/v1/retours', { jeton, avis, commentaire });
	}

	/** Le vote déjà donné sur la journée ; 404 s'il n'y en a pas. */
	lireRetour(username: string, date: string): Promise<Retour> {
		return this.#json('GET', this.#retour(username, date));
	}

	/** Le vote de la personne connectée, qui remplace le précédent. */
	voter(username: string, date: string, avis: Avis, commentaire: string): Promise<Retour> {
		return this.#json('PUT', this.#retour(username, date), { avis, commentaire });
	}

	/** Les votes les plus récents d'abord, bornés par l'API. */
	listerRetours(): Promise<Retour[]> {
		return this.#json('GET', '/api/v1/retours');
	}

	/** Refaire le digest d'une journée passée pour un profil (admin seulement côté site) :
	 * l'API relit les articles lus et non lus, ne rescore que ce qui n'a pas de note en
	 * cache, refait le digest, et envoie la lettre si `envoyer`. Le travail tourne en
	 * arrière-plan côté API : la réponse `202` arrive tout de suite. */
	redigester(username: string, date: string, envoyer: boolean): Promise<{ username: string; jour: string; envoyer: boolean }> {
		return this.#json('POST', `${this.#profil(username)}/journees/${encodeURIComponent(date)}/redigester`, {
			envoyer
		});
	}

	/** Refaire le digest d'une journée pour **tous** les profils en une seule tournée
	 * d'arrière-plan (« ReDigest Tous » de l'administration). */
	redigesterTous(date: string, envoyer: boolean): Promise<{ jour: string; envoyer: boolean; tous: true }> {
		return this.#json('POST', `/api/v1/journees/${encodeURIComponent(date)}/redigester`, { envoyer });
	}

	/** Gardés en mémoire quelques minutes : chaque visite anonyme de l'inscription les
	 * demande, deux fois sur une erreur de formulaire, alors que le catalogue ne bouge
	 * presque jamais. Une erreur n'est pas gardée : l'appel suivant réessaie. */
	async listerGabarits(): Promise<Gabarit[]> {
		const maintenant = this.#maintenant();
		if (this.#gabarits && maintenant < this.#gabarits.expireLe) return this.#gabarits.liste;
		const liste = await this.#json<Gabarit[]>('GET', '/api/v1/gabarits');
		this.#gabarits = { liste, expireLe: maintenant + this.#dureeGabaritsMs };
		return liste;
	}

	/** Les voix que la page profil propose : le registre de l'appli, pas une liste
	 * dupliquée ici. Pas de cache : la page la demande à chaque affichage, et le
	 * registre ne change qu'au déploiement. */
	listerVoix(): Promise<Voix[]> {
		return this.#json<Voix[]>('GET', '/api/v1/voix');
	}

	/** Le flux audio brut, statut et en-têtes compris : le relais les recopie.
	 *
	 * Rend la `Response` plutôt qu'un flux pour que 200, 206 et 416 passent intacts ;
	 * seules les erreurs JSON de l'API (404 surtout) deviennent des `ErreurApi`. */
	async audio(
		username: string,
		date: string,
		nom: string,
		options: { range?: string | null; signal?: AbortSignal } = {}
	): Promise<Response> {
		const chemin =
			`${this.#profil(username)}/journees/${encodeURIComponent(date)}` +
			`/audios/${encodeURIComponent(nom)}`;
		const entetes: Record<string, string> = {};
		if (options.range) entetes.Range = options.range;
		const reponse = await this.#appeler('GET', chemin, { entetes, signal: options.signal });
		if (reponse.status === 200 || reponse.status === 206 || reponse.status === 416) {
			return reponse;
		}
		throw await this.#erreur(reponse);
	}

	#profil(username: string): string {
		return `/api/v1/profils/${encodeURIComponent(username)}`;
	}

	#retour(username: string, date: string): string {
		return `${this.#profil(username)}/journees/${encodeURIComponent(date)}/retour`;
	}

	async #json<T>(methode: string, chemin: string, corps?: unknown, delaiMs?: number): Promise<T> {
		const entetes: Record<string, string> = { Accept: 'application/json' };
		let texte: string | undefined;
		if (corps !== undefined) {
			entetes['Content-Type'] = 'application/json';
			texte = JSON.stringify(corps);
		}
		const reponse = await this.#appeler(methode, chemin, {
			entetes,
			corps: texte,
			signal: AbortSignal.timeout(delaiMs ?? this.#delaiMs)
		});
		if (!reponse.ok) throw await this.#erreur(reponse);
		if (reponse.status === 204) return undefined as T;
		try {
			return (await reponse.json()) as T;
		} catch (cause) {
			// Un corps qui n'est pas du JSON, ou un délai qui expire en pleine lecture. Rendus en
			// `ErreurApi` comme une API muette, pour que les appelants qui font « au mieux » -
			// l'heure du passage dans la bienvenue, la liste des métiers, les rattrapent aussi
			// au lieu de laisser passer une 500 après coup.
			console.error(`API de résumé : réponse illisible (${methode} ${chemin}) :`, cause);
			throw new ErreurApi(0, 'Le service de résumé a rendu une réponse illisible.');
		}
	}

	async #appeler(
		methode: string,
		chemin: string,
		options: { entetes: Record<string, string>; corps?: string; signal?: AbortSignal }
	): Promise<Response> {
		if (!this.#base) {
			throw new ErreurApi(0, "RSSRESUME_API_URL n'est pas renseignée : l'API de résumé est injoignable.");
		}
		try {
			return await this.#fetch(this.#base + chemin, {
				method: methode,
				headers: { ...options.entetes, Authorization: `Bearer ${this.#jeton}` },
				body: options.corps,
				signal: options.signal
			});
		} catch (cause) {
			// Le message d'origine peut contenir l'URL interne : il va au journal, pas à la page.
			console.error(`API de résumé injoignable (${methode} ${chemin}) :`, cause);
			throw new ErreurApi(0, 'Le service de résumé est momentanément indisponible.');
		}
	}

	async #erreur(reponse: Response): Promise<ErreurApi> {
		let message = `Le service de résumé a répondu ${reponse.status}.`;
		let champ: string | null = null;
		try {
			const corps = (await reponse.json()) as { erreur?: unknown; champ?: unknown };
			if (typeof corps.erreur === 'string' && corps.erreur) message = corps.erreur;
			if (typeof corps.champ === 'string' && corps.champ) champ = corps.champ;
		} catch {
			// Corps absent ou non JSON : le message générique suffit.
		}
		if (reponse.status === 401) {
			// Un 401 est une erreur de déploiement (jeton faux), pas une faute de la personne.
			console.error('API de résumé : jeton refusé (401). Vérifier RSSRESUME_API_TOKEN.');
			message = 'Le service de résumé refuse la connexion du site.';
		}
		return new ErreurApi(reponse.status, message, champ);
	}

	/**
	 * Lit les coûts d’un profil sur 7 et 30 jours.
	 *
	 * Les clés sont en dur dans le code : pas de changement prévu, et le retour est déjà
	 * documenté dans le contrat.
	 */
	lireCouts(username: string): Promise<CoutsProfil> {
		return this.#json('GET', `${this.#profil(username)}/couts`);
	}
}

/** Un poste de dépense (scoring, résumé, éphéméride, montage, synthèse vocale), tel que
 * l'API le rend dans `par_typologie` : `cout` vaut `null` quand un appel du poste n'est
 * pas tarifé, et `caracteres` n'est présent que pour la synthèse vocale. */
export interface CoutsTypologie {
	appels: number;
	tokens_entree: number;
	tokens_sortie: number;
	tokens_raisonnement: number;
	cout: number | null;
	modeles: string[];
	caracteres?: number;
}

export interface CoutsPeriode {
	devise: string;
	total: number | null;
	tarification_complete: boolean;
	modeles_sans_tarif: string[];
	/** Répartition par poste de dépense, clé = typologie (scoring, resume, ephemeride,
	 * montage, tts) ; un poste sans appel a un coût de 0, pas une clé absente. */
	par_typologie: Record<string, CoutsTypologie>;
}

export interface CoutsProfil {
	couts_7j: CoutsPeriode;
	couts_30j: CoutsPeriode;
}
