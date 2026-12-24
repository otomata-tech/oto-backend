"""Qui lit quand (`lecture_fichiers/places.py`), et dans quels fils (`pool.py`)."""
from __future__ import annotations

import asyncio
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path

import pytest

from _pdf_texte import pdf_texte
from oto_mcp import file_content, file_extract as fe
from oto_mcp.lecture_fichiers import places, pool, processus

MO = 1024 * 1024
PDF = pdf_texte(["une ligne de texte assez longue"])


def _attendre_que(condition) -> None:
    fin = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < fin, "la condition n'est jamais devenue vraie"
        time.sleep(0.005)


def _en_attente() -> int:
    with places._etat:
        return sum(map(len, places._attentes.values()))


@pytest.fixture(autouse=True)
def rien_ne_reste():
    yield
    assert places._attentes == {} and places._servis == set()


@pytest.fixture
def file():
    """`demander(compte)` : une demande de plus dans son fil, déjà en file au retour ; elle
    note son compte quand elle est servie. `finir()` attend tout le monde."""
    ordre, fils = [], []

    def lire(compte, octets):
        with places.place(compte, octets):
            ordre.append(compte)
            time.sleep(0.01)

    def demander(compte, octets=1):
        avant = _en_attente()
        fil = threading.Thread(target=lire, args=(compte, octets))
        fil.start()
        fils.append(fil)
        _attendre_que(lambda: _en_attente() == avant + 1)

    def finir():
        for fil in fils:
            fil.join(timeout=30)
        return ordre
    demander.finir = finir
    return demander


# ── par compte ───────────────────────────────────────────────────────────────

def test_cinq_documents_demandes_ensemble_sont_tous_rendus():
    with ThreadPoolExecutor(5) as fils:
        lus = list(fils.map(lambda _: fe.extract(PDF, "a.pdf", compte="a"), range(5)))
    assert [e.status for e in lus] == [fe.OK] * 5


def test_un_sixieme_document_est_refuse_tout_de_suite(file):
    with places.place("a", 1):
        for _ in range(4):
            file("a")
        debut = time.monotonic()
        out = fe.extract(PDF, "a.pdf", compte="a")
        assert out.status == fe.BUSY and "4 autres attendent" in out.detail
        assert "relance" in out.detail and time.monotonic() - debut < 2
        assert fe.extract(PDF, "a.pdf", compte="b").ok, "un autre compte passe"
    assert file.finir() == ["a"] * 4


def test_un_compte_qui_insiste_ne_retarde_pas_un_autre(file):
    with places.place("x", 1):
        with places.place("a", 1):
            for _ in range(4):
                file("a")
            file("b")
        # La place de « a » est rendue : « b », arrivé le dernier, passe avant ses quatre.
        _attendre_que(lambda: _en_attente() == 0)
    assert file.finir() == ["b"] + ["a"] * 4


def test_trois_comptes_sont_servis_a_tour_de_role(file):
    with places.place("x", 1):
        with places.place("y", 1):
            for compte in "aaabbbccc":
                file(compte)
        _attendre_que(lambda: _en_attente() == 0)
    assert file.finir() == list("abcabcabc")


# ── le poids des fichiers en attente ─────────────────────────────────────────

def test_au_dela_de_50_mo_en_attente_le_refus_est_immediat(file):
    with places.place("a", 200 * MO):                   # la lecture en cours ne compte pas
        file("a", 30 * MO)
        file("a", 20 * MO)
        debut = time.monotonic()
        with pytest.raises(places.LectureOccupee, match="50 Mo.*relance"):
            with places.place("a", 1):
                pass
        assert time.monotonic() - debut < 2
        with places.place("b", 50 * MO):
            pass
    file.finir()


def test_un_fichier_de_plus_de_50_mo_se_lit_s_il_n_attend_pas(monkeypatch):
    lus = []
    monkeypatch.setattr(processus, "_jouer", lambda demande, data: lus.append(
        len(data)) or (0, b'{"valeur": {"status": "ok", "text": "un texte assez long"}}'))
    gros = bytes(51 * MO)
    assert fe.extract(gros, "a.pdf", compte="a").ok
    with places.place("a", 1):
        out = fe.extract(gros, "a.pdf", compte="a")
        assert out.status == fe.BUSY and "50 Mo" in out.detail
    assert lus == [51 * MO]


def test_le_poids_est_rendu_apres_un_delai_depasse(monkeypatch, file):
    monkeypatch.setattr(places, "ATTENTE_S", 0.05)
    with places.place("a", 1):
        for _ in range(3):                              # 3 fois 50 Mo, l'un après l'autre
            with pytest.raises(places.LectureOccupee, match="d'autres fichiers"):
                with places.place("a", 50 * MO):
                    pass
            assert _en_attente() == 0


def test_le_poids_et_la_place_sont_rendus_apres_une_erreur(file):
    def echouer():
        with pytest.raises(ZeroDivisionError):
            with places.place("a", 50 * MO):
                1 / 0
    with places.place("a", 1):
        fil = threading.Thread(target=echouer)
        fil.start()
        _attendre_que(lambda: _en_attente() == 1)
    fil.join(timeout=10)
    with places.place("a", 1):
        file("a", 50 * MO)
    file.finir()


# ── les fils ─────────────────────────────────────────────────────────────────

@pytest.fixture
def pool_ferme():
    yield
    pool.fermer()


def test_quatorze_demandes_laissent_passer_un_to_thread(monkeypatch, pool_ferme):
    """Deux lectures et douze attentes, avec un pool commun réduit à un seul fil."""
    libre = threading.Event()

    def lire(compte):
        with places.place(compte, 1):
            libre.wait(20)

    async def scene():
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        rendus = [asyncio.create_task(pool.dans_un_fil(lire, c)) for c in "aaaaabbbbbcccc"]
        await asyncio.wait_for(asyncio.to_thread(
            _attendre_que, lambda: _en_attente() == places.FILE_MAX), 15)
        try:
            debut = time.monotonic()
            assert await asyncio.to_thread(lambda: "passé") == "passé"
            assert time.monotonic() - debut < 1
        finally:
            libre.set()
        await asyncio.gather(*rendus)
    asyncio.run(scene())


def test_le_contexte_de_l_appel_est_dans_le_fil(pool_ferme):
    compte, org = ContextVar("compte"), ContextVar("org")

    def lire():
        vu = compte.get(), org.get(), threading.current_thread().name
        compte.set("changé dans le fil")
        return vu

    async def appel(qui, ou):
        compte.set(qui)
        org.set(ou)
        vu = await pool.dans_un_fil(lire)
        assert compte.get() == qui, "une copie : le fil ne change pas l'appel"
        return vu

    async def scene():
        return await asyncio.gather(*(appel(f"u{i}", i) for i in range(30)))
    vus = asyncio.run(scene())
    assert [v[:2] for v in vus] == [(f"u{i}", i) for i in range(30)]
    assert all(v[2].startswith("fichiers") for v in vus)


def test_ferme_le_pool_abandonne_ce_qui_attend_et_se_rouvre(pool_ferme):
    async def scene():
        assert await pool.dans_un_fil(lambda: 1) == 1
        fils = list(pool._pool._threads)
        pool.fermer()
        pool.fermer()
        for fil in fils:
            await asyncio.to_thread(fil.join, 5)
            assert not fil.is_alive()
        return await pool.dans_un_fil(lambda: 2)
    assert asyncio.run(scene()) == 2


@pytest.mark.parametrize("outil", ["gmail", "drive_download", "drive_export"])
def test_gmail_et_drive_rendent_dans_le_pool_des_fichiers(monkeypatch, pool_ferme, outil):
    from unittest.mock import MagicMock

    from fastmcp import FastMCP

    from oto_mcp.tools import drive, gmail
    vus = []

    def rendu(*a, **k):
        vus.append(threading.current_thread().name)
        return {}
    client = MagicMock()
    client.get_attachment.return_value = client.get_file_bytes.return_value = {
        "data": b"x", "filename": "a", "mimeType": "b"}
    client.export_file_bytes.return_value = {"data": b"x", "filename": "a"}
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "s")
    module = gmail if outil == "gmail" else drive
    monkeypatch.setattr(module, "_client_for_user", lambda account=None: client)
    for nom in ("render_for_agent", "render_attachment_for_agent"):
        monkeypatch.setattr(file_content, nom, rendu)
    nom, args = {
        "gmail": ("gmail", {"op": "attachment", "message_id": "m", "filename": "a"}),
        "drive_download": ("drive_file", {"op": "download", "file_id": "f"}),
        "drive_export": ("drive_file", {"op": "export", "file_id": "f", "format": "text"}),
    }[outil]
    m = FastMCP("t")
    module.register(m)

    async def scene():
        await (await m.get_tool(nom)).fn(**args)
    asyncio.run(scene())
    assert len(vus) == 1 and vus[0].startswith("fichiers")


def test_aucun_rendu_ne_passe_par_un_autre_pool():
    """Un rendu n'est donné à `to_thread` ni à `run_in_threadpool` nulle part."""
    motif = re.compile(r"(?:to_thread|run_in_threadpool)\(\s*(?:lambda[^:]*:\s*)?"
                       r"(?:[\w.]+\.)?(?:render_\w+|extract|page_images)\b")
    racine = Path(fe.__file__).parent
    assert [str(f) for f in racine.rglob("*.py") if motif.search(f.read_text("utf-8"))] == []


def test_le_pool_contient_toutes_les_attentes_et_les_lectures():
    assert pool.FILS >= places.FILE_MAX + places.SIMULTANEES >= 14
