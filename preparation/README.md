# Veldra Local pour Windows

Prototype indépendant pour préparer un lot BitTorrent sur les fichiers que vous êtes autorisé à partager.

## Démarrage

1. Extrayez entièrement l’archive dans un dossier Windows. L’édition portable inclut Node.js 24 LTS pour Windows 64 bits (x64) et fonctionne sans installation. La version source seule utilise Node.js 22 ou plus récent s’il est déjà installé.
2. Double-cliquez sur `Lancer.cmd`. Si le navigateur ne s’ouvre pas, copiez l’adresse complète affichée dans la fenêtre de commande. Laissez cette fenêtre ouverte pendant votre travail.
3. Cliquez sur **Parcourir…** pour choisir un dossier dans la page. Pour changer de lecteur, saisissez son chemin (par exemple `D:\`) et cliquez sur **Ouvrir**. Vous pouvez aussi coller le chemin directement dans le champ principal. Cliquez ensuite sur **Analyser**. Chaque sous-dossier immédiat est une release multifichier. Chaque fichier de données à la racine est une release monofichier. Les `.torrent` sont recherchés récursivement et exclus des données à partager.
4. Modifiez le titre, la catégorie et la description. Pour choisir les catégories par leur nom, enregistrez le formulaire de publication Veldra en HTML dans votre navigateur, puis importez-le dans **Catégories Veldra**. Vous pouvez appliquer une catégorie aux fiches sans catégorie. Lorsqu’une fiche OMDb ou TMDB est confirmée, le prototype peut aussi remplir une catégorie vide d’après le type film ou série. Le prototype mémorise uniquement les noms et identifiants importés. Le contrôle local signale les titres et info-hash en double, les champs manquants et les torrents absents, invalides ou non associés. Le nom sur disque reste celui utilisé pour le seed.
5. Dans **Paramètres du lot**, renseignez l’URL d’annonce et confirmez votre droit de partage pour créer des torrents privés v1. Vous pouvez traiter une release à la fois ou cocher plusieurs releases. Pour un essai à blanc, utilisez `https://tracker.example.invalid/announce`. L’outil ne contacte pas le tracker. Pour rechercher un synopsis, saisissez votre clé personnelle OMDb ou TMDB v3 dans la même section, puis utilisez le bouton correspondant dans la fiche. Pour mémoriser une clé ou l’URL d’annonce, cochez la case correspondante et cliquez sur **Enregistrer les préférences**. Windows chiffre ces valeurs pour votre compte. Décochez la case et enregistrez pour effacer une valeur mémorisée.
6. Par défaut, les nouveaux torrents sont enregistrés dans le sous-dossier `.veldra-torrents` du dossier analysé, sur le PC ou sur la seedbox. L’analyse suivante les retrouve et les associe aux fichiers correspondants. Si un **Dossier Windows des fichiers .torrent** est renseigné, il est utilisé à la place et reste mémorisé. Effacez ce champ pour enregistrer à côté des releases. Le nom du média est conservé, avec un numéro si nécessaire. Si l’écriture échoue, utilisez **Exporter le .torrent**. Un `.torrent` peut contenir la clé incluse dans l’URL d’annonce.

## Remettre en seed des données existantes

### Connexion directe à la seedbox

1. Ouvrez **Connexion à une seedbox (SFTP)** et renseignez le serveur, le port et les identifiants utilisés dans FileZilla. Le port par défaut est 22. Pour les retrouver au prochain lancement, cochez **Mémoriser cette connexion et le dernier dossier analysé**. Le profil est chiffré par Windows pour votre compte.
2. Cliquez sur **Connecter**, vérifiez l’empreinte affichée auprès de l’hébergeur ou dans FileZilla, puis confirmez. Le mot de passe est envoyé à la seedbox après cette vérification.
3. Cliquez sur **Parcourir…** et choisissez le dossier distant, puis **Analyser**. Cliquez sur **Déconnecter la seedbox** pour revenir aux fichiers du PC. Exportez les torrents et le lot en cours avant de changer de source.
4. Au prochain lancement, cliquez sur **Utiliser la connexion mémorisée** pour retrouver le dernier dossier analysé. Le bouton **Effacer la connexion mémorisée** supprime le profil chiffré et son chemin.

Le prototype lit les médias par SFTP pour calculer ou vérifier les empreintes, sans sauvegarder de copie locale des médias. La génération prend le temps nécessaire au transfert des données. Pour ruTorrent, utilisez le chemin affiché si rTorrent voit la même arborescence. Sinon, indiquez dans l’aperçu le chemin vu par rTorrent.

Pendant le calcul des pièces, le bouton **Annuler** se trouve sous la barre d’avancement. Dans un lot, il arrête le calcul en cours et les suivants. Les torrents déjà terminés restent disponibles.

Vous pouvez aussi utiliser un lecteur monté sous Windows (par exemple `Z:\media\Movies`) ou un partage Windows (`\\serveur\partage\dossier`).

## Données techniques vidéo

Dans une fiche vidéo, ouvrez **Données techniques**, sélectionnez le fichier et cliquez sur **Ajouter les données à la description**. Le rapport détaille le conteneur, la durée, la résolution, le codec, les débits disponibles et les pistes audio et sous-titres. La provenance Blu-ray ou WEB est présentée comme une indication du nom de fichier ou comme un champ à renseigner. Le synopsis existant reste dans la description.

Après l’import du formulaire Veldra complet, l’analyse propose aussi les détails qui correspondent aux options du site, comme la résolution, les codecs et certains sous-titres. Une fiche TMDB ou OMDb confirmée peut proposer **Films** ou **Séries** et les genres correspondants. Les sélections manuelles sont conservées.

Si le nom précise WEB-DL, WEBRip ou une autre source reconnue, le menu **Source** est présélectionné avec un avis **À vérifier**. Confirmez la proposition dans la fiche ou choisissez une autre option. Si vous connaissez la provenance commune des releases, choisissez **Source du lot** puis **Confirmer pour ce dossier** dans **Catégories Veldra**. Ce choix complète les fiches sans source du dossier analysé et est réinitialisé à chaque analyse. Un nom indiquant seulement `WEB` reste ambigu jusqu’à votre confirmation.

L’analyse utilise `ffprobe`, fourni par FFmpeg et exécuté sur votre PC Windows. Veldra Local le détecte au démarrage et affiche une option d’installation avec WinGet s’il manque. Pour une seedbox, le prototype lit les portions du fichier demandées par `ffprobe` via la connexion SFTP. Aucune installation ni commande SSH supplémentaire sur la seedbox n’est nécessaire. Aucun fichier vidéo n’est enregistré sur le PC.

Les cases à côté du scan permettent d’analyser automatiquement la plus grosse vidéo de chaque release et de rechercher un synopsis. Avec une clé TMDB ou OMDb disponible, l’application ajoute les descriptions correspondant à un titre et une année sans ambiguïté. Pour les autres résultats, utilisez les boutons de recherche dans la fiche. Une fois la vidéo analysée, **Télécharger le .nfo**, dans **Données techniques**, exporte le rapport en UTF-8. Joignez-le au champ **Fichier .nfo** sur Veldra.

- **qBittorrent**. Ajoutez le `.torrent` à l’arrêt, choisissez le dossier de données affiché par le prototype et conservez la disposition originale. Vérifiez que les paramètres de catégorie ou de dossier temporaire ne redirigent pas le contenu. Lancez une vérification forcée et démarrez à 100 %. [Options de qBittorrent](https://github.com/qbittorrent/qBittorrent/wiki/Explanation-of-Options-in-qBittorrent/3f44e14d729ad1b2af4fb5a66194d9118ff809cf)
- **ruTorrent**. Ajoutez le `.torrent` à l’arrêt et renseignez le dossier de données vu par rTorrent. Si rTorrent est sur une autre machine, renseignez son chemin dans l’aperçu pour le conserver dans le JSON. Les mêmes fichiers doivent déjà exister à cet emplacement. Lancez la vérification dans le client et démarrez à 100 %.

Le dossier de données affiché est le parent du fichier ou du dossier nommé dans le torrent. Le contrôle local compare les empreintes des pièces. Il prend en charge les torrents comportant des données v1 et une arborescence compatible Windows. Les emplacements ambigus sont signalés. L’ajout aux clients est manuel.

## Vérification du dépôt Veldra

Au commit `f3709f5e6aaaa3aa81acbc09480b88817bf61ba9`, le formulaire authentifié `GET /upload` soumet un fichier et un jeton CSRF en multipart à `POST /upload/stocker`. Le contrôleur valide la saisie et appelle le service de publication. Les routes de l’API v1 permettent notamment la consultation et le téléchargement. La recherche dans le dépôt n’a révélé aucune route API de publication. [Routes web](https://github.com/Veldra-opensource/veldra/blob/f3709f5e6aaaa3aa81acbc09480b88817bf61ba9/routes/web.php#L320) · [Formulaire](https://github.com/Veldra-opensource/veldra/blob/f3709f5e6aaaa3aa81acbc09480b88817bf61ba9/views/torrents/upload.php#L88) · [Contrôleur](https://github.com/Veldra-opensource/veldra/blob/f3709f5e6aaaa3aa81acbc09480b88817bf61ba9/app/Controllers/Torrent/UploadController.php#L331) · [Routes API](https://github.com/Veldra-opensource/veldra/blob/f3709f5e6aaaa3aa81acbc09480b88817bf61ba9/routes/api.php#L23)

Importez le formulaire HTML complet pour retrouver les options de source, de résolution, de langue et les autres détails associés à chaque catégorie. Le prototype signale les détails obligatoires manquants et inclut les identifiants sélectionnés dans le JSON du lot. Le serveur applique ses propres contrôles de droits, de catégorie et de doublons déjà publiés.

## Envoyer les fiches cochées

Vérifiez les données du torrent et complétez la fiche, puis cochez **Inclure dans l’envoi Veldra**. Dans **Lot de releases → Envoi vers Veldra**, choisissez l’instance, saisissez son jeton API personnel et cliquez sur **Envoyer les fiches cochées**. Confirmez la destination et le nombre de fiches. **Mémoriser le jeton** le conserve, chiffré, dans votre compte Windows. Chaque destination a son propre jeton. Utilisez **Oublier le jeton** pour effacer la copie locale.

L’application envoie les fiches une par une avec le torrent privé, la description, la catégorie, les détails, les identifiants et le NFO généré, s’il est disponible. Chaque fiche affiche le résultat retourné par Veldra. Utilisez **Veldra TEST sur ce PC** pour les fichiers fictifs. L’instance de production doit avoir activé son API de publication.

La génération suit les spécifications BitTorrent v1 et de l’indicateur privé. [BEP 3](https://www.bittorrent.org/beps/bep_0003.html) · [BEP 27](https://www.bittorrent.org/beps/bep_0027.html)
