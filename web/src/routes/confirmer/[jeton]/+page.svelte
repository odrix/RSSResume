<script lang="ts">
	import type { PageProps } from './$types';

	let { data, form }: PageProps = $props();
</script>

<svelte:head>
	<title>Confirmer l'adresse email, RSSResume</title>
</svelte:head>

<h1>Confirmer l'adresse email</h1>

{#snippet formulaire()}
	<form method="POST" class="formulaire carte">
		<p>
			{#if data.objet === 'inscription'}
				Confirmez que <strong>{data.email}</strong> est bien votre adresse email pour activer votre compte.
			{:else if data.objet === 'adresse'}
				Confirmez que <strong>{data.email}</strong> devient l'adresse email de connexion de votre compte.
			{:else}
				Confirmez que <strong>{data.email}</strong> accepte de recevoir le résumé quotidien RSSResume.
			{/if}
		</p>
		{#if data.objet === 'inscription'}
			<label>
				Mot de passe (facultatif, défini maintenant)
				<span class="aide">
					Au moins 12 caractères, une phrase fait très bien l'affaire. Laissez vide
					pour vous connecter uniquement avec un lien magique envoyé par email.
				</span>
				<input type="password" name="motDePasse" autocomplete="new-password" minlength="12" />
			</label>
		{/if}
		<button type="submit">Confirmer cette adresse email</button>
	</form>
{/snippet}

{#if form && 'confirme' in form}
	<p class="message succes" role="status">{form.confirme}</p>
	{#if 'destinatairesARevoir' in form && form.destinatairesARevoir}
		<p class="message erreur" role="alert">
			Les destinataires du digest n'ont pas pu être mis à jour automatiquement : revoyez-les dans
			<a href="/profil">Mon profil</a>.
		</p>
	{/if}
{:else if form && 'message' in form}
	<p class="message erreur" role="alert">{form.message}</p>
	{#if form.reafficher}{@render formulaire()}{/if}
{:else if data.invalide}
	<p class="message erreur" role="alert">{data.invalide}</p>
	<p><a href="/renvoyer-lien">Demander un nouveau lien</a></p>
{:else}
	{@render formulaire()}
{/if}
