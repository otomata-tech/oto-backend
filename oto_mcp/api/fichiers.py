"""Handlers des LIENS DE FICHIERS servis par l'instance (`liens_fichiers.py`) —
`GET /api/files/{token}` (une lecture) et `PUT /api/files/part/{token}` (une partie d'un
gros dépôt, `large_uploads`).

Ils n'existent que pour qu'un lien de fichier vive sous le domaine de l'instance
(`OTO_MCP_FILES_BASE_URL`) : un bac à sable à liste de sortie n'ouvre alors que lui, pas
l'hôte régional du stockage objet partagé par tous ses clients. Ils ne décident RIEN :

1. le jeton de l'adresse (`typ` de sa famille, signature, échéance) rend les paramètres
   exacts de la présignature qu'il remplace, ou `403 invalid_or_expired_token` ;
2. la route refait CETTE présignature au stockage, pour `_SIGNATURE_S` secondes
   (`media_store.url_presignee_du_stockage`) ;
3. elle relaie la requête EN FLUX (`httpx`, asynchrone : rien ne tient la boucle ni un
   fil, aucun fichier n'est tenu en mémoire) et rend la réponse du stockage — statut,
   longueur, plages — sous `Cache-Control: private, no-store` ;
4. le type et la disposition servis sont décidés par la ROUTE (`_type_servi`), pas repris
   du stockage : seuls les types de la table de service et les textes passifs passent
   sous leur nom, tout le reste part en `application/octet-stream`, en téléchargement,
   et toute lecture hors PDF porte `Content-Security-Policy: sandbox`.

Un lien ne peut donc rien de plus que l'URL présignée qu'il remplace : même objet, même
opération, même échéance, réutilisable comme elle jusque-là — et il sert un type actif
moins volontiers qu'elle (point 4).

**Pas de JWT**, comme `/api/upload/{token}` : le jeton fait foi. Il ne s'écrit nulle part :
le paramètre de route `{token}` est masqué au journal d'appels et au journal d'accès
(`journal_secrets.declare_routes`), et le relais ne journalise que des statuts.

Une partie (`PUT`) se borne AVANT le moindre octet relayé : `Content-Length` exigé (411)
et égal à la longueur scellée (400 `bad_part_size`) — c'est la longueur que la signature
du stockage porte —, puis comptée pendant le relais.

CORS : l'origine de l'instance (la page d'upload d'un gros fichier `PUT` ses parties ici
quand la base des liens est un autre hôte) et les origines déclarées
(`OTO_MCP_CORS_ORIGINS`), sans cookie.
"""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

import httpx
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response

from .. import config, liens_fichiers, media_store
from ..capabilities._types import ContratDeRoute, DeclaredError
from .base import _file, _file_stream, _json_error

logger = logging.getLogger(__name__)

# La présignature refaite à chaque requête ne sert qu'au relais, à l'instant : elle n'a
# pas à vivre plus que le temps d'ouvrir la connexion au stockage.
_SIGNATURE_S = 60
_DELAIS = httpx.Timeout(connect=10.0, read=60.0, write=60.0, pool=10.0)
# Ce que le client demande et que le stockage sait servir : plages et validations.
_ENTETES_DEMANDES = ("range", "if-range", "if-none-match", "if-modified-since")
# Ce que le stockage répond et que le client lit.
_ENTETES_RENDUS = ("content-type", "content-length", "content-range", "accept-ranges",
                   "content-disposition", "content-encoding", "content-language",
                   "etag", "last-modified")
_STATUTS_SERVIS = frozenset({200, 206, 304})
_PROTECTION = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
               "X-Content-Type-Options": "nosniff"}
# Ce qu'une lecture sert SOUS SON TYPE : les types de la table de service des fichiers
# (`media_store.servi_en_ligne` : image, PDF, audio, vidéo) et les textes passifs. Tout
# autre type — HTML, SVG, script, ou un objet écrit avant la neutralisation par
# `type_servi`, ou présigné sans `content_type` — part neutre et en téléchargement :
# la base des liens peut être l'origine de l'instance (`OTO_MCP_FILES_BASE_URL` =
# `OTO_MCP_PUBLIC_URL`), et un contenu fourni par un utilisateur ne doit jamais s'y
# exécuter. La règle est celle de la ROUTE, pas du stockage.
_TEXTES_PASSIFS = frozenset({"text/plain", "text/csv"})
# Hors PDF (que le lecteur intégré d'un navigateur ne rend pas sous `sandbox`), toute
# lecture est servie sous une CSP qui interdit script, formulaire et même origine.
_CSP_BAC_A_SABLE = "sandbox"
_PHRASE_JETON = ("This file link is unreadable, altered or expired: ask for the file "
                 "again to get a new one.")


def _client_amont() -> httpx.AsyncClient:
    """Le client du relais vers le stockage, un par requête (fermé avec elle)."""
    return httpx.AsyncClient(timeout=_DELAIS)


def _origine_de(url: str) -> str:
    morceaux = urlsplit(url)
    return f"{morceaux.scheme}://{morceaux.netloc}"


def _cors(request: Request) -> dict[str, str]:
    """Les en-têtes CORS d'une réponse de lien : l'origine de l'instance ou une origine
    déclarée, sans cookie (le jeton fait foi). `base._file*` y ajoute ceux des
    origines déclarées."""
    origine = request.headers.get("origin")
    if not origine:
        return {}
    if origine != _origine_de(config.public_base_url()) and origine not in config.cors_origins():
        return {}
    return {"Access-Control-Allow-Origin": origine, "Vary": "Origin",
            "Access-Control-Expose-Headers": ("Content-Disposition, Content-Length, "
                                              "Content-Range, Accept-Ranges, ETag")}


def _refus(request: Request, reponse: Response) -> Response:
    """Un refus JSON (`_json_error`), lisible aussi par la page d'upload de l'instance."""
    reponse.headers.update(_cors(request))
    return reponse


async def fichiers_preflight(request: Request) -> Response:
    """Le préflight d'un lien : la page d'upload `PUT` sans en-tête simple."""
    entetes = _cors(request)
    if entetes:
        entetes.update({"Access-Control-Allow-Methods": "GET, HEAD, PUT, OPTIONS",
                        "Access-Control-Allow-Headers": ("Range, If-Range, If-None-Match, "
                                                         "If-Modified-Since, Content-Type"),
                        "Access-Control-Max-Age": "600"})
    return Response(status_code=204, headers=entetes)


def _type_servi(rendus: dict[str, str]) -> None:
    """Fixe, dans les en-têtes rendus, le type et la disposition sous lesquels la route
    sert l'objet (`_TEXTES_PASSIFS`, `media_store.servi_en_ligne`), et la CSP."""
    type_ = (rendus.get("content-type") or "").split(";")[0].strip().lower()
    if not (media_store.servi_en_ligne(type_) or type_ in _TEXTES_PASSIFS):
        type_ = "application/octet-stream"
        rendus["content-type"] = type_
        if not rendus.get("content-disposition", "").lower().startswith("attachment"):
            rendus["content-disposition"] = "attachment"
    if type_ != "application/pdf":
        rendus["Content-Security-Policy"] = _CSP_BAC_A_SABLE


async def _fermer(amont: httpx.Response, client: httpx.AsyncClient) -> None:
    await amont.aclose()
    await client.aclose()


async def fichier_lire(request: Request) -> Response:
    """`GET /api/files/{token}` : l'objet scellé, relayé en flux depuis le stockage."""
    cible = liens_fichiers.lire(request.path_params.get("token", ""), liens_fichiers.LECTURE)
    if cible is None:
        return _refus(request, _json_error(request, 403, "invalid_or_expired_token",
                                           _PHRASE_JETON))
    try:
        url = await run_in_threadpool(media_store.url_presignee_du_stockage,
                                      liens_fichiers.LECTURE.operation, cible, _SIGNATURE_S)
    except media_store.MediaError as e:
        logger.warning("lien de fichier : présignature refusée (%s)", e.code)
        return _refus(request, _json_error(request, 502, "storage_unavailable"))
    demandes = {k: v for k in _ENTETES_DEMANDES if (v := request.headers.get(k))}
    client = _client_amont()
    try:
        amont = await client.send(client.build_request("GET", url, headers=demandes),
                                  stream=True)
    except httpx.HTTPError as e:
        await client.aclose()
        logger.warning("lien de fichier : stockage injoignable (%s)", type(e).__name__)
        return _refus(request, _json_error(request, 502, "storage_unreachable"))
    if amont.status_code not in _STATUTS_SERVIS:
        statut = amont.status_code
        await _fermer(amont, client)
        if statut == 404:
            return _refus(request, _json_error(request, 404, "not_found",
                                               "The file no longer exists."))
        if statut == 416:
            return _refus(request, _json_error(request, 416, "range_not_satisfiable"))
        logger.warning("lien de fichier : le stockage a répondu %s à une lecture", statut)
        return _refus(request, _json_error(request, 502, "storage_refused"))
    rendus = {k: v for k in _ENTETES_RENDUS if (v := amont.headers.get(k)) is not None}
    _type_servi(rendus)
    rendus.update(_PROTECTION)
    rendus.update(_cors(request))
    media = rendus["content-type"]
    if request.method == "HEAD":
        await _fermer(amont, client)
        return _file(request, b"", media_type=media, headers=rendus,
                     status_code=amont.status_code)

    async def corps():
        # Une panne du stockage APRÈS les en-têtes ne remonte pas : l'adresse de la
        # requête (le jeton) partirait avec l'exception. Le corps s'arrête court, le
        # client le voit à la longueur annoncée, et la panne se dit ici, sans jeton.
        try:
            async for morceau in amont.aiter_raw():
                yield morceau
        except httpx.HTTPError as e:
            logger.warning("lien de fichier : lecture du stockage interrompue (%s)",
                           type(e).__name__)
        finally:
            await _fermer(amont, client)

    return _file_stream(request, corps(), media_type=media, headers=rendus,
                        status_code=amont.status_code)


class _Excedent(Exception):
    """Le client envoie plus que la longueur scellée : le relais s'arrête là."""


async def _flux_borne(request: Request, longueur: int):
    recu = 0
    async for morceau in request.stream():
        recu += len(morceau)
        if recu > longueur:
            raise _Excedent
        yield morceau


async def partie_deposer(request: Request) -> Response:
    """`PUT /api/files/part/{token}` : une partie d'un gros dépôt, relayée en flux."""
    cible = liens_fichiers.lire(request.path_params.get("token", ""), liens_fichiers.PARTIE)
    if cible is None:
        return _refus(request, _json_error(request, 403, "invalid_or_expired_token",
                                           _PHRASE_JETON))
    longueur = int(cible["ContentLength"])
    annonce = request.headers.get("content-length", "")
    if not annonce.isdigit():
        return _refus(request, _json_error(
            request, 411, "length_required",
            f"Send the part with a Content-Length of exactly {longueur} bytes."))
    if int(annonce) != longueur:
        return _refus(request, _json_error(
            request, 400, "bad_part_size",
            f"This link takes exactly {longueur} bytes; {annonce} were announced."))
    try:
        url = await run_in_threadpool(media_store.url_presignee_du_stockage,
                                      liens_fichiers.PARTIE.operation, cible, _SIGNATURE_S)
    except media_store.MediaError as e:
        logger.warning("lien de partie : présignature refusée (%s)", e.code)
        return _refus(request, _json_error(request, 502, "storage_unavailable"))
    client = _client_amont()
    try:
        amont = await client.put(url, content=_flux_borne(request, longueur),
                                 headers={"Content-Length": str(longueur)})
    except ClientDisconnect:
        return _refus(request, _json_error(request, 400, "upload_interrupted",
                                           "The part stopped before its end: send it again."))
    except _Excedent:
        return _refus(request, _json_error(request, 413, "content_too_large"))
    except httpx.HTTPError as e:
        logger.warning("lien de partie : stockage injoignable (%s)", type(e).__name__)
        return _refus(request, _json_error(request, 502, "storage_unreachable"))
    finally:
        await client.aclose()
    if amont.status_code != 200:
        logger.warning("lien de partie : le stockage a répondu %s", amont.status_code)
        return _refus(request, _json_error(request, 502, "storage_refused",
                                           "Storage did not keep the part: send it again."))
    rendus = {"Cache-Control": "no-store", **_cors(request)}
    if etag := amont.headers.get("etag"):
        rendus["ETag"] = etag
    return _file(request, b"", media_type="text/plain", headers=rendus)


# ── Le contrat publié (oto#106) ───────────────────────────────────────────────────

_REFUS_DU_STOCKAGE = (
    DeclaredError(502, "storage_unavailable",
                  "le stockage objet de l'instance n'est pas configuré ou ne signe pas"),
    DeclaredError(502, "storage_unreachable", "le stockage objet n'a pas répondu"),
    DeclaredError(502, "storage_refused",
                  "le stockage objet a refusé la requête relayée — le même lien reprend"),
)

fichier_lire.contrat = ContratDeRoute(
    description=(
        "Lit un fichier par le lien signé qu'oto a rendu (téléchargement, export, pièce "
        "jointe, fichier de projet ou d'app) quand l'instance sert ses liens sous son "
        "propre domaine (`OTO_MCP_FILES_BASE_URL`). Aucun en-tête `Authorization` : le "
        "jeton de l'adresse fait foi — il scelle l'objet, le type et la disposition "
        "servis, et expire avec le lien ; il sert autant de fois que voulu jusque-là. "
        "Le contenu est relayé en flux depuis le stockage ; `Range` est honoré (206). "
        "Seuls les images, PDF, audio, vidéo et textes simples sont servis sous leur type ; "
        "tout autre fichier part en `application/octet-stream`, en téléchargement."),
    errors=(
        DeclaredError(403, "invalid_or_expired_token",
                      "le jeton de l'adresse est illisible, falsifié, expiré ou n'est pas "
                      "celui d'une lecture : redemander le fichier"),
        DeclaredError(404, "not_found", "l'objet n'existe plus au stockage"),
        DeclaredError(416, "range_not_satisfiable", "la plage demandée est hors du fichier"),
    ) + _REFUS_DU_STOCKAGE,
    media="application/octet-stream",
    authentifiee=False,
)

partie_deposer.contrat = ContratDeRoute(
    description=(
        "Dépose UNE partie d'un gros fichier de projet par le lien que rend `GET "
        "/api/upload/large/{token}/part/{n}?size=<octets>` quand l'instance sert ses "
        "liens sous son propre domaine. Aucun en-tête `Authorization` : le jeton scelle "
        "le dépôt, le numéro de la partie et sa longueur exacte. Corps BRUT, de "
        "`Content-Length` égal à cette longueur ; relayé en flux au stockage."),
    errors=(
        DeclaredError(403, "invalid_or_expired_token",
                      "le jeton de l'adresse est illisible, falsifié, expiré (une heure) ou "
                      "n'est pas celui d'une partie : en redemander un"),
        DeclaredError(411, "length_required", "pas de `Content-Length`"),
        DeclaredError(400, "bad_part_size",
                      "`Content-Length` différent de la longueur scellée dans le lien"),
        DeclaredError(413, "content_too_large", "le corps dépasse la longueur annoncée"),
        DeclaredError(400, "upload_interrupted",
                      "le client est parti avant la fin de la partie — la renvoyer"),
    ) + _REFUS_DU_STOCKAGE,
    corps={"PUT": {"application/octet-stream": {"type": "string", "format": "binary"}}},
    media="text/plain",
    authentifiee=False,
)
