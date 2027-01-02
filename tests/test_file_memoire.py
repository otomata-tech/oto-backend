"""Les octets des fichiers en cours, bornés pour l'instance et par compte
(`lecture_fichiers/memoire.py`)."""
from __future__ import annotations

import asyncio
import re
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from mcp.types import INVALID_PARAMS, ErrorData

from _drive_http import client_drive
from oto_mcp import access, file_content, file_extract as fe
from oto_mcp.lecture_fichiers import memoire, places, pool, processus
from oto_mcp.mcp_errors import McpError

MO = 1024 * 1024


def _attendre_que(condition) -> None:
    fin = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < fin, "la condition n'est jamais devenue vraie"
        time.sleep(0.005)


def _tenus() -> int:
    with memoire._etat:
        return sum(f.octets for f in memoire._tenus) // MO


def _en_attente() -> int:
    with memoire._etat:
        return len(memoire._attentes)


@pytest.fixture(autouse=True)
def rien_ne_reste():
    yield
    pool.fermer()
    _attendre_que(lambda: not memoire._tenus and not memoire._attentes)


@pytest.fixture
def court(monkeypatch):
    monkeypatch.setattr(memoire, "ATTENTE_S", 0.05)


@pytest.fixture
def tenir():
    """`tenir(compte, mo)` : un fichier de plus, dans son fil. `lacher(i)` le rend."""
    fils, ordre = [], []

    def un(compte, mo):
        libre, fini = threading.Event(), []

        def corps():
            try:
                with memoire.fichier(compte, mo * MO):
                    ordre.append(compte)
                    libre.wait(20)
            except places.LectureOccupee as e:
                fini.append(str(e))
        fil = threading.Thread(target=corps)
        avant = len(ordre) + _en_attente()
        fil.start()
        _attendre_que(lambda: len(ordre) + _en_attente() > avant or not fil.is_alive())
        fils.append((fil, libre))
        return fini
    un.ordre = ordre
    un.lacher = lambda i: fils[i][1].set()
    yield un
    for _, libre in fils:
        libre.set()
    for fil, _ in fils:
        fil.join(timeout=20)


# ── le total ─────────────────────────────────────────────────────────────────

def test_un_fichier_de_100_mo_seul_passe():
    with memoire.fichier("a", 100 * MO):
        assert _tenus() == 100
    assert _tenus() == 0


def test_total_atteint_refuse_puis_accepte_apres_liberation(tenir, court):
    tenir("a", 150)
    tenir("b", 100)
    with pytest.raises(places.LectureOccupee, match="relance le même appel"):
        with memoire.fichier("c", 100 * MO):
            pass
    tenir.lacher(1)
    _attendre_que(lambda: _tenus() == 150)
    with memoire.fichier("c", 100 * MO):
        assert _tenus() == 250


def test_une_demande_attend_que_la_memoire_se_libere(tenir):
    tenir("a", 150)
    tenir("b", 100)
    tenir("c", 100)
    assert _en_attente() == 1
    tenir.lacher(0)
    _attendre_que(lambda: _en_attente() == 0)
    assert tenir.ordre == ["a", "b", "c"]


def test_un_compte_n_affame_pas_les_autres(tenir):
    tenir("a", 100)
    for _ in range(4):
        tenir("a", 100)
    assert _en_attente() == 4, "sa part est prise : il attend"
    with memoire.fichier("b", 100 * MO):
        assert _tenus() == 200
    assert _en_attente() == 4


def test_un_petit_fichier_ne_passe_pas_devant_un_gros_qui_attend_le_total(tenir, court):
    tenir("a", 150)
    tenir("b", 90)
    memoire.ATTENTE_S = 10
    tenir("c", 100)
    memoire.ATTENTE_S = 0.05
    with pytest.raises(places.LectureOccupee):
        with memoire.fichier("d", 16 * MO):
            pass
    tenir.lacher(0)
    _attendre_que(lambda: tenir.ordre[-1] == "c")


def test_les_attentes_sont_bornees_par_compte_et_en_tout(tenir, monkeypatch):
    tenir("a", 150)
    for _ in range(memoire.ATTENTES_PAR_COMPTE):
        tenir("a", 16)
    debut = time.monotonic()
    with pytest.raises(places.LectureOccupee, match="8 de tes fichiers attendent"):
        with memoire.fichier("a", MO):
            pass
    tenir("b", 100)
    monkeypatch.setattr(memoire, "FILE_MAX", memoire.ATTENTES_PAR_COMPTE)
    with pytest.raises(places.LectureOccupee, match="d'autres fichiers"):
        with memoire.fichier("c", 100 * MO):
            pass
    assert time.monotonic() - debut < 2


# ── une réservation vit autant que son fichier ───────────────────────────────

def test_rendue_apres_une_erreur_et_apres_un_delai_depasse(tenir, court):
    with pytest.raises(ZeroDivisionError):
        with memoire.fichier("a", 100 * MO):
            1 / 0
    assert _tenus() == 0
    tenir("a", 150)
    for _ in range(memoire.ATTENTES_PAR_COMPTE + 2):
        with pytest.raises(places.LectureOccupee):
            with memoire.fichier("a", MO):
                pass
    assert (_tenus(), _en_attente()) == (150, 0)


def test_un_appel_annule_ne_rend_sa_memoire_qu_a_la_fin_du_telechargement():
    en_cours, libre = threading.Event(), threading.Event()

    def telecharger():
        with memoire.fichier("a", 100 * MO):
            en_cours.set()
            libre.wait(20)

    async def scene():
        tache = asyncio.create_task(pool.dans_un_fil(telecharger))
        await asyncio.to_thread(en_cours.wait, 10)
        tache.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tache
        assert _tenus() == 100, "le fil télécharge encore"
        libre.set()
        await asyncio.to_thread(_attendre_que, lambda: _tenus() == 0)
    asyncio.run(scene())


def test_le_poids_reel_remplace_l_annonce_sans_attendre(tenir):
    with memoire.fichier("a", 150 * MO):
        tenir("a", 100)
        assert _en_attente() == 1
        memoire.ajuster(20 * MO)
        _attendre_que(lambda: _en_attente() == 0)
        assert _tenus() == 120
        memoire.ajuster(200 * MO)
        assert _tenus() == 300, "un fichier déjà là se compte en entier"


def test_un_petit_fichier_compte_le_plancher():
    with memoire.fichier("a", 1):
        assert _tenus() * MO == memoire.PLANCHER


def test_un_bloc_dans_un_autre_est_le_meme_fichier(tenir):
    tenir("b", 90)
    with memoire.fichier("a", 100 * MO):
        with memoire.fichier("a", 100 * MO):
            assert _tenus() == 190
        assert _tenus() == 190


def test_hors_d_un_bloc_annoncer_et_ajuster_sont_sans_effet():
    memoire.annoncer(100 * MO)
    memoire.ajuster(100 * MO)
    assert _tenus() == 0


# ── un fichier déjà en mémoire ───────────────────────────────────────────────

@pytest.mark.parametrize("tenus", [[("a", 140)], [("b", 150), ("c", 100)]])
def test_un_fichier_present_qui_ne_tient_pas_est_refuse_sans_attendre(tenir, tenus):
    for compte, mo in tenus:
        tenir(compte, mo)
    avant, debut = _tenus(), time.monotonic()
    out = fe.extract(bytes(20 * MO), "a.pdf", compte="a")
    assert out.status == fe.BUSY and "relance" in out.detail
    assert time.monotonic() - debut < 2 and (_tenus(), _en_attente()) == (avant, 0)


def test_des_depots_ensemble_sont_comptes_le_temps_de_leur_lecture(tenir):
    with memoire.fichier_present("a", 20 * MO):
        assert _tenus() == 20
        tenir("b", 150)
        tenir("c", 100)
        assert _en_attente() == 1, "ce qui n'est pas téléchargé attend, lui"
    _attendre_que(lambda: _en_attente() == 0)


def test_slack_retient_sa_copie_et_se_telecharge_seul(monkeypatch, connecte):
    from fastmcp import FastMCP

    from oto_mcp.tools import slack
    vus = []
    m = FastMCP("t")
    slack.register(m)
    outil = asyncio.run(m.get_tool("slack_download_file")).fn

    def client(*a, **k):
        vus.append(_tenus())
        raise McpError(ErrorData(code=INVALID_PARAMS, message="pas de client ici"))
    for nom, valeur in vars(access).copy().items():
        if nom.startswith("resolve") and callable(valeur):
            monkeypatch.setattr(access, nom, client)
    with pytest.raises(McpError, match="pas de client"):
        outil("F1")
    assert vus == [150] and 2 * vus[0] * MO > memoire.TOTAL


# ── les appelants ────────────────────────────────────────────────────────────

@pytest.fixture
def connecte(monkeypatch):
    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: "s")


def test_la_reservation_couvre_l_attente_d_une_place_et_la_lecture(monkeypatch):
    vus = []
    monkeypatch.setattr(processus, "_jouer", lambda d, data: vus.append(_tenus()) or (
        0, b'{"valeur": {"status": "ok", "text": "un texte assez long"}}'))
    assert fe.extract(bytes(40 * MO), "a.pdf", compte="a").ok
    assert vus == [40] and _tenus() == 0


def test_faute_de_memoire_un_document_est_occupe_pas_illisible(tenir, court):
    tenir("a", 150)
    tenir("b", 100)
    out = fe.extract(b"%PDF", "a.pdf", compte="c")
    assert out.status == fe.BUSY and "relance" in out.detail


@pytest.mark.parametrize("annonce, attendu", [(-1, 40), (None, 100)])
def test_drive_retient_la_taille_annoncee_ou_le_plafond(monkeypatch, connecte, annonce,
                                                        attendu):
    from oto_mcp.tools import drive
    client, _ = client_drive(b"x" * 100, annonce=40 * MO if annonce else None)
    vus = []
    monkeypatch.setattr("oto.tools.google.drive.lib.drive_client.MediaIoBaseDownload",
                        lambda *a, **k: vus.append(_tenus()) or 1 / 0)
    with pytest.raises(McpError, match="Failed to read file"):
        drive._telecharger(client, "f", sheet=None, max_rows=None)
    assert vus == [attendu]


def test_drive_n_est_pas_telecharge_faute_de_memoire(tenir, court, connecte):
    from oto_mcp.tools import drive
    tenir("a", 150)
    tenir("b", 100)
    client, transport = client_drive(b"x" * 100, annonce=50 * MO)
    with pytest.raises(McpError, match="relance le même appel"):
        drive._telecharger(client, "f", sheet=None, max_rows=None)
    assert transport.octets_servis == 0


@pytest.mark.parametrize("pieces, attendu", [
    ([{"size": 10 * MO}, {"size": 2 * MO}], 40), ([{"size": 45 * MO}], 150), ([], 16)])
def test_gmail_retient_les_copies_de_la_piece_puis_son_poids(monkeypatch, connecte, pieces,
                                                             attendu):
    from oto_mcp.tools import gmail
    vus = []
    client = MagicMock()
    client.get_message.return_value = {"attachments": pieces}
    client.get_attachment.side_effect = lambda *a, **k: vus.append(_tenus()) or {
        "data": bytes(20 * MO), "filename": "a.bin", "mimeType": "x/y"}
    monkeypatch.setattr("oto_mcp.media_store.upload_private",
                        lambda *a, **k: vus.append(_tenus()) or "https://u")
    monkeypatch.setattr("oto_mcp.media_store.presign_expiry", lambda: 1)
    gmail._piece_jointe(client, "m", "a.bin", 0, sheet=None, max_rows=None)
    assert vus == [attendu, 20], "compté jusqu'au dépôt de l'original"


def test_une_source_sans_taille_retient_son_forfait(connecte):
    vus = []
    file_content.fichier_tenu(file_content.FICHIER_SANS_TAILLE)(
        lambda: vus.append(_tenus()))()
    assert vus == [25]


def test_l_outil_slack_garde_son_schema_et_retient_son_plafond(monkeypatch, connecte):
    from fastmcp import FastMCP

    from oto_mcp.tools import slack
    m = FastMCP("t")
    slack.register(m)
    outil = asyncio.run(m.get_tool("slack_download_file"))
    assert set(outil.parameters["properties"]) == {"file_id", "sheet", "max_rows"}
    assert outil.description.startswith("Download a file attached")


def test_qui_rend_un_fichier_le_tient_en_memoire():
    """Un module qui télécharge pour rendre ouvre le bloc AVANT : le rendu ne fait
    qu'ajuster le poids."""
    racine = Path(fe.__file__).parent
    sans_telechargement = {"tools/threecx.py"}      # un CSV composé par l'outil
    rend = re.compile(r"\brender_(?:attachment_)?for_agent\(")
    oublis = [str(f.relative_to(racine)) for f in racine.rglob("*.py")
              if f.name != "file_content.py" and rend.search(f.read_text("utf-8"))
              and not re.search(r"fichier_tenu\(|memoire\.fichier\(", f.read_text("utf-8"))]
    assert set(oublis) == sans_telechargement


# ── la copie remise au processus ─────────────────────────────────────────────

def test_la_copie_du_fichier_disparait_une_fois_lue(tmp_path, monkeypatch):
    """Le descripteur en mémoire est vide quand la lecture commence."""
    import os

    from _pdf_texte import pdf_texte
    vrai, tailles = processus.subprocess.Popen, []

    def lancer(args, *, stdin, **k):
        garde = os.dup(stdin)
        proc = vrai(args, stdin=stdin, **k)
        attendre = proc.wait

        def fini(*a, **kw):
            code = attendre(*a, **kw)
            tailles.append(os.fstat(garde).st_size)
            return code
        proc.wait = fini
        return proc
    monkeypatch.setattr(processus.subprocess, "Popen", lancer)
    assert fe.extract(pdf_texte(["une ligne de texte assez longue"]), "a.pdf",
                      compte="a").ok
    assert tailles and tailles[0] == 0
