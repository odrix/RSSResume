"""Orchestration : sélection des catégories, écriture des fichiers, envoi de l'email.

Ce module décide ce que la journée contient ; il ne décide plus de quoi elle a l'air.
La mise en forme de l'email est passée dans `newsletter.py` le jour où l'email a eu un
titre, un sous-titre et un pied de page : elle sert deux chemins, la journée qu'on
vient de produire et celle qu'on renvoie de ses journaux, et elle en avait déjà deux
copies ici, qui commençaient à diverger.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import pathlib

from rssresume import dedoublonnage, runlog
from rssresume.certfr import CertfrService
from rssresume.config import AUDIO_MODE_GLOBAL, AppConfig
from rssresume.dedoublonnage import Sujet
from rssresume.ephemeride import EphemerideService
from rssresume.llm import providers
from rssresume.models import (
    WATCHLIST_MAX,
    WATCHLIST_MIN,
    Article,
    CategoryDigest,
    Ephemeride,
    Montage,
    Note,
    Selection,
    SelectionRule,
    groupees_par_thematique,
    note_de,
    score_avec_bonus,
)
from rssresume.montage import MontageService
from rssresume.newsletter import Abonnement, Lettre
from rssresume.profil import Securite
from rssresume.protocols import (
    AlerteEchecsProtocol,
    AudioGeneratorProtocol,
    CertfrServiceProtocol,
    EmailSenderProtocol,
    EphemerideServiceProtocol,
    FreshRSSClientProtocol,
    MontageServiceProtocol,
    ScorerProtocol,
    ScoringCacheProtocol,
    SummaryGeneratorProtocol,
)
from rssresume.tools import console, cve
from rssresume.tools.text import (
    all_excluded_message,
    all_merged_message,
    no_article_message,
    no_selection_message,
    slugify,
)

#: Le scoring ne juge que sur un extrait : c'est le résumé, pas le scoring, qui lit tout.
SCORING_EXCERPT_LENGTH = 400


class DigestService:
    def __init__(
        self,
        config: AppConfig,
        freshrss_client: FreshRSSClientProtocol,
        summary_generator: SummaryGeneratorProtocol,
        audio_generator: AudioGeneratorProtocol,
        email_sender: EmailSenderProtocol,
        scorer: ScorerProtocol | None = None,
        ephemeride_service: EphemerideServiceProtocol | None = None,
        certfr_service: CertfrServiceProtocol | None = None,
        montage_service: MontageServiceProtocol | None = None,
        cache_scoring: ScoringCacheProtocol | None = None,
        alerte: AlerteEchecsProtocol | None = None,
    ):
        self._config = config
        self._freshrss_client = freshrss_client
        self._summary_generator = summary_generator
        self._audio_generator = audio_generator
        self._email_sender = email_sender
        #: Sans service injecté, celui qui n'appelle personne : table embarquée et
        #: calendrier. L'email a toujours son introduction, même monté à la main.
        self._ephemeride_service = ephemeride_service or EphemerideService()
        #: Le tri déterministe des avis CERT-FR, avec une stack vide à défaut, c'est
        #: `cli.build_service` qui lui passe celle du document de profil. Construit
        #: toujours, sollicité seulement par les catégories que
        #: `RSSRESUME_CERTFR_CATEGORIES` route.
        self._certfr_service = certfr_service or CertfrService()
        #: Sans service injecté, celui qui n'appelle personne : les résumés bout à bout.
        #: Comme l'éphéméride, il rend toujours quelque chose, ce qui évite un cas
        #: « pas de montage » à traiter en mode `global`.
        self._montage_service = montage_service or MontageService()
        #: L'alerte à l'exploitant, construite par `cli.build_service` quand l'installation
        #: a une adresse d'exploitant (`RSSRESUME_ADMIN_EMAIL`) : un digest partiel (une
        #: catégorie interrompue) n'est pas envoyé, et l'exploitant en est prévenu.
        self._alerte = alerte
        #: `None` quand aucune clé d'API ne le permet : tous les articles entrent alors
        #: dans le digest, sans note et sans seuil.
        self._scorer = scorer
        #: Le cache des notes, clé (item_id, empreinte) : `None` en mode dossier de
        #: profils (sans `RSSRESUME_PROFILES_DB`), où chaque passage renote tout.
        self._cache_scoring = cache_scoring

    def run(
        self,
        day: dt.date,
        send_email: bool = True,
        write_tags: bool = True,
        mark_read: bool = True,
    ) -> list[CategoryDigest]:
        day_dir = self._day_dir(day)
        console.log(f"RSSResume : digest du {day.isoformat()} vers {day_dir}")

        # Le journal de la journée enveloppe ceux des catégories : l'appel de
        # l'éphéméride est le seul qui ne se rattache à aucune d'elles, et sans ce
        # scope il ne serait compté nulle part.
        with runlog.day_scope(day, day_dir) as journal:
            # Le jour de l'ENVOI, pas `day` : le passage de 7 h raconte la veille
            # (`RSSRESUME_SCHEDULE_DAYS_BACK`), et l'introduction doit s'ouvrir sur la
            # date à laquelle la lettre arrive, avec la fête de ce jour-là.
            ephemeride = self._ephemeride_service.of(self._aujourdhui())
            journal.set_ephemeride(ephemeride)

            categories = self._select_categories()
            console.log(f"{len(categories)} catégorie(s) à traiter : {', '.join(categories) or '(aucune)'}")

            if not write_tags:
                console.log("Cache de scoring et tag digested : ignorés (--no-tags)")

            # Toutes les catégories servies sont lues d'abord, puis fusionnées en
            # sujets : c'est entre catégories que les doublons vivent, et un sujet
            # n'est raconté qu'une fois, par la catégorie à laquelle il est rattaché.
            # La passe ne porte que sur les catégories suivies par ce profil — hors
            # catégorie déterministe et hors flux exclus, voir `_articles_a_fusionner`
            # — et elle est refaite ici, par profil : la lecture partagée de la tournée
            # ne partage pas les sujets. La lecture elle-même est isolée par catégorie :
            # celle qui échoue n'empêche pas les autres d'aboutir.
            articles_par_categorie, erreurs_lecture = self._lire_categories(categories, day)
            sujets = dedoublonnage.fusionner(
                self._articles_a_fusionner(categories, articles_par_categorie)
            )
            sujets_par_categorie: dict[str, list[Sujet]] = {category: [] for category in categories}
            # Rattaché à la catégorie sous laquelle son premier article a été lu, qui
            # est `sujet.categorie` en production ; l'article porte sa catégorie FreshRSS.
            categorie_de = {
                article.item_id: category
                for category, articles in articles_par_categorie.items()
                for article in articles
            }
            for sujet in sujets:
                premiere = categorie_de.get(sujet.articles[0].item_id, sujet.categorie)
                sujets_par_categorie.setdefault(premiere, []).append(sujet)

            # Les fusions inter-catégories sont tracées dans le journal de la journée :
            # chaque article retiré d'une catégorie parce que son sujet est raconté ailleurs
            # y figure, avec la catégorie de rattachement et l'URL canonique du sujet.
            fusions = []
            for sujet in sujets:
                premiere = categorie_de.get(sujet.articles[0].item_id, sujet.categorie)
                for article in sujet.articles:
                    if categorie_de.get(article.item_id) == premiere:
                        continue
                    fusions.append(
                        {
                            "item_id": article.item_id,
                            "titre": article.title,
                            "url": article.url,
                            "categorie": categorie_de.get(article.item_id, article.category),
                            "fusionne_dans_categorie": premiere,
                            "sujet": sujet.titre,
                            "sujet_url": sujet.url,
                        }
                    )
            journal.set_fusions(fusions)

            # Les notes sont écrites dans le cache catégorie par catégorie : un échec en
            # cours de route ne fait pas perdre les scores déjà calculés, qui seraient
            # repayés au passage suivant. Une catégorie qui lève produit un digest
            # « interrompu » (son journal est écrit par `category_scope`) et la boucle
            # continue : ses articles ne sont pas marqués lus, ils seront repris.
            # La catégorie est aussi relevée dans `interrompues` : un digest partiel ne
            # part pas par email, l'exploitant en est averti à la place.
            digests = []
            interrompues: list[str] = []
            for category in categories:
                try:
                    digests.append(
                        self._build_digest(
                            category,
                            day,
                            day_dir,
                            write_tags,
                            articles=articles_par_categorie.get(category, []),
                            sujets=sujets_par_categorie.get(category, []),
                            erreur_lecture=erreurs_lecture.get(category),
                        )
                    )
                except Exception as exc:  # noqa: BLE001, une catégorie perdue, pas la journée
                    console.error(f"[{category}] catégorie interrompue : {exc!r}")
                    interrompues.append(category)
                    digests.append(
                        CategoryDigest(
                            category=category,
                            articles=[],
                            summary_text=(
                                f"Catégorie « {category} » interrompue "
                                f"({exc.__class__.__name__}) : aucun article traité."
                            ),
                        )
                    )

            # Après toutes les catégories, et toujours dans le scope de la journée : le
            # montage comme sa synthèse ne se rattachent à aucune catégorie, et c'est
            # ici, et nulle part ailleurs, que leur coût est compté.
            montage = self._build_montage(day_dir, ephemeride, digests)
            journal.set_montage(montage)

        if not send_email:
            console.log("Email : ignoré (--no-email)")
        elif not self._email_sender.is_configured():
            console.log("Email : ignoré (configuration SMTP incomplète)")
        elif interrompues:
            # Un digest partiel ne part pas : la lettre montrerait les catégories saines
            # sans dire que les autres ont échoué, et le lecteur croirait sa veille complète.
            # Le log nomme les catégories en échec, et l'exploitant est averti à la place.
            noms = ", ".join(interrompues)
            console.error(
                f"Email : non envoyé, digest partiel — "
                f"{len(interrompues)} catégorie(s) interrompue(s) : {noms}"
            )
            self._alerter_digest_partiel(day, interrompues)
        else:
            self._send_email(day, digests, ephemeride, montage)

        if mark_read:
            # Après livraison seulement : un échec d'envoi ne doit pas perdre les articles.
            self._mark_read(digests)
        else:
            # Ou différé : la tournée de plusieurs profils marque elle-même, une fois
            # tout le monde servi.
            console.log("Marquage comme lu : pas par ce digest (--no-mark-read ou tournée)")

        # Le scope est refermé et `runlog.active()` vaut de nouveau `None` : c'est la
        # variable liée par le `with` qui porte encore la journée, catégories rattachées
        # comprises. Rien d'autre ne totalise ce que la matinée a coûté.
        console.log(journal.recapitulatif())
        console.log(self._report(digests, montage))
        return digests

    @property
    def _audio_global(self) -> bool:
        """Vrai quand la journée tient dans un seul fichier au lieu d'un par catégorie."""
        return self._config.audio_mode == AUDIO_MODE_GLOBAL

    def _build_montage(
        self,
        day_dir: pathlib.Path,
        ephemeride: Ephemeride | None,
        digests: list[CategoryDigest],
    ) -> Montage | None:
        """L'audio unique de la journée, `None` hors du mode `global`.

        Le texte est écrit avant de savoir s'il y aura un fichier : un montage vide veut
        dire que la journée n'avait rien à raconter, toutes les catégories muettes, et
        une salutation suivie d'un silence serait pire qu'une pièce jointe absente.
        L'email dit déjà, lui, qu'aucun article n'a été trouvé.
        """
        if not self._audio_global:
            return None

        montage = self._montage_service.ecrire(ephemeride, digests)
        if not montage.texte:
            console.log("Audio de la journée : rien à raconter, aucun fichier produit")
            return montage

        audio_path = self._audio_generator.synthesize(
            montage.texte, day_dir / f"journee{self._audio_generator.extension}"
        )
        console.log(
            f"audio de la journée écrit : {audio_path.name} "
            f"({audio_path.stat().st_size} octets)"
        )
        return dataclasses.replace(montage, audio_path=audio_path)

    @staticmethod
    def _report(digests: list[CategoryDigest], montage: Montage | None = None) -> str:
        audios = sum(1 for digest in digests if digest.audio_path)
        if montage is not None:
            # En mode global les catégories n'ont plus de fichier : c'est le montage qui
            # en porte un, et le compte doit rester celui de ce qui a été écrit.
            audios = 1 if montage.audio_path else 0
        articles = sum(len(digest.articles) for digest in digests)
        retenus = sum(len(digest.selected) for digest in digests)
        vides = sum(1 for digest in digests if not digest.articles)
        # Compté sur la sélection et non par soustraction des audios : une catégorie
        # déterministe n'a pas d'audio sans être pour autant restée les mains vides.
        sans_selection = sum(1 for digest in digests if digest.articles and not digest.selected)
        return (
            f"Terminé : {articles} article(s) lu(s), {retenus} retenu(s), "
            f"{audios} fichier(s) audio, {vides} catégorie(s) sans article"
            + (f", {sans_selection} sans article retenu" if sans_selection else "")
        )

    def _aujourdhui(self) -> dt.date:
        """La date du jour dans le fuseau configuré, c'est-à-dire celle de l'envoi.

        Dans le fuseau et non celui de la machine : l'horloge d'un conteneur est en UTC,
        et à 1 h du matin à Paris elle est encore la veille.
        """
        return dt.datetime.now(self._config.timezone).date()

    def _day_dir(self, day: dt.date) -> pathlib.Path:
        """Un sous-répertoire par journée, au format yyyy-MM-dd."""
        return self._config.output_dir / day.isoformat()

    def _categories_disponibles(self) -> list[str]:
        """Les catégories contre lesquelles on valide `--categories`.

        Sans surcharge CLI, `RSSRESUME_CATEGORIES` garde son rôle historique : fournir
        le catalogue d'installation quand on ne veut pas le lire dans FreshRSS. Avec
        `--categories`, la vérification doit porter sur les vraies catégories FreshRSS,
        sinon une catégorie existante y serait dite inconnue.
        """
        if self._config.categories_surcharge is not None:
            return self._freshrss_client.list_categories()
        return self._config.categories or self._freshrss_client.list_categories()

    def _select_categories(self) -> list[str]:
        categories = self._config.categories_servies(self._categories_disponibles())
        # En régime « aucun », les catégories déterministes (avis CERT-FR routés hors du
        # pipeline LLM) sont exclues de la journée : elles ne portent que des
        # vulnérabilités, et le régime dit qu'aucune ne doit être nommée.
        if self._config.securite is Securite.AUCUN:
            categories = [
                categorie
                for categorie in categories
                if not self._config.est_deterministe(categorie)
            ]
        # Une catégorie déterministe (avis CERT-FR) passe en premier dans le digest et
        # l'email, l'ordre des autres est conservé (`sorted` est stable). Elle ne
        # participe pas pour autant à la fusion en sujets : gérée à part, déterministe,
        # hors du pipeline LLM (`_articles_a_fusionner` l'écarte de la passe).
        return sorted(
            categories, key=lambda categorie: not self._config.est_deterministe(categorie)
        )

    def _articles_a_fusionner(
        self, categories: list[str], articles_par_categorie: dict[str, list[Article]]
    ) -> list[Article]:
        """Les articles de la passe de fusion : ceux des seules catégories servies au profil.

        Servies, au sens de `categories_servies` : catalogue et clé `categories` du
        document de profil. En sont écartés la catégorie déterministe CERT-FR (gérée
        à part : ses avis ne sont jamais rattachés à un sujet des autres catégories, ni
        l'inverse) et les articles des flux exclus (un flux que la personne ne veut pas
        lire ne doit ni ancrer un sujet ni y entraîner un article). Conséquence : un
        article retiré de sa catégorie parce que son sujet est raconté ailleurs l'est
        toujours vers une catégorie suivie par ce profil, il ne peut pas disparaître
        du digest.
        """
        exclus = self._config.flux_exclus
        return [
            article
            for category in categories
            if not self._config.est_deterministe(category)
            for article in articles_par_categorie.get(category, [])
            if not exclus.exclut(article)
        ]

    def _lire_categories(
        self, categories: list[str], day: dt.date
    ) -> tuple[dict[str, list[Article]], dict[str, Exception]]:
        """Lit toutes les catégories de la journée, chacune isolée des autres.

        Renvoie les articles par catégorie, et l'erreur de lecture par catégorie :
        une catégorie illisible ne bloque pas la journée, elle produira un digest
        « interrompu » — et comme toute catégorie interrompue, elle empêchera l'envoi
        de l'email de la journée. Lire d'abord, fusionner ensuite, est ce qui permet
        à `dedoublonnage.fusionner` de voir les doublons inter-catégories des
        catégories servies au profil (`_articles_a_fusionner` borne la passe).
        """
        articles_par_categorie: dict[str, list[Article]] = {}
        erreurs_lecture: dict[str, Exception] = {}
        for category in categories:
            try:
                articles_par_categorie[category] = self._freshrss_client.fetch_daily_articles(
                    category, day
                )
            except Exception as exc:  # noqa: BLE001, la catégorie produira un digest interrompu
                erreurs_lecture[category] = exc
                console.error(f"[{category}] lecture des articles interrompue : {exc!r}")
        return articles_par_categorie, erreurs_lecture

    def _build_digest(
        self,
        category: str,
        day: dt.date,
        day_dir: pathlib.Path,
        write_tags: bool = True,
        articles: list[Article] | None = None,
        sujets: list[Sujet] | None = None,
        erreur_lecture: Exception | None = None,
    ) -> CategoryDigest:
        """Construit la catégorie sous son journal : scores, coûts et suivi sont écrits ensuite.

        Le journal est ouvert ici et non dans `run` : il est indexé par catégorie, et
        c'est ce qui permet aux appels au fournisseur, partis du fond d'un `LLMProvider`, de
        se ranger sous la bonne, sans que rien n'ait à leur transmettre la catégorie.

        `articles` et `sujets` viennent de `run` : la lecture a eu lieu pour toute la
        journée d'un coup, et seuls les sujets rattachés à cette catégorie y sont traités.
        Une `erreur_lecture` est relevée ici, dans le scope, pour que le journal de la
        catégorie soit bien écrit « interrompu ».
        """
        slug = slugify(category)
        regle = self._config.selection_rule(category)
        # Le routage est décidé avant d'ouvrir le journal, parce que les deux chemins n'y
        # écrivent pas les mêmes réglages : un seuil et une empreinte de prompt ne veulent
        # rien dire pour une catégorie qui n'a appelé aucun modèle.
        deterministe = self._config.est_deterministe(category)
        parametres = self._parametres_certfr() if deterministe else self._parametres(regle)
        with runlog.category_scope(category, slug, day, day_dir, parametres) as journal:
            if erreur_lecture is not None:
                raise erreur_lecture
            if deterministe:
                digest = self._build_certfr(category, articles or [], day, day_dir, slug)
            else:
                digest = self._build_category(
                    category, articles or [], day, day_dir, slug, write_tags, journal, regle,
                    sujets or [],
                )
            journal.set_digest(digest)
            return digest

    def _scoring_fingerprint(self) -> str | None:
        """L'empreinte du noteur actif, `None` quand il n'y en a pas."""
        return self._scorer.scoring_fingerprint(self._config.profil, self._config.axes) if self._scorer else None

    def _parametres(self, regle: SelectionRule) -> dict:
        """Les réglages qui expliquent le contenu du journal, relus sans la config.

        Le seuil est celui de cette catégorie, repli compris : deux catégories du même
        jour n'ont plus forcément le même, et le journal est l'endroit où on le vérifie.
        Le seuil réellement appliqué, lui, est un résultat de la journée : il est dans
        `resultat`, pas ici.
        """
        return {
            "seuil": regle.seuil,
            "seuil_repli": regle.seuil_repli,
            "minimum_retenus": regle.minimum,
            "plafond": regle.plafond,
            "langue": self._config.summary_language,
            # Le mode sous lequel cette catégorie a tourné. Il explique l'absence de
            # fichier autant que le statut « monte », et deux journaux qui en diffèrent
            # ne se comparent pas sur le nombre d'audios produits.
            "audio": self._config.audio_mode,
            # Qui fait quoi : fournisseur et modèle de chaque action, tels qu'ils ont été
            # lus au lancement. Une action dont `actif` est faux est retombée sur le
            # local, extractif pour le résumé, espeak pour la voix.
            "fournisseurs": providers.describe(),
            # L'empreinte du prompt de scoring : deux journaux dont elle diffère n'ont
            # pas noté leurs articles contre le même profil, et ne se comparent pas.
            "empreinte_scoring": self._scoring_fingerprint(),
            # Les flux écartés avant le scoring : un journal qui lit moins d'articles
            # notés que d'articles reçus s'explique ici, et non par une panne du modèle.
            "flux_exclus": list(self._config.flux_exclus.titres),
        }

    def _parametres_certfr(self) -> dict:
        """Les réglages d'une catégorie déterministe : ni seuil, ni modèle, ni prompt.

        Un bloc à part, et non `_parametres` amputé de trois clés. `seuil`,
        `seuil_repli` et `empreinte_scoring` n'ont aucun sens sans scoring : les écrire
        à zéro ferait lire ce journal comme celui d'une catégorie qui n'a rien retenu,
        et les laisser à leur valeur de configuration ferait croire à un tri qui n'a
        pas eu lieu. Ce qui explique le contenu, ici, c'est la liste des composants -
        d'où son empreinte, qui dit si deux journées ont été appariées contre la même.
        """
        stack = self._certfr_service.stack
        return {
            "traitement": runlog.TRAITEMENT_DETERMINISTE,
            "langue": self._config.summary_language,
            "composants": len(stack),
            "empreinte_stack": stack.empreinte,
        }

    def _build_certfr(
        self,
        category: str,
        articles: list[Article],
        day: dt.date,
        day_dir: pathlib.Path,
        slug: str,
    ) -> CategoryDigest:
        """La catégorie routée hors du pipeline LLM : ni scoring, ni résumé, ni voix.

        Trois choix, et chacun retombe ailleurs sans une ligne de plus :

        - `articles` porte **tous** les avis, appariés ou non. `_mark_read` aplatit les
          `articles` de tous les digests : les avis qui ne nous touchent pas sont donc
          marqués lus sans avoir été résumés, ce qui était exactement la demande ;
        - `selected` ne porte que les avis qui touchent la stack. `CategoryDigest.links`
          en dérive, et ils remontent dans la liste « À lire » de l'email ;
        - `audio_path` reste `None` : une phrase ne se raconte pas. `newsletter.py` sait
          déjà présenter une section sans audio, pas de badge de durée, pas de pièce
          jointe, et `Section.racontee` suit `selected`, pas le fichier.

        Aucun tag n'est écrit non plus : il n'y a ni note à mettre en cache, ni prompt
        dont il faudrait retenir la version.

        Les articles viennent de `run` : la lecture est faite une fois pour toute la
        journée. Cette catégorie est hors de la passe de fusion (`_articles_a_fusionner`) :
        ses avis ne sont jamais rattachés à un sujet d'une autre catégorie, ni l'inverse
        — un avis CERT-FR ne disparaît jamais derrière un article de veille, et un
        article de veille ne disparaît jamais derrière un avis.
        """
        console.category(category, f"{len(articles)} avis (traitement déterministe)")

        if not articles:
            marker_path = self._write_marker(day_dir, slug)
            console.detail(f"aucun avis : {marker_path.name} (ni IA ni synthèse vocale)")
            return CategoryDigest(
                category=category,
                articles=articles,
                summary_text=no_article_message(category),
                marker_path=marker_path,
                deterministe=True,
            )

        revue = self._certfr_service.lire(articles)
        console.detail(revue.phrase)
        return CategoryDigest(
            category=category,
            articles=articles,
            summary_text=revue.phrase,
            selected=revue.touches,
            deterministe=True,
        )

    def _build_category(
        self,
        category: str,
        articles: list[Article],
        day: dt.date,
        day_dir: pathlib.Path,
        slug: str,
        write_tags: bool,
        journal: runlog.CategoryJournal,
        regle: SelectionRule,
        sujets: list[Sujet],
    ) -> CategoryDigest:
        console.category(category, f"{len(articles)} article(s)")
        # `articles` garde toute la journée, pour le marquage lu ; seuls les articles
        # des sujets rattachés à cette catégorie sont notés et résumés ici : un sujet
        # n'est raconté qu'une fois, par une seule catégorie. Les flux exclus sont
        # écartés sur tous les articles lus, pas seulement sur les rattachés : un
        # article de flux exclu ne participe pas à la fusion, il reste donc dans sa
        # catégorie d'origine. `--limit` borne ensuite ce qui serait vraiment traité,
        # pas des articles qu'on aurait de toute façon écartés.
        articles_rattaches = [article for sujet in sujets for article in sujet.articles]
        # Le filtre des flux exclus est calculé sur tous les articles lus (une seule
        # ligne de suivi), puis appliqué aux rattachés : un article venu d'une autre
        # catégorie par la fusion reste éligible s'il n'est pas d'un flux exclu.
        exclus = self._config.flux_exclus
        hors_exclus = self._hors_flux_exclus(articles)
        ids_exclus = {article.item_id for article in articles if exclus.exclut(article)}
        articles_a_traiter = [
            article for article in articles_rattaches if article.item_id not in ids_exclus
        ]
        if self._config.limite_articles is not None:
            articles_a_traiter = articles_a_traiter[:self._config.limite_articles]
            console.detail(f"{len(articles_a_traiter)} article(s) traité(s) (limite --limit)")

        if not articles_a_traiter:
            # Aucun article à traiter : marqueur vide, ni résumé IA ni synthèse vocale.
            marker_path = self._write_marker(day_dir, slug)
            # Des articles reçus, tous rattachés ailleurs ou de flux exclus, ne font pas
            # une journée vide : « aucun nouvel article » mentirait au lecteur comme au
            # journal, qui en compte N. La phrase dit ce qui s'est passé, l'email et
            # `--send-only` la relisent.
            if not articles:
                summary_text = no_article_message(category)
                console.detail(f"aucun article : {marker_path.name} (ni IA ni synthèse vocale)")
            elif not hors_exclus:
                summary_text = all_excluded_message(category, len(articles))
                console.detail(
                    f"tous de flux exclus : {marker_path.name} (ni IA ni synthèse vocale)"
                )
            else:
                summary_text = all_merged_message(category, len(articles))
                console.detail(
                    f"tous rattachés à un sujet d'une autre catégorie : {marker_path.name} "
                    "(ni IA ni synthèse vocale)"
                )
            return CategoryDigest(
                category=category,
                articles=articles,
                summary_text=summary_text,
                marker_path=marker_path,
            )

        notes, new_notes = self._score(articles_a_traiter)
        # Le bonus de sources s'applique par sujet, après le scoring individuel et
        # avant la sélection, en mémoire seulement : `new_notes` reste la note du
        # modèle, c'est elle que le cache enregistrera.
        notes = self._appliquer_bonus(sujets, notes)
        # Le journal veut toutes les notes, pas seulement celles calculées : c'est la
        # seule vue où un score relu du cache et un score frais se lisent côte à côte.
        journal.set_notes(notes, new_notes)
        journal.set_sujets(
            {article.item_id: sujet.titre for sujet in sujets for article in sujet.articles}
        )
        selection = self._select(articles_a_traiter, notes, regle)
        journal.set_seuil_applique(selection.seuil)
        # Enrichis ici et non chez le résumeur : les avis de vulnérabilité arrivent
        # souvent réduits à leur titre, et leur page est maintenant lue par trois
        # lecteurs, le résumé de la catégorie, l'appariement sur la stack, et l'audio
        # de journée. La lire une fois et garder le texte dans `selected` évite d'aller
        # la chercher trois fois, et surtout évite que l'un des trois travaille sur un
        # titre là où les deux autres ont l'avis complet.
        selected = cve.enrich(groupees_par_thematique(selection.retenus, notes))

        if not selected:
            # Rien au-dessus du seuil : même marqueur, mais qui liste les scores obtenus.
            # Ni résumé ni synthèse vocale, l'audio n'aurait rien à dire.
            marker_path = self._write_marker(
                day_dir, slug, self._score_listing(articles_a_traiter, notes, selection.seuil)
            )
            console.detail(
                f"aucun article retenu : {marker_path.name} (ni IA ni synthèse vocale)"
            )
            if write_tags:
                # Les notes restent à écrire : sans elles, tout serait renoté au passage suivant.
                self._write_tags(selected, new_notes)
            return CategoryDigest(
                category=category,
                articles=articles,
                summary_text=no_selection_message(category, selection.seuil),
                new_notes=new_notes,
                marker_path=marker_path,
                # C'est ici que la liste de veille sert le plus : la catégorie n'a rien
                # à raconter, mais elle a lu des articles, et certains valent un lien.
                watchlist=self._watchlist(articles_a_traiter, selected, notes),
                notes=notes,
            )

        summary_text = self._summary_generator.summarize(category, selected, notes)
        # En mode global, la catégorie n'a pas d'audio à elle : son texte partira au
        # montage, qui l'enchaînera aux autres. Le résumé, lui, est produit dans les deux
        # modes, c'est lui que l'email montre, et le montage ne le remplace pas.
        audio_path = None
        if not self._audio_global:
            audio_path = self._audio_generator.synthesize(
                summary_text,
                day_dir / f"{slug}{self._audio_generator.extension}",
            )
            console.detail(
                f"audio écrit : {audio_path.name} ({audio_path.stat().st_size} octets)"
            )

        if write_tags:
            self._write_tags(selected, new_notes)

        return CategoryDigest(
            category=category,
            articles=articles,
            summary_text=summary_text,
            selected=selected,
            new_notes=new_notes,
            audio_path=audio_path,
            watchlist=self._watchlist(articles, selected, notes),
            notes=notes,
        )

    def _hors_flux_exclus(self, articles: list[Article]) -> list[Article]:
        """Les articles que la personne veut voir notés : ceux des flux qu'elle n'exclut pas.

        Écartés avant le scoring et non après : un podcast sans transcription ou un
        journal des versions ne peut rien donner au modèle, et c'est la note elle-même
        qu'on cherche à ne pas payer. La ligne de suivi nomme les flux réellement
        écartés, pour qu'un titre mal recopié se voie à ce qu'il n'y figure jamais.
        """
        exclus = self._config.flux_exclus
        if not exclus:
            return articles
        gardes = [article for article in articles if not exclus.exclut(article)]
        ecartes = len(articles) - len(gardes)
        if ecartes:
            flux = sorted({article.feed_title for article in articles if exclus.exclut(article)})
            console.detail(
                f"{ecartes} article(s) de flux exclus ({', '.join(flux)}), ni notés ni résumés"
            )
        return gardes

    @classmethod
    def _watchlist(
        cls, articles: list[Article], selected: list[Article], notes: dict[str, Note]
    ) -> list[Article]:
        """Les articles lus, notés dans la fourchette de veille, et non retenus.

        Ils sont déjà payés : lus, notés, écartés. Les taire revenait à jeter la moitié
        de ce que la journée coûte, alors qu'un titre et un lien suffisent à les rendre
        utiles, c'est exactement la zone où l'on veut savoir sans vouloir écouter.

        Dérivés du score et non d'un second passage du modèle : la fourchette est une
        règle d'affichage, pas un jugement de plus.
        """
        retenus = {article.item_id for article in selected}
        candidats = [
            article
            for article in articles
            if article.item_id not in retenus
            and WATCHLIST_MIN <= cls._score_of(article, notes) <= WATCHLIST_MAX
        ]
        return sorted(candidats, key=lambda article: cls._score_of(article, notes), reverse=True)

    @staticmethod
    def _write_marker(day_dir: pathlib.Path, slug: str, content: str = "") -> pathlib.Path:
        """Écrit le marqueur `.no-article` d'une catégorie sans audio."""
        marker_path = day_dir / f"{slug}{runlog.NO_ARTICLE_SUFFIX}"
        marker_path.parent.mkdir(parents=True, exist_ok=True)
        marker_path.write_text(content, encoding="utf-8")
        return marker_path

    def _score_listing(self, articles: list[Article], notes: dict[str, Note], seuil: int) -> str:
        """Les notes obtenues, les meilleures d'abord : de quoi juger le seuil sans FreshRSS.

        La thématique y figure aussi : elle est calculée de toute façon, et c'est elle
        qui explique l'ordre de lecture du digest quand il y a une sélection.
        """
        lines = [f"Aucun article retenu sur {len(articles)} (seuil {seuil}).", ""]
        classes = sorted(articles, key=lambda a: self._score_of(a, notes), reverse=True)
        lines.extend(
            f"{self._score_of(a, notes):>2}/10 {self._note_of(a, notes).thematique:<13} - {a.title}"
            for a in classes
        )
        return "\n".join(lines) + "\n"

    @staticmethod
    def _note_of(article: Article, notes: dict[str, Note]) -> Note:
        """Note de l'article, note neutre si le scoring est désactivé."""
        return note_de(article, notes)

    @classmethod
    def _score_of(cls, article: Article, notes: dict[str, Note]) -> int:
        return cls._note_of(article, notes).score

    def _score(
        self, articles: list[Article]
    ) -> tuple[dict[str, Note], dict[str, Note]]:
        """Note les articles, en réutilisant les notes déjà en cache.

        Renvoie (toutes les notes, celles calculées maintenant). Sans API configurée,
        aucune note : tous les articles entrent dans le digest. Sans cache (`None`,
        mode dossier de profils), chaque passage renote tout.
        """
        if self._scorer is None:
            return {}, {}

        empreinte = self._scoring_fingerprint()
        a_noter: list[Article] = []
        notes: dict[str, Note] = {}

        for article in articles:
            note = (
                self._cache_scoring.note(article.item_id, empreinte)
                if self._cache_scoring is not None
                else None
            )
            # La thématique est exigée autant que le score : une note dont la thématique
            # n'est plus un axe du profil rangerait l'article dans le mauvais groupe.
            if note is not None and self._config.axes.contient(note.thematique):
                notes[article.item_id] = note
                continue
            a_noter.append(article)

        console.detail(
            f"scoring : {len(notes)} note(s) relue(s) du cache, {len(a_noter)} à calculer"
        )
        if not a_noter:
            return notes, {}

        calculees = self._scorer.score_articles(
            [self._to_payload(article) for article in a_noter],
            profil=self._config.profil,
            axes=self._config.axes,
        )
        # Un article que le modèle a sauté ressort avec `notee` à faux et un score de
        # remplissage. Il est écarté ici, et de la journée : entrer avec un zéro le
        # ferait enregistrer un `0` sous l'empreinte courante, donc relire de ce cache
        # à chaque passage suivant, un accident de lot deviendrait définitif. Sans
        # note enregistrée, un rejeu de la journée (`--include-read`) le note de
        # nouveau, et le journal de la catégorie le montre sans note.
        perdues = [note for note in calculees if not note.get("notee", True)]
        if perdues:
            console.detail(
                f"scoring : {len(perdues)} article(s) laissé(s) sans note par le modèle, "
                f"écartés du digest du jour, aucune note enregistrée"
            )
        new_notes = {
            note["id"]: Note(
                score=note["score"], thematique=note["thematique"], angle=note["angle"]
            )
            for note in calculees
            if note.get("notee", True)
        }
        return {**notes, **new_notes}, new_notes

    def _appliquer_bonus(self, sujets: list[Sujet], notes: dict[str, Note]) -> dict[str, Note]:
        """Le bonus « beaucoup de sources en parlent », appliqué par sujet.

        Chaque source supplémentaire d'un sujet ajoute `bonus_sources` points à la
        note de ses articles, plafonnés à 10. C'est un calcul en mémoire sur les notes
        lues ou calculées, par profil : les `sujets` sont ceux de la seule fusion de ce
        `run`, jamais ceux d'un autre profil de la tournée — ni l'empreinte de scoring
        ni le cache ne changent, une note relue des tags reste valide et aucun
        re-scoring n'est induit, aucun modèle n'est appelé pour la fusion ni le bonus.
        Sans bonus (`0`), les notes sont rendues telles quelles.
        """
        bonus = self._config.bonus_sources
        if not bonus:
            return notes
        avec_bonus = dict(notes)
        for sujet in sujets:
            if sujet.nb_sources <= 1:
                continue
            for article in sujet.articles:
                note = avec_bonus.get(article.item_id)
                if note is not None:
                    avec_bonus[article.item_id] = score_avec_bonus(
                        note, sujet.nb_sources, bonus
                    )
        return avec_bonus

    @staticmethod
    def _to_payload(article: Article) -> dict:
        """Article converti pour le scoring : titre et extrait court, jamais le texte intégral."""
        return {
            "id": article.item_id,
            "title": article.title,
            "summary": article.content_text[:SCORING_EXCERPT_LENGTH],
            "source": article.feed_title,
            "url": article.url,
        }

    def _select(
        self, articles: list[Article], notes: dict[str, Note], regle: SelectionRule
    ) -> Selection[Article]:
        """Ce que la règle de la catégorie retient de la journée.

        Sans noteur, aucune API de scoring configurée, il n'y a ni seuil ni plafond à
        appliquer : tout entre, et le seuil rapporté est zéro. La condition porte sur le
        noteur et non sur les notes : une journée dont le scoring a tout perdu doit rendre
        un digest vide, surtout pas la journée entière racontée sans avoir été triée.
        """
        if self._scorer is None:
            return Selection(retenus=articles, seuil=0, regle=regle)

        selection = regle.appliquer(articles, lambda a: self._score_of(a, notes))
        repli = (
            f", seuil abaissé de {regle.seuil} faute de {regle.minimum} article(s) retenu(s)"
            if selection.repliee
            else ""
        )
        console.detail(
            f"sélection : {len(selection.retenus)} article(s) retenu(s) sur {len(articles)} "
            f"(seuil {selection.seuil}){repli}"
        )
        return selection

    def _write_tags(
        self,
        selected: list[Article],
        new_notes: dict[str, Note],
    ) -> None:
        """Enregistre les notes d'une catégorie dans le cache, dès que son résumé est produit.

        Le marquage comme lu, lui, attend la livraison : ces notes sont des données de
        cache, pas un accusé de livraison. Le tag `digested` des retenus, lui, reste
        posé dans FreshRSS. Sans cache injecté (mode dossier), rien n'est persisté.
        """
        if new_notes and self._cache_scoring is not None:
            empreinte = self._scoring_fingerprint()
            for item_id, note in new_notes.items():
                self._cache_scoring.enregistrer(item_id, empreinte, note)
            console.log(f"Cache de scoring : {len(new_notes)} note(s) enregistrée(s)")
        self._tag_digested(selected)

    def _mark_read(self, digests: list[CategoryDigest]) -> None:
        articles = [article for digest in digests for article in digest.articles]
        if articles:
            self._freshrss_client.mark_as_read(articles)

    def _tag_digested(self, selected: list[Article]) -> None:
        """Tag les articles qui ont alimenté le résumé de cette catégorie."""
        item_ids = [article.item_id for article in selected if article.item_id]
        if item_ids:
            self._freshrss_client.mark_digested(item_ids)

    def _alerter_digest_partiel(self, day: dt.date, categories: list[str]) -> None:
        """Avertit l'exploitant qu'un digest partiel n'a pas été envoyé.

        Même canal que l'alerte de fin de tournée : un seul email à l'adresse de
        l'exploitant, construit par `cli.build_service`. Absent (`None`, pas d'adresse
        réglée), le log suffit. Un échec de l'alerte elle-même ne change rien à la
        journée : elle est enveloppée et journalisée, comme dans la tournée.
        """
        if self._alerte is None:
            return
        try:
            self._alerte.notifier_digest_partiel(day, categories)
        except Exception as exc:  # noqa: BLE001, l'alerte ne coûte pas la journée
            console.error(
                f"Alerte à l'exploitant impossible ({exc!r}) ; "
                "le digest partiel n'est pas envoyé"
            )

    def _send_email(
        self,
        day: dt.date,
        digests: list[CategoryDigest],
        ephemeride: Ephemeride | None = None,
        montage: Montage | None = None,
    ) -> None:
        """Compose la lettre et la confie à l'expéditeur, sous ses deux formes.

        L'audio ne porte aucun lien, une URL lue à voix haute est inutilisable, et une
        URL dans le contexte du modèle est une URL qu'il peut inventer. L'email est donc
        le seul endroit où retrouver l'article derrière un sujet entendu, et c'est
        `newsletter.Lettre` qui décide comment il les présente.
        """
        Lettre.compose(
            day,
            digests,
            ephemeride,
            montage=montage,
            abonnement=Abonnement.depuis_config(self._config),
        ).envoyer(self._email_sender)
