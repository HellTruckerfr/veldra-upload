## Veldra Upload 2.1.0

Intègre l'édition de test de sect0r4 :

- Nouvelle fenêtre « Outils avancés » (bouton dans la barre des tâches du bureau) : seedbox SFTP avec contrôle de l'empreinte SSH, ruTorrent, envoi groupé au client BitTorrent, création de torrents et de NFO, thèmes clair et sombre.
- Découpage automatique des packs de séries (épisode, saison, intégrale), confirmé par TMDB lorsque c'est possible.
- Annulation de l'analyse et de la vérification du seed, y compris via SFTP.
- Mise à jour intégrée plus stricte (fichiers limités aux Releases de ce dépôt).

## Téléchargement

| Système | Fichier |
|---|---|
| Windows 10/11 (64 bits) | `veldra-upload-windows-x86_64.exe` |
| Linux (64 bits) | `veldra-upload-linux-x86_64` |

Aucune installation : téléchargez le fichier, placez à côté un `config.json`
(copie de `config.example.json`), puis :

- **double-clic** : ouvre Veldra Upload (écran de connexion avec le site
  intégré, puis le bureau : publication à gauche, explorateur à droite) ;
- **en ligne de commande** : `veldra-upload --dir DOSSIER` simule, `--envoyer`
  publie après confirmation.

Sous Linux, rendez le fichier exécutable : `chmod +x veldra-upload-linux-x86_64`.

Les empreintes SHA-256 sont dans `SHA256SUMS.txt`.

Voir le README du dépôt pour le mode d'emploi complet.
