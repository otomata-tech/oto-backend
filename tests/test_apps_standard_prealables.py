"""Les préalables à l'allumage du standard de sécurité des apps
(`OTO_APPS_STANDARD_SECURITE_EXIGE`) : le compte à blanc (`apps_standard_compte`), le
partage Utiliser en attente d'une app hors standard (`partage_en_attente.honorer`) et le
verrou d'app (`capabilities/apps_verrou`). Logique pure, sans base."""
from __future__ import annotations

import psycopg
import pytest

from oto_mcp import apps_standard_compte as K
from oto_mcp.capabilities import apps as A
from oto_mcp.capabilities._types import AuthzDenied

# Écrit sans rôles : hors standard.
HORS = {"tables": {"leads": {"table": "12", "fields": ["name"], "add": ["name"]}}}
CONFORME = {"tables": {"leads": {"table": "12", "fields": ["name"]}},
            "roles": {"viewer": {}}, "default_role": "viewer"}


# ── Le compte à blanc ────────────────────────────────────────────────────────

def _app(i, manifest, **k):
    return {"id": i, "archivee": False, "owner_type": "user", "owner_id": "u1",
            "manifest": manifest, "prete": False, "brouillon": None, **k}


def test_le_compte_juge_chaque_app_avec_le_jugement_servi():
    apps = [_app(1, HORS), _app(2, CONFORME, brouillon=HORS), _app(3, HORS, archivee=True),
            _app(4, CONFORME, prete=True), _app(5, HORS)]
    partages = [
        {"resource_id": "1", "principal_type": "user", "principal_id": "u2",
         "role": "contributor", "app_scope": None},
        # Au propriétaire : n'expose rien de plus.
        {"resource_id": "5", "principal_type": "user", "principal_id": "u1",
         "role": "contributor", "app_scope": None},
        {"resource_id": "2", "principal_type": "org", "principal_id": "9",
         "role": "viewer", "app_scope": None}]
    lignes = {x["app_id"]: x for x in K.juger(apps, partages, {"3": 2})}
    assert lignes[1]["use"] == 1 and lignes[1]["en_ligne"] == {"writes_without_roles": 1}
    assert lignes[2]["use"] == 0 and lignes[2]["en_ligne"] == {}
    assert lignes[2]["brouillon"] == {"writes_without_roles": 1}
    assert lignes[3]["attente"] == 2 and lignes[3]["archivee"]
    assert lignes[4]["act_as"] and lignes[4]["brouillon"] is None
    assert lignes[5]["use"] == 0
    assert K.reste(list(lignes.values()))
    assert not K.reste([lignes[2], lignes[4], lignes[5]])


def test_les_portees_des_partages_entrent_dans_le_jugement():
    """La colonne qu'un `set_scope` borne, écrite par un rôle non borné : violation."""
    m = {"tables": {"leads": {"table": "12", "fields": ["name", "team"],
                              "set": {"team": ["a", "b"]}}},
         "roles": {"viewer": {"tables": {"leads": {"set": {}, "add": []}}}, "member": {}},
         "default_role": "viewer"}
    partages = [{"resource_id": "1", "principal_type": "user", "principal_id": "u2",
                 "role": "contributor", "app_scope": {"12": {"team": "a"}}}]
    (x,) = K.juger([_app(1, m)], partages, {})
    assert x["en_ligne"] == {"scope_field_write": 1}


def test_les_tableaux_bornes_sous_plusieurs_alias_se_comptent():
    vue = {"table": "21", "fields": ["email", "team"]}
    m = {"tables": {"fiches": vue, "fiches2": vue, "autre": {"table": "22"}},
         "roles": {"viewer": {"rows": {"fiches": {"email": "$email"},
                                       "fiches2": {"team": "$share"}}},
                   "partner": {"rows": {"fiches": {"email": "$email"}}},
                   "seul": {"rows": {"autre": {"x": "$share"}}}}}
    assert K.alias_multiples(m) == 2


def test_le_rapport_ne_porte_que_des_identifiants_et_des_comptes():
    lignes = K.juger([_app(41, HORS), _app(42, CONFORME)], [
        {"resource_id": "41", "principal_type": "user", "principal_id": "u2",
         "role": "contributor", "app_scope": None}], {})
    texte = "\n".join(K.lignes_du_rapport(lignes))
    assert "app #41" in texte and "app #42" not in texte
    assert "writes_without_roles=1" in texte and "leads" not in texte and "u2" not in texte


# ── Un partage Utiliser en attente d'une app hors standard ───────────────────

class _Consomme(Exception):
    pass


@pytest.fixture
def honorer(monkeypatch):
    from oto_mcp import db, ownership, partage_en_attente as P
    etat = {"manifest": HORS}
    monkeypatch.setattr(ownership, "can_govern", lambda *a: True)
    monkeypatch.setattr(db.apps, "get", lambda i: {"id": i, "manifest": etat["manifest"]})
    monkeypatch.setattr(db.apps, "app_role_grants", lambda rid: [])

    def _connect():
        raise _Consomme
    monkeypatch.setattr(P, "_connect", _connect)
    monkeypatch.setattr(P, "prevenir_l_emetteur", lambda inv: True)
    inv = {"id": 1, "resource_kind": "app", "resource_id": "5",
           "resource_role": "contributor", "invited_by": "u1"}
    return P, inv, etat


def test_exige_un_partage_utiliser_d_une_app_hors_standard_reste_en_attente(honorer,
                                                                            monkeypatch,
                                                                            caplog):
    P, inv, etat = honorer
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    assert P.honorer(inv, "u9") is None            # ni consommé, ni accordé
    assert "retenu" in caplog.text
    with pytest.raises(_Consomme):                 # Voir : n'expose rien, consommé
        P.honorer({**inv, "resource_role": "viewer"}, "u9")
    etat["manifest"] = CONFORME
    with pytest.raises(_Consomme):                 # corrigée : consommé
        P.honorer(inv, "u9")


def test_eteint_le_partage_en_attente_s_honore_comme_avant(honorer, monkeypatch):
    P, inv, _ = honorer
    monkeypatch.delenv(A.ENV_STANDARD_EXIGE, raising=False)
    with pytest.raises(_Consomme):
        P.honorer(inv, "u9")


# ── Le verrou d'app ──────────────────────────────────────────────────────────

class _Conn:
    def __init__(self, journal, tenu=True):
        self.journal, self.tenu = journal, tenu

    def execute(self, sql, params=None):
        self.journal.append(sql.split("(")[0].strip())
        tenu = self.tenu

        class _R:
            def fetchone(self):
                return {"tenu": tenu}
        return _R()

    def close(self):
        self.journal.append("close")


@pytest.fixture
def verrou(monkeypatch):
    import threading

    from oto_mcp.capabilities import apps_verrou as V
    from oto_mcp.db import _conn
    places = threading.BoundedSemaphore(2)
    monkeypatch.setattr(_conn, "_places", lambda: places)
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    return V, places


def test_le_verrou_se_prend_une_fois_et_se_rend(verrou, monkeypatch):
    V, places = verrou
    journal: list[str] = []
    monkeypatch.setattr(V, "_connexion", lambda: _Conn(journal))
    monkeypatch.delenv(A.ENV_STANDARD_EXIGE)
    with V.tenir(5):
        pass
    assert journal == []                           # éteint : aucune connexion
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    with V.tenir(5):
        with V.tenir("5"):                         # réentrant : pas d'attente sur soi
            pass
    assert journal == ["SELECT pg_try_advisory_lock", "SELECT pg_advisory_unlock", "close"]
    assert places._value == 2 and V._LOCAUX == {}  # place et verrou local rendus


def test_sans_place_hors_pool_un_conflit_sans_connexion(verrou, monkeypatch):
    V, places = verrou
    journal: list[str] = []
    monkeypatch.setattr(V, "_connexion", lambda: _Conn(journal))
    assert places.acquire(blocking=False) and places.acquire(blocking=False)
    with pytest.raises(AuthzDenied) as e:
        with V.tenir(5):
            pass
    assert (e.value.status, e.value.code) == (409, "conflict") and journal == []
    places.release()
    with V.tenir(5):
        pass


def test_une_connexion_impossible_rend_un_conflit_et_sa_place(verrou, monkeypatch):
    V, places = verrou

    def _ko():
        raise psycopg.OperationalError("connection timeout")
    monkeypatch.setattr(V, "_connexion", _ko)
    with pytest.raises(AuthzDenied) as e:
        with V.tenir(5):
            pass
    assert e.value.code == "conflict" and places._value == 2


def test_tenu_par_un_autre_processus_un_conflit_a_l_echeance(verrou, monkeypatch):
    V, places = verrou
    journal: list[str] = []
    monkeypatch.setattr(V, "_connexion", lambda: _Conn(journal, tenu=False))
    monkeypatch.setattr(V, "ATTENTE_S", 0.35)
    ecrit = []
    with pytest.raises(AuthzDenied) as e:
        with V.tenir(5):
            ecrit.append(1)
    assert e.value.code == "conflict" and ecrit == [] and places._value == 2
    assert journal.count("SELECT pg_try_advisory_lock") >= 2   # réessayé, place rendue
    assert journal.count("close") == journal.count("SELECT pg_try_advisory_lock")


def test_dans_le_processus_la_seconde_requete_attend_sans_place(verrou, monkeypatch):
    import threading
    V, places = verrou
    journal: list[str] = []
    monkeypatch.setattr(V, "_connexion", lambda: _Conn(journal))
    monkeypatch.setattr(V, "ATTENTE_S", 0.3)
    tenue, fin = threading.Event(), threading.Event()

    def tenir():
        with V.tenir(5):
            tenue.set()
            fin.wait(5)
    t = threading.Thread(target=tenir)
    t.start()
    assert tenue.wait(5)
    with pytest.raises(AuthzDenied):
        with V.tenir(5):
            pass
    assert places._value == 1                      # seule la requête qui tient a une place
    fin.set()
    t.join(5)
    with V.tenir(5):
        pass


def test_l_invite_d_un_partage_retenu_recoit_un_code_a_lui(monkeypatch):
    from oto_mcp import org_store, partage_en_attente as P
    from oto_mcp.capabilities.orgs import invites
    inv = {"id": 1, "resource_kind": "app", "resource_id": "5",
           "resource_role": "contributor", "invited_by": "u1"}
    monkeypatch.setattr(org_store, "get_invitation_by_token", lambda t: inv)
    monkeypatch.setattr(P, "_app_hors_standard", lambda kind, rid, role: True)
    with pytest.raises(AuthzDenied) as e:
        invites._garde_partage_d_app_retenu("jeton")
    assert (e.value.status, e.value.code) == (409, "app_pending_security_fix")
    assert "5" not in e.value.message
    monkeypatch.setattr(P, "_app_hors_standard", lambda kind, rid, role: False)
    invites._garde_partage_d_app_retenu("jeton")


def test_restreindre_compare_aussi_le_type_des_valeurs():
    ancien = {"12": {"n": 1}}
    assert A._restreint(ancien, {"12": {"n": 1, "m": "x"}})
    for autre in (True, 1.0, "1"):
        assert not A._restreint(ancien, {"12": {"n": autre}}), autre


def test_l_emetteur_d_un_partage_retenu_est_prevenu_une_fois_par_jour(monkeypatch):
    from oto_mcp import config, db, email, partage_en_attente as P
    from oto_mcp.capabilities import resources
    monkeypatch.setattr(P, "_prevenus", {})
    monkeypatch.setattr(db, "emails_by_subs", lambda subs: {"u1": "u1@example.test"})
    monkeypatch.setattr(db, "get_user", lambda sub: {"locale": "fr"})
    monkeypatch.setattr(db.apps, "get", lambda i: {"id": i, "title": "T"})
    monkeypatch.setattr(config, "front_for", lambda sub: ("https://front.test", None))
    monkeypatch.setattr(resources, "_lien_d_app", lambda sub, rid: "https://front.test/a")
    envois = []
    monkeypatch.setattr(email, "send_app_share_on_hold_email",
                        lambda to, **k: envois.append((to, k)) or True, raising=False)
    inv = {"id": 7, "resource_id": "5", "invited_by": "u1", "email": "n@example.test"}
    assert P.prevenir_l_emetteur(inv) and not P.prevenir_l_emetteur(inv)
    assert P.prevenir_l_emetteur({**inv, "id": 8})
    (to, k), _ = envois
    assert to == "u1@example.test" and k["name"] == "T" and k["invitee"] == "n@example.test"
    P._prevenus[7] -= P.PREVENU_TOUS_LES_S
    assert P.prevenir_l_emetteur(inv)


def test_le_courriel_a_l_emetteur_ne_dit_rien_des_regles_violees(monkeypatch):
    from oto_mcp import email as E
    from oto_mcp import email_templates as T
    envois = []
    monkeypatch.setattr(E, "_send", lambda to, subject, html, **k:
                        envois.append(subject + html) or True)
    for locale in ("fr", "en"):
        assert T.send_app_share_on_hold_email("x@example.test", name="T",
                                              invitee="n@example.test",
                                              app_url="https://u", locale=locale)
    assert all("n@example.test" in x and "writes_without_roles" not in x for x in envois)
