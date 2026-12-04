"""Pont local entre l’interface de préparation et le moteur officiel Veldra Upload."""
from __future__ import annotations
import base64
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
import veldra_upload as core
import veldra_update as updater

DESTINATIONS = {"production": "https://veldra.cc"}
MAX_INPUT = 8 * 1024 * 1024


def _bytes(encoded, limit):
    if not isinstance(encoded, str) or len(encoded) > 4 * ((limit + 2) // 3):
        raise ValueError("Pièce jointe trop volumineuse.")
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > limit:
        raise ValueError("Pièce jointe trop volumineuse.")
    return raw


def dispatch(data, state_root=None):
    action = data.get("action")
    if action == "update":
        release = updater.check_for_update(core.__version__)
        return {"ok": True, "current": core.__version__, "available": release.version if release else None,
                "page": release.page_url if release else None}
    destination = data.get("destination")
    token = data.get("token")
    if destination not in DESTINATIONS or not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]{1,512}", token):
        raise ValueError("Destination ou jeton API invalide.")
    config = core.Config(base_url=DESTINATIONS[destination], token=token, default_category=None)
    account = core.fetch_account(config)
    refusal = account.blocking_reason()
    if refusal:
        return {"ok": False, "error": refusal, "fatal": True}
    catalog = core.fetch_catalog(config)
    if action == "catalog":
        categories = []
        for category in catalog.categories.values():
            if category.can_upload:
                categories.append({"id": str(category.id), "name": category.name, "groups": [
                    {"slug": group.slug, "name": group.name, "required": group.required, "multiple": group.multiple,
                     "options": [{"id": str(vid), "name": name} for vid, (_, name) in group.values.items()]}
                    for group in category.groups]})
        return {"ok": True, "categories": categories, "username": account.username}
    if action != "publish" or data.get("confirmed") is not True or data.get("verified") is not True:
        raise ValueError("Confirmez la publication et vérifiez les données du torrent.")
    raw = _bytes(data.get("torrent"), core.MAX_TORRENT_BYTES)
    fields = data.get("fields")
    if not isinstance(fields, dict):
        raise ValueError("Fiche invalide.")
    category = str(fields.get("category_id", ""))
    if not category.isdigit() or int(category) not in catalog.categories:
        raise ValueError("Catégorie absente du catalogue actuel.")
    override = {key: fields.get(key, "") for key in ("title", "description", "imdb_id", "tmdb_id")}
    if any(not isinstance(v, str) for v in override.values()) or not override['title'].strip() or not override['description'].strip():
        raise ValueError("Titre et description obligatoires.")
    override["category"] = category
    attrs = data.get("attributes", {})
    if not isinstance(attrs, dict):
        raise ValueError("Attributs invalides.")
    value_ids = []
    groups = {g.slug: g for g in catalog.categories[int(category)].groups}
    for slug, values in attrs.items():
        if not isinstance(values, list) or any(not isinstance(v, str) or not v.isdigit() for v in values):
            raise ValueError("Identifiants d’attributs invalides.")
        if not values:
            continue
        group = groups.get(slug)
        if group is None or any(int(v) not in group.values for v in values):
            raise ValueError("Attribut absent de sa catégorie actuelle.")
        value_ids.extend(values)
    override["attributes"] = ",".join(value_ids)
    with tempfile.TemporaryDirectory(prefix="veldra-fusion-") as tmp:
        path = Path(tmp) / "release.torrent"
        path.write_bytes(raw)
        meta = core.read_torrent(path)
        if meta.info_hash != data.get("hash") or not meta.private:
            raise ValueError("Le torrent associé a changé ou n’est pas privé.")
        nfo = data.get("nfo", "")
        if nfo:
            if not isinstance(nfo, str) or len(nfo.encode('utf-8')) > core.MAX_NFO_BYTES:
                raise ValueError("NFO trop volumineux.")
            path.with_suffix('.nfo').write_text(nfo, encoding='utf-8')
        poster = data.get("poster")
        if poster:
            image = _bytes(poster, 2 * 1024 * 1024)
            if not (image.startswith(b'\xff\xd8\xff') and image.endswith(b'\xff\xd9')):
                raise ValueError("Affiche JPEG invalide.")
            path.with_suffix('.jpg').write_bytes(image)
        item = core.build_preview(config, path, Path(path.name), {path.name: override}, None, catalog)
        if item.error or item.meta is None or item.category_id is None:
            raise ValueError(item.error or "Fiche invalide.")
        root = Path(state_root) if state_root else Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'VeldraUploadFusion'
        root.mkdir(parents=True, exist_ok=True)
        # Ne jamais partager l’état entre destinations ou comptes.
        identity = hashlib.sha256((destination + '\0' + account.username).encode()).hexdigest()[:24]
        state_path = root / ('state-' + identity + '.json')
        state = core.load_state(state_path)
        previous = state['uploads'].get(meta.info_hash)
        if previous:
            return {"ok": False, "fatal": False, "error": "Ce torrent a déjà été traité. Vérifiez son état sur Veldra avant tout nouvel envoi."}
        result = core.send_item(config, item, state['uploads'], state, state_path)
        if result.counter in ('sent', 'pending') and result.torrent_id not in ('', None):
            # Le suivi du tracker reste assuré par le moteur officiel.
            seeder = core.check_seeders_after_upload(config, [result.torrent_id]).get(result.torrent_id)
            return {"ok": True, "id": result.torrent_id, "status": "pending" if result.counter == "pending" else "active",
                    "warnings": bool(result.message), "seeders": seeder}
        return {"ok": False, "error": result.message or result.label, "fatal": result.fatal or result.report_status == 'uncertain'}


def main():
    core.configure_stdout()
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError("Demande trop volumineuse.")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Demande invalide.")
        with contextlib.redirect_stdout(sys.stderr):
            result = dispatch(data)
    except (ValueError, OSError, SystemExit, updater.UpdateError, core.TransportError) as exc:
        result = {"ok": False, "error": str(exc)[:500] or "Opération refusée.", "fatal": True}
    except Exception:
        result = {"ok": False, "error": "Erreur interne du moteur Veldra.", "fatal": True}
    # Never include the supplied API token in diagnostic output.
    secret = data.get('token') if 'data' in locals() and isinstance(data, dict) else None
    if isinstance(secret, str) and secret and isinstance(result.get('error'), str):
        result['error'] = result['error'].replace(secret, '[masqué]')
    print(json.dumps(result, ensure_ascii=True), flush=True)
    return 0

