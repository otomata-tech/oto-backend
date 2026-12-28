"""Ce que chaque lecteur d'un tableau partagé lit d'un geste (`db/lecteur_activite.py`).

Sur une vraie base, par les capacités : trois organisations, la propriétaire et deux
invitées en écriture. Les gestes sont posés au journal par son seul point d'écriture
(`db.insert_tool_call`), comme des lignes déjà écrites.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from oto_mcp import db, geste, group_store, org_store, ownership, session_org
from oto_mcp.capabilities._types import ResolvedCtx
from oto_mcp.capabilities.datastore import activity
from oto_mcp.capabilities.datastore.common import ns_not_found
from oto_mcp.datastore import hors_org
from oto_mcp.datastore.core import make_store
from oto_mcp.db import historique
from oto_mcp.db.lecteur_activite import ECHEC, PERSONNE, Lecteur, nomme_une_autre_org

DS = ownership.TYPE_RESSOURCE_DATASTORE
MESSAGE = "montant: expected number, got 'valeur-refusee'"


def _personne(nom: str, *orgs: int) -> str:
    sub = f"{nom}-{uuid.uuid4().hex[:6]}"
    db.upsert_user(sub, email=f"{sub}@exemple.test")
    for org in orgs:
        org_store.add_org_member(org, sub)
    return sub


def _org(nom: str) -> int:
    return int(org_store.create_org(f"{nom} {uuid.uuid4().hex[:6]}"))


def _journaliser(ns, sub, org, *, ok=False, error=MESSAGE, tool="data_write", kind="mcp",
                 sans_ns=False, **args):
    uid = uuid.uuid4().hex
    db.insert_tool_call({
        "kind": kind, "sub": sub, "org_id": org, "tool": tool, "ok": ok,
        "error": None if ok else error, "error_kind": None if ok else "invalid_input",
        "call_uid": uid, "args": {"datastore": str(ns), **({} if sans_ns else {"ns_id": ns}),
                                  **args}})
    return uid


def _tableau(ns, sub, org) -> dict:
    out = activity._activity(ResolvedCtx(sub=sub, org_id=org),
                             activity.DatastoreActivityInput(datastore=str(ns), limit=200))
    return {e["geste_id"]: e for e in out["activity"]}


def _ligne(ns, sub, org, row_id) -> dict:
    out = activity._row_activity(ResolvedCtx(sub=sub, org_id=org),
                                 activity.RowActivityInput(datastore=str(ns), row_id=row_id))
    return {e["geste_id"]: e for e in out["activity"]}


@pytest.fixture()
def monde(live, monkeypatch):
    p, i, t = _org("Proprietaire"), _org("Invitee"), _org("Troisieme")
    m = SimpleNamespace(p=p, i=i, t=t, P=_personne("prop", p), P2=_personne("collegue-p", p),
                        I=_personne("inv", i), I2=_personne("collegue-i", i),
                        T=_personne("tiers", t))
    m.ns = int(db.create_datastore("org", str(p), f"vivier-{uuid.uuid4().hex[:6]}"))
    for org in (i, t):
        ownership.grant(DS, str(m.ns), "org", str(org), "write", granted_by=m.P)
    monkeypatch.setattr("oto_mcp.access.current_org",
                        lambda sub: {m.P: p, m.P2: p, m.I: i, m.I2: i, m.T: t}.get(sub))
    store = make_store(m.P)
    store.set_schema(str(m.ns), {"key": "nom", "fields": [
        {"key": "nom", "type": "text"}, {"key": "montant", "type": "number"}]})
    store.write_rows(str(m.ns), [{"nom": "a"}], key="nom")
    m.rid = store.list_rows(str(m.ns), limit=1)[0]["_id"]
    return m


def _tu(e: dict) -> None:
    assert (e["ok"], e["error"], e["error_code"]) == (False, ECHEC, "invalid_input")
    assert (e["fields"], e["from_status"], e["to_status"]) == ([], None, None)
    assert (e["run_id"], e["run_label"], e["guide"], e["outcome"]) == (None,) * 4
    assert "valeur-refusee" not in repr(e)
    assert e["created_at"] and e["tool"] == "data_write"


def test_le_message_reste_a_l_organisation_qui_a_fait_le_geste(monde):
    m = monde
    champs = dict(id=m.rid, fields=["valeur-refusee"], from_status="valeur-refusee")
    de_p = _journaliser(m.ns, m.P, m.p, **champs)
    de_i = _journaliser(m.ns, m.I, m.i, **champs)
    lecteurs = ((m.P, m.p), (m.P2, m.p), (m.I, m.i), (m.I2, m.i), (m.T, m.t))
    for sub, org in lecteurs:
        for vue in (_tableau(m.ns, sub, org), _ligne(m.ns, sub, org, m.rid)):
            for uid, org_du_geste in ((de_p, m.p), (de_i, m.i)):
                assert vue[uid]["org_name"] == org_store.nom_d_org(org_du_geste)
                assert vue[uid]["row_id"] == m.rid
                if org == org_du_geste:
                    assert vue[uid]["error"] == MESSAGE
                    assert vue[uid]["fields"] == ["valeur-refusee"]
                else:
                    _tu(vue[uid])


def test_une_autre_organisation_lit_la_colonne_qui_bloque(monde):
    m = monde
    champs = dict(id=m.rid, fields=["valeur-refusee"], from_status="valeur-refusee")
    refusee = _journaliser(m.ns, m.I, m.i, **champs, _refused=[
        {"column": "montant", "rule": "type"}, {"column": "valeur-refusee", "rule": "type"}])
    ailleurs = _journaliser(m.ns, m.I, m.i, id="valeur-refusee",
                            _refused=[{"column": "montant", "rule": "type"}])
    inventee = _journaliser(m.ns, m.I, m.i, **champs, _refused="montant")
    for sub, org in ((m.P, m.p), (m.T, m.t)):
        for vue in (_tableau(m.ns, sub, org), _ligne(m.ns, sub, org, m.rid)):
            assert vue[refusee]["error"] == f'{ECHEC} : "montant" (type attendu : number)'
            _tu({**vue[refusee], "error": ECHEC})
            _tu(vue[inventee])
        # Une ligne qui n'est pas du tableau reste tue quand la colonne est dite.
        vue = _tableau(m.ns, sub, org)[ailleurs]
        assert "montant" in vue["error"] and vue["row_id"] is None
    assert _tableau(m.ns, m.I2, m.i)[refusee]["error"] == MESSAGE


def test_la_colonne_masquee_aux_agents_n_est_nommee_qu_a_une_personne(monde):
    m = monde
    make_store(m.P).set_schema(str(m.ns), {"key": "nom", "fields": [
        {"key": "nom", "type": "text"}, {"key": "montant", "type": "number"},
        {"key": "marge", "type": "number", "agent_access": "none"}]})
    seule = _journaliser(m.ns, m.I, m.i, id=m.rid, _refused=[{"column": "marge", "rule": "type"}])
    deux = _journaliser(m.ns, m.I, m.i, id=m.rid, _refused=[
        {"column": "marge", "rule": "type"}, {"column": "montant", "rule": "type"}])
    montant = '"montant" (type attendu : number)'
    for face, attendus in ((session_org.FACE_MCP, (ECHEC, f"{ECHEC} : {montant}")),
                           (None, (f'{ECHEC} : "marge" (type attendu : number)',
                                   f'{ECHEC} : "marge" (type attendu : number) ; {montant}'))):
        jeton = session_org.set_call_face(face)
        try:
            for sub, org in ((m.P, m.p), (m.T, m.t)):
                for vue in (_tableau(m.ns, sub, org), _ligne(m.ns, sub, org, m.rid)):
                    assert (vue[seule]["error"], vue[deux]["error"]) == attendus
        finally:
            session_org.reset_call_face(jeton)


def test_l_auteur_est_nomme_a_son_organisation_et_au_proprietaire(monde):
    m = monde
    reussi = _journaliser(m.ns, m.I, m.i, ok=True, id=m.rid)
    echoue = _journaliser(m.ns, m.I, m.i, id=m.rid)
    du_proprietaire = _journaliser(m.ns, m.P, m.p, ok=True, id=m.rid)
    adresse = f"{m.I}@exemple.test"
    for sub, org in ((m.P, m.p), (m.I, m.i), (m.I2, m.i)):
        for vue in (_tableau(m.ns, sub, org), _ligne(m.ns, sub, org, m.rid)):
            assert {(vue[u]["sub"], vue[u]["email"]) for u in (reussi, echoue)} == {(m.I, adresse)}
    for sub, org, uids in ((m.T, m.t, (reussi, echoue, du_proprietaire)),
                           (m.I, m.i, (du_proprietaire,))):
        for vue in (_tableau(m.ns, sub, org), _ligne(m.ns, sub, org, m.rid)):
            for uid in uids:
                assert (vue[uid]["sub"], vue[uid]["email"]) == (None, None)
                assert vue[uid]["org_name"]


def test_l_acteur_d_une_revision_suit_l_auteur(monde):
    m = monde

    def ecrire(sub, montant):
        jeton = geste.poser(geste.AGENT, sub, uid := uuid.uuid4().hex, outil="data_write")
        try:
            make_store(sub).update_row(str(m.ns), m.rid, {"montant": montant})
        finally:
            geste.retirer(jeton)
        return uid

    sans_appel = ecrire(m.I, 1)
    avec_appel = ecrire(m.I, 2)
    db.insert_tool_call({"kind": "mcp", "sub": m.I, "org_id": m.i, "tool": "data_write",
                         "ok": True, "call_uid": avec_appel,
                         "args": {"ns_id": m.ns, "id": m.rid}})
    for sub, org, vu in ((m.P, m.p, m.I), (m.I, m.i, m.I), (m.T, m.t, None)):
        vue = _ligne(m.ns, sub, org, m.rid)
        for uid in (sans_appel, avec_appel):
            assert vue[uid]["revisions"], uid
            assert vue[uid]["acteur"] == vue[uid]["sub"] == vu
            assert {r["acteur"] for r in vue[uid]["revisions"]} == {vu}
    assert vue[sans_appel]["kind"] == "revision"


def _ouvrir_un_run(sub, org) -> str:
    run_id = f"run-{uuid.uuid4().hex[:8]}"
    db.insert_tool_call({"kind": "mcp", "sub": sub, "org_id": org, "tool": "run_start", "ok": True,
                         "run_id": run_id, "args": {"label": "libelle-du-run", "doctrine": "guide-du-run"}})
    with db._connect() as conn:
        conn.execute("INSERT INTO runs (run_id, sub, org_id, label) VALUES (%s, %s, %s, 'x')",
                     (run_id, sub, org))
    return run_id


def _ecrire(ns, rid, sub, run_id=None) -> str:
    jeton = geste.poser(geste.AGENT, sub, uid := uuid.uuid4().hex, outil="data_write")
    run = session_org.set_call_run(run_id) if run_id else None
    try:
        make_store(sub).update_row(str(ns), rid, {"montant": uuid.uuid4().int % 10**9})
    finally:
        if run is not None:
            session_org.reset_call_run(run)
        geste.retirer(jeton)
    return uid


def test_le_run_d_un_geste_reussi_reste_a_son_organisation(monde):
    m = monde
    gestes = {}
    for sub, org in ((m.P, m.p), (m.I, m.i)):
        run_id = _ouvrir_un_run(sub, org)
        appele, seul = _ecrire(m.ns, m.rid, sub, run_id), _ecrire(m.ns, m.rid, sub, run_id)
        db.insert_tool_call({"kind": "mcp", "sub": sub, "org_id": org, "tool": "data_write",
                             "ok": True, "call_uid": appele, "run_id": run_id,
                             "args": {"ns_id": m.ns, "id": m.rid}})
        db.insert_tool_call({"kind": "mcp", "sub": sub, "org_id": org, "tool": "run_finish",
                             "ok": True, "args": {"run_id": run_id, "outcome": "done"}})
        gestes[org] = (run_id, appele, seul)
    for sub, org in ((m.P, m.p), (m.P2, m.p), (m.I, m.i), (m.I2, m.i), (m.T, m.t)):
        tableau, ligne = _tableau(m.ns, sub, org), _ligne(m.ns, sub, org, m.rid)
        for org_du_geste, (run_id, appele, seul) in gestes.items():
            sien = org == org_du_geste
            attendu = (run_id, "libelle-du-run", "guide-du-run", "done") if sien else (None,) * 4
            for e in (tableau[appele], ligne[appele]):
                assert e["ok"] and (e["run_id"], e["run_label"], e["guide"], e["outcome"]) == attendu
            assert ligne[seul]["kind"] == "revision"
            for uid in (appele, seul):
                assert ligne[uid]["run_id"] == attendu[0]
                assert {r["run_id"] for r in ligne[uid]["revisions"]} == {attendu[0]}
            if not sien:
                assert run_id not in repr((tableau, ligne))


def test_une_revision_est_de_l_organisation_de_son_appel_quand_elle_n_a_pas_de_run(monde):
    m = monde
    uid = _ecrire(m.ns, m.rid, m.I)
    revision = historique.revisions_de_ligne(m.ns, m.rid)[0]
    assert revision["geste_id"] == uid
    assert historique.revisions_d_une_org([revision], m.i) == set()
    db.insert_tool_call({"kind": "mcp", "sub": m.I, "org_id": m.i, "tool": "data_write",
                         "ok": True, "call_uid": uid, "args": {}})
    assert historique.revisions_d_une_org([revision], m.i) == {revision["id"]}
    assert historique.revisions_d_une_org([revision], m.p) == set()
    assert historique.revisions_d_une_org([revision], None) == set()


def test_l_adresse_d_un_partage_reste_a_l_organisation_qui_partage(monde):
    m = monde
    adresse = "destinataire@exemple.test"
    uids = [_journaliser(m.ns, m.P, m.p, tool="data_share", ok=ok, email=adresse,
                         error=f"no oto user with the email {adresse}") for ok in (True, False)]
    assert adresse in repr(_tableau(m.ns, m.P2, m.p)[uids[1]])
    for sub, org in ((m.I, m.i), (m.T, m.t)):
        vue = _tableau(m.ns, sub, org)
        assert all(adresse not in repr(vue[u]) for u in uids)


def test_un_tableau_non_partage_garde_son_detail(monde):
    m = monde
    ns = int(db.create_datastore("org", str(m.p), f"prive-{uuid.uuid4().hex[:6]}"))
    uid = _journaliser(ns, m.P, m.p, id="ligne-tapee", fields=["montant"])
    e = _tableau(ns, m.P2, m.p)[uid]
    assert (e["error"], e["fields"], e["row_id"]) == (MESSAGE, ["montant"], "ligne-tapee")
    assert (e["sub"], e["email"]) == (m.P, f"{m.P}@exemple.test")


def test_une_ligne_qui_n_est_pas_du_tableau_n_est_pas_citee(monde):
    m = monde
    uid = _journaliser(m.ns, m.I, m.i, id="valeur-refusee")
    assert _tableau(m.ns, m.P, m.p)[uid]["row_id"] is None
    assert _tableau(m.ns, m.I2, m.i)[uid]["row_id"] == "valeur-refusee"


def test_membre_des_deux_organisations_lit_sous_une_seule(monde, monkeypatch):
    m = monde
    deux = _personne("deux", m.p, m.i)
    uid = _journaliser(m.ns, m.I, m.i)
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: m.p)
    _tu(_tableau(m.ns, deux, m.p)[uid])
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: m.i)
    assert _tableau(m.ns, deux, m.i)[uid]["error"] == MESSAGE


def test_un_geste_sans_organisation_n_est_qu_a_son_auteur(monde):
    m = monde
    uid = _journaliser(m.ns, m.I, None)
    _tu(_tableau(m.ns, m.I2, m.i)[uid])
    _tu(_tableau(m.ns, m.P, m.p)[uid])
    e = _tableau(m.ns, m.I, m.i)[uid]
    assert (e["error"], e["org_name"], e["sub"]) == (MESSAGE, None, m.I)


def test_un_tableau_personnel_partage_a_une_personne(monde):
    m = monde
    ns = int(db.create_datastore("user", m.P, f"perso-{uuid.uuid4().hex[:6]}"))
    ownership.grant(DS, str(ns), "user", m.I, "write", granted_by=m.P)
    ownership.grant(DS, str(ns), "user", m.T, "read", granted_by=m.P)
    de_p, de_i = _journaliser(ns, m.P, m.p), _journaliser(ns, m.I, m.i)
    vue = _tableau(ns, m.P, m.p)
    assert vue[de_p]["error"] == MESSAGE and vue[de_i]["sub"] == m.I
    _tu(vue[de_i])
    vue = _tableau(ns, m.T, m.t)
    for uid in (de_p, de_i):
        _tu(vue[uid])
        assert vue[uid]["sub"] is None


def test_le_tableau_d_une_equipe_appartient_a_son_organisation():
    ns = SimpleNamespace(owner_type="group", owner_id="7", schema=None)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(group_store, "org_ids_of_groups", lambda ids: {7: 35})
        assert activity._lecteur(ResolvedCtx(sub="u", org_id=35), ns).proprietaire
        assert not activity._lecteur(ResolvedCtx(sub="u", org_id=36), ns).proprietaire


@pytest.mark.parametrize("owner", [(None, None), ("org", None), ("autre", "35")])
def test_un_proprietaire_inconnu_n_est_personne(owner):
    ns = SimpleNamespace(owner_type=owner[0], owner_id=owner[1], schema=None)
    assert not activity._lecteur(ResolvedCtx(sub=None, org_id=35), ns).proprietaire


@pytest.mark.parametrize("former", [
    lambda sub, ns, org: hors_org.indice_autre_org(sub, ns, org),
    lambda sub, ns, org: str(ns_not_found(sub, ns)),
], ids=["mcp", "rest"])
def test_une_autre_organisation_de_l_auteur_n_est_nommee_qu_a_lui(monde, former):
    """La phrase est celle que la face sert : si son texte change, la lecture suit."""
    m = monde
    ailleurs = _org("Ailleurs")
    org_store.add_org_member(ailleurs, m.P)
    la_bas = db.create_datastore("org", str(ailleurs), f"autre-{uuid.uuid4().hex[:6]}")
    phrase = former(m.P, str(la_bas), m.p)
    nom = org_store.nom_d_org(ailleurs)
    assert nom in phrase and nomme_une_autre_org(phrase)
    uid = _journaliser(m.ns, m.P, m.p, sans_ns=True,
                       error=f"datastore `{m.ns}` unknown — {phrase}")
    assert nom in _tableau(m.ns, m.P, m.p)[uid]["error"]
    for sub, org in ((m.P2, m.p), (m.I, m.i), (m.T, m.t)):
        e = _tableau(m.ns, sub, org)[uid]
        assert e["error"] == ECHEC and nom not in repr(e)


def test_sans_lecteur_nomme_rien_n_est_dit(monde):
    m = monde
    _journaliser(m.ns, m.P, m.p, id=m.rid)
    _journaliser(m.ns, m.P, None, id=m.rid)
    for lues in (db.datastore_activity(m.ns), db.datastore_row_activity(m.rid, ns_id=m.ns)):
        assert len(lues) == 2
        for e in lues:
            assert (e["error"], e["sub"]) == (ECHEC, None)
    assert not PERSONNE.voit_l_auteur({"sub": None, "org_id": None})
    assert not Lecteur(org_id=35).voit_le_message({"sub": None, "org_id": None})
