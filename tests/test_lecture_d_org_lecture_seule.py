"""Sous un jeton qui ne fait que lire une org, la base refuse toute écriture — et la
connexion rendue au pool en accepte de nouveau. Et les liens de fichier restent courts."""
from __future__ import annotations

import re
import time

import psycopg
import pytest

import _banc_lecture_d_org as banc
from _banc_lecture_d_org import http, monde  # noqa: F401
from oto_mcp import db, media_store, verrou_org
from oto_mcp.db import _conn, lectures_sensibles, recipes

INTERDIT = psycopg.errors.ReadOnlySqlTransaction
_ECRIRE = "UPDATE orgs SET name = 'écrit'"


def _ecrire(*_a, **_k):
    with db._connect() as conn:
        conn.execute(_ECRIRE)


def _ecrire_en_transaction(*_a, **_k):
    with db.transaction_d_ecriture():
        _ecrire()


def _ecrire_par_un_emprunt_partage(*_a, **_k):
    with _conn.reuse_connection():
        with db._connect() as conn:
            conn.execute("SELECT 1")
        _ecrire()


def _ecrire_imbrique(*_a, **_k):
    with _conn.reuse_connection(), db._connect() as conn:
        conn.execute("SELECT 1")
        _ecrire()



def _nom(org: int) -> str:
    with db._connect() as conn:
        return conn.execute("SELECT name FROM orgs WHERE id = %s", (org,)).fetchone()["name"]


@pytest.mark.parametrize("geste", [_ecrire, _ecrire_en_transaction,
                                   _ecrire_par_un_emprunt_partage, _ecrire_imbrique],
                         ids=lambda g: g.__name__)
@pytest.mark.parametrize("module,lue,verbe,chemin,corps", [
    # Un handler ordinaire, joué dans un fil ; un handler `async`, dont le corps est joué
    # sur la boucle et rappelle lui-même un autre fil.
    (db, "list_scheduled_emails", "GET", "/api/orgs/{a}/scheduled-emails", None),
    (recipes, "list_recipes", "POST", "/api/me/recipes", {"op": "list", "scope": "org"}),
], ids=["fil", "hors-du-fil"])
def test_une_ecriture_derriere_une_lecture_echoue(  # noqa: F811
        monde, http, monkeypatch, geste, module, lue, verbe, chemin, corps):
    monkeypatch.setattr(module, lue, geste)
    with pytest.raises(INTERDIT):
        banc.appeler(http, banc.jeton(monde), verbe, chemin.format(a=monde.a), org=monde.a,
                     corps=corps)
    assert _nom(monde.a) == "Org lue"


def test_la_mise_en_forme_de_la_reponse_est_couverte(monde, http, monkeypatch):  # noqa: F811
    from oto_mcp.capabilities import _lecture_d_org_sorties as sorties
    cle = ("GET", "/api/datastores")
    monkeypatch.setitem(sorties.SORTIES, cle, _ecrire)
    with pytest.raises(INTERDIT):
        banc.appeler(http, banc.jeton(monde), *cle, org=monde.a)


def test_une_ecriture_ordinaire_reussit_sur_la_meme_connexion(monde):  # noqa: F811
    """La lecture seule vaut pour la transaction : la connexion rendue au pool écrit."""
    with _conn.lecture_seule(), db._connect() as conn:
        conn.execute("SELECT 1")
        pid = conn.execute("SELECT pg_backend_pid() AS p, "
                           "current_setting('transaction_read_only') AS ro").fetchone()
    assert pid["ro"] == "on"
    for _ in range(50):
        with db._connect() as conn:
            if conn.execute("SELECT pg_backend_pid() AS p").fetchone()["p"] == pid["p"]:
                assert conn.execute("SHOW transaction_read_only").fetchone()[
                    "transaction_read_only"] == "off"
                conn.execute("UPDATE orgs SET name = name WHERE id = %s", (monde.a,))
                return
    pytest.fail("la connexion de la lecture n'est pas revenue")


def test_les_emprunts_directs_et_hors_pool(monde, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lectures_sensibles, "_INSERT", "UPDATE orgs SET name = %(nom)s")
    with _conn.lecture_seule():
        with pytest.raises(_conn.HorsPoolEnLecture), db._connect_autocommit():
            pass
        with pytest.raises(INTERDIT):
            lectures_sensibles.ecrire([{"nom": "écrit"}])


#: Ce qui bouge sans être une écriture du jeton : le journal, et la date d'usage du jeton.
_BOUGENT = {"tool_calls", "user_api_tokens"}


def _empreinte() -> dict[str, str]:
    with db._connect() as conn:
        tables = [r["t"] for r in conn.execute(
            "SELECT tablename AS t FROM pg_tables WHERE schemaname = 'public'").fetchall()]
        return {t: conn.execute(
            f'SELECT md5(coalesce(string_agg(x::text, \'|\' ORDER BY x::text), \'\')) AS h '
            f'FROM "{t}" x').fetchone()["h"] for t in tables if t not in _BOUGENT}


def test_toutes_les_lectures_ne_changent_aucune_table(monde, http):  # noqa: F811
    jeton = banc.jeton(monde)
    avant = _empreinte()
    for (verbe, _), chemin, corps in banc.requetes(monde):
        assert banc.appeler(http, jeton, verbe, chemin, org=monde.a,
                            corps=corps).status_code == 200
    apres = _empreinte()
    assert {t for t in avant if avant[t] != apres[t]} == set()


# ── Liens de fichier ────────────────────────────────────────────────────────

def _duree(url: str) -> int:
    return int(re.search(r"(?:X-Amz-Expires|Expires)=(\d+)", url)[1])


def _sous(m, reste_s: int):
    return verrou_org.depuis_ligne({
        **db.verify_api_token(banc.jeton(m)), "expire_le": time.time() + reste_s})


def test_un_lien_dure_une_heure_au_plus_et_pas_plus_que_le_jeton(monde, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OTO_MCP_S3_PRESIGN_EXPIRY", "86400")
    assert _duree(media_store.presign_get("k")) == 86400
    for reste, attendu in ((86400, 3600), (600, 600)):
        verrou = _sous(monde, reste)
        verrou_org.poser(verrou)
        try:
            for url in (media_store.presign_get("k"),
                        media_store.presign_get("k", expiry=604800),
                        media_store.presign_fichier_projet("k", "application/pdf", "f.pdf")):
                assert attendu - 5 <= _duree(url) <= attendu
        finally:
            verrou_org.poser(None)
    verrou_org.poser(_sous(monde, -1))
    try:
        with pytest.raises(media_store.MediaError) as refus:
            media_store.presign_get("k")
        assert refus.value.status == 403
    finally:
        verrou_org.poser(None)


def test_aucune_route_admise_ne_signe_au_dela(monde, http, monkeypatch):  # noqa: F811
    """Tout ce que les routes admises signent passe par la borne : le signataire du stockage
    est observé, quel que soit le chemin qui y mène."""
    monkeypatch.setenv("OTO_MCP_S3_PRESIGN_EXPIRY", "86400")
    client, durees = media_store._get_client(), []
    vrai = client.generate_presigned_url

    def signer(*a, **k):
        durees.append(k.get("ExpiresIn", 3600))
        return vrai(*a, **k)
    monkeypatch.setattr(client, "generate_presigned_url", signer)
    monkeypatch.setattr(media_store, "_get_client", lambda: client)
    jeton, porteurs = banc.jeton(monde), []
    for (verbe, gabarit), chemin, corps in banc.requetes(monde):
        r = banc.appeler(http, jeton, verbe, chemin, org=monde.a, corps=corps)
        if "stockage.exemple.test" in r.text:
            porteurs.append(gabarit)
    assert durees and max(durees) <= 3600
    assert porteurs == ["/api/me/projects/{project_id:int}/files/{file_id:int}"]


def test_le_lien_rendu_suit_l_echeance_du_jeton(monde, http):  # noqa: F811
    chemin = f"/api/me/projects/{monde.projet}/files/{monde.fichier}"
    bearer = banc.jeton(monde, ttl_days=None, ttl_seconds=120)
    url = banc.appeler(http, bearer, "GET", chemin, org=monde.a).json()["file"]["download_url"]
    assert 100 < _duree(url) <= 120
