"""Analyse et renommage explicite des médias locaux."""
from __future__ import annotations

import os
import hashlib
import re
import stat
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import veldra_tmdb as tmdb

VIDEO = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts", ".webm", ".m2ts"}
BOOKS = {".epub", ".pdf", ".mobi", ".azw3"}
COMICS = {".cbz", ".cbr"}
AUDIO = {".mp3", ".m4b", ".flac", ".aac", ".m4a", ".ogg"}


def ordinary(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("Fichier non ordinaire.")
    return info


def snapshot(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def safe_part(value):
    value = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    return ".".join(re.findall(r"[A-Za-z0-9]+", value))


def token(name, pattern):
    match = re.search(pattern, name, re.I)
    return match.group(0) if match else ""


def epub_metadata(path):
    """Lit uniquement les petits documents XML de métadonnées dans un EPUB."""
    def read_xml(archive, name):
        info = archive.getinfo(name)
        if info.file_size > 256 * 1024:
            raise ValueError("Métadonnées volumineuses.")
        data = archive.read(info)
        if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
            raise ValueError("XML non accepté.")
        return ET.fromstring(data)
    try:
        with zipfile.ZipFile(path) as archive:
            container = read_xml(archive, "META-INF/container.xml")
            package = next(e.attrib["full-path"] for e in container.iter() if e.tag.split("}")[-1]=="rootfile")
            doc = read_xml(archive, package)
            values = {}
            for e in doc.iter():
                tag = e.tag.split("}")[-1]
                if tag in {"title", "creator", "language", "date"} and e.text and tag not in values:
                    values[tag] = e.text.strip()
            return values
    except (OSError, ValueError, KeyError, StopIteration, zipfile.BadZipFile, ET.ParseError, RuntimeError):
        return {}


SOURCE_PATTERN = r"\b(?:Blu[. _-]?Ray(?:[. _-]Remux)?|WEB[. _-]?DL|WEB[. _-]?Rip|WEB|BDRip|BRRip|HDTV|DVDRip|Remux)\b"
SOURCE_FORMATS = {"webdl":"WEB-DL","webrip":"WEBRip","bluray":"BluRay","blurayremux":"BluRay.Remux","remux":"Remux","web":"WEB","bdrip":"BDRip","brrip":"BRRip","hdtv":"HDTV","dvdrip":"DVDRip"}


def normalize_source(value):
    return SOURCE_FORMATS.get(re.sub(r"[^a-z]", "", str(value).lower()), "")


def source_tokens(value):
    return {normalize_source(m.group()) for m in re.finditer(SOURCE_PATTERN, str(value), re.I)} - {""}


def resolved(path):
    """Chemin complet, même là où le disque ne sait pas le résoudre.

    Certains volumes Windows — lecteurs réseau, montages rclone ou WinFsp —
    refusent la résolution du chemin final (WinError 1005, « le volume ne
    contient pas de système de fichiers connu »). Le chemin absolu suffit.
    """
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def source_identity(path, before):
    # Ignore filename when the filesystem supplies a persistent file ID.
    location = "" if before[1] else str(resolved(path))
    return hashlib.sha256(repr((location, before)).encode()).hexdigest()


def source_evidence(path, report=None, confirmed=""):
    if normalize_source(confirmed):
        return normalize_source(confirmed), "confirmée par l'utilisateur"
    evidence = {}
    def add(label, values):
        for value in values:
            if value:
                evidence.setdefault(value, []).append(label)
    add("nom du fichier", source_tokens(path.stem))
    add("dossier parent", source_tokens(path.parent.name))
    # Only the file's own NFO; never infer from another release.
    nfo = path.with_suffix(".nfo")
    try:
        before = ordinary(nfo)
        if before.st_size <= 256 * 1024:
            with nfo.open("rb") as handle:
                data = handle.read(256 * 1024 + 1)
            if len(data) <= 256 * 1024:
                text = data.decode("utf-8-sig", errors="replace")
                for line in text.splitlines():
                    match = re.match(r"^\s*(?:source|origine)\s*[:=]\s*(.*)$", line, re.I)
                    if match:
                        add("NFO associé", source_tokens(match[1]))
    except (OSError, ValueError):
        pass
    for value in (report or {}).get("sourceTags", []):
        add("métadonnées vidéo", source_tokens(value))
    if len(evidence) > 1 and "WEB" in evidence and set(evidence) <= {"WEB","WEB-DL","WEBRip"}:
        evidence.pop("WEB")
    if len(evidence) == 1:
        value, labels = next(iter(evidence.items()))
        return value, ("origine WEB non précisée" if value == "WEB" else "déclarée : " + ", ".join(labels))
    if evidence:
        return "", "indices contradictoires : vérification manuelle"
    return "", "inconnue : à renseigner"


def audio_naming(tracks):
    """Return only a common codec/layout, never infer an LFE from channel count."""
    codecs = {"eac3":"DDP", "ac3":"DD", "aac":"AAC", "dts":"DTS",
              "truehd":"TrueHD", "flac":"FLAC", "opus":"Opus", "mp3":"MP3"}
    tags = set()
    for track in tracks:
        codec = codecs.get(track.get("codec"))
        if not codec:
            return ""
        layout = track.get("layout") or ""
        layout = {"mono":"1.0", "stereo":"2.0"}.get(layout, layout)
        match = re.fullmatch(r"([1-9])\.([01])(?:\([^)]*\))?", layout)
        suffix = ""
        if match and int(match[1])+int(match[2]) == track.get("channels"):
            suffix = match[1]+"."+match[2]
        tags.add(codec+suffix)
    if len(tags) == 1:
        return tags.pop()
    return ""


def describe(path, probe=None, client=None, confirmed_source=''):
    extension = path.suffix.lower()
    name = path.stem
    kind = "video" if extension in VIDEO else "comic" if extension in COMICS else "audio" if extension in AUDIO else "book"
    fields = dict(kind=kind, title=name, author="", marker="", year="", language="", resolution="", platform="", source="", codec="", audio="", group="")
    notes = []
    if kind == "video":
        parsed = tmdb.parse_release_name(name)
        fields.update(title=parsed.query, year=str(parsed.year or ""))
        if parsed.season:
            fields["marker"] = f"S{parsed.season:02d}" + (f"E{parsed.episode:02d}" if parsed.episode else "")
            fields["year"] = ""
        fields["language"] = token(name, r"\b(?:MULTi|FRENCH)[. _-](?:VFF|VFI|VOF|VFQ)\b|\b(?:MULTi|TRUEFRENCH|FRENCH|VOSTFR|VFF|VFI|VOF|VFQ|VO)\b")
        fields["resolution"] = token(name, r"\b(?:480p|576p|720p|1080[pi]|1440p|2160p)\b")
        report = {}
        fields["platform"] = token(name, r"\b(?:NF|AMZN|DSNP|HMAX|ATVP)\b")
        fields["codec"] = token(name, r"\b(?:x26[45]|H[. _-]?26[45]|HEVC|AV1)\b")
        fields["audio"] = token(name, r"\b(?:DDP|DD|E-AC3|AC3|AAC|DTS(?:-HD)?|TrueHD|FLAC|Opus|MP3)(?:[ .]?[1257]\.[01])?\b")
        group = re.search(r"(?i)(?:x26[45]|h26[45]|hevc|av1)-([A-Za-z0-9][A-Za-z0-9_-]*)$", name)
        fields["group"] = group.group(1) if group else ""
        if probe:
            try:
                report = probe(path)
                detected = report.get("detected", {})
                for field, key in (("resolution","resolution"),("codec","codec-video"),("language","langue-audio")):
                    values = detected.get(key, [])
                    if len(values)==1:
                        value = str(values[0])
                        if field=="codec":
                            value = {"x264 / H.264":"H264","x264 / AVC":"H264","x265 / HEVC":"H265","H.264 / AVC":"H264","H.265 / HEVC":"H265"}.get(value,value.split(" / ")[0])
                        if field=="resolution": value=value.split(" / ")[-1]
                        if field=="language": value=value.split(" (")[0]
                        if field=="language" and fields["language"]:
                            if value.casefold()=="multi" and fields["language"].casefold().startswith("multi"):
                                continue
                            if fields["language"].upper() in {"VOF","VFF","VFQ","VFI","VOSTFR","TRUEFRENCH"} and value.upper() in {"VFF","VFQ","VO","VOSTFR"}:
                                continue
                        if field=="codec" and fields["codec"] and value.lower() in {"x264","x265","h264","h265"} and re.sub(r"[. _-]","",fields["codec"].lower()) in ({"h264","x264"} if value.lower() in {"x264","h264"} else {"h265","x265","hevc"}):
                            continue
                        fields[field]=value
                audio_tag = audio_naming(report.get("audioTracks", []))
                if audio_tag and (not fields["audio"] or fields["audio"].casefold() == re.sub(r"\d+\.\d+$", "", audio_tag).casefold()):
                    fields["audio"] = audio_tag
                elif not fields["audio"]:
                    audio = detected.get("codec-audio", [])
                    if len(audio)==1:
                        fields["audio"] = {"E-AC3 / DD+":"DDP","AC3 / DD":"DD"}.get(audio[0],audio[0])
                notes.append("Métadonnées vidéo lues")
            except (OSError, ValueError):
                notes.append("Analyse technique indisponible")
        fields["source"], fields["source_status"] = source_evidence(path, report, confirmed_source)
        if client:
            try:
                candidates=tmdb_candidates(client,parsed.query,parsed.kind,parsed.year)
                exact=[m for m in candidates if title_key(parsed.query) in {title_key(t) for t in [m["title"],m["original"],*m.get("aliases",[])]}]
                if parsed.year:
                    exact = [m for m in exact if m["year"] == str(parsed.year)]
                fields["tmdb_candidates"] = candidates
                if len(exact)==1 and exact[0]["year"]:
                    fields["title"]=exact[0]["title"]
                    if exact[0]["year"]: fields["year"]=exact[0]["year"]
                    notes.append("Titre et année TMDB confirmés" if exact[0]["year"] else "Titre TMDB confirmé")
                else:
                    notes.append("TMDB : plusieurs résultats ou correspondance incertaine" if candidates else "TMDB : aucun résultat")
            except tmdb.TmdbError as exc:
                notes.append("TMDB indisponible : " + str(exc))
        else:
            notes.append("TMDB : clé non renseignée")
    elif extension==".epub":
        meta=epub_metadata(path)
        fields["title"]=meta.get("title",name)
        fields["author"]=meta.get("creator","")
        lang=meta.get("language","").split("-")[0].lower()
        fields["language"]={"fr":"FRENCH","en":"ENGLISH","es":"SPANISH","de":"GERMAN","it":"ITALIAN"}.get(lang,"")
        fields["year"]=str(meta.get("date",""))[:4] if re.match(r"^\d{4}",meta.get("date","")) else ""
        if meta: notes.append("Métadonnées EPUB lues")
    fields["language"]=re.sub(r"^MULTI", "MULTi", fields["language"].upper())
    fields["source"]={"webdl":"WEB-DL","webrip":"WEBRip","bluray":"BluRay","blurayremux":"BluRay.Remux","remux":"Remux","web":"WEB"}.get(re.sub(r"[^a-z]","",fields["source"].lower()), fields["source"])
    fields["codec"]=re.sub(r"[. _-]","",fields["codec"])
    return fields, "; ".join(notes)


def title_key(value):
    value = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(ch for ch in value if ch.isalnum())


def tmdb_candidates(client, query, kind, year=None):
    """Use a bounded search and confirm alternate titles only from TMDB."""
    params={"query": query, "language": client.language, "include_adult": "false"}
    if year:
        params["year" if kind=="movie" else "first_air_date_year"]=year
    data=client._get(f"/search/{kind}",params)
    items=data.get("results") or []
    if not items and year:
        params.pop("year" if kind=="movie" else "first_air_date_year")
        items=client._get(f"/search/{kind}",params).get("results") or []
    if not items and kind=="movie":
        kind="tv"
        params.pop("year",None)
        items=client._get("/search/tv",params).get("results") or []
    results=[]
    seen=set()
    key=title_key(query)
    for index,item in enumerate(items[:20]):
        title=item.get("title") or item.get("name") or ""
        original=item.get("original_title") or item.get("original_name") or ""
        date=item.get("release_date") or item.get("first_air_date") or ""
        item_id=item.get("id")
        if type(item_id) is int and item_id>0:
            if item_id in seen:
                continue
            seen.add(item_id)
        aliases=[]
        # Retrieve details for missing dates and alternate titles on top results.
        if type(item_id) is int and item_id>0 and index<5 and (not date or key not in {title_key(title),title_key(original)}):
            try:
                detail=client._get(f"/{kind}/{item_id}",{"language":client.language,"append_to_response":"alternative_titles"})
                date=detail.get("release_date") or detail.get("first_air_date") or date
                alternatives=detail.get("alternative_titles") or {}
                aliases=[str(a["title"]) for a in (alternatives.get("titles") or alternatives.get("results") or [])[:100] if isinstance(a,dict) and a.get("title")]
            except tmdb.TmdbError:
                pass
        match_year=str(date)[:4]
        if title:
            results.append({"title":str(title),"original":str(original),"year":match_year if match_year.isdigit() else "", "aliases":aliases, "kind":kind})
    return results


def propose(fields, extension):
    if fields["kind"]=="video":
        parts=[safe_part(fields["title"]), fields["marker"] or fields["year"],fields["language"],fields["resolution"],fields["platform"],fields["source"],fields["audio"],fields["codec"]]
    else:
        parts=[safe_part(fields["author"]),safe_part(fields["title"]),fields["marker"],fields["year"],fields["language"],"AUDIOBOOK" if fields["kind"]=="audio" else "",extension[1:].upper()]
    return ".".join(str(v) for v in parts if v) + ("-"+fields["group"] if fields["group"] else "") + extension


def validate_name(name, extension):
    if not isinstance(name,str) or not 1<=len(name)<=255 or re.search(r'[\\/:*?"<>|\x00-\x1f]',name) or name.endswith((" ",".")):
        raise ValueError("Nom de fichier invalide.")
    if re.match(r"(?i)^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)",name) or Path(name).suffix.lower()!=extension.lower():
        raise ValueError("Nom réservé ou extension modifiée.")
    return name


def apply_plan(root, entries, edits):
    """Valide toutes les cibles avant modification; Windows refuse les écrasements."""
    if not isinstance(edits,dict): raise ValueError("Sélection invalide.")
    plan=[]; targets=set()
    for key,name in edits.items():
        if key not in entries: raise ValueError("Fichier inconnu.")
        path, before=entries[key]
        if path.parent!=root or snapshot(ordinary(path))!=before: raise ValueError("Le fichier source a changé.")
        name=validate_name(name,path.suffix)
        if name.casefold()==path.name.casefold(): continue
        target=root/name
        if name.casefold() in targets or os.path.lexists(target): raise ValueError("Un nom cible existe déjà ou est en double.")
        targets.add(name.casefold());plan.append((path,target,before))
    count=0
    for path,target,before in plan:
        if snapshot(ordinary(path))!=before or os.path.lexists(target): raise ValueError(f"Un fichier a changé. {count} renommage(s) effectué(s).")
        try:
            os.rename(path,target)
            count+=1
        except OSError as exc:
            raise ValueError(f"Renommage interrompu. {count} fichier(s) renommé(s).") from exc
    return count
