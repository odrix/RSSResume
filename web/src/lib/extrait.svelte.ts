/**
 * L'état de l'extrait de démonstration d'une voix, joué depuis la page profil par le
 * bouton « Écouter un extrait ».
 *
 * Sorti de la page pour être testé : les transitions (changer de voix interrompt la
 * lecture et efface le message, un play() refusé affiche le message et réarme le bouton)
 * sont du pur état, et l'élément audio est réduit à l'interface `ElementAudio` qu'un faux
 * remplace dans les tests, qui tournent sous Node sans `Audio`. L'URL de l'extrait reste
 * dérivée dans la page, réactive à la voix du profil affiché.
 */

/** Ce que l'extrait utilise d'un `HTMLMediaElement` : assez étroit pour qu'un faux le
 * remplace dans les tests. */
export interface ElementAudio {
	play(): Promise<void>;
	pause(): void;
}

export class ExtraitVoix {
	/** La voix choisie dans la liste, relevée à la volée ; `null` tant qu'elle n'a pas
	 * changé : c'est alors la voix du profil affiché qui commande l'URL (dérivée dans la
	 * page). */
	voixSaisie = $state<string | null>(null);
	lectureEnCours = $state(false);
	/** Le fichier de la voix n'a pas pu être lu : le message s'affiche sous le bouton. */
	absent = $state(false);
	/** L'élément audio, posé par la page au montage (`bind:this`). */
	audio = $state<ElementAudio | null>(null);

	/** Changer de voix interrompt l'extrait et efface le message d'indisponibilité :
	 * bouton et message suivent la voix choisie, pas la précédente. */
	voixChangee(valeur: string): void {
		this.voixSaisie = valeur;
		this.lectureEnCours = false;
		this.absent = false;
		this.audio?.pause();
	}

	/** Le bouton : pause si ça joue, lecture sinon. Un play() refusé (fichier absent,
	 * codec) affiche le message et réarme le bouton ; une tentative suivante l'efface. */
	async basculer(url: string | null): Promise<void> {
		if (!this.audio || !url) return;
		if (this.lectureEnCours) {
			this.audio.pause();
			return;
		}
		this.absent = false;
		try {
			await this.audio.play();
		} catch {
			this.absent = true;
			this.lectureEnCours = false;
		}
	}

	/** Les événements de l'élément audio, relayés par la page. */
	lectureDemarree(): void {
		this.lectureEnCours = true;
	}

	lectureArretee(): void {
		this.lectureEnCours = false;
	}

	erreurLecture(): void {
		this.absent = true;
		this.lectureEnCours = false;
	}
}
