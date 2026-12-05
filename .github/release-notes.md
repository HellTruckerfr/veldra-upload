## Veldra Upload 2.1.3

- Vérification des données avant publication.
- Contrôle du seed du compte auprès de Veldra tous les trois torrents et en fin de lot, lorsque le serveur expose cette vérification. Une réponse indisponible ou une annonce encore absente déclenche un avertissement.
- Rythme d’envoi adaptatif : accélération progressive, ralentissement sur HTTP 429 et prise en compte de Retry-After.
- Arrêt du lot après épuisement des tentatives sur quota, avec conservation du rapport et de l’état de reprise.