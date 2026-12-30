"""Le dépôt d'un fichier dans une app ouverte — `POST /api/me/apps/{app_id}/files`.

Route de NATURE (corps multipart, hors du moule capacité) qui ne fait qu'ADAPTER :
tout le jugement — l'app, son manifeste (`files: true`), le consentement du lecteur,
le type jugé sur les octets, la taille, le stockage — est dans
`capabilities/apps_appel.deposer`. Session interactive seule, comme l'appel d'une app :
un jeton `oto_` (délégation d'agent comprise) est refusé, un agent n'est jamais le
lecteur d'une app.

**Le corps est borné AVANT d'être lu** (`uploads.lire_multipart_borne`, la règle du
dépôt signé) : un `Content-Length` annoncé au-delà de 20 Mo (plus l'enveloppe
multipart) est refusé 413 sans rien lire, et la lecture en flux s'arrête au même
plafond sinon — jamais un `request.form()` qui prendrait tout avant de compter.
"""
from __future__ import annotations

from fastmcp.server.auth.providers.jwt import JWTVerifier
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from .. import access, geste
from ..capabilities import apps_appel
from ..capabilities._types import AuthzDenied, ContratDeRoute, DeclaredError, ResolvedCtx
from .base import _authenticate, _json, _json_error
from .uploads import CorpsRefuse, lire_multipart_borne


async def app_files_upload(request: Request, *, verifier: JWTVerifier) -> JSONResponse:
    sub, err = await _authenticate(request, verifier, allow_api_token=False)
    if err:
        return err
    try:
        app_id = int(request.path_params["app_id"])
    except (KeyError, ValueError):
        return _json_error(request, 404, "unknown_app")
    try:
        form, upload, data = await lire_multipart_borne(request, apps_appel.MAX_FILE_BYTES)
    except CorpsRefuse as e:
        return _json_error(request, e.status, e.code)
    if not data:
        return _json_error(request, 400, "missing_file")
    consent = form.get("consent")
    # L'aperçu du brouillon (ses éditeurs seuls) : jugé par `deposer`, comme l'appel.
    draft = str(form.get("draft") or "").lower() in ("1", "true")
    # Posé par l'hôte seul, après sa propre confirmation (`apps_appel.exiger_confirmation`).
    confirmed = str(form.get("confirmed") or "").lower() in ("1", "true")
    # Un fichier JOINT à une ligne : son tableau (nom du manifeste) et sa ligne.
    table = form.get("table")
    row_id = form.get("row_id")
    table = str(table) if isinstance(table, str) and table else None
    row_id = str(row_id) if isinstance(row_id, str) and row_id else None

    def _deposer():
        # Tout ce qui lit la base tourne ICI, hors de la boucle (le serveur est
        # mono-loop : `docs/event-loop-perf.md`) — l'org active et le rôle compris.
        ctx = ResolvedCtx(sub=sub, org_id=access.current_org(sub), role=access.get_user_role(sub))
        # Le GESTE de la requête, comme `_rest_adapter` le pose : le consentement brûlé
        # porte son `geste_id`, le journal des gestes d'app sait d'où vient le dépôt.
        with geste.portee(geste.CONSOLE, sub):
            return apps_appel.deposer(ctx, app_id, str(consent) if consent else None,
                                      getattr(upload, "filename", None) or "file",
                                      getattr(upload, "content_type", None), data,
                                      draft=draft, confirmed=confirmed, table=table,
                                      row_id=row_id)

    try:
        out = await run_in_threadpool(_deposer)
    except AuthzDenied as e:
        return _json_error(request, e.status, e.code, e.message)
    return _json(request, out)


app_files_upload.contrat = ContratDeRoute(
    description=(
        "Dépose un fichier dans une app ouverte, pour que ses agents le traitent "
        "(manifeste `files: true`). Corps multipart : `file` (le fichier ; son type est "
        "jugé sur les octets — PDF, Word, Excel, texte, CSV, JSON ; "
        "20 Mo au plus) et `consent`, le jeton que `POST /api/me/apps/{app_id}/consent` "
        "a rendu pour `action=upload_file` et `file={name, size, media_type}` — jeton que "
        "seul l'écran hôte obtient, après avoir affiché ce résumé et reçu la confirmation "
        "du lecteur ; ce qui arrive doit y répondre. Seul le lecteur qui l'a déposé lit le fichier, et les "
        "runs qu'il lance (`start_agent` avec `files`). `table` et `row_id` (facultatifs, "
        "ensemble) : le fichier est JOINT à cette ligne d'un tableau que l'app déclare "
        "`files: true` — gardé sans limite de durée, lu par quiconque voit la ligne par "
        "l'app, déposé par qui peut l'écrire ; le consentement porte les mêmes. `draft` (facultatif, `true`) : "
        "l'aperçu du brouillon de l'app, ses éditeurs seuls, comme l'appel. "
        "`confirmed` (`true`) : posé par l'hôte seul, après l'accord du lecteur dans son "
        "chrome, exigé quand le consentement a rendu `confirm: true`. Session "
        "interactive seule."),
    Output=apps_appel.AppCallOut,
    errors=(
        DeclaredError(400, "invalid_multipart", "le corps n'est pas un multipart lisible"),
        DeclaredError(400, "missing_file", "aucune partie `file`, ou un fichier vide"),
        DeclaredError(403, "consent_required", "dépôt sans `consent`"),
        DeclaredError(403, "confirmation_required",
                      "version servie écrite par un autre que son auteur, dépôt sans "
                      "`confirmed=true` : l'hôte le pose après l'accord du lecteur"),
        DeclaredError(403, "consent_invalid",
                      "jeton brûlé, expiré, d'un autre lecteur ou pour un autre fichier"),
        DeclaredError(403, "files_not_allowed",
                      "l'app ne déclare pas `files: true` (ou, pour une ligne, pas sur ce "
                      "tableau)"),
        DeclaredError(403, "files_read_only",
                      "pour une ligne : le rôle du lecteur lit ses fichiers sans les "
                      "changer (il n'écrit rien dans ce tableau)"),
        DeclaredError(400, "missing_row_id", "`table` sans `row_id`, ou l'inverse"),
        DeclaredError(404, "row_not_found",
                      "la ligne n'existe pas, ou n'est pas dans le périmètre du lecteur"),
        DeclaredError(413, "row_files_full", "la ligne garde déjà 200 fichiers"),
        DeclaredError(413, "table_storage_full",
                      "les fichiers joints aux lignes du tableau atteignent 10 Go"),
        DeclaredError(404, "unknown_app", "app inconnue ou illisible pour l'appelant"),
        DeclaredError(413, "content_too_large",
                      "corps de plus de 20 Mo (plus l'enveloppe multipart) : refusé sur le "
                      "`Content-Length` annoncé, avant toute lecture, ou en cours de lecture"),
        DeclaredError(413, "file_too_large", "plus de 20 Mo"),
        DeclaredError(413, "app_storage_full", "le lecteur garde déjà 1 Go de fichiers dans l'app"),
        DeclaredError(413, "viewer_storage_full",
                      "le lecteur garde déjà 5 Go de fichiers, toutes apps confondues"),
        DeclaredError(415, "file_type", "type refusé, ou octets qui ne sont pas ce qu'ils disent"),
    ),
    corps={"POST": {"multipart/form-data": {
        "type": "object", "required": ["file", "consent"],
        "properties": {"file": {"type": "string", "format": "binary"},
                       "consent": {"type": "string"},
                       "table": {"type": "string"},
                       "row_id": {"type": "string"},
                       "confirmed": {"type": "boolean"}}}}},
)
