#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Connexion automatique (« Se connecter avec Veldra »).

Le parcours, entièrement côté site :

1. l'application tire un secret aléatoire (`verifier`) et n'en montre au
   site que l'empreinte (`challenge`, SHA-256 en base64url : PKCE, RFC 7636) ;
2. dans le navigateur intégré, le membre se connecte au site lui-même puis
   ouvre `/application/veldra-upload/autoriser/<challenge>` et accepte ;
3. le site affiche `/application/autorisee?code=…` : l'application lit le
   code dans l'adresse de la page (jamais dans son contenu) ;
4. elle échange code + secret sur `POST /api/v1/application/jeton` et reçoit
   un jeton limité à « Publier des torrents ».

L'application ne lit à aucun moment les champs du formulaire de connexion,
ni le mot de passe, ni le code secret, ni les cookies du site. Un code
intercepté est inutilisable sans le secret, qui ne quitte pas la mémoire.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Optional

CLIENT_ID = "veldra-upload"
AUTHORIZE_PATH = f"/application/{CLIENT_ID}/autoriser/"
GRANTED_PATH = "/application/autorisee"
DENIED_PATH = "/application/refusee"
EXCHANGE_PATH = "/api/v1/application/jeton"
CODE_PREFIX = "veldra-app:"


class AppLoginError(RuntimeError):
    pass


@dataclass
class Pkce:
    verifier: str
    challenge: str


def challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def new_pkce() -> Pkce:
    # 48 octets → 64 caractères base64url, dans les bornes 43–128 de la RFC.
    verifier = secrets.token_urlsafe(48)
    return Pkce(verifier, challenge_for(verifier))


def authorize_url(base_url: str, pkce: Pkce) -> str:
    return base_url.rstrip("/") + AUTHORIZE_PATH + pkce.challenge


def same_site(base_url: str, url: str) -> bool:
    base = urllib.parse.urlsplit(base_url)
    other = urllib.parse.urlsplit(url)
    return (base.scheme, (base.hostname or "").lower(), base.port) == (
        other.scheme, (other.hostname or "").lower(), other.port
    )


def callback_code(base_url: str, url: str) -> Optional[str]:
    """Code d'autorisation si `url` est la page « autorisée » du site."""
    if not same_site(base_url, url):
        return None
    parts = urllib.parse.urlsplit(url)
    if parts.path.rstrip("/") != GRANTED_PATH:
        return None
    values = urllib.parse.parse_qs(parts.query).get("code") or []
    code = values[0] if values else ""
    if not code.startswith(CODE_PREFIX) or len(code) > 128:
        return None
    return code


def is_denied_page(base_url: str, url: str) -> bool:
    return same_site(base_url, url) and urllib.parse.urlsplit(url).path.rstrip("/") == DENIED_PATH


SITE_SESSION_PATH = "/api/v1/application/session-site"
OPEN_SESSION_PATH = "/application/ouvrir-session"
OPEN_SESSION_HEADER = "X-Veldra-Upload"


class ScopeMissing(AppLoginError):
    """Le jeton n'a pas la portée « Ouvrir le site dans Veldra Upload »."""


def site_session_code(base_url: str, token: str, timeout: float = 30.0) -> str:
    """Code à usage unique pour ouvrir le site dans le navigateur intégré.

    Le jeton part dans l'en-tête Authorization, jamais dans une adresse.
    """
    request = urllib.request.Request(
        base_url.rstrip("/") + SITE_SESSION_PATH,
        data=b"",
        method="POST",
        headers={"Accept": "application/json", "Authorization": f"Bearer {token}", "User-Agent": "VeldraUpload"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - https imposé en amont
            payload = json.loads(response.read(16 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read(16 * 1024).decode("utf-8"))
        except (ValueError, OSError, AttributeError):
            body = {}
        message = str(body.get("message") or "") if isinstance(body, dict) else ""
        if exc.code == 403 and isinstance(body, dict) and body.get("error") == "portee_insuffisante":
            raise ScopeMissing(message or "Ce jeton ne peut pas ouvrir le site.") from None
        if exc.code in (404, 405):
            raise AppLoginError("Ce site ne permet pas encore d'ouvrir la session depuis Veldra Upload.") from None
        raise AppLoginError(message or f"Le site a refusé (HTTP {exc.code}).") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise AppLoginError(f"Site injoignable : {exc.__class__.__name__}") from None
    code = str(payload.get("code") or "") if isinstance(payload, dict) else ""
    if not code.startswith("veldra-site:"):
        raise AppLoginError("Réponse inattendue du site.")
    return code


def exchange(base_url: str, code: str, verifier: str, device: str, timeout: float = 30.0) -> tuple[str, str]:
    """Échange le code contre un jeton. Retourne (jeton, pseudo)."""
    body = urllib.parse.urlencode({"code": code, "code_verifier": verifier, "device": device}).encode("ascii")
    request = urllib.request.Request(
        base_url.rstrip("/") + EXCHANGE_PATH,
        data=body,
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "VeldraUpload",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - https imposé en amont
            payload = json.loads(response.read(64 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read(16 * 1024).decode("utf-8")).get("message", "")
        except (ValueError, OSError, AttributeError):
            message = ""
        if exc.code == 404:
            message = message or "Ce site ne propose pas encore la connexion automatique. Collez un jeton à la place."
        raise AppLoginError(message or f"Le site a refusé l'autorisation (HTTP {exc.code}).") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise AppLoginError(f"Site injoignable : {exc.__class__.__name__}") from None
    token = str(payload.get("token") or "") if isinstance(payload, dict) else ""
    if not token:
        raise AppLoginError("Réponse inattendue du site.")
    return token, str(payload.get("username") or "")
