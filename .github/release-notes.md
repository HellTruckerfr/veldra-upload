## Veldra Upload 2.1.6 — 6 décembre 2026

### Analyse des médias
- Correction des correspondances AVC/x264/H.264, HEVC/x265 et AC3/Dolby Digital avec les attributs Veldra.
- Détection SDR, HDR10, HDR10+ et HLG ; séparation des métadonnées audio et des sous-titres.
- Conservation des codecs audio multiples et détection de l’absence de pistes de sous-titres intégrées.
- Meilleure reconnaissance des saisons complètes lorsque TMDB confirme le nombre d’épisodes ; conservation du choix manuel en cas d’incertitude.

### Dossiers et Seedbox
- Synchronisation des dossiers d’analyse et de données, avec possibilité de les définir séparément.
- Détermination automatique du dossier parent de chaque torrent selon sa structure et la taille des fichiers présents, localement ou sur SFTP.
- Les films isolés, les dossiers et les lots mixtes peuvent utiliser des dossiers d’envoi distincts ; choix manuel toujours disponible.
- Le dossier d’un ancien envoi n'est plus mémorisé avec la connexion au client BitTorrent.

### NFO et nommage
- Création et sauvegarde des NFO dans le dossier d’origine, y compris sur la Seedbox.
- Détection de rapports techniques associés aux fichiers et insertion dans la description.
- Détection de la catégorie et proposition du titre à partir du véritable fichier vidéo lorsque le nom du torrent est trop court.
- Harmonisation de `TRUEFRENCH` en `VFF` dans les titres proposés, sans renommer les fichiers ni modifier leur infohash.

### Fiabilité
- Moteur WebView2 conservé, vérifications de données et protections existantes maintenues.
- Nouveaux tests de régression pour MediaInfo, les saisons, les rapports techniques et les dossiers d’envoi.
