## Veldra Upload 2.1.11

- **Renommage des vidéos d’une seedbox.** Le bouton « Renommer les vidéos… » fonctionne maintenant sur un dossier distant : une fenêtre liste les noms proposés, que vous corrigez ligne par ligne avant d’appliquer. Les propositions sont calculées à partir du nom actuel du fichier, sans rien deviner : ce qui manque (année, source, résolution) est signalé et reste à compléter à la main.
- **Aucun écrasement possible.** L’extension ne peut pas changer, les noms interdits par Windows sont refusés, et un nom en double ou déjà pris dans le dossier bloque toute l’opération avant le moindre renommage.
- **Le refus du bouton est expliqué.** Quand le renommage n’est pas possible, le motif est affiché sur place : dossier non choisi, ou fichier seul au lieu d’un dossier entier. Auparavant le message n’apparaissait qu’en haut de la page, et le bouton semblait sans effet.
- Pour un dossier de votre PC, le renommage continue de passer par l’assistant Windows existant, plus complet (TMDB, caractéristiques techniques lues dans le fichier).
