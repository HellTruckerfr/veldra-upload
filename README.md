# Veldra Upload

Client d'upload en masse pour [Veldra](https://veldra.cc) : il publie un dossier
entier de fichiers `.torrent` par l'API officielle du site, avec titre,
catégorie, attributs, description, NFO et captures.

- **Windows et Linux** : exécutables prêts à l'emploi dans les
  [Releases](../../releases), sans rien installer.
- **Prudent par défaut** : sans identification, le client **simule** et
  n'envoie rien. Chaque publication demande une confirmation.
- **Interface « bureau »** (2.0) : écran de démarrage, connexion avec le site
  intégré à droite (connexion automatique possible, sans copier de jeton),
  puis la publication à gauche et un explorateur de fichiers à droite.
  **Ligne de commande** pour les scripts.
- **Mise à jour** depuis GitHub, avec votre accord et vérification SHA-256.
- **Analyse des médias** : MediaInfo (si installé), détection des codecs,
  de la plage dynamique, des pistes audio et des sous-titres ; rapports NFO
  associés automatiquement, y compris sur une Seedbox SFTP.
- **Envoi au client** : détection du dossier de données propre à chaque
  torrent, avec possibilité de choisir un chemin manuellement.
- **Reprise** : un import interrompu reprend là où il s'était arrêté, sans
  publier deux fois.
- Ligne de commande : Python 3.9+ et sa bibliothèque standard uniquement.
  L'interface bureau ajoute Qt pour Python (PySide6), déjà inclus dans les
  exécutables.

---

## Sommaire

1. [Télécharger](#1-télécharger)
2. [Préparer le site et le jeton](#2-préparer-le-site-et-le-jeton)
3. [Configurer](#3-configurer)
4. [Utiliser](#4-utiliser)
5. [Ce que le client envoie](#5-ce-que-le-client-envoie)
6. [Sécurité et fiabilité](#6-sécurité-et-fiabilité)
7. [Rapport et état de reprise](#7-rapport-et-état-de-reprise)
8. [Modifications locales (branche merge/v2.1.11-local)](#8-modifications-locales-branche-mergev211-local-base-v2111)
9. [Depuis les sources](#9-depuis-les-sources)
10. [Mises à jour](#10-mises-à-jour)
11. [Publier une nouvelle version](#11-publier-une-nouvelle-version)

---

## 1. Télécharger

Dans la page **Releases** du dépôt, prenez le fichier de votre système :

| Système | Fichier |
|---|---|
| Windows 10/11 (64 bits) | `veldra-upload-windows-x86_64.exe` |
| Linux (64 bits) | `veldra-upload-linux-x86_64` |

Placez-le dans un dossier de travail avec un `config.json` (copie de
`config.example.json`, aussi fourni dans la Release).

- **Double-clic** : ouvre la fenêtre de prévisualisation.
- **Terminal** : `veldra-upload --help` affiche toutes les options.

Sous Linux, rendez d'abord le fichier exécutable :

```bash
chmod +x veldra-upload-linux-x86_64
./veldra-upload-linux-x86_64 --version
```

> Windows peut afficher « Windows a protégé votre ordinateur » : l'exécutable
> n'est pas signé. Cliquez sur **Informations complémentaires → Exécuter quand
> même**, après avoir vérifié l'empreinte dans `SHA256SUMS.txt` si vous le
> souhaitez (`certutil -hashfile veldra-upload-windows-x86_64.exe SHA256`).

Dans la suite, `veldra-upload` désigne l'exécutable téléchargé (ou
`python3 veldra_upload.py` depuis les sources).

---

## 2. Préparer le site et le jeton

### Côté site

L'envoi par API doit être activé dans le `.env` du site :

```dotenv
API_TORRENT_SUBMISSION=true
```

Sans cela, le site répond `envoi_api_desactive` et rien n'est publié.

### Le jeton

Sur le site : **Réglages → Accès et API → Créer un jeton**.

- cochez la portée **« upload »** : un jeton de lecture seule est refusé ;
- le compte doit avoir le droit de publier (comme pour le formulaire web) ;
- le jeton commence par `atlas_` et n'est affiché qu'une fois : copiez-le ;
- révoquez-le quand l'import est terminé si vous n'en avez plus besoin.

Le client envoie le jeton uniquement dans l'en-tête
`Authorization: Bearer …`, jamais dans l'adresse.

---

## 3. Configurer

```bash
cp config.example.json config.json
```

Renseignez au minimum l'adresse du site. Le jeton peut aller dans
`config.json` (`"token": "atlas_…"`) ou, mieux, dans l'environnement pour ne
jamais l'écrire sur disque :

```bash
# Linux
export VELDRA_API_TOKEN="atlas_..."
```

```bat
:: Windows (invite de commandes)
set VELDRA_API_TOKEN=atlas_...
```

| Variable | Rôle |
|---|---|
| `VELDRA_API_TOKEN` | jeton (prioritaire sur `config.json`) |
| `VELDRA_BASE_URL` | adresse du site, `https://` obligatoire |
| `VELDRA_DEFAULT_CATEGORY` | catégorie par défaut |
| `VELDRA_VISIBILITY` | filtre `all`, `private` ou `public` |

Principales clés de `config.json` :

| Clé | Rôle |
|---|---|
| `base_url` | adresse du site (`https://veldra.cc`) |
| `default_category` | catégorie utilisée si rien d'autre ne correspond |
| `category_rules` | règles « expression régulière sur le titre → catégorie » |
| `attribute_rules` | règles « expression régulière sur le titre → attribut » |
| `description_template` | gabarit de description (`{title}`, `{size}`, `{files}`, `{filename}`) |
| `visibility` | `all`, `private` ou `public` |
| `delay_seconds` | pause entre deux envois (6,5 s par défaut) |
| `timeout_seconds` | délai d'attente d'une réponse (90 s par défaut) |
| `max_retries` | nouvelles tentatives sur erreur serveur ou délai dépassé |
| `max_screenshots` | nombre maximal de captures jointes |
| `data_dir`, `seed_check` | vérification du seed (voir plus bas) |
| `qbittorrent_url`, `qbittorrent_username` | qBittorrent (mot de passe : `VELDRA_QBT_PASSWORD`) |
| `tmdb_mode`, `tmdb_language` | fiches TMDB (clé : `VELDRA_TMDB_KEY` ou `tmdb.key`) |
| `check_updates` | recherche de mise à jour au lancement de la fenêtre (`true`) |
| `team_id`, `is_freeleech`, `is_exclusive`, `show_uploader` | options d'envoi par défaut |

`config.json`, `state.json` et les rapports sont exclus de Git
(`.gitignore`) : ne publiez jamais votre jeton.

---

## 4. Utiliser

### Fenêtre (Windows et Linux)

Double-cliquez sur l'exécutable, ou :

```bash
veldra-upload --gui --dir ./torrents
```

**La fenêtre.** Au premier lancement, Veldra Upload s'ouvre en grande
fenêtre ; il propose ensuite de démarrer en plein écran (modifiable dans
**Paramètres**). Les quatre boutons en haut à gauche : **fermer**,
**réduire**, **agrandir** (la fenêtre reste redimensionnable, avec une taille
minimale) et **plein écran total** (bleu : cache tout le reste, Échap ou F11
pour en sortir).

**Se connecter.** À gauche, collez votre jeton API (portée « Publier des
torrents »). Ou connectez-vous normalement sur le site, affiché à droite :
Veldra Upload propose alors **« Se connecter automatiquement ? »**. Oui : le
site vous demande de confirmer la création d'un jeton limité à la publication,
et ce jeton arrive tout seul dans l'application. Non : vous collez votre jeton.

Le site s'affiche dans un **navigateur privé et isolé** : rien n'est gardé sur
le disque, aucun lien n'existe entre la page et l'application, et Veldra
Upload ne lit **jamais** ce que vous tapez sur le site (mot de passe, code
secret), ni ses cookies. Il lit seulement l'adresse de la page et une balise
publique qui indique si vous êtes connecté. La connexion automatique suit le
principe d'OAuth avec PKCE : le code délivré par le site ne sert qu'une fois,
expire en 2 minutes et n'est utilisable que par l'application qui l'a demandé.

**Le bureau.** À gauche, la publication ; à droite, un explorateur de fichiers
(raccourcis du système, disques, dossier de téléchargement de vos clients
torrent détectés : qBittorrent, Transmission, Deluge…).

1. Dans l'explorateur, ouvrez le dossier de `.torrent` puis **Analyser ce
   dossier** (ou glissez-le sur « Dossier des .torrent »). Rien n'est envoyé.
2. Les lignes rouges sont à corriger : cliquez dessus puis **Corriger** (titre,
   catégorie, attributs, description ; une règle peut être mémorisée).
3. **Réglages de l'analyse** : dossier des données (vérification du seed),
   fiches TMDB, CSV de réglages, type, catégorie imposée, sous-dossiers, limite.
4. **Publier** : une confirmation indique combien de torrents partent, vers
   quel site et avec quel compte. **Arrêter** interrompt le lot proprement.

Clic droit dans l'explorateur : créer un `.torrent`, choisir le dossier des
données, ouvrir dans l'explorateur du système. La barre du bas donne accès au
site (**Site Veldra**), au **Journal** et au menu (paramètres, mise à jour,
déconnexion).

Les lignes rouges ne sont jamais publiées. Le jeton n'est jamais affiché ni
journalisé ; il n'est mémorisé (trousseau du système, DPAPI sous Windows) que
si vous le demandez. Les fichiers déjà publiés sont notés dans `state.json`
(à côté de l'exécutable) et ne sont pas renvoyés.

L'ancienne fenêtre reste disponible : `veldra-upload --gui --classique`.

### Ligne de commande

```bash
# Vérifier le jeton, lister catégories et attributs (id, obligatoires, valeurs)
veldra-upload --list-categories

# Démonstration hors-ligne : aucune connexion, catégories locales
veldra-upload --demo --dir ./torrents

# Simulation (comportement par défaut) : lit les catégories du site, n'envoie rien
veldra-upload --dir ./torrents

# Publication réelle : demande de taper « oui » avant le premier envoi
veldra-upload --dir ./torrents --envoyer

# Publication sans question (tâche planifiée, script)
veldra-upload --dir ./torrents --envoyer --oui

# Vérifier le seed (données dans ~/Téléchargements) avant de publier
veldra-upload --dir ./torrents --donnees ~/Téléchargements --envoyer

# Uniquement les torrents privés, catégorie imposée, piloté par un CSV
veldra-upload --dir ./torrents --private-only --category films --csv lot.csv --envoyer
```

| Option | Rôle |
|---|---|
| `--dir DOSSIER` | dossier à parcourir (sous-dossiers compris) |
| `--file FICHIER` | un `.torrent` précis (répétable) |
| `--envoyer` | publie réellement (sinon : simulation) |
| `--oui` | avec `--envoyer`, confirme d'avance |
| `--dry-run` | simulation explicite (déjà le défaut) |
| `--demo` / `--offline` | aucune connexion au site |
| `--category SLUG` | catégorie (slug ou id) pour tout le lot |
| `--csv FICHIER` | réglages par fichier (voir plus bas) |
| `--visibility MODE` | `all`, `private` ou `public` |
| `--private-only` / `--public-only` | raccourcis du filtre |
| `--limit N` | ne traite que les N premiers fichiers |
| `--delay S` / `--timeout S` | pause entre envois / délai de réponse |
| `--state FICHIER` | état de reprise (`state.json`) |
| `--report FICHIER` | rapport CSV (`upload-report-<date>.csv`) |
| `--force` | renvoie même ce qui figure dans l'état |
| `--donnees DOSSIER` | dossier des données : vérifie le seed avant l'envoi |
| `--verif-seed MODE` | `rapide`, `complet`, `fichiers` ou `off` |
| `--qbittorrent URL` | interface Web de qBittorrent (facultatif) |
| `--tmdb MODE` | fiches TMDB : `off`, `own` (votre clé) ou `site` |
| `--no-recursive` | ignore les sous-dossiers |
| `--gui` | ouvre la fenêtre |
| `--verbose` | détail des réponses d'erreur |
| `--verifier-maj` / `--mise-a-jour` | cherche / installe une nouvelle version |

Codes de sortie : `0` tout va bien, `1` au moins un échec ou un fichier
invalide, `2` erreur de configuration, `3` envoi annulé (pas de confirmation),
`4` compte ou jeton qui ne peut pas encore publier,
`130` interruption.

### Le fichier CSV

Une ligne par `.torrent`, désigné par son nom, son chemin relatif ou son nom
sans extension. Toutes les colonnes sauf `file` sont facultatives.

```csv
file,title,category,description,attributes,team_id,is_freeleech,is_exclusive,show_uploader,tmdb_id,imdb_id,tvdb_id
Documentaire.2024.1080p.torrent,Documentaire (2024) 1080p,films,"Résumé du documentaire, au moins vingt caractères.","qualite:1080p,langue:vf",,,,,,,
```

Exemple complet : [`uploads.example.csv`](uploads.example.csv).

---

## 5. Ce que le client envoie

Pour chaque `.torrent`, le client lit et valide le fichier, applique le
filtre, résout les champs ci-dessous puis envoie `POST /api/v1/torrents`
(`multipart/form-data`). Tout est vérifié **avant** le premier envoi : un
fichier incomplet est ignoré et signalé, jamais publié à moitié.

### Titre

1. colonne `title` du CSV ;
2. nom interne du torrent ;
3. nom du fichier.

### Catégorie

1. `--category` ;
2. colonne `category` du CSV (slug, nom ou id) ;
3. `category_rules` de `config.json` ;
4. `default_category`.

Les identifiants viennent de `/api/v1/categories`. Si aucune catégorie n'est
trouvée, ou si le site indique que le compte ne peut pas publier dans cette
catégorie (`can_upload`), le fichier est ignoré plutôt que publié au hasard.

### Attributs

Certaines catégories exigent des attributs (par exemple la qualité d'un film).
`--list-categories` affiche, pour chaque catégorie, les attributs, s'ils sont
obligatoires, et leurs valeurs possibles.

Sources, cumulées :

1. colonne `attributes` du CSV, valeurs séparées par des virgules ;
2. `attribute_rules` de `config.json`, par exemple :

   ```json
   "attribute_rules": [
     { "pattern": "(?i)\\b1080p\\b", "attribute": "qualite:1080p" },
     { "pattern": "(?i)\\b(2160p|4k)\\b", "attribute": "qualite:2160p" }
   ]
   ```

Chaque valeur s'écrit `groupe:valeur` (`qualite:1080p`), avec le seul nom de
la valeur s'il n'est pas ambigu (`VF`), ou avec son identifiant (`101`). Un
fichier auquel il manque un attribut obligatoire est ignoré avec le message
`attribut obligatoire manquant : …`.

### Description (20 à 20 000 caractères)

1. colonne `description` du CSV ;
2. fichier texte voisin `MonFichier.txt` (s'il fait au moins 20 caractères) ;
3. **fiche du .nfo embarqué** (voir « Fiches NFO » ci-dessous) ;
4. gabarit `description_template`.

Une description du CSV trop courte est **refusée**, pas remplacée en silence :
le fichier est ignoré avec `description trop courte (CSV)`.

### Fiches NFO (films, séries, livres audio, musique)

Quand un **.nfo** décrit le pack, il devient la base de la description envoyée :
`Titre`, `Année`, `Auteur(s)`, `Narrateur(s)`, `ASIN`, `Langue`, `Genres`,
`Durée`, puis le résumé — sans le gabarit « Publication importée… ».
Trois formes sont reconnues : XML Kodi (`<movie>`, `<episode>`, `<book>`…),
rapport MediaInfo en texte, et NFO « scène » m4b (titre centré entre des `───`,
champs `Auteur …… :`, `ASIN :`, `Commentaire :` pour le résumé).

Le .nfo est cherché : à côté du `.torrent`, dans le pack (dossier des
**Données** renseigné, ou dossier d'origine mémorisé à la création), y
compris **sur la seedbox** (`sftp:`) où il est téléchargé à la demande.

Le réseau (iTunes via l'ASIN du NFO, BnF, Open Library) ne complète que les
champs vides (résumé, couverture) et n'est accepté que s'il a **le même ASIN**
que le NFO — un homonyme (ex. « L'Odyssée » d'Homère) est rejeté.
Dans la fenêtre, « Corriger » affiche la fiche trouvée (source, champs) avec un
bouton **« Générer la description depuis la fiche »**.

### Fichiers joints

- **NFO** : `MonFichier.nfo` à côté du `.torrent` ;
- **captures** : `MonFichier.jpg` et ses variantes numérotées
  `MonFichier-1.png`, `MonFichier_2.webp`, `MonFichier (3).jpg`…

Les captures sont associées au torrent **exact** : l'image
`MonFichier.Bonus.jpg` d'un autre torrent du même dossier n'est pas jointe.

### Attributs reconnus automatiquement

Plus besoin d'écrire des règles : une fois connecté, le client connaît les
attributs de chaque catégorie du site (qualité, source, codecs, langues…) et
choisit lui-même les valeurs qui correspondent, à partir de :

1. **MediaInfo**, si le programme `mediainfo` est installé et que le dossier
   des **Données** est renseigné : résolution réelle, codecs, langues des
   pistes, HDR ;
2. le **nom de la release** (1080p, WEB-DL, x265, MULTI, VFF…) ;
3. le **NFO** posé à côté du .torrent.

Un « WEB » sans précision va dans la valeur « WEB (non précisé) » si le site
la propose. La colonne **Attributs** du tableau montre ce qui a été choisi et
d'où ça vient (`auto, nom`, `auto, MediaInfo`…).

### Corriger dans la fenêtre (sans CSV ni JSON)

**Double-cliquez sur une ligne** pour corriger le titre, la catégorie, les
attributs et la description. Les corrections sont gardées (par `info_hash`)
d'une session à l'autre. Cochez « Appliquer ces attributs à l'avenir aux
titres contenant… » pour que le client apprenne une règle. **Exporter le CSV**
inclut la colonne `attributes`.

### Créer les .torrent

**Fichier → Créer des .torrent…** (ou le bouton du même nom) : choisissez un
fichier ou un dossier, ou cochez « un .torrent pour chaque élément du
dossier ». Le torrent est privé par défaut et reçoit l'adresse d'annonce de
votre compte (jamais affichée). La taille des pièces est choisie
automatiquement. Le client propose ensuite d'analyser les .torrent créés, avec
le bon dossier des données pour la vérification du seed. En ligne de
commande : `veldra-upload --creer CHEMIN --dir DOSSIER_DES_TORRENTS`.

### Mémorisation

La fenêtre retient les derniers dossiers et réglages. Cochez **Mémoriser le
jeton** et **Se connecter automatiquement au démarrage** pour ne plus rien
ressaisir. Le jeton et la clé TMDB ne sont jamais écrits en clair dans les
préférences :

| Système | Où est gardé le jeton |
|---|---|
| Windows | chiffré par Windows (DPAPI), lié à votre session |
| Linux | trousseau du système (`secret-tool`) s'il est installé, sinon un fichier lisible par vous seul |

Préférences : `%APPDATA%\VeldraUpload` (Windows) ou `~/.config/veldra-upload`
(Linux).

### Torrents hybrides v1/v2

Les fichiers de remplissage (`.pad/…`, attribut `p`) ne sont plus signalés
comme absents : ils sont traités comme des zéros lors de la vérification des
pièces.

### Fiches TMDB (affiche, description, identifiants)

Trois choix (champ **TMDB** de la fenêtre, `--tmdb`, ou `tmdb_mode`) :

| Mode | Ce qui se passe |
|---|---|
| `off` — Pas de fiche TMDB | rien n'est cherché |
| `own` — Ma clé TMDB | le client cherche lui-même le film ou la série avec **votre** clé TMDB, remplit la description (résumé, genres, sortie, note), `tmdb_id`, `imdb_id`, `tvdb_id`, puis le site ajoute l'affiche, l'image de fond et les genres |
| `site` — Le site interroge TMDB | le site cherche la fiche avec **sa** clé (jamais visible) et remplit description, identifiants, genres, affiche et image de fond |

- La clé personnelle est gratuite (themoviedb.org → Paramètres → API). Elle
  reste masquée ; elle peut être mémorisée dans `tmdb.key` à côté du
  programme (lisible par vous seul) ou fournie par `VELDRA_TMDB_KEY`.
- Le mode `site` est **plus long** : chaque torrent est interrogé un par un
  (300 fiches par heure et par compte au maximum).
- Ce que vous fournissez n'est jamais remplacé : une description du CSV ou
  d'un `.txt`, ou un `tmdb_id` du CSV, restent prioritaires. Le titre n'est
  jamais modifié.
- Si aucune fiche n'est trouvée, le torrent part avec la description
  automatique.
- Seules les catégories de films, séries, animation, documentaires,
  émissions et spectacles sont concernées (`tmdb_categories`).

### Vérification du seed

Un torrent que personne ne partage est refusé ou reste en attente sur le
site. Avant l'envoi, le tracker ne connaît pas encore le torrent : le client
vérifie donc **sur votre machine** que vous pouvez le partager, et n'envoie
pas un torrent qui échoue (`pas en seed : …` dans le rapport).

1. **Données présentes** : indiquez le dossier où votre client BitTorrent
   range les téléchargements (`--donnees DOSSIER`, `data_dir`, ou le champ
   **Données** de la fenêtre). Le client vérifie que chaque fichier existe
   avec la bonne taille, puis compare les pièces à leurs empreintes SHA-1 :

   | Mode (`--verif-seed`, `seed_check`) | Contrôle |
   |---|---|
   | `rapide` (défaut) | tailles + 8 pièces réparties sur tout le contenu |
   | `complet` | tailles + toutes les pièces (long pour de gros fichiers) |
   | `fichiers` | tailles seulement |
   | `off` | aucun |

2. **qBittorrent** (facultatif) : avec `qbittorrent_url` (et
   `qbittorrent_username`, mot de passe dans `VELDRA_QBT_PASSWORD`), le client
   demande à l'interface Web de qBittorrent si le torrent est chargé, complet
   et en partage (pas en pause). http n'est accepté que sur la machine ou le
   réseau local.

Après l'envoi, le client demande au site combien de seeders voit le tracker
pour chaque torrent publié (`seeders_check_after_upload`). Le tracker ne vous
voit qu'une fois le `.torrent` **téléchargé depuis le site** ajouté à votre
client : un 0 juste après l'envoi signifie qu'il reste cette étape.

Sans dossier des données ni qBittorrent, rien n'est vérifié : la
confirmation d'envoi le signale.

### Filtre privé / public

| Mode | Ce qui passe |
|---|---|
| `all` (défaut) | tous les torrents valides |
| `private` | ceux dont le bloc `info` contient `private: 1` |
| `public` | tous les autres, y compris les torrents sans tracker |

### Validation du format

Chaque fichier est décodé localement avec les règles du format BitTorrent et
les limites du site : bencode strict, 2 Mio maximum, bloc `info` complet,
`pieces` cohérent avec la taille, chemins sûrs, 20 000 fichiers au plus. Un
fichier invalide est signalé (`⚠ format torrent invalide : …`, ligne rouge
dans la fenêtre, statut `invalid` dans le rapport) et n'est jamais envoyé.

---

## 6. Sécurité et fiabilité

- **https obligatoire** : le client refuse une adresse en `http://` (seul
  `http://localhost` est accepté, pour le développement). Il refuse aussi de
  suivre une redirection, qui pourrait renvoyer le jeton vers une autre adresse.
- **Confirmation** : rien n'est publié sans `--envoyer`, et `--envoyer`
  demande de taper `oui`, sauf avec `--oui`. Sans terminal interactif et sans
  `--oui`, l'envoi est refusé.
- **Délai dépassé** : un serveur trop lent ne fait pas planter le client.
  L'envoi est retenté, puis marqué `uncertain` (« a peut-être abouti ») ; le
  lot continue et le rapport est conservé.
- **Erreur serveur puis doublon** : si une tentative reçoit une erreur `5xx`
  (ou n'a pas de réponse) et que la suivante reçoit `torrent_en_double`, le
  premier envoi a très probablement été enregistré. Le fichier est compté
  `probablement publié`, pas comme un doublon préexistant.
- **Limite de débit** : le site accepte 10 publications par minute et par
  jeton (chaque tentative compte, doublons compris) et 120 requêtes par minute.
  La pause par défaut (6,5 s) reste en dessous. Un `429` est attendu le temps
  indiqué par le site, puis retenté.
- **Envoi déjà fait par ce compte** : si le site répond que le torrent existe
  déjà et qu'il appartient au compte du jeton, l'envoi est compté comme réussi.
- **Grade du compte** : à la connexion, le client lit le grade et les droits
  du jeton (`/api/v1/moi`). Un compte « Nouveau membre » ne peut pas encore
  publier : le client l'annonce (« Attention, vous êtes nouveau… il faut
  attendre encore X heures ») et bloque l'envoi. Il en va de même pour un
  compte restreint ou un jeton sans la portée « upload ». Si le site refuse
  malgré tout pendant le lot, le lot s'arrête au premier refus.
- **Erreurs lisibles** : jeton invalide, portée « upload » absente, droit de
  publication manquant, API désactivée, champs refusés… sont expliqués en
  clair.

---

## 7. Rapport et état de reprise

### Rapport CSV

Écrit **au fil de l'eau** : même après une interruption, il contient tous les
fichiers déjà traités.

| Statut | Signification |
|---|---|
| `active` | publié et en ligne |
| `pending` | envoyé, en attente de validation par l'équipe |
| `probable` | doublon reçu après une erreur serveur : probablement publié par cet envoi |
| `uncertain` | pas de réponse exploitable : vérifiez sur le site |
| `duplicate` | ce torrent existait déjà sur le site (publié par un autre compte) |
| `dry-run` | simulation : aurait été envoyé |
| `filtered` | exclu par le filtre privé/public |
| `invalid` | format torrent invalide |
| `skipped` | catégorie, attribut ou description manquant, ou déjà traité |
| `failed` | erreur réseau, HTTP ou de lecture |

### État de reprise (`state.json`)

Chaque torrent traité y est noté par son `info_hash`. Au lancement suivant,
il est ignoré, y compris les envois `uncertain` : vérifiez-les sur le site,
puis relancez avec `--force` si nécessaire.

Le fichier est écrit de façon **atomique** (fichier temporaire puis
remplacement) : une coupure ne le laisse jamais à moitié écrit. S'il est
illisible, le client s'arrête au lieu de tout renvoyer.

Un torrent publié en `pending` doit être mis en seed par le compte qui l'a
envoyé pour que l'équipe puisse le valider.

---

## 8. Modifications locales (branche `merge/v2.1.11-local`, base v2.1.11)

Cette branche ajoute, par rapport à la v2.1.11 amont :

### Fiches de présentation depuis le .nfo embarqué (nouveau module `veldra_meta.py`)

- Le **.nfo du pack** devient la base de la description envoyée : `Titre`, `Année`, `Auteur(s)`, `Narrateur(s)`, `ASIN`, `Langue`, `Genres`, `Durée`, puis le résumé — sans le gabarit « Publication importée… » ni le bloc « ## Données techniques » (le rapport reste insérable à la main).
- Trois formes reconnues : **XML Kodi** (`<movie>`, `<episode>`, `<book>`…), **rapport MediaInfo** en texte, et **NFO « scène » m4b** (titre centré entre des `───`, champs `Auteur …… :`, `Narrateur …… :`, `ASIN :`, `Commentaire :` pour le résumé, durée déduite des chapitres `[hh:mm]`).
- Encodages gérés : UTF-8 (BOM ou non), **UTF-16** avec ou sans BOM (Notepad), cp437 en dernier recours.
- **Recherche du .nfo** : à côté du `.torrent`, dans le pack, dans le **dossier des Données** (champ désormais visible sous le dossier des .torrent, local **ou** `sftp:`), et dans le **dossier d'origine mémorisé à la création** (`create_origins`, indexé par info_hash). Sur la seedbox, le .nfo est téléchargé à la demande (`remote_nfo_fetcher`) dans un temporaire local.
- **Garde-fou anti-homonyme** : avec un ASIN dans le NFO, un résultat réseau (iTunes/BnF/Open Library) n'est accepté que s'il a **le même ASIN** (ou un titre normalisé compatible ≥ 50 % de mots communs pour BnF). Le résumé du NFO n'est jamais remplacé.
- `metadata.json` (m4b-tool) est **supprimé** : redondant avec le .nfo.
- Dans la fenêtre, « Corriger » affiche la fiche trouvée (source, champs, résumé) avec **« Générer la description depuis la fiche »**.

### Seedbox (SFTP) dans la fenêtre bureau

- Bouton **Seedbox…** à côté de « Choisir… » pour scanner un dossier de .torrent distant (`sftp:/…`).
- **Watchdog 15 s** : si la session SFTP tombe (inactivité serveur), un bouton pulsant « Seedbox » apparaît dans la barre des tâches ; un clic reconnecte avec le mot de passe mémorisé + empreinte vérifiée.
- Champ **Dossier des données** visible directement sous le dossier des .torrent (Choisir… / Seedbox…), mémorisé dans les préférences.

### Création des .torrent

- **Dossier par défaut** dans Paramètres → « Création des .torrent » (local ou `sftp:`), pré-rempli dans la fenêtre « Créer » avec mention « chemin par défaut des Paramètres », modifiable à chaque création (bouton Seedbox… aussi ajouté là).
- À chaque création, le **dossier source est mémorisé** (`create_origins` dans `preferences.json`, par info_hash) pour retrouver le .nfo au scan.

### Titre et catégorie automatiques

- Le **titre publié = nommage scène** : nom du fichier principal du pack (vidéo ou audio) sans extension — ex. `A.F.Tognoni.Gamma.212.T01.Separation.2024.FRENCH.M4B.128kbps-HellTrucker`.
- Catégorie auto : un pack à ≥ 90 % de fichiers audio (.m4b/.mp3/.flac/…) retombe en `livres-bd` ; `m4b`/`audiobook`/`audio` reconnus dans les règles de catégorie ; `m4b` ajouté aux attributs auto (Format/Type).

### Performance

- Analyse en **parallèle (4 workers)** avec ordre des lignes préservé.
- **0 appel réseau** quand le .nfo a déjà un résumé ; sinon 1 seul appel (ASIN iTunes), la cascade BnF/Open Library n'étant tentée que si le champ visé reste vide.
- Le .nfo est lu **une seule fois** par torrent (cache `nfo_text` sur l'item).

### Build

- `veldra_meta` ajouté aux `hiddenimports` de `packaging/veldra-upload.spec` (indispensable pour l'exe PyInstaller).

---

## 9. Depuis les sources

Python 3.9 ou plus récent pour la ligne de commande et la fenêtre classique
(Tkinter : inclus sous Windows ; sous Linux `sudo apt install python3-tk`).
L'interface bureau demande Python 3.10+ et Qt pour Python :

```bash
python3 -m pip install -r requirements-bureau.txt
python3 veldra_upload.py --help
python3 veldra_upload.py --gui          # bureau (sinon, repli sur la fenêtre classique)
python3 -m unittest discover -s tests -v
```

Construire l'exécutable comme la CI : `pyinstaller --noconfirm packaging/veldra-upload.spec`.

Lanceurs de la fenêtre : `lancer-windows.bat`, `lancer-linux.sh`,
`lancer-macos.command`.

---

## 10. Mises à jour

Le logiciel se met à jour depuis les Releases GitHub de ce dépôt :

- au lancement, la fenêtre regarde si une version plus récente est publiée
  (désactivable avec `"check_updates": false` dans `config.json`) ; le menu
  menu Veldra (en bas à gauche) **→ Rechercher une mise à jour** le fait à la
  demande ; la version de votre système (Windows ou Linux) est choisie
  automatiquement ;
- en ligne de commande : `veldra-upload --verifier-maj`, puis
  `veldra-upload --mise-a-jour` pour installer.

Rien n'est téléchargé ni remplacé sans votre accord. Le téléchargement se fait
en https, uniquement depuis GitHub, et l'empreinte SHA-256 du fichier est
comparée à `SHA256SUMS.txt` de la Release : si elle ne correspond pas, le
fichier est supprimé et rien n'est remplacé. L'ancien exécutable est gardé
(`.old`) jusqu'au lancement suivant. Depuis les sources, le client indique
seulement la nouvelle version à télécharger.

## 11. Publier une nouvelle version

1. Mettre à jour `__version__` dans `veldra_upload.py`.
2. Créer et pousser le tag correspondant :

   ```bash
   git tag v1.8.0
   git push origin v1.8.0
   ```

GitHub Actions lance les tests sous Windows et Linux, construit les deux
exécutables avec PyInstaller et les publie dans une Release, avec
`config.example.json`, `uploads.example.csv` et `SHA256SUMS.txt`.

---

## Licence

GNU GPL v3, comme le site Veldra. Voir [`LICENSE`](LICENSE).
