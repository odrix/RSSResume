<script lang="ts">
	import { LIBELLES_AVIS } from '#lib/retour.js';
	import { REGIMES, libelleVoix, type Securite } from '#lib/profil.js';
	import Camembert from './Camembert.svelte';
	import type { PageProps } from './$types';

	let { data, form }: PageProps = $props();

	const format = new Intl.DateTimeFormat('fr-FR', { dateStyle: 'medium', timeStyle: 'short' });
	const quand = (iso: string | null) => (iso ? format.format(new Date(iso)) : '-');

	type PeriodeCouts = { total: number | null; devise: string; tarification_complete: boolean; modeles_sans_tarif: string[] };

	// Un coût inconnu vaut 0 plutôt qu'un « ? » : mieux que rien. Les modèles sans tarif
	// restent signalés à côté, pour ne pas faire croire à une tarification complète.
	const cout = (couts: PeriodeCouts | null) => {
		if (!couts) return { montant: '0', devise: '', note: '' };
		const note = couts.tarification_complete ? '' : `tarif partiel : ${couts.modeles_sans_tarif.join(', ')}`;
		return { montant: (couts.total ?? 0).toFixed(6), devise: couts.devise, note };
	};

	// Le coût par résumé divise par les journées produites de la période ; sans journée,
	// le coût par résumé est 0, pas une division par zéro.
	const coutParResume = (couts: PeriodeCouts | null, journees: number) => {
		if (!couts || !journees) return { montant: '0.000000', devise: couts?.devise ?? '' };
		return { montant: ((couts.total ?? 0) / journees).toFixed(6), devise: couts.devise };
	};

	const libelleSecurite = (valeur: string) => REGIMES.find((regime) => regime.valeur === (valeur as Securite))?.libelle ?? valeur;

	const tranchesSecurite = $derived(
		data.repartitionSecurite.map((tranche) => ({ ...tranche, libelle: libelleSecurite(tranche.libelle) }))
	);

	const onglets = [
		{ id: 'profils', libelle: 'Liste des profils', href: '/admin' },
		{ id: 'stats', libelle: 'Stats', href: '/admin?onglet=stats' },
		{ id: 'retours', libelle: 'Retours', href: '/admin?onglet=retours' }
	] as const;

	const maxCategories = $derived(Math.max(1, ...data.parCategorie.map((tranche) => tranche.nombre)));

	// Les lignes du tableau des coûts par poste : les postes des deux périodes réunis,
	// dans l'ordre où le serveur les rend (un poste absent d'une période vaut 0).
	const postesCouts = $derived.by(() => {
		const lignes = new Map<string, { libelle: string; cout7j: number; cout30j: number }>();
		for (const poste of data.repartitionCouts7j) {
			lignes.set(poste.typologie, { libelle: poste.libelle, cout7j: poste.cout, cout30j: 0 });
		}
		for (const poste of data.repartitionCouts30j) {
			const ligne = lignes.get(poste.typologie) ?? { libelle: poste.libelle, cout7j: 0, cout30j: 0 };
			lignes.set(poste.typologie, { ...ligne, libelle: poste.libelle, cout30j: poste.cout });
		}
		return [...lignes.values()];
	});

	// Le tri du tableau des profils : un seul à la fois, asc/desc en cliquant sur
	// l'en-tête de la colonne ; un autre clic sur la même colonne inverse le sens.
	type Ligne = (typeof data.lignes)[number];
	type SensTri = 'asc' | 'desc';

	interface Colonne {
		cle: string;
		libelle: string;
		mobileCache?: boolean;
		valeur: (ligne: Ligne) => string | number;
	}

	// Les deux vues de la liste : les chiffres d'usage avec le re-digest d'un côté,
	// les informations du compte et du profil avec les actions sur le compte de l'autre.
	const colonnesUsage: Colonne[] = [
		{ cle: 'utilisateur', libelle: 'Utilisateur', valeur: (l) => l.username },
		// « toutes » (null) triée comme le plus grand nombre de catégories.
		{ cle: 'categories', libelle: 'Catégories', valeur: (l) => (l.categoriesLibelles === null ? Number.MAX_SAFE_INTEGER : l.categoriesLibelles.length) },
		{ cle: 'inscrit', libelle: 'Inscrit', mobileCache: true, valeur: (l) => l.inscritLe ?? '' },
		{ cle: 'modifie', libelle: 'Profil modifié', mobileCache: true, valeur: (l) => l.modifieLe ?? '' },
		{ cle: 'connexion', libelle: 'Dernière connexion', valeur: (l) => l.derniereConnexionLe ?? '' },
		{ cle: 'consultations7j', libelle: 'Consultations 7 j', valeur: (l) => l.consultations7j },
		{ cle: 'ecoutes7j', libelle: 'Écoutes 7 j', valeur: (l) => l.ecoutes7j },
		{ cle: 'retours7j', libelle: 'Retours 7 j', valeur: (l) => l.retours7j },
		{ cle: 'journees7j', libelle: 'Journées 7 j', mobileCache: true, valeur: (l) => l.journees7j },
		{ cle: 'journees30j', libelle: 'Journées 30 j', mobileCache: true, valeur: (l) => l.journees30j },
		{ cle: 'cout7j', libelle: 'Coût 7 j', valeur: (l) => l.couts7j?.total ?? 0 },
		{ cle: 'cout30j', libelle: 'Coût 30 j', valeur: (l) => l.couts30j?.total ?? 0 },
		{ cle: 'coutParResume7j', libelle: 'Coût/résumé 7 j', valeur: (l) => (l.couts7j && l.journees7j ? (l.couts7j.total ?? 0) / l.journees7j : 0) },
		{ cle: 'coutParResume30j', libelle: 'Coût/résumé 30 j', mobileCache: true, valeur: (l) => (l.couts30j && l.journees30j ? (l.couts30j.total ?? 0) / l.journees30j : 0) }
	];

	const colonnesInfo: Colonne[] = [
		{ cle: 'utilisateur', libelle: 'Utilisateur', valeur: (l) => l.username },
		{ cle: 'compte', libelle: 'Compte', mobileCache: true, valeur: (l) => l.emailCompte ?? '' },
		{ cle: 'profil', libelle: 'Profil', mobileCache: true, valeur: (l) => l.profilChoisi ?? 'N/A' },
		{ cle: 'securite', libelle: 'Sécurité', valeur: (l) => (l.securite ? libelleSecurite(l.securite) : '-') },
		{ cle: 'voix', libelle: 'Voix', valeur: (l) => (l.modifieLe === null ? '-' : libelleVoix(data.voix, l.voix)) },
		// « toutes » (null) triée comme le plus grand nombre de catégories.
		{ cle: 'categories', libelle: 'Catégories', valeur: (l) => (l.categoriesLibelles === null ? Number.MAX_SAFE_INTEGER : l.categoriesLibelles.length) },
		{ cle: 'inscrit', libelle: 'Inscrit', mobileCache: true, valeur: (l) => l.inscritLe ?? '' },
		{ cle: 'etatEmail', libelle: 'État email', mobileCache: true, valeur: (l) => (l.desabonne ? 'désabonné' : l.modifieLe === null ? 'sans profil' : 'actif') },
		{ cle: 'etat', libelle: 'État', valeur: (l) => (l.desactive ? 'désactivé' : '') },
		{ cle: 'cout7j', libelle: 'Coût 7 j', valeur: (l) => l.couts7j?.total ?? 0 }
	];

	// La vue demandée commande les colonnes triables et les cellules affichées.
	const colonnesActives = $derived(data.vue === 'info' ? colonnesInfo : colonnesUsage);

	let tri = $state<{ cle: string; sens: SensTri } | null>(null);

	const basculerTri = (cle: string) => {
		tri = tri?.cle === cle ? { cle, sens: tri.sens === 'asc' ? 'desc' : 'asc' } : { cle, sens: 'asc' };
	};

	const ariaSort = (cle: string): 'none' | 'ascending' | 'descending' =>
		tri?.cle === cle ? (tri.sens === 'asc' ? 'ascending' : 'descending') : 'none';

	// À égalité, le username départage : la liste ne bouge pas d'un rendu à l'autre.
	const lignesTriees = $derived.by(() => {
		const courant = tri;
		if (!courant) return data.lignes;
		const colonne = colonnesActives.find((c) => c.cle === courant.cle);
		if (!colonne) return data.lignes;
		const sens = courant.sens === 'asc' ? 1 : -1;
		return [...data.lignes].sort((a, b) => {
			const va = colonne.valeur(a);
			const vb = colonne.valeur(b);
			const cmp = typeof va === 'number' && typeof vb === 'number' ? va - vb : String(va).localeCompare(String(vb));
			return cmp * sens || a.username.localeCompare(b.username);
		});
	});

	// La popup de re-digest : `username` null = « ReDigest Tous ». La date proposée est
	// hier, la journée que le dernier passage aurait dû raconter.
	let popup = $state<{ username: string | null } | null>(null);
	let dateChoisie = $state('');
	let envoyerCoche = $state(true);

	const enAAAA_MM_JJ = (d: Date) =>
		`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

	const ouvrirPopup = (username: string | null) => {
		dateChoisie = enAAAA_MM_JJ(new Date(Date.now() - 86_400_000));
		envoyerCoche = true;
		popup = { username };
	};

	const fermerPopup = () => {
		popup = null;
	};
</script>

<svelte:head>
	<title>Administration, RSSResume</title>
</svelte:head>

<h1>Administration</h1>

<nav class="onglets" aria-label="Sections de l'administration">
	{#each onglets as onglet (onglet.id)}
		<a href={onglet.href} class:actif={data.onglet === onglet.id} aria-current={data.onglet === onglet.id ? 'page' : undefined}>
			{onglet.libelle}
		</a>
	{/each}
</nav>

{#if data.erreur}
	<p class="message erreur" role="alert">
		Profils indisponibles : {data.erreur} Seuls les comptes du site sont listés.
	</p>
{/if}

<!-- L'en-tête triable des deux vues de la liste : même bouton, mêmes flèches, seules
     les colonnes changent. -->
{#snippet enteteTri(colonnes: Colonne[])}
	<tr>
		{#each colonnes as colonne (colonne.cle)}
			<th scope="col" class:mobile-cache={colonne.mobileCache} aria-sort={ariaSort(colonne.cle)}>
				<button type="button" class="tri-colonne" onclick={() => basculerTri(colonne.cle)}>
					{colonne.libelle}
					{#if tri?.cle === colonne.cle}
						<span class="fleche" aria-hidden="true">{tri.sens === 'asc' ? '▲' : '▼'}</span>
					{/if}
				</button>
			</th>
		{/each}
		<th scope="col"><span class="visuellement-cache">Actions</span></th>
	</tr>
{/snippet}

{#if data.onglet === 'profils'}
	<p class="attenue">{data.lignes.length} profil(s) ou compte(s).</p>

	<!-- Le sélecteur de vue et « ReDigest Tous » partagent une ligne : l'action reste à
	     portée de main sans quitter le sélecteur, et n'a pas de sens en vue Info. -->
	<div class="ligne-vues">
		<nav class="onglets vues" aria-label="Vues de la liste des profils">
			<a href="/admin?vue=usage" class:actif={data.vue === 'usage'} aria-current={data.vue === 'usage' ? 'page' : undefined}>
				Usage
			</a>
			<a href="/admin?vue=info" class:actif={data.vue === 'info'} aria-current={data.vue === 'info' ? 'page' : undefined}>
				Infos
			</a>
		</nav>
		{#if data.vue === 'usage'}
			<button type="button" class="redigest" onclick={() => ouvrirPopup(null)}>ReDigest Tous</button>
		{/if}
	</div>

	{#if form?.message}
		<p class="message erreur" role="alert">{form.message}</p>
	{:else if form && 'supprime' in form}
		<p class="message succes" role="status">« {form.supprime} » a été supprimé : compte, profil, historique et fichiers de sortie effacés.</p>
	{:else if form && 'desactive' in form}
		<p class="message succes" role="status">Le compte de « {form.desactive} » est désactivé : plus de connexion possible, il peut être réactivé.</p>
	{:else if form && 'reactive' in form}
		<p class="message succes" role="status">Le compte de « {form.reactive} » est réactivé.</p>
	{:else if form && 'redigest' in form && form.redigest}
		{@const redigest = form.redigest}
		<p class="message succes" role="status">
			Re-digest du {redigest.date} lancé pour {redigest.username ?? 'tous les profils'}{redigest.envoyer
				? ', la lettre sera envoyée par mail'
				: ''}. Il tourne en arrière-plan, cela prend quelques minutes.
		</p>
	{/if}

	{#if data.vue === 'usage'}
		<div class="table-defile">
			<table class="ligne-unique">
				<thead>
					{@render enteteTri(colonnesUsage)}
				</thead>
				<tbody>
					{#each lignesTriees as ligne (ligne.username)}
						{@const c7 = cout(ligne.couts7j)}
						{@const c30 = cout(ligne.couts30j)}
						{@const par7 = coutParResume(ligne.couts7j, ligne.journees7j)}
						{@const par30 = coutParResume(ligne.couts30j, ligne.journees30j)}
						<tr class:desactive={ligne.desactive}>
							<td>
								<strong>{ligne.username}</strong>
								{#if ligne.prenom}<br /><span class="attenue">{ligne.prenom}</span>{/if}
							</td>
							<td>{ligne.categoriesLibelles === null ? (ligne.modifieLe === null ? '-' : 'toutes') : ligne.categoriesLibelles.length}</td>
							<td class="mobile-cache">{quand(ligne.inscritLe)}</td>
							<td class="mobile-cache">{quand(ligne.modifieLe)}</td>
							<td>{quand(ligne.derniereConnexionLe)}</td>
							<td>{ligne.consultations7j}</td>
							<td>{ligne.ecoutes7j}</td>
							<td>{ligne.retours7j}</td>
							<td class="mobile-cache">{ligne.journees7j}</td>
							<td class="mobile-cache">{ligne.journees30j}</td>
							<td>
								{c7.montant} {c7.devise}
								{#if c7.note}<br /><span class="attenue">{c7.note}</span>{/if}
							</td>
							<td>
								{c30.montant} {c30.devise}
								{#if c30.note}<br /><span class="attenue">{c30.note}</span>{/if}
							</td>
							<td>{par7.montant} {par7.devise}</td>
							<td class="mobile-cache">{par30.montant} {par30.devise}</td>
							<td>
								<a href="/resumes/{encodeURIComponent(ligne.username)}">Résumés</a>
								{#if ligne.modifieLe !== null}
									<button type="button" class="redigest" onclick={() => ouvrirPopup(ligne.username)}>ReDigest</button>
								{/if}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{:else}
		<div class="table-defile">
			<table class="ligne-unique">
				<thead>
					{@render enteteTri(colonnesInfo)}
				</thead>
				<tbody>
					{#each lignesTriees as ligne (ligne.username)}
						{@const c7 = cout(ligne.couts7j)}
						<tr class:desactive={ligne.desactive}>
							<td>
								<strong>{ligne.username}</strong>
								{#if ligne.prenom}<br /><span class="attenue">{ligne.prenom}</span>{/if}
							</td>
							<td class="mobile-cache">
								{#if ligne.emailCompte}
									{ligne.emailCompte}
									{#if ligne.admin}<br /><span class="attenue">admin</span>{/if}
									{#if !ligne.confirme}<br /><span class="attenue">en attente de confirmation</span>{/if}
								{:else}
									<span class="attenue">pas de compte</span>
								{/if}
							</td>
							<td class="mobile-cache">{ligne.profilChoisi ?? 'N/A'}</td>
							<td>{ligne.securite ? libelleSecurite(ligne.securite) : '-'}</td>
							<td>{ligne.modifieLe === null ? '-' : libelleVoix(data.voix, ligne.voix)}</td>
							<td>{ligne.categoriesLibelles === null ? (ligne.modifieLe === null ? '-' : 'toutes') : ligne.categoriesLibelles.length}</td>
							<td class="mobile-cache">{quand(ligne.inscritLe)}</td>
							<td class="mobile-cache">{ligne.desabonne ? 'désabonné' : ligne.modifieLe === null ? 'sans profil' : 'actif'}</td>
							<td>
								{#if ligne.desactive}
									<span class="attenue">désactivé</span>
								{:else}
									-
								{/if}
							</td>
							<td>
								{c7.montant} {c7.devise}
								{#if c7.note}<br /><span class="attenue">{c7.note}</span>{/if}
							</td>
							<td>
								<a href="/resumes/{encodeURIComponent(ligne.username)}">Résumés</a>
								{#if ligne.emailCompte && !ligne.desactive}
									<form method="POST" action="?/desactiver" class="suppression">
										<input type="hidden" name="username" value={ligne.username} />
										<button type="submit" class="desactiver">Désactiver</button>
									</form>
								{:else if ligne.emailCompte && ligne.desactive}
									<form method="POST" action="?/reactiver" class="suppression">
										<input type="hidden" name="username" value={ligne.username} />
										<button type="submit" class="reactiver">Réactiver</button>
									</form>
								{/if}
								{#if ligne.emailCompte || ligne.modifieLe !== null}
									<form
										method="POST"
										action="?/supprimer"
										class="suppression"
										onsubmit={(evenement) => {
											if (!confirm(`Supprimer définitivement ${ligne.username} ? Compte, profil, historique et fichiers de sortie seront effacés.`)) {
												evenement.preventDefault();
											}
										}}
									>
										<input type="hidden" name="username" value={ligne.username} />
										<button type="submit" class="danger">Supprimer</button>
									</form>
								{/if}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}

	{#if popup}
		<div
			class="fond-modale"
			onclick={fermerPopup}
			onkeydown={(e) => e.key === 'Escape' && fermerPopup()}
			role="presentation"
		>
			<div
				class="modale"
				role="dialog"
				aria-modal="true"
				aria-labelledby="titre-redigest"
				tabindex="-1"
				onclick={(e) => e.stopPropagation()}
				onkeydown={(e) => e.stopPropagation()}
			>
				<form method="POST" action="?/redigest">
					{#if popup.username}
						<input type="hidden" name="username" value={popup.username} />
					{/if}
					<h2 id="titre-redigest">
						Re-digest{#if popup.username}&nbsp;de «&nbsp;{popup.username}&nbsp;»{/if}
					</h2>
					<p class="attenue">
						La journée choisie est relue en entier (articles lus et non lus), le scoring n'est refait que
						s'il n'a pas déjà été fait, puis le digest est produit.
					</p>
					<p>
						<label for="redigest-date">Journée à refaire</label>
						<input id="redigest-date" type="date" name="date" bind:value={dateChoisie} max={enAAAA_MM_JJ(new Date())} required />
					</p>
					<p>
						<label class="case">
							<input type="checkbox" name="envoyer" bind:checked={envoyerCoche} />
							envoyer (par mail)
						</label>
					</p>
					<p class="boutons-modale">
						<button type="submit" class="valider">Valider</button>
						<button type="button" onclick={fermerPopup}>Annuler</button>
					</p>
				</form>
			</div>
		</div>
	{/if}
{:else if data.onglet === 'stats'}
	<h2>Usage de la semaine</h2>
	<ul>
		<li>{data.inscriptions7j} inscription(s) confirmée(s) sur 7 jours</li>
		<li>{data.inscriptions30j} inscription(s) confirmée(s) sur 30 jours</li>
		<li>
			Coût total des 7 derniers jours : {data.coutTotalSemaine.toFixed(6)} {data.deviseSemaine ?? ''}
			{#if data.modelesSansTarifSemaine.length}
				<span class="attenue">(tarif partiel : {data.modelesSansTarifSemaine.join(', ')})</span>
			{/if}
		</li>
		<li>
			Coût total des 30 derniers jours : {data.coutTotal30j.toFixed(6)} {data.devise30j ?? ''}
			{#if data.modelesSansTarif30j.length}
				<span class="attenue">(tarif partiel : {data.modelesSansTarif30j.join(', ')})</span>
			{/if}
		</li>
	</ul>
	<p class="attenue">Écoutes et consultations sont celles servies par le site : le lien audio de la lettre quand le réglage d’envoi par lien est activé, et le lecteur des pages des résumés. Hors mesure : l’audio envoyé en pièce jointe, et toute écoute d’un profil sans compte sur le site.</p>

	<h2>Répartition des coûts par poste</h2>
	<table class="categories">
		<thead>
			<tr><th scope="col">Poste</th><th scope="col">7 derniers jours</th><th scope="col">30 derniers jours</th></tr>
		</thead>
		<tbody>
			{#each postesCouts as poste (poste.libelle)}
				<tr>
					<td>{poste.libelle}</td>
					<td>{poste.cout7j.toFixed(6)} {data.deviseSemaine ?? ''}</td>
					<td>{poste.cout30j.toFixed(6)} {data.devise30j ?? ''}</td>
				</tr>
			{/each}
		</tbody>
	</table>

	<h2>Répartition</h2>
	<div class="camemberts">
		<Camembert titre="Profils choisis" tranches={data.repartitionProfils} />
		<Camembert titre="Types de sécurité" tranches={tranchesSecurite} />
		<Camembert titre="Répartition des voix" tranches={data.repartitionVoix} />
	</div>

	<h2>Catégories suivies</h2>
	{#if !data.parCategorie.length}
		<p class="attenue">Aucun profil.</p>
	{:else}
		<table class="categories">
			<thead>
				<tr><th scope="col">Catégorie</th><th scope="col">Personnes</th><th scope="col"><span class="visuellement-cache">Répartition</span></th></tr>
			</thead>
			<tbody>
				{#each data.parCategorie as tranche (tranche.libelle)}
					<tr>
						<td>{tranche.libelle}</td>
						<td>{tranche.nombre}</td>
						<td class="barre-cellule">
							<div class="barre" style="width: {(tranche.nombre / maxCategories) * 100}%"></div>
						</td>
					</tr>
				{/each}
			</tbody>
		</table>
	{/if}
{:else}
	<h2>Retours</h2>

	{#if data.erreurRetours}
		<p class="message erreur" role="alert">Retours indisponibles : {data.erreurRetours}</p>
	{:else if !data.retours.length}
		<p class="attenue">Aucun retour pour l'instant.</p>
	{:else}
		<p class="attenue">{data.retours.length} retour(s), les plus récents d'abord.</p>
		<div class="table-defile">
			<table class="ligne-unique">
				<thead>
					<tr>
						<th scope="col">Reçu le</th>
						<th scope="col">Profil</th>
						<th scope="col">Journée</th>
						<th scope="col">Avis</th>
						<th scope="col">Commentaire</th>
					</tr>
				</thead>
				<tbody>
					{#each data.retours as retour, rang (rang)}
						<tr>
							<td>{quand(retour.vote_le)}</td>
							<td>
								{#if retour.username}{retour.username}{:else}<span class="attenue">profil supprimé</span>{/if}
							</td>
							<td>
								{#if retour.username}
									<a href="/resumes/{encodeURIComponent(retour.username)}/{retour.jour}">{retour.jour}</a>
								{:else}
									{retour.jour}
								{/if}
							</td>
							<td>{LIBELLES_AVIS[retour.avis]}</td>
							<td class="commentaire">{retour.commentaire}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
{/if}

<style>
	.onglets {
		display: flex;
		gap: 0.5rem;
		margin-bottom: 1.5rem;
		flex-wrap: wrap;
	}

	.onglets a {
		padding: 0.45rem 0.9rem;
		border: 3px solid var(--bord);
		background: var(--surface);
		color: var(--texte);
		text-decoration: none;
		box-shadow: var(--ombre);
	}

	.onglets a.actif {
		background: var(--texte);
		color: var(--surface);
	}

	/* Le sélecteur de vue de la liste des profils, sous les onglets de section. */
	.vues {
		margin-bottom: 0;
	}

	/* « ReDigest Tous » partage la ligne du sélecteur de vue, poussé à droite. */
	.ligne-vues {
		display: flex;
		align-items: center;
		gap: 0.5rem;
		flex-wrap: wrap;
		margin-bottom: 1rem;
	}

	.ligne-vues button.redigest {
		margin-left: auto;
	}

	/* Les valeurs tiennent sur une seule ligne : le tableau défile horizontalement
	 * plutôt que de couper les adresses, les dates ou les coûts. */
	.ligne-unique th,
	.ligne-unique td {
		white-space: nowrap;
	}

	.ligne-unique .commentaire {
		white-space: pre-wrap;
	}

	/* En-tête de colonne triable : un bouton qui prend toute la cellule et garde
	 * le style du th (fond sombre, texte clair, capitales), avec la flèche de sens. */
	.tri-colonne {
		display: flex;
		align-items: center;
		gap: 0.35rem;
		width: 100%;
		padding: 0;
		border: 0;
		box-shadow: none;
		background: none;
		color: inherit;
		font: inherit;
		text-transform: inherit;
		letter-spacing: inherit;
		text-align: left;
		cursor: pointer;
	}

	.tri-colonne:hover {
		text-decoration: underline;
		text-underline-offset: 3px;
	}

	.tri-colonne .fleche {
		font-size: 0.7rem;
	}

	.camemberts {
		display: flex;
		gap: 1.5rem;
		flex-wrap: wrap;
		margin-bottom: 2rem;
	}

	.categories {
		max-width: 40rem;
	}

	.barre-cellule {
		width: 40%;
	}

	.barre {
		height: 0.9rem;
		background: var(--texte);
		min-width: 2px;
	}

	/* Le commentaire garde ses retours à la ligne, sans jamais être lu comme du balisage :
	 * Svelte l'échappe, le CSS seul le met en forme. */
	.commentaire {
		white-space: pre-wrap;
	}

	.suppression {
		display: inline-block;
		margin-left: 0.5rem;
	}

	/* Ligne d'un profil désactivé : toute la ligne passe en grisé. */
	tr.desactive {
		color: var(--attenue);
	}

	tr.desactive a {
		color: var(--attenue);
	}

	/* Boutons d'action en « outlined » : bordure et texte colorés, fond surface.
	 * Même police et même graisse que les autres boutons ; le survol assombrit le fond. */
	.suppression button {
		cursor: pointer;
		background: var(--surface);
		border: 3px solid;
		font: 900 1rem/1 Arial, Helvetica, sans-serif;
		padding: 0.75rem 1rem;
		text-transform: uppercase;
	}

	.suppression button:hover {
		background: var(--fond);
	}

	.suppression .danger {
		color: var(--erreur);
		border-color: var(--erreur);
	}

	.suppression .desactiver {
		color: #c2410c;
		border-color: #c2410c;
	}

	.suppression .reactiver {
		color: #1d4ed8;
		border-color: #1d4ed8;
	}

	/* Le re-digest ouvre une popup, c'est un bouton comme les autres mais en « outlined »
	 * dans son propre ton, posé à côté des actions de la ligne. */
	button.redigest {
		cursor: pointer;
		background: var(--surface);
		border: 3px solid #0f766e;
		color: #0f766e;
		font: 900 1rem/1 Arial, Helvetica, sans-serif;
		padding: 0.75rem 1rem;
		text-transform: uppercase;
		margin-left: 0.5rem;
	}

	button.redigest:hover {
		background: var(--fond);
	}

	.fond-modale {
		position: fixed;
		inset: 0;
		background: rgba(0, 0, 0, 0.45);
		display: flex;
		align-items: center;
		justify-content: center;
		z-index: 10;
	}

	.modale {
		background: var(--surface);
		color: var(--texte);
		border: 3px solid var(--bord);
		box-shadow: var(--ombre);
		padding: 1.5rem;
		max-width: 32rem;
	}

	.modale h2 {
		margin-top: 0;
	}

	.modale input[type='date'] {
		font: inherit;
		padding: 0.4rem;
		border: 3px solid var(--bord);
		background: var(--surface);
		color: var(--texte);
		margin-left: 0.5rem;
	}

	.modale .case {
		display: flex;
		align-items: center;
		gap: 0.5rem;
	}

	.boutons-modale {
		display: flex;
		gap: 0.75rem;
	}

	.boutons-modale button {
		cursor: pointer;
		background: var(--surface);
		border: 3px solid var(--bord);
		color: var(--texte);
		font: 900 1rem/1 Arial, Helvetica, sans-serif;
		padding: 0.75rem 1rem;
		text-transform: uppercase;
	}

	.boutons-modale button:hover {
		background: var(--fond);
	}

	.boutons-modale .valider:hover {
		background: var(--attenue);
	}

	.boutons-modale .valider {
		background: var(--texte);
		color: var(--surface);
	}

	.visuellement-cache {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
	}

	/* Sur mobile, seules les colonnes essentielles restent visibles :
	 * le tableau défile sinon horizontalement de façon illisible. */
	@media (max-width: 900px) {
		.mobile-cache {
			display: none;
		}
	}
</style>
