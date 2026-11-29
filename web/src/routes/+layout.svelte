<script lang="ts">
	import '#lib/style.css';
	import { onMount } from 'svelte';
	import LecteurGlobal from '#lib/LecteurGlobal.svelte';
	import { LecteurAudio, fournirLecteur } from '#lib/lecteur.svelte.js';
	import { marquerLesEcoutes } from '#lib/ecoute.js';
	import type { LayoutProps } from './$types';

	let { data, children }: LayoutProps = $props();

	// Le layout survit aux navigations, pas les pages : l'écoute vit donc ici, et son marquage
	// aussi, une écoute lancée depuis la liste peut s'achever sur une autre page.
	const lecteur = fournirLecteur(new LecteurAudio());
	$effect(() => {
		if (!data.utilisateur) return;
		return marquerLesEcoutes(lecteur);
	});
	let stylePage = $state<'brutal' | 'minimaliste' | 'flat'>('brutal');
	let menuOuvert = $state(false);

	function basculerMenu(): void {
		menuOuvert = !menuOuvert;
	}

	function fermerMenu(): void {
		menuOuvert = false;
	}

	function appliquerStyle(style: 'brutal' | 'minimaliste' | 'flat'): void {
		stylePage = style;
		document.documentElement.dataset.stylePage = style;
		localStorage.setItem('rssresume-style-page', style);
	}

	function changerStyle(evenement: Event): void {
		const select = evenement.currentTarget as HTMLSelectElement;
		const styles = ['brutal', 'minimaliste', 'flat'] as const;
		const choix = select.value as (typeof styles)[number];
		appliquerStyle(styles.includes(choix) ? choix : 'brutal');
	}

	onMount(() => {
		if (!data.utilisateur?.admin) {
			appliquerStyle('brutal');
			return;
		}
		const enregistre = localStorage.getItem('rssresume-style-page');
		if (enregistre === 'minimaliste' || enregistre === 'maquette') {
			appliquerStyle('minimaliste');
			return;
		}
		if (enregistre === 'flat' || enregistre === 'material') {
			appliquerStyle('flat');
			return;
		}
		appliquerStyle('brutal');
	});
</script>

<svelte:head>
	<title>RSSResume</title>
</svelte:head>

<header class="entete">
	<nav aria-label="Navigation principale">
		<div class="barre-haute">
			<a class="marque" href="/" onclick={fermerMenu}>RSSResume</a>
			<button type="button" class="burger" aria-expanded={menuOuvert} aria-label={menuOuvert ? 'Fermer le menu' : 'Ouvrir le menu'} onclick={basculerMenu}>
				<span class="burger-ligne"></span>
				<span class="burger-ligne"></span>
				<span class="burger-ligne"></span>
			</button>
		</div>
		<div class="liens-menu" class:ouvert={menuOuvert}>
			{#if data.utilisateur}
				<a href="/resumes" onclick={fermerMenu}>Mes résumés</a>
				<a href="/profil" onclick={fermerMenu}>Mon profil</a>
				<a href="/profil/compte" onclick={fermerMenu}>Mon compte</a>
				{#if data.utilisateur.admin}
					<label class="choix-style">
						<span>Style de page</span>
						<select value={stylePage} onchange={changerStyle}>
							<option value="brutal">Brutal</option>
							<option value="minimaliste">Minimaliste</option>
							<option value="flat">Flat</option>
						</select>
					</label>
				{/if}
				<form method="POST" action="/deconnexion" class="deconnexion">
					<span class="qui">{data.utilisateur.username}</span>
					<button type="submit" class="lien">Se déconnecter</button>
				</form>
				{#if data.utilisateur.admin}
					<a class="administration" href="/admin" onclick={fermerMenu}>Administration</a>
				{/if}
			{:else}
				<a href="/connexion" onclick={fermerMenu}>Se connecter</a>
				<a href="/inscription" onclick={fermerMenu}>Créer un compte</a>
			{/if}
		</div>
	</nav>
</header>

<main>
	{@render children()}
</main>

<footer class="pied">
	<a href="/confidentialite">Confidentialité</a>
</footer>

<LecteurGlobal />
