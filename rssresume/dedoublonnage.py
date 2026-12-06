"""Fusion des articles en sujets, avant toute sélection.

Un même fait arrive souvent par plusieurs flux, et donc souvent par plusieurs
catégories : l'audio du mode `global` les rapprochait déjà, mais l'email montrait
deux sections pour le même sujet, et le mode `category` le racontait deux fois.
Le nombre de sources qui couvrent un fait est aussi un signal d'importance que
rien n'exploitait : c'est le bonus de score, appliqué par sujet après le scoring.

La fusion passe ici, et avant la boucle des catégories : elle porte sur la journée
du profil, pas sur une catégorie, puisque c'est justement entre catégories que les
doublons vivent. Ce qui lui est donné est borné par l'appelant (`DigestService.run`,
par profil) : seules les catégories servies à ce profil — hors catégorie
déterministe CERT-FR gérée à part, hors flux exclus — y entrent, de sorte qu'un
article fusionné atterrit toujours dans une catégorie que le profil suit et ne peut
jamais manquer à son digest. La fonction elle-même ne sait rien des profils : elle
fusionne ce qu'on lui donne, sans rien modifier en entrée. Deux règles, de la plus
sûre à la plus prudente :

1. URL exacte : le même lien partagé par deux flux est le même article ;
2. similarité de titre : les dépêches du même fait n'ont pas toujours la même URL,
   mais leurs titres se ressemblent ; le seuil est conservateur (0,85 sur les titres
   normalisés) pour ne pas fusionner deux sujets distincts qui commencent pareil.

Un sujet est rattaché à la catégorie de son premier article : c'est elle qui le
raconte, les autres catégories ne le reprennent pas.
"""

from __future__ import annotations

import dataclasses
from typing import Iterable

from rssresume.models import Article
from rssresume.tools.text import words

#: Seuil de similarité entre deux titres normalisés, en coefficient de Dice sur les
#: mots : 2 × mots communs / mots totaux. Conservateur : en dessous, deux sujets
#: distincts qui partagent un préfixe risqueraient de n'en faire qu'un — « Titre
#: item-1 » et « Titre item-2 » ne sont pas le même sujet, 2 mots sur 3 ne suffisent pas.
SEUIL_TITRE = 0.85


@dataclasses.dataclass(frozen=True)
class Sujet:
    """Un fait, couvert par un ou plusieurs articles.

    `articles` est le groupe fusionné, `categorie` celle à laquelle le sujet est
    rattaché (celle du premier article), `url` et `titre` ceux de ce premier article,
    qui le représentent.
    """

    articles: tuple[Article, ...]
    categorie: str
    url: str
    titre: str

    @property
    def nb_sources(self) -> int:
        """Combien d'articles couvrent ce sujet : c'est le poids du bonus de score."""
        return len(self.articles)


def _mots_titre(titre: str) -> tuple[str, ...]:
    """Les mots du titre, casse et accents retirés, ponctuation jetée.

    Comparer les mots plutôt que la chaîne brute : « X : le point » et « X, le point »
    sont le même titre, et la ponctuation ne doit pas compter contre la similarité.
    """
    return words(titre)


def _semblables(titre_a: tuple[str, ...], titre_b: tuple[str, ...]) -> bool:
    """Vrai quand deux titres normalisés sont assez proches pour être un même sujet.

    Coefficient de Dice sur les mots : un titre qui ne diffère d'un autre que par un
    seul mot (« Titre item-1 » / « Titre item-2 ») n'atteint pas le seuil, quand deux
    dépêches du même fait partagent presque tous leurs mots.
    """
    if not titre_a or not titre_b:
        # Un titre vide ne se rattache à rien : sinon deux articles sans titre
        # fusionneraient quoi qu'ils racontent.
        return False
    communs = len(set(titre_a) & set(titre_b))
    return 2 * communs / (len(titre_a) + len(titre_b)) >= SEUIL_TITRE


def fusionner(articles: Iterable[Article]) -> list[Sujet]:
    """Les articles donnés regroupés en sujets, dans l'ordre de lecture.

    Pur calcul : les articles en entrée ne sont pas modifiés, et les sujets rendus
    ne partagent aucune structure mutable avec l'entrée ni entre deux appels, ce qui
    permet à chaque profil d'une tournée de fusionner pour son seul compte sur une
    lecture partagée.

    D'abord par URL exacte, puis par similarité de titre : un article rejoint le
    premier sujet dont l'URL est identique, sinon le premier dont le titre est
    assez proche. Le sujet garde la catégorie, l'URL et le titre de son premier
    article : c'est lui qui représentera le groupe.
    """
    sujets: list[_Groupe] = []
    par_url: dict[str, _Groupe] = {}

    for article in articles:
        url = (article.url or "").strip()
        if url and url in par_url:
            par_url[url].ajouter(article)
            continue
        groupe = _Groupe(article)
        sujets.append(groupe)
        if url:
            par_url[url] = groupe

    # Deuxième passe, sur les titres : un groupe déjà formé par URL a le titre de
    # son premier article, et un article de même titre mais d'URL différente le rejoint.
    fusionnes: list[_Groupe] = []
    for groupe in sujets:
        cible = next(
            (
                autre
                for autre in fusionnes
                if _semblables(autre.mots_titre, groupe.mots_titre)
            ),
            None,
        )
        if cible is not None:
            cible.absorber(groupe)
        else:
            fusionnes.append(groupe)

    return [groupe.en_sujet() for groupe in fusionnes]


class _Groupe:
    """Un sujet en cours de construction : mutable, contrairement à `Sujet`."""

    def __init__(self, premier: Article):
        self.articles: list[Article] = [premier]
        self.categorie = premier.category
        self.url = (premier.url or "").strip()
        self.titre = premier.title
        self.mots_titre = _mots_titre(premier.title)

    def ajouter(self, article: Article) -> None:
        self.articles.append(article)

    def absorber(self, autre: "_Groupe") -> None:
        self.articles.extend(autre.articles)

    def en_sujet(self) -> Sujet:
        return Sujet(
            articles=tuple(self.articles),
            categorie=self.categorie,
            url=self.url,
            titre=self.titre,
        )
