"""Ce que devient l'audio d'une transcription, par le vrai chemin du worker.

Sur une vraie base et un faux stockage VERSIONNÉ (`_seau_versionne`) ; seul le fournisseur est
simulé. Réussie, enregistrée et relue : l'audio part avec ses versions. Échouée : effacement
ordinaire, l'ancienne version suit la durée de vie du stockage. Dans les deux cas l'appelant
lit le résultat, quoi que réponde le stockage.
"""
from __future__ import annotations

import json
import logging
import uuid

import pytest

from _seau_versionne import FauxS3Versionne
from oto_mcp import (db, fichiers_echus, maintenance, media_store, objets_a_retirer,
                     transcription_worker as w)
from oto_mcp.capabilities import transcription as cap
from oto_mcp.db._conn import _connect

pytestmark = pytest.mark.usefixtures("contenus_deux_positions")

SUB = "sub-audio"
REPONSE = {"text": "Bonjour. Entendu.", "usage": {"prompt_audio_seconds": 9}, "segments": [
    {"speaker_id": "a", "start": 0.0, "end": 4.5, "text": "Bonjour."},
    {"speaker_id": "b", "start": 5.0, "end": 9.0, "text": "Entendu."}]}


class _Resp:
    def __init__(self, corps, statut=200):
        self.status_code, self.ok, self._corps = statut, statut < 400, corps
        self.text = json.dumps(corps)

    def json(self):
        return self._corps


@pytest.fixture
def s3(live, monkeypatch):
    faux = FauxS3Versionne()
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", "4" * 64)
    monkeypatch.delenv("OTO_TRANSCRIPTIONS_ANCIENNES", raising=False)
    monkeypatch.setattr(media_store, "_get_client", lambda: faux)
    monkeypatch.setattr(media_store, "_bucket", lambda: "b")
    monkeypatch.setattr(media_store, "cles_sous", lambda p: [
        k for k, v in faux.versions.items() if k.startswith(f"{p}/") and v[-1][1] is not None])
    with _connect() as conn:
        for t in ("transcription_jobs", "objets_a_retirer"):
            conn.execute(f"DELETE FROM {t}")
    db.upsert_user(SUB, email=f"{SUB}@example.test")
    _repondre(monkeypatch, _Resp(REPONSE))
    return faux


def _repondre(monkeypatch, reponse):
    from oto.tools.mistral import client

    def _post(*a, **k):
        if isinstance(reponse, Exception):
            raise reponse
        return reponse
    monkeypatch.setattr(client.requests, "post", _post)


@pytest.fixture
def pid(s3):
    return int(db.create_project("user", SUB, "P " + uuid.uuid4().hex[:6], created_by=SUB))


def _deposer(s3, pid):
    """Un travail en file et son audio, plus l'ancienne version d'un AUTRE audio."""
    cle = f"transcription-jobs/{pid}/{uuid.uuid4().hex}/a.mp3"
    s3.poser(cle, b"audio")
    autre = f"transcription-jobs/{pid}/{uuid.uuid4().hex}/a.mp3"
    s3.poser(autre, b"autre")
    s3.poser(autre, None)
    jid = db.create_transcription_job(
        project_id=pid, sub=SUB, audio_key=cle, filename="a.mp3", mime="audio/mpeg",
        language="fr", vocabulary=None, api_key_enc=cap._encrypt("k", w._aad(cle)),
        key_mode="org")
    return jid, cle, autre


def _gardees(s3, cle):
    return [d for _, d in s3.versions.get(cle, []) if d is not None]


def _servi(s3, cle):
    return bool(s3.versions.get(cle)) and s3.versions[cle][-1][1] is not None


def _lu(jid):
    return cap.relire(SUB, jid, transcript=True)


def _file():
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT s3_key, toutes_versions, refus, sub, project_id FROM objets_a_retirer")]


def _echeance():
    with _connect() as conn:
        conn.execute("UPDATE objets_a_retirer SET prochain_essai = clock_timestamp()")


def _efface_ordinaire(s3, cle, autre):
    return not _servi(s3, cle) and _gardees(s3, cle) == [b"audio"] \
        and _gardees(s3, autre) == [b"autre"] and _file() == []


# ── Réussie ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("copie", [False, True])
def test_reussie_l_audio_part_avec_ses_versions_apres_l_enregistrement(
        s3, pid, monkeypatch, copie):
    jid, cle, autre = _deposer(s3, pid)
    s3.poser(cle, b"audio")                              # deux versions à retirer
    if copie:                                            # la page ne porte pas tout le texte
        ecrire = w._ecrire_page
        monkeypatch.setattr(w, "_ecrire_page", lambda s, p, t, corps: ecrire(s, p, t, corps[:60]))
    vus, supprimer = [], s3.delete_object

    def _observer(**kw):
        vus.append((_lu(jid)["status"], _lu(jid)["page"] is not None, kw.get("VersionId")))
        return supprimer(**kw)
    monkeypatch.setattr(s3, "delete_object", _observer)
    assert w._transcribe_batch() == 1
    assert len(vus) == 2 and all(v[:2] == ("done", True) and v[2] for v in vus)
    assert cle not in s3.versions and _gardees(s3, autre) == [b"autre"] and _file() == []
    lu = _lu(jid)
    assert [t["text"] for t in lu["transcript"]] == ["Bonjour.", "Entendu."]


def test_un_refus_du_stockage_ne_change_pas_le_resultat_est_repris_et_signale(s3, pid, caplog):
    jid, cle, autre = _deposer(s3, pid)
    s3.refus["DeleteObjectVersion"] = 2
    with caplog.at_level(logging.WARNING):
        w._transcribe_batch()
    assert _lu(jid)["status"] == "done" and _servi(s3, cle)
    (r,) = _file()
    assert (r["s3_key"], r["toutes_versions"], r["sub"], r["project_id"]) == (cle, True, SUB, pid)
    assert r["refus"] and "non retiré" in caplog.text and cle not in caplog.text
    _echeance()
    caplog.clear()
    fichiers_echus.reprendre()                           # le passage horaire, encore refusé
    assert any(x.levelno == logging.ERROR for x in caplog.records)
    maintenance.transcriptions_audio()                   # la nuit garde la demande d'origine
    assert cle not in s3.versions and _gardees(s3, autre) == [b"autre"] and _file() == []


def test_un_arret_avant_l_effacement_laisse_l_audio_dans_la_file(s3, pid, monkeypatch):
    jid, cle, _ = _deposer(s3, pid)
    with monkeypatch.context() as m:
        def _arret(cles):
            raise SystemExit
        m.setattr(objets_a_retirer, "reprendre", _arret)
        with pytest.raises(SystemExit):
            w._transcribe_batch()
    assert _lu(jid)["status"] == "done" and _servi(s3, cle)
    fichiers_echus.reprendre()
    assert cle not in s3.versions and _file() == []


def _corps(page_id, corps):
    with _connect() as conn:
        conn.execute("UPDATE docs SET body_md = %s WHERE id = %s", (corps, page_id))


@pytest.mark.parametrize("geste", [
    db.delete_doc, lambda p: _corps(p, ""), lambda p: _corps(p, "Réécrite.")],
    ids=["supprimee", "videe", "reecrite"])
def test_une_page_qui_ne_se_relit_pas_garde_l_ancienne_version(
        s3, pid, monkeypatch, geste, request, contenus_deux_positions):
    jid, cle, autre = _deposer(s3, pid)
    garder = w._a_garder

    def _puis_la_personne(page_id, tours):
        out = garder(page_id, tours)
        geste(page_id)
        return out
    monkeypatch.setattr(w, "_a_garder", _puis_la_personne)
    w._transcribe_batch()
    assert _lu(jid)["status"] == "done"
    if "reecrite" in request.node.callspec.id and not contenus_deux_positions:
        # Le travail porte tout le texte : la page réécrite ne lui enlève rien.
        assert _lu(jid)["transcript"][0]["text"] == "Bonjour." and cle not in s3.versions
    else:
        assert _efface_ordinaire(s3, cle, autre)


def test_une_page_supprimee_apres_l_enregistrement_ne_casse_rien(
        s3, pid, contenus_deux_positions):
    jid, cle, _ = _deposer(s3, pid)
    s3.refus["DeleteObjectVersion"] = 1
    w._transcribe_batch()
    db.delete_doc(int(_lu(jid)["page"]["id"]))
    _echeance()
    fichiers_echus.reprendre()
    assert (_lu(jid)["page"] is None) is contenus_deux_positions and cle not in s3.versions


# ── Échouée ─────────────────────────────────────────────────────────────────────────

def _lecture(m, s3):
    s3.refus["GetObject"] = s3.refus["HeadObject"] = 1


def _refus_de_page(m, s3):
    from oto_mcp import ownership
    vrai = ownership.can_access
    m.setattr(ownership, "can_access",
              lambda sub, t, rid, want="read": want == "read" and vrai(sub, t, rid, want))


def _requests(nom):
    import requests
    return lambda m, s3: _repondre(m, getattr(requests, nom)("x"))


def _panne(cible, nom):
    def _lever(*a, **k):
        raise ZeroDivisionError
    return lambda m, s3: m.setattr(cible, nom, _lever)


def _http(statut):
    return lambda m, s3: _repondre(m, _Resp({"message": "x"}, statut))


ECHECS = {
    "lecture": (_lecture, "lecture de l'audio impossible"),
    "cle_illisible": (_panne(w, "_decrypt"), "échec interne"),
    "refus_401": (_http(401), "401"), "refus_429": (_http(429), "429"),
    "refus_500": (_http(500), "500"), "refus_400": (_http(400), "a refusé ce fichier"),
    "delai": (_requests("Timeout"), "dans le délai"),
    "injoignable": (_requests("ConnectionError"), "injoignable"),
    "reponse_illisible": (lambda m, s3: _repondre(m, _Resp([])), "échec interne"),
    "aucune_parole": (lambda m, s3: _repondre(m, _Resp(
        {"text": "", "segments": [], "usage": {}})), "Aucune parole"),
    "texte_blanc": (lambda m, s3: _repondre(m, _Resp({"text": " ", "usage": {}, "segments": [
        {"speaker_id": "a", "start": 0.0, "end": 1.0, "text": "  "}]})), "Aucune parole"),
    "page_refusee": (_refus_de_page, "écriture refusée"),
    "page_en_panne": (_panne(w, "_ecrire_page"), "échec interne"),
    "fin_non_enregistree": (_panne(db, "mark_transcription_job_done"), "échec interne"),
    "file_en_panne": (_panne(db.objets_a_retirer, "noter"), "échec interne"),
}


@pytest.mark.parametrize("cas", ECHECS)
def test_echouee_effacement_ordinaire_et_l_appelant_le_lit(s3, pid, monkeypatch, cas):
    jid, cle, autre = _deposer(s3, pid)
    provoquer, message = ECHECS[cas]
    with monkeypatch.context() as m:
        provoquer(m, s3)
        w._transcribe_batch()
    lu = _lu(jid)
    assert lu["status"] == "failed" and message in lu["error"]
    assert _efface_ordinaire(s3, cle, autre)
    maintenance.transcriptions_audio()
    assert _efface_ordinaire(s3, cle, autre), "la nuit ne défait pas la règle de l'échec"


def test_un_travail_orphelin_est_clos_et_son_audio_efface(s3, pid):
    import asyncio
    jid, cle, autre = _deposer(s3, pid)
    db.claim_next_transcription_job()
    with _connect() as conn:
        conn.execute("UPDATE transcription_jobs SET updated_at = now() - interval '1 hour'")

    async def _un_tour():
        try:
            await asyncio.wait_for(w._menage(interval=60), timeout=2)
        except asyncio.TimeoutError:
            pass
    asyncio.run(_un_tour())
    lu = _lu(jid)
    assert lu["status"] == "failed" and "Interrompu" in lu["error"]
    assert _efface_ordinaire(s3, cle, autre)


# ── Le passage de nuit ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("refuse", [False, True], ids=["serveur_arrete", "stockage_refuse"])
def test_la_nuit_efface_l_audio_d_un_echec_sans_ses_versions(s3, pid, monkeypatch, refuse):
    _, cle, autre = _deposer(s3, pid)
    _repondre(monkeypatch, _Resp({"message": "x"}, 401))
    with monkeypatch.context() as m:
        if refuse:
            s3.refus["DeleteObject"] = 1
        else:
            m.setattr(w, "_purger", lambda cle, jid: None)
        w._transcribe_batch()
    assert _servi(s3, cle) and [r["toutes_versions"] for r in _file()] == [False] * refuse
    assert maintenance.transcriptions_audio()["retires"] == 1
    assert _efface_ordinaire(s3, cle, autre)


def _vieillir(jid, jours):
    with _connect() as conn:
        conn.execute("UPDATE transcription_jobs SET updated_at = now() - make_interval(days => %s)"
                     " WHERE id = %s", (jours, jid))


def _echouer(s3, pid, monkeypatch):
    jid, cle, autre = _deposer(s3, pid)
    with monkeypatch.context() as m:
        _repondre(m, _Resp({"message": "x"}, 401))
        w._transcribe_batch()
    return jid, cle, autre


def test_l_ancienne_version_d_un_echec_part_au_terme_et_elle_seule(s3, pid, monkeypatch):
    from oto_mcp.db import conservation_transcriptions as c
    monkeypatch.setattr(c, "LOT", 2)
    echus = [_echouer(s3, pid, monkeypatch) for _ in range(3)]
    recent = _echouer(s3, pid, monkeypatch)
    # Échoués avant : sans marque, ou avec celle de la conservation seule.
    avant = [_echouer(s3, pid, monkeypatch) for _ in range(2)]
    with _connect() as conn:
        conn.execute("UPDATE transcription_jobs SET result = NULL WHERE id = %s", (avant[0][0],))
        conn.execute("UPDATE transcription_jobs SET result = '{\"conservation\": \"echec\"}' "
                     "WHERE id = %s", (avant[1][0],))
    for jid, _, _ in echus + avant:
        _vieillir(jid, c.RETENTION_JOURS + 1)
    _vieillir(recent[0], c.RETENTION_JOURS - 1)
    assert maintenance.transcriptions_audio(dry_run=True)["echecs_a_terme"] == 3
    assert all(_gardees(s3, cle) for _, cle, _ in echus), "à blanc, rien ne part"
    monkeypatch.setenv("OTO_TRANSCRIPTIONS_ANCIENNES", "1")      # les anciens entrent dans la règle
    maintenance.transcriptions()
    out = maintenance.transcriptions_audio()
    assert (out["echecs_a_terme"], out["retires"]) == (3, 3)
    for jid, cle, autre in echus:
        assert cle not in s3.versions and _gardees(s3, autre) == [b"autre"]
        assert _lu(jid)["status"] == "failed" and _lu(jid)["error"]
    assert all(_efface_ordinaire(s3, cle, autre) for _, cle, autre in (recent, *avant))
    assert maintenance.transcriptions_audio()["echecs_a_terme"] == 0


def test_au_terme_un_refus_reste_dans_la_file(s3, pid, monkeypatch):
    from oto_mcp.db import conservation_transcriptions as c
    s3.refus["DeleteObject"] = 1                         # l'audio lui-même est encore là
    jid, cle, _ = _echouer(s3, pid, monkeypatch)
    _vieillir(jid, c.RETENTION_JOURS + 1)
    s3.refus["DeleteObjectVersion"] = 1
    out = maintenance.transcriptions_audio()
    assert (out["echecs_a_terme"], out["refuses"], out["non_essayes"]) == (1, 1, 0)
    _echeance()
    fichiers_echus.reprendre()
    assert cle not in s3.versions and _file() == []


def test_un_travail_reussi_ou_non_relu_n_est_pas_un_echec(s3, pid, monkeypatch):
    from oto_mcp.db import conservation_transcriptions as c
    jid, cle, autre = _deposer(s3, pid)
    monkeypatch.setattr(w, "_se_relit", lambda jid, tours: False)
    w._transcribe_batch()
    _vieillir(jid, c.RETENTION_JOURS + 1)
    assert maintenance.transcriptions_audio()["echecs_a_terme"] == 0
    assert _efface_ordinaire(s3, cle, autre)
