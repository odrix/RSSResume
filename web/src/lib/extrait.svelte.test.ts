import { describe, expect, it } from 'vitest';
import { ExtraitVoix, type ElementAudio } from './extrait.svelte.js';

/* Fichier `.svelte.test.ts`, compilé pour le client (projet `runes` de `vite.config.ts`) :
 * les runes y sont actives, là où le rendu serveur des composants n'en lance aucun. */

/** Un `<audio>` réduit à ce que l'extrait en voit : Node n'a pas d'`Audio`. */
class FauxAudio implements ElementAudio {
	lectures = 0;
	pauses = 0;
	refuse = false;

	play(): Promise<void> {
		this.lectures += 1;
		return this.refuse ? Promise.reject(new Error('fichier absent')) : Promise.resolve();
	}

	pause(): void {
		this.pauses += 1;
	}
}

describe('ExtraitVoix', () => {
	it('bascule entre lecture et pause', async () => {
		const extrait = new ExtraitVoix();
		const audio = new FauxAudio();
		extrait.audio = audio;

		await extrait.basculer('/extraits/marie.mp3');
		expect(audio.lectures).toBe(1);
		extrait.lectureDemarree();
		expect(extrait.lectureEnCours).toBe(true);

		await extrait.basculer('/extraits/marie.mp3');
		expect(audio.pauses).toBe(1);
		expect(audio.lectures).toBe(1);
	});

	it('changer de voix interrompt la lecture et efface le message d’indisponibilité', () => {
		const extrait = new ExtraitVoix();
		const audio = new FauxAudio();
		extrait.audio = audio;
		extrait.lectureEnCours = true;
		extrait.absent = true;

		extrait.voixChangee('henri');

		expect(extrait.voixSaisie).toBe('henri');
		expect(extrait.lectureEnCours).toBe(false);
		expect(extrait.absent).toBe(false);
		expect(audio.pauses).toBe(1);
	});

	it('un play() refusé affiche le message et réarme le bouton, une nouvelle tentative l’efface', async () => {
		const extrait = new ExtraitVoix();
		const audio = new FauxAudio();
		audio.refuse = true;
		extrait.audio = audio;

		await extrait.basculer('/extraits/inconnu.mp3');
		expect(extrait.absent).toBe(true);
		expect(extrait.lectureEnCours).toBe(false);

		audio.refuse = false;
		await extrait.basculer('/extraits/marie.mp3');
		expect(extrait.absent).toBe(false);
		expect(audio.lectures).toBe(2);
	});

	it('les événements de l’audio pilotent l’état', () => {
		const extrait = new ExtraitVoix();
		extrait.lectureDemarree();
		expect(extrait.lectureEnCours).toBe(true);
		extrait.lectureArretee();
		expect(extrait.lectureEnCours).toBe(false);
		extrait.erreurLecture();
		expect(extrait.absent).toBe(true);
		expect(extrait.lectureEnCours).toBe(false);
	});

	it('sans audio posé ou sans URL, le bouton ne fait rien', async () => {
		const extrait = new ExtraitVoix();
		await extrait.basculer('/extraits/marie.mp3');
		extrait.audio = new FauxAudio();
		await extrait.basculer(null);
		expect(extrait.lectureEnCours).toBe(false);
		expect(extrait.absent).toBe(false);
	});
});
