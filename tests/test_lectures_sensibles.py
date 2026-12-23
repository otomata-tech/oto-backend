"""Lectures sensibles d'un connecteur (#2029, `docs/lectures-sensibles.md`), sans base.

Ce banc pose SES marques sur des outils fictifs et les reprend : le registre de
l'instance est vide, et un test le tient. Il juge, sur les trois chemins qui exécutent
un outil (MCP direct, `executer_cible` sous `oto_call`, REST) :

- la garde avant le connecteur : direct seulement, membre de l'org de l'appel,
  patient désigné ;
- l'ordre : connecteur, journal validé, rendu — un connecteur en échec n'écrit rien, un
  journal en échec ne rend rien ;
- une ligne par patient servi, toutes sous le même `call_uid` ; une liste vide n'écrit
  rien ;
- ce qui n'est jamais gardé : arguments empreintés et erreur tue au journal d'appels,
  Sentry muet, agent intégré et fil des runs fermés, écriture dans un tableau refusée ;
- l'ajout seul de la table, lu dans le code.

Le curseur sans perte se juge contre PostgreSQL : `test_lectures_sensibles_live.py`.
"""
from __future__ import annotations

import asyncio
import pathlib
import re
from types import SimpleNamespace

import pytest

from oto_mcp import access, db, org_store, roles, session_org, verrou_org
from oto_mcp.auth import hooks
from oto_mcp.db import lectures_sensibles as journal
from oto_mcp.lectures_sensibles import garde, marque
from oto_mcp.lectures_sensibles.marque import LectureSensible, Servi
from oto_mcp.mcp_errors import McpError

OUTIL = "fictif_dossier"
OUTIL_EXIGE = "fictif_notes"
ORG = 41
ADMIN = "u-admin"
MEMBRE = "u-membre"
#: Une personne qui n'est pas membre de l'org de l'appel.
HORS = "u-hors"
#: Deux admins PLATEFORME (super admin) : l'un hors de l'org, l'autre simple membre.
PLAT_HORS = "u-plateforme-hors"
PLAT_MEMBRE = "u-plateforme-membre"
_PLATEFORME = {PLAT_HORS, PLAT_MEMBRE}
#: Le compte de service de l'org (sa clé d'API) : `get_org_role` le rend `org_member`.
CLE = f"org-{ORG}"
#: La ref de la clé du coffre qu'un connecteur du banc résout (`instance_refs`).
COMPTE = f"org:{ORG}:fictif:clinique-a"


def _servis_liste(args, charge):
    return [Servi(patient=v["patient_id"], dossier=f"visit:{v['id']}")
            for v in (charge or {}).get("data", [])]


@pytest.fixture
def marques():
    """Deux outils marqués le temps d'un test : l'un lit le patient dans la réponse,
    l'autre l'EXIGE en argument (la réponse ne le nomme pas)."""
    marque.declarer(LectureSensible(
        outil=OUTIL, connecteur="fictif", nature=lambda a: a.get("op", "visits"),
        servis=_servis_liste, args_empreintes=frozenset({"search"})))
    marque.declarer(LectureSensible(
        outil=OUTIL_EXIGE, connecteur="fictif", nature=lambda a: "notes",
        servis=lambda a, c: [Servi(patient=None, dossier=str(n["id"]))
                             for n in (c or {}).get("notes", [])],
        patient_exige="patient_id"))
    yield
    marque.retirer(OUTIL)
    marque.retirer(OUTIL_EXIGE)


@pytest.fixture
def ecrit(monkeypatch):
    """Le journal, sans base : ce qui aurait été écrit, transaction par transaction."""
    transactions: list[list[dict]] = []

    def ecrire(lignes):
        if lignes:
            transactions.append(list(lignes))
        return len(lignes)
    monkeypatch.setattr(journal, "ecrire", ecrire)
    return transactions


@pytest.fixture
def identite(monkeypatch):
    """Qui appelle, sous quelle org : `identite.sub = …`. Appartenances RÉELLES à ORG :
    ADMIN `org_admin`, MEMBRE et PLAT_MEMBRE `org_member`. Les deux PLAT_* sont super
    admins : l'escalade de `roles` les ferait admins de toute org — la garde ne la suit
    pas."""
    etat = SimpleNamespace(sub=ADMIN, axes={}, travail=None)
    membres = {ADMIN: roles.ORG_ADMIN, MEMBRE: roles.ORG_MEMBER, PLAT_MEMBRE: roles.ORG_MEMBER,
               CLE: roles.ORG_MEMBER}
    monkeypatch.setattr(hooks, "current_user_sub_from_token",
                        lambda: hooks._sub_override.get() or etat.sub)
    monkeypatch.setattr(hooks, "current_token_axes", lambda: dict(etat.axes))
    monkeypatch.setattr(verrou_org, "travail_de_la_requete", lambda: etat.travail)
    monkeypatch.setattr(verrou_org, "hors", lambda *a, **k: False)
    monkeypatch.setattr(access, "current_org", lambda sub: ORG)
    monkeypatch.setattr(org_store, "get_org_role",
                        lambda org, sub: membres.get(sub) if org == ORG else None)
    monkeypatch.setattr(org_store, "org_du_compte_de_service",
                        lambda sub: ORG if sub == CLE else None)
    # la seule ligne `org_members` : le compte de service de l'org n'en a pas
    monkeypatch.setattr(journal, "role_de_membre",
                        lambda org, sub: membres.get(sub) if org == ORG and sub != CLE
                        else None)
    monkeypatch.setattr(roles, "is_platform_admin", lambda sub: sub in _PLATEFORME)
    monkeypatch.setattr(access, "is_super_admin", lambda sub: sub in _PLATEFORME)
    monkeypatch.setattr(access, "is_platform_operator", lambda sub: sub in _PLATEFORME)
    monkeypatch.setattr(db, "get_user", lambda sub: {"sub": sub, "email": f"{sub}@exemple.test"})
    return etat


def _code(exc) -> str:
    return exc.error.data["code"]


def _liste(*patients):
    return {"data": [{"id": i, "patient_id": p} for i, p in enumerate(patients, 1)]}


# ── le registre ──────────────────────────────────────────────────────────────

def test_le_registre_de_l_instance_ne_marque_que_les_outils_voulus():
    """Les outils marqués : le dossier patient Nextmotion (membres, appel direct) et
    l'identité d'un patient (réservée elle aussi). Un outil marqué de plus se décide et s'écrit
    ici, pas en silence."""
    from oto_mcp.tools import nextmotion_dossier, nextmotion_patient  # noqa: F401
    assert marque.outils_marques() == frozenset({"nextmotion_dossier", "nextmotion_patient"})


def test_le_registre_se_lit_a_chaque_appel():
    """Une marque se pose au MONTAGE de son outil (`tools/__init__.register_all`) : aucun
    lecteur ne doit en garder une image prise avant. Chacun est d'abord interrogé à
    registre vide, puis la marque est posée, puis il est réinterrogé."""
    from oto_mcp import calllog, journal_secrets
    from oto_mcp.capabilities.copilot import classement
    e = RuntimeError("Jeanne")
    avant = (journal_secrets.secret_arg_names(OUTIL),
             OUTIL in journal_secrets.secret_arg_names_by_tool(),
             classement.interdit(OUTIL), calllog.erreur_journalisable(OUTIL, e))
    assert avant == (frozenset(), False, False, "Jeanne")
    marque.declarer(LectureSensible(outil=OUTIL, connecteur="fictif", nature=lambda a: "x",
                                    servis=lambda a, c: [],
                                    args_empreintes=frozenset({"search"})))
    try:
        assert "search" in journal_secrets.secret_arg_names(OUTIL)
        assert "search" in journal_secrets.secret_arg_names_by_tool()[OUTIL]
        assert classement.interdit(OUTIL)
        assert "Jeanne" not in calllog.erreur_journalisable(OUTIL, e)
    finally:
        marque.retirer(OUTIL)


def test_une_marque_ne_se_pose_qu_une_fois(marques):
    with pytest.raises(marque.DeclarationInvalide):
        marque.declarer(LectureSensible(outil=OUTIL, connecteur="fictif",
                                        nature=lambda a: "x", servis=lambda a, c: []))
    with pytest.raises(marque.DeclarationInvalide):
        marque.declarer(LectureSensible(outil="", connecteur="fictif",
                                        nature=lambda a: "x", servis=lambda a, c: []))


# ── la garde, avant le connecteur ────────────────────────────────────────────

def test_hors_marque_rien_n_est_lu(identite):
    assert asyncio.run(garde.avant("serper_search", {"q": "x"}, direct=False,
                                   voie=garde.VOIE_MCP)) is None


def test_admis_pour_l_admin_de_l_org_de_l_appel(marques, identite):
    appel = asyncio.run(garde.avant(OUTIL, {"op": "visits"}, direct=True, voie=garde.VOIE_MCP))
    assert (appel.sub, appel.org_id, appel.courriel, appel.token_kind) == (
        ADMIN, ORG, "u-admin@exemple.test", garde.SESSION_OAUTH)


@pytest.mark.parametrize("sub", [MEMBRE, PLAT_MEMBRE])
def test_admis_pour_un_simple_membre(marques, identite, sub):
    """Tout membre de l'org de l'appel est servi, admin ou non ; un admin plateforme
    l'est par son appartenance, jamais par son rôle plateforme."""
    identite.sub = sub
    appel = asyncio.run(garde.avant(OUTIL, {"op": "visits"}, direct=True, voie=garde.VOIE_MCP))
    assert (appel.sub, appel.org_id) == (sub, ORG)


def test_refuse_a_qui_n_est_pas_membre(marques, identite):
    identite.sub = HORS
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(OUTIL, {}, direct=True, voie=garde.VOIE_MCP))
    assert r.value.code == garde.MEMBRE_SEULEMENT


def test_aucun_passe_droit_plateforme(marques, identite):
    """Un admin plateforme hors de l'org n'en est pas membre : l'escalade de `roles` le
    dirait admin de l'org, la garde lit l'appartenance réelle."""
    assert roles.is_org_admin(PLAT_HORS, ORG)     # ce que l'escalade dirait
    identite.sub = PLAT_HORS
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(OUTIL, {}, direct=True, voie=garde.VOIE_MCP))
    assert r.value.code == garde.MEMBRE_SEULEMENT


def test_refuse_le_compte_de_service_de_l_org(marques, identite, ecrit):
    """La clé d'API de l'org : `get_org_role` la dit `org_member`, mais elle n'a pas de
    ligne `org_members` et ne nomme personne — refusée, rien n'est écrit. Une personne
    membre lit, et la ligne du journal la nomme."""
    assert org_store.get_org_role(ORG, CLE) == roles.ORG_MEMBER   # ce que l'union dirait
    identite.sub = CLE
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(OUTIL, {}, direct=True, voie=garde.VOIE_MCP))
    assert r.value.code == garde.MEMBRE_SEULEMENT
    assert "members of the organization" in str(r.value) and CLE not in str(r.value)
    assert ecrit == []
    identite.sub = MEMBRE
    asyncio.run(garde.apres(_admis(OUTIL, {"op": "visits"}), _liste("p1"), "c-1"))
    ((ligne,),) = ecrit
    assert (ligne["utilisateur_id"], ligne["courriel"]) == (MEMBRE, f"{MEMBRE}@exemple.test")


@pytest.mark.parametrize("poser", ["set_view_user", "set_view_as_operator"])
def test_refuse_en_voir_en_tant_que(marques, identite, poser):
    """Un opérateur plateforme qui « voit en tant que » un membre : le sub de l'appel est
    celui du membre, l'appel n'est pas le sien — refusé."""
    from oto_mcp import session_org
    identite.sub = MEMBRE
    jeton = getattr(session_org, poser)(PLAT_HORS if poser.endswith("operator") else MEMBRE)
    try:
        with pytest.raises(garde.RefusLectureSensible) as r:
            asyncio.run(garde.avant(OUTIL, {}, direct=True, voie=garde.VOIE_MCP))
    finally:
        getattr(session_org, poser.replace("set_", "reset_"))(jeton)
    assert r.value.code == garde.DIRECT_SEULEMENT


def test_refuse_hors_appel_direct(marques, identite):
    """Recette, fonction, cascade, agent intégré : `executer_cible` sans `direct`."""
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(OUTIL, {}, direct=False, voie=garde.VOIE_MCP))
    assert r.value.code == garde.DIRECT_SEULEMENT


@pytest.mark.parametrize("axes,travail", [({"token_kind": "delegation"}, None),
                                          ({}, object())])
def test_refuse_a_un_agent_heberge(marques, identite, axes, travail):
    identite.axes, identite.travail = axes, travail
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(OUTIL, {}, direct=True, voie=garde.VOIE_MCP))
    assert r.value.code == garde.DIRECT_SEULEMENT


@pytest.mark.parametrize("genre", ["org", "worker", "service", "tiers", "inconnu"])
def test_refuse_un_jeton_qui_ne_nomme_personne(marques, identite, ecrit, genre):
    """Seul le porteur d'une personne passe (session interactive, jeton `user`) : une clé
    d'org, un worker, un service ou un genre inconnu sont refusés, même porté par le sub
    d'un membre ; rien n'est écrit."""
    identite.sub, identite.axes = MEMBRE, {"token_kind": genre}
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(OUTIL, {}, direct=True, voie=garde.VOIE_MCP))
    assert r.value.code == garde.DIRECT_SEULEMENT and ecrit == []


@pytest.mark.parametrize("identite_de", ["platform_worker", "service_identity"])
def test_refuse_une_identite_de_la_plateforme(marques, identite, identite_de):
    import importlib
    module = importlib.import_module(f"oto_mcp.auth.{identite_de}")
    identite.sub = MEMBRE
    module.set_current({"sub": MEMBRE})
    try:
        with pytest.raises(garde.RefusLectureSensible) as r:
            asyncio.run(garde.avant(OUTIL, {}, direct=True, voie=garde.VOIE_MCP))
    finally:
        module.set_current(None)
    assert r.value.code == garde.DIRECT_SEULEMENT


def test_le_patient_exige_manque(marques, identite):
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(OUTIL_EXIGE, {}, direct=True, voie=garde.VOIE_MCP))
    assert r.value.code == garde.PATIENT_REQUIS


# ── les lignes : une par patient servi ───────────────────────────────────────

def _admis(outil, args):
    return asyncio.run(garde.avant(outil, args, direct=True, voie=garde.VOIE_MCP))


def test_une_liste_de_n_patients_ecrit_n_lignes_sous_un_call_uid(marques, identite, ecrit):
    asyncio.run(garde.apres(_admis(OUTIL, {"op": "visits"}), _liste("p1", "p2", "p3"), "c-1"))
    (tx,) = ecrit
    assert [r["patient"] for r in tx] == ["p1", "p2", "p3"]
    assert {r["call_uid"] for r in tx} == {"c-1"}
    assert [r["dossier"] for r in tx] == ["visit:1", "visit:2", "visit:3"]
    assert {(r["org_id"], r["utilisateur_id"], r["outil"], r["nature"]) for r in tx} == {
        (ORG, ADMIN, OUTIL, "visits")}
    # aucune clé relevée hors de `en_cours` : la voie est dite, le compte vide
    assert {(r["voie"], r["compte"]) for r in tx} == {(garde.VOIE_MCP, None)}


def test_une_voie_inconnue_est_une_faute_de_l_appelant(marques, identite):
    with pytest.raises(ValueError):
        asyncio.run(garde.avant(OUTIL, {}, direct=True, voie="recette"))


def test_le_resolveur_releve_la_cle_qui_sert_l_appel_marque(marques, identite):
    """La clé du coffre résolue PENDANT l'appel marqué est relevée, une fois ; hors de
    l'appel marqué, rien. Plusieurs clés : toutes, dans l'ordre."""
    from oto_mcp import instance_refs
    from oto_mcp.access import resolve
    from oto_mcp.access.resolved_credential import ResolvedCredential

    def cle(entite, compte=""):
        return ResolvedCredential(provider="nextmotion", secret="k", is_platform=False,
                                  mode=entite, entity_type=entite, entity_id=str(ORG),
                                  account=compte)
    appel = _admis(OUTIL, {})
    resolve._note_resolved_instance(cle("org"))            # avant l'appel : ignorée
    with garde.en_cours(OUTIL, appel):
        resolve._note_resolved_instance(cle("org"))
        resolve._note_resolved_instance(cle("org"))
    resolve._note_resolved_instance(cle("org", "autre"))   # après : ignorée
    ref = instance_refs.ref_for_credential("org", str(ORG), "nextmotion", "")
    assert ref and appel.comptes == [ref] and garde.compte_de(appel) == ref
    with garde.en_cours(OUTIL, appel):
        resolve._note_resolved_instance(cle("org", "b"))
    assert garde.compte_de(appel) == ",".join(
        [ref, instance_refs.ref_for_credential("org", str(ORG), "nextmotion", "b")])


def test_une_liste_vide_n_ecrit_rien(marques, identite, ecrit):
    asyncio.run(garde.apres(_admis(OUTIL, {}), {"data": []}, "c-2"))
    assert ecrit == []


def test_le_patient_exige_nomme_chaque_ligne(marques, identite, ecrit):
    appel = _admis(OUTIL_EXIGE, {"patient_id": "p9"})
    asyncio.run(garde.apres(appel, {"notes": [{"id": 1}, {"id": 2}]}, "c-3"))
    (tx,) = ecrit
    assert [(r["patient"], r["dossier"]) for r in tx] == [("p9", "1"), ("p9", "2")]


def test_un_dossier_sans_patient_ne_se_rend_pas(marques, identite, ecrit):
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.apres(_admis(OUTIL, {}), {"data": [{"id": 1, "patient_id": None}]},
                                "c-4"))
    assert r.value.code == garde.PATIENT_INCONNU and ecrit == []


def test_une_reference_qui_n_est_pas_opaque_refuse(marques, identite, ecrit):
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.apres(_admis(OUTIL, {}), _liste("Jeanne Exemple"), "c-5"))
    assert r.value.code == garde.JOURNAL_EN_ECHEC and ecrit == []


def test_un_journal_en_echec_refuse_sans_rien_dire_du_contenu(marques, identite, monkeypatch,
                                                                caplog):
    def panne(lignes):
        raise RuntimeError("INSERT … VALUES ('p1', …)")
    monkeypatch.setattr(journal, "ecrire", panne)
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.apres(_admis(OUTIL, {}), _liste("p1"), "c-6"))
    assert r.value.code == garde.JOURNAL_EN_ECHEC
    assert "p1" not in caplog.text and "RuntimeError" in caplog.text


def test_un_resultat_d_erreur_n_ecrit_rien(marques, identite, ecrit):
    asyncio.run(garde.apres(_admis(OUTIL, {}), SimpleNamespace(is_error=True), "c-7"))
    assert ecrit == []


# ── chemin 1 : l'appel MCP direct (middleware) ──────────────────────────────

def _contexte(nom, args):
    return SimpleNamespace(message=SimpleNamespace(name=nom, arguments=args))


def _mw():
    from oto_mcp.middleware.lecture_sensible import LectureSensibleMiddleware
    return LectureSensibleMiddleware()


def test_mcp_direct_ecrit_avant_de_rendre(marques, identite, ecrit):
    ordre = []

    async def connecteur(ctx):
        ordre.append(("connecteur", len(ecrit)))
        session_org.noter_compte_resolu(COMPTE)   # ce que le résolveur verse
        return _liste("p1", "p2")
    out = asyncio.run(_mw().on_call_tool(_contexte(OUTIL, {}), connecteur))
    assert out == _liste("p1", "p2")
    assert ordre == [("connecteur", 0)] and len(ecrit) == 1 and len(ecrit[0]) == 2
    assert {(r["voie"], r["compte"]) for r in ecrit[0]} == {(garde.VOIE_MCP, COMPTE)}


def test_mcp_direct_refuse_qui_n_est_pas_membre_sans_toucher_le_connecteur(marques, identite,
                                                                           ecrit):
    identite.sub = HORS

    async def connecteur(ctx):
        raise AssertionError("le connecteur ne doit pas être appelé")
    with pytest.raises(McpError) as r:
        asyncio.run(_mw().on_call_tool(_contexte(OUTIL, {}), connecteur))
    assert _code(r.value) == garde.MEMBRE_SEULEMENT and ecrit == []


def test_mcp_direct_refuse_l_admin_plateforme_hors_de_l_org(marques, identite, ecrit):
    identite.sub = PLAT_HORS

    async def connecteur(ctx):
        raise AssertionError("le connecteur ne doit pas être appelé")
    with pytest.raises(McpError) as r:
        asyncio.run(_mw().on_call_tool(_contexte(OUTIL, {}), connecteur))
    assert _code(r.value) == garde.MEMBRE_SEULEMENT and ecrit == []


def test_mcp_direct_connecteur_en_echec_n_ecrit_rien(marques, identite, ecrit):
    async def connecteur(ctx):
        raise RuntimeError("amont indisponible")
    with pytest.raises(RuntimeError):
        asyncio.run(_mw().on_call_tool(_contexte(OUTIL, {}), connecteur))
    assert ecrit == []


def test_mcp_direct_journal_en_echec_ne_rend_rien(marques, identite, monkeypatch):
    monkeypatch.setattr(journal, "ecrire", lambda l: (_ for _ in ()).throw(OSError("pg")))

    async def connecteur(ctx):
        return _liste("p1")
    with pytest.raises(McpError) as r:
        asyncio.run(_mw().on_call_tool(_contexte(OUTIL, {}), connecteur))
    assert _code(r.value) == garde.JOURNAL_EN_ECHEC


def test_mcp_direct_hors_marque_passe_tel_quel(identite, ecrit):
    async def suite(ctx):
        return "servi"
    assert asyncio.run(_mw().on_call_tool(_contexte("serper_search", {}), suite)) == "servi"
    assert ecrit == []


# ── chemin 2 : `executer_cible` (oto_call, recettes, fonctions, cascades…) ───

@pytest.fixture
def cible(monkeypatch, identite):
    """`executer_cible` avec ses gardes amont ouvertes : on ne juge que la sienne."""
    from oto_mcp.tools import meta

    async def rien(*a, **k):
        return None

    async def aucune(*a, **k):
        return []
    monkeypatch.setattr(meta.call_axes, "axes_for_call", lambda name: [])
    monkeypatch.setattr(meta.run_org, "pin_for_call", aucune)
    monkeypatch.setattr(meta.outils_du_travail, "exiger", rien)
    monkeypatch.setattr(meta.activation_gate, "require_active", rien)
    monkeypatch.setattr(meta.access_level_gate, "require_covered", rien)
    monkeypatch.setattr(meta.budget, "ouvrir_appel", lambda *a, **k: None)
    monkeypatch.setattr(meta.access, "regler_appel", lambda *a, **k: None)
    monkeypatch.setattr(meta.access, "regler_echec", lambda *a, **k: None)
    monkeypatch.setattr(meta, "_trace_target_call", rien)
    monkeypatch.setattr(meta.connector_health, "suivre_appel", rien)
    monkeypatch.setattr(meta.redaction, "redact_result", lambda service, r: r)
    appels = []

    class Outil:
        parameters = {"type": "object", "properties": {}}

        async def run(self, args):
            appels.append(dict(args))
            session_org.noter_compte_resolu(COMPTE)   # ce que le résolveur verse
            return _liste("p1", "p2")

    def jouer(nom, *, direct):
        return asyncio.run(meta.executer_cible(Outil(), identite.sub, nom, nom, {},
                                               direct=direct))
    jouer.appels = appels
    return jouer


def test_oto_call_sert_l_admin_et_journalise(marques, cible, ecrit):
    issue = cible(OUTIL, direct=True)
    assert issue.ok and len(ecrit) == 1 and [r["patient"] for r in ecrit[0]] == ["p1", "p2"]
    assert {(r["voie"], r["compte"]) for r in ecrit[0]} == {(garde.VOIE_OTO_CALL, COMPTE)}


def test_oto_call_journal_en_echec_trace_la_cible_en_echec(marques, cible, monkeypatch):
    """Le journal est écrit AVANT que la ligne de la cible ne soit tracée : s'il échoue,
    rien n'est rendu, et la ligne de la cible dit l'échec, avec son code."""
    from oto_mcp.tools import meta
    traces = []

    async def tracer(sub, name, args, ok, err, *a, **k):
        traces.append((name, ok, err))
    monkeypatch.setattr(meta, "_trace_target_call", tracer)
    monkeypatch.setattr(journal, "ecrire", lambda l: (_ for _ in ()).throw(OSError("pg")))
    with pytest.raises(McpError) as r:
        cible(OUTIL, direct=True)
    assert _code(r.value) == garde.JOURNAL_EN_ECHEC
    assert traces == [(OUTIL, False, garde.JOURNAL_EN_ECHEC)]


def test_oto_call_journal_ecrit_avant_la_trace_de_la_cible(marques, cible, ecrit, monkeypatch):
    from oto_mcp.tools import meta
    traces = []

    async def tracer(sub, name, args, ok, err, *a, **k):
        traces.append((ok, err, len(ecrit)))
    monkeypatch.setattr(meta, "_trace_target_call", tracer)
    assert cible(OUTIL, direct=True).ok
    assert traces == [(True, None, 1)]


def test_oto_call_refuse_qui_n_est_pas_membre_avant_le_connecteur(marques, cible, identite,
                                                                   ecrit):
    identite.sub = HORS
    with pytest.raises(McpError) as r:
        cible(OUTIL, direct=True)
    assert _code(r.value) == garde.MEMBRE_SEULEMENT
    assert cible.appels == [] and ecrit == []


def test_oto_call_refuse_l_admin_plateforme_hors_de_l_org(marques, cible, identite, ecrit):
    identite.sub = PLAT_HORS
    with pytest.raises(McpError) as r:
        cible(OUTIL, direct=True)
    assert _code(r.value) == garde.MEMBRE_SEULEMENT
    assert cible.appels == [] and ecrit == []


def test_recette_fonction_cascade_refusees(marques, cible, ecrit):
    """Tout appelant d'`executer_cible` autre qu'`oto_call` laisse `direct` à False."""
    with pytest.raises(McpError) as r:
        cible(OUTIL, direct=False)
    assert _code(r.value) == garde.DIRECT_SEULEMENT
    assert cible.appels == [] and ecrit == []


def test_seul_oto_call_passe_direct():
    """Le code tient le fail-closed : un seul site d'appel pose `direct=True`."""
    racine = pathlib.Path(__file__).resolve().parent.parent / "oto_mcp"
    sites = [str(p.relative_to(racine)) for p in racine.rglob("*.py")
             if re.search(r"executer_cible\([^)]*direct=True", p.read_text(encoding="utf-8"))]
    assert sites == ["tools/meta.py"]


# ── chemin 3 : la face REST (`POST /api/me/tools/{name}/call`) ──────────────

@pytest.fixture
def rest(monkeypatch, identite):
    from oto_mcp.capabilities import tools_me
    from oto_mcp.capabilities._types import ResolvedCtx
    appels = []

    def fn(**kw):   # sync : servie en threadpool, le relevé remonte quand même
        appels.append(kw)
        session_org.noter_compte_resolu(COMPTE)   # ce que le résolveur verse
        return _liste("p1")
    monkeypatch.setattr(tools_me, "is_testable", lambda name: True)

    async def outil(name):
        return SimpleNamespace(fn=fn)
    monkeypatch.setattr(tools_me, "_tool_by_name", outil)

    def jouer(sub, nom=OUTIL):
        identite.sub = None   # la face REST nomme son appelant par le sub-override
        return asyncio.run(tools_me._call(ResolvedCtx(sub=sub, org_id=ORG),
                                          tools_me.ToolCallInput(name=nom, arguments={})))
    jouer.appels = appels
    return jouer


def test_rest_sert_l_admin_et_journalise(marques, rest, ecrit):
    out = rest(ADMIN)
    assert out["ok"] and ecrit[0][0]["token_kind"] == "rest"
    assert ecrit[0][0]["utilisateur_id"] == ADMIN
    assert (ecrit[0][0]["voie"], ecrit[0][0]["compte"]) == (garde.VOIE_REST, COMPTE)


@pytest.mark.parametrize("genre,journalise", [(None, "rest"), ("user", "user")])
def test_rest_journalise_le_vrai_type_de_jeton(marques, rest, ecrit, genre, journalise):
    jeton = hooks.poser_porteur_rest({"sub": MEMBRE, "token_kind": genre})
    try:
        assert rest(MEMBRE)["ok"]
    finally:
        hooks.retirer_porteur_rest(jeton)
    assert ecrit[0][0]["token_kind"] == journalise


@pytest.mark.parametrize("genre", ["org", "worker", "service", "delegation"])
def test_rest_refuse_un_jeton_qui_ne_nomme_personne(marques, rest, ecrit, genre):
    from oto_mcp.capabilities._types import AuthzDenied
    jeton = hooks.poser_porteur_rest({"sub": MEMBRE, "token_kind": genre})
    try:
        with pytest.raises(AuthzDenied):
            rest(MEMBRE)
    finally:
        hooks.retirer_porteur_rest(jeton)
    assert rest.appels == [] and ecrit == []


@pytest.mark.parametrize("genre,attendu", [("org", 403), ("tiers", 403), ("worker", 403),
                                           ("user", 200), (None, 200)])
def test_la_route_lit_le_porteur_publie_par_l_authentification(
        monkeypatch, marques, identite, ecrit, genre, attendu):
    """Par la vraie route (`POST /api/me/tools/{name}/call`, adaptateur compris) : le
    porteur que l'authentification publie dans le scope décide, pas le sub."""
    from _datastore_rest import call, stub_authz

    from oto_mcp.capabilities import tools_me
    stub_authz(monkeypatch, org_id=ORG)

    async def fn(**kw):
        return _liste("p1")

    async def outil(name):
        return SimpleNamespace(fn=fn)
    monkeypatch.setattr(tools_me, "is_testable", lambda name: True)
    monkeypatch.setattr(tools_me, "_tool_by_name", outil)
    identite.sub = None
    code, out = call("me.tools.call", path_params={"name": OUTIL}, body={}, sub=MEMBRE,
                     principal={"sub": MEMBRE, "token_id": 1, "token_kind": genre})
    assert code == attendu, out
    if attendu == 403:
        assert out["error"] == garde.DIRECT_SEULEMENT and ecrit == []
    else:
        assert ecrit[0][0]["token_kind"] == (genre or "rest")


def test_rest_sert_un_simple_membre(marques, rest, ecrit):
    out = rest(MEMBRE)
    assert out["ok"] and ecrit[0][0]["utilisateur_id"] == MEMBRE


def test_rest_refuse_qui_n_est_pas_membre(marques, rest, ecrit):
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as r:
        rest(HORS)
    assert (r.value.status, r.value.code) == (403, garde.MEMBRE_SEULEMENT)
    assert rest.appels == [] and ecrit == []


def test_rest_refuse_l_admin_plateforme_hors_de_l_org(marques, rest, ecrit):
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as r:
        rest(PLAT_HORS)
    assert (r.value.status, r.value.code) == (403, garde.MEMBRE_SEULEMENT)
    assert rest.appels == [] and ecrit == []


def test_rest_journal_en_echec_ne_rend_rien(marques, rest, monkeypatch):
    from oto_mcp.capabilities._types import AuthzDenied
    monkeypatch.setattr(journal, "ecrire", lambda l: (_ for _ in ()).throw(OSError("pg")))
    with pytest.raises(AuthzDenied) as r:
        rest(ADMIN)
    assert (r.value.status, r.value.code) == (503, garde.JOURNAL_EN_ECHEC)


# ── ce qui n'est jamais gardé ────────────────────────────────────────────────

def test_les_arguments_de_recherche_partent_en_empreinte(marques):
    from oto_mcp import journal_secrets
    assert "search" in journal_secrets.secret_arg_names(OUTIL)
    assert "search" not in journal_secrets.secret_arg_names(OUTIL_EXIGE)


def test_l_erreur_d_un_outil_marque_est_tue_au_journal_d_appels(marques):
    from oto_mcp import calllog
    e = RuntimeError("dossier de Jeanne Exemple introuvable")
    assert "Jeanne" not in calllog.erreur_journalisable(OUTIL, e)
    assert "Jeanne" not in calllog.erreur_journalisable("oto_call", e, {"name": OUTIL})
    assert "Jeanne" in calllog.erreur_journalisable("serper_search", e)


def test_l_erreur_d_une_ecriture_attribuee_a_un_outil_marque_est_tue(marques):
    """Une écriture qui cite `via=<outil marqué>` est refusée ; le message de son échec
    — une validation d'arguments comprise — recopie les valeurs qu'elle portait : le
    journal d'appels n'en garde que la nature, en direct comme sous `oto_call`. Attribuée
    à un autre outil, ou à aucun, elle la tait aussi : c'est un refus de tableau. Un outil
    qui n'écrit pas dans un tableau garde son message."""
    from oto_mcp import calllog
    e = ValueError("rows[0].nom: 'Jeanne Exemple' is not valid")
    args = {"datastore": "5", "op": "insert", "rows": [{"nom": "Jeanne Exemple"}],
            "via": OUTIL}
    assert "Jeanne" not in calllog.erreur_journalisable("data_write", e, args)
    assert "Jeanne" not in calllog.erreur_journalisable(
        "oto_call", e, {"name": "data_write", "arguments": args})
    for autres in ({**args, "via": "serper_search"},
                   {k: v for k, v in args.items() if k != "via"}):
        assert calllog.erreur_journalisable("data_write", e, autres) == (
            "withheld: ValueError (message withheld)")
        assert calllog.erreur_journalisable("serper_search", e, autres) == str(e)


def test_sentry_n_emporte_rien_sous_une_lecture_sensible(marques):
    from oto_mcp import sentry_setup
    evenement = {"exception": {"values": [{"type": "RuntimeError",
                                           "value": "patient Jeanne Exemple"}]},
                 "breadcrumbs": {"values": [{"message": "Jeanne"}]},
                 "extra": {"x": "Jeanne"}, "logentry": {"message": "Jeanne"}}
    with garde.en_cours(OUTIL):
        sorti = sentry_setup._before_send(evenement, {})
    assert sorti is not None and "Jeanne" not in repr(sorti)


def test_l_agent_integre_n_appelle_pas_un_outil_marque(marques):
    from oto_mcp.capabilities.copilot import classement
    assert classement.interdit(OUTIL)
    marque.retirer(OUTIL)
    assert not classement.interdit(OUTIL)


def test_le_fil_des_runs_ne_garde_pas_un_outil_marque(marques):
    from oto_mcp.capabilities import run_thread
    from oto_mcp.capabilities._types import AuthzDenied
    tour = {"tool_calls": [{"name": "serper_search", "ok": True},
                           {"name": OUTIL, "ok": True}]}
    with pytest.raises(AuthzDenied) as r:
        run_thread._refuser_lecture_sensible("tool", tour)
    assert (r.value.status, r.value.code) == (422, "sensitive_read_not_kept")
    # Un appel refusé (rien servi) ou un autre rôle passe.
    run_thread._refuser_lecture_sensible("tool", {"tool_calls": [{"name": OUTIL, "ok": False}]})
    run_thread._refuser_lecture_sensible("assistant", tour)


def test_l_agent_heberge_n_atteint_pas_l_outil(marques, identite):
    """Le fil des runs est déjà couvert en amont : le jeton d'un agent hébergé est refusé
    à l'appel, donc rien d'un outil marqué ne peut s'y retrouver de sa main."""
    identite.axes = {"token_kind": "delegation"}
    with pytest.raises(McpError) as r:
        asyncio.run(_mw().on_call_tool(_contexte(OUTIL, {}), None))
    assert _code(r.value) == garde.DIRECT_SEULEMENT


def test_ecrire_dans_un_tableau_via_un_outil_marque_est_refuse(marques):
    from oto_mcp.datastore import via
    with pytest.raises(McpError) as r:
        via.verifier(OUTIL)
    assert _code(r.value) == garde.DIRECT_SEULEMENT


# ── les outils marqués de l'instance : chacun tenu par les mêmes refus ────────

from oto_mcp.tools import nextmotion_dossier, nextmotion_patient  # noqa: E402,F401

#: Les outils que l'instance marque — lus dans le registre, jamais recopiés.
MARQUES_INSTANCE = sorted(marque.outils_marques())


def test_toute_lecture_marquee_est_reservee():
    assert len(MARQUES_INSTANCE) >= 2
    assert all(marque.est_reservee(o) for o in MARQUES_INSTANCE)


@pytest.mark.parametrize("outil", MARQUES_INSTANCE)
def test_un_outil_de_l_instance_refuse_qui_n_est_pas_membre(outil, identite):
    identite.sub = HORS
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(outil, {}, direct=True, voie=garde.VOIE_MCP))
    assert r.value.code == garde.MEMBRE_SEULEMENT


@pytest.mark.parametrize("outil", MARQUES_INSTANCE)
def test_un_outil_de_l_instance_refuse_l_appel_indirect(outil, identite):
    """Recette, fonction, cascade, agent intégré : `executer_cible` sans `direct`."""
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(outil, {}, direct=False, voie=garde.VOIE_MCP))
    assert r.value.code == garde.DIRECT_SEULEMENT


@pytest.mark.parametrize("outil", MARQUES_INSTANCE)
@pytest.mark.parametrize("axes,travail", [({"token_kind": "delegation"}, None),
                                          ({}, object())])
def test_un_outil_de_l_instance_refuse_un_agent_heberge(outil, identite, axes, travail):
    identite.axes, identite.travail = axes, travail
    with pytest.raises(garde.RefusLectureSensible) as r:
        asyncio.run(garde.avant(outil, {}, direct=True, voie=garde.VOIE_MCP))
    assert r.value.code == garde.DIRECT_SEULEMENT


@pytest.mark.parametrize("outil", MARQUES_INSTANCE)
def test_un_outil_de_l_instance_n_est_garde_nulle_part(outil):
    """Agent intégré, fil des runs, écriture dans un tableau : refusés."""
    from oto_mcp.capabilities import run_thread
    from oto_mcp.capabilities._types import AuthzDenied
    from oto_mcp.capabilities.copilot import classement
    from oto_mcp.datastore import via
    assert classement.interdit(outil)
    with pytest.raises(AuthzDenied) as r:
        run_thread._refuser_lecture_sensible("tool", {"tool_calls": [{"name": outil,
                                                                      "ok": True}]})
    assert r.value.code == "sensitive_read_not_kept"
    with pytest.raises(McpError) as r:
        via.verifier(outil)
    assert _code(r.value) == garde.DIRECT_SEULEMENT


@pytest.mark.parametrize("outil", MARQUES_INSTANCE)
def test_l_erreur_d_un_outil_de_l_instance_est_tue(outil):
    from oto_mcp import calllog
    e = RuntimeError("dossier de Jeanne Exemple introuvable")
    assert "Jeanne" not in calllog.erreur_journalisable(outil, e)
    assert "Jeanne" not in calllog.erreur_journalisable("oto_call", e, {"name": outil})


# ── l'ajout seul, lu dans le code ────────────────────────────────────────────

def test_ajout_seul():
    """Aucune requête du dépôt ne modifie ni ne supprime une ligne du journal, hors la
    purge datée de `db/lectures_sensibles.purger`. La table n'est pas non plus dans
    l'inventaire de `migrate_sub`, qui réécrirait son sub."""
    from oto_mcp.db.users import _SUB_COLUMNS
    assert not {t for t, _ in _SUB_COLUMNS} & {journal.TABLE}
    racine = pathlib.Path(__file__).resolve().parent.parent / "oto_mcp"
    motif = re.compile(r"(UPDATE|DELETE\s+FROM|TRUNCATE)\s+(TABLE\s+)?lectures_sensibles\b",
                       re.I)
    trouves = []
    for p in racine.rglob("*.py"):
        for m in motif.finditer(p.read_text(encoding="utf-8")):
            trouves.append((str(p.relative_to(racine)), m.group(0)))
    # Le seul DELETE : le corps de la fonction de purge (`CORPS_PURGE`).
    assert trouves == [("db/lectures_sensibles.py",
                        "DELETE FROM lectures_sensibles")], trouves
    src = (racine / "db" / "lectures_sensibles.py").read_text(encoding="utf-8")
    assert src.count("DELETE FROM lectures_sensibles l WHERE") == 1
    assert "DELETE FROM lectures_sensibles l WHERE" in journal.CORPS_PURGE
    assert journal.JOURS_DEFAUT == 365


#: L'empreinte du corps de la fonction de purge, figée.
EMPREINTE_CORPS_PURGE = "108eb8682b46873711d39ce554e42ef108f64d2511a014b7bcc2131025ec27ba"


def test_le_corps_de_la_purge_est_fige():
    """Le contrôle du rôle compare la fonction posée au texte de SA version : un corps
    changé empêche la version précédente de redémarrer. Avant de mettre l'empreinte à
    jour, lire la règle au-dessus de `CORPS_PURGE` (db/lectures_sensibles.py)."""
    import hashlib
    assert hashlib.sha256(journal.CORPS_PURGE.encode()).hexdigest() == EMPREINTE_CORPS_PURGE, (
        "CORPS_PURGE a changé : la version précédente ne redémarrera plus sur la fonction "
        "posée par celle-ci. Livrer en deux tags : le premier admet l'ancien ET le "
        "nouveau corps (role_applicatif.SECURITY_DEFINER_ADMISES) et pose encore "
        "l'ancien, le second pose le nouveau ; puis mettre l'empreinte à jour")


# ── la route de service : le rôle, puis la liste fermée d'orgs ───────────────

@pytest.fixture
def service(monkeypatch):
    from oto_mcp.auth import service_identity
    monkeypatch.setenv(service_identity.ENV_ORGS_READ_AUDIT,
                       '{"m2m-outil-org": [%d], "m2m-autre": []}' % ORG)

    def poser(client, roles_):
        service_identity.set_current({"sub": f"service:{client}", "client_id": client,
                                      "roles": frozenset(roles_)})
        return f"service:{client}"
    yield poser
    service_identity.set_current(None)


def _juger(sub, org_id):
    """La règle (le rôle), puis le handler jusqu'au journal (l'org liée)."""
    from oto_mcp.capabilities import lectures_sensibles as cap
    from oto_mcp.capabilities import registry
    from oto_mcp.capabilities._types import RawCtx
    regle = next(c for c in registry.CAPABILITIES
                 if c.key == "service.org.connector_reads").authz
    ctx = regle(RawCtx(sub=sub), cap.ConnectorReadsInput(org_id=org_id))
    cap.exiger_org_liee(org_id)
    return ctx


def test_route_le_client_lie_a_l_org_passe(service):
    ctx = _juger(service("m2m-outil-org", {"read_audit"}), ORG)
    assert ctx.role == "service:read_audit"


def test_route_sans_le_role_est_refusee(service):
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as r:
        _juger(service("m2m-outil-org", {"commerce"}), ORG)
    assert (r.value.status, r.value.code) == (403, "service_role_missing")


@pytest.mark.parametrize("client,org_id", [("m2m-outil-org", ORG + 1), ("m2m-autre", ORG),
                                           ("m2m-inconnu", ORG)])
def test_route_hors_de_la_liste_fermee_est_refusee(service, client, org_id):
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as r:
        _juger(service(client, {"read_audit"}), org_id)
    assert (r.value.status, r.value.code) == (403, "service_org_not_allowed")


def test_route_une_declaration_illisible_ne_lie_rien(service, monkeypatch):
    from oto_mcp.auth import service_identity
    monkeypatch.setenv(service_identity.ENV_ORGS_READ_AUDIT, "[1, 2]")
    assert service_identity.orgs_liees("m2m-outil-org") == frozenset()


def test_route_un_compte_n_y_entre_pas(service):
    from oto_mcp.capabilities._types import AuthzDenied
    from oto_mcp.auth import service_identity
    service_identity.set_current(None)
    with pytest.raises(AuthzDenied) as r:
        _juger(ADMIN, ORG)
    assert r.value.code == "service_required"


@pytest.fixture
def cluster(monkeypatch):
    """L'identité du cluster qui sert le journal, sans base : `cluster.k = …`."""
    etat = SimpleNamespace(k="7311000000000000001")
    monkeypatch.setattr(journal, "identite_du_cluster", lambda: etat.k)
    return etat


def test_route_page_bornee_et_curseur_suivant(monkeypatch, cluster):
    from oto_mcp.capabilities import lectures_sensibles as cap
    vu = {}

    def page(org_id, *, apres, limite, connecteur=None):
        vu.update(org=org_id, apres=apres, limite=limite, connecteur=connecteur)
        return [{**{k: None for k in journal.COLONNES_SERVIES}, "id": 7, "xact_id": "900"}]
    monkeypatch.setattr(cap.journal, "page", page)
    monkeypatch.setattr(cap, "org_ou_404", lambda org_id: None)
    monkeypatch.setattr(cap, "exiger_org_liee", lambda org_id: None)
    assert cap.ConnectorReadsInput(org_id=ORG).limit == 500
    assert cap.ConnectorReadsInput(org_id=ORG, limit=5000).limit == 1000
    out = cap._connector_reads(None, cap.ConnectorReadsInput(org_id=ORG, connector="fictif"))
    assert cap.decoder_curseur(out["curseur_suivant"], ORG, "fictif") == ("900", 7)
    assert "xact_id" not in out["lignes"][0] and vu["connecteur"] == "fictif"
    # Une page vide rend le curseur reçu, jamais null.
    monkeypatch.setattr(cap.journal, "page", lambda *a, **k: [])
    suite = cap._connector_reads(None, cap.ConnectorReadsInput(
        org_id=ORG, after=out["curseur_suivant"], connector="fictif"))
    assert suite == {"lignes": [], "curseur_suivant": out["curseur_suivant"]}



def test_route_le_curseur_est_lie_a_son_filtre(cluster):
    """Le filtre `connector` décale la position : un curseur pris sous un filtre ne se
    reprend ni sous un autre, ni sans filtre (et inversement)."""
    from oto_mcp.capabilities import lectures_sensibles as cap
    from oto_mcp.capabilities._types import AuthzDenied
    sous_filtre = cap.encoder_curseur(ORG, "900", 7, "fictif")
    assert cap.decoder_curseur(sous_filtre, ORG, "fictif") == ("900", 7)
    for autre in (None, "autre"):
        with pytest.raises(AuthzDenied) as r:
            cap.decoder_curseur(sous_filtre, ORG, autre)
        assert r.value.code == "invalid_cursor"
    with pytest.raises(AuthzDenied):
        cap.decoder_curseur(cap.encoder_curseur(ORG, "900", 7), ORG, "fictif")


def test_route_un_curseur_d_une_autre_base_est_refuse(cluster):
    """Un `xact_id` n'a de sens que dans le cluster qui l'a émis : après un déménagement
    de base, un curseur ancien est refusé (on repart du début), jamais relu. Un curseur
    qui ne nomme pas sa base est refusé de même."""
    import base64
    import json

    from oto_mcp.capabilities import lectures_sensibles as cap
    from oto_mcp.capabilities._types import AuthzDenied
    ancien = cap.encoder_curseur(ORG, "900", 7)
    assert cap.decoder_curseur(ancien, ORG) == ("900", 7)
    cluster.k = "7311000000000000002"
    with pytest.raises(AuthzDenied) as r:
        cap.decoder_curseur(ancien, ORG)
    assert r.value.code == "invalid_cursor"
    sans_base = base64.urlsafe_b64encode(json.dumps(
        {"o": ORG, "x": "900", "i": 7, "c": None}).encode()).decode().rstrip("=")
    with pytest.raises(AuthzDenied) as r:
        cap.decoder_curseur(sans_base, ORG)
    assert r.value.code == "invalid_cursor"


# ── la conservation : posée par la plateforme, 180 jours au moins, auditée ──

def _cap(cle):
    from oto_mcp.capabilities import registry
    return next(c for c in registry.CAPABILITIES if c.key == cle)


def test_la_duree_se_pose_par_la_plateforme_seule():
    from oto_mcp.capabilities._authz import ORG_ADMIN_OF, SUPER_ADMIN
    pose = _cap("platform.org.connector_reads.retention.set")
    assert pose.authz is SUPER_ADMIN
    assert [(b.verb, b.path) for b in pose.rest_bindings()] == [
        ("PUT", "/api/admin/orgs/{id}/connector-reads/retention")]
    lue = _cap("org.connector_reads.retention.get")
    assert [(b.verb, b.path) for b in lue.rest_bindings()] == [
        ("GET", "/api/orgs/{id}/connector-reads/retention")]
    # Aucune autre capacité n'écrit la durée : l'admin d'org n'a pas de PUT.
    from oto_mcp.capabilities import registry
    assert not [c.key for c in registry.CAPABILITIES
                if c.key.endswith("connector_reads.retention.set") and c is not pose]


@pytest.fixture
def pose(monkeypatch):
    from contextlib import nullcontext
    from oto_mcp.capabilities import lectures_sensibles as cap
    faits = []
    monkeypatch.setattr(cap, "org_ou_404", lambda org_id: None)
    monkeypatch.setattr(cap.db, "transaction_d_ecriture", nullcontext)
    monkeypatch.setattr(cap.db, "insert_tool_call", faits.append)
    monkeypatch.setattr(cap.journal, "poser_conservation",
                        lambda org, jours, par: {"avant": 365, "jours": jours,
                                                 "pose_le": "2026-11-29", "pose_par": par})

    def jouer(jours):
        from oto_mcp.capabilities._types import ResolvedCtx
        return cap._retention_set(ResolvedCtx(sub=PLAT_HORS),
                                  cap.RetentionSetInput(org_id=ORG, days=jours))
    jouer.faits = faits
    return jouer


def test_moins_de_180_jours_est_refuse(pose):
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as r:
        pose(179)
    assert (r.value.status, r.value.code) == (400, "retention_below_minimum")
    assert pose.faits == []


def test_chaque_changement_est_un_fait_d_audit(pose):
    out = pose(400)
    assert out["days"] == 400
    (fait,) = pose.faits
    assert (fait["tool"], fait["sub"], fait["org_id"]) == (
        "org.connector_reads.retention.set", PLAT_HORS, ORG)
    assert (fait["args"]["avant"], fait["args"]["apres"]) == (365, 400)


# ── l'effacement d'une org garde le journal ─────────────────────────────────

def test_l_effacement_d_une_org_garde_le_journal_et_sa_duree():
    from oto_mcp.effacement import disposition as dp
    for table in (journal.TABLE, journal.TABLE_CONSERVATION):
        d = dp.decision(table, dp.CLASSEMENT[table])
        assert d.action == dp.CONSERVER and d.action not in dp.ECRIVENT, table



@pytest.mark.parametrize("brut", ['{"m2m": [true]}', '{"m2m": ["41"]}', '{"m2m": [41.0]}',
                                  '{"m2m": 41}', '[41]', 'pas du json'])
def test_route_une_liste_d_orgs_douteuse_ne_lie_rien(monkeypatch, brut):
    from oto_mcp.auth import service_identity
    monkeypatch.setenv(service_identity.ENV_ORGS_READ_AUDIT, brut)
    assert service_identity.orgs_liees("m2m") == frozenset()


def test_route_une_liste_d_entiers_lie_ses_orgs(monkeypatch):
    from oto_mcp.auth import service_identity
    monkeypatch.setenv(service_identity.ENV_ORGS_READ_AUDIT, '{"m2m": [41, 42]}')
    assert service_identity.orgs_liees("m2m") == frozenset({41, 42})
    assert service_identity.orgs_liees("autre") == frozenset()
