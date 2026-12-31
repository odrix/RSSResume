/**
 * Les extraits de démonstration des voix : un MP3 par voix du registre, déposés dans le
 * volume du site et servis tels quels par la route /extraits/{nom}.mp3.
 *
 * Ce ne sont pas des résumés : le même texte court est lu par toutes les voix, il n'y a
 * rien de personnel à protéger. La classe reçoit son dossier au constructeur et ne lit
 * jamais l'environnement, comme les autres collaborateurs du site.
 */

import { readFile } from 'node:fs/promises';
import path from 'node:path';

/** Un nom de voix du registre, jamais un chemin : minuscules, chiffres et tirets seuls,
 * ni « / », ni « .. », ni extension — le suffixe .mp3 est ajouté ici. */
const MOTIF_NOM = /^[a-z0-9][a-z0-9-]{0,31}$/;

/** Le nom est invalide ou le fichier absent : la route rend 404 dans les deux cas, sans
 * dire lequel, comme pour les audios des résumés. */
export class ExtraitIntrouvable extends Error {}

export class Extraits {
	constructor(private readonly dossier: string) {}

	/** Les octets du MP3 de la voix nommée. Le tableau est copié dans un ArrayBuffer
	 * qui lui appartient : c'est ce que `Response` accepte comme corps. */
	async lire(nom: string): Promise<Uint8Array<ArrayBuffer>> {
		if (!MOTIF_NOM.test(nom)) throw new ExtraitIntrouvable(nom);
		try {
			return new Uint8Array(await readFile(path.join(this.dossier, `${nom}.mp3`)));
		} catch {
			throw new ExtraitIntrouvable(nom);
		}
	}
}
