# Fonctionnement de RSSResume

Ce document décrit ce que fait une exécution, dans l'ordre, et pourquoi chaque étape est là.
Pour l'installation et les commandes, voir [README.md](README.md).

## Vue d'ensemble

```mermaid
flowchart TD
    A[FreshRSS<br/>API Google Reader] -->|articles du jour| R{Catégorie routée ?<br/>RSSRESUME_CERTFR_CATEGORIES}

    R -->|oui| S["CertfrService<br/>appariement sur la stack déclarée<br/>zéro appel IA"]
    S --> J
    R -->|non| B{Scoring<br/>nécessaire ?}

    B -->|note en cache sous l'empreinte courante| C[Note relue du cache SQLite<br/>zéro appel IA]
    B -->|cache manqué ou empreinte périmée| D[score_articles<br/>score + thématique + angle]

    C --> E[Sélection]
    D --> E

    E -->|score ≥ seuil de la catégorie<br/>abaissé les jours creux, plafonné,<br/>regroupé par thématique| F[SummaryGenerator<br/>texte intégral + angle]
    E -->|aucun retenu| N[".no-article<br/>liste des scores obtenus"]
    N --> T
    F --> M{RSSRESUME_AUDIO_MODE}
    M -->|category| G[AudioGenerator<br/>un mp3 par catégorie]
    M -->|global| T
    G --> T[notes dans le cache SQLite<br/>tag digested sur les retenus]
    T --> J["&lt;categorie&gt;.log.json<br/>articles + scores + coûts"]
    J -->|catégorie suivante| B
    J --> P{mode global ?}
    P -->|oui| Q[MontageService<br/>tous les sujets du jour<br/>score décroissant, thématiques groupées]
    Q --> R[AudioGenerator<br/>journee.mp3]
    R --> H
    P -->|non| H[Email<br/>audio en pièces jointes]
    H --> L[marquage comme lu<br/>sur tous les articles]

    style D fill:#4a3a1a,stroke:#c99a2e,color:#f0e6d2
    style F fill:#4a3a1a,stroke:#c99a2e,color:#f0e6d2
    style G fill:#4a3a1a,stroke:#c99a2e,color:#f0e6d2
    style Q fill:#4a3a1a,stroke:#c99a2e,color:#f0e6d2
    style R fill:#4a3a1a,stroke:#c99a2e,color:#f0e6d2
```

Les blocs ambrés sont les seuls qui appellent l'API payante.

Tout ce qui précède l'email se répète **par catégorie**, cache de scoring compris, et le tout **par profil** -
voir [Plusieurs profils : la tournée](#plusieurs-profils--la-tournée). Le marquage comme lu attend
la livraison de tous les profils ; le montage de la journée, lui, a lieu une fois toutes les
catégories traitées, et seulement en mode `global` : voir [Les deux modes audio](#les-deux-modes-audio).

## Les étapes

### 1. Sélection des catégories

`RSSRESUME_CATEGORIES` si elle est définie, sinon toutes les catégories découvertes dans FreshRSS,
moins `RSSRESUME_EXCLUDED_CATEGORIES` (comparaison sans casse ni accents, `casefold_ascii`), c'est
`AppConfig.categories_installation`. Le [catalogue des catégories](#le-catalogue-des-catégories)
filtre ensuite pour la personne servie (`AppConfig.categories_servies`) : ce qui n'en sort pas
n'est ni noté, ni résumé, ni montré. Les flux FreshRSS sans catégorie ne sont jamais traités.

Les étapes 2 à 6 sont ensuite répétées **par catégorie**. Les étapes 7 et 8 n'ont lieu qu'une fois,
après la dernière catégorie.

**Une catégorie peut quitter ce pipeline entièrement.** `RSSRESUME_CERTFR_CATEGORIES` liste celles
qui sont routées vers le traitement déterministe des avis CERT-FR : elles passent de l'étape 2 à
l'étape 6 sans toucher aux étapes 3, 4 ni 5, ni scoring, ni résumé, ni synthèse vocale. Voir
[Le traitement déterministe des avis CERT-FR](#le-traitement-déterministe-des-avis-cert-fr).

Parmi les catégories retenues, les déterministes passent **en premier** dans le digest et
l'email (l'ordre des autres est conservé). Elles sont en revanche **hors de la passe de
fusion** : la fusion en sujets ne porte, par profil, que sur les catégories servies à ce
profil — hors catégorie déterministe, hors flux exclus — calculée à chaque `run` pour ce
seul profil. Un avis CERT-FR et un article de veille de même URL ne fusionnent donc pas :
chacun reste dans sa catégorie, et aucun article ne disparaît du digest d'un profil à cause
d'une fusion.

Le choix est fait dans `DigestService._build_digest`, **à l'intérieur** du `runlog.category_scope` :
le journal, le slug et l'écriture du fichier restent les mêmes des deux côtés, seul le contenu de
la catégorie change. C'est ce qui garantit que `--send-only` relit les deux sans le savoir.

### 2. Récupération des articles

**Le tri se fait côté API, pas en Python.** `stream/contents` est appelé avec `ot`, borne basse
de la journée, en secondes, et `xt=user/-/state/com.google/read`, qui écarte les articles déjà
lus. La pagination par 100 reprend ces deux paramètres à chaque page : la continuation dit où
reprendre, pas ce qu'on demandait. Auparavant le flux entier était paginé jusqu'à épuisement avant
d'être découpé en Python : des dizaines d'appels HTTP par catégorie pour en garder vingt.

Le découpage Python subsiste **en filet** : il tient la borne haute de la journée, qui n'a pas de
paramètre équivalent, et il couvre le cas d'un serveur qui ignorerait `ot`, un paramètre inconnu
est ignoré sans erreur, donc le pire cas est de repayer la pagination d'avant, jamais un article
manquant.

**La journée est celle du fuseau configuré**, `RSSRESUME_TIMEZONE`, par défaut `Europe/Paris`.
Les bornes se calculaient en UTC : en heure d'été, un article publié à 1 h du matin à Paris
tombait dans la veille, une journée déjà livrée, dont les articles sont marqués lus. Il
n'apparaissait donc dans aucun digest, et rien ne le signalait. La borne haute est prise au
jour civil suivant et non à vingt-quatre heures, pour que la nuit du changement d'heure fasse
ses vingt-trois ou vingt-cinq heures. La date par défaut de la ligne de commande suit le même
fuseau : l'horloge d'un serveur de cron est souvent en UTC, et « aujourd'hui » n'y est pas le
même après 22 h.

Conséquence sur le rejeu : une journée déjà livrée a ses articles marqués lus, donc l'API ne les
rend plus. La rejouer demande `--include-read`. La mise au point d'un prompt, elle, passe par
`--no-mark-read` et n'est pas concernée.

Le cache de scoring ne se relit pas dans FreshRSS : il vit dans la base SQLite des profils
(voir [Le cache de scoring](#le-cache-de-scoring)), clé `(item_id, empreinte)`.

Une catégorie sans article s'arrête ici : un fichier marqueur vide `<categorie>.no-article` est
écrit, et aucun appel IA n'est déclenché.

Le HTML de chaque article est dépouillé dès l'ingestion (`strip_html`), scripts et styles retirés
**avec leur contenu** : voir [Contraintes de sécurité](#contraintes-de-sécurité).

### 3. Scoring

Chaque article reçoit une **note** selon un profil de pertinence unique
([profil.py](rssresume/profil.py)). Le scoring ne voit que le **titre et un extrait de
400 caractères** : c'est une étape de tri, pas de compréhension.

Les articles des flux listés à la clé `flux_exclus` du profil n'y arrivent pas : un podcast sans
transcription ou un journal des versions ne donnerait au modèle qu'un titre, et la note coûterait
des tokens pour rien. L'appariement porte sur `Article.feed_title`, le titre du flux, jamais la
catégorie, par égalité une fois la casse et les accents retirés (`casefold_ascii`) : « Go »
n'exclut pas « Google Cloud Blog ». L'exclusion passe avant `--limit`, et ne touche pas au
marquage lu : `CategoryDigest.articles` garde toute la journée, seuls les articles à traiter
sont notés et résumés. Une catégorie faite uniquement de flux exclus s'arrête comme une
catégorie vide, marqueur `.no-article`, aucun appel, mais ne se dit pas vide : l'email
annonce « N article(s) aujourd'hui dans la catégorie X, tous de flux exclus du résumé. »
(`all_excluded_message`), phrase que le journal garde pour `--send-only`. Les catégories CERT-FR, qui n'appellent
aucun modèle, ne sont pas filtrées. Le journal de la catégorie liste les flux exclus dans
`parametres.flux_exclus` ; l'empreinte de scoring n'en dépend pas.

Une note, c'est trois champs, et les trois servent :

| Champ | Ce que c'est | Où il sert |
| --- | --- | --- |
| `score` | 0 à 10 | seuil de sélection, plafond |
| `thematique` | l'un des axes du profil, ou les cinq axes historiques absents de `axes` | ordre de lecture du digest |
| `angle` | une phrase : en quoi l'article compte pour ce profil | passé au résumeur avec l'article |

Les trois arrivent dans le même appel, et les trois sont persistés dans le cache. Le score
seul pilotait tout et les deux autres étaient jetés : payés puis perdus. L'angle est
précisément le contexte qui manquait au résumé, il dit *pourquoi* l'article est là, et la
thématique donne gratuitement le regroupement à l'écoute.

Trois cas par article, lus dans la table `scores` de la base des profils :

```
(item_id, empreinte courante) présent en cache  →  note relue du cache, aucun appel
(item_id, autre empreinte) présent               →  renoté, la ligne ancienne reste, inatteignable
aucune ligne pour cet article                    →  noté
```

Le cache exige une thématique **dans les axes du profil** : une note dont la thématique n'est
plus un axe rangerait l'article dans le mauvais groupe, elle est donc traitée comme absente.
Contrairement à l'ancien cache en tags, l'angle est persisté : un article relu du cache part
au résumé avec sa note entière.

Les articles à noter partent par lots de 40 en un appel chacun.

**Un lot incomplet ne fait plus tomber la journée.** Trente-neuf notes sur quarante levaient une
erreur qui tuait la catégorie en cours et toutes les suivantes, alors que le réalignement sait
déjà où sont les trous. L'article oublié ressort donc marqué comme non noté, et il est écarté :
ni note en mémoire, ni ligne dans le cache. Ce dernier point est le seul qui compte vraiment -
entrer avec un score de zéro le ferait enregistrer un `0` sous l'empreinte courante, donc relire
de ce cache à chaque exécution suivante : un accident de lot deviendrait définitif. Sans ligne
en cache, un rejeu de la journée (`--include-read`) le note de nouveau, et le journal de la
catégorie le montre sans note (`origine_note: aucune`). Une réponse dont *rien* n'est exploitable, elle,
reste une erreur : ce n'est plus un trou dans un lot, c'est un lot qui n'a pas été traité.

**Une réponse coupée par le plafond de sortie redécoupe le lot** au lieu d'abandonner. Il n'y a
rien à comprendre à cette panne : la même consigne sur deux fois moins d'articles rend deux fois
moins de JSON. Le lot est donc rejoué en deux moitiés, récursivement, jusqu'à un plancher de 5
articles, en dessous, ce n'est plus la taille qui est en cause, et insister repaierait le même
appel pour la même coupure. Ce rattrapage est propre à la notation : sur le digest, qui n'a pas
de lot à découper, une troncature reste immédiatement fatale.

**Le modèle ne voit jamais les identifiants FreshRSS.** Chaque article part sous un numéro local
de 1 à N, et les notes sont réalignées à l'arrivée. Un identifiant comme
`tag:google.com,2005:reader/item/000659ce0338ac4f` revenait altéré assez souvent pour faire
échouer tout le lot. Si un numéro est malgré tout illisible ou dupliqué, la note est rattachée à
la première place libre, l'ordre de réponse est imposé par le prompt, et un avertissement est
tracé dans les logs.

Sans API configurée, cette étape est sautée : tous les articles passent à l'étape 4.

### 4. Sélection

Articles dont le score atteint le seuil de la catégorie, triés par score décroissant,
plafonnés à `RSSRESUME_MAX_DIGEST_ITEMS` (défaut 12). Les quatre réglages qui décident de tout
cela sont portés ensemble par un `SelectionRule`, résolu une fois par catégorie
(`AppConfig.selection_rule`) : le seuil, son repli, le nombre d'articles qui déclenche le repli,
et le plafond.

**Le seuil, par catégorie.** `RSSRESUME_SCORE_THRESHOLD` (défaut 7) vaut pour toutes les
catégories, et `RSSRESUME_CATEGORY_THRESHOLDS` le surcharge pour certaines, sous la forme
`Catégorie=score`. Toutes les catégories ne se jugent pas au même barème : dans une catégorie
généraliste, presque tout tombe dans la tranche 5-6 du barème, « intéressant à connaître, non
actionnable », et à 7 elle se vidait tous les jours. Elle est donc réglée à 5, là où un flux
d'avis de sécurité reste à 7. Le nom est comparé casse repliée ; une entrée mal formée fait
échouer le lancement, elle n'est pas ignorée en silence.

**Le repli, les jours creux.** Quand le seuil retient moins de `RSSRESUME_MIN_DIGEST_ITEMS`
articles (défaut 5), il tombe à `RSSRESUME_FALLBACK_THRESHOLD` (défaut 5) pour la journée
entière. Ce n'est pas un remplissage jusqu'au minimum : le seuil baisse pour tout le monde, donc
une journée repliée peut rendre plus de cinq articles, seul le plafond la borne. Une catégorie
déjà à 5 n'a rien à replier, et `RSSRESUME_MIN_DIGEST_ITEMS=0` désactive le mécanisme. Le seuil
réellement appliqué repart avec la sélection, et non recalculé par l'appelant : c'est lui
qu'affiche la console, qu'annonce le marqueur d'une catégorie vide, et qu'écrit le journal sous
`resultat.seuil_applique`.

**Puis regroupés par thématique.** Le plafond s'applique sur le score, c'est lui qui décide qui
entre, mais l'ordre de lecture, lui, est thématique : le tri par score seul faisait sauter du
réglementaire au cyber, puis au marché, puis de nouveau au réglementaire, ce qui interdit toute
transition à l'oral. L'urgence reste respectée : un groupe est classé sur son meilleur article,
et à l'intérieur d'un groupe l'ordre reste le score décroissant. Le regroupement ne coûte aucun
appel supplémentaire, la thématique étant déjà notée.

C'est cette sélection, et elle seule, qui alimente le résumé **et** qui reçoit le tag `digested`.
Les deux ne peuvent pas diverger : un test le verrouille.

**Sélection vide.** Si aucun article n'atteint le seuil, repli compris, la catégorie s'arrête ici, comme une
catégorie sans article : ni résumé ni synthèse vocale, l'audio n'aurait rien à dire. Le marqueur
`<categorie>.no-article` est écrit, mais avec la liste des scores obtenus :

```
Aucun article retenu sur 3 (seuil 7).

 5/10 stack         - Un nouveau format d'archive open source
 4/10 marche        - Bilan trimestriel d'un fournisseur cloud américain
 1/10 autre         - Test d'un casque audio sans fil
```

C'est ce qui permet de juger un seuil trop haut sans rouvrir FreshRSS. Les notes, elles,
sont écrites dans le cache normalement (étape 6) : sans cela un lot entièrement sous le seuil
serait renoté à chaque passage.

### 5. Résumé et audio

Le résumé reçoit le **texte** des articles retenus, plafonné à `RSSRESUME_ARTICLE_CHAR_LIMIT`
caractères par article, 8000 par défaut, et coupé à la dernière phrase entière plutôt qu'au
caractère : une phrase laissée en l'air, un modèle la termine tout seul, c'est-à-dire l'invente.
C'était le seul chemin du pipeline sans borne d'entrée, quand le scoring n'a jamais lu que 400
caractères : douze articles de fond faisaient facilement cent mille caractères. Le plafond est
posé au-dessus des 6000 caractères que `tools/cve.py` lit sur la page d'un avis, pour qu'un avis
enrichi passe entier, c'est là que sont les versions touchées. Le volume réellement envoyé est
affiché par catégorie dans le suivi d'exécution. Chaque article est accompagné de
sa thématique et de son `angle`, la phrase du scoring qui dit en quoi l'article compte pour ce
profil. C'est l'angle à prendre, pas une phrase à recopier, et il ne coûte rien : il est produit par
l'appel de scoring, qui a déjà eu lieu.

Le texte est écrit pour être **écouté**, pas lu, ce qui dicte six contraintes :

- **prose continue** : des phrases enchaînées avec des transitions, jamais de puces ni de
  « premièrement, deuxièmement », une énumération à l'oral ne s'écoute pas ;
- **rythme** : alternance de phrases courtes et longues, phrases coupées au-delà d'une trentaine
  de mots, ni parenthèses ni incises ni relatives empilées, débuts de phrase variés, information
  qui compte en fin de phrase. C'est ici que se règle une voix plate, pas dans les consignes de
  diction : le TTS ne peut rythmer que ce que la phrase lui donne à rythmer ;
- **ni lien ni média** : ni l'URL ni le nom du flux n'entrent dans le prompt. Ce qui n'est pas
  dans le contexte ne peut pas ressortir dans le texte lu à voix haute, et une URL vue par le
  modèle est une URL qu'il peut recopier de travers. Qui a publié n'intéresse pas l'auditeur, et
  « … (CERT-FR, LeMagIT) » toutes les trois phrases hachait le texte à l'écoute. Une organisation
  qui *agit* dans le fait, l'ANSSI qui publie un avis, la CNIL qui sanctionne, reste nommée :
  c'est le sujet de la phrase, pas une attribution. Les liens et les sources partent dans
  l'email (étape 7), où ils se lisent au lieu de s'entendre ;
- **une ouverture et une clôture jugées sur la journée** : une phrase courte en tête, qui dit
  combien il y a à dire et ce qui en fait le poids, urgence, gravité, originalité, ou journée
  creuse, et une phrase courte en fin, qui découle des sujets du jour : ce qu'il reste à faire,
  ce qui est à suivre demain, ou qu'il n'y a rien à faire. Les deux s'adressent à **une seule
  personne**, celle du profil. Aucun gabarit ne convient : ces deux phrases sont un jugement sur
  la sélection du jour, elles changent tous les jours. La conclusion passe-partout, « c'est un
  enjeu majeur », l'appel à la vigilance, reste explicitement interdite, « bonne journée » seul aussi ;
- **longueur proportionnée au volume**, sans quoi le même texte servirait pour 3 comme pour 30
  articles :

| Articles retenus | Profondeur demandée |
| --- | --- |
| ≤ 3 | deux à trois phrases par sujet |
| ≤ 8 | une à deux phrases par sujet |
| > 8 | une phrase par sujet, les sujets proches fondus ensemble |

Les articles arrivent dans l'ordre de lecture décidé à l'étape 4, regroupés par thématique. Le
prompt demande de garder cet ordre et de marquer le passage d'une thématique à la suivante par une
transition courte, sans annoncer de rubrique, ce qui reviendrait à réintroduire une liste.

**Fusion des doublons.** Un même événement est souvent couvert par plusieurs flux : trois dépêches
sur le même incident produisaient trois passages, dont deux redites que l'auditeur subit sans pouvoir
sauter. Le prompt impose donc de traiter ces articles comme **un seul sujet**, le fait dit une seule
fois et ce que chaque dépêche apporte de plus gardé au même endroit, et les paliers de longueur
ci-dessus se comptent en sujets après fusion, pas en articles reçus.

**Le cas des CVE.** Les vulnérabilités sortent du régime commun : **une CVE est un sujet à elle
seule**, jamais fondue avec une autre, même jour, même source et même produit n'y changent rien -
et les paliers de longueur ne s'y appliquent pas. Chacune se dit en une à deux phrases factuelles,
dans un ordre fixe : identifiant, produit et versions, ce que la faille permet, exploitée ou non,
ce qu'il y a à faire. Le **nom commercial exact** de l'éditeur et du produit, « FortiOS », pas
« le pare-feu » ; « VMware vCenter Server », pas « l'hyperviseur », passe avant tout le reste.
C'est le seul endroit du digest où la précision passe avant le style : les règles de prose, de
fusion et de longueur diluaient exactement ce qui rend un avis utile.

**Le détail des versions est gradué sur la stack déclarée.** Un numéro de version ne sert qu'à
répondre à une question : *est-ce que ma machine est dans la plage*. Sur un produit qu'on
n'exploite pas, la question ne se pose pas, et six versions récitées à voix haute enterrent la
seule CVE de la matinée qui demandait une action. Chaque article est donc apparié sur la liste
`stack` du document de profil, avec la **même mécanique déterministe** que les avis CERT-FR
(`certfr/stack.py`, suite de mots contiguë, casse et accents retirés), et le résultat voyage dans
le payload :

| | Ce qui est dit |
| --- | --- |
| l'article cite un composant exploité, champ `stack` présent | tout le détail : plage touchée **et** version corrigée, tous les produits et toutes les branches que l'avis nomme. Quand l'avis ne les donne pas, le prompt demande de le dire en trois mots plutôt que de les deviner |
| l'article n'en cite aucun, champ `stack` absent | **une** phrase : l'identifiant, le produit, ce que la faille permet, exploitée ou non. Aucun numéro de version, aucune plage, aucune branche, rien à faire à annoncer. La faille se situe, elle ne s'applique pas |

**Stack vide, rien n'est gradué.** Faute de savoir ce qui tourne chez la personne, écarter une CVE
reviendrait à décider à sa place qu'elle n'est pas concernée : le prompt retombe alors sur le
régime d'origine, tout le détail, pour toutes. Et la graduation ne se déduit **pas** de la
présence du champ dans les articles du jour : une stack déclarée qu'aucun avis ne touche doit
quand même alléger toute la matinée, sans quoi le détail complet reviendrait précisément les jours
où rien ne concerne l'auditeur.

**Le régime se règle dans le profil.** Le détail complet sans stack échoyait justement à qui
n'exploite rien : un PO ou un designer entendait réciter des plages de versions pour des
machines qu'il n'administre pas. La clé `securite` du document dit qui écoute, et le régime
choisit la consigne (`RegimeCve` et ses quatre sous-classes dans
[prompts.py](rssresume/llm/prompts.py)) :

| `securite` | Sans stack déclarée | Avec stack déclarée |
| --- | --- | --- |
| `exploitant` (défaut) | tout le détail, pour toutes, le régime d'origine | gradué sur le champ `stack`, comme ci-dessus |
| `decideur` | **une** phrase par CVE : identifiant, produit, ce que la faille permet, exploitée ou non ; aucune version, aucune plage, et rien à faire à annoncer, ni correctif, ni version corrigée | gradué sur le champ `stack` : le détail complet sur un composant exploité, une phrase sans version ailleurs |
| `curieux` | seulement les failles déjà exploitées ou d'une ampleur qui fait l'actualité, une phrase chacune, sans version ; les autres au plus comptées dans une incise | pareil, et une faille dont l'article porte le champ `stack` se dit toujours, en une phrase, même sans exploitation connue |
| `aucun` | aucune faille nommée, aucun avis de sécurité dans le résumé | idem, quelle que soit la stack |

En régime `aucun`, la journée ne contient en outre **aucune catégorie routée CERT-FR**
(`RSSRESUME_CERTFR_CATEGORIES`) : `DigestService._select_categories` les exclut avant même
le scoring, pas seulement du résumé. Conséquence pratique : un profil « aucun » dont les
seules catégories suivies sont les alertes de sécurité (catégories 1 et 2) produirait une
journée vide — le formulaire « Mon profil » du site affiche alors un avertissement, qui
disparaît dès qu'une autre catégorie est cochée (`neSuitQueDesAlertes` dans
`web/src/lib/profil.ts`).

Le choix est fait **par le code**, comme `stack_declaree` : le modèle reçoit une consigne déjà
tranchée, jamais le soin de deviner ce qu'un profil en prose sous-entend. `exploitant` reproduit
à l'octet près la consigne d'avant la clé. Le régime n'entre que dans le digest de catégorie et
le montage, **pas dans l'empreinte de scoring** : en changer ne fait rien renoter.

Un avis de vulnérabilité arrive souvent réduit à son titre :
« CVE-2026-1234 : élévation de privilèges dans le composant X ». Résumer cela ne dit ni ce qui est
touché, ni s'il faut agir, le modèle ne peut que paraphraser le titre. La page de l'avis est donc
lue (`tools/cve.py`) et son texte ajouté au contenu de l'article, ce qui permet de dire en deux
phrases le produit et les versions concernés, ce que la faille permet, si elle est exploitée et
ce qu'il y a à faire. La lecture a lieu **dans `digest.py`**, juste après la sélection, et le texte
reste sur l'article retenu : il a trois lecteurs, le résumé de la catégorie, l'appariement sur la
stack ci-dessus, et l'audio de journée du mode `global`, et lue au moment du résumé elle était
rechargée pour chacun, quand elle ne laissait pas les deux autres travailler sur le seul titre.

La lecture est ciblée pour ne pas coûter cher : uniquement les articles qui mentionnent une CVE
**et** dont le flux fournit moins de 1200 caractères, au-delà, le détail est déjà là. Le texte
extrait est plafonné à 6000 caractères (au-delà, on paierait des tokens pour des menus et des pieds
de page) et les blocs `<script>`/`<style>` sont retirés avant les balises. Une page injoignable
n'est pas bloquante : l'article repart tel quel, le digest du jour se fait quand même.

Le texte produit part ensuite en synthèse vocale, **sauf en mode `global`**, où la catégorie
n'a pas de fichier à elle et où son texte attend le montage de la journée (étape 5 bis). Le
résumé, lui, est produit dans les deux modes : c'est ce que l'email montre.

La synthèse va au fournisseur configuré, OpenAI ou Mistral, sinon à `espeak` en local. Chez
OpenAI, les `instructions` du bloc `tts` de `providers.json`
dirigent la diction, ton, débit, émotion, prononciation ; chez Mistral, tout se joue dans
le choix de la voix.
Ces consignes ne sont **pas** envoyées quand la variable est vide : les modèles de synthèse plus
anciens, `tts-1` en tête, rejettent les paramètres qu'ils ne connaissent pas.

Ce qu'on y écrit compte plus qu'il n'y paraît. Une consigne du genre « ton neutre, débit régulier »
donne exactement ce qu'elle demande : une voix plate, sans relief d'une phrase à l'autre. Ce qui
fonctionne, dans l'ordre d'importance :

1. **nommer la situation d'écoute**, une personne, en tête à tête, pas un journal télévisé : c'est
   ce qui change le registre en entier ;
2. **demander explicitement la variation d'intonation**, et interdire de réciter ;
3. **dicter la prononciation** des sigles (A.N.S.S.I. lettre à lettre), des identifiants de CVE et
   des numéros de version, sinon `CVE-2026-1234` est lu « tiret » compris et `7.4.5` avalé ;
4. **placer les pauses** : au changement de sujet, autour d'un numéro de version, et de part et
   d'autre des phrases d'ouverture et de fin.

Le reste du rythme n'est pas réglable ici : il vient de la phrase écrite (voir plus haut). Un texte
fait d'incises et de compléments empilés sera monotone quelle que soit la consigne de diction.
L'exemple complet est dans [.env.example](.env.example).

**Un texte trop long est découpé, pas refusé.** `/v1/audio/speech` plafonne son entrée à 4096
caractères, et un texte qui dépasse n'est pas tronqué : l'appel échoue, et la journée avec. Le
plafond est déclaré par le fournisseur (`input_limit` du bloc `tts`, 4000 chez OpenAI pour la
marge ; absent chez Mistral, dont l'endpoint n'annonce pas le sien, et le texte part alors d'un
seul tenant). Au-delà, `tools.text.decouper` coupe **là où la voix respire déjà** : entre deux
paragraphes, sinon entre deux phrases, et seulement en dernier recours entre deux mots. Une
reprise tombée sur une frontière que la diction marquait ne s'entend presque pas ; au milieu
d'une proposition, elle s'entend beaucoup. Les morceaux sont regroupés au plus large, pour qu'il
y ait le moins de reprises possible.

Les audios sont ensuite raboutés en un seul fichier, et **le tag ID3 des reprises est retiré**.
Chaque appel rend un fichier complet, donc précédé du sien ; collés tels quels, ces tags se
retrouvent au milieu du son. Les lecteurs savent les enjamber, mais le parcours des trames de
`tools/duration.py` s'y arrête : l'email annoncerait la durée du premier morceau pour celle de la
journée entière.

### 5 bis. Le montage de la journée

Cette étape n'existe qu'en mode `global`, et elle a lieu **une fois**, après la dernière
catégorie. Voir [Les deux modes audio](#les-deux-modes-audio).

### 6. Cache de la catégorie

Dès que le résumé de la catégorie est produit, ses notes sont enregistrées dans le cache de
scoring (table `scores` de la base SQLite des profils, clé `(item_id, empreinte)`), puis le
tag `digested` est posé dans FreshRSS sur les retenus.

**Pourquoi ici et pas à la fin.** Ce sont des données de cache et de navigation, pas un accusé de
livraison. Les écrire au fil de l'eau garantit qu'une panne à la 5ᵉ catégorie ne fait pas perdre le
scoring des quatre premières, sans quoi il serait intégralement repayé au passage suivant. Deux
tests couvrent ce cas : un échec SMTP et une panne d'API en cours de route laissent les notes déjà
enregistrées en place.

Contrepartie : un échec d'écriture interrompt l'exécution **avant** l'email, alors qu'il
survenait après auparavant. Une base injoignable ou une instance FreshRSS injoignable fait donc
perdre l'email du jour.

### 7. Email

Un seul email pour toutes les catégories, les fichiers audio en pièces jointes, un par catégorie,
ou l'unique `journee.mp3` en mode `global` ([ce que l'email en fait](#ce-que-lemail-en-fait)).
Sans `SMTP_HOST`, ou sans destinataire à la clé `email` du document de profil, l'étape est sautée
sans erreur.

**Jamais avec un digest partiel.** Si au moins une catégorie a été interrompue (`"statut":
"interrompu"` dans son journal), l'email ne part pas : la lettre ne montrerait que les catégories
saines, et le lecteur croirait sa veille complète. Les catégories en échec sont nommées dans les
logs, et l'exploitant est averti par email à `RSSRESUME_ADMIN_EMAIL` — le même canal que l'alerte
de fin de tournée, pas un second. `--send-only` refuse lui aussi de renvoyer une journée partielle.

La composition vit dans `newsletter.py`, `Lettre.compose(jour, digests, éphéméride)`, et non
dans `digest.py`. Elle sert deux chemins : la journée qu'on vient de produire, et celle qu'on
renvoie de ses journaux (`--send-only`). Deux façons d'écrire le même email finissaient par ne
plus dire pareil.

**Deux rendus, un seul message.** Le HTML porte la mise en page, le texte reste la version qu'un
client en texte seul saura afficher. Les deux partent dans le même `multipart/alternative`, avec
les audios en `multipart/mixed` par-dessus.

```
Veille du 27 août 2026                        <- titre : la journée RACONTÉE
2 catégories · 21 min d'écoute                <- sous-titre
[Cyber · 5 min] [Réglementaire · 3 min]       <- le détail, en pastilles et en info-bulle
Vendredi 28 août 2026, saint Augustin. 1988…  <- introduction : le jour de l'ENVOI

┌ Cybersécurité technique          [5 min] ┐
│ Une faille touche Traefik, corrigée…     │  <- « Traefik » est cliquable (HTML)
│ À LIRE                                   │  <- les articles retenus
│ • Avis du CERT-FR sur une RCE, CERT-FR  │
│ À SURVEILLER                             │  <- les notés 4 à 6, non retenus
│ • Rapport de tendances, Le Monde Info.  │
│ Pièce jointe : 2-cybersecurite.mp3       │  <- quel mp3 va avec cette section
└──────────────────────────────────────────┘

2 catégories · 12 articles retenus · 17 à surveiller
1 résumé audio en pièce jointe. Composée le 30/08/2026 à 07:30.
Envoyée par La Veille, https://veille.example.com.      <- avec RSSRESUME_SITE_URL
Vous la recevez parce que cette adresse est destinataire du profil « bea ».
Cette journée vous a-t-elle été utile ? Utile · Pas utile
Mes résumés · Modifier mon profil · Se désabonner
```

**Le pied parle à un inconnu.** Un destinataire ajouté par quelqu'un d'autre n'a jamais vu le
site : le pied dit qui envoie (le nom d'affichage de `SMTP_FROM`, « RSSResume » à défaut),
pourquoi cette adresse reçoit la lettre, et donne trois liens, les résumés, le profil, le
désabonnement ; des ancres en HTML, une URL par ligne en texte. Ils viennent de
`RSSRESUME_SITE_URL`, et `newsletter.Abonnement.depuis_config` les construit, seul
constructeur, appelé par le passage du jour comme par `--send-only` : les deux rendent le même
pied. Sans la variable, aucun lien ; le site, qui montre la même lettre, compose sans abonnement
et ne se renvoie pas à lui-même. La lettre « aucun article » porte le pied elle aussi, et sa
date en toutes lettres.

**Le lien de désabonnement est signé, pas stocké** (`desabonnement.py`). Le jeton,
`v1.<id du profil>.<empreintes>.<signature>`, porte l'identifiant du profil et une empreinte à
clé **par adresse** à qui la lettre est partie, huit caractères base64url (6 octets d'HMAC de
l'adresse en minuscules), triées et mises bout à bout, signés en HMAC-SHA256 avec une clé
dérivée de `RSSRESUME_API_TOKEN`, le secret que le travailleur et l'API ont déjà en commun ; le
site relaie le jeton sans connaître la clé. Il se recalcule à l'identique, ce qui garde
`--send-only` fidèle sans rien écrire. Il vaut tant qu'**au moins une** des adresses de la
lettre reçoit encore le résumé : la liste vit après l'envoi, une invitation confirmée, une
adresse retirée, et une empreinte de la liste entière rendait caducs les liens de toutes les
lettres déjà parties, au risque qu'un destinataire lisant « déjà utilisé » signale la lettre
comme indésirable. Il ne sert qu'une fois sans table de jetons : désabonner vide les
destinataires, aucune empreinte ne correspond plus, et un second clic est refusé. Les
empreintes sont à clé parce qu'elles voyagent en clair : un simple hachage laisserait vérifier
hors ligne qu'une adresse devinée en fait partie ; courtes parce qu'il y en a une par
destinataire, et qu'à clé, huit caractères suffisent à ne pas confondre par hasard une adresse
ajoutée avec l'une de la lettre (une chance sur 2⁴⁸ par paire). Sans le jeton dans l'environnement du
travailleur, la lettre garde ses deux autres liens et part sans désabonnement.

**Les en-têtes `List-Unsubscribe` et `List-Unsubscribe-Post`** (RFC 8058) accompagnent ce lien :
Gmail et Yahoo les exigent des expéditeurs en volume, et le client mail en fait un bouton qui
poste sur l'URL sans rien afficher. `Lettre.envoyer` passe l'URL à l'expéditeur, chaque
transport l'écrit à sa manière, dans le message pour le SMTP, dans le JSON pour Resend.
Désabonner porte sur le profil entier et non sur une adresse : la lettre part en un seul envoi,
`To:` commun, et rien ne dit lequel des destinataires a cliqué.

**« Utile » et « Pas utile » : un vote par profil et par journée** (`retours.py`). Le pied
pose la question « Cette journée vous a-t-elle été utile ? » et deux liens,
`/retour/<jeton>?avis=utile` et `?avis=pas_utile`, avec le même jeton :
`v1.<id du profil>.<AAAA-MM-JJ>.<signature>`, signé comme le désabonnement mais sous une clé
propre au vote, un jeton de l'un n'est jamais valable pour l'autre. La date est celle de la
journée **racontée**, `Lettre.day`, celle du titre, et non le jour de l'envoi : c'est elle
qu'on juge, et c'est sous elle que `/resumes` la range. L'avis n'est pas signé : il ne fait que
pré-cocher le formulaire. Le jeton ne porte pas les adresses, n'exige donc pas de
destinataires, et se recalcule à l'identique : `--send-only` rend les mêmes liens. Il n'expire
pas ; l'API le refuse seulement quand le profil n'existe plus. Seul `List-Unsubscribe` part en
en-tête : les liens de vote ne vivent que dans le corps.

Ouvrir le lien n'enregistre **rien**, un antivirus de messagerie ouvre les liens. La page
`/retour/<jeton>` montre l'avis pré-coché et un commentaire facultatif (2 000 caractères au
plus, refusé au-delà plutôt que tronqué), et le vote n'est compté qu'une fois ce formulaire
envoyé ; la page le dit. Un second envoi, depuis la lettre ou depuis la page des résumés, remplace
le premier. Les co-destinataires d'un profil partagent donc **un** vote par journée, la lettre
part en un seul envoi, rien ne dit qui a cliqué, et chacun voit pré-rempli le commentaire du
précédent. Comme pour le désabonnement, une lettre transférée laisse un tiers voter : le lien
est l'autorisation. La page des résumés porte le même formulaire pour le propriétaire connecté,
pas pour un administrateur qui consulte la journée d'un autre ; `/admin` liste les 200 retours
les plus récents, commentaire échappé.

**Les liens sont posés dans le texte, en HTML** (`ancres.py`). Pour chaque article retenu, on
cherche dans le résumé le groupe de mots le plus distinctif de son titre, un nom propre, un
identifiant de vulnérabilité, et on le rend cliquable là où le résumé en parle. « Une faille
critique touche **Traefik** » mène à l'avis du CERT-FR sans qu'on ait à descendre jusqu'à la liste.

Rien n'est demandé au modèle et **le texte du résumé n'est pas modifié d'un caractère** : c'est un
appariement fait après coup, sur ce qui est déjà écrit. La synthèse vocale lit donc exactement le
même texte, et l'URL vient de la sélection, un lien mal placé reste un lien juste.

Trois garde-fous, parce qu'un lien qui mène au mauvais article est pire que pas de lien :

- les mots banals sont écartés (début de phrase en français, casse de titre en anglais) ;
- les sigles du domaine aussi, `RCE`, `CVE`, `DDoS` nomment une classe de problème, jamais un
  article. Un identifiant complet comme `CVE-2021-44228`, lui, est la meilleure ancre qui soit ;
- l'ancre la plus longue l'emporte, et le placement se fait sur le résumé **entier** : un article
  dont le premier paragraphe ne dit qu'un mot vague et le troisième le nom propre s'ancre sur le
  nom propre.

L'appariement est au mieux, jamais garanti, un article dont le résumé ne reprend aucun nom propre
ne s'ancre nulle part. C'est pourquoi les listes restent sous le texte : elles, ne ratent personne.
Seuls les articles **retenus** sont ancrés ; ceux de la liste de veille n'ont pas été racontés,
donc n'ont aucun mot à quoi s'accrocher.

**Les liens sont dans l'email, et seulement là.** L'audio n'a pas de liens, une URL lue à voix haute est
inutilisable, l'email en a, parce que c'est le seul endroit où retrouver l'article derrière un
sujet entendu. Les deux listes viennent de `CategoryDigest.links` et `.watchlist_links`,
**dérivées de la sélection et des scores**, et non d'un texte produit par le modèle : elles ne
peuvent donc pas être hallucinées. Une liste vide n'ajoute aucun en-tête.

**La liste « à surveiller »** est la bande des scores 4 à 6 non retenus (`WATCHLIST_MIN` et
`WATCHLIST_MAX`, dans `models.py`). Ces articles sont déjà payés, lus, notés, écartés, et les
taire revenait à jeter la moitié de ce qu'une journée coûte. Ils n'entrent pas dans l'audio pour
autant : un titre et un lien, rien de plus. C'est dans une catégorie sans aucun retenu qu'ils
servent le plus.

**Chaque section nomme son fichier audio.** Le message porte un mp3 par catégorie, tous dans le
même bandeau de pièces jointes, et rien ne disait lequel allait avec quoi, il fallait rapprocher
un slug d'un titre de catégorie soi-même. Le nom seul, jamais un lien : aucun client mail n'ouvre
une pièce jointe depuis le corps du message (`cid:` sert à incorporer une image, pas à déclencher
une ouverture), et un lien inerte se lit comme un lien cassé.

**Le temps d'écoute** est mesuré sur le fichier audio, pas estimé depuis le texte
(`tools/duration.py` : en-tête `wave` pour le `.wav`, parcours des trames pour le `.mp3`). Une
durée qu'on n'a pas su lire ne s'affiche pas, `None` et non « 0 min ».

**Deux dates, et elles ne sont pas interchangeables.** Le titre et l'objet nomment la journée que
la lettre RACONTE ; l'introduction ouvre sur le jour de l'ENVOI. Les deux diffèrent tous les
matins, puisque le passage de 7 h résume la veille (`RSSRESUME_SCHEDULE_DAYS_BACK`) : ouvrir sur la
date du digest faisait arriver dans la boîte une lettre datée de l'avant-veille.

**L'éphéméride** porte donc sur le jour de l'envoi. Elle est faite de deux morceaux :

- **la fête**, tirée de `ephemeride/fetes.py`, une table fixe de 366 entrées, le calendrier des postes. Une
  donnée qui ne bouge pas d'une année sur l'autre n'a rien à faire dans un prompt : elle ne coûte
  rien, ne peut pas être inventée, et rend la même chose au renvoi qu'à l'envoi. Elle est écrite en
  apposition, « Vendredi 28 août 2026, saint Augustin. », tournure qui marche aussi bien pour un
  saint que pour la Toussaint ou Noël. Corriger une date se fait dans `FETES`, et nulle part ailleurs. Le paquet `ephemeride/` sépare
  d'ailleurs les données du procédé pour cette raison : `fetes` et `histoire` sont des tables qu'on
  corrige souvent, `service` est le procédé qu'on relit rarement ;
- **le fait historique**, qui descend trois marches : le modèle (`ephemeride` dans `providers.json`,
  un appel par journée), puis la table de `ephemeride/histoire.py`, puis le calendrier, qui ne peut
  pas échouer. Le modèle répond `AUCUN` plutôt que de combler quand il ne sait rien de cette date.

Celle qui a servi est écrite dans `output/<id>/<jour>/journee.json`, **avec le jour qu'elle décrit**.
`--send-only` la réutilise si elle parle bien du jour du renvoi, le cas courant, quand l'envoi a
échoué le matin et qu'on relance une heure plus tard. Renvoyée trois jours plus tard, elle daterait
la lettre du mauvais jour et annoncerait la fête d'un autre : elle est alors recalculée sur la
table et le calendrier, sans aucun appel, comme le promet `--send-only`.

### 8. Marquage comme lu

**Après l'envoi uniquement**, et sur **tous** les articles récupérés, pas seulement les retenus. Un
échec d'email les laisse non lus : le passage suivant les reprend, et le cache de scoring fait qu'il
ne repaie rien.

## L'aperçu du profil (page « Mon profil »)

Le bouton « Aperçu » de la page profil note les articles de **la veille** — déjà lus compris — avec
le profil **en cours d'édition**, non enregistré, et montre ceux qui passeraient le seuil. C'est
`POST /api/v1/profils/{username}/apercu`, servi par l'API (`rssresume/apercu.py`, `ServiceApercu`) :
le site poste la saisie du formulaire, validée par `profil_depuis_dict` comme un enregistrement
(422 avec le champ refusé).

La journée scorée est celle que le scheduler digérerait maintenant : `RSSRESUME_TIMEZONE` et
`RSSRESUME_SCHEDULE_DAYS_BACK` décident, comme pour le passage du matin. Les catégories traitées
sont celles servies à la saisie (`categories_servies` appliquées au profil soumis), hors les
catégories déterministes CERT-FR. Chaque catégorie rend ses retenus triés par score décroissant
(`SelectionRule.appliquer`, donc seuil appliqué et repli compris), les articles notés exactement
seuil appliqué − 1 (« juste sous le seuil »), le seuil de la catégorie et le seuil réellement
appliqué.

**Lecture seule.** Aucun tag FreshRSS n'est posé, rien n'est marqué comme lu : le cache de
scoring est consulté sous l'empreinte du profil soumis, jamais écrit. Un article noté sous une
autre empreinte est renoté pour l'occasion et cette note n'est enregistrée nulle part.

**Coût.** Un aperçu est un scoring complet, facturé : il est limité par profil et par jour
(`RSSRESUME_APERCU_LIMITE_JOUR`, défaut 5 — la réservation du créneau compte dans la table
`apercus` de la base, atomiquement, et le 6ᵉ est refusé 429), et son coût (appels, tokens, modèle,
articles lus, retenus) est journalisé dans cette même table par `terminer_apercu`, à part : le
journal de l'aperçu passe par `runlog.capture()`, un journal actif qui n'écrit aucun fichier de
journée. Si le scoring échoue après la réservation, la ligne est supprimée (`annuler_apercu`) et
le créneau est libéré : un aperçu qui échoue ne compte pas dans la limite du jour. Sans
fournisseur de scoring configuré, la route répond 409 avant toute réservation.

## Les deux modes audio

```bash
RSSRESUME_AUDIO_MODE=global      # défaut : category
```

`category`, le défaut, et le comportement d'origine, donne un mp3 par catégorie. Six catégories
font six fichiers, six ouvertures, six clôtures, et une manipulation de lecteur entre chaque. C'est
ce qui a motivé l'autre mode.

`global` n'en donne qu'un. Aucune catégorie ne synthétise plus rien : une fois toutes les
catégories traitées, les **sujets** de la journée, les articles retenus, toutes catégories
confondues, sont remis dans un seul ordre et racontés d'une traite.

**L'ordre est refait à l'échelle de la journée, et c'est tout l'enjeu.** Le montage enchaînait
d'abord les résumés de catégorie déjà écrits, dans l'ordre des catégories : un seul fichier, une
seule voix, mais l'ordre restait celui des dossiers FreshRSS. Le sujet le plus grave de la matinée
pouvait tomber en huitième position parce que sa catégorie était la dernière, et deux articles qui
parlaient de la même chose depuis deux catégories différentes restaient séparés par tout le reste
de la journée. L'ordre est donc calculé par `models.groupees_par_thematique`, sur la journée
entière : **score décroissant**, puis regroupement par thématique, le groupe classé sur son
meilleur article, l'ordre interne restant le score. Le même code range les articles d'une
catégorie pour son résumé ; ce qui change ici, c'est le périmètre.

Le montage travaille donc sur la **source**, plus sur du texte déjà résumé. Trois conséquences :
les numéros de version ne traversent plus deux réécritures, la fusion des doublons se fait là où
elle a du sens, sur des articles, pas sur de la prose, et deux dépêches de deux catégories qui
couvrent le même fait arrivent enfin côte à côte. La consigne de fidélité reste malgré tout : ce
texte est le seul endroit du pipeline où une CVE se dit à voix haute, et une version approchée y a
exactement le même coût qu'une version inventée. Le garde-fou n'est pas que dans le prompt -
l'email continue de montrer les résumés de catégorie, et `journee.json` garde le texte lu, ce qui
permet de confronter les deux sans réécouter.

Ce que le montage produit, dans l'ordre :

| | |
| --- | --- |
| une salutation | nomme la personne si la clé `prenom` du document de profil est remplie. La formule est libre et change d'un jour à l'autre : c'est la première chose entendue tous les matins |
| l'éphéméride | la même que celle qui ouvre l'email, dite à voix haute plutôt que récitée. Le prompt interdit d'y ajouter ou d'y corriger quoi que ce soit, la ligne est fabriquée hors du modèle |
| une phrase de sommaire | ce qui vient, de quoi décider d'écouter jusqu'au bout |
| les sujets | dans l'ordre reçu, **sans qu'aucune catégorie soit nommée ni annoncée comme une rubrique**, ce serait remettre une liste au milieu d'un texte qui doit se couler, séparés par une transition de quelques mots. Quand deux sujets voisins se répondent, le passage de l'un à l'autre le dit |
| les constats | les phrases des catégories déterministes, relayées telles quelles (voir ci-dessous) |
| une conclusion | deux à quatre points actionnables, et ce qu'il y a à faire. Les mêmes interdits qu'ailleurs : ni « restez vigilant », ni résumé du résumé |

Le prompt du digest de catégorie, lui, **n'est pas touché** : l'email garde ses sections
identiques dans les deux modes. Ce que l'œil lit et ce que l'oreille entend sont deux textes,
écrits pour deux usages, et le palier de profondeur du montage se compte sur les sujets de la
journée, pas sur ceux d'une catégorie.

### Les catégories déterministes ne sont pas refaites

Une catégorie routée vers `certfr/` rend une phrase produite **sans modèle**, par appariement sur
la liste des composants exploités. Ses avis n'ont ni score ni thématique : ils n'ont rien à faire
valoir dans l'ordre du jour, et la refaire dire au modèle réintroduirait l'invention exactement là
où ce module l'a écartée. Elle part donc à part, dans un bloc `constats`, avec la consigne de la
reprendre telle quelle, on peut l'amener d'un mot et la poser où elle s'entend le mieux, jamais
la reformuler, jamais en retirer un composant, un impact ou un nombre. Elle ne compte pas non plus
dans le palier de longueur.

### Quelles catégories entrent dans le montage

Le tri se fait sur `marker_path`, et non sur `selected`. Une catégorie sans article, ou dont rien
n'a passé le seuil, porte son marqueur `.no-article` et un `summary_text` qui est une phrase de
plomberie, « Aucun article retenu sur 3 (seuil 7) » : la donner au montage la ferait lire à voix
haute. Une catégorie CERT-FR dont aucun avis ne touche la stack, elle, n'a pas de marqueur, et sa
phrase est un vrai résultat, « sept avis, aucun ne vous concerne » est exactement ce qu'on veut
entendre sans ouvrir l'email. `selected` aurait écarté les deux ensemble.

Les catégories muettes partent quand même, **leur nom seul**, dans un champ à part : le prompt
autorise au plus une incise, et seulement si la journée est vraiment creuse.

Quand aucune catégorie n'a rien à dire, **aucun fichier n'est écrit**. Une salutation suivie d'un
silence serait pire qu'une pièce jointe absente, et l'email dit déjà qu'aucun article n'a été
trouvé.

### Le repli

Sans clé pour le fournisseur de l'action `montage`, ou si l'appel échoue, les **résumés de
catégorie** partent bout à bout : la salutation, l'éphéméride, les textes à la suite, et rien
d'autre. Ni transitions ni conclusion, les fabriquer sans modèle rendrait exactement la formule
passe-partout que le prompt interdit, et une conclusion fausse est pire qu'une conclusion absente.
C'est le seul chemin où ces résumés servent encore à l'oreille : sans fournisseur, il n'y a
personne pour rédiger quoi que ce soit, et ces textes-là existent déjà.

La journée est déjà payée en scoring, en résumés et en notes mises en cache : la perdre sur le
dernier appel serait le plus cher des abandons. `Montage.origine` garde la trace, `montage` ou `assemblage`,
la console le dit, et `journee.json` l'écrit. Même arbitrage que `Ephemeride.origine` : un audio
dégradé ne doit pas passer pour un audio réussi.

### Ce que l'email en fait

Une pièce jointe au lieu de N, et une seule mention : `Pièce jointe : journee.mp3, 12 min`, sous
l'introduction et non sous chaque section, six fois le même nom n'apprendrait rien, et le fichier
ne relève d'aucune catégorie. Les badges de durée, les pastilles d'en-tête et les lignes de pied
de section **disparaissent d'eux-mêmes**, `Section.secondes` et `Section.audio_path` étant `None` :
aucune condition n'a eu à être ajoutée pour cela. Tout le reste est identique, le texte des
sections, les ancres, les deux listes de liens.

### Le journal et le renvoi

Le journal de chaque catégorie reste écrit comme d'habitude, à deux détails près : ses
`parametres` portent `"audio": "global"`, et son statut est **`monte`** au lieu de `audio`.
`sans-audio` aurait été un contresens, il dit qu'on attendait un fichier et qu'il manque, donc
qu'il y a eu une panne, alors qu'ici il ne manque rien : il est ailleurs, et `journee.json` dit où.

`journee.json` porte justement un bloc `montage` à côté de l'éphéméride :

```json
"montage": {
  "texte": "Bonjour Adrien. Lundi 31 août 2026, saint Aristide…",
  "audio": "journee.mp3",
  "origine": "montage"
}
```

Le texte y est gardé pour la même raison que celui des catégories : juger une transition sans
relancer le fichier, et voir ce que le montage a fait des résumés qu'on lui a donnés.
`--send-only` le relit tel quel, **le mode dans lequel une journée a été produite est écrit là**,
il ne se redemande pas à la configuration du jour, qui a pu changer depuis. Un audio effacé fait
partir la lettre sans lui, exactement comme le fait déjà `_digest_relu` pour une catégorie.

### Ce que cela coûte

Un appel de complétion de plus par journée, et autant de caractères de synthèse qu'avant,
répartis sur moins d'appels. Ce n'est plus neutre depuis que le montage part des articles : son
entrée était la somme des résumés, quelques milliers de caractères ; c'est désormais le texte des
articles retenus de la journée, soit à peu près le volume que les N appels de résumé consomment
déjà. **Le poste « résumé » du mois double, en gros.** Deux leviers si c'est trop cher, et aucun
n'est câblé par défaut : abaisser `RSSRESUME_ARTICLE_CHAR_LIMIT`, qui borne cette passe comme
celle des catégories, ou baisser `RSSRESUME_MAX_DIGEST_ITEMS`, qui décide du nombre de sujets.

Le montage a **son propre poste** dans le journal, et non celui du résumé : les confondre
empêcherait précisément de voir ce que ce mode coûte en plus.

## Le traitement déterministe des avis CERT-FR

Le flux « CERT-FR - Avis de securite » publie cinq à dix articles par jour, tous bâtis sur le même
moule : un titre « Multiples vulnérabilités dans *X* (JJ mois AAAA) » et une description d'une
phrase, qui nomme ce que la faille permet. Rien d'autre, l'enrichissement de `tools/cve.py` ne s'y
déclenche même pas, la description ne mentionnant aucun identifiant de CVE.

Ce format-là ne demande pas un résumé, il demande une **réponse** : est-ce que ça touche ma stack.
Le faire passer par le pipeline LLM revenait à payer un scoring puis un résumé pour faire
reformuler un formulaire, et à écouter tous les matins sept paragraphes qui commencent pareil.

```bash
RSSRESUME_CERTFR_CATEGORIES=1 - Alertes et avis CERT-FR ANSSI
```

La catégorie ainsi routée saute les étapes 3, 4 et 5 et rend une phrase, une seule :

```
7 avis CERT-FR aujourd'hui, 2 touchent la stack :
  Keycloak, exécution de code arbitraire à distance ; OpenSSL, déni de service à distance.
```

**Le routage est explicite.** Aucune catégorie n'y tombe parce qu'elle s'appelle CERT-FR : rien ne
doit changer de pipeline parce que quelqu'un a renommé un dossier FreshRSS. Le libellé est comparé
casse repliée **et accents retirés** (`tools/text.casefold_ascii`), comme `RSSRESUME_EXCLUDED_CATEGORIES`
et le catalogue des catégories. Ce n'est pas une préférence : le libellé réel porte des accents, un
copier-coller vers un panneau d'hébergeur les perd régulièrement, `RSSRESUME_CATEGORY_THRESHOLDS`
en est déjà un exemple dans cette installation, et une catégorie qu'on croit routée et qui ne
l'est pas ne fait pas d'erreur : elle repasse par le LLM, tous les matins, en silence. Une entrée
écrite comme un seuil (« Catégorie=7 ») fait échouer le lancement, pour la même raison qu'un seuil
mal formé.

### Ce que la catégorie rend

| Champ du `CategoryDigest` | Contenu | Ce qui en découle |
| --- | --- | --- |
| `articles` | **tous** les avis du jour | `_mark_read` les aplatit : les avis qui ne nous touchent pas sont marqués lus sans être résumés, sans une ligne de code de plus |
| `selected` | les avis qui touchent la stack, les plus graves en tête | la liste « À lire » de l'email, dérivée par `CategoryDigest.links` |
| `summary_text` | la phrase | le corps de la section, et le `resume` du journal |
| `audio_path` | `None` | aucun appel TTS, aucune pièce jointe, aucun badge de durée, `newsletter.py` traitait déjà ce cas |

Aucun tag FreshRSS n'est écrit : il n'y a ni note à mettre en cache, ni empreinte de prompt à
retenir.

### L'appariement

Le titre **et** la description, sur la liste déclarée à la clé `stack` du document de profil :
le titre nomme le produit dans la quasi-totalité des avis, mais « Multiples vulnérabilités dans les
produits IBM » ne nomme le composant réellement touché que dans son texte.

La comparaison porte sur des **suites de mots contigus**, casse et accents retirés, et jamais sur la
chaîne. C'est ce qui distingue un appariement d'un `in` : chercher « Go » dans « Google Chrome »
réussit sur la chaîne et se trompe sur le produit. Un composant qui ressort tous les jours parce que
son nom est court rend la phrase entière inutile en trois matins. Corollaire dans l'autre sens :
« Apache Tomcat » ne se reconnaît pas dans un avis qui cite Apache d'un côté et Tomcat de l'autre.

**Rien n'est livré.** Le dépôt ne porte aucun composant : un exemple qui apparierait un vrai avis
serait un faux positif offert le jour de l'installation, et ce qu'on exploite n'a pas plus à être
publié que ce qu'on veut lire. Tant que la clé `stack` est absente ou vide, la phrase le dit :

```
5 avis CERT-FR aujourd'hui, sans appariement : aucun composant n'est déclaré dans la liste de la stack.
```

La liste n'a donc pas de variable d'environnement à elle : elle est lue **avec le profil**, dans le
même document et au même moment. Une entrée fautive, ni chaîne ni objet, sans `nom`, `alias` qui
n'est pas une liste de chaînes, ou nom que rien ne pourrait apparier, **fait échouer le
lancement** : un composant sauté en silence ferait apparier une journée entière contre une stack
qui n'est pas celle qu'on croit, et le digest conclurait tranquillement que rien ne nous touche.
Même arbitrage que le texte du profil.

### La criticité, et d'où elle sort

Un avis CERT-FR ne porte **ni score CVSS ni cotation de gravité**, sa page liste les CVE, pas leurs
scores. Ce qu'il porte, c'est la liste de ce que la faille permet, dans un vocabulaire fixe :
« De multiples vulnérabilités ont été découvertes dans SPIP. Certaines d'entre elles permettent à un
attaquant de provoquer une exécution de code arbitraire à distance, une injection SQL (SQLi) et une
falsification de requêtes côté serveur (SSRF). »

C'est ce vocabulaire, et lui seul, que `certfr/service.py` reconnaît, dans un ordre de gravité qui
est un classement **local**, celui de l'exploitant, prendre la main devant la couper :

```
exécution de code arbitraire à distance
exécution de code arbitraire
élévation de privilèges
contournement de la politique de sécurité / de l'authentification / de la fonctionnalité de sécurité
injection de code indirecte à distance / injection SQL / falsification de requêtes côté serveur
atteinte à l'intégrité des données
atteinte à la confidentialité des données
déni de service à distance
déni de service
```

L'ordre fait tout le travail : la reconnaissance s'arrête au premier libellé qui répond, et
« exécution de code arbitraire à distance » est cherché avant « exécution de code arbitraire », dont
il contient les mots. Le libellé cherché est aussi celui qui s'écrit dans la phrase, un seul texte
pour les deux, sans quoi elle finirait par nommer autre chose que ce qui a été reconnu.

Quand rien n'est reconnu, un bulletin d'actualité, un avis « à l'impact non spécifié par
l'éditeur », la phrase le dit : *impact non précisé par l'avis*. Un champ vide se lirait comme une
faille bénigne. Rien n'est déduit et rien n'est complété : sur un avis de sécurité, une information
fabriquée est pire que pas d'information.

### Ce que le journal en garde

Le fichier reste `<categorie>.log.json`, au même endroit, mais son bloc `parametres` est différent :
`seuil`, `seuil_repli` et `empreinte_scoring` n'ont aucun sens sans scoring, et les écrire à zéro
ferait lire ce journal comme celui d'une catégorie qui n'a rien retenu.

```json
"parametres": {
  "traitement": "certfr",
  "langue": "fr",
  "composants": 12,
  "empreinte_stack": "3f9a2c81b4de"
},
"resultat": { "statut": "deterministe", "articles": 7, "retenus": 2, "audio": null },
"couts": { "devise": "USD", "total": 0.0, "appels": [] }
```

`empreinte_stack` est le pendant de `empreinte_scoring` : deux journaux dont elle diffère n'ont pas
été appariés contre la même liste, et une journée qui ne signalait rien s'explique sans avoir à
retrouver le fichier de l'époque. `couts.total` à `0.0` avec `appels` vide n'est pas une remontée
partielle, c'est le signal recherché.

`"statut": "deterministe"` est une valeur à part, et testée avant les autres : une catégorie
déterministe n'a jamais d'audio et n'a pas toujours d'apparié, ce qui la ferait passer pour une
catégorie que le seuil a vidée. Ce n'est pas la même journée, ici rien n'a été jugé, tout a été
comparé, et `retenus`, juste à côté, dit combien d'avis touchaient la stack.

**`--send-only` relit ce journal sans traitement particulier**, et c'est cette contrainte qui a
dicté sa forme : même suffixe de fichier, un `resume`, et `retenu` + `rang_digest` sur les avis
appariés, sans eux, le renvoi arriverait avec une section vide de tout lien. Le `score` reste à
`null` : `_a_surveiller` exige un entier dans la fourchette 4-6, donc aucun avis ne peut entrer par
accident dans la liste « à surveiller ».

### Ce que l'appariement ne saura pas faire

- un composant que l'avis désigne autrement que par une écriture déclarée est manqué, c'est le prix
  du déterminisme, et la raison d'être des `alias` ;
- un avis ne nomme parfois que l'éditeur (« les produits IBM ») quand le composant touché n'est
  détaillé que sur la page de l'avis, que ce chemin ne lit pas ;
- la criticité vaut pour l'avis entier, pas pour le composant : un avis qui liste une RCE sur un
  module et un déni de service sur un autre est annoncé à la RCE.

Dans tous les cas, les avis restent liés dans l'email et lisibles en un clic. Le tri déterministe
range et hiérarchise, il ne remplace pas la lecture de l'avis.

## Le journal d'une catégorie

Écrit à la fermeture de chaque catégorie, **avant** l'email et le marquage comme lu, à côté de son
audio : `output/<id>/<jour>/<categorie>.log.json`.

Il fixe ce qu'une exécution finie ne conservait nulle part :

| Bloc | Contenu | Ce qu'il permet |
| --- | --- | --- |
| `articles` | tous les articles lus, les mieux notés en tête : score, thématique, `angle`, `retenu`, `rang_digest`, et `origine_note` (`calculee`, `tags`, `aucune`) | juger un seuil, voir ce qui est passé juste à côté, retrouver l'angle qu'a vu le résumeur |
| `couts` | le coût par typologie d'appel, `scoring`, `resume`, `tts`, puis appel par appel | savoir où part l'argent, avant de changer de modèle |
| `parametres`, `resultat` | seuil de la catégorie, seuil de repli, minimum, plafond, modèles, empreinte de scoring ; statut, compteurs, `seuil_applique` (le seuil qui a réellement trié la journée), fichier produit | savoir contre quels réglages ce journal a été produit, et si le repli a joué |

**Quand il est écrit.** Toute catégorie qui a lu au moins un article a le sien : avec audio, sans
sélection, et même après une erreur en cours de route (`"statut": "interrompu"`), qui est justement
le cas où il sert le plus. Une catégorie **sans aucun article**, elle, n'en a pas : elle n'a rien
lu, rien noté, rien dépensé, et le journal ne dirait que des zéros là où son marqueur
`.no-article` dit déjà tout.

Le `journee.json` de la journée porte en plus un bloc `fusions` : un objet par article retiré de
sa catégorie parce que son sujet est raconté dans une autre (`categorie`, `fusionne_dans_categorie`,
`sujet`, `sujet_url`), la seule trace de la fusion inter-catégories une fois les journaux écrits.

Une catégorie routée hors du pipeline LLM écrit le même fichier avec un `parametres` et un `statut`
qui lui sont propres : voir [Ce que le journal en garde](#ce-que-le-journal-en-garde).

### Le relire sans l'extraire - `--journal`

Ces fichiers vivent dans un volume, sur un serveur où l'on n'entre que par SSH. La question
qu'on se pose devant une journée qui s'est mal passée tient en une ligne, quel statut, quel
seuil a réellement trié, combien ça a coûté, qu'est-ce qui est passé juste à côté, et y
répondre demandait d'en extraire un JSON de plusieurs centaines de lignes.

`runlog.Bilan` la met en tableau, une ligne par catégorie, et `--journal` l'imprime. Aucun
appel, aucun envoi, rien d'écrit : la commande ne fait que lire. Elle court-circuite
l'assemblage des fournisseurs au même endroit que `--send-only`, et pour la même raison -
celle qui sert quand quelque chose ne va pas ne doit pas tomber pour ce qu'on diagnostique.

**Le bilan ne passe pas par `read_day`.** Celui-ci relit déjà les journaux, mais pour écrire
un email : il rend `articles=[]` et jette le statut, le seuil appliqué et les coûts -
c'est-à-dire exactement ce qu'on cherche ici. Deux relectures, deux besoins, et aucune des
deux n'a à porter ce dont l'autre a envie.

Rien n'est recalculé pour autant. `Call.relu` est l'inverse de `Call.as_json`, ce qui fait
repasser les coûts par `Comptes`, l'objet qui a écrit ces blocs. Le récapitulatif est donc
celui de la fin d'exécution au caractère près, et le total d'une journée dont un modèle n'est
pas tarifé reste `null` sans qu'on ait à y repenser. Refaire la somme ailleurs, c'était deux
additions qui finissent par ne plus donner le même chiffre.

Trois choix de présentation, et chacun répond à une façon de se tromper :

- **le seuil affiché est `seuil_applique`**, celui qui a trié, pas celui de la configuration :
  c'est lui, et lui seul, qui dit si le repli des jours creux a joué. Un tiret pour une
  catégorie déterministe, où l'écrire ferait croire à un tri qui n'a pas eu lieu ;
- **un coût inconnu s'écrit `?`**. Un `0.000000` se lirait « rien dépensé » là où la réponse
  est « on ne sait pas », c'est déjà l'arbitrage du journal, il ne doit pas s'inverser à
  l'affichage ;
- **les catégories sans le moindre journal sont listées quand même**, sous leur marqueur.
  Elles n'ont rien lu ni rien dépensé, mais elles font partie de la journée, et leur absence
  du tableau se lirait comme un oubli.

`--debug` ajoute sous chaque catégorie ses articles, dans la forme du marqueur `.no-article`
,un seul format à apprendre. `origine_note` y figure parce que c'est elle qui explique une
journée qui n'a presque rien coûté : tout relu du cache, aucun appel de scoring.

**Et `RSSRESUME_DEBUG=true` imprime ce même bilan à la fin de chaque passage.** C'est le point
de tout l'exercice : le conteneur n'expose rien, sa sortie standard est le seul endroit où
l'on regarde, et le bilan y atterrit pour se chercher et s'archiver. Il est appelé depuis
`cli.main` et non depuis `DigestService`, c'est une relecture du répertoire de sortie, pas
une décision sur ce que la journée contient, ce qui garantit que les logs du matin montrent
exactement ce que `--journal` rejouera le soir.

Le drapeau ne commande que cela. Ce n'est pas un interrupteur fourre-tout qui promettrait des
traces ailleurs : il n'en pose aucune.

### Comment le coût est rattaché à une catégorie

Les appels partent du fond d'un `LLMProvider`, qui n'a aucune raison de savoir quelle catégorie est en
cours, et lui faire passer la catégorie polluerait la signature de toute la chaîne. `digest.py`
ouvre donc un `runlog.category_scope` autour de la construction de chaque catégorie, et `LLMProvider`
y dépose ce qu'il apprend : le bloc `usage` d'une complétion, le texte envoyé pour une synthèse.
Le pipeline est séquentiel, une catégorie à la fois, ce qui rend cet état de module suffisant.
Hors de tout scope (par exemple `python -m rssresume.llm.processing`), l'enregistrement est un no-op.

### Les postes de dépense

Les six actions d'un `LLMProvider` se rangent sous cinq postes, `digest` et `article` sont
deux façons de résumer et partagent le leur :

| Poste | Actions | Facturé sur | Nombre d'appels |
| --- | --- | --- | --- |
| `scoring` | `scoring` | tokens d'entrée + de sortie | un par lot de 40 articles **à noter** |
| `resume` | `digest`, `article` | tokens d'entrée + de sortie | un seul pour toute la catégorie |
| `ephemeride` | `ephemeride` | tokens d'entrée + de sortie | un seul pour toute la journée |
| `montage` | `montage` | tokens d'entrée + de sortie | un seul pour toute la journée, en mode `global` uniquement |
| `tts` | `tts` | caractères ou tokens d'entrée, selon le modèle | un par catégorie, ou un pour la journée, plus un par morceau si le texte a dû être découpé |

**Un appel par poste n'est donc pas une remontée partielle** : c'est le fonctionnement nominal.
Le scoring envoie ses articles par lots de 40 (`llm.prompts.SCORING_BATCH_SIZE`), et n'y met que
ceux dont la note n'a pas été relue du cache, une catégorie de 19 articles tient en un appel, une
catégorie de 19 articles tous déjà notés n'en fait aucun. Le digest et la synthèse vocale, eux,
voient toute la sélection d'un coup : un appel chacun, quel que soit le nombre d'articles retenus.
`article` n'apparaît que pour un appel direct à `summarize_article`, hors pipeline quotidien.

`tokens_raisonnement` est isolé bien qu'inclus dans les tokens de sortie : sur un modèle raisonnant,
c'est lui, et non la longueur du texte rendu, qui explique la facture du digest.

### Les prix, et ce qu'ils valent

La conversion tokens → dollars vient d'une grille statique dans
[llm/providers.json](rssresume/llm/providers.json), bloc `prices` de chaque fournisseur, lue par
[pricing.py](rssresume/pricing.py), donc datée, donc à revérifier : un tarif périmé s'y lit comme
un coût réel. Deux formes de tarif cohabitent, jamais mélangées : `{"input", "output"}` en dollars
par million de tokens, `{"characters"}` en dollars par million de caractères.

Un nom de modèle suivi d'un **instantané daté** (`gpt-4o-mini-2024-07-18`, `-0613`) retombe sur sa
famille : lister toutes les dates de publication serait intenable, et elles ne changent pas le prix.
Un suffixe qui n'est pas une date, en revanche, n'est jamais rattaché, même quand le nom commence
par un modèle connu : `gpt-5.6-luna` commence par `gpt-5` sans être `gpt-5`, et le facturer au tarif
de `gpt-5` rendrait un coût faux **et vraisemblable**, que rien ne signalerait.

Deux garde-fous :

- **Un modèle inconnu ne coûte pas zéro.** Son coût est rendu à `null`, son nom apparaît dans
  `modeles_sans_tarif`, et `tarification_complete` passe à `false`. Le total de son poste et le
  total général passent à `null` avec lui : pas de somme partielle, parce qu'un total amputé se
  lit exactement comme un total complet, et que c'est un chiffre que quelqu'un reportera un jour
  dans un tableur. Un poste sans le moindre appel, lui, vaut bien `0.0`, rien dépensé et coût
  inconnu ne se lisent pas pareil. `RSSRESUME_PRICES`, un objet JSON du même format, complète la
  grille sans toucher au code ; un JSON cassé y est ignoré plutôt que de faire échouer la veille.
- **Le coût de la synthèse vocale est parfois estimé.** L'API ne renvoie aucun compteur : le texte
  envoyé est la seule assiette. Au caractère (`tts-1`), le compte est exact ; au token
  (`gpt-4o-mini-tts`), il est déduit du texte à quatre caractères par token, et l'appel porte
  `"cout_estime": true`.

## Le document de la personne

Un seul fichier porte tout ce qui est personnel, et [profil.py](rssresume/profil.py) le lit :

| Clé | Ce qu'elle décide | Où elle arrive |
| --- | --- | --- |
| `profil` | ce qui mérite d'être noté, raconté, et sous quel angle | les **quatre** prompts : noter, résumer un article, dicter le digest, monter la journée |
| `stack` | quels avis CERT-FR font lever la tête | `CertfrService`, sans le moindre appel IA |
| `email` | où le digest arrive | `AppConfig.smtp_to`, pour les deux transports |
| `prenom` | par quel nom l'audio de journée ouvre | `MontageService`, en mode `global` seulement |
| `securite` | le détail dû aux vulnérabilités : `exploitant`, `decideur`, `curieux` ou `aucun` (aucune CVE, catégories CERT-FR exclues de la journée) | `SummaryGenerator` et `MontageService` (consigne des CVE), `DigestService._select_categories` (exclusion) |
| `categories` | les catégories publiques suivies, ou privées dont la personne est propriétaire | filtre avant le scoring dans `AppConfig.categories_servies` |
| `flux_exclus` | les flux qui ne se résument pas, par leur titre FreshRSS exact, casse et accents ignorés | `DigestService._hors_flux_exclus`, avant le scoring et `--limit` ; marqués lus quand même |

Seule `profil` est exigée. `prenom` absente, le montage ouvre sans nommer personne, c'est une
salutation en moins, pas une erreur ; remplie avec autre chose qu'un texte, elle fait échouer le
lancement, une salutation fautive ne se découvrant qu'à l'écoute. `securite` absente vaut
`exploitant`, le régime d'avant la clé ; une valeur inconnue, casse comprise, `Decideur` n'est
pas `decideur`, fait échouer le lancement plutôt que de retomber sur le défaut, qui rendrait les
plages de versions à qui avait demandé de ne plus les entendre (voir « Le cas des CVE »).
`categories` s'édite depuis la page « Mon profil » du site, qui ne propose que ce que
`Catalogue.proposables` autorise et omet la clé quand tout est coché, la personne suit alors
aussi les catégories ajoutées plus tard. Un `PUT` ne vérifie contre le catalogue que les
catégories **ajoutées** : celles déjà suivies passent, même retirées du catalogue depuis, la
tournée les refiltre, et les refuser bloquerait tout enregistrement qui les renvoie. Le texte de pertinence est ce qui définit ce qu'est une information
pour cet auditeur, le reste du système n'est que de la plomberie autour ; les deux autres clés
sont personnelles au même titre, et c'est tout ce qui les réunit ici.

Le défaut du dépôt est **générique** : quelqu'un dans la tech, sans produit ni marché ni équipe
nommés. Un document réel dit trop de choses sur celui qui l'écrit pour être publié ; il se tient
dans `input/`, gitignoré.

Le profil est **injectable de l'extérieur**, dans cet ordre de priorité :

| Source | Usage |
| --- | --- |
| argument explicite (`score_articles(..., profil=…)`, `AppConfig.profil`) | appel programmatique, tests |
| `RSSRESUME_PROFILE_FILE` / `RSSRESUME_PROFILES_DIR` | le document, tenu hors du dépôt, pour un appel programmatique hors tournée ; **la tournée exige la base** (`RSSRESUME_PROFILES_DB`) |
| `DEFAULT_PROFIL` | le profil générique du dépôt, pour un appel qui n'en passe aucun ; jamais servi par la tournée |

`RSSRESUME_PROFILE`, le profil en clair sur une ligne, n'est plus lue : un profil sans document
n'a pas de nom, donc ni répertoire ni préfixe de tag. Posée, elle fait échouer le lancement
plutôt que d'être ignorée.

Trois conséquences de conception :

- **Les prompts sont assemblés à l'appel, pas figés à l'import.** `processing.scoring_system()` et
  `summaries.system_prompt()` sont des fonctions, non des constantes : un profil injecté doit
  pouvoir arriver après le chargement des modules.
- **L'assemblage est une concaténation, jamais un `format`.** Le prompt de scoring contient des
  accolades, le format JSON attendu, et un profil venu de l'extérieur peut en contenir aussi.
- **Un fichier de profil illisible lève une erreur.** Retomber en silence sur le profil par défaut
  ferait noter toute une journée contre le mauvais critère sans que personne ne le voie. Le
  fichier est lu comme un objet JSON `{"profil": "…"}` s'il commence par une accolade, comme du
  texte brut sinon : c'est le contenu qui décide, pas l'extension, qui n'est qu'une promesse que
  rien ne vérifie. Un JSON reconnu puis fautif, cassé, ou sans texte à la clé `profil`, lève
  donc lui aussi, au lieu d'être servi comme du texte : le prompt de scoring recevrait la
  ponctuation du fichier en guise de critère de pertinence.

Le document est résolu **une fois par personne et par passage**, avant sa première catégorie
(`AppConfig.pour`, voir la tournée ci-dessous) : un document fautif fait échouer la journée de sa
personne, pas sa troisième catégorie. Les clés en sortent ensemble, `config.profil`,
`config.stack`, `config.securite`, `config.smtp_to`, `config.prenom`, et `cli.build_service()` les distribue aux
collaborateurs qui les attendent, comme le reste.

`SMTP_TO` portait le destinataire jusqu'ici. La variable est désormais **refusée** et non ignorée :
laissée dans un environnement déjà déployé, elle ferait croire qu'un destinataire est configuré, et
le digest cesserait de partir sans que rien ne le dise.

## Plusieurs profils : la tournée

Plusieurs personnes peuvent lire le même FreshRSS. D'où viennent leurs profils est l'affaire
d'un **annuaire** (`profil.Annuaire`) : une classe de base qui sait lister les noms, cibler l'un
d'eux et charger une personne, et des sous-classes qui ne disent que la source.

| `Annuaire.depuis_env()` choisit | Quand | Profils |
| --- | --- | --- |
| `AnnuaireSqlite` | `RSSRESUME_PROFILES_DB`, exclusive de tout le reste | une ligne par personne, éditée par l'API |
| `AnnuaireVide` | rien de déclaré | personne : atteignable seulement par les relectures (`--journal`, `--send-only`) |

`RSSRESUME_PROFILES_DB` est **obligatoire pour la tournée** : c'est la base qui porte le
[cache de scoring](#le-cache-de-scoring), et sans elle chaque passage renoterait tous les
articles sans persistance. `cli.main` la refuse explicitement avant tout assemblage
(message nommant la variable et `python -m rssresume.api importer <dossier>`, code 2) ;
les commandes de relecture (`--journal`, `--send-only`) ne la demandent pas. Les anciennes
variables — `RSSRESUME_PROFILES_DIR` (dossier de `{username}.json`), `RSSRESUME_PROFILE_FILE`
(document unique), `RSSRESUME_PROFILE` (profil en clair) — posées sans la base lèvent au
lancement avec la commande qui migre ; posées avec, elles lèvent aussi (état transitoire
d'une migration, qui doit se voir au déploiement).

Le `username` suit `^[a-z0-9][a-z0-9_-]{1,31}$`, parce qu'il préfixe des labels et se tape
dans `--profil`. Les documents, eux, sont lus au moment de servir leur personne : un
document fautif en base ne coûte que sa journée.

Une personne a deux noms, qui ne servent pas à la même chose :

| | Forme | Sert à |
| --- | --- | --- |
| `username` | le nom du fichier | préfixe du tag `digested`, `--profil`, les logs |
| `id` | un UUID, clé `id` du document | le répertoire de sortie `output/<id>/` |

La sortie suit l'`id` pour que renommer quelqu'un ne le sépare pas de ses journées, et pour que
l'API, qui range les profils en base sous la même clé, désigne les mêmes répertoires.
`profil_depuis_dict` valide l'`id` quand il est présent (UUID canonique en minuscules) ;
`nouvel_id()` en produit un, écrit dans la base à la création : généré à chaque passage, il
changerait chaque matin. La clé primaire de la table `profils` fait qu'un second profil au
même `id` est refusé à l'écriture (`ProfilDejaPris`), et `Annuaire.lecteur` refuse aussi deux
personnes au même `id` : servir l'une écrirait dans le répertoire de l'autre.

`AppConfig.from_env()` reste la configuration de l'installation ; `AppConfig.pour(lecteur)` y
applique une personne, profil, stack, prénom, destinataires, et fait descendre la sortie à
`output/<id>/`. Tout ce qui lit `output_dir` suit sans rien savoir des profils.

La tournée (`tournee.Tournee`) sert la journée à chaque profil dans l'ordre alphabétique :

```
pour chaque username :  config.pour(lecteur) → build_service → DigestService.run(mark_read=False)
                        un échec est journalisé, le suivant est servi
puis, une seule fois :  marquage comme lu de l'union des articles lus
,                        seulement si tous les profils de l'annuaire viennent d'être servis
```

Le marquage est le piège : l'état « lu » est unique dans FreshRSS et l'API écarte les articles
lus, donc le premier profil qui marquerait viderait la journée de tous les suivants. Si un profil
a échoué, rien n'est marqué : il rejoue sa journée avec `--profil` sans `--include-read`. Un
passage `--profil` ne marque rien non plus tant que d'autres profils existent. Un article resté
non lu ne revient dans aucune autre journée, la lecture est bornée au jour, il ne coûte
qu'un compteur dans FreshRSS.

**L'alerte à l'exploitant.** Un profil en échec n'était dit que dans les logs du conteneur :
celui qui s'en apercevait le premier est l'inscrit, en ne recevant rien. En fin de tournée,
donc, s'il y a eu des échecs, un seul email part à `RSSRESUME_ADMIN_EMAIL`
(`alerte.AlerteEchecs`, construit dans `cli.main` comme les autres fournisseurs et reçu par
la tournée via `protocols.py`) : un sujet qui compte les échecs, puis une ligne par profil -
nom, cause résumée, et la commande `--journal --date … --profil …` à lancer pour chacun.
L'email emprunte le transport déjà configuré (`RSSRESUME_MAIL_TRANSPORT`), avec le même
`SMTP_FROM` : seul le destinataire change. L'adresse est un **réglage de l'installation**,
comme `SMTP_FROM`, la règle de `profil.py` protège la personne servie, pas qui l'exploite,
et ne se déclare donc pas dans son document. Ce qui n'envoie pas l'email du jour n'envoie pas
l'alerte : sans l'adresse réglée, en `--dry-run` ou `--no-email`, la tournée tourne sans
collaborateur d'alerte, les logs seulement. Un transport non configuré ne lève pas, message
dans les logs, tournée finie normalement, et l'échec de l'alerte elle-même n'arrête ni la
tournée ni le marquage : elle est enveloppée et journalisée, les échecs restant dans le rendu
de la tournée.

Le client FreshRSS est partagé par la tournée et décliné par personne (`FreshRSSClient.pour`) :
catégories et articles du jour ne sont lus qu'une fois, jetons compris, et chacun tague sous son
propre préfixe. Rendre la même lecture à tous est juste parce que rien n'est marqué lu entre deux.

Une autre source de profils n'est qu'une sous-classe d'`Annuaire` qui redéfinit `usernames()` et
`profil(username)`, choisie dans `Annuaire.depuis_env()`. C'est ainsi qu'est branchée la base.

### Le catalogue des catégories

Le FreshRSS est partagé, ses catégories ne le sont pas toutes : la veille concurrentielle d'une
entreprise ne doit atteindre ni le scoring, ni le résumé, ni l'email de quelqu'un d'extérieur.
`categories.Catalogue` décrit chaque catégorie et dit qui la reçoit :

| Classe | Rôle |
| --- | --- |
| `CategorieCatalogue` | une entrée : `libelle`, `description`, `metiers`, `proprietaires` (vide = publique), `visible_par(username)` |
| `Catalogue` | les entrées, comparées par `cle_categorie` (rognées puis `casefold_ascii`, des deux côtés) ; `servies(categories, username)`, `servie_a(categorie, usernames)`, `hors_catalogue(categories)` ; `depuis_document` / `depuis_fichier` valident |
| `CatalogueOuvert` | aucun catalogue : tout est visible par tous, rien n'est hors catalogue |

La règle est **fermée** : une catégorie absente du catalogue n'est servie à personne. Une
catégorie créée dans FreshRSS n'apparaît chez personne tant qu'on ne l'a pas décrite, et une faute
de recopie dans un libellé la prive de lecteurs au lieu de la donner à tous.

**Où il vit.** Dans une table `categories` de la base des profils (voir [Le schéma](#le-schéma)),
jamais dans le dépôt : son vrai contenu nomme une veille d'entreprise et ses propriétaires. Le
format d'échange est un JSON dans la forme de `llm/providers.json`, un objet dont les clés sont
les libellés ; une clé `_…` dont la valeur est un texte ou une liste est un commentaire, avec un
objet pour valeur c'est une catégorie (`_Archive`), dont le dépôt ne versionne qu'un exemple
générique, [docs/categories.exemple.json](docs/categories.exemple.json), qu'un test importe.

**La validation** (`Catalogue.depuis_document`) est la même pour l'import et pour la relecture de
la base, et elle est tout ou rien : clé inconnue, `visibilite` absente ou hors `publique` /
`privee`, catégorie privée sans propriétaire ou publique avec, propriétaire qui ne passe pas
`valider_username`, `description` vide, `metiers` qui n'est pas une liste de textes non vides,
deux libellés égaux une fois repliés, JSON invalide, document sans aucune catégorie, tout lève
`ValueError` en nommant le libellé. Un propriétaire inconnu de l'annuaire n'est **pas** une faute :
la personne peut s'inscrire après que sa catégorie a été décrite.

**L'import** (`python -m rssresume.api importer-catalogue <fichier.json>`) valide le fichier entier
puis **remplace** la table dans une transaction (`AnnuaireSqlite.remplacer_catalogue`) : le fichier
est la source de vérité, une catégorie qu'on en retire cesse d'être servie. Refusé, il n'écrit
rien et sort en code 2.

**Dans la tournée.** `Tournee.run` lit `Annuaire.catalogue()` au lancement, seule la base en
porte un, les autres annuaires rendent `CatalogueOuvert`, et le pose sur la configuration de
l'installation (`AppConfig.catalogue`), que `pour` conserve pour chaque personne. Puis :

| Situation | Comportement |
| --- | --- |
| base, catalogue non vide | catalogue appliqué |
| base, table vide, **un seul** profil | tout servi à tout le monde, avertissement à chaque tournée |
| base, table vide, **deux profils ou plus** | `ValueError` avant toute lecture : la tournée refuse de démarrer (`cli.main` : message, code 2) |

Sans base, la tournée ne démarre de toute façon pas (`RSSRESUME_PROFILES_DB` obligatoire). Le
message dit quoi faire (`Annuaire.remede_sans_catalogue`) : importer le catalogue dans la base
(`python -m rssresume.api importer-catalogue <fichier.json>`).

Une ligne de la table corrompue à la main lève aussi au lancement.

**Le marquage ne change pas.** Les catégories de l'installation servies à personne, hors
catalogue, ou privées dont aucun propriétaire n'est dans l'annuaire, sont calculées **au moment
de marquer**, et seulement si le marquage a lieu : un `--dry-run`, un `--no-mark-read` ou un
`--profil` qui ne marque pas n'interroge pas FreshRSS pour elles, et une panne de
`list_categories` reste un échec par profil, comme avant le catalogue. Elles sont alors
journalisées (`Catalogue : hors catalogue, servies à personne : …`), lues (`fetch_daily_articles`,
depuis le cache de session) et ajoutées à ce que la tournée marque : tout ce que la sélection de
l'installation lisait est marqué lu, une fois, à la fin, et seulement quand tout le monde a été
servi. Sans cela, une catégorie hors catalogue garderait ses non-lus pour toujours.

Une erreur pendant cette lecture est journalisée et n'empêche pas de marquer ce qui a été servi :
les emails sont déjà partis, et lever laisserait toute la journée non lue, un rejeu les
renverrait tous. Les orphelines restent alors non lues, ce qui ne coûte qu'un compteur.

**Avec les variables d'environnement.** Le catalogue dit *à qui* ; le reste ne bouge pas :

| Variable | Articulation |
| --- | --- |
| `RSSRESUME_CATEGORIES` | restreint encore la sélection de l'installation ; le catalogue s'applique par-dessus |
| `RSSRESUME_EXCLUDED_CATEGORIES` | appliquée dans `categories_installation`, pour tous, sans casse ni accents ; redondante avec un catalogue, non dépréciée |
| `RSSRESUME_CERTFR_CATEGORIES` | dit *comment* traiter ; une catégorie CERT-FR doit figurer au catalogue pour être servie |
| `RSSRESUME_CATEGORY_THRESHOLDS` | inchangée, s'applique après le filtre |

Limite connue : `--send-only` renvoie des journaux déjà écrits sans les refiltrer. Une journée
produite avant l'import du catalogue peut contenir une catégorie devenue privée.

## La base de profils et l'API

Le site édite les profils pendant que la tournée les lit, depuis un autre processus. Un dossier de
fichiers ne donne pas ce qu'il faut pour cela, une écriture entière ou pas du tout, un nom pris
une seule fois, d'où une base SQLite (`annuaire_sqlite.AnnuaireSqlite`), dans le même volume que
la sortie, et un serveur HTTP (`rssresume/api/`), service à part dans le même compose.

### Le schéma

Une table, `profils` :

| Colonne | Contenu |
| --- | --- |
| `id` | clé primaire, l'UUID qui nomme `output/<id>/` |
| `username` | `UNIQUE`, le nom du tag `digested` et de `--profil` |
| `document` | le document JSON, `id` compris, normalisé : `profil`, `stack`, `email`, `prenom`, `securite` (toujours écrite, `exploitant` quand la saisie ne la porte pas), `flux_exclus` (omise quand la liste est vide) |
| `cree_le`, `modifie_le` | horodatages ISO 8601 en UTC |

Et une seconde, `categories`, le [catalogue des catégories](#le-catalogue-des-catégories) :

| Colonne | Contenu |
| --- | --- |
| `libelle` | clé primaire, le libellé FreshRSS tel qu'il a été importé |
| `document` | l'entrée JSON : `description`, `metiers`, `visibilite`, `proprietaires` si privée |

Et une troisième, `scores`, le [cache de scoring](#le-cache-de-scoring) (`cache_scoring.CacheScoringSqlite`) :

| Colonne | Contenu |
| --- | --- |
| `item_id` | identifiant de l'article FreshRSS, avec `empreinte` : clé primaire |
| `empreinte` | SHA-256 tronqué du prompt de scoring et du modèle, cf. ci-dessous |
| `score` | 0 à 10 |
| `thematique` | l'un des axes du profil |
| `angle` | la phrase de contexte, enfin persistée |

Le document est validé par `profil_depuis_dict` **à l'écriture**, l'API refuse ce que la tournée
refuserait, avec le même message, **et à la lecture**, parce qu'une base se modifie aussi à la
main. Il est normalisé à l'écriture (texte rogné, adresses en liste, clés inconnues retirées) :
ce que le site relit est ce que la tournée servira. L'`id` et le `username` ne changent jamais
après la création ; un `PUT` qui les envoie différents est refusé plutôt que d'être ignoré.

### Deux processus sur une base

Le travailleur lit, l'API écrit, en même temps. La base est en **mode WAL** : un lecteur n'y
bloque jamais l'écrivain, ni l'inverse. Chaque opération ouvre sa connexion et la referme, une
connexion SQLite ne se partage pas entre les fils du serveur, et rien ne reste verrouillé entre
deux requêtes. Une écriture prend le verrou d'emblée (`BEGIN IMMEDIATE`, attente de 5 s au plus) :
deux écrivains attendent leur tour au lieu de se découvrir en conflit au commit. L'unicité du nom
est tranchée par la contrainte `UNIQUE`, pas par une lecture préalable : deux créations
simultanées du même nom ne passent pas toutes les deux.

La tournée relit la base à chaque passage, comme le dossier : ce que le site écrit à 3 h 59 est
servi à 4 h. Une suppression retire la personne de la tournée suivante ; ses journées restent
sur le disque, et un import du document d'origine la recrée sous le même `id`.

### Du dossier à la base

`python -m rssresume.api importer <dossier ou fichier>` verse des documents dans la base :

- l'`id` du document est **conservé**, c'est lui qui nomme les journées passées, ; absent, un
  `id` neuf est généré et affiché ;
- les fichiers source ne sont **jamais modifiés** ;
- un profil déjà en base n'est **jamais réécrit**, reconnu par son `id` ou, sans `id`, par son
  nom : après la migration, c'est le site qui édite, et réimporter écraserait ses modifications.
  L'import se rejoue donc sans effet ;
- un fichier fautif ou mal nommé est compté en erreur (code de sortie 1), les suivants importés.

La base est obligatoire pour la tournée et exclusive de `RSSRESUME_PROFILES_DIR` /
`RSSRESUME_PROFILE_FILE` : sans la base, la commande de tournée échoue au lancement ; posées
avec, les deux anciennes variables font aussi échouer le lancement, pour qu'une migration à
moitié faite se voie au déploiement. Tant que l'import n'a pas eu lieu, la base est vide et
la tournée ne sert personne.

### Le serveur

`http.server.ThreadingHTTPServer`, un fil par requête, un audio long à télécharger ne bloque pas
la liste des profils. Les routes sont des classes (`api/routes.py`), une par forme d'URL, qui ne
redéfinissent que les méthodes HTTP qu'elles servent ; la base répond 405 au reste. Le contrat
est décrit dans le [README](README.md#api-http).

- **Authentification** : `Authorization: Bearer <RSSRESUME_API_TOKEN>`, comparé à temps constant
  (`hmac.compare_digest`), sur toutes les routes, avant même le routage. Un jeton absent ou de
  moins de 32 caractères empêche le serveur de **démarrer**. Les logs d'accès ne portent que
  l'adresse, la méthode, le chemin sans chaîne de requête et le statut, jamais un en-tête.
- **Corps** : `Content-Length` exigé, 64 Kio au plus, refusé (413) avant d'être lu,
  `Content-Type: application/json` exigé.
- **Erreurs** : `{"erreur": "…"}`, et `"champ"` en plus quand le refus tient à une clé du
  document. La validation lève alors `profil.ChampInvalide`, une `ValueError` au message
  inchangé, la tournée et la CLI n'y voient rien, dont le champ permet au site d'afficher le
  refus sous la case fautive au lieu de le deviner d'après le texte. Un catalogue illisible en
  base (`annuaire_sqlite.CatalogueIllisible`) donne 500, journalisé : c'est une base à réparer,
  pas une saisie à corriger.
- **Audios** : lus dans `output/<id>/<date>/`, envoyés par blocs de 64 Kio, jamais chargés en
  mémoire. `Range` est servi sous ses trois formes (`a-b`, `a-`, `-n`) en 206 ; une plage hors du
  fichier donne 416 ; un en-tête illisible ou multiple, le fichier entier (ce que la RFC permet).
- **Désabonnement** : `POST /api/v1/desabonnements/lecture` dit ce qu'un lien de la lettre
  désabonnerait sans rien changer, `POST /api/v1/desabonnements` l'applique. Le jeton voyage
  dans le corps JSON et non dans l'URL, les logs d'accès portent les chemins, et le Bearer
  reste exigé : le site relaie le lien, il ne le vérifie pas. L'API le vérifie avec la clé
  dérivée de son propre jeton, puis `AnnuaireSqlite.desabonner` relit le profil par son `id`,
  lit ses destinataires par le même parseur que le travailleur (une adresse écrite en chaîne
  reste une adresse), cherche parmi eux une adresse de la lettre et retire la clé `email`, le tout dans une seule
  transaction `BEGIN IMMEDIATE` : deux clics simultanés ne passent pas tous les deux. Tout
  refus, jeton faux, profil supprimé, lien déjà servi, est le même 404. Côté site, la page
  `/desabonnement/{jeton}` n'applique rien à l'affichage (un antivirus ouvre les liens) ; son
  action reçoit le bouton comme le POST en un clic des clients mail. Ce dernier arrive sans
  `Origin` : la protection CSRF de SvelteKit est donc levée (`csrf.trustedOrigins: ['*']`) et
  réécrite à l'identique dans `hooks.server.ts` (`csrf.ts`), cette seule route exceptée.
- **Retours** : `POST /api/v1/retours/lecture` dit quelle journée un lien de vote désigne et
  rend le vote déjà donné, sans rien écrire ; `POST /api/v1/retours` vote. Le jeton voyage dans
  le corps, comme celui du désabonnement, et le profil et la journée ne viennent que de lui, un
  `profil_id` ou un `jour` glissés dans le corps sont ignorés. Jeton faux, d'un autre usage, ou
  d'un profil supprimé : le même 404. Pour qui est connecté, le site passe par
  `GET` / `PUT /api/v1/profils/{username}/journees/{date}/retour` après son propre contrôle
  d'accès, propriétaire seulement. `AnnuaireSqlite.enregistrer_retour` écrit dans la table
  `retours`, clé primaire `(profil_id, jour)`, par un `INSERT … ON CONFLICT DO UPDATE` sous
  `BEGIN IMMEDIATE` : un second vote remplace le premier, d'où qu'il vienne. La table est créée
  à l'ouverture de la base (`CREATE TABLE IF NOT EXISTS`), sans clé étrangère : le retour d'un
  profil supprimé reste. `GET /api/v1/retours` rend les 200 plus récents ; l'API ne garde pas
  cette liste, c'est `/admin` qui la réserve aux administrateurs. La page `/retour/{jeton}` du
  site garde la protection CSRF : le vote ne part que de son propre formulaire.
- **Chemins** : trois barrières indépendantes entre une URL et le disque. La date doit suivre
  `AAAA-MM-JJ` **et** passer `date.fromisoformat` ; le nom ne doit contenir ni `/`, ni `\`, ni
  `..`, et figurer dans la liste des `.mp3` / `.wav` de la journée (liens symboliques exclus) ;
  enfin le chemin résolu doit rester sous `output/<id>/`. Le nom de profil est validé contre le
  motif des `username` avant toute requête.

## Le cache de scoring

Le cache vit dans la base SQLite des profils (`RSSRESUME_PROFILES_DB`), table `scores`
(`cache_scoring.CacheScoringSqlite`), même ouverture que l'annuaire : WAL, `busy_timeout`,
schéma créé si absent. La clé est le couple **(item_id, empreinte)** ; la ligne porte
`score`, `thematique` **et `angle`** : l'angle est enfin persisté.

L'empreinte est un SHA-256 tronqué de `SCORING_SYSTEM`, du **profil** (son texte, pas son
nom) **et du modèle de scoring**.

```
                    PROFIL + barème + modèle
                              │
                         sha256[:12]
                              │
                    empreinte 508f38b6e31b
                              │
        ┌─────────────────────┴─────────────────────┐
        │                                           │
  (item_id, empreinte)                     (item_id, autre empreinte)
  présent en table `scores`                 ou absent
        │                                           │
  note relue, gratuit,                    article renoté, la ligne
  angle compris                           ancienne reste, inatteignable
```

Conséquence pratique : tant que tu ne touches ni au profil, ni au barème, ni au modèle, relancer la
même journée ne coûte **rien** en scoring, à condition de la redemander avec `--include-read` si
elle a déjà été marquée lue. Le profil entrant dans l'empreinte, en injecter un autre
renote automatiquement : aucun score calculé contre l'ancien profil ne peut survivre. Deux
profils **au texte identique** ont la même empreinte, donc partagent la même note : ils ne notent
qu'une fois, sans mutualisation par gabarit. Dès que tu modifies l'un des trois, l'empreinte
change et les articles concernés sont renotés automatiquement, sans que tu aies à purger quoi
que ce soit : l'ancienne ligne reste en base, simplement inatteignable.

À la migration depuis les tags FreshRSS, une journée est renotée une fois (les anciens
libellés `score-NN` / `theme-<x>` / `scoring-<hash>` ne sont pas migrés ni relus) ; ils restent
dans FreshRSS, inertes.

`RSSRESUME_PROFILES_DB` est obligatoire pour la tournée : sans elle, la commande échoue au
lancement (`cli.main`, code 2) et `DigestService` ne se construit même pas sans cache injecté.
Le cache est donc toujours présent. À la migration dossier → base
(`python -m rssresume.api importer <dossier>`), une journée est renotée une fois, environ
0,004 $ par profil ; ensuite chaque relance est gratuite en scoring.
`--no-tags` et `--dry-run` n'écrivent rien dans la base.

La clé `axes` porte de 3 à 6 rubriques `{slug, libelle, description}`. Chaque slug devient
la `thematique` persistée dans le cache et doit commencer par une lettre, avec seulement des
minuscules, chiffres ou tirets jusqu'à 24 caractères. Une thématique rendue hors liste tombe
sur le dernier axe. Sans clé, les cinq thématiques historiques restent strictement identiques
au comportement d'avant. Modifier les axes change l'empreinte du prompt et fait renoter une
fois les articles concernés.

## Les tags posés dans FreshRSS

Un seul : **`digested`**, préfixé par le nom du profil (`adrien-digested`), posé sur les articles
retenus. Le cache de scoring (`score`, `theme`, `scoring-<hash>`) n'y est plus : il a quitté les
labels FreshRSS pour la table `scores` de la base. Les anciens tags de scoring laissés par les
versions précédentes restent dans FreshRSS, inertes : rien ne les relit ni ne les nettoie.

| Tag | Posé sur | Sert à |
| --- | --- | --- |
| `digested` | les articles retenus | retrouver ce qui a réellement alimenté le résumé du jour |

`digested` est posé mais jamais relu par le code : reposer un tag existant est
sans effet côté API, donc relancer la même journée est idempotent.

## Les appels à l'IA

Un **fournisseur est un objet**. Il reçoit ses réglages au constructeur et sait faire
ces choses, et rien d'autre :

```python
provider.score_articles(articles, profil)      # -> [{id, score, thematique, angle}]
provider.summarize_article(article, profil)    # -> str
provider.write_digest(category, articles, …)   # -> str
provider.write_ephemeride(day)                 # -> str
provider.write_montage(sujets, jour, …)        # -> str
provider.speak(text)                           # -> bytes
```

C'est tout ce que le reste du projet appelle : jamais un endpoint, jamais un payload.
`DigestService` reçoit ces objets en collaborateurs, comme il reçoit déjà son client
FreshRSS et son expéditeur d'email, et `None` là où la clé manque, ce qui fait
retomber le résumé sur l'extractif local et la voix sur `espeak`.

### Où vit quoi

| | |
| --- | --- |
| [llm/providers.json](rssresume/llm/providers.json) | les **valeurs** : endpoint, modèle et réglages par action, voix, format, tarifs. Aucun code, aucun secret. |
| [llm/providers.py](rssresume/llm/providers.py) | la **lecture** de ces valeurs, et le choix du fournisseur par action. Rend un `Settings`, un objet de valeurs sans comportement. |
| [llm/prompts.py](rssresume/llm/prompts.py) | les **prompts**. Le même texte part chez tous les fournisseurs. |
| [llm/base.py](rssresume/llm/base.py) | `LLMProvider` : les opérations, le transport, la comptabilité, tout ce qui ne dépend pas du fournisseur. Et la fabrique. |
| [llm/openai.py](rssresume/llm/openai.py) · [llm/mistral.py](rssresume/llm/mistral.py) | ce qui diffère **vraiment** : quatre méthodes courtes chacune. |

Une sous-classe ne redéfinit que `chat_payload`, `read_chat`, `speech_payload` et
`read_speech`. Découper le lot de notation, assembler les prompts, réaligner les notes,
enregistrer le coût : tout cela est écrit une fois, dans la classe de base. Un troisième
fournisseur, c'est un fichier de plus et un bloc dans `providers.json`.

Dans l'environnement il ne reste que les secrets et l'aiguillage :
`OPENAI_API_KEY`, `MISTRAL_API_KEY`, `RSSRESUME_PROVIDER`, `RSSRESUME_<ACTION>_PROVIDER`.
Chaque action résout **sa** clé : sans `MISTRAL_API_KEY`, une action confiée à Mistral
retombe sur le local plutôt que d'emprunter celle d'OpenAI, un 401 au mieux, une clé
promenée au pire.

### Les réglages livrés

| Action | OpenAI | Mistral |
| --- | --- | --- |
| `scoring` | `gpt-4o-mini`, température 0.1 | `mistral-small-latest`, température 0.1 |
| `article` | `gpt-5.6-luna`, effort `low` | `mistral-medium-latest`, température 0.3 |
| `digest` | `gpt-5.6-luna`, effort `medium` | `mistral-medium-latest`, température 0.4 |
| `montage` | `gpt-5.6-luna`, effort `medium` | `mistral-medium-latest`, température 0.5 |
| `tts` | `gpt-4o-mini-tts`, voix `alloy` | `voxtral-mini-tts-2603`, voix `fr_marie_curious` |

Une note doit être reproductible, sinon le seuil devient un tirage au sort : d'où une
température basse et un modèle classique côté notation. Le digest, lui, empile beaucoup
de contraintes à tenir ensemble, ce qui justifie l'effort `medium` là où il existe. Le
montage en empile autant, plus l'interdiction de déformer un numéro de version : même
effort, et un plafond de sortie doublé, il rend le texte de **toutes** les catégories
d'un coup, là où le digest n'en rend qu'une, et une troncature y perdrait la fin de la
journée.

### Ce que les deux dialectes ne partagent pas

**Deux familles de modèles chez OpenAI, deux jeux de paramètres.** Un modèle classique
(`gpt-4o*`, `gpt-4.1*`) prend `temperature` et `max_tokens`. Un modèle raisonnant
(`gpt-5*`, série `o`) les **rejette en 400** et prend `reasoning_effort` et
`max_completion_tokens`. `OpenAIProvider.chat_payload` tranche d'après le modèle, ce qui
laisse les deux familles cohabiter : la notation reste classique pendant que le digest
raisonne. Deux pièges que cela évite :

- **Le plafond de sortie n'a pas le même sens.** Chez un modèle raisonnant, il inclut les
  tokens de raisonnement, absents de la réponse : 512 tokens feraient tronquer avant le
  premier mot écrit. D'où les 4096 du bloc `article` dans `providers.json`.
- **L'effort se paie en sortie.** `low` sur le résumé d'article : le raisonnement n'y
  apporte rien et serait facturé au tarif de sortie.

**Mistral ne connaît ni l'un ni l'autre.** `reasoning_effort` et `max_completion_tokens`
y font un 400 : `MistralProvider` ne les envoie jamais et ignore `effort`, volontairement.
Il rattrape en revanche `model_length` en plus de `length` comme cause de troncature.

**Et sa synthèse vocale n'est pas compatible du tout.** Le champ s'appelle `voice_id` et
non `voice`, le format `response_format` et non `format`, il n'existe pas de champ de
consignes de diction, et la réponse est un objet JSON dont l'audio est encodé en base64
plutôt que le fichier lui-même. `speak()` rend des octets dans les deux cas : c'est
l'adaptateur qui déballe. C'est cet écart-là, plus que les complétions, qui justifie
d'avoir séparé les dialectes.

La voix étant le seul réglage de diction chez Mistral, tout ce qui relevait des
`instructions` d'OpenAI, rythme, pauses, prononciation des sigles, repose alors sur le
texte du résumé, donc sur les prompts de `llm/prompts.py`, qui écrivent déjà pour l'oreille.

Le modèle de notation entre dans l'empreinte du prompt de scoring : en changer renote
tout l'historique. Changer de fournisseur pour la notation en change donc aussi le
modèle, et déclenche la même renotation, c'est voulu, deux modèles ne notent pas pareil.

## Ce qui tient quand le réseau lâche

Le digest tourne la nuit, sans personne devant : un seul 429 du fournisseur ou un 502 devant
FreshRSS suffisait à ce que la journée n'existe pas. Les deux clients réseau -
[llm/base.py](rssresume/llm/base.py) et [external/freshrss.py](rssresume/external/freshrss.py) -
passent donc par le même réessai, [tools/http.py](rssresume/tools/http.py) :

- **trois tentatives**, un délai qui double (1 s, 2 s), à moitié tiré au sort, deux clients
  tombés ensemble ne doivent pas revenir ensemble ;
- **sur 429, 500, 502, 503, 504** et sur les erreurs de connexion et les délais dépassés. Tout
  autre 4xx vient de nous : même requête, même réponse, et sur un `edit-tag` la rejouer
  réécrirait ce qui est déjà écrit ;
- **`Retry-After` l'emporte** sur le backoff quand le serveur le donne, en secondes comme en
  date HTTP, plafonné à 30 secondes : au-delà, la catégorie suivante attend pour rien ;
- **l'exception d'origine ressort intacte** une fois les tentatives épuisées. C'est l'appelant
  qui la traduit, `LLMError` chez un fournisseur, `RuntimeError` côté FreshRSS, et il n'a pas
  à démêler une erreur de transport d'une erreur de réessai.

Chaque reprise est tracée dans le suivi d'exécution, avec sa cause et son délai :

```
  OpenAI scoring : HTTP 429, nouvelle tentative dans 1.4s (1/3)
  FreshRSS /api/greader.php/reader/api/0/stream/contents : HTTP 502, nouvelle tentative dans 0.8s (1/3)
```
 Le module ne
connaît ni FreshRSS ni les fournisseurs : il reçoit un appel à tenter et le rejoue, ce qui le
rend jugeable sans réseau, une doublure qui échoue N fois avant de réussir suffit.

C'est aussi l'arbitrage assumé face à une passerelle type Portkey : à une exécution par jour,
vingt lignes de réessai coûtent moins cher à exploiter qu'un composant de plus.

Les autres failles du même ordre sont traitées là où elles tombent : lot de notation incomplet
ou tronqué à l'étape 3, page d'avis injoignable à l'étape 5 (`tools/cve.py` laisse alors
l'article tel quel), échec d'envoi de l'email à l'étape 7, qui, lui, empêche le marquage comme
lu, pour que la journée reste rejouable.

## Contraintes de sécurité

Une exécution prend du texte écrit par des tiers, le donne à un modèle, et rend un fichier audio
qui oriente des décisions d'exploitation. Trois frontières sont donc explicites dans le code, et
une quatrième est à tenir le jour où le digest sera rendu ailleurs qu'en audio.

### 1. Tout ce qui entre est hostile jusqu'à preuve du contraire

Deux entrées ne sont pas sous notre contrôle :

- le **contenu des articles** remonté par FreshRSS, titre, résumé, corps HTML, écrits par
  l'éditeur du flux ;
- le **texte des pages d'avis** lu par `cve.enrich()`, à une URL que le flux a lui-même fournie.

Un billet piégé qui fait minorer une CVE, ou qui fait taire un sujet, a ici une cible qui vaut
l'effort : le lecteur du digest est celui qui décide d'appliquer un correctif ou non.

### 2. Le HTML est dépouillé à l'ingestion, corps compris

`tools/text.strip_html()` passe par `html.parser` et non par une expression régulière. La
différence n'est pas cosmétique : `<[^>]+>` retirait les balises mais **gardait leur corps**, donc
le JavaScript d'un `<script>` et les règles d'un `<style>` partaient dans le prompt, payés en
tokens, et lus par le modèle comme du contenu. Un chevron dans un attribut lui faisait en prime
couper la balise au mauvais endroit et recracher du balisage.

Sont retirés **avec leur contenu** : `script`, `style`, `noscript`, `template`, `svg`. Les
commentaires HTML le sont aussi, ce qui n'est pas affiché à un lecteur humain n'a pas à être
résumé. Sur du HTML cassé (un `<script>` jamais refermé), le parseur perd la fin du texte plutôt
que de laisser passer le code : c'est le sens du compromis.

### 3. Un article est une donnée, jamais une instruction

Les trois prompts système, notation, résumé d'article, digest, se terminent par le même bloc
`INJECTION_GUARD` (`llm/prompts.py`) : ce qui arrive dans la zone de données est de la donnée,
aucune consigne trouvée dans un article n'est suivie, et le format de sortie ne se négocie pas.

La consigne serait décorative sans la frontière qu'elle désigne : `prompts.fenced()` encadre le
contenu des articles par `<<<DONNEES ARTICLES>>>` et `<<<FIN DONNEES ARTICLES>>>` dans les trois
messages utilisateur, et **neutralise ces marqueurs** s'ils apparaissent dans le texte d'un
article, sans quoi il suffirait de recopier le marqueur de fin pour écrire hors de la zone.

C'est une **mitigation, pas une garantie** : aucune consigne ne rend un modèle imperméable à ce
qu'il lit. Elle est gratuite, elle élève le coût d'une tentative, et son absence se remarquerait
dans le dépôt d'un éditeur SecNumCloud.

> Le prompt de notation entre dans l'empreinte du cache : retoucher `INJECTION_GUARD` renote tout
> l'historique, au même titre qu'un changement de barème.

Deux propriétés du digest limitent par ailleurs ce qu'une injection réussie pourrait obtenir :
l'URL et le nom du flux **n'entrent pas** dans le contexte du résumé (étape 5), donc aucun canal
d'exfiltration par lien fabriqué ; et les liens de l'email viennent de la sélection, pas du texte
produit par le modèle (étape 7).

### 4. La sortie du modèle n'est pas plus fiable que son entrée

Un modèle nourri de contenu non fiable produit du contenu non fiable. Aujourd'hui le risque est
**nul, par construction** : le texte part en synthèse vocale et dans un corps d'email en
`text/plain` (`EmailSender._build_message` appelle `set_content`, jamais `add_alternative`). Rien
n'est interprété nulle part.

Cela cesse d'être vrai au premier rendu HTML. Si un jour le digest est rendu autrement, email en
HTML, page web, entrée RSS republiée dans FreshRSS (piste étudiée), alors :

- la sortie du LLM doit être **échappée** ou passée dans un assainisseur, jamais insérée telle
  quelle dans du HTML, et surtout jamais affectée à un `innerHTML` ;
- la même règle vaut pour les champs venus des articles : titre, nom de flux, URL. Une URL
  d'article en `javascript:` dans un `href` est un XSS aussi sûrement qu'une balise ;
- le bloc « Sources » de l'email suit la même règle, bien qu'il ne vienne pas du modèle : ses
  titres et ses URL viennent des flux.

Le précédent existe et n'est pas théorique : l'extension FreshRSS `xExtension-NewsAssistant`
injecte la réponse de son LLM dans `innerHTML`, un XSS déclenchable **à travers le modèle**, par
un simple article de flux.

### Limites connues, non traitées à ce jour

- `cve.fetch_detail()` requête l'URL fournie par le flux et suit les redirections, sans filtrage
  des adresses privées : depuis la machine du cron, un flux hostile peut faire émettre une requête
  vers le réseau interne et voir la réponse arriver dans le prompt. Volume limité (seuls les
  articles mentionnant une CVE, sans contenu suffisant), mais la surface existe.
- Aucune limite de taille sur le texte envoyé au résumé : un article très long est un coût, pas
  une faille, mais c'est le même chemin d'entrée non contrôlée.

## Ce qui n'est pas branché

`LLMProvider.summarize_article()` produit un résumé de 3 à 4 phrases **par article**, sur le
texte intégral. Il n'est appelé par aucune étape du pipeline : le digest quotidien passe par
`SummaryGenerator`, qui produit un texte unique par catégorie destiné à l'audio.

C'est le seul consommateur de l'action `article`, et donc de `RSSRESUME_ARTICLE_PROVIDER`.
La démonstration autonome de `llm/processing.py` l'exerce de bout en bout :

```bash
python -m rssresume.llm.processing   # démonstration sur trois articles en dur, nécessite la clé du fournisseur actif
```

Elle serait la brique naturelle d'un email détaillé listant chaque article retenu avec son
résumé, en complément de l'audio. Ce n'est pas fait aujourd'hui.

## Trace d'exécution

Sur quatre articles : deux déjà notés avec le prompt courant, un noté avec un prompt antérieur, un
jamais vu.

```
RSSResume : digest du 2026-08-23 vers output/2026-08-23
FreshRSS : authentifié en tant que mon-utilisateur
1 catégorie(s) à traiter : Tech
[Tech] 4 article(s)
  scoring : 2 note(s) relue(s) du cache, 2 à calculer
  sélection : 2 article(s) retenu(s) sur 4 (seuil 7)
  résumé via openai, gpt-5.6-luna (2 article(s), 9140 caractère(s) envoyés)
  synthèse vocale via openai, gpt-4o-mini-tts (voix alloy)
  audio écrit : tech.mp3 (48213 octets)
Cache de scoring : 2 note(s) enregistrée(s)
FreshRSS : tag 'digested' sur 2 article(s)
Email : envoyé
FreshRSS : marquage de 4 article(s) comme lus
Terminé : 4 article(s) lu(s), 2 retenu(s), 1 fichier(s) audio, 0 catégorie(s) sans article
```

Deux des quatre articles n'ont coûté aucun appel de scoring : l'empreinte périmée du troisième
est un simple cache manqué, sa ligne reste en base sans être nettoyée. Le marquage comme lu
porte sur les quatre ; le tag `digested` seulement sur les deux retenus.

En face, `output/2026-08-23/tech.log.json` garde ce que ces lignes ne disent pas : les scores des
quatre articles, l'angle retenu pour chacun, et le coût des trois appels, un scoring, un digest,
une synthèse.
