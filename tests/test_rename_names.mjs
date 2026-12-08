import assert from 'node:assert/strict';
import { conflicts, missingFields, parseRelease, proposeName, safeTitle, validateTargetName } from '../preparation/rename.mjs';

// Film : l'année sépare le titre des étiquettes techniques.
const film = parseRelease('Le.Grand.Bleu.1988.MULTi.1080p.BluRay.x264-TEAM.mkv');
assert.equal(film.kind, 'movie');
assert.equal(film.title, 'Le.Grand.Bleu');
assert.equal(film.number, '1988');
assert.equal(film.language, 'MULTi');
assert.equal(film.resolution, '1080p');
assert.equal(film.source, 'BluRay');
assert.equal(film.codec, 'x264');
assert.equal(film.group, 'TEAM');
assert.equal(proposeName(film), 'Le.Grand.Bleu.1988.MULTi.1080p.BluRay.x264-TEAM.mkv');

// Série : SxxEyy est normalisé sur deux chiffres, l'année du titre retirée.
const episode = parseRelease('Kaamelott (2005) 1x07 FRENCH 720p WEB-DL h 264.mkv');
assert.equal(episode.kind, 'tv');
assert.equal(episode.title, 'Kaamelott');
assert.equal(episode.number, 'S01E07');
assert.equal(episode.source, 'WEB-DL');
assert.equal(episode.codec, 'h264');
assert.equal(proposeName(episode), 'Kaamelott.S01E07.FRENCH.720p.WEB-DL.h264.mkv');

// Les variantes d'écriture d'une source se ramènent à une seule forme.
assert.equal(parseRelease('Film.2020.WEB.Rip.1080p.mkv').source, 'WEBRip');
assert.equal(parseRelease('Film.2020.Blu-Ray.2160p.mkv').source, 'BluRay');

// La plateforme n'est gardée que pour une source Web.
assert.equal(parseRelease('Serie.S02E03.NF.WEB-DL.1080p.mkv').platform, 'NF');
assert.equal(parseRelease('Serie.S02E03.NF.BluRay.1080p.mkv').platform, '');

// Sans année ni épisode, les étiquettes techniques ne deviennent pas le titre.
const sansAnnee = parseRelease('Mon.Film.FRENCH.1080p.WEB-DL.x265.mkv');
assert.equal(sansAnnee.title, 'Mon.Film');
assert.deepEqual(missingFields(sansAnnee), ['année']);

// Un nom sans titre exploitable ne donne aucune proposition.
assert.equal(parseRelease('1080p.mkv'), undefined);

assert.equal(safeTitle('Alien : Le 8e passager'), 'Alien.Le.8e.passager');

// Noms cibles refusés : extension changée, caractère interdit, nom réservé.
assert.equal(validateTargetName('Film.2020.1080p.mkv', '.mkv'), '');
assert.notEqual(validateTargetName('Film.2020.1080p.mp4', '.mkv'), '');
assert.notEqual(validateTargetName('Film:2020.mkv', '.mkv'), '');
assert.notEqual(validateTargetName('CON.mkv', '.mkv'), '');
assert.notEqual(validateTargetName('Film.2020.mkv ', '.mkv'), '');

// Conflits : deux fichiers vers le même nom, ou un nom déjà pris.
assert.equal(conflicts([{ original: 'a.mkv', target: 'Film.2020.mkv' }], ['a.mkv']).length, 0);
assert.equal(conflicts([{ original: 'a.mkv', target: 'X.mkv' }, { original: 'b.mkv', target: 'X.mkv' }], ['a.mkv', 'b.mkv']).length, 1);
assert.equal(conflicts([{ original: 'a.mkv', target: 'Autre.mkv' }], ['a.mkv', 'Autre.mkv']).length, 1);
// Renommer un fichier vers son propre nom, à la casse près, n'est pas un conflit.
assert.equal(conflicts([{ original: 'Film.mkv', target: 'film.mkv' }], ['Film.mkv']).length, 0);

console.log('test_rename_names.mjs : toutes les vérifications passent.');
