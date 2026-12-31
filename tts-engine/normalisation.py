"""Normalisation du texte pour pocket-tts — règles déterministes, sans LLM.

Pourquoi : test_audio/SYNTHESE.md a mesuré un WER de 16,9-17,3 % en texte brut
contre 2,0-2,4 % en texte normalisé sur la voix v928 (×8). Les chiffres lus
n'importe comment sont la cause principale ; dans les essais, le texte
normalisé avait été écrit à la main (texte_normalise.txt). Ce module
automatise cette écriture manuelle.

Passes, dans l'ordre :
1. lexique « mots » : remplacement de termes entiers (sigles, anglicismes…) ;
2. identifiants CVE : « CVE-2026-82329 » → « cé vé euh deux mille vingt-six,
   quatre-vingt-deux mille trois cent vingt-neuf » (sans cette règle, les
   chiffres protégés par le regard derrière seraient lus n'importe comment —
   mesuré WER 0,6-0,8 sur le corpus output-dl ; virgule entre l'année et le
   numéro : sans elle les deux groupes de chiffres fusionnent à la lecture) ;
   empreintes SHA : « SHA-256 » → « cha, deux cent cinquante-six » (virgule
   obligatoire, sinon « cha deux » fusionne en « chaque ») ;
   courbes crypto : « P-256 » → « pé deux cent cinquante-six » ;
3. dates numériques JJ/MM/AAAA (separateurs /, - ou .) → « douze mai deux
   mille vingt-sept » ; une date invalide (mois 13…) est protégée telle quelle ;
4. numéros de version à points : « 2.13.4 » → « deux point treize point
   quatre », « v18.95.0 » → « vé dix-huit point quatre-vingt-quinze point
   zéro » (chaque composante lue comme un nombre) ;
5. nombres isolés → toutes lettres via num2words : séparateurs de milliers
   (espace, insécable, fine insécable), décimales à virgule lues chiffre par
   chiffre (« 3,55 » → « trois virgule cinq cinq »), ordinaux (1er, 1re, 2e,
   3ème), signe moins, et unité éventuelle (« 50 % » → « cinquante pour
   cent », « 1 € » → « un euro »).

Protections (passages laissés tels quels, via des placeholders) :
- un chiffre accolé à une lettre ou à un tiret n'est PAS transformé par la
  passe nombres (CVE-2026-111497 hors règle CVE, covid-19, B52, plages
  « 10-15 »…) ;
- les dates invalides.
Pour les cas à verbaliser malgré tout, ajouter une entrée au lexique « mots »
(ex. "covid-19": "covid dix-neuf"). Convention : le point sépare des
composantes de version (« point »), la virgule marque une décimale
(« virgule »).

Lexique extensible SANS rebuild de l'image — trois sources fusionnées, de la
moins prioritaire à la plus prioritaire :
- lexique.json embarqué dans l'image (TTS_LEXICON_PATH, défaut : à côté de
  ce fichier) ;
- TTS_LEXICON_URL : URL http(s) d'un JSON, téléchargé au démarrage du
  container (éditable sans redéployer : pris en compte au prochain cold start) ;
- TTS_LEXICON_JSON : JSON en ligne dans une variable d'environnement
  (modifiable par `scw container container update environment-variables=...`).

Format du JSON (les deux sections sont optionnelles) :
    {
      "mots":   { "ML-KEM": "ème-el-ka-eu-ème", "NIST": "niste" },
      "unites": { "%": "pour cent", "€": "euros" }
    }
« mots » remplace des termes entiers (bornes de mot, sensible à la casse) ;
« unites » ne s'applique qu'immédiatement après un nombre.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import urllib.request

from num2words import num2words

_HERE = pathlib.Path(__file__).parent

MOIS = [
    "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
    "août", "septembre", "octobre", "novembre", "décembre",
]

# Séparateurs de milliers rencontrés dans les flux RSS français :
# espace, espace insécable (U+00A0), fine insécable (U+202F).
_SEP_MILLIERS = " \u00a0\u202f"
_RE_SEP_MILLIERS = re.compile("[" + re.escape(_SEP_MILLIERS) + "]")

# Unités dont le singulier est féminin : « 1 h » → « une heure » (num2words ne
# connaît pas le genre). Hors de cette liste, « un » est conservé.
_UNITES_FEMININES = {"heure", "minute", "seconde"}


def charger_lexique(
    chemin: str | pathlib.Path | None = None,
    url: str | None = None,
    json_en_ligne: str | None = None,
) -> dict:
    """Fusionne les sources de lexique, de la moins à la plus prioritaire.

    Un fichier absent est ignoré ; une URL en échec est ignorée avec un
    avertissement (le lexique embarqué suffit) ; un JSON en ligne invalide
    lève une exception (erreur de configuration à corriger).
    """
    lexique: dict = {"mots": {}, "unites": {}}

    def fusion(source: dict) -> None:
        for section in ("mots", "unites"):
            entrees = source.get(section)
            if isinstance(entrees, dict):
                lexique[section].update({str(k): str(v) for k, v in entrees.items()})

    chemin = pathlib.Path(chemin) if chemin else _HERE / "lexique.json"
    if chemin.exists():
        fusion(json.loads(chemin.read_text(encoding="utf-8")))

    if url:
        try:
            with urllib.request.urlopen(url, timeout=10) as reponse:
                fusion(json.loads(reponse.read().decode("utf-8")))
        except Exception as exc:
            print(f"[tts-engine] Lexique distant ignoré ({url}) : {exc}", flush=True)

    if json_en_ligne:
        fusion(json.loads(json_en_ligne))

    return lexique


class Normaliseur:
    """Normalise le texte avant synthèse : lexique, dates, nombres, unités."""

    def __init__(self, lexique: dict | None = None):
        lex = lexique or {}
        self.mots: dict[str, str] = dict(lex.get("mots", {}))
        self.unites: dict[str, str] = dict(lex.get("unites", {}))
        self._compiler()

    def _compiler(self) -> None:
        # Termes du lexique : plus longs d'abord, bornes de mot des deux côtés
        # (un terme accolé à une lettre ou un tiret n'est pas remplacé).
        self._regles_mots = [
            (re.compile(r"(?<![\w-])" + re.escape(terme) + r"(?![\w-])"), remplacement)
            for terme, remplacement in sorted(self.mots.items(), key=lambda kv: -len(kv[0]))
        ]

        # Identifiants CVE : « CVE-2026-82329 ». La passe nombres protège les
        # chiffres après un tiret (regard derrière) : sans cette règle dédiée,
        # l'identifiant part en synthesis avec des chiffres bruts, lus n'importe
        # comment (mesuré sur le corpus output-dl : WER 0,6-0,8).
        self._regle_cve = re.compile(r"(?<![\w-])CVE-(\d{4})-(\d+)(?![\w-])")

        # Empreintes SHA : « SHA-256 » → « cha, deux cent cinquante-six ».
        # La virgule est nécessaire : sans elle « cha deux » fusionne en
        # « chaque » à la synthèse (mesuré). Validé par Whisper sur
        # SHA-1, SHA-256 et SHA-512 (corpus output).
        self._regle_sha = re.compile(r"(?<![\w-])SHA-(\d+)(?![\w-])")

        # Courbes cryptographiques : « P-256 » → « pé deux cent cinquante-six »
        # (validé par Whisper : retranscrit « P256 »).
        self._regle_courbe = re.compile(r"(?<![\w-])P-(\d+)(?![\w-])")

        # Dates numériques complètes : JJ/MM/AAAA, JJ-MM-AAAA ou JJ.MM.AAAA
        # (même séparateur répété, année à 4 chiffres).
        self._regle_date = re.compile(
            r"(?<![\w-])(\d{1,2})([./-])(\d{1,2})\2(\d{4})(?![\w-])"
        )

        # Numéros de version à points (« 2.13.4 », « 3.5 », « v18.95.0 ») :
        # chaque composante est lue comme un nombre, séparée par « point » ;
        # un préfixe v/V est lu « vé ». Validé par mesure (Whisper retranscrit
        # « 2.13.4 », « 26.2.2 », « 128.0.3 », « V18.95.0 » à l'identique).
        # Les dates à points valides sont consommées avant par la règle date.
        self._regle_version = re.compile(
            r"(?<![\w-])([vV]?)(\d+(?:\.\d+)+)(?![\w-])"
        )

        # Nombres isolés. Le regard derrière (?<![\w-]) protège les identifiants
        # (CVE-2026-111497) ; le signe moins n'est consommé que s'il n'est lui-même
        # précédé ni d'une lettre ni d'un tiret (« -5 °C » oui, « CVE-2026 » non).
        sep = "[" + re.escape(_SEP_MILLIERS) + "]"
        entier = rf"(?:\d{{1,3}}(?:{sep}\d{{3}})+|\d+)"
        unites = "|".join(
            re.escape(u) for u in sorted(self.unites, key=len, reverse=True)
        )
        partie_unite = rf"(?:\s*(?P<unite>{unites}))?" if unites else ""
        self._regle_nombre = re.compile(
            rf"(?<![\w-])(?P<moins>-?)(?P<entier>{entier})"
            rf"(?P<decimal>[.,]\d+)?"
            rf"(?P<ordinal>ième|ieme|ème|eme|er|re|e)?"
            rf"{partie_unite}(?![\w-])"
        )

    def normaliser(self, texte: str) -> str:
        # Passages protégés (dates invalides, versions) : remplacés par un
        # caractère en zone d'usage privé (U+E000+), restaurés en fin de passe.
        # Ces caractères ne sont ni des chiffres ni des lettres : les regex des
        # passes suivantes ne les touchent pas.
        proteges: list[str] = []

        def proteger(original: str) -> str:
            proteges.append(original)
            return chr(0xE000 + len(proteges) - 1)

        def remplacer_date(m: re.Match) -> str:
            jour, mois, an = int(m.group(1)), int(m.group(3)), int(m.group(4))
            if not (1 <= jour <= 31 and 1 <= mois <= 12):
                return proteger(m.group(0))  # date invalide : telle quelle
            jour_mot = "premier" if jour == 1 else num2words(jour, lang="fr")
            return f"{jour_mot} {MOIS[mois - 1]} {num2words(an, lang='fr')}"

        t = texte
        # 1. Lexique « mots » (termes entiers, sensible à la casse).
        for regle, remplacement in self._regles_mots:
            t = regle.sub(remplacement, t)
        # 2. Identifiants CVE → « cé vé e <année> <numéro> » en toutes lettres.
        t = self._regle_cve.sub(self._remplacer_cve, t)
        # 3. Empreintes SHA → « cha, <nombre> » ; courbes P-N → « pé <nombre> ».
        t = self._regle_sha.sub(self._remplacer_sha, t)
        t = self._regle_courbe.sub(self._remplacer_courbe, t)
        # 4. Dates numériques valides ; les invalides sont protégées.
        t = self._regle_date.sub(remplacer_date, t)
        # 5. Numéros de version → composantes lues avec « point ».
        t = self._regle_version.sub(self._remplacer_version, t)
        # 6. Nombres isolés → toutes lettres.
        t = self._regle_nombre.sub(self._remplacer_nombre, t)
        # 7. Restauration des passages protégés.
        return re.sub(
            r"[\uE000-\uF8FF]",
            lambda m: proteges[ord(m.group(0)) - 0xE000],
            t,
        )

    @staticmethod
    def _remplacer_cve(m: re.Match) -> str:
        annee, numero = int(m.group(1)), int(m.group(2))
        # « cé vé euh » comme l'entrée « CVE » du lexique : « cé vé e » seul
        # fusionne avec le mot suivant à la lecture (mesuré : retranscrit
        # « CV est » sur v928, contre « CVE » net avec « euh » sur v10177).
        # Virgule entre l'année et le numéro : sans elle, les deux groupes de
        # chiffres fusionnent (« CVE-2026-1258 » entendu « CVE 20261258 » à
        # l'écoute ; déjà visible sur v928 : « CVE-2026-83548 » retranscrit
        # « 202683 548 » par Whisper). Même recette que la règle SHA
        # (« cha, … ») dont la virgule a été mesurée nécessaire.
        return (
            f"cé vé euh {num2words(annee, lang='fr')}, "
            f"{num2words(numero, lang='fr')}"
        )

    @staticmethod
    def _remplacer_sha(m: re.Match) -> str:
        return f"cha, {num2words(int(m.group(1)), lang='fr')}"

    @staticmethod
    def _remplacer_courbe(m: re.Match) -> str:
        return f"pé {num2words(int(m.group(1)), lang='fr')}"

    @staticmethod
    def _remplacer_version(m: re.Match) -> str:
        prefixe = "vé " if m.group(1) else ""
        composantes = m.group(2).split(".")
        return prefixe + " point ".join(
            num2words(int(c), lang="fr") for c in composantes
        )

    def _remplacer_nombre(self, m: re.Match) -> str:
        entier = int(_RE_SEP_MILLIERS.sub("", m.group("entier")))
        decimal = m.group("decimal")
        ordinal = m.group("ordinal")
        unite = m.group("unite")

        if ordinal:
            if entier == 1 and ordinal == "er":
                mot = "premier"
            elif entier == 1 and ordinal == "re":
                mot = "première"
            else:
                mot = num2words(entier, lang="fr", to="ordinal")
        else:
            mot = num2words(entier, lang="fr")

        if decimal:
            # Chiffre par chiffre : « 3,55 » → « trois virgule cinq cinq »
            # (num2words lirait « trois virgule cinquante-cinq », ambigu à l'oreille).
            mot += " virgule " + " ".join(
                num2words(int(d), lang="fr") for d in decimal[1:]
            )

        if unite:
            prononciation = self.unites[unite]
            # Singulier après « un » : « 1 € » → « un euro », « 1 h » → « une heure ».
            if entier == 1 and not decimal and not ordinal:
                singulier = (
                    prononciation[:-1] if prononciation.endswith("s") else prononciation
                )
                if singulier in _UNITES_FEMININES:
                    mot = "une"
                prononciation = singulier
            mot += " " + prononciation

        if m.group("moins"):
            mot = "moins " + mot
        return mot


def normaliseur_depuis_env() -> Normaliseur:
    """Construit le normaliseur depuis les variables d'environnement TTS_LEXICON_*."""
    return Normaliseur(
        charger_lexique(
            chemin=os.getenv("TTS_LEXICON_PATH") or None,
            url=os.getenv("TTS_LEXICON_URL") or None,
            json_en_ligne=os.getenv("TTS_LEXICON_JSON") or None,
        )
    )
