## Veldra Upload 2.1.11

- **Renommage des vidéos d’une seedbox.** Le bouton « Renommer les vidéos… » fonctionne maintenant sur un dossier distant : une fenêtre liste les noms proposés, que vous corrigez ligne par ligne avant d’appliquer. Les propositions sont calculées à partir du nom actuel du fichier, sans rien deviner : ce qui manque (année, source, résolution) est signalé et reste à compléter à la main.
- **Aucun écrasement possible.** L’extension ne peut pas changer, les noms interdits par Windows sont refusés, et un nom en double ou déjà pris dans le dossier bloque toute l’opération avant le moindre renommage.
- **Le refus du bouton est expliqué.** Quand le renommage n’est pas possible, le motif est affiché sur place : dossier non choisi, ou fichier seul au lieu d’un dossier entier. Auparavant le message n’apparaissait qu’en haut de la page, et le bouton semblait sans effet.
- Pour un dossier de votre PC, le renommage continue de passer par l’assistant Windows existant, plus complet (TMDB, caractéristiques techniques lues dans le fichier).

## Veldra Upload 2.1.11 — propositions locales (branche `merge/v2.1.11-local`)

- **Fiches de présentation depuis le .nfo embarqué** (`veldra_meta.py`, nouveau). Le .nfo du pack — Kodi XML, rapport MediaInfo, ou NFO « scène » m4b (titre centré, `Auteur … :`, `ASIN :`, `Commentaire :`) — devient la **base** de la description envoyée : `Titre`, `Année`, `Auteur(s)`, `Narrateur(s)`, `ASIN`, `Langue`, `Genres`, `Durée`, puis le résumé. Le réseau (iTunes via ASIN, BnF, Open Library) ne complète que les champs vides, et n’est accepté que s’il a **le même ASIN** que le NFO (garde-fou anti-homonyme : « L’Odyssée de l’espace » ne récupère plus le résumé d’Homère). `metadata.json` est supprimé : redondant avec le .nfo.
- **.nfo retrouvé partout.** Cherché à côté du .torrent, dans le pack, dans le **dossier des données** (champ désormais visible sous le dossier des .torrent, local ou `sftp:`), et dans le **dossier d’origine mémorisé à la création** (`create_origins`, par info_hash). Sur la seedbox, le .nfo est téléchargé à la demande (`remote_nfo_fetcher`) sans rien déplacer.
- **Titre = nommage scène.** Le titre publié est le nom du fichier principal du pack sans extension (ex. `A.F.Tognoni.Gamma.212.T01…-HellTrucker`), pas le nom interne du .torrent.
- **Catégorie automatique des livres audio.** Un pack à ≥ 90 % de fichiers audio (.m4b/.mp3/…) retombe en `livres-bd` ; `m4b` détecté comme attribut Format/Type.
- **Seedbox : scan de dossier distant + reconnexion en un clic.** Bouton « Seedbox… » pour choisir le dossier des .torrent en `sftp:` ; watchdog toutes les 15 s qui affiche un bouton pulsant « Seedbox » dans la barre des tâches quand la session SFTP est tombée (inactivité), clic = reconnexion avec le mot de passe mémorisé.
- **Dossier de création par défaut.** Paramètres → « Création des .torrent » : dossier pré-rempli dans la fenêtre « Créer » (modifiable à chaque fois, local ou seedbox), avec mention « chemin par défaut ».
- **Description envoyée = fiche seule.** Plus de gabarit « Publication importée… » ni de bloc « ## Données techniques » quand une fiche existe (le rapport reste insérable à la main).
- **Performance.** Analyse en parallèle (4 workers, ordre préservé) ; aucun appel réseau quand le .nfo a déjà un résumé ; .nfo lu une seule fois par torrent (cache `nfo_text`).
- **Build.** `veldra_meta` ajouté aux `hiddenimports` du spec PyInstaller.
