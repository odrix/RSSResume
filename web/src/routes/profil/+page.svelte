<script lang="ts">
	import {
		AXES_PAR_DEFAUT,
		categoriesACocher,
		neSuitQueDesAlertes,
		NOMBRE_MAX_AXES,
		NOMBRE_MIN_AXES,
		REGIMES,
		versLignes,
		versLignesAxes,
		type LigneStack,
		type ProfilSaisi,
		type Securite
	} from '#lib/profil.js';
	import { triNaturel } from '#lib/journee.js';
	import type { PageProps } from './$types';

	let { data, form }: PageProps = $props();

	/** Les champs sous lesquels un refus s'affiche. Un refus d'un autre champ, ou d'une
	 * section que la page ne montre pas (les adresses de réception), reste un message en
	 * tête de page. */
	const CHAMPS_AFFICHES = ['profil', 'prenom', 'securite', 'voix', 'stack', 'axes'];

	// Après un refus, la page réaffiche ce qui a été saisi, pas ce qui est en base.
	const saisieRefusee = $derived(form && 'saisie' in form ? form.saisie : null);
	const source = $derived<ProfilSaisi | null>(saisieRefusee ?? data.depart);
	// Les adresses en attente restent dans la liste : enregistrer sans les retirer les garde
	// en attente, les effacer de la liste annule leur ajout.
	const adresses = $derived(
		saisieRefusee ? saisieRefusee.email : [...(data.depart?.email ?? []), ...data.enAttente]
	);

	const categoriesProposees = $derived(categoriesACocher(data.categories));
	/** La voix de repli du registre, pour libeller l'option « Par défaut ». */
	const voixDefaut = $derived(data.voix.find((voix) => voix.defaut) ?? null);

	/** La voix choisie dans la liste, relevée à la volée pour jouer son extrait ; `null`
	 * tant que la liste n'a pas changé : c'est alors la voix du profil affiché. */
	let voixSaisie = $state<string | null>(null);
	/** Le nom de la voix dont l'extrait se joue : la saisie si elle a changé, sinon celle
	 * du profil, et la voix de repli quand « Par défaut » est choisi. */
	const nomExtrait = $derived((voixSaisie ?? source?.voix ?? '') || (voixDefaut?.nom ?? ''));
	const urlExtrait = $derived(nomExtrait ? `/extraits/${nomExtrait}.mp3` : null);

	let lecteur = $state<HTMLAudioElement | null>(null);
	let lectureEnCours = $state(false);
	let extraitAbsent = $state(false);

	/** Changer de voix arrête l'extrait en cours : l'attribut `src` de l'audio suit la
	 * voix choisie, et le changer interrompt la lecture en cours. */
	function voixChangee(evenement: Event) {
		voixSaisie = (evenement.currentTarget as HTMLSelectElement).value;
	}

	function basculerExtrait() {
		if (!lecteur || !urlExtrait) return;
		if (lectureEnCours) {
			lecteur.pause();
			return;
		}
		extraitAbsent = false;
		// Un fichier absent ou illisible rejette play() et déclenche l'événement error de
		// l'élément audio, qui affiche le message ; ce catch couvre les autres refus.
		lecteur.play().catch(() => {
			extraitAbsent = true;
			lectureEnCours = false;
		});
	}

	const champRefuse = $derived.by(() => {
		if (!form || !('champ' in form) || !form.champ) return null;
		const affiches = categoriesProposees.length ? [...CHAMPS_AFFICHES, 'categories'] : CHAMPS_AFFICHES;
		return affiches.includes(form.champ) ? form.champ : null;
	});

	function erreurDe(champ: string): string | null {
		return champRefuse === champ && form && 'message' in form ? (form.message ?? null) : null;
	}

	/** Sans clé `categories`, le profil suit tout le catalogue : tout est coché. */
	function suivie(libelle: string): boolean {
		return source?.categories == null || source.categories.includes(libelle);
	}

	// Saisie en cours des deux champs qui commandent l'avertissement « aucun », relevée à la
	// volée (`null` tant que rien n'a changé) : sans JavaScript, l'avertissement se déduit du
	// profil affiché, avec JavaScript il suit la saisie en direct.
	let securiteSaisie = $state<Securite | null>(null);
	let categoriesSaisies = $state<string[] | null>(null);

	/** Vrai quand le formulaire part vers l'aperçu : le bouton « Aperçu » montre un loader
	 * et les deux boutons sont désactivés, le temps que la page revienne avec le résultat. */
	let apercuEnCours = $state(false);

	/** Vrai quand le formulaire part vers « Résumer du jour » : le bouton est désactivé
	 * pendant l'envoi, un seul lancement. */
	let redigestEnCours = $state(false);

	/** Vrai en régime « aucun » quand seules les catégories 1 et 2 (alertes de sécurité,
	 *  exclues de la journée dans ce régime) sont cochées : le digest serait vide. Dès qu'une
	 *  autre catégorie est cochée, plus d'avertissement. */
	const avertirAucun = $derived.by(() => {
		const securite = securiteSaisie ?? source?.securite ?? 'exploitant';
		const cochees = categoriesSaisies ?? categoriesProposees.map((c) => c.libelle).filter(suivie);
		return (
			!data.categories?.ouvert &&
			categoriesProposees.length > 0 &&
			securite === 'aucun' &&
			neSuitQueDesAlertes(cochees)
		);
	});

	function relireCategories(evenement: Event): void {
		const champ = evenement.currentTarget as HTMLInputElement;
		categoriesSaisies = champ.form
			? Array.from(champ.form.querySelectorAll<HTMLInputElement>('input[name="categories"]:checked')).map(
					(c) => c.value
				)
			: [];
	}

	const exemple = $derived(
		data.gabarits.find((gabarit) => gabarit.metier === data.gabaritApplique?.metier) ?? data.gabarits[0]
	);
	const lignesAxes = $derived(versLignesAxes(source?.axes));

	// Une ligne libre en fin de liste, pour qu'on puisse ajouter un composant même sans
	// JavaScript. Dérivée mais réassignable : les boutons la modifient, une nouvelle réponse
	// du serveur la recalcule. Les champs ne sont pas liés : la liste est indexée par
	// objet, chaque champ garde donc ce qu'on y a tapé quand une autre ligne disparaît.
	let lignes = $derived<LigneStack[]>([
		...versLignes(source?.stack ?? []),
		{ nom: '', alias: '' }
	]);

	function ajouter() {
		lignes = [...lignes, { nom: '', alias: '' }];
	}

	function retirer(ligne: LigneStack) {
		lignes = lignes.filter((autre) => autre !== ligne);
		if (!lignes.length) ajouter();
	}

	/** « 1er », « 2ᵉ »… : le rang de l'aperçu dans la journée, dit dans l'en-tête. */
	function ordinal(rang: number): string {
		return rang === 1 ? '1er' : `${rang}ᵉ`;
	}
</script>

<svelte:head>
	<title>Mon profil, RSSResume</title>
</svelte:head>

<h1>Mon profil</h1>

{#if form && 'enregistre' in form}
	<p class="message succes" role="status">
		Profil enregistré.
		{#if form.liensEnvoyes?.length}
			Un lien de confirmation a été envoyé à {form.liensEnvoyes.join(', ')} : l'adresse ne recevra
			le résumé qu'une fois ce lien ouvert.
		{/if}
	</p>
{/if}
{#if form && 'redigest' in form && form.redigest}
	<p class="message succes" role="status">
		Le résumé du {form.redigest.date} est en cours de génération : il vous sera envoyé par email.
	</p>
{/if}
{#if form && 'message' in form}
	<p class="message erreur" role="alert">
		{#if champRefuse}
			Le profil n'a pas été enregistré : le champ signalé ci-dessous est à corriger.
		{:else}
			{form.message}
		{/if}
	</p>
{:else if data.erreur}
	<p class="message erreur" role="alert">{data.erreur}</p>
{/if}

{#if data.gabaritApplique && !saisieRefusee}
	<p class="message annonce" role="status">
		Formulaire pré-rempli avec le gabarit « {data.gabaritApplique.libelle} » :
		{#if data.gabaritApplique.categories}
			texte, régime, rubriques et catégories.
		{:else}
			texte, régime et rubriques ; vos catégories ne changent pas.
		{/if}
		Rien n'est enregistré tant que vous n'avez pas cliqué sur « Enregistrer ».
	</p>
{/if}

{#if form && 'apercu' in form && form.apercu}
	{@const apercu = form.apercu}
	{@const categoriesTriees = [...apercu.categories].sort((a, b) => triNaturel(a.categorie, b.categorie))}
	<section class="apercu carte" aria-label="Aperçu de la veille avec la saisie en cours">
		<h2>Aperçu de la veille du {apercu.jour}</h2>
		<p class="aide-apercu">
			Pour chaque article un score est calculé selon votre profil et paramètres choisis.
			Le score minimum pour être retenu est de 7. En cas de peu d'articles le score de repli est 5.
		</p>
		<p>
			{apercu.retenus} article(s) retenu(s) sur {apercu.articles_lus} lu(s).
			{ordinal(apercu.rang_jour)} aperçu aujourd'hui, limite {apercu.limite_jour} par jour.
		</p>
		{#each categoriesTriees as categorie (categorie.categorie)}
			<details open={categoriesTriees.length <= 2}>
				<summary>
					<strong>{categorie.categorie}</strong> ({categorie.articles_lus} article(s) lu(s)) - seuil appliqué {categorie.seuil_applique}{#if categorie.repliee}
						(repli){/if}
				</summary>
				{#if categorie.articles.length}
					<ul>
						{#each categorie.articles as article (article.url + article.titre)}
							<li>
								<strong>{article.titre}</strong> ({article.source}) - {article.score}/10
								{#if article.angle}<p class="aide angle">{article.angle}</p>{/if}
							</li>
						{/each}
					</ul>
				{:else}
					<p class="aide">Aucun article ne passe le seuil {categorie.seuil_applique}.</p>
				{/if}
				{#if categorie.juste_sous_le_seuil.length}
					<details>
						<summary>Juste sous le seuil ({categorie.juste_sous_le_seuil.length})</summary>
						<ul>
							{#each categorie.juste_sous_le_seuil as article (article.url + article.titre)}
								<li><strong>{article.titre}</strong> ({article.source}) - {article.score}/10</li>
							{/each}
						</ul>
					</details>
				{/if}
			</details>
		{/each}
	</section>
{/if}

<!-- L'action est explicite : sans elle, le POST garderait `?gabarit=` dans l'adresse, et la
     page rechargée après l'enregistrement ré-appliquerait le gabarit. -->
<form
	method="POST"
	action="/profil?/enregistrer"
	class="formulaire large carte"
	onsubmit={(e) => {
		// Le submit a déjà lieu quand ce handler tourne : désactiver les boutons ici
		// n'annule pas l'envoi. Posé sur le formulaire plutôt que sur le clic du bouton,
		// qui désactiverait le bouton avant la soumission et l'annulerait.
		const action = (e.submitter as HTMLButtonElement | null)?.formAction ?? '';
		if (action.includes('/apercu')) {
			apercuEnCours = true;
		} else if (action.includes('/redigest')) {
			redigestEnCours = true;
		}
	}}
>
	{#if data.gabaritApplique}
		<!-- Le gabarit d'où part le formulaire est porté par la saisie : l'enregistrement
		     le garde dans le profil, pour que l'administration le nomme. -->
		<input type="hidden" name="gabarit_metier" value={data.gabaritApplique.metier} />
		<input type="hidden" name="gabarit_libelle" value={data.gabaritApplique.libelle} />
	{/if}
	<label>
		Prénom <span class="aide">(facultatif, la salutation de l'audio)</span>
		<input
			name="prenom"
			autocomplete="given-name"
			value={source?.prenom ?? ''}
			aria-invalid={erreurDe('prenom') ? 'true' : undefined}
		/>
		{#if erreurDe('prenom')}<span class="erreur-champ">{erreurDe('prenom')}</span>{/if}
	</label>

	<div class="champ">
		<label for="profil">Profil de veille</label>
		<span class="aide">
			Écrivez-le comme à un collègue qui ferait votre veille à votre place. Les trois étapes du
			résumé le lisent, la notation, le résumé de chaque article, l'audio. Trois paragraphes
			suffisent :
		</span>
		<ul class="aide rubriques">
			<li><strong>Mon métier</strong>, ce que vous faites, et dans quel contexte.</li>
			<li><strong>Ce que je veux suivre</strong>, les sujets qui vous font agir ou décider.</li>
			<li><strong>Ce qui ne m'intéresse pas</strong>, ce qui encombre sans rien vous apprendre.</li>
		</ul>
		{#if exemple}
			<details class="exemple">
				<summary class="aide">Exemple : le gabarit « {exemple.libelle} »</summary>
				<p class="aide">{exemple.profil}</p>
			</details>
		{/if}
		<p class="aide">
			À ne pas confondre avec les rubriques du résumé plus bas : ce texte guide la notation et la
			rédaction des résumés, les rubriques ne servent qu'à ranger les articles retenus dans l'ordre
			de lecture.
		</p>
		<h3 class="sous-titre">mon profil</h3>
		<textarea
			id="profil"
			name="profil"
			rows="14"
			required
			aria-invalid={erreurDe('profil') ? 'true' : undefined}
			aria-describedby={erreurDe('profil') ? 'erreur-profil' : undefined}
		>{source?.profil ?? ''}</textarea>
		{#if erreurDe('profil')}<span class="erreur-champ" id="erreur-profil">{erreurDe('profil')}</span>{/if}
	</div>

	<fieldset
		class="bloc"
		role="radiogroup"
		aria-invalid={erreurDe('securite') ? 'true' : undefined}
		aria-describedby={erreurDe('securite') ? 'erreur-securite' : undefined}
	>
		<legend><strong>Régime de sécurité</strong></legend>
		<p class="aide">Ce que vous avez besoin d'entendre d'une faille de sécurité.</p>
		{#each REGIMES as regime (regime.valeur)}
			<label class="case">
				<input
					type="radio"
					name="securite"
					value={regime.valeur}
					checked={(source?.securite ?? 'exploitant') === regime.valeur}
					onchange={(e) => (securiteSaisie = (e.currentTarget as HTMLInputElement).value as Securite)}
				/>
				<span>{regime.libelle} <span class="aide">- {regime.explication}</span></span>
			</label>
		{/each}
		{#if erreurDe('securite')}<span class="erreur-champ" id="erreur-securite">{erreurDe('securite')}</span>{/if}
	</fieldset>

	{#if avertirAucun}
		<p class="message avertissement" role="status">
			Régime « Aucun » avec seulement les catégories 1 et 2 cochées : ce sont des alertes de
			sécurité, elles sont exclues de votre résumé en ce régime et votre digest serait vide.
			Cochez au moins une autre catégorie pour recevoir un digest.
		</p>
	{/if}

	{#if data.categories?.ouvert || categoriesProposees.length}
		<details class="bloc categories" open={erreurDe('categories') !== null}>
			<summary><strong>Catégories suivies</strong></summary>
			{#if data.categories?.ouvert}
				<p class="aide">Aucun catalogue n'est déclaré sur ce service : toutes les catégories sont suivies.</p>
			{:else}
				<p class="aide">
					Ce qui n'est pas coché n'est ni noté ni résumé pour vous. Tout coché : vous suivrez aussi les
					catégories ajoutées plus tard. Les catégories choisissent les sujets suivis ; une fois les
					articles retenus, les rubriques du résumé décident de l'ordre dans lequel vous les lirez.
				</p>
				<input type="hidden" name="categories_editees" value="1" />
				{#each categoriesProposees as categorie (categorie.libelle)}
					<input type="hidden" name="categories_proposees" value={categorie.libelle} />
					<label class="case">
						<input
							type="checkbox"
							name="categories"
							value={categorie.libelle}
							checked={suivie(categorie.libelle)}
							onchange={relireCategories}
							aria-invalid={erreurDe('categories') ? 'true' : undefined}
							aria-describedby={erreurDe('categories') ? 'erreur-categories' : undefined}
						/>
						<span>
							{categorie.libelle}{#if categorie.privee}<span class="aide privee">(privée, montrée à vous seul)</span>{/if}
							<span class="aide description">{categorie.description}</span>
						</span>
					</label>
				{/each}
				{#if erreurDe('categories')}
					<span class="erreur-champ" id="erreur-categories">{erreurDe('categories')}</span>
				{/if}
			{/if}
		</details>
	{/if}

	<details class="bloc" open={erreurDe('axes') !== null}>
		<summary><strong>Rubriques du résumé</strong> <span class="aide">(facultatif)</span></summary>
		<p class="aide">
			Chaque article retenu est rangé dans l'une de ces rubriques, et c'est ce rangement qui structure
			votre digest : le résumé et l'audio racontent les articles regroupés par rubrique, le meilleur
			score en tête de chaque groupe. La dernière rubrique attrape ce qui ne va nulle part ailleurs.
		</p>
		<p class="aide">
			Ce n'est ni le profil de veille ni les catégories suivies : le profil de veille est le texte libre
			qui dit à la notation et au résumé ce qui compte pour vous ; les catégories choisissent les sujets
			qui entrent dans votre digest ; les rubriques ne choisissent aucun article, elles disent dans quel
			chapitre du résumé chacun atterrit.
		</p>
		<p class="aide">
			De {NOMBRE_MIN_AXES} à {NOMBRE_MAX_AXES} rubriques : un nom court, et ce qu'elle couvre. Toutes
			vides : les rubriques par défaut ({AXES_PAR_DEFAUT.join(', ')}).
		</p>
		<input type="hidden" name="axes_edites" value="1" />
		{#each lignesAxes as ligne, rang (rang)}
			<div class="axe-ligne">
				<input type="hidden" name="axe_slug" value={ligne.slug} />
				<input
					name="axe_libelle"
					placeholder="Nom, ex. Qualité"
					aria-label="Nom de la rubrique {rang + 1}"
					value={ligne.libelle}
					aria-invalid={erreurDe('axes') ? 'true' : undefined}
					aria-describedby={erreurDe('axes') ? 'erreur-axes' : undefined}
				/>
				<input
					name="axe_description"
					placeholder="Ce qu'elle couvre, ex. tests, revue de code, outillage"
					aria-label="Ce que couvre la rubrique {rang + 1}"
					value={ligne.description}
					aria-invalid={erreurDe('axes') ? 'true' : undefined}
					aria-describedby={erreurDe('axes') ? 'erreur-axes' : undefined}
				/>
			</div>
		{/each}
		{#if erreurDe('axes')}<span class="erreur-champ" id="erreur-axes">{erreurDe('axes')}</span>{/if}
	</details>

	<details class="bloc stack" open={erreurDe('stack') !== null}>
		<summary>
			<strong>Stack surveillée</strong>
			<span class="aide">(facultatif), si vous exploitez des serveurs ou des logiciels</span>
		</summary>
		<p class="aide">
			Les logiciels que vous faites tourner : les avis de sécurité officiels qui les citent vous sont
			signalés. Les alias sont les autres noms du même logiciel, séparés par des virgules. Vide, rien
			n'est signalé.
		</p>
		{#each lignes as ligne (ligne)}
			<div class="stack-ligne">
				<input
					name="stack_nom"
					placeholder="Logiciel, ex. PostgreSQL"
					aria-label="Logiciel"
					value={ligne.nom}
					aria-invalid={erreurDe('stack') ? 'true' : undefined}
				/>
				<input name="stack_alias" placeholder="Alias, ex. Postgres" aria-label="Alias" value={ligne.alias} />
				<button type="button" class="secondaire" onclick={() => retirer(ligne)} aria-label="Retirer ce logiciel">
					Retirer
				</button>
			</div>
		{/each}
		<button type="button" class="secondaire" onclick={ajouter}>Ajouter un logiciel</button>
		{#if erreurDe('stack')}<span class="erreur-champ">{erreurDe('stack')}</span>{/if}
	</details>

	<!-- La voix se choisit en dernier : une fois le profil écrit, reste le réglage qui
	     fera lire le résumé. -->
	{#if data.voix.length}
		<div class="champ">
			<label for="voix">Voix de lecture</label>
			<span class="aide">
				Celle qui lira votre résumé audio. « Par défaut » suit le réglage du service
				{voixDefaut ? ` (${voixDefaut.label})` : ''}.
			</span>
			<div class="ligne-voix">
				<select
					id="voix"
					name="voix"
					onchange={voixChangee}
					aria-invalid={erreurDe('voix') ? 'true' : undefined}
					aria-describedby={erreurDe('voix') ? 'erreur-voix' : undefined}
				>
					<option value="" selected={(source?.voix ?? '') === ''}>
						Par défaut{voixDefaut ? ` — ${voixDefaut.label}` : ''}
					</option>
					{#each data.voix.filter((voix) => !voix.defaut) as voix (voix.nom)}
						<option value={voix.nom} selected={(source?.voix ?? '') === voix.nom}>{voix.label}</option>
					{/each}
				</select>
				{#if urlExtrait}
					<button type="button" class="secondaire extrait" onclick={basculerExtrait} aria-pressed={lectureEnCours}>
						{lectureEnCours ? 'Pause' : 'Écouter un extrait'}
					</button>
				{/if}
			</div>
			<!-- Sans JavaScript le bouton ne joue rien : l'extrait est un complément à
			     l'écoute, jamais une étape du formulaire. -->
			<audio
				bind:this={lecteur}
				src={urlExtrait}
				preload="none"
				onplay={() => (lectureEnCours = true)}
				onpause={() => (lectureEnCours = false)}
				onended={() => (lectureEnCours = false)}
				onerror={() => {
					extraitAbsent = true;
					lectureEnCours = false;
				}}
			></audio>
			{#if extraitAbsent}
				<span class="aide">
					Extrait indisponible pour cette voix : le fichier n'a pas encore été déposé sur le service.
				</span>
			{/if}
			{#if erreurDe('voix')}<span class="erreur-champ" id="erreur-voix">{erreurDe('voix')}</span>{/if}
		</div>
	{/if}

	<!-- Les adresses de réception ne se règlent plus ici : par défaut, c'est l'adresse de
	     connexion qui reçoit le résumé. Le champ caché les resoumet telles quelles, pour que
	     enregistrer le profil ne les efface pas. -->
	<input type="hidden" name="email" value={adresses.join('\n')} />

	<!-- « Aperçu » poste la même saisie vers l'action nommée, sans enregistrer : le profil
	     en base ne change pas, et le résultat s'affiche au-dessus de ce formulaire. -->
	<div class="actions">
		<button type="submit" disabled={apercuEnCours}>Enregistrer</button>
		<span class="espace-actions"></span>
		<button
			type="submit"
			formaction="/profil?/apercu"
			class="secondaire"
			disabled={apercuEnCours}
		>
			{#if apercuEnCours}<span class="spinner" aria-hidden="true"></span>{/if}
			Aperçu
		</button>
		<span class="aide-apercu">
			L'aperçu simule la veille avec votre saisie en cours, sans rien enregistrer :<br />
			voici les articles qui seraient retenus pour votre résumé, selon votre profil.<br />
			5 aperçus maximum par jour.
		</span>
		{#if data.aAucunResume}
			<button
				type="submit"
				formaction="/profil?/redigest"
				class="secondaire resumer-jour"
				disabled={redigestEnCours}
				data-info="Lance le résumé de la veille d'hier avec votre profil enregistré — une seule fois, tant qu'aucun résumé n'a encore été envoyé."
			>
				{#if redigestEnCours}<span class="spinner" aria-hidden="true"></span>{/if}
				Résumer du jour
			</button>
		{/if}
	</div>
</form>

{#if data.gabarits.length}
	<form method="GET" action="/profil" class="carte repartir">
		<label for="gabarit"><strong>Repartir d'un gabarit</strong></label>
		<span class="aide">
			Attention, c'est une remise à zéro : le texte, le régime de sécurité, les rubriques
			{#if categoriesProposees.length}et les catégories{/if} de tout votre profil sont remplacés par
			ceux du gabarit choisi, comme si vous recommenciez votre inscription de zéro. Seuls votre
			prénom, votre stack et vos adresses de réception sont conservés. Tant que vous n'avez pas
			cliqué sur « Enregistrer », rien n'est écrasé : votre profil actuel reste en place.
		</span>
		<div class="ligne">
			<select id="gabarit" name="gabarit">
				{#each data.gabarits as gabarit (gabarit.metier)}
					<option value={gabarit.metier} selected={gabarit.metier === data.gabaritApplique?.metier}>
						{gabarit.libelle}
					</option>
				{/each}
			</select>
			<button type="submit" class="secondaire">Pré-remplir</button>
		</div>
	</form>
{/if}

<style>
	.champ {
		display: grid;
		gap: 0.3rem;
	}

	/* La liste des voix et le bouton de son extrait sur une seule ligne. */
	.ligne-voix {
		display: flex;
		align-items: center;
		gap: 0.5rem;
		flex-wrap: wrap;
	}

	.ligne-voix select {
		flex: 1 1 auto;
		min-width: 0;
	}

	/* Plus petit que « Aperçu » : l'extrait est un complément, pas une action du
	   formulaire. */
	button.extrait {
		padding: 0.4rem 0.7rem;
		font-size: 0.8rem;
		white-space: nowrap;
	}

	audio {
		display: none;
	}

	/* Items de grilles : sans `min-width: 0`, un contenu large (textarea, boutons)
	   élargit la piste au-delà de la carte et tout déborde. */
	.champ > *,
	.bloc > *,
	.apercu > * {
		min-width: 0;
	}

	.apercu {
		display: grid;
		gap: 0.5rem;
		margin-bottom: 1rem;
	}

	.apercu ul {
		margin: 0;
		padding-left: 1.25rem;
	}

	.apercu .angle {
		margin: 0;
	}


	.bloc {
		display: grid;
		gap: 0.5rem;
		border: 1px solid var(--bord);
		border-radius: var(--rayon);
		padding: 0.75rem 1rem 1rem;
		margin: 0;
	}

	.bloc p {
		margin: 0;
	}

	.rubriques {
		margin: 0;
		padding-left: 1.25rem;
	}

	.exemple p {
		white-space: pre-line;
		margin: 0.5rem 0 0;
	}

	summary {
		cursor: pointer;
	}

	.case {
		display: flex;
		gap: 0.6rem;
		align-items: flex-start;
		font-weight: 400;
	}

	.case input {
		width: auto;
		margin-top: 0.3rem;
	}

	.description {
		display: block;
	}

	.privee {
		margin-left: 0.35em;
	}

	.axe-ligne {
		display: grid;
		grid-template-columns: minmax(0, 1fr) minmax(0, 2fr);
		gap: 0.5rem;
	}

	/* Une seule ligne en desktop : les boutons ne passent jamais à la ligne
	   (flex-wrap: nowrap + flex-shrink: 0), le texte d'aide absorbe la place
	   restante et se replie sur plusieurs lignes sans pousser les boutons. */
	.actions {
		display: flex;
		flex-wrap: nowrap;
		align-items: center;
		column-gap: 0.5rem;
		row-gap: 0.75rem;
	}

	.actions button {
		flex-shrink: 0;
		white-space: nowrap;
	}

	.actions .espace-actions {
		width: 1rem;
		flex-shrink: 0;
	}

	.actions .aide-apercu {
		flex: 1 1 0;
		min-width: 0;
		margin-left: 0.5rem;
	}

	.aide-apercu {
		font-size: 0.75rem;
		line-height: 1.2;
		color: var(--texte-secondaire, #666);
	}

	.spinner {
		display: inline-block;
		width: 0.9rem;
		height: 0.9rem;
		margin-right: 0.4rem;
		vertical-align: -0.1rem;
		border: 2px solid currentColor;
		border-top-color: transparent;
		border-radius: 50%;
		animation: spin 0.7s linear infinite;
	}

	@keyframes spin {
		to {
			transform: rotate(360deg);
		}
	}

	button:disabled {
		opacity: 0.6;
		cursor: wait;
	}

	/* Cadre orange et espace marqué : repartir d'un gabarit remet tout le profil à zéro.
	   Ombre orange deux teintes plus foncé que la bordure. */
	.repartir {
		display: grid;
		gap: 0.3rem;
		margin-top: 2.5rem;
		border: 3px solid var(--danger, #ea580c);
		box-shadow: 7px 7px 0 #9a3412;
	}

	.repartir label {
		color: var(--danger, #ea580c);
	}

	/* Le bouton « Pré-remplir » reprend l'orange de la bordure, ombre de survol assortie. */
	.repartir button {
		background: var(--danger, #ea580c);
		color: #fff;
	}

	.repartir button:hover {
		box-shadow: 5px 5px 0 #943412;
	}

	.sous-titre {
		margin: 0.4rem 0 0;
		font-size: 0.9rem;
	}

	.actions .resumer-jour {
		position: relative;
		margin-left: auto;
	}

	/* Infobulle de « Résumer du jour », au survol comme au focus clavier :
	   le texte explicatif vit dans data-info, passé en content. */
	.actions .resumer-jour::after {
		content: attr(data-info);
		position: absolute;
		bottom: calc(100% + 0.5rem);
		right: 0;
		width: max-content;
		max-width: 17rem;
		/* Le bouton parent a white-space: nowrap (boutons sur une seule ligne) :
		   sans ceci, le texte de l'infobulle hérite du nowrap et déborde de la box. */
		white-space: normal;
		padding: 0.45rem 0.65rem;
		background: var(--surface);
		color: var(--texte);
		border: 2px solid var(--bord);
		box-shadow: 3px 3px 0 var(--bord);
		font-size: 0.75rem;
		font-weight: 400;
		line-height: 1.3;
		text-align: left;
		opacity: 0;
		visibility: hidden;
		pointer-events: none;
		transition: opacity 0.15s;
		z-index: 5;
	}

	.actions .resumer-jour:hover::after,
	.actions .resumer-jour:focus-visible::after {
		opacity: 1;
		visibility: visible;
	}

	.repartir .ligne {
		display: flex;
		flex-wrap: wrap;
		gap: 0.5rem;
	}

	.message.annonce {
		background: var(--surface);
		border: 1px solid var(--bord);
	}

	.message.avertissement {
		background: var(--surface-jaune);
		border: 1px solid var(--bord);
		color: var(--texte);
	}

	@media (max-width: 32rem) {
		.axe-ligne {
			grid-template-columns: minmax(0, 1fr);
		}

		/* En mobile, les boutons d'action s'empilent les uns sous les autres,
		   pleine largeur ; l'espace fixe et la marge auto n'ont plus de sens. */
		.actions {
			flex-direction: column;
			align-items: stretch;
		}

		.actions .espace-actions {
			display: none;
		}

		.actions .aide-apercu {
			margin-left: 0;
		}

		.actions .resumer-jour {
			margin-left: 0;
		}
	}
</style>
