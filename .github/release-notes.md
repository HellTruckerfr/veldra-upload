## Veldra Upload 2.1.7 — 6 décembre 2026

### Analyse et métadonnées
- Recherche TMDB par titre exact, année et type d’œuvre : une correspondance ambiguë n’est plus sélectionnée automatiquement.
- Vérification des épisodes réellement présents, y compris la numérotation absolue des anime (E001 à E153), pour reconnaître les saisons et séries complètes.
- Analyse renforcée des packs et des informations techniques des fichiers vidéo ; récupération des groupes de release depuis les noms de fichiers.

### Création et aperçu des torrents
- Inventaire et aperçu des fichiers inclus avant création et publication, y compris les sous-dossiers de la seedbox.
- Annulation de la création locale, SFTP et ruTorrent ; gestion de la fermeture pendant une opération.
- Exclusion des fichiers .torrent, temporaires et NFO lors de la création ; protection contre les résultats incomplets.

### Fiabilité
- Détection des dossiers de données et rapports techniques améliorée, sans modifier le contenu des médias.
- Nouveaux tests de régression sur les séries, les attributs, l’explorateur et les opérations seedbox.
- Mise à jour automatique depuis GitHub avec vérification SHA-256.
