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
    inv = {"id": 1, "resource_kind": "app", "resource_id": "5",
           "resource_role": "contributor", "invited_by": "u1"}
    return P, inv, etat


def test_exige_un_partage_utiliser_d_une_app_hors_standard_reste_en_attente(honorer,
                                                                            monkeypatch,
                                                                            caplog):
    P, inv, etat = honorer
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    assert P.honorer(inv, "u9") is None            # ni consommé, ni accordé
    assert "gardé en attente" in caplog.text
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
    def __init__(self, journal, occupee=False):
        self.journal, self.occupee = journal, occupee

    def execute(self, sql, params=None):
        self.journal.append(sql.split("(")[0].strip())
        if self.occupee and "pg_advisory_lock" in sql:
            raise psycopg.errors.LockNotAvailable("lock timeout")

    def close(self):
        self.journal.append("close")


def test_le_verrou_se_prend_une_fois_et_se_rend(monkeypatch):
    from oto_mcp.capabilities import apps_verrou as V
    journal: list[str] = []
    monkeypatch.setattr(V, "_connexion", lambda: _Conn(journal))
    monkeypatch.delenv(A.ENV_STANDARD_EXIGE, raising=False)
    with V.tenir(5):
        pass
    assert journal == []                           # éteint : aucune connexion
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    with V.tenir(5):
        with V.tenir("5"):                         # réentrant : pas d'attente sur soi
            pass
    assert journal == [f"SET lock_timeout = '{V.ATTENTE}'", "SELECT pg_advisory_lock",
                       "SELECT pg_advisory_unlock", "close"]


def test_au_dela_des_places_du_processus_un_conflit_sans_connexion(monkeypatch):
    import threading

    from oto_mcp.capabilities import apps_verrou as V
    journal: list[str] = []
    monkeypatch.setattr(V, "_connexion", lambda: _Conn(journal))
    monkeypatch.setattr(V, "_PLACES", threading.BoundedSemaphore(1))
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    assert V._PLACES.acquire(blocking=False)       # la seule place, prise ailleurs
    with pytest.raises(AuthzDenied) as e:
        with V.tenir(5):
            pass
    assert (e.value.status, e.value.code) == (409, "conflict") and journal == []
    V._PLACES.release()
    with V.tenir(5):
        pass
    assert journal[-1] == "close"


def test_une_app_tenue_trop_longtemps_rend_un_conflit_sans_rien_ecrire(monkeypatch):
    from oto_mcp.capabilities import apps_verrou as V
    journal: list[str] = []
    monkeypatch.setattr(V, "_connexion", lambda: _Conn(journal, occupee=True))
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    ecrit = []
    with pytest.raises(AuthzDenied) as e:
        with V.tenir(5):
            ecrit.append(1)
    assert (e.value.status, e.value.code) == (409, "conflict") and ecrit == []
    assert journal[-1] == "close"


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
