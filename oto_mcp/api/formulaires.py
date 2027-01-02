"""La route PUBLIQUE d'un formulaire — `GET|POST /f/{token}` (`docs/datastore.md`
§Formulaires publics).

Écrite à la main, hors de la couche capacité, et c'est sa nature : SANS jeton (le
secret est dans le chemin), une réponse HTML pour un navigateur. Elle ADAPTE seulement —
la décision vit dans `datastore/reception_formulaire.py`, appelée hors de la boucle
(`run_in_threadpool`).

- `GET` → l'HÔTE (`formulaire_page.hote`) : la page LIBRE de l'auteur dans un cadre
  isolé, sous une CSP dont le seul `connect-src` est cette adresse ;
  `Accept: application/json` → ce que rend `oto.load()` (champs, et les valeurs de SA
  ligne si `prefill`) ;
- `POST` (JSON seul) → une réception : `{"ok": true}` ou un refus nommé. La page
  dessine elle-même son merci et ses fautes.

Le chemin est dans la classe `sensible` de `limite_debit` (secret dans le chemin), et la
réception tient en plus son propre débit par adresse et le plafond du jour.

⚠️ **Aucun 5xx pour une raison métier** : chaque refus prévu a son code
(`FormRefus`). Le seul 500 dit une panne de notre côté, journalisée entière.
"""
from __future__ import annotations

import json
import logging

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from .. import client_trace, config
from ..datastore import formulaires as fm
from ..datastore import reception_formulaire as rf
from ..entetes_securite import CSP_DOC_PUBLIC
from . import formulaire_page as page

logger = logging.getLogger(__name__)

#: Le corps accepté, lu en flux et coupé au premier octet de trop.
CORPS_MAX = 64 * 1024

#: Le secret est dans le chemin : ni cache partagé, ni Referer, ni cadre.
_BASE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
         "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
         "X-Robots-Tag": "noindex, nofollow"}
#: Les réponses sans page de l'auteur (JSON, refus) : aucun script.
ENTETES = {**_BASE, "Content-Security-Policy": CSP_DOC_PUBLIC}

_MESSAGES = {
    "fr": {"form_not_found": ("gone", "Ce lien n'est pas valide."),
           "form_closed": ("closed", "Ce formulaire est fermé."),
           "link_used": ("closed", "Ce lien a déjà servi."),
           "form_not_published": ("closed", "Ce formulaire n'est pas encore en ligne."),
           "org_suspended": ("closed", "Ce formulaire n'est pas disponible.")},
    "en": {"form_not_found": ("gone", "This link is not valid."),
           "form_closed": ("closed", "This form is closed."),
           "link_used": ("closed", "This link has already been used."),
           "form_not_published": ("closed", "This form is not available yet."),
           "org_suspended": ("closed", "This form is not available.")},
}


def url_envoi(jeton: str) -> str:
    """L'adresse que l'hôte appelle — et la seule que sa CSP permet."""
    return config.public_base_url() + "/f/" + jeton


async def _lire_borne(request: Request) -> bytes | None:
    declare = request.headers.get("content-length")
    if declare and declare.isdigit() and int(declare) > CORPS_MAX:
        return None
    morceaux, total = [], 0
    async for morceau in request.stream():
        total += len(morceau)
        if total > CORPS_MAX:
            return None
        morceaux.append(morceau)
    return b"".join(morceaux)


def _veut_json(request: Request) -> bool:
    return "application/json" in (request.headers.get("accept") or "").lower()


def _json(payload: dict, statut: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=statut, headers=ENTETES)


def _refus_json(r: fm.FormRefus) -> JSONResponse:
    corps = {"error": r.code, "detail": r.message}
    if r.champs:
        corps["fields"] = r.champs
    return _json(corps, r.statut)


def _refus_html(r: fm.FormRefus, lang: str) -> HTMLResponse:
    titre, texte = _MESSAGES[lang].get(r.code, ("busy", r.message))
    return HTMLResponse(page.message(lang, titre, texte), status_code=r.statut,
                        headers=ENTETES)


async def form_view(request: Request) -> Response:
    jeton = str(request.path_params.get("token", ""))
    lang = page.langue(request.headers.get("accept-language"))
    if _veut_json(request):
        try:
            return _json(await run_in_threadpool(rf.apercu, jeton))
        except fm.FormRefus as r:
            return _refus_json(r)
    try:
        servie = await run_in_threadpool(rf.page_servie, jeton)
    except fm.FormRefus as r:
        return _refus_html(r, lang)
    cible = url_envoi(jeton)
    return HTMLResponse(page.hote(servie, cible, lang, CORPS_MAX),
                        headers={**_BASE, "Content-Security-Policy": page.csp_hote(cible)})


async def form_submit(request: Request) -> Response:
    jeton = str(request.path_params.get("token", ""))
    ct = (request.headers.get("content-type") or "").lower()
    if "application/json" not in ct:
        return _refus_json(fm.FormRefus(415, "unsupported_media_type",
                                        "Send the answers as JSON (`oto.submit`)."))
    brut = await _lire_borne(request)
    if brut is None:
        return _refus_json(fm.FormRefus(413, "payload_too_large",
                                        "The answers are too large."))
    try:
        data = json.loads(brut or b"{}")
    except (ValueError, RecursionError):
        return _refus_json(fm.FormRefus(400, "invalid_body", "The body is not JSON."))
    ip = client_trace.ip_de_requete(request)
    try:
        return _json(await run_in_threadpool(rf.recevoir, jeton, data, ip))
    except fm.FormRefus as r:
        return _refus_json(r)
    except Exception:  # noqa: BLE001 — le seul 500 : une panne de notre côté
        logger.exception("formulaire public : réception impossible")
        return _refus_json(fm.FormRefus(500, "form_failed",
                                        "Something failed on our side. Try again."))
