"""oto-backend#867 lot 2 — la résolution des pièces jointes d'un mail composé (`gmail` op=draft, `gmail_act` op=send) ne
bloque plus la boucle d'événements, et une source lente rend une erreur nommée.

`file_source.resolve` (drive/gmail/url) fait un appel HTTP synchrone par pièce
jointe. Les appels à l'API Gmail elle-même (`client.create_draft`/`send`/…) sont
déjà en `asyncio.to_thread` ; seule la résolution des pièces jointes, en amont,
tournait encore nûment dans la boucle.
"""
from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import MagicMock

import pytest

from oto_mcp.mcp_errors import McpError


def _tool(name: str):
    from fastmcp import FastMCP
    from oto_mcp.tools import gmail as G

    m = FastMCP("t")
    G.register(m)
    return asyncio.run(m.get_tool(name)).fn


def _joue(coro):
    porteur: dict = {}

    async def _run():
        porteur["boucle"] = threading.current_thread()
        return await coro
    try:
        result = asyncio.run(_run())
        return porteur["boucle"], result, None
    except McpError as e:
        return porteur["boucle"], None, e


@pytest.fixture
def wired(monkeypatch):
    from oto_mcp.tools import gmail as G
    monkeypatch.setattr(G, "_client_for_user", lambda account=None: MagicMock(
        get_signature=MagicMock(return_value="<div>Signature</div>")))
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")
    return G


def test_attachments_tournent_hors_boucle(monkeypatch, wired):
    vu: dict = {}

    def _resolve(src):
        vu["thread"] = threading.current_thread()
        from oto_mcp.file_source import ResolvedFile
        return ResolvedFile(b"x", "a.pdf", "application/pdf")

    monkeypatch.setattr(wired.file_source, "resolve", _resolve)
    fn = _tool("gmail")
    boucle, result, err = _joue(fn(
        op="draft", body="hi", to="a@b.com",
        attachments=[{"kind": "url", "url": "https://example.invalid/x"}]))
    assert err is None, err
    assert vu["thread"] is not boucle, (
        "file_source.resolve a tourné dans le thread de l'event loop lors de la "
        "composition d'un email — une source lente gèlerait tout le processus "
        "(oto-backend#867)")


def test_attachments_lentes_rendent_une_erreur_nommee(monkeypatch, wired):
    monkeypatch.setattr(wired, "_ATTACHMENTS_TIMEOUT_S", 0.05)

    def _lent(src):
        import time
        time.sleep(1)

    monkeypatch.setattr(wired.file_source, "resolve", _lent)
    fn = _tool("gmail")
    _, _, err = _joue(fn(
        op="draft", body="hi", to="a@b.com",
        attachments=[{"kind": "url", "url": "https://example.invalid/x"}]))
    assert err is not None and "too long" in err.error.message, (
        f"une pièce jointe lente doit rendre une McpError nommée, pas un gel — reçu {err!r}")


def test_le_controle_mord__un_appel_NU_dans_la_boucle_est_detecte():
    """Contrôle négatif, comme aux lots précédents."""
    vu: dict = {}

    async def _nu():
        vu["thread"] = threading.current_thread()
        return 1

    boucle, _, _ = _joue(_nu())
    assert vu["thread"] is boucle, "la sonde elle-même doit savoir dire « dans la boucle »"


# ── le dossier temporaire : effacé par son dernier utilisateur, jamais avant ─────

@pytest.fixture
def racine(tmp_path, monkeypatch, wired):
    """Le dossier temporaire du serveur, vide au départ."""
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setattr(wired.tempfile, "tempdir", str(d))
    return d


def _piece(src):
    from oto_mcp.file_source import ResolvedFile
    return ResolvedFile(b"x", f"{src['url']}.pdf", "application/pdf")


def _composer(client, monkeypatch, wired, *, pieces=("a", "b"), outil="gmail", op="draft"):
    monkeypatch.setattr(wired, "_client_for_user", lambda account=None: client)
    return _tool(outil)(op=op, body="hi", to="a@b.com", subject="s", sign=False,
                        attachments=[{"kind": "url", "url": p} for p in pieces])


def _attendre(condition, delai=10):
    fin = time.monotonic() + delai
    while not condition():
        assert time.monotonic() < fin, "condition jamais atteinte"
        time.sleep(0.01)


def test_delai_depasse_le_travail_en_retard_efface_son_dossier_a_sa_fin(
        monkeypatch, wired, racine):
    monkeypatch.setattr(wired, "_ATTACHMENTS_TIMEOUT_S", 1)
    reprendre = threading.Event()

    def _resolve(src):
        if src["url"] == "b":
            assert reprendre.wait(10)
        return _piece(src)
    monkeypatch.setattr(wired.file_source, "resolve", _resolve)
    client = MagicMock()
    appel = _composer(client, monkeypatch, wired)

    async def _run():
        with pytest.raises(McpError, match="too long"):
            await appel
        # L'appel est refusé, le travail écrit encore : son dossier est toujours là.
        await asyncio.to_thread(
            _attendre, lambda: [f.name for f in racine.glob("*/*")] == ["a.pdf"])
        reprendre.set()
        await asyncio.to_thread(_attendre, lambda: not list(racine.iterdir()))
    try:
        asyncio.run(_run())
    finally:
        reprendre.set()
    client.create_draft.assert_not_called()


def test_delai_depasse_puis_echec_du_travail_ne_laisse_rien(monkeypatch, wired, racine):
    monkeypatch.setattr(wired, "_ATTACHMENTS_TIMEOUT_S", 1)
    reprendre = threading.Event()

    def _resolve(src):
        if src["url"] == "b":
            assert reprendre.wait(10)
            raise wired.file_source.FileSourceError("illisible")
        return _piece(src)
    monkeypatch.setattr(wired.file_source, "resolve", _resolve)
    appel = _composer(MagicMock(), monkeypatch, wired)

    async def _run():
        with pytest.raises(McpError, match="too long"):
            await appel
        reprendre.set()
        await asyncio.to_thread(_attendre, lambda: not list(racine.iterdir()))
    try:
        asyncio.run(_run())
    finally:
        reprendre.set()


def test_echec_d_une_piece_ne_laisse_rien(monkeypatch, wired, racine):
    def _resolve(src):
        if src["url"] == "b":
            raise wired.file_source.FileSourceError("illisible")
        return _piece(src)
    monkeypatch.setattr(wired.file_source, "resolve", _resolve)
    client = MagicMock()
    _, _, err = _joue(_composer(client, monkeypatch, wired))
    assert err is not None and "illisible" in err.error.message
    assert not list(racine.iterdir())
    client.create_draft.assert_not_called()


@pytest.mark.parametrize("outil, op, methode", [
    ("gmail", "draft", "create_draft"), ("gmail_act", "send", "send")])
@pytest.mark.parametrize("refus", [None, RuntimeError("Google")])
def test_les_fichiers_sont_la_pendant_l_appel_et_plus_apres(
        monkeypatch, wired, racine, outil, op, methode, refus):
    monkeypatch.setattr(wired.file_source, "resolve", _piece)
    lus = []

    def _google(*, attachments, **_):
        lus.extend(open(p, "rb").read() for p in attachments)
        if refus:
            raise refus
        return {"id": "m1"}
    client = MagicMock(**{f"{methode}.side_effect": _google})
    coro = _composer(client, monkeypatch, wired, outil=outil, op=op)
    if refus:
        with pytest.raises(RuntimeError, match="Google"):
            asyncio.run(coro)
    else:
        assert asyncio.run(coro)["id"] == "m1"
    assert lus == [b"x", b"x"]
    assert not list(racine.iterdir())


def test_un_appel_annule_ne_retire_pas_les_fichiers_d_un_envoi_en_cours(
        monkeypatch, wired, racine):
    monkeypatch.setattr(wired.file_source, "resolve", _piece)
    parti, reprendre, lus = threading.Event(), threading.Event(), []

    def _google(*, attachments, **_):
        parti.set()
        assert reprendre.wait(10)
        lus.extend(open(p, "rb").read() for p in attachments)
        return {"id": "m1"}
    client = MagicMock(**{"send.side_effect": _google})
    appel = _composer(client, monkeypatch, wired, outil="gmail_act", op="send")

    async def _run():
        tache = asyncio.create_task(appel)
        assert await asyncio.to_thread(parti.wait, 10)
        tache.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tache
        assert len(list(racine.glob("*/*"))) == 2
        reprendre.set()
        await asyncio.to_thread(_attendre, lambda: not list(racine.iterdir()))
    try:
        asyncio.run(_run())
    finally:
        reprendre.set()
    assert lus == [b"x", b"x"]


def test_un_travail_parti_apres_la_fin_de_l_appel_ne_fait_rien(wired, racine):
    dossier = wired._AttachmentsFolder()
    dossier.release()
    with pytest.raises(RuntimeError, match="call ended"):
        dossier.using(dossier.fetch, [{"kind": "url", "url": "a"}])
    assert not list(racine.iterdir())
