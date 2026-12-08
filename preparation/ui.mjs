const $ = id => document.getElementById(id);
const token = location.hash.slice(1);
const edits = new Map();
const checks = new Map();
const seasonChoices = new Map();
let lot;
let categories = [];
let remote = false;
let fingerprint;
let localFolder = '';
let busy = false;
let activeCreation;
let stopCreation = false;
let destinationLoaded = false;
let mediaReady;
let summaries = new Map();
const clientTypes = [['rutorrent', 'ruTorrent'], ['qbittorrent', 'qBittorrent'], ['transmission', 'Transmission']];
const connectedClients = new Map();
const rememberedClients = new Map();
const autoConnectClients = new Set();
const screens = ['files', 'prepare', 'send', 'settings'];
const settings = $('settingsScreen');
for (const id of ['seedClients', 'metadataSettings', 'catalogSettings', 'credits']) settings.append($(id));
$('sendScreen').append($('publishPanel'));
$('settingsScreen').insertBefore($('veldraConnection'), $('settingsScreen').children[1]);
$('openVeldraSettings').addEventListener('click', () => showScreen('settings'));
$('sendScreen').insertBefore($('sendVerification'), $('clientSendPanel'));
$('releases').before($('releaseNavigation'));

function showScreen(screen) {
  if (screen === 'send') updateSendSelection();
  for (const name of screens) $(name + 'Screen').hidden = name !== screen;
  for (const tab of $('workflowNav').querySelectorAll('button')) {
    if (tab.dataset.screen === screen) tab.setAttribute('aria-current', 'step');
    else tab.removeAttribute('aria-current');
  }
  window.scrollTo(0, 0);
}

$('workflowNav').addEventListener('click', event => {
  const tab = event.target.closest('button[data-screen]');
  if (tab) showScreen(tab.dataset.screen);
});

function updateSendSelection() {
  const selected = lot?.releases.filter(release => edits.get(release.id)?.publish) ?? [];
  $('sendSelection').textContent = selected.length === 1 ? 'Fiche sélectionnée · ' + selected[0].name :
    selected.length ? selected.length + ' fiches sélectionnées.' : 'Cochez les fiches à envoyer dans Préparer.';
  $('publishPanel').hidden = !lot;
  $('clientSendPanel').hidden = !lot;
  $('sendVerification').hidden = !lot;
  $('sendVerificationStatus').textContent = lot
    ? (remote ? 'Lecture des données via SFTP.' : 'Lecture via Windows. Pour utiliser SFTP, analysez le dossier depuis la connexion seedbox.')
    : '';
  const releaseMenu = $('clientSendRelease');
  const clientMenu = $('clientSendTarget');
  const releaseId = releaseMenu.value;
  const clientId = clientMenu.value;
  releaseMenu.replaceChildren(...(lot?.releases ?? []).map(release => new Option(release.name, release.id)));
  if ([...releaseMenu.options].some(option => option.value === releaseId)) releaseMenu.value = releaseId;
  clientMenu.replaceChildren(new Option('Choisir un client…', ''),
    ...[...connectedClients].map(([id, name]) => new Option(name, id)),
    new Option('Autre client — exporter le .torrent', 'export'));
  clientMenu.value = clientId === 'export' || connectedClients.has(clientId) ? clientId :
    connectedClients.size === 1 ? connectedClients.keys().next().value : '';
  updateClientSendFolder();
  renderClientBatch();
}

function renderClientBatch() {
  const list = $('clientBatchList');
  list.replaceChildren();
  const eligible = lot?.releases.filter(release => selectedTorrent(release.id)) ?? [];
  for (const release of eligible) {
    const edit = edits.get(release.id);
    const label = node('label', undefined, 'check');
    const input = node('input');
    input.type = 'checkbox';
    input.checked = Boolean(edit.clientSelected);
    input.addEventListener('change', () => {
      edit.clientSelected = input.checked;
      updateClientBatchCount();
    });
    label.append(input, ' ' + edit.title);
    if (edit.clientResult) label.append(node('span', ' · ' + edit.clientResult, 'muted'));
    list.append(label);
  }
  if (!eligible.length) list.append(node('p', 'Aucun torrent associé.'));
  updateClientBatchCount();
}

function updateClientBatchCount() {
  const eligible = lot?.releases.filter(release => selectedTorrent(release.id)) ?? [];
  const count = eligible.filter(release => edits.get(release.id).clientSelected).length;
  $('clientBatchSummary').textContent = 'Sélection des torrents · ' + count + '/' + eligible.length;
  $('sendClientBatch').textContent = count ? 'Envoyer ' + count + ' torrent(s) sélectionné(s)' : 'Envoyer la sélection';
}

for (const [id, selected] of [['selectAllClientTorrents', true], ['clearClientTorrents', false]]) {
  $(id).addEventListener('click', () => {
    for (const release of lot?.releases ?? []) {
      edits.get(release.id).clientSelected = selected && Boolean(selectedTorrent(release.id));
    }
    renderClientBatch();
  });
}

function updateClientSendFolder() {
  const id = $('clientSendRelease').value;
  const edit = id === '' ? undefined : edits.get(Number(id));
  const torrent = edit && candidates(Number(id)).find(item => item.id === edit.torrent);
  const field = $('clientSendFolder');
  field.value = edit?.remote ?? '';
  field.placeholder = torrent?.seedPath ?? '';
  field.disabled = !edit;
}

$('clientSendRelease').addEventListener('change', () => {
  $('clientSendStatus').textContent = '';
  updateClientSendFolder();
});
$('clientSendFolder').addEventListener('input', event => {
  const id = $('clientSendRelease').value;
  const edit = id === '' ? undefined : edits.get(Number(id));
  if (edit) edit.remote = event.target.value;
});

updateSendSelection();
const number = new Intl.NumberFormat('fr-FR');

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function button(text, handler, secondary = true) {
  const element = node('button', text, secondary ? 'secondary' : undefined);
  element.type = 'button';
  element.addEventListener('click', handler);
  return element;
}

function renderClientList() {
  const list = $('connectedClients');
  const names = new Map([...rememberedClients, ...connectedClients]);
  list.replaceChildren();
  list.hidden = !names.size;
  for (const [clientId, name] of names) {
    const item = node('li');
    const connected = connectedClients.has(clientId);
    item.append(name + (connected ? ' · Connecté ' : ' · Mémorisé '));
    item.append(button(connected ? 'Déconnecter' : 'Reconnecter', () =>
      run(connected ? 'Déconnexion du client…' : 'Reconnexion à ' + name + '…', async () => {
        if (connected) {
          await request('/client/remove', { clientId });
          connectedClients.delete(clientId);
        } else {
          await request('/client/connect', { savedId: clientId });
          connectedClients.set(clientId, name);
        }
        renderClientList();
        if (lot) render();
        return connected ? 'Client déconnecté.' : 'Client connecté.';
      })));
    if (rememberedClients.has(clientId)) {
      const automatic = node('input');
      automatic.type = 'checkbox';
      automatic.checked = autoConnectClients.has(clientId);
      const label = node('label', undefined, 'check');
      label.append(automatic, ' Connecter au démarrage');
      item.append(label);
      automatic.addEventListener('change', () => {
        const enabled = automatic.checked;
        if (busy) { automatic.checked = !enabled; return; }
        return run('Enregistrement du démarrage automatique…', async () => {
          try {
            await request('/client/autoconnect', { id: clientId, enabled });
            if (enabled) autoConnectClients.add(clientId);
            else autoConnectClients.delete(clientId);
            return 'Préférence enregistrée.';
          } catch (error) { automatic.checked = !enabled; throw error; }
        });
      });
      item.append(button('Oublier', () => run('Effacement du client mémorisé…', async () => {
        await request('/client/forget', { id: clientId });
        rememberedClients.delete(clientId);
        autoConnectClients.delete(clientId);
        renderClientList();
        return 'Connexion mémorisée effacée.';
      })));
    }
    list.append(item);
  }
}

const savedClientsReady = request('/client/saved', {}).then(saved => {
  for (const { id, name, autoConnect } of saved) {
    rememberedClients.set(id, name);
    if (autoConnect) autoConnectClients.add(id);
  }
  renderClientList();
}).catch(error => { $('clientProfileStatus').textContent = error.message; });

{
  const setting = node('fieldset');
  setting.append(node('legend', 'Ajouter un client'));
  const type = node('select');
  type.append(...clientTypes.map(([value, name]) => new Option(name, value)));
  const location = node('select');
  location.append(new Option('Seedbox ou serveur', 'remote'), new Option('Ce PC Windows', 'windows'));
  for (const [title, select] of [['Type de client', type], ['Emplacement des données', location]]) {
    const label = node('label', title);
    label.append(select);
    setting.append(label);
  }
  const fields = {};
  for (const [key, title, inputType] of [
    ['name', 'Nom dans la liste (facultatif)', 'text'], ['address', 'Adresse de l’interface Web', 'url'],
    ['username', 'Nom d’utilisateur', 'text'], ['password', 'Mot de passe', 'password']
  ]) {
    const label = node('label', title);
    const input = node('input');
    input.type = inputType;
    input.autocomplete = 'off';
    fields[key] = input;
    label.append(input);
    setting.append(label);
  }
  const status = node('p');
  status.setAttribute('role', 'status');
  const updateAddress = () => {
    fields.address.placeholder = type.value === 'transmission' ? 'https://serveur/transmission/rpc' :
      location.value === 'windows' ? 'http://127.0.0.1:8080' : 'https://serveur/' + type.value + '/';
  };
  type.addEventListener('change', updateAddress);
  location.addEventListener('change', updateAddress);
  updateAddress();
  const remember = node('input');
  remember.type = 'checkbox';
  const rememberLabel = node('label', undefined, 'check');
  rememberLabel.append(remember, ' Mémoriser ce client sur ce compte Windows');
  setting.append(rememberLabel);
  const automatic = node('input');
  automatic.type = 'checkbox';
  automatic.disabled = true;
  const autoLabel = node('label', undefined, 'check');
  autoLabel.append(automatic, ' Connecter automatiquement au démarrage');
  setting.append(autoLabel);
  remember.addEventListener('change', () => {
    automatic.disabled = !remember.checked;
    if (!remember.checked) automatic.checked = false;
  });
  setting.append(button('Connecter et ajouter à la liste', () => {
    if (busy) return;
    const name = fields.name.value.trim() || type.selectedOptions[0].textContent + ' · ' + location.selectedOptions[0].textContent;
    status.textContent = 'Connexion en cours…';
    return run('Connexion à ' + name + '…', async () => {
      try {
        const keep = remember.checked;
        const { clientId } = await request('/client/connect', { type: type.value, location: location.value,
          name, remember: keep, autoConnect: keep && automatic.checked,
          address: fields.address.value.trim(),
          username: fields.username.value, password: fields.password.value });
        connectedClients.set(clientId, name);
        if (keep) {
          rememberedClients.set(clientId, name);
          if (automatic.checked) autoConnectClients.add(clientId);
          else autoConnectClients.delete(clientId);
        }
        fields.password.value = '';
        renderClientList();
        if (lot) render();
        return status.textContent = keep ? 'Connecté et mémorisé sur ce compte Windows.' : 'Connecté pour cette session.';
      } catch (error) {
        status.textContent = error.message;
        throw error;
      }
    });
  }), status);
  $('clientSettings').append(setting);
}

async function request(route, data, binary = false, signal) {
  const response = await fetch(route, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Veldra-Session': token },
    body: JSON.stringify({ ...data, lotId: lot?.lotId }),
    signal
  });
  if (!response.ok) throw Error((await response.json()).error);
  return binary ? response.blob() : response.json();
}

request('/media-tool/status', {}).then(({ ready }) => {
  mediaReady = ready;
  $('mediaToolSetup').hidden = ready;
}).catch(() => {});

$('installMediaTool').addEventListener('click', () => run('Installation de FFmpeg sur Windows…', async () => {
  $('mediaToolStatus').textContent = 'WinGet télécharge les outils vidéo. Cela peut prendre quelques minutes.';
  try {
    await request('/media-tool/install', {});
    mediaReady = true;
    $('mediaToolSetup').hidden = true;
    return 'FFmpeg est prêt pour l’analyse des vidéos.';
  } catch (error) {
    $('mediaToolStatus').textContent = error.message;
    throw error;
  }
}));

request('/destination/status', {}).then(({ folder }) => {
  const field = $('torrentDestination');
  if (!field.value && folder) field.value = folder;
  destinationLoaded = true;
}).catch(() => {});

async function run(message, operation) {
  if (busy) return;
  busy = true;
  window.chrome?.webview?.postMessage("busy");
  stopCreation = false;
  $('createProgress').hidden = true;
  $('status').className = '';
  $('status').textContent = message;
  document.querySelectorAll('button').forEach(element => { element.disabled = true; });
  try {
    $('status').textContent = await operation() ?? '';
  } catch (error) {
    $('status').className = 'notice';
    $('status').textContent = error.message;
  } finally {
    busy = false;
    window.chrome?.webview?.postMessage("idle");
    document.querySelectorAll('button').forEach(element => {
      element.disabled = element.dataset.unavailable === 'true';
    });
  }
}

function field(label, type, value, onChange, wide = false) {
  const wrapper = node('label', label, wide ? 'wide' : undefined);
  const control = node(type);
  if (type === 'textarea') control.rows = 2;
  control.value = value;
  control.addEventListener('input', () => onChange(control.value));
  wrapper.append(control);
  return wrapper;
}

function fillCategories(select, value = '') {
  select.replaceChildren(new Option('Choisissez une catégorie…', ''),
    ...categories.map(({ id, name }) => new Option(name, id)));
  if (value && !categories.some(category => category.id === value)) {
    select.append(new Option('ID ' + value + ' · absent de la liste importée', value));
  }
  select.value = value;
}

function showCategories(update) {
  categories = update;
  for (const edit of edits.values()) {
    if (edit.episodeKey && !edit.category) fillMediaCategory(edit, 'tv');
  }
  $('bulkCategory').hidden = !categories.length;
  fillCategories($('lotCategory'));
  const sources = [...new Set(categories.flatMap(category =>
    category.groups?.find(group => group.slug === 'source')?.options.map(option => option.name) ?? []))];
  $('bulkSource').hidden = !sources.length;
  $('lotSource').replaceChildren(new Option('Choisissez une source…', ''),
    ...sources.map(source => new Option(source, source)));
  if (categories.length) $('categoryStatus').textContent = number.format(categories.length) + ' catégorie(s) disponibles.';
  if (lot) render();
}

request('/categories/status', {}).then(showCategories).catch(error => {
  $('categoryStatus').textContent = error.message;
});

$('importCategories').addEventListener('click', () => $('categoryFile').click());
$('categoryFile').addEventListener('change', () => {
  const file = $('categoryFile').files[0];
  $('categoryFile').value = '';
  if (!file) return;
  run('Lecture des catégories Veldra…', async () => {
    try {
      if (file.size > 8 * 1024 * 1024) throw Error('Choisissez un fichier HTML de moins de 8 Mio.');
      const documentFragment = document.createElement('template');
      documentFragment.innerHTML = await file.text();
      const select = [...documentFragment.content.querySelectorAll('form[action] select[name="category_id"]')]
        .find(item => {
          try { return new URL(item.closest('form').getAttribute('action'), 'https://veldra.cc').pathname === '/upload/stocker'; }
          catch { return false; }
        });
      if (!select) throw Error('Le fichier ne contient pas le sélecteur du formulaire de publication Veldra.');
      const panels = new Map([...select.closest('form').querySelectorAll('[data-attribute-panel]')]
        .map(panel => [panel.dataset.attributePanel, panel]));
      const imported = [...select.options].filter(option => option.value && !option.disabled)
        .map(option => {
          const id = option.value.trim();
          const fields = panels.get(id)?.querySelectorAll('fieldset') ?? [];
          const groups = [...fields].flatMap(fieldset => {
            const legend = fieldset.querySelector('legend');
            const inputs = [...fieldset.querySelectorAll('input[name^="attributes["]')].filter(input => !input.disabled);
            const slug = /^attributes\[([a-z0-9_-]+)\]\[\]$/i.exec(inputs[0]?.name ?? '')?.[1];
            if (!legend || !slug) return [];
            const name = [...legend.childNodes].filter(child => child.nodeType === Node.TEXT_NODE)
              .map(child => child.textContent).join(' ').trim().replace(/\s+/g, ' ');
            const options = inputs.map(input => ({
              id: input.value, name: (input.closest('label')?.querySelector('.attrs__pill')?.textContent ?? '').trim()
            }));
            return [{ slug, name, options, required: Boolean(legend.querySelector('.field__required')),
              multiple: inputs[0].type === 'checkbox' }];
          });
          return { id, name: option.textContent.trim().replace(/\s+/g, ' '),
            groups: panels.size ? groups : categories.find(category => category.id === id)?.groups ?? [] };
        });
      showCategories(await request('/categories/import', { categories: imported }));
      return 'Catégories Veldra mémorisées.';
    } catch (error) {
      $('categoryStatus').textContent = error.message;
      throw error;
    }
  });
});

$('applyCategory').addEventListener('click', () => {
  const category = $('lotCategory').value;
  if (!category || !lot) {
    $('lotActionStatus').textContent = 'Choisissez une catégorie pour le lot.';
    return;
  }
  let count = 0;
  for (const edit of edits.values()) {
    if (edit.category.trim()) continue;
    edit.category = category;
    count++;
  }
  render();
  $('lotActionStatus').textContent = 'Catégorie appliquée à ' + number.format(count) + ' fiche(s).';
});

function normalized(title) {
  return title.trim().normalize('NFKC').toLocaleLowerCase('fr');
}

function sourceKey(source) {
  return normalized(source).replace(/[\s-]/g, '');
}

function declaredReleaseSource(edit) {
  return edit.detected?.source?.[0] ?? (edit.namedSource === 'WEB' ? undefined : edit.namedSource);
}

function applySourceToLot(source) {
  if (!source || !lot) {
    $('lotActionStatus').textContent = 'Choisissez une source pour le lot.';
    return;
  }
  let count = 0;
  for (const edit of edits.values()) {
    const group = attributesFor(edit).find(item => item.slug === 'source');
    if (declaredReleaseSource(edit) || edit.confirmedSource ||
      (group && choicesFor(edit, group).length)) continue;
    if (group) edit.attributes.get(edit.category)?.delete(group.slug);
    edit.confirmedSource = source;
    if (edit.technical) {
      const previous = edit.technical;
      const updated = previous.replace(/^Source : à renseigner$/m, 'Source : ' + source + ' (confirmée pour le lot)');
      if (previous !== updated && edit.description.includes(previous)) {
        edit.description = edit.description.replace(previous, () => updated);
        edit.technical = updated;
      }
    }
    count++;
  }
  render();
  $('lotActionStatus').textContent = count
    ? source + ' appliqué à ' + number.format(count) + ' fiche(s) du dossier.'
    : 'Aucune fiche sans source à compléter dans ce dossier.';
}

$('applySource').addEventListener('click', () => applySourceToLot($('lotSource').value));
$('applyWebDl').addEventListener('click', () => {
  const menu = $('lotSource');
  menu.value = [...menu.options].find(option => sourceKey(option.value) === 'webdl')?.value ?? '';
  applySourceToLot(menu.value || 'WEB-DL');
});

function attributesFor(edit) {
  return categories.find(item => item.id === edit.category)?.groups ?? [];
}

function decadeChoices(value) {
  const year = /^(\d{4})(?!\d)/.exec(String(value ?? '').trim());
  if (!year || Number(year[1]) < 1000) return [];
  const decade = Math.floor(Number(year[1]) / 10) * 10;
  return [decade < 1960 ? 'Avant 1960' : decade + 's'];
}

function choicesFor(edit, group) {
  const choices = edit.attributes.get(edit.category)?.get(group.slug);
  if (choices) return choices.filter(id => group.options.some(option => option.id === id));
  let detected = edit.detected?.[group.slug];
  if (group.slug === 'statut') detected = [edit.seriesStatus].filter(Boolean);
  if (group.slug === 'decoupage' && (edit.seriesPack || edit.episodeKey)) detected = [edit.seriesPack || 'Épisode'];
  if (group.slug === 'annee') detected = decadeChoices(edit.metadataYear);
  if (group.slug === 'genre') detected = edit.genres;
  if (group.slug === 'source') detected = [declaredReleaseSource(edit) || edit.confirmedSource].filter(Boolean);
  const compare = group.slug === 'source' ? sourceKey : normalized;
  const matching = group.options.filter(option => detected?.some(label => compare(label) === compare(option.name)));
  if (matching.length) return group.multiple || matching.length === 1 ? matching.map(option => option.id) : [];
  if (!edit.episodeKey) return [];
  const common = seasonChoices.get(seasonChoiceKey(edit, group.slug));
  if (common) {
    const origin = declaredReleaseSource(edit) || edit.confirmedSource;
    if (group.slug !== 'source' && common.source && origin &&
      sourceKey(origin) !== sourceKey(common.source) &&
      ['resolution', 'codec-video', 'codec-audio', 'dynamique', 'langue-audio', 'sous-titres'].includes(group.slug)) return [];
    return common.ids.filter(id => group.options.some(option => option.id === id));
  }
  if (group.slug === 'source') {
    const sources = new Set([...edits.values()].filter(other => other.episodeKey === edit.episodeKey &&
      other.category === edit.category).map(other => declaredReleaseSource(other) || other.confirmedSource).filter(Boolean).map(sourceKey));
    if (sources.size === 1) return group.options.filter(option => sources.has(sourceKey(option.name))).map(option => option.id);
  }
  return [];
}

function seasonChoiceKey(edit, slug) {
  return [edit.episodeKey, edit.category, slug].join('\u0000');
}

function episodeSeriesKey(name) {
  const episode = /^(.+?)[. _-]+(?:S(\d{1,3})[. _-]*E\d{1,4}|(\d{1,3})x\d{1,4})(?=$|[^a-z0-9])/i.exec(name);
  if (!episode) return '';
  return normalized(episode[1]).replace(/[. _-]+/g, ' ') + '/' + Number(episode[2] ?? episode[3]);
}

function completeSeriesDetails(source) {
  let count = 0;
  for (const target of edits.values()) {
    if (target === source || target.episodeKey !== source.episodeKey ||
      (target.category && target.category !== source.category)) continue;
    let updated = target.category !== source.category;
    target.category = source.category;
    const sourceLabel = declaredReleaseSource(source) || source.confirmedSource;
    const targetLabel = declaredReleaseSource(target) || target.confirmedSource;
    const differentSource = sourceLabel && targetLabel && sourceKey(sourceLabel) !== sourceKey(targetLabel);
    for (const group of attributesFor(source)) {
      if (differentSource && ['resolution', 'codec-video', 'codec-audio', 'dynamique'].includes(group.slug)) continue;
      if (target.attributes.get(target.category)?.has(group.slug) || choicesFor(target, group).length ||
        (group.slug === 'source' && declaredReleaseSource(target))) continue;
      const ids = choicesFor(source, group);
      if (!ids.length) continue;
      if (!target.attributes.has(target.category)) target.attributes.set(target.category, new Map());
      target.attributes.get(target.category).set(group.slug, ids);
      updated = true;
    }
    if (updated) count++;
  }
  render();
  $('status').textContent = count ? count + ' autre(s) épisode(s) complété(s).' :
    'Aucun autre épisode de cette saison à compléter.';
}

function renderAttributes(edit) {
  const groups = attributesFor(edit);
  if (!groups.length) return undefined;
  const details = node('details', undefined, 'release-attributes');
  details.append(node('summary', 'Détails Veldra'));
  if (edit.detected || edit.genres?.length || edit.metadataYear) {
    details.append(node('p', 'Les choix déduits du fichier ou de la fiche du film restent modifiables.', 'muted'));
  }
  details.open = edit.attributesOpen ?? true;
  details.addEventListener('toggle', () => { edit.attributesOpen = details.open; });
  const grid = node('div', undefined, 'grid');
  const category = edit.category;
  for (const group of groups) {
    const groupField = node('fieldset');
    groupField.append(node('legend', group.name + (group.required ? ' (obligatoire)' : '')));
    const selected = choicesFor(edit, group);
    function update(ids) {
      if (!edit.attributes.has(category)) edit.attributes.set(category, new Map());
      edit.attributes.get(category).set(group.slug, ids);
      if (edit.episodeKey && ['source', 'statut', 'genre', 'langue-audio', 'resolution', 'codec-video',
        'codec-audio', 'dynamique', 'sous-titres'].includes(group.slug)) {
        const key = seasonChoiceKey(edit, group.slug);
        if (ids.length) seasonChoices.set(key, { ids, source: declaredReleaseSource(edit) || edit.confirmedSource });
        else seasonChoices.delete(key);
      }
      if (group.slug === 'source') render();
      else updateReports();
    }
    if (group.multiple) {
      const options = node('div', undefined, 'attribute-options');
      for (const { id, name } of group.options) {
        const label = node('label');
        const input = node('input');
        input.type = 'checkbox';
        input.value = id;
        input.checked = selected.includes(id);
        input.addEventListener('change', () => {
          update([...options.querySelectorAll('input:checked')].map(item => item.value));
        });
        label.append(input, ' ' + name);
        options.append(label);
      }
      groupField.append(options);
    } else {
      const select = node('select');
      select.append(new Option('Choisissez…', ''), ...group.options.map(({ id, name }) => new Option(name, id)));
      select.value = selected[0] ?? '';
      select.addEventListener('change', () => update(select.value ? [select.value] : []));
      groupField.append(select);
    }
    if (group.slug === 'source' && !selected.length && (edit.probedSourceHint === 'WEB' || edit.namedSource === 'WEB')) {
      groupField.append(node('p', 'Le nom indique seulement WEB. Vérifiez la provenance, puis choisissez WEB-DL ou WEBRip.', 'notice'));
    }
    grid.append(groupField);
  }
  details.append(grid);
  return details;
}

function fillMediaCategory(edit, type) {
  if (edit.category.trim()) return;
  const label = { movie: 'films', tv: 'séries', series: 'séries', episode: 'séries' }[type];
  if (!label) return;
  const matches = categories.filter(category => normalized(category.name) === label);
  if (matches.length === 1) edit.category = matches[0].id;
}

function lookupTitle(title, filename) {
  const value = title.trim();
  if (value !== filename) return value;
  const clean = value.replace(/\.(?:mkv|mp4|avi|m4v|mov|ts|webm|m2ts)$/i, '')
    .replace(/\s*\[(?:tvdb|tmdb|imdb)id[-=:][^\]]+\]/gi, '');
  const episode = clean.match(/^(.*?)[. _-]+(?:S\d{1,3}(?:[. _-]*E\d{1,4})?|\d{1,3}x\d{1,4})(?=$|[^a-z0-9])/i);
  const base = episode?.[1] ?? clean;
  const match = base.match(/^(.+?)[. _-]+\(?((?:19|20)\d{2})\)?(?=$|[. _-])/);
  const searchTitle = (match?.[1] ?? base).replace(/[.\s_]+/g, ' ').trim();
  return match ? searchTitle + ' (' + match[2] + ')' : searchTitle;
}

function metadataKey(service) {
  return { apiKey: preferenceInput(service).value.trim(), useSaved: $(service + 'Remember').checked };
}

const savedPreferences = ['omdb', 'tmdb', 'tracker'];
const trackerPlaceholder = $('tracker').placeholder;
const preferenceInput = service => $(service === 'tracker' ? 'tracker' : service + 'Key');

function showMetadataKeys(keys) {
  for (const service of savedPreferences) {
    $(service + 'Remember').checked = keys[service];
    preferenceInput(service).placeholder = service === 'tracker'
      ? (keys[service] ? 'URL d’annonce mémorisée' : trackerPlaceholder)
      : (keys[service] ? 'Clé mémorisée' : '');
  }
}

const metadataPreferencesReady = request('/metadata/keys/status', {}).then(keys => {
  showMetadataKeys(keys);
  const saveButton = $('saveMetadataKeys');
  delete saveButton.dataset.unavailable;
  if (!busy) saveButton.disabled = false;
}).catch(error => {
  $('metadataKeysStatus').textContent = error.message;
});

$('saveMetadataKeys').addEventListener('click', () => run('Enregistrement des préférences…', async () => {
  const status = $('metadataKeysStatus');
  status.textContent = '';
  const preferences = {};
  for (const service of savedPreferences) {
    const { apiKey, useSaved } = metadataKey(service);
    preferences[service] = { key: apiKey, remember: useSaved };
  }
  try {
    const keys = await request('/metadata/keys', preferences);
    showMetadataKeys(keys);
    for (const service of savedPreferences) {
      if (keys[service] && preferenceInput(service).value.trim() === preferences[service].key) {
        preferenceInput(service).value = '';
      }
    }
    status.textContent = 'Préférences enregistrées.';
  } catch (error) {
    status.textContent = error.message;
    throw error;
  }
}));

function frequency(values) {
  const counts = new Map();
  for (const value of values) if (value) counts.set(value, (counts.get(value) ?? 0) + 1);
  return counts;
}

function candidates(id) {
  return lot.torrents.filter(torrent => torrent.releaseId === id);
}

function needsTorrent(release) {
  return release.size > 0 && !candidates(release.id).length;
}

function updateTorrentSelection() {
  const count = [...edits.values()].filter(edit => edit.generate).length;
  $('torrentSelectionCount').textContent = count ? count + ' release(s) cochée(s).' : '';
}

$('selectMissingTorrents').addEventListener('click', () => {
  for (const release of lot.releases) {
    edits.get(release.id).generate ||= needsTorrent(release);
  }
  render();
});

$('clearTorrentSelection').addEventListener('click', () => {
  for (const edit of edits.values()) edit.generate = false;
  render();
});

function releaseReport(release, titles, hashes) {
  const edit = edits.get(release.id);
  const torrent = candidates(release.id).find(item => item.id === edit.torrent);
  const issues = [];
  for (const [property, name] of [['title', 'titre'], ['category', 'catégorie'], ['description', 'description']]) {
    if (!edit[property].trim()) issues.push('Champ manquant · ' + name);
  }
  if (edit.title.trim().length > 255) issues.push('Titre de plus de 255 caractères');
  if (edit.category.trim() && (!/^[1-9][0-9]*$/.test(edit.category.trim()) ||
      !Number.isSafeInteger(Number(edit.category)))) issues.push('Identifiant de catégorie invalide');
  else if (edit.category && categories.length && !categories.some(category => category.id === edit.category)) {
    issues.push('Catégorie absente de la liste importée');
  }
  for (const group of attributesFor(edit)) {
    if (group.required && !choicesFor(edit, group).length) issues.push('Détail manquant · ' + group.name);
  }
  const descriptionLength = [...edit.description.trim()].length;
  if (descriptionLength && (descriptionLength < 20 || descriptionLength > 20000)) {
    issues.push('Description attendue entre 20 et 20 000 caractères');
  }
  if (!release.size) issues.push('Aucune donnée à partager');
  if (!torrent) issues.push('Torrent manquant');
  if (torrent && !torrent.private) issues.push('Torrent sans indicateur privé');
  if (torrent?.byteLength > 2097152) issues.push('Le torrent dépasse la limite Veldra de 2 Mio');
  if (torrent && (hashes.get(torrent.hash) ?? 0) > 1) issues.push('Info-hash en double dans le lot');
  if ((titles.get(normalized(edit.title)) ?? 0) > 1) issues.push('Titre en double dans le lot');
  if (torrent && checks.get(torrent.id) !== true) issues.push('Données de seed à vérifier');
  return { torrent, issues };
}

function updateReports() {
  const titles = frequency(lot.releases.map(release => normalized(edits.get(release.id).title)));
  const hashes = frequency(lot.torrents.map(torrent => torrent.hash));
  let flagged = 0;
  for (const release of lot.releases) {
    const report = releaseReport(release, titles, hashes);
    if (report.issues.length) flagged++;
    const status = summaries.get(release.id);
    status.textContent = report.issues.join(' · ') || 'Aperçu local complet';
    status.className = report.issues.length ? 'notice' : 'muted';
  }
  $('counts').textContent = lot.releases.length + ' release(s) · ' + lot.torrents.length +
    ' torrent(s) · ' + flagged + ' release(s) à vérifier';
  return { titles, hashes };
}

function renderRelease(release) {
  const edit = edits.get(release.id);
  const article = node('article');
  article.id = 'release-' + release.id;
  const headings = node('div', undefined, 'heading');
  headings.append(node('h3', release.name),
    node('span', release.files.length + ' fichier(s) · ' + number.format(release.size) + ' octets', 'muted'));
  article.append(headings);
  if (edit.autoNote) article.append(node('p', edit.autoNote, 'muted'));
  const found = candidates(release.id);
  if (found.length) {
    article.append(node('p', found.length === 1 ? 'Torrent associé · ' + found[0].label :
      found.length + ' torrents associés · choisissez le fichier dans Torrent retenu.', 'muted'));
  }
  const report = node('p');
  summaries.set(release.id, report);
  article.append(report);
  const fields = node('div', undefined, 'grid');
  for (const [property, label, type, wide] of [
    ['title', 'Titre', 'input'], ['category', 'Identifiant de catégorie Veldra', 'input'],
    ['description', 'Description', 'textarea', true], ['imdb', 'Identifiant IMDb (facultatif)', 'input'],
    ['tmdb', 'Identifiant TMDB (facultatif)', 'input'],
    ['remote', 'Dossier de données distant (facultatif)', 'input']
  ]) {
    if (property === 'category' && categories.length) {
      const categoryLabel = node('label', 'Catégorie Veldra');
      const select = node('select');
      select.className = 'release-category';
      fillCategories(select, edit.category.trim());
      select.addEventListener('change', () => {
        edit.category = select.value;
        render();
      });
      categoryLabel.append(select);
      fields.append(categoryLabel);
      continue;
    }
    fields.append(field(label, type, edit[property], value => {
      edit[property] = value;
      updateReports();
    }, wide));
  }
  const torrentLabel = node('label', 'Torrent retenu');
  const select = node('select');
  select.append(new Option('Aucun', ''));
  for (const torrent of candidates(release.id)) {
    select.append(new Option(torrent.label + ' · ' + torrent.hash.slice(0, 10), torrent.id));
  }
  select.value = edit.torrent ?? '';
  select.addEventListener('change', () => {
    edit.torrent = select.value === '' ? null : Number(select.value);
    updateReports();
  });
  torrentLabel.append(select);
  fields.append(torrentLabel);
  article.append(fields);
  if (edit.episodeKey && edit.category && [...edits.values()].some(other => other !== edit && other.episodeKey === edit.episodeKey)) {
    article.append(button('Compléter les autres épisodes de la saison', () => completeSeriesDetails(edit)));
  }
  const attributes = renderAttributes(edit);
  if (attributes) article.append(attributes);
  const files = node('details');
  files.open = Boolean(edit.seriesPack);
  const list = node('ul');
  for (const file of release.files) list.append(node('li', file.path + ' · ' + number.format(file.size) + ' octets'));
  files.append(node('summary', 'Voir les fichiers'), list);
  const creationStatus = node('p', edit.creationStatus ?? '', edit.creationError ? 'notice' : 'muted');
  creationStatus.setAttribute('role', 'status');
  const create = button('Créer un torrent privé', () => run('Calcul des pièces du torrent…', async () => {
    creationStatus.textContent = 'Création en cours…';
    creationStatus.className = 'muted';
    try {
      const result = await generate(release, metadataKey('tracker'), $('authorized').checked,
        cleanPath($('torrentDestination').value, false));
      edit.creationError = Boolean(result.saveError);
      edit.creationStatus = result.saveError ?? (result.cancelled ? 'Création annulée.' : result.savedPath
        ? 'Torrent enregistré dans ' + result.savedPath
        : 'Torrent prêt. Cliquez sur Exporter le .torrent pour le conserver.');
      render();
      if (result.saveError) throw Error(result.saveError);
      return edit.creationStatus;
    } catch (error) {
      edit.creationError = true;
      edit.creationStatus = error.message;
      creationStatus.textContent = error.message;
      creationStatus.className = 'notice';
      throw error;
    }
  }));
  create.dataset.unavailable = String(!release.size);
  create.disabled = !release.size;
  const selection = node('label', undefined, 'check');
  const checkbox = node('input');
  checkbox.type = 'checkbox';
  checkbox.checked = edit.generate;
  checkbox.disabled = !release.size;
  checkbox.addEventListener('change', () => {
    edit.generate = checkbox.checked;
    updateTorrentSelection();
  });
  selection.append(checkbox, ' Inclure dans la création en lot');
  const actions = node('div', undefined, 'actions');
  const copyStatus = node('p', '', 'muted');
  copyStatus.setAttribute('role', 'status');
  const copyDescription = button('Copier la description pour Veldra', async () => {
    const description = edit.description.trim();
    if (!description) {
      copyStatus.textContent = 'Renseignez la description ou ajoutez les données techniques.';
      return;
    }
    try {
      await navigator.clipboard.writeText(description);
      copyStatus.textContent = 'Description copiée. Collez-la dans le champ Description sur Veldra.';
    } catch {
      const descriptionField = fields.querySelector('textarea');
      descriptionField.focus();
      descriptionField.select();
      copyStatus.textContent = 'Texte sélectionné. Faites Ctrl+C pour le copier.';
    }
  });
  const omdbStatus = node('p', edit.omdbStatus, 'muted');
  omdbStatus.hidden = !edit.omdbStatus;
  omdbStatus.setAttribute('role', 'status');
  const omdb = button('Chercher sur OMDb', () => run('Recherche du synopsis…', async () => {
    edit.omdbStatus = '';
    omdbStatus.textContent = '';
    omdbStatus.hidden = true;
    const imdb = edit.imdb.trim();
    const title = lookupTitle(edit.title, release.name);
    let suggestion;
    try {
      suggestion = await request('/metadata/omdb', { ...metadataKey('omdb'), imdb, title });
    } catch (error) {
      omdbStatus.textContent = error.message;
      omdbStatus.className = 'notice';
      omdbStatus.hidden = false;
      throw error;
    }
    const synopsis = suggestion.plot ? '\n\n' + suggestion.plot :
      '\n\nOMDb ne fournit pas de synopsis pour cette fiche. Seul l’identifiant IMDb sera renseigné.';
    if (!confirm('Utiliser la fiche OMDb « ' + suggestion.title + ' » (' + suggestion.year +
      ', ' + suggestion.imdb + ') ?' + synopsis)) return 'Suggestion écartée.';
    edit.imdb = suggestion.imdb;
    await applySeriesStatus(edit, suggestion);
    edit.metadataYear = suggestion.year;
    if (suggestion.genres?.length) edit.genres = suggestion.genres;
    fillMediaCategory(edit, suggestion.type);
    if (!suggestion.plot) {
      edit.omdbStatus = 'Identifiant IMDb confirmé (' + suggestion.imdb +
        '). OMDb ne fournit pas de synopsis pour cette fiche. Vous pouvez chercher la description sur TMDB.';
    } else if (missingSynopsis(edit)) {
      addSynopsis(edit, suggestion.plot + '\n\nSource : OMDb (CC BY-NC 4.0) — https://www.omdbapi.com/');
      edit.omdbStatus = 'Identifiant IMDb confirmé et description remplie depuis OMDb.';
    } else {
      edit.omdbStatus = 'Identifiant IMDb confirmé. La description existante a été conservée.';
    }
    shareSeriesMetadata(edit, suggestion, 'omdb');
    render();
    return edit.omdbStatus;
  }));
  const tmdb = button('Chercher sur TMDB', () => run('Recherche TMDB…', async () => {
    const title = lookupTitle(edit.title === edit.generatedPackTitle ? release.name : edit.title, release.name);
    const results = await request('/metadata/tmdb', { ...metadataKey('tmdb'), title });
    const suggestion = await chooseTmdb(results);
    if (!suggestion) return 'Suggestion écartée.';
    edit.tmdb = String(suggestion.id);
    await applyTmdbPoster(edit, suggestion, metadataKey('tmdb'));
    await applySeriesStatus(edit, suggestion);
    edit.metadataYear = suggestion.year;
    if (suggestion.genres?.length) edit.genres = suggestion.genres;
    fillMediaCategory(edit, suggestion.type);
    if (missingSynopsis(edit) && suggestion.plot) {
      addSynopsis(edit, suggestion.plot + '\n\nSource : TMDB — https://www.themoviedb.org/');
    }
    shareSeriesMetadata(edit, suggestion, 'tmdb');
    render();
    return 'Fiche TMDB associée. Vérifiez les champs avant l’export.';
  }));
  const publishSelection = node('label', undefined, 'check');
  const publishCheckbox = node('input');
  publishCheckbox.type = 'checkbox';
  publishCheckbox.checked = Boolean(edit.publish);
  publishCheckbox.addEventListener('change', () => {
    edit.publish = publishCheckbox.checked;
    updateSendSelection();
  });
  publishSelection.append(publishCheckbox, ' Inclure dans l’envoi Veldra');
  const publishStatus = node('p', edit.publishStatus || '', 'muted');
  publishStatus.setAttribute('role', 'status');
  edit.publishStatusElement = publishStatus;
  const publishActions = node('div', undefined, 'actions');
  if (found.some(torrent => torrent.seedPath)) {
    publishActions.append(button('Vérifier le torrent retenu', () => {
      const torrent = candidates(release.id).find(item => item.id === edit.torrent);
      if (torrent?.seedPath) return verifyTorrent(torrent);
      publishStatus.textContent = 'Choisissez un torrent associé dont les données sont accessibles.';
    }));

  }
  publishActions.append(publishSelection, button('Aller à l’envoi', () => {
    $('clientSendRelease').value = String(release.id);
    $('clientSendStatus').textContent = '';
    updateClientSendFolder();
    showPublishPanel();
  }));
  headings.after(publishActions, publishStatus);
  actions.append(create, selection, omdb, tmdb, copyDescription);
  if (edit.poster) {
    const cover = node('figure');
    const image = node('img');
    image.src = 'https://image.tmdb.org/t/p/w500' + edit.poster;
    image.alt = 'Affiche TMDB';
    image.loading = 'lazy';
    image.width = 120;
    const caption = node('figcaption', 'Affiche TMDB · jointe à l’envoi Veldra');
    caption.append(button('Retirer l’affiche', () => {
      delete edit.poster;
      render();
    }));
    cover.append(image, caption);
    article.append(cover);
  }
  article.append(files, actions, creationStatus, omdbStatus, copyStatus);
  const media = videoChoices(release);
  if (media.length) {
    const options = node('details');
    const select = node('select');
    for (const file of media) select.append(new Option(file.path, file.index));
    const label = node('label', 'Fichier vidéo à analyser ');
    label.append(select);
    const mediaStatus = node('p', edit.technical ? 'Données techniques ajoutées à la description.' : '', 'muted');
    mediaStatus.setAttribute('role', 'status');
    const analyze = button('Ajouter les données à la description', () => run('Analyse des pistes du fichier vidéo…', async () => {
      try {
        const report = await request('/metadata/media', { id: release.id, fileIndex: Number(select.value) });
        applyTechnical(edit, report, release.files[Number(select.value)].path);
        render();
        return 'Données techniques ajoutées à la description de ' + release.name + '.';
      } catch (error) {
        mediaStatus.textContent = error.message;
        throw error;
      }
    }));
    options.open = Boolean(edit.technical);
    options.append(node('summary', 'Données techniques'), label, analyze);
    options.append(button('Créer / télécharger le .nfo', () => run('Création du NFO…', async () => {
      if (!edit.technical) {
        const report = await request('/metadata/media', { id: release.id, fileIndex: Number(select.value) });
        applyTechnical(edit, report, release.files[Number(select.value)].path);
      }
      downloadNfo(release, edit);
      render();
      return 'NFO créé ; il sera aussi joint automatiquement à la publication.';
    })));
    options.append(mediaStatus);
    article.append(options);
  }
  const details = node('details');
  details.id = 'release-details-' + release.id;
  details.append(node('summary', 'Ouvrir la fiche'));
  details.open = Boolean(edit.detailsOpen);
  details.addEventListener('toggle', () => {
    if (!details.isConnected) return;
    edit.detailsOpen = details.open;
    if (details.open) {
      for (const other of $('releases').querySelectorAll('details[id^="release-details-"][open]')) {
        if (other !== details) other.open = false;
      }
    }
  });
  while (report.nextSibling) details.append(report.nextSibling);
  article.append(details);
  return article;
}

function missingSynopsis(edit) {
  const description = edit.description.trim();
  return !description || description === edit.technical;
}

function addSynopsis(edit, synopsis) {
  edit.description = [synopsis, edit.description.trim()].filter(Boolean).join('\n\n');
}

function videoChoices(release) {
  return release.files.map((file, index) => ({ ...file, index }))
    .filter(file => file.video).sort((a, b) => b.size - a.size);
}

function applyTechnical(edit, { description: report, detected, sourceHint }, file) {
  const description = edit.confirmedSource
    ? report.replace(/^Source : à renseigner$/m, 'Source : ' + edit.confirmedSource + ' (confirmée pour le lot)') : report;
  const current = edit.description.trimEnd();
  const updated = edit.technical && (current === edit.technical || current.endsWith('\n\n' + edit.technical))
    ? current.slice(0, -edit.technical.length) + description
    : [current, description].filter(Boolean).join('\n\n');
  if ([...updated].length > 20000) throw Error('Les données techniques dépasseraient la limite de la description.');
  edit.description = updated;
  edit.technical = description;
  edit.technicalFile = file;
  edit.detected = detected;
  edit.probedSourceHint = sourceHint;
}

async function applySeriesStatus(edit, suggestion, cache) {
  const query = suggestion.type === 'tv' ? { id: suggestion.id } :
    suggestion.type === 'series' ? { imdb: suggestion.imdb } : undefined;
  edit.seriesStatus = undefined;
  if (!query) return;
  const credentials = metadataKey('tmdb');
  if (!credentials.apiKey && !credentials.useSaved) return;
  const key = query.id ?? query.imdb;
  const result = cache?.has(key) ? cache.get(key) :
    await request('/metadata/tmdb/status', { ...credentials, ...query }).catch(() => undefined);
  if (result) cache?.set(key, result);
  edit.seriesStatus = result?.status;
}

async function applyTmdbPoster(edit, suggestion, credentials) {
  edit.poster = suggestion.poster;
  if (suggestion.type === 'tv' && edit.seasonNumber) {
    const result = await request('/metadata/tmdb/season', {
      ...credentials, id: suggestion.id, season: edit.seasonNumber
    }).catch(() => null);
    edit.poster = result?.poster ?? edit.poster;
  }
}

function shareSeriesMetadata(source, suggestion, service) {
  if (!source.episodeKey || !['tv', 'series'].includes(suggestion.type)) return;
  const property = service === 'tmdb' ? 'tmdb' : 'imdb';
  for (const target of edits.values()) {
    if (target === source || target.episodeKey !== source.episodeKey ||
      (target[property] && target[property] !== source[property]) ||
      (target.category && source.category && target.category !== source.category)) continue;
    if (!target[property]) target[property] = source[property];
    if (!target.seriesStatus) target.seriesStatus = source.seriesStatus;
    if (!target.metadataYear) target.metadataYear = source.metadataYear;
    if (!target.genres?.length) target.genres = source.genres;
    if (!target.poster) target.poster = source.poster;
    fillMediaCategory(target, suggestion.type);
    if (suggestion.plot && missingSynopsis(target)) {
      const attribution = service === 'tmdb' ? 'TMDB — https://www.themoviedb.org/' :
        'OMDb (CC BY-NC 4.0) — https://www.omdbapi.com/';
      addSynopsis(target, suggestion.plot + '\n\nSource : ' + attribution);
    }
  }
}

async function findAutomaticSynopsis(edit, release, providers, statusCache, searchCache) {
  const original = edit.title;
  const query = lookupTitle(original === edit.generatedPackTitle ? release.name : original, release.name);
  const parsed = /^(.*?)\s*\(((?:19|20)\d{2})\)$/.exec(query);
  const imdb = edit.imdb.trim();
  const series = Boolean(edit.seriesPack || /(?:^|[. _-])(?:S\d{1,3}E\d{1,4}|\d{1,3}x\d{1,4})(?=$|[^a-z0-9])/i.test(release.name));
  if (!parsed && !imdb && !series) return false;
  const key = value => normalized(value).normalize('NFD').replace(/\p{M}/gu, '')
    .replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  for (const [service, credentials] of providers) {
    if (service === 'tmdb' && !parsed && !series) continue;
    try {
      const cacheKey = [service, normalized(query), imdb].join('\u0000');
      const response = series && searchCache.has(cacheKey) ? searchCache.get(cacheKey) :
        await request('/metadata/' + service, { ...credentials, title: query, imdb });
      if (series) searchCache.set(cacheKey, response);
      const results = Array.isArray(response) ? response : [response];
      const matches = results.filter(result => service === 'omdb' && imdb ? result.imdb === imdb :
        (!series || ['tv', 'series'].includes(result.type)) &&
        key(result.title) === key(parsed?.[1] ?? query) &&
        (!parsed || String(result.year).slice(0, 4) === parsed[2]));
      if (matches.length !== 1) continue;
      if (edit.title !== original || !missingSynopsis(edit)) return false;
      const match = matches[0];
      await applySeriesStatus(edit, match, statusCache);
      if (service === 'tmdb') await applyTmdbPoster(edit, match, credentials);
      if (!match.plot) continue;
      const attribution = service === 'tmdb' ? 'TMDB — https://www.themoviedb.org/' :
        'OMDb (CC BY-NC 4.0) — https://www.omdbapi.com/';
      addSynopsis(edit, match.plot + '\n\nSource : ' + attribution);
      if (service === 'tmdb' && !edit.tmdb.trim()) edit.tmdb = String(match.id);
      if (service === 'omdb' && !edit.imdb.trim()) edit.imdb = match.imdb;
      edit.metadataYear = match.year;
      if (match.genres?.length) edit.genres = match.genres;
      fillMediaCategory(edit, match.type);
      return true;
    } catch (error) {
      if (/refusé la clé|limite de requêtes/i.test(error.message)) credentials.unavailable = true;
    }
  }
  return false;
}

async function enrichLot({ technical, descriptions }) {
  if (technical && mediaReady === undefined) {
    mediaReady = (await request('/media-tool/status', {}).catch(() => ({}))).ready;
  }
  if (technical && mediaReady === false) $('mediaToolSetup').hidden = false;
  if (descriptions) await metadataPreferencesReady;
  const providers = descriptions ? ['tmdb', 'omdb'].map(service => [service, metadataKey(service)])
    .filter(([, key]) => key.apiKey || key.useSaved) : [];
  const jobs = lot.releases.flatMap(release => {
    const video = videoChoices(release)[0];
    return video ? [{ release, video }] : [];
  });
  if (!jobs.length || ((!technical || mediaReady === false) && !providers.length)) return '';
  let analyzed = 0;
  let completedDescriptions = 0;
  const statusCache = new Map();
  const searchCache = new Map();
  document.querySelectorAll('button').forEach(element => { element.disabled = true; });
  for (const [index, { release, video }] of jobs.entries()) {
    $('status').textContent = 'Complément des fiches · ' + (index + 1) + '/' + jobs.length + ' · ' + release.name;
    const edit = edits.get(release.id);
    const notes = [];
    if (technical && mediaReady !== false) {
      try {
        applyTechnical(edit, await request('/metadata/media', { id: release.id, fileIndex: video.index }), video.path);
        analyzed++;
      } catch (error) { notes.push('Données techniques : ' + error.message); }
    }
    if (providers.length && missingSynopsis(edit)) {
      const available = providers.filter(([, key]) => !key.unavailable);
      if (await findAutomaticSynopsis(edit, release, available, statusCache, searchCache)) completedDescriptions++;
      else notes.push('Description à vérifier avec la recherche manuelle.');
    }
    edit.autoNote = notes.join(' · ');
  }
  render();
  return 'Complément terminé · ' + analyzed + ' vidéo(s) analysée(s), ' +
    completedDescriptions + ' synopsis ajouté(s).';
}

function chooseTmdb(results) {
  const dialog = $('tmdbPicker');
  $('tmdbResults').replaceChildren(...results.map((result, index) => {
    const match = node('article');
    const type = result.type === 'movie' ? 'Film' : 'Série';
    match.append(node('h3', [result.title, result.year, type].filter(Boolean).join(' · ')));
    if (result.plot) match.append(node('p', result.plot));
    match.append(button('Utiliser cette fiche', () => dialog.close(String(index))));
    return match;
  }));
  dialog.returnValue = '';
  dialog.querySelector('form button').disabled = false;
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      resolve(dialog.returnValue === '' ? undefined : results[Number(dialog.returnValue)]);
    }, { once: true });
    dialog.showModal();
  });
}

$('cancelCreation').addEventListener('click', async () => {
  const operation = activeCreation;
  if (!operation || stopCreation) return;
  const control = $('cancelCreation');
  stopCreation = true;
  control.disabled = true;
  const label = $('createProgressLabel');
  label.textContent = 'Annulation en cours…';
  try {
    const result = await request('/create/cancel', { operation }, false, AbortSignal.timeout(6000));
    if (!result.accepted && activeCreation === operation) label.textContent = 'Finalisation…';
  } catch {
    if (activeCreation === operation) {
      stopCreation = false;
      control.disabled = false;
      label.textContent = 'Annulation non confirmée. Réessayez.';
    }
  }
});

async function trackTorrentProgress(title, size, action) {
  const operation = crypto.randomUUID();
  const pending = new AbortController();
  const progress = $('createProgress');
  const label = $('createProgressLabel');
  const bar = $('createBar');
  const cancel = $('cancelCreation');
  const refresh = percent => {
    bar.value = percent;
    label.textContent = title + ' · ' + percent + ' %';
  };
  progress.hidden = false;
  activeCreation = operation;
  cancel.hidden = false;
  cancel.disabled = true;
  refresh(0);
  const timer = setInterval(async () => {
    try {
      const { bytes } = await request('/create/status', { operation }, false,
        AbortSignal.any([pending.signal, AbortSignal.timeout(600)]));
      if (!pending.signal.aborted && !stopCreation && Number.isFinite(bytes)) {
        cancel.disabled = false;
        if (size > 0) refresh(Math.min(99, Math.max(bar.value, Math.floor(100 * bytes / size))));
      }
    } catch {
      // The main request reports its own outcome.
    }
  }, 650);
  try {
    const next = await action(operation);
    if (next.cancelled) {
      label.textContent = title + ' · annulé';
    } else {
      refresh(100);
    }
    return next;
  } catch (error) {
    progress.hidden = true;
    throw error;
  } finally {
    clearInterval(timer);
    pending.abort();
    activeCreation = undefined;
    cancel.hidden = true;
  }
}

async function generate(release, tracker, authorized, destination, position = '') {
  const next = await trackTorrentProgress(position + release.name, release.size,
    operation => request('/create', { id: release.id, announce: tracker.apiKey,
      useSavedAnnounce: tracker.useSaved, authorized, operation, destination }));
  if (next.cancelled) return next;
  lot = next;
  const edit = edits.get(release.id);
  edit.torrent = next.torrentId;
  edit.generate = false;
  return { saveError: next.saveError, savedPath: next.savedPath };
}

function createTorrentQueue(select, emptyMessage) {
  return run('Calcul des pièces du lot…', async () => {
    const selected = lot?.releases.filter(select) ?? [];
    if (!selected.length) return emptyMessage;
    return generateQueue(selected);
  });
}

$('generate').addEventListener('click', () => createTorrentQueue(
  release => edits.get(release.id).generate, 'Cochez les fiches à traiter.'));
$('generateMissing').addEventListener('click', () => createTorrentQueue(
  needsTorrent, 'Aucun torrent manquant dans la liste.'));

async function generateQueue(selected) {
  const tracker = metadataKey('tracker');
  const authorized = $('authorized').checked;
  const destination = cleanPath($('torrentDestination').value, false);
  if (!authorized) throw Error('Confirmez votre droit de partager ces releases');
  if (!tracker.apiKey && !tracker.useSaved) throw Error('Renseignez le tracker');
  const failures = [];
  let created = 0;
  let saved = 0;
  for (const [index, release] of selected.entries()) {
    if (stopCreation) break;
    $('status').textContent = 'Création ' + (index + 1) + '/' + selected.length + ' · ' + release.name;
    try {
      const result = await generate(release, tracker, authorized, destination,
        (index + 1) + '/' + selected.length + ' · ');
      if (result.cancelled) break;
      created++;
      if (result.savedPath) saved++;
      if (result.saveError) failures.push(release.name + ' · ' + result.saveError);
    }
    catch (error) { failures.push(release.name + ' · ' + error.message); }
  }
  render();
  const result = (stopCreation ? 'Lot arrêté. ' : '') + created + ' torrent(s) prêt(s) à exporter.' +
    (saved ? ' ' + saved + ' torrent(s) enregistré(s).' : '');
  if (failures.length) throw Error([result, ...failures].join(' — '));
  return result;
}

function save(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = node('a');
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

function makeNfo(release, edit) {
  const file = (edit.technicalFile ?? release.name).split('/').at(-1);
  const stem = file.replace(/\.[^.]+$/, '').replace(/[<>:"/\\|?*\x00-\x1f]/g, '_')
    .slice(0, 180).replace(/[. ]+$/, '') || 'release';
  let report = edit.technical.replace(/^## Données techniques\n/, '');
  const sourceGroup = attributesFor(edit).find(group => group.slug === 'source');
  const sourceIds = edit.attributes.get(edit.category)?.get('source');
  const confirmed = sourceGroup?.options.find(option => sourceIds?.includes(option.id))?.name;
  if (confirmed) report = report.replace(/^Source : .*$/m, 'Source : ' + confirmed + ' (confirmée)');
  const lines = [
    'FICHE TECHNIQUE',
    'Titre : ' + edit.title.trim().replace(/\s+/g, ' '),
    edit.imdb.trim() ? 'IMDb : ' + edit.imdb.trim() : '',
    edit.tmdb.trim() ? 'TMDB : ' + edit.tmdb.trim() : '',
    '',
    report
  ].filter((line, index) => line || index === 4);
  const contents = lines.join('\n').replace(/\r?\n/g, '\r\n') + '\r\n';
  return { contents, filename: stem + '.nfo' };
}

function downloadNfo(release, edit) {
  const { contents, filename } = makeNfo(release, edit);
  save(new Blob([contents], { type: 'text/plain;charset=utf-8' }), filename);
}

async function checkTorrentData(torrent) {
  checks.set(torrent.id, false);
  const result = await trackTorrentProgress('Vérification · ' + torrent.label, torrent.dataSize,
    operation => request('/verify', { id: torrent.id, operation }));
  if (result.cancelled) checks.delete(torrent.id);
  else checks.set(torrent.id, result.verified);
  return result;
}

function verifyTorrent(torrent) {
  return run('Lecture et vérification des fichiers…', async () => {
    try {
      const result = await checkTorrentData(torrent);
      if (result.cancelled) return 'Vérification annulée.';
      return result.verified ? 'Toutes les pièces correspondent.' : 'Le contenu local diffère du torrent.';
    } finally { render(); }
  });
}

function selectedTorrent(releaseId) {
  const torrentId = edits.get(releaseId)?.torrent;
  return candidates(releaseId).find(torrent => torrent.id === torrentId && torrent.seedPath);
}

$('verifySendOne').addEventListener('click', () => {
  const torrent = selectedTorrent(Number($('clientSendRelease').value));
  if (torrent) return verifyTorrent(torrent);
  $('status').textContent = 'Associez un torrent à cette fiche avant de vérifier ses données.';
});

$('verifySendMissing').addEventListener('click', () => run('Vérification des torrents…', async () => {
  const queue = lot.releases.map(release => selectedTorrent(release.id))
    .filter(torrent => torrent && checks.get(torrent.id) !== true);
  if (!queue.length) return 'Aucun torrent associé à vérifier.';
  let verified = 0;
  const failures = [];
  try {
    for (const [index, torrent] of queue.entries()) {
      if (stopCreation) break;
      $('status').textContent = 'Vérification ' + (index + 1) + '/' + queue.length + ' · ' + torrent.label;
      try {
        const result = await checkTorrentData(torrent);
        if (result.cancelled) break;
        if (result.verified) verified++;
        else failures.push(torrent.label + ' · données différentes');
      } catch (error) { failures.push(torrent.label + ' · ' + error.message); }
    }
  } finally { render(); }
  const summary = (stopCreation ? 'Vérification arrêtée. ' : '') + verified + '/' + queue.length + ' torrent(s) vérifié(s).';
  if (failures.length) throw Error([summary, ...failures].join(' — '));
  return summary;
}));

function renderTorrent(torrent, hashes) {
  const article = node('article');
  article.append(node('h3', torrent.label));
  if (torrent.problem) {
    article.append(node('p', torrent.problem, 'notice'));
    return article;
  }
  const annotations = [torrent.private ? 'Privé' : 'Sans indicateur privé'];
  if (hashes.get(torrent.hash) > 1) annotations.push('Info-hash en double');
  article.append(node('p', annotations.join(' · ')));
  if (torrent.savedPath) article.append(node('p', 'Enregistré dans ' + torrent.savedPath, 'muted'));
  const hash = node('p', undefined, 'muted');
  hash.append('Info-hash ', node('code', torrent.hash));
  article.append(hash);
  article.append(node('p', torrent.seedPath
    ? (lot.remote ? 'Dossier sur la seedbox : ' : 'Dossier de données local : ') + torrent.seedPath
    : 'Fichiers correspondants introuvables dans le dossier analysé.', torrent.seedPath ? 'muted' : 'notice'));
  if (checks.has(torrent.id)) {
    const verified = checks.get(torrent.id);
    article.append(node('p', verified ? 'Toutes les pièces correspondent.' : 'La vérification des données a échoué.',
      verified ? 'muted' : 'notice'));
  }
  const actions = node('div', undefined, 'actions');
  if (torrent.seedPath) {
    actions.append(button('Vérifier les données', () => verifyTorrent(torrent)));
  }
  actions.append(button('Exporter le .torrent', () => run('Préparation du fichier…', async () => {
    const blob = await request('/download', { id: torrent.id }, true);
    save(blob, torrent.label.split('/').at(-1));
  })));
  article.append(actions);
  return article;
}

function render() {
  $('workspace').hidden = false;
  $('prepareEmpty').hidden = true;
  updateSendSelection();
  const jump = $('releaseJump');
  const previous = jump.value;
  jump.replaceChildren(...lot.releases.map(release => new Option(release.name, release.id)));
  if ([...jump.options].some(option => option.value === previous)) jump.value = previous;
  $('releaseNavigation').hidden = !lot.releases.length;
  updateTorrentSelection();
  $('lotSourceScope').textContent = lot.root + ' · La source s’applique aux fiches sans source.';
  const report = lot.destinationReport;
  $('destinationScanStatus').textContent = report
    ? 'Dossier analysé : ' + report.folder + ' · ' + report.files + ' .torrent valide(s), ' +
      report.matched + ' release(s) associée(s).'
    : '';
  summaries = new Map();
  $('releases').replaceChildren(...lot.releases.map(renderRelease));
  displaySelectedRelease();
  if (!lot.releases.length) $('releases').append(node('p', 'Aucun fichier de release détecté.'));
  const { hashes } = updateReports();
  $('torrents').replaceChildren(...lot.torrents.map(torrent => renderTorrent(torrent, hashes)));
  if (!lot.torrents.length) $('torrents').append(node('p', 'Aucun torrent dans le lot.'));
  $('warningBox').hidden = !lot.warnings.length;
  $('warnings').replaceChildren(...lot.warnings.map(warning => node('li', warning)));
}

$('openRelease').addEventListener('click', () => openRelease($('releaseJump').value));
$('releaseJump').addEventListener('change', () => openRelease($('releaseJump').value));
$('showAllReleases').addEventListener('change', displaySelectedRelease);
for (const [id, offset] of [['previousRelease', -1], ['nextRelease', 1]]) {
  $(id).addEventListener('click', () => {
    const jump = $('releaseJump');
    const index = jump.selectedIndex + offset;
    if (index >= 0 && index < jump.options.length) openRelease(jump.options[index].value);
  });
}

function displaySelectedRelease() {
  const selected = $('releaseJump').value;
  const showAll = $('showAllReleases').checked;
  for (const article of $('releases').querySelectorAll('article[id^="release-"]')) {
    article.hidden = !showAll && article.id !== 'release-' + selected;
  }
}

function openRelease(id) {
  const article = $('release-' + id);
  if (!article) return;
  if ($('prepareScreen').hidden) showScreen('prepare');
  $('releaseJump').value = String(id);
  displaySelectedRelease();
  const details = $('release-details-' + id);
  for (const other of $('releases').querySelectorAll('details[id^="release-details-"][open]')) {
    if (other !== details) other.open = false;
  }
  details.open = true;
  details.querySelector('summary').focus({ preventScroll: true });
  article.scrollIntoView({ block: 'start' });
}

const picker = $('folderPicker');
let browseRequest;
let browsedFolder;
let pickerTarget = 'folder';
let pickerRemote = false;
let singleFile = false;

function showFingerprint(value) {
  fingerprint = value;
  $('sftpFingerprint').hidden = !value;
  $('sftpFingerprint').textContent = value
    ? 'Empreinte du serveur ' + value + '. Comparez-la à celle indiquée par votre hébergeur ou FileZilla avant de confirmer.'
    : '';
  $('sftpConnect').textContent = value ? 'Confirmer l’empreinte et connecter' : 'Connecter';
}

for (const id of ['sftpHost', 'sftpPort']) {
  $(id).addEventListener('input', () => showFingerprint(undefined));
}

function changeSource(folder, isRemote) {
  singleFile = false;
  if (!remote && isRemote) localFolder = $('folder').value;
  remote = isRemote;
  $('folder').value = folder;
  $('folderLabel').textContent = remote ? 'Dossier des releases sur la seedbox' : 'Dossier des releases sur ce PC';
  $('folder').placeholder = remote ? '/chemin/vers/les/releases' : 'C:\\Releases';
  $('sftpDisconnect').hidden = !remote;
  clearScannedLot();
}

function clearScannedLot() {
  $('workspace').hidden = true;
  $('prepareEmpty').hidden = false;
  $('releaseNavigation').hidden = true;
  $('destinationScanStatus').textContent = '';
  lot = undefined;
  edits.clear();
  checks.clear();
  seasonChoices.clear();
  updateSendSelection();
}

let hasSavedSeedbox = false;
function showSavedProfile(saved) {
  hasSavedSeedbox = saved;
  $('sftpSaved').hidden = !saved;
  $('sftpForget').hidden = !saved;
  $('sftpAutoConnect').disabled = !saved && !$('sftpRemember').checked;
}

const savedSeedboxReady = request('/sftp/profile', {}).then(profile => {
  if (!profile.saved) return;
  showSavedProfile(true);
  $('sftpAutoConnect').checked = profile.autoConnect === true;
  if (!$('sftpHost').value) {
    $('sftpHost').value = profile.host;
    $('sftpPort').value = profile.port;
    $('sftpUser').value = profile.username;
  }
  return profile;
}).catch(error => {
  $('status').textContent = error.message;
});

$('sftpRemember').addEventListener('change', () => {
  $('sftpAutoConnect').disabled = !hasSavedSeedbox && !$('sftpRemember').checked;
  if ($('sftpAutoConnect').disabled) $('sftpAutoConnect').checked = false;
});
$('sftpAutoConnect').addEventListener('change', () => {
  if (!hasSavedSeedbox) return;
  const enabled = $('sftpAutoConnect').checked;
  if (busy) { $('sftpAutoConnect').checked = !enabled; return; }
  return run('Enregistrement du démarrage automatique…', async () => {
    try {
      await request('/sftp/autoconnect', { enabled });
      return 'Préférence enregistrée.';
    } catch (error) { $('sftpAutoConnect').checked = !enabled; throw error; }
  });
});

async function connectSavedSeedbox() {
  const result = await request('/sftp/connect', { useSaved: true });
  if (result.fingerprint) throw Error('Vérifiez l’empreinte de la seedbox dans Fichiers.');
  $('sftpPassword').value = '';
  showFingerprint(undefined);
  changeSource(result.folder, true);
}

$('sftpSaved').addEventListener('click', () => run('Connexion à la seedbox…', async () => {
  await connectSavedSeedbox();
  return 'Seedbox connectée. Le dernier dossier analysé est renseigné.';
}));

$('sftpForget').addEventListener('click', () => run('Effacement du profil…', async () => {
  await request('/sftp/forget', {});
  $('sftpRemember').checked = false;
  $('sftpAutoConnect').checked = false;
  showSavedProfile(false);
  return 'Profil mémorisé effacé.';
}));

$('seedboxForm').addEventListener('submit', event => {
  event.preventDefault();
  const submitted = { host: $('sftpHost').value.trim(), port: Number($('sftpPort').value),
    username: $('sftpUser').value.trim(), password: $('sftpPassword').value, fingerprint,
    remember: $('sftpRemember').checked, autoConnect: $('sftpAutoConnect').checked };
  run('Connexion à la seedbox…', async () => {
    const result = await request('/sftp/connect', submitted);
    if (result.fingerprint) {
      if (submitted.host === $('sftpHost').value.trim() && submitted.port === Number($('sftpPort').value)) {
        showFingerprint(result.fingerprint);
      }
      return 'Vérifiez l’empreinte de la seedbox.';
    }
    $('sftpPassword').value = '';
    showFingerprint(undefined);
    if (result.saved) {
      showSavedProfile(true);
      $('sftpAutoConnect').checked = result.autoConnect;
    }
    changeSource(result.folder, true);
    return 'Seedbox connectée. Choisissez le dossier des releases.';
  });
});

$('sftpDisconnect').addEventListener('click', () => run('Fermeture de la connexion…', async () => {
  await request('/sftp/disconnect', {});
  changeSource(localFolder, false);
  return 'Seedbox déconnectée.';
}));

Promise.all([savedSeedboxReady, savedClientsReady]).then(([profile]) => {
  if (!profile?.autoConnect && !autoConnectClients.size) return;
  return run('Connexion automatique au démarrage…', async () => {
    const results = [];
    if (profile?.autoConnect) {
      try { await connectSavedSeedbox(); results.push('Seedbox connectée'); }
      catch (error) { results.push('Seedbox : ' + error.message); }
    }
    for (const id of autoConnectClients) {
      const name = rememberedClients.get(id);
      try {
        await request('/client/connect', { savedId: id });
        connectedClients.set(id, name);
        results.push(name + ' connecté');
      } catch (error) { results.push(name + ' : ' + error.message); }
    }
    renderClientList();
    updateSendSelection();
    return results.join(' · ');
  });
});

function cleanPath(value, isRemote = remote) {
  const cleaned = value.trim().replace(/^"(.*)"$/, '$1');
  return !isRemote && /^[a-z]:$/i.test(cleaned) ? cleaned + '\\' : cleaned;
}

async function browse(folder) {
  browseRequest?.abort();
  const controller = new AbortController();
  browseRequest = controller;
  browsedFolder = undefined;
  $('browseSelect').disabled = true;
  $('browseEntries').replaceChildren();
  $('fileFilter').value = '';
  $('fileFilter').disabled = true;
  $('browsePath').value = folder ?? '';
  $('browseStatus').textContent = 'Lecture des dossiers…';
  const isRemote = pickerRemote;
  const files = pickerTarget === 'file';
  try {
    const result = await request('/folders', { folder, remote: isRemote, files }, false,
      AbortSignal.any([controller.signal, AbortSignal.timeout(6000)]));
    if (controller.signal.aborted) return;
    browsedFolder = result.folder;
    $('browsePath').value = result.folder;
    const entries = document.createDocumentFragment();
    if (result.parent) entries.append(button('↑ Dossier parent', () => browse(result.parent)));
    for (const entry of result.folders) entries.append(button(entry.name, () => browse(entry.path)));
    for (const entry of result.files ?? []) {
      const item = button(entry.name, () => selectScanPath(entry.path, true));
      item.dataset.fileName = normalized(entry.name);
      entries.append(item);
    }
    $('browseEntries').append(entries);
    $('fileFilter').disabled = !result.files?.length;
    $('browseStatus').textContent = files ? (result.files.length ? 'Cliquez sur le fichier à préparer.' : 'Aucun fichier dans ce dossier.') :
      result.folders.length ? '' : 'Aucun sous-dossier';
    $('browseSelect').disabled = files;
  } catch (error) {
    if (controller.signal.aborted) return;
    $('browseStatus').textContent = error.name === 'TimeoutError'
      ? 'Ce dossier met trop de temps à répondre. Essayez un autre chemin.' : error.message;
    $('browseEntries').append(button(isRemote ? 'Revenir au dossier de connexion SFTP' : 'Revenir à mon dossier utilisateur',
      () => browse()));
  }
}

function applyPickerSelection(target, path) {
  if (target === 'folder' || target === 'file') return selectScanPath(path, target === 'file');
  const field = $(target);
  field.value = path;
  field.dispatchEvent(new Event('input'));
  picker.close();
}

function showFolderPicker(target, isRemote, initial) {
  pickerTarget = target;
  pickerRemote = isRemote;
  $('pickerTitle').textContent = target === 'file' ? 'Choisir un fichier' :
    target === 'torrentDestination' ? 'Choisir où enregistrer les torrents' : 'Choisir un dossier';
  $('browseSelect').hidden = target === 'file';
  $('fileFilterLabel').hidden = target !== 'file';
  picker.showModal();
  browse(initial || undefined);
}

function openPicker(target) {
  if (busy) return;
  if (target !== 'clientSendFolder' && target !== 'torrentDestination' && remote) {
    return showFolderPicker(target, true, cleanPath($('folder').value, true));
  }
  return run('Sélection du dossier ou du fichier…', async () => {
    const input = $(target === 'file' ? 'folder' : target);
    let initial = input.value || input.placeholder;
    let isRemote = false;
    if (target === 'clientSendFolder') {
      const mode = await request('/client/folder-mode', { clientId: $('clientSendTarget').value });
      isRemote = mode.remote;
      if (isRemote && !initial.startsWith('/')) initial = mode.folder;
    }
    initial = cleanPath(initial || '', isRemote);
    if (isRemote) {
      showFolderPicker(target, true, initial);
      return '';
    }
    const result = await request('/windows-picker', { kind: target === 'file' ? 'file' : 'folder', initial });
    if (!result.supported) showFolderPicker(target, false, initial);
    else if (result.path) applyPickerSelection(target, result.path);
    return '';
  });
}
// Le message d'état est en haut de la page : sans alerte, un refus passe
// inaperçu quand on vient de cliquer sur le bouton, tout en bas.
function refuseRename(message) {
  $('status').className = 'notice';
  $('status').textContent = message;
  alert(message);
}

const renameDialog = $('renamePicker');
let renameFolder;

function renameRowElements() {
  return [...$('renameRows').querySelectorAll('[data-original]')];
}

function openRemoteRename(folder) {
  run('Lecture du dossier distant…', async () => {
    const { rows } = await request('/rename-plan', { folder, remote: true });
    renameFolder = folder;
    $('renameRows').replaceChildren();
    $('renameStatus').className = '';
    $('renameStatus').textContent = rows.length
      ? 'Aucun fichier n’est modifié tant que vous n’avez pas cliqué sur « Appliquer ».'
      : 'Aucune vidéo trouvée directement dans ce dossier.';
    for (const row of rows) {
      const line = document.createElement('div');
      line.className = 'rename-row';
      line.dataset.original = row.original;
      const check = document.createElement('input');
      check.type = 'checkbox';
      check.checked = Boolean(row.proposed) && row.proposed !== row.original;
      check.disabled = !row.proposed;
      const label = document.createElement('p');
      label.textContent = row.original;
      const target = document.createElement('input');
      target.value = row.proposed || row.original;
      target.disabled = !row.proposed;
      target.setAttribute('aria-label', 'Nouveau nom pour ' + row.original);
      line.append(check, label, target);
      if (row.note) {
        const note = document.createElement('p');
        note.className = 'notice';
        note.textContent = row.note;
        line.append(note);
      }
      $('renameRows').append(line);
    }
    renameDialog.showModal();
    return '';
  });
}

$('renameCancel').addEventListener('click', () => renameDialog.close());
$('renameApply').addEventListener('click', () => {
  const rows = renameRowElements()
    .filter(line => line.querySelector('input[type=checkbox]').checked)
    .map(line => ({ original: line.dataset.original, target: line.querySelector('input:not([type=checkbox])').value.trim() }));
  if (!rows.length) {
    $('renameStatus').className = 'notice';
    $('renameStatus').textContent = 'Cochez au moins une ligne à renommer.';
    return;
  }
  if (!confirm('Renommer ' + rows.length + ' fichier(s) sur la seedbox ? Les torrents déjà créés sur ces fichiers ne retrouveront plus leurs données.')) return;
  renameDialog.close();
  run('Renommage sur la seedbox…', async () => {
    const { renamed } = await request('/rename-apply', { folder: renameFolder, remote: true, rows });
    clearScannedLot();
    return renamed + ' fichier(s) renommé(s). Cliquez sur Analyser pour relire le dossier.';
  });
});

function selectScanPath(path, file) {
  singleFile = file;
  if (file) {
    $('seriesPack').value = '';
    updateSeasonNumber();
  }
  $('folder').value = path;
  $('folderLabel').textContent = (file ? 'Fichier sélectionné' : 'Dossier des releases') +
    (remote ? ' sur la seedbox' : ' sur ce PC');
  picker.close();
}
function updateSeasonNumber() {
  const season = $('seriesPack').value === 'Saison complète';
  $('seasonNumberField').hidden = !season;
  $('seasonNumber').disabled = !season;
  $('seasonNumber').required = season;
}
$('seriesPack').addEventListener('change', () => {
  if (singleFile && $('seriesPack').value) {
    singleFile = false;
    $('folder').value = '';
    $('folderLabel').textContent = 'Dossier de la série';
  }
  updateSeasonNumber();
});
$('pick').addEventListener('click', () => openPicker('folder'));
$('pickFile').addEventListener('click', () => openPicker('file'));
$('renameMedia').addEventListener('click', () => {
  const folder = cleanPath($('folder').value, remote);
  // Un refus muet passait pour une panne : le motif est dit sur place.
  if (!folder) return refuseRename('Indiquez d’abord le dossier des vidéos, avec « Un dossier entier… ».');
  if (singleFile) return refuseRename('Le renommage porte sur un dossier entier : choisissez « Un dossier entier… », pas un fichier seul.');
  if (remote) return openRemoteRename(folder);
  if (lot && !confirm('Le renommage ferme l’aperçu en cours. Il faudra analyser le dossier à nouveau. Continuer ?')) return;
  run('Renommage ouvert dans une fenêtre séparée…', async () => {
    try {
      await metadataPreferencesReady;
      await request('/rename-media', { folder, ...metadataKey('tmdb') });
      return 'Renommage terminé. Cliquez sur Analyser pour relire le dossier.';
    } finally {
      clearScannedLot();
    }
  });
});
$('fileFilter').addEventListener('input', () => {
  const query = normalized($('fileFilter').value);
  const files = [...$('browseEntries').querySelectorAll('[data-file-name]')];
  if (!files.length) return;
  let visible = 0;
  for (const file of files) {
    file.hidden = !file.dataset.fileName.includes(query);
    if (!file.hidden) visible++;
  }
  $('browseEntries').scrollTop = 0;
  $('browseStatus').textContent = visible ? visible + ' fichier(s)' : 'Aucun fichier ne correspond.';
});
$('pickDestination').addEventListener('click', () => openPicker('torrentDestination'));
$('pickClientFolder').addEventListener('click', () => openPicker('clientSendFolder'));
$('browseForm').addEventListener('submit', event => {
  event.preventDefault();
  browse(cleanPath($('browsePath').value, pickerRemote) || undefined);
});
$('browseCancel').addEventListener('click', () => picker.close());
$('browseSelect').addEventListener('click', () => {
  if (!browsedFolder) return;
  applyPickerSelection(pickerTarget, browsedFolder);
});
picker.addEventListener('close', () => {
  if (!picker.open) browseRequest?.abort();
});

$('scan').addEventListener('submit', event => {
  event.preventDefault();
  if (lot && !confirm('Une nouvelle analyse remplace l’aperçu en cours. Continuer ?')) return;
  const auto = { technical: $('autoTechnical').checked, descriptions: $('autoDescriptions').checked };
  const seriesPack = $('seriesPack').value;
  const seasonNumber = $('seasonNumber').valueAsNumber;
  run(singleFile ? 'Analyse du fichier…' : 'Analyse du dossier…', async () => {
    const progress = new AbortController();
    const timer = setInterval(async () => {
      try {
        const { entries } = await request('/scan/status', {}, false,
          AbortSignal.any([progress.signal, AbortSignal.timeout(900)]));
        if (!progress.signal.aborted && entries > 0) {
          $('status').textContent = (singleFile ? 'Analyse du fichier… ' : 'Analyse du dossier… ') +
            number.format(entries) + ' entrées parcourues';
        }
      } catch {
        // The scan reports its own outcome.
      }
    }, 1000);
    try {
      const destination = cleanPath($('torrentDestination').value, false);
      lot = await request('/scan', { folder: cleanPath($('folder').value, remote), remote, singleFile,
        singleFolder: Boolean(seriesPack),
        destination: destination || (destinationLoaded ? '' : undefined) });
    } finally {
      clearInterval(timer);
      progress.abort();
    }
    edits.clear();
    checks.clear();
    seasonChoices.clear();
    $('showAllReleases').checked = false;
    $('releaseJump').replaceChildren();
    for (const id of lot.verifiedTorrentIds ?? []) checks.set(id, true);
    $('lotSource').value = '';
    $('lotActionStatus').textContent = '';
    for (const release of lot.releases) {
      const options = candidates(release.id);
      edits.set(release.id, { title: release.name, category: '', description: '', imdb: '', tmdb: '', remote: '', generate: false,
        namedSource: release.namedSource,
        attributes: new Map(),
        torrent: (options.find(torrent => torrent.private) ?? options[0])?.id ?? null });
      if (!seriesPack && release.files.length === 1) {
        const edit = edits.get(release.id);
        edit.episodeKey = episodeSeriesKey(release.name);
        if (edit.episodeKey) fillMediaCategory(edit, 'tv');
      }
      if (seriesPack) {
        const edit = edits.get(release.id);
        const edition = seriesPack === 'Saison complète' ? 'Saison ' + seasonNumber :
          seriesPack === 'Série complète' ? 'Intégrale' : seriesPack;
        const alreadyNamed = seriesPack === 'Saison complète'
          ? new RegExp('(?:^|[^a-z0-9])(?:saison[ ._-]*|s)0*' + seasonNumber + '(?![a-z0-9])', 'i').test(release.name)
          : normalized(release.name).includes(normalized(edition));
        if (!alreadyNamed) {
          edit.title += ' — ' + edition;
          edit.generatedPackTitle = edit.title;
        }
        edit.seriesPack = seriesPack;
        if (seriesPack === 'Saison complète') edit.seasonNumber = seasonNumber;
        edit.category = categories.find(category => normalized(category.name) === 'séries')?.id ?? '';
      }
    }
    render();
    showScreen('prepare');
    const outcome = await enrichLot(auto);
    if ((singleFile || seriesPack) && lot.releases.length === 1) openRelease(lot.releases[0].id);
    return outcome;
  });
});

function showPublishPanel() {
  showScreen('send');
  const panel = $('publishPanel');
  panel.open = true;
  $('publishSelected').focus({ preventScroll: true });
}

function clientResultMessage(result) {
  const messages = {
    started: 'Vérifié à 100 %. Partage démarré dans ruTorrent.',
    incomplete: 'Données incomplètes. Le torrent reste à l’arrêt.',
    timeout: 'Vérification trop longue. Consultez son état dans ruTorrent.',
    unavailable: 'Torrent ajouté. Vérification ou démarrage non confirmé par ruTorrent.'
  };
  return result.duplicate ? 'Torrent déjà présent dans ce client.' :
    messages[result.verification] ?? 'Ajouté à l’arrêt. Vérifiez les données dans le client, puis démarrez à 100 %.';
}

function clientFolderQueue(releases, referenceId) {
  const reference = selectedTorrent(referenceId);
  const referenceFolder = edits.get(referenceId)?.remote.trim();
  return releases.map(release => {
    const edit = edits.get(release.id);
    const torrent = selectedTorrent(release.id);
    const folder = edit.remote.trim() ||
      (referenceFolder && reference?.seedPath === torrent.seedPath ? referenceFolder : '');
    return { edit, torrent, folder };
  });
}

$('sendClientBatch').addEventListener('click', () => {
  if (busy || !lot) return;
  const status = $('clientSendStatus');
  const clientId = $('clientSendTarget').value;
  const selected = lot.releases.filter(release => edits.get(release.id).clientSelected && selectedTorrent(release.id));
  if (!selected.length || !connectedClients.has(clientId)) {
    status.textContent = 'Sélectionnez les torrents et un client BitTorrent connecté.';
    return;
  }
  const jobs = clientFolderQueue(selected, Number($('clientSendRelease').value));
  const folders = [...new Set(jobs.map(job => job.folder || job.torrent.seedPath))];
  if (!confirm('Envoyer ' + jobs.length + ' torrent(s) à ' + connectedClients.get(clientId) +
      ' ?\nDossiers :\n' + folders.join('\n') + '\nLa vérification ruTorrent peut prendre quelques minutes.')) return;
  return run('Envoi des torrents au client…', async () => {
    let added = 0;
    const failures = [];
    for (const [index, { edit, torrent, folder }] of jobs.entries()) {
      $('status').textContent = 'Envoi ' + (index + 1) + '/' + jobs.length + ' · ' + torrent.label;
      status.textContent = $('status').textContent;
      try {
        const result = await request('/client/add', { id: torrent.id, clientId, folder });
        edit.clientResult = clientResultMessage(result);
        edit.clientSelected = false;
        added++;
      } catch (error) {
        edit.clientResult = error.message;
        failures.push(torrent.label + ' · ' + error.message);
      }
    }
    renderClientBatch();
    const summary = added + '/' + jobs.length + ' torrent(s) transmis au client ou déjà présent(s).';
    status.textContent = [summary, ...failures].join(' — ');
    if (failures.length) throw Error(status.textContent);
    return summary;
  });
});

$('sendToClient').addEventListener('click', () => {
  const status = $('clientSendStatus');
  const releaseId = $('clientSendRelease').value;
  const edit = releaseId === '' ? undefined : edits.get(Number(releaseId));
  const torrent = edit && candidates(Number(releaseId)).find(item => item.id === edit.torrent);
  const clientId = $('clientSendTarget').value;
  if (!torrent?.seedPath || !clientId) {
    status.textContent = 'Sélectionnez un client et une fiche avec un torrent associé dans Préparer.';
    return;
  }
  const folder = edit.remote.trim();
  if (clientId !== 'export' && !confirm('Envoyer « ' + torrent.label + ' » à ' +
      connectedClients.get(clientId) + ' ?\nDossier : ' + (folder || torrent.seedPath) +
      '\nAvec ruTorrent, le partage démarre automatiquement si la vérification confirme 100 %.')) {
    status.textContent = 'Envoi au client annulé.';
    return;
  }
  run('Ajout au client BitTorrent…', async () => {
    status.textContent = 'Envoi en cours…';
    try {
      if (clientId === 'export') {
        const blob = await request('/download', { id: torrent.id }, true);
        save(blob, torrent.label.split('/').at(-1));
        return status.textContent = 'Torrent exporté. Ouvrez-le dans votre client et indiquez le dossier des données.';
      }
      status.textContent = 'Ajout au client. Avec ruTorrent, la vérification peut prendre plusieurs minutes…';
      const result = await request('/client/add', { id: torrent.id, clientId, folder });
      edit.clientResult = clientResultMessage(result);
      renderClientBatch();
      return status.textContent = edit.clientResult;
    } catch (error) {
      status.textContent = error.message;
      throw error;
    }
  });
});

$('showPublishPanel').addEventListener('click', showPublishPanel);
$('publishAllReady').addEventListener('click', () => {
  if (busy || !lot) return;
  const { titles, hashes } = updateReports();
  for (const release of lot.releases) {
    const edit = edits.get(release.id);
    edit.publish = !edit.published && !releaseReport(release, titles, hashes).issues.length;
  }
  render();
  $('publishSelected').click();
});
$('selectReadyToPublish').addEventListener('click', () => {
  if (!lot) return;
  const { titles, hashes } = updateReports();
  let count = 0;
  for (const release of lot.releases) {
    if (edits.get(release.id).published || releaseReport(release, titles, hashes).issues.length) continue;
    edits.get(release.id).publish = true;
    count++;
  }
  render();
  $('publishFeedback').textContent = count + ' fiche(s) prête(s) cochée(s).';
});
$('clearPublishSelection').addEventListener('click', () => {
  if (!lot) return;
  for (const edit of edits.values()) edit.publish = false;
  render();
  $('publishFeedback').textContent = 'Sélection d’envoi effacée.';
});

const savedPublishTokens = new Map();
function showPublishTokenStatus(destination) {
  if ($('publishDestination').value !== destination) return;
  const saved = savedPublishTokens.get(destination) === true;
  $('forgetPublishToken').hidden = !saved;
  $('publishTokenStatus').textContent = saved ? 'Jeton mémorisé sur ce compte Windows.' : '';
  $('publishToken').placeholder = saved ? 'Jeton mémorisé' : '';
}

async function loadPublishTokenStatus() {
  const destination = $('publishDestination').value;
  showPublishTokenStatus(destination);
  try {
    const { saved } = await request('/publish/token/status', { destination });
    savedPublishTokens.set(destination, saved);
    showPublishTokenStatus(destination);
  } catch (error) {
    if ($('publishDestination').value === destination) $('publishTokenStatus').textContent = error.message;
  }
}

$('publishDestination').addEventListener('change', () => {
  $('publishToken').value = '';
  for (const edit of edits.values()) { edit.category = ''; edit.attributes.clear(); }
  showCategories([]);
  loadPublishTokenStatus();
});
loadPublishTokenStatus();

for (const [id, forget] of [['rememberPublishToken', false], ['forgetPublishToken', true]]) {
  $(id).addEventListener('click', () => run('Mise à jour du jeton Veldra…', async () => {
    const destination = $('publishDestination').value;
    const field = $('publishToken');
    const apiToken = field.value.trim();
    try {
      const { saved } = await request('/publish/token', { destination, apiToken: forget ? undefined : apiToken, forget });
      savedPublishTokens.set(destination, saved);
      if ($('publishDestination').value === destination) field.value = '';
      showPublishTokenStatus(destination);
      const message = saved ? 'Jeton mémorisé sur ce compte Windows.' : 'Jeton mémorisé effacé.';
      if ($('publishDestination').value === destination) $('publishTokenStatus').textContent = message;
      return message;
    } catch (error) {
      if ($('publishDestination').value === destination) $('publishTokenStatus').textContent = error.message;
      throw error;
    }
  }));
}

$('connectVeldraCatalog').addEventListener('click', () => run('Connexion à Veldra…', async () => {
  const destination = $('publishDestination').value;
  const apiToken = $('publishToken').value.trim();
  const result = await request('/publish/catalog', { destination, apiToken, useSavedToken: !apiToken && savedPublishTokens.get(destination) === true });
  if (!result.ok) throw Error(result.error);
  showCategories(result.categories);
  $('publishTokenStatus').textContent = 'Connecté : ' + result.username + ' · catégories synchronisées';
  return 'Connecté à Veldra : ' + result.username;
}));
$('checkFusionUpdate').addEventListener('click', () => run('Recherche de mise à jour…', async () => {
  const reply = await request('/update/check', {});
  if (!reply.ok) throw Error(reply.error);
  const status = $('fusionUpdateStatus');
  status.replaceChildren(document.createTextNode(reply.available ? 'Version officielle ' + reply.available + ' disponible. ' : 'Moteur à jour (' + reply.current + ').'));
  if (reply.available && /^https:\/\/github\.com\/Veldra-opensource\/veldra-upload\/releases\//i.test(reply.page ?? '')) {
    const link = node('a', 'Voir la version officielle'); link.href = reply.page; link.target = '_blank'; link.rel = 'noopener noreferrer'; status.append(link);
  }
  return status.textContent;
}));

$('publishSelected').addEventListener('click', () => {
  const feedback = $('publishFeedback');
  if (!lot || busy) {
    feedback.textContent = busy ? 'Une opération est déjà en cours.' : 'Analysez un dossier avant l’envoi.';
    return;
  }
  const destination = $('publishDestination').value;
  const apiToken = $('publishToken').value.trim();
  const useSavedToken = !apiToken && savedPublishTokens.get(destination) === true;
  const selected = lot.releases.filter(release => edits.get(release.id).publish);
  const { titles, hashes } = updateReports();
  const setStatus = (edit, message) => {
    edit.publishStatus = message;
    edit.publishStatusElement.textContent = message;
  };
  const ready = selected.filter(release => {
    const edit = edits.get(release.id);
    const { issues } = releaseReport(release, titles, hashes);
    if (issues.length) setStatus(edit, 'Envoi en attente. ' + issues.join(' · '));
    return !issues.length;
  });
  feedback.className = 'notice';
  if ((!apiToken && !useSavedToken) || !ready.length) {
    feedback.textContent = !apiToken && !useSavedToken ? 'Renseignez le jeton API de la destination choisie.' :
      !selected.length ? 'Cochez « Inclure dans l’envoi Veldra » sur une fiche.' :
      releaseReport(selected[0], titles, hashes).issues.join(' · ');
    return;
  }
  const label = $('publishDestination').selectedOptions[0].textContent;
  if (!confirm('Envoyer ' + ready.length + ' fiche(s) vers ' + label +
      ' ? Confirmez que vous avez le droit de les partager.')) {
    feedback.textContent = 'Envoi annulé.';
    return;
  }
  run('Envoi vers ' + label + '…', async () => {
    let sent = 0;
    let firstError;
    for (const release of ready) {
      feedback.textContent = 'Envoi vers ' + label + '… ' + sent + ' fiche(s) envoyée(s).';
      const edit = edits.get(release.id);
      setStatus(edit, 'Envoi en cours…');
      try {
        const reply = await request('/publish/submit', {
          destination, apiToken, useSavedToken, confirmed: true, releaseId: release.id, torrentId: edit.torrent,
          fields: {
            title: edit.title, description: edit.description, category_id: edit.category,
            imdb_id: edit.imdb, tmdb_id: edit.tmdb
          },
          attributes: Object.fromEntries(attributesFor(edit).map(group => [group.slug, choicesFor(edit, group)])),
          nfo: edit.technical ? makeNfo(release, edit).contents : '',
          poster: edit.poster
        });
        if (!reply.ok) {
          firstError ??= reply.error;
          setStatus(edit, reply.error);
          if (reply.fatal) break;
          continue;
        }
        sent++;
        edit.published = true;
        edit.publish = false;
        setStatus(edit, (reply.status === 'active' ? 'En ligne' : 'En attente de modération') +
          ' · fiche ' + reply.id + (Number.isInteger(reply.seeders) ? ' · seeders : ' + reply.seeders : '') + (reply.warnings ? ' · avertissement à vérifier sur Veldra' : ''));
      } catch (error) {
        firstError ??= error.message;
        setStatus(edit, error.message);
        break;
      }
    }
    render();
    const summary = sent + ' fiche(s) envoyée(s) sur ' + ready.length + '.' +
      (selected.length > ready.length ? ' ' + (selected.length - ready.length) + ' fiche(s) à compléter.' : '') +
      (firstError ? ' ' + firstError : '');
    feedback.className = sent === selected.length ? 'muted' : 'notice';
    feedback.textContent = summary;
    return summary;
  });
});

$('export').addEventListener('click', () => {
  const { titles, hashes } = updateReports();
  const manifest = {
    version: 1,
    dossier: lot.root,
    avertissements: lot.warnings,
    releases: lot.releases.map(release => {
      const edit = edits.get(release.id);
      const { torrent, issues } = releaseReport(release, titles, hashes);
      return {
        source: release.name, fichiers: release.files, taille: release.size,
        titre: edit.title, categorie: edit.category, description: edit.description, imdbId: edit.imdb.trim() || null,
        tmdbId: edit.tmdb.trim() || null,
        attributsVeldra: Object.fromEntries(attributesFor(edit).map(group => [group.slug, choicesFor(edit, group)])
          .filter(([, values]) => values.length)),
        torrent: torrent ? { fichier: torrent.label, infoHash: torrent.hash, prive: torrent.private,
          dossierLocal: lot.remote ? null : torrent.seedPath,
          dossierDistant: edit.remote.trim() || (lot.remote ? torrent.seedPath : null),
          donneesVerifiees: checks.get(torrent.id) === true } : null,
        pointsAVerifier: issues
      };
    }),
    torrents: lot.torrents.map(torrent => ({ ...torrent, doublon: (hashes.get(torrent.hash) ?? 0) > 1 }))
  };
  save(new Blob([JSON.stringify(manifest, null, 2)], { type: 'application/json' }), 'veldra-lot.json');
});

