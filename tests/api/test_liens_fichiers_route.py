"""La route des liens de fichiers servis par l'instance (`api/fichiers.py`).

Le stockage est un `httpx.MockTransport` ; la présignature que la route refait est
celle du VRAI botocore (identifiants de banc) — le banc vérifie donc ce que la route
DEMANDE au stockage, pas ce qu'on croit qu'elle demande :
- une lecture relaie la présignature des paramètres scellés (clé, type, disposition),
  en flux, avec ses en-têtes et ses plages, sous `Cache-Control: private, no-store` ;
- une partie relaie le corps à la longueur scellée, refusée avant tout relais si le
  `Content-Length` manque ou diffère ;
- un jeton falsifié, expiré ou d'une autre famille se refuse en 403 ; un objet absent en
  404 ; un stockage en panne en 502 — et aucun jeton ne s'écrit au journal ;
- l'adresse d'un lien passée en argument d'un outil s'écrit masquée au journal ;
- le type et la disposition servis sont décidés par la route : hors table de service et
  textes passifs, `application/octet-stream` en téléchargement, et `sandbox` hors PDF.
"""
from __future__ import annotations

import logging
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from oto_mcp import media_store, upload_tokens
from oto_mcp.api import fichiers

BASE = "https://fichiers.exemple.tld"
PUBLIC = "https://mcp.exemple.tld"
CLE = "project-files/7/0123abcd/rapport.pdf"
CONTENU = b"%PDF-1.4\n" + bytes(range(256)) * 400


class _Flux(httpx.AsyncByteStream):
    """Un corps de réponse EN FLUX, comme un vrai transport (un `content=bytes` serait
    déjà lu, et un relais en flux ne pourrait plus le lire)."""

    def __init__(self, donnees: bytes):
        self.donnees = donnees

    async def __aiter__(self):
        for i in range(0, len(self.donnees), 4096):
            yield self.donnees[i:i + 4096]


class _Stockage:
    """Faux stockage derrière `httpx.MockTransport` : rend `CONTENU` (ou une plage),
    reçoit les parties, et enregistre chaque requête relayée."""

    def __init__(self):
        self.requetes: list[httpx.Request] = []
        self.corps_recus: list[bytes] = []
        self.statut: int | None = None
        self.panne = False

    def __call__(self, requete: httpx.Request) -> httpx.Response:
        self.requetes.append(requete)
        if self.panne:
            raise httpx.ConnectError("injoignable", request=requete)
        if self.statut is not None:
            return httpx.Response(self.statut, content=b"<Error/>")
        if requete.method == "PUT":
            self.corps_recus.append(requete.read())
            return httpx.Response(200, headers={"ETag": '"etag-1"'})
        q = parse_qs(urlsplit(str(requete.url)).query)
        entetes = {"Content-Type": q.get("response-content-type", ["binary/octet-stream"])[0],
                   "Accept-Ranges": "bytes", "ETag": '"e"',
                   "Cache-Control": "public, max-age=31536000"}
        if "response-content-disposition" in q:
            entetes["Content-Disposition"] = q["response-content-disposition"][0]
        plage = requete.headers.get("range")
        if plage:
            debut, fin = (int(x) for x in plage.removeprefix("bytes=").split("-"))
            entetes["Content-Range"] = f"bytes {debut}-{fin}/{len(CONTENU)}"
            return httpx.Response(206, headers={**entetes, "Content-Length": str(fin + 1 - debut)},
                                  stream=_Flux(CONTENU[debut:fin + 1]))
        return httpx.Response(200, headers={**entetes, "Content-Length": str(len(CONTENU))},
                              stream=_Flux(CONTENU))


@pytest.fixture
def stockage(monkeypatch):
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-banc-assez-long")
    monkeypatch.setenv("OTO_MCP_S3_ENDPOINT", "https://s3.exemple.test")
    monkeypatch.setenv("OTO_MCP_S3_BUCKET", "media-test")
    monkeypatch.setenv("OTO_MCP_S3_ACCESS_KEY", "CLEDEBANCEXEMPLE0000")
    monkeypatch.setenv("OTO_MCP_S3_SECRET_KEY", "secret-de-banc-" + "x" * 25)
    monkeypatch.setenv("OTO_MCP_FILES_BASE_URL", BASE)
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", PUBLIC)
    monkeypatch.setenv("OTO_MCP_CORS_ORIGINS", "https://app.exemple.tld")
    monkeypatch.setattr(media_store, "_client", None)
    faux = _Stockage()
    monkeypatch.setattr(fichiers, "_client_amont",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(faux)))
    return faux


@pytest.fixture
def client(stockage):
    app = Starlette(routes=[
        Route("/api/files/{token}", fichiers.fichier_lire, methods=["GET"]),
        Route("/api/files/{token}", fichiers.fichiers_preflight, methods=["OPTIONS"]),
        Route("/api/files/part/{token}", fichiers.partie_deposer, methods=["PUT"]),
        Route("/api/files/part/{token}", fichiers.fichiers_preflight, methods=["OPTIONS"]),
    ])
    return TestClient(app, base_url=BASE)


def _chemin(url: str) -> str:
    assert url.startswith(BASE)
    return url[len(BASE):]


def _lien_pdf(**kw) -> str:
    return _chemin(media_store.presign_get(CLE, download_as="rapport é.pdf",
                                           content_type="application/octet-stream", **kw))


# ── Lecture ───────────────────────────────────────────────────────────────────────

def test_une_lecture_relaie_la_presignature_scellee(client, stockage):
    rep = client.get(_lien_pdf())
    assert rep.status_code == 200
    assert rep.content == CONTENU
    assert rep.headers["content-type"] == "application/octet-stream"
    assert rep.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''rapport%20%C3%A9.pdf")
    assert rep.headers["content-length"] == str(len(CONTENU))
    assert rep.headers["cache-control"] == "private, no-store"
    assert rep.headers["x-content-type-options"] == "nosniff"
    assert rep.headers["content-security-policy"] == "sandbox"
    [demande] = stockage.requetes
    url = urlsplit(str(demande.url))
    assert url.netloc == "s3.exemple.test" and url.path == f"/media-test/{CLE}"
    q = parse_qs(url.query)
    assert q["response-content-type"] == ["application/octet-stream"]
    assert q["response-content-disposition"] == [
        "attachment; filename*=UTF-8''rapport%20%C3%A9.pdf"]
    assert int(q["X-Amz-Expires"][0]) == fichiers._SIGNATURE_S


@pytest.mark.parametrize("scelle", ["text/html", "image/svg+xml", "application/javascript",
                                    None])
def test_un_type_actif_ou_inconnu_part_neutre_en_telechargement(client, stockage, scelle):
    """Un HTML, un SVG ou un script fourni par un utilisateur — ou un objet présigné sans
    type, que le stockage sert sous le sien — ne s'affiche jamais sur l'origine des liens,
    qui peut être celle de l'instance."""
    rep = client.get(_chemin(media_store.presign_get(CLE, content_type=scelle)))
    assert rep.status_code == 200
    assert rep.headers["content-type"] == "application/octet-stream"
    assert rep.headers["content-disposition"] == "attachment"
    assert rep.headers["content-security-policy"] == "sandbox"
    head = client.head(_chemin(media_store.presign_get(CLE, content_type=scelle)))
    assert (head.headers["content-type"], head.headers["content-disposition"]) == (
        "application/octet-stream", "attachment")


@pytest.mark.parametrize("scelle,csp", [("application/pdf", None), ("image/png", "sandbox"),
                                        ("video/mp4", "sandbox"),
                                        ("text/plain; charset=utf-8", "sandbox"),
                                        ("text/csv", "sandbox")])
def test_un_type_de_la_table_de_service_passe_sous_son_nom(client, stockage, scelle, csp):
    rep = client.get(_chemin(media_store.presign_get(CLE, content_type=scelle)))
    assert rep.headers["content-type"] == scelle
    assert "content-disposition" not in rep.headers
    assert rep.headers.get("content-security-policy") == csp


def test_une_lecture_honore_les_plages(client, stockage):
    rep = client.get(_lien_pdf(), headers={"Range": "bytes=10-19"})
    assert rep.status_code == 206
    assert rep.content == CONTENU[10:20]
    assert rep.headers["content-range"] == f"bytes 10-19/{len(CONTENU)}"
    assert stockage.requetes[0].headers["range"] == "bytes=10-19"


def test_un_lien_sert_plusieurs_fois_jusqu_a_son_echeance(client, stockage):
    lien = _lien_pdf()
    assert client.get(lien).status_code == 200
    assert client.get(lien).status_code == 200


def test_une_lecture_head_ne_rend_que_les_entetes(client, stockage):
    rep = client.head(_lien_pdf())
    assert rep.status_code == 200
    assert rep.content == b""
    assert rep.headers["content-length"] == str(len(CONTENU))


def test_un_jeton_falsifie_expire_ou_d_une_autre_famille_se_refuse(client, stockage,
                                                                    monkeypatch):
    lien = _lien_pdf(expiry=60)
    partie = _chemin(media_store.presign_partie(CLE, "UP-1", 1, 10, expiry=60))
    upload, _ = upload_tokens.sign("sub-1", None, {"Key": CLE}, typ="upload")
    for chemin in (lien[:-3] + "xyz", f"/api/files/{upload}",
                   "/api/files/" + partie.rsplit("/", 1)[1]):
        rep = client.get(chemin)
        assert (rep.status_code, rep.json()["error"]) == (403, "invalid_or_expired_token")
    plus_tard = time.time() + 61
    monkeypatch.setattr(upload_tokens.time, "time", lambda: plus_tard)
    rep = client.get(lien)
    assert (rep.status_code, rep.json()["error"]) == (403, "invalid_or_expired_token")
    assert stockage.requetes == []                  # rien n'a été demandé au stockage


@pytest.mark.parametrize("statut,attendu", [(404, (404, "not_found")),
                                            (403, (502, "storage_refused")),
                                            (500, (502, "storage_refused")),
                                            (416, (416, "range_not_satisfiable"))])
def test_un_refus_du_stockage_se_nomme(client, stockage, statut, attendu):
    stockage.statut = statut
    rep = client.get(_lien_pdf())
    assert (rep.status_code, rep.json()["error"]) == attendu


def test_un_stockage_injoignable_rend_502(client, stockage):
    stockage.panne = True
    rep = client.get(_lien_pdf())
    assert (rep.status_code, rep.json()["error"]) == (502, "storage_unreachable")


def test_aucun_jeton_ne_s_ecrit_au_journal(client, stockage, caplog):
    lien = _lien_pdf()
    jeton = lien.rsplit("/", 1)[1]
    stockage.statut = 500
    with caplog.at_level(logging.DEBUG):
        client.get(lien)
        client.get(lien[:-3] + "xyz")
    # Hors la ligne du client de BANC (`TestClient` est un client httpx : il journalise
    # l'URL qu'il appelle ; en service, c'est `uvicorn.access`, masqué par
    # `journal_secrets.MasqueCheminAcces`), rien n'écrit le jeton.
    du_serveur = [r for r in caplog.records
                  if not (r.name == "httpx" and BASE in r.getMessage())]
    assert any(r.name == "oto_mcp.api.fichiers" for r in du_serveur)
    assert not any(jeton[:40] in r.getMessage() for r in du_serveur)


# ── Partie d'un gros dépôt ────────────────────────────────────────────────────────

def _lien_partie(taille: int) -> str:
    return _chemin(media_store.presign_partie("project-files/7/x/v.mp4", "UP-1", 2, taille,
                                              expiry=3600))


def test_une_partie_se_relaie_a_la_longueur_scellee(client, stockage):
    corps = b"x" * 5000
    rep = client.put(_lien_partie(5000), content=corps)
    assert rep.status_code == 200
    assert rep.headers["etag"] == '"etag-1"'
    assert stockage.corps_recus == [corps]
    [demande] = stockage.requetes
    assert demande.headers["content-length"] == "5000"
    q = parse_qs(urlsplit(str(demande.url)).query)
    assert q["partNumber"] == ["2"] and q["uploadId"] == ["UP-1"]
    assert "content-length" in q["X-Amz-SignedHeaders"][0]


def test_une_partie_d_une_autre_longueur_se_refuse_avant_le_relais(client, stockage):
    rep = client.put(_lien_partie(5000), content=b"x" * 4999)
    assert (rep.status_code, rep.json()["error"]) == (400, "bad_part_size")
    assert stockage.requetes == []


def test_une_partie_sans_longueur_se_refuse(client, stockage):
    def morceaux():
        yield b"x" * 10

    rep = client.put(_lien_partie(10), content=morceaux())    # envoi `chunked`
    assert (rep.status_code, rep.json()["error"]) == (411, "length_required")
    assert stockage.requetes == []


def test_un_jeton_de_lecture_n_ouvre_pas_le_depot_d_une_partie(client, stockage):
    lecture = _lien_pdf().rsplit("/", 1)[1]
    rep = client.put(f"/api/files/part/{lecture}", content=b"x")
    assert (rep.status_code, rep.json()["error"]) == (403, "invalid_or_expired_token")


def test_une_partie_refusee_par_le_stockage_rend_502(client, stockage):
    stockage.statut = 403
    rep = client.put(_lien_partie(10), content=b"x" * 10)
    assert (rep.status_code, rep.json()["error"]) == (502, "storage_refused")


# ── CORS : la page d'upload de l'instance ─────────────────────────────────────────

def test_la_page_d_upload_de_l_instance_peut_deposer_une_partie(client, stockage):
    lien = _lien_partie(10)
    pre = client.options(lien, headers={"Origin": PUBLIC,
                                         "Access-Control-Request-Method": "PUT"})
    assert pre.status_code == 204
    assert pre.headers["access-control-allow-origin"] == PUBLIC
    assert "PUT" in pre.headers["access-control-allow-methods"]
    rep = client.put(lien, content=b"x" * 10, headers={"Origin": PUBLIC})
    assert rep.headers["access-control-allow-origin"] == PUBLIC
    refus = client.put(lien, content=b"x" * 9, headers={"Origin": PUBLIC})
    assert refus.headers["access-control-allow-origin"] == PUBLIC


def test_une_origine_inconnue_n_obtient_rien(client, stockage):
    pre = client.options(_lien_partie(10), headers={"Origin": "https://ailleurs.example"})
    assert "access-control-allow-origin" not in pre.headers


# ── Le journal : un lien en argument s'écrit masqué ───────────────────────────────

def test_un_lien_en_argument_s_ecrit_masque(stockage):
    from oto_mcp import journal_secrets
    from oto_mcp.api import routes as api_routes
    from oto_mcp.capabilities import uploads as cap_uploads
    api_routes.make_routes(object())                # déclare les routes à secret
    url = media_store.presign_get(CLE)
    jeton = url.rsplit("/", 1)[1]
    for ecrit in (journal_secrets.masquer_urls_des_valeurs({"url": url, "note": f"vu {url}"}),
                  cap_uploads._public_url(url)):
        assert jeton not in str(ecrit)
        assert journal_secrets.mask(jeton) in str(ecrit)


def test_une_partie_plus_longue_que_son_annonce_s_arrete_au_relais(client, stockage):
    rep = client.put(_lien_partie(10), content=b"x" * 20, headers={"Content-Length": "10"})
    assert (rep.status_code, rep.json()["error"]) == (413, "content_too_large")
    assert stockage.corps_recus == []


# ── Le montage réel, Sentry, une panne en cours de lecture ────────────────────────

def test_les_liens_traversent_l_app_racine(stockage, monkeypatch):
    """La table de routes servie, sous les couches réelles (`build_root_app` : garde de
    déconnexion, débit, bornes du processus, version, charset, dispatch par hôte) — et
    la partie est bien rangée parmi les routes d'upload de la borne de corps."""
    import types
    from oto_mcp import borne_corps
    from oto_mcp.api import routes as api_routes
    from oto_mcp.server import build_root_app
    monkeypatch.setenv("OTO_PROJECT_DOMAIN", "exemple.tld")
    table = api_routes.make_routes(types.SimpleNamespace())
    client = TestClient(build_root_app(Starlette(routes=table), object()), base_url=BASE)
    rep = client.get(_lien_pdf())
    assert (rep.status_code, rep.content) == (200, CONTENU)
    assert rep.headers["cache-control"] == "private, no-store"
    assert client.put(_lien_partie(10), content=b"x" * 10).status_code == 200
    uploads = borne_corps.routes_upload(table)
    assert any(m.match("/api/files/part/abc") and "PUT" in v for m, v in uploads)


def test_sentry_ne_recoit_pas_le_jeton_du_chemin(stockage):
    from oto_mcp import journal_secrets, sentry_setup
    from oto_mcp.api import routes as api_routes
    api_routes.make_routes(object())
    url = media_store.presign_get(CLE)
    jeton = url.rsplit("/", 1)[1]
    for envoi in (sentry_setup._before_send, sentry_setup._before_send_transaction):
        evenement = envoi({"request": {"url": url, "method": "GET"}}, {})
        assert jeton not in evenement["request"]["url"]
        assert evenement["request"]["url"] == (
            f"{BASE}/api/files/{journal_secrets.mask(jeton)}")


def test_une_panne_du_stockage_en_cours_de_lecture_ne_remonte_pas(client, stockage,
                                                                   monkeypatch, caplog):
    class _Coupe(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield CONTENU[:100]
            raise httpx.ReadError("coupé")

    monkeypatch.setattr(fichiers, "_client_amont", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(
            200, headers={"Content-Type": "application/pdf"}, stream=_Coupe()))))
    with caplog.at_level(logging.WARNING, logger="oto_mcp.api.fichiers"):
        rep = client.get(_lien_pdf())
    assert rep.content == CONTENU[:100]             # coupé court, sans exception
    assert any("interrompue" in r.getMessage() for r in caplog.records)
