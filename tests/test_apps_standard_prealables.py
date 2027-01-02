"""Les préalables à l'allumage du standard de sécurité des apps
(`OTO_APPS_STANDARD_SECURITE_EXIGE`) : le compte à blanc (`apps_standard_compte`), le
partage Utiliser en attente d'une app hors standard (`partage_en_attente.honorer`) et le
verrou d'app (`capabilities/apps_verrou`). Logique pure, sans base."""
from __future__ import annotations

import time

import psycopg
import pytest

from oto_mcp import apps_standard_compte as K
from oto_mcp.capabilities import apps as A
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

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
    monkeypatch.setattr(db.apps, "expired_app_grants", lambda rid: [])
    monkeypatch.setattr(A, "exposition", lambda row: [])

    def _connect():
        raise _Consomme
    monkeypatch.setattr(P, "_connect", _connect)
    monkeypatch.setattr(P, "prevenir_l_emetteur", lambda inv, **k: True)
    inv = {"id": 1, "resource_kind": "app", "resource_id": "5",
           "resource_role": "contributor", "invited_by": "u1",
           "resource_sans_pret": True}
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

class _Base:
    """Les verrous consultatifs d'une base : clé → connexion qui la tient."""
    def __init__(self):
        self.tenus: dict[int, object] = {}
        self.connexions = 0


class _Conn:
    def __init__(self, base):
        self.base, self.closed, self.broken = base, False, False
        base.connexions += 1

    def execute(self, sql, params=()):
        if self.broken:
            raise psycopg.OperationalError("connexion tombée")
        un = {"un": 1}
        if "pg_try_advisory_lock" in sql:
            tenu = self.base.tenus.setdefault(params[1], self) is self
            un = {"tenu": tenu}
        elif "pg_advisory_unlock" in sql:
            if self.base.tenus.get(params[1]) is self:
                del self.base.tenus[params[1]]

        class _R:
            def fetchone(self):
                return un
        return _R()

    def tomber(self):
        self.broken = True
        for k in [k for k, c in self.base.tenus.items() if c is self]:
            del self.base.tenus[k]

    def close(self):
        self.closed = True
        for k in [k for k, c in self.base.tenus.items() if c is self]:
            del self.base.tenus[k]


@pytest.fixture
def verrou(monkeypatch):
    from oto_mcp.capabilities import apps_verrou as V
    base = _Base()
    monkeypatch.setattr(V, "_PORTE", V._PorteVerrous())
    monkeypatch.setattr(V, "_connexion", lambda: _Conn(base))
    monkeypatch.setattr(V, "ATTENTE_S", 0.35)
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    return V, base


def test_une_seule_connexion_tient_les_verrous_de_plusieurs_apps(verrou, monkeypatch):
    V, base = verrou
    monkeypatch.delenv(A.ENV_STANDARD_EXIGE)
    with V.tenir(5):
        pass
    assert base.connexions == 0                    # éteint : aucune connexion
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    with V.tenir(5):
        with V.tenir("5"), V.tenir(6):             # réentrant ; une autre app
            assert set(base.tenus) == {5, 6}
        assert set(base.tenus) == {5}
    assert base.tenus == {} and base.connexions == 1 and V._LOCAUX == {}


def test_tenu_par_un_autre_processus_un_conflit_a_l_echeance(verrou):
    V, base = verrou
    base.tenus[5] = object()
    ecrit = []
    with pytest.raises(AuthzDenied) as e:
        with V.tenir(5):
            ecrit.append(1)
    assert (e.value.status, e.value.code) == (409, "conflict") and ecrit == []
    del base.tenus[5]
    with V.tenir(5):
        pass


def test_connexion_impossible_un_conflit(verrou, monkeypatch):
    V, _ = verrou

    def _ko():
        raise psycopg.OperationalError("connection timeout")
    monkeypatch.setattr(V, "_connexion", _ko)
    with pytest.raises(AuthzDenied) as e:
        with V.tenir(5):
            pass
    assert e.value.code == "conflict" and V._LOCAUX == {}


def test_connexion_coupee_puis_rouverte_les_verrous_sont_perdus_pas_repris(verrou):
    V, base = verrou
    with V.tenir(5):
        with V.tenir(6):
            V._PORTE.conn.tomber()
            base.tenus[6] = object()               # un autre processus prend la 6
            with pytest.raises(AuthzDenied) as e:  # le jugement voit la perte
                V.confirmer()
            assert e.value.code == "conflict"
        # Rouverte, la connexion ne tient rien : la 5 libre en base n'est pas reprise,
        # et le geste qui la tenait est refusé lui aussi.
        assert 5 not in base.tenus and V._PORTE.perdus == {5}
        with pytest.raises(AuthzDenied) as e:
            V.confirmer()
        assert e.value.code == "conflict"
    assert V._PORTE.tenus == set() and V._PORTE.perdus == set()
    assert base.connexions == 2
    with V.tenir(5):                               # un geste neuf reprend un verrou neuf
        V.confirmer()
        assert base.tenus[5] is V._PORTE.conn
    assert 5 not in base.tenus


def _garde_tenue_ailleurs(V):
    """Un autre fil tient le mutex de la connexion porte-verrous jusqu'à `fin`."""
    import threading
    tenue, fin = threading.Event(), threading.Event()

    def tenir():
        with V._PORTE.garde:
            tenue.set()
            fin.wait(5)
    t = threading.Thread(target=tenir)
    t.start()
    assert tenue.wait(5)
    return t, fin


def test_l_attente_de_la_connexion_porte_verrous_est_bornee(verrou):
    V, base = verrou
    t, fin = _garde_tenue_ailleurs(V)
    try:
        debut = time.monotonic()
        with pytest.raises(AuthzDenied) as e:
            with V.tenir(5):
                pass
        assert (e.value.status, e.value.code) == (409, "conflict")
        assert time.monotonic() - debut < V.ATTENTE_S + 1
        assert base.tenus == {} and V._LOCAUX == {}
    finally:
        fin.set()
        t.join(5)
    with V.tenir(5):
        t, fin = _garde_tenue_ailleurs(V)
        try:
            with pytest.raises(AuthzDenied) as e:  # la sonde aussi est bornée
                V.confirmer()
            assert e.value.code == "conflict"
        finally:
            fin.set()
            t.join(5)


def test_relache_sans_acces_a_temps_la_connexion_est_fermee_ensuite(verrou):
    V, base = verrou
    with V.tenir(6):
        with V.tenir(5):
            t, fin = _garde_tenue_ailleurs(V)
        # La 5 n'a pas pu être relâchée : la connexion est à fermer.
        assert V._PORTE.a_fermer and 5 in base.tenus
        fin.set()
        t.join(5)
        with pytest.raises(AuthzDenied):           # fermée : la 6 est perdue avec elle
            V.confirmer()
    assert base.tenus == {} and not V._PORTE.a_fermer and base.connexions == 2


def test_reglages_de_la_connexion_porte_verrous(monkeypatch):
    from oto_mcp.capabilities import apps_verrou as V
    vu = {}
    monkeypatch.setenv("DATABASE_URL", "postgresql://u@h/b")
    monkeypatch.setattr(V.psycopg, "connect", lambda dsn, **k: vu.update(k) or object())
    V._connexion()
    assert "-c idle_session_timeout=0" in vu["options"]
    assert f"-c statement_timeout={V._STATEMENT_TIMEOUT_MS}" in vu["options"]
    assert vu["tcp_user_timeout"] == V._TCP_USER_TIMEOUT_MS
    assert vu["connect_timeout"] >= 1 and vu["autocommit"] is True


def test_dans_le_processus_la_seconde_requete_attend_le_verrou_local(verrou):
    import threading
    V, base = verrou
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
    fin.set()
    t.join(5)
    with V.tenir(5):
        pass


def test_ce_qui_suit_l_ecriture_part_une_fois_le_verrou_rendu(verrou):
    V, base = verrou
    vu = []
    V.apres(lambda: vu.append("hors verrou"))      # sans verrou : tout de suite
    with V.tenir(5):
        with V.tenir(6):
            V.apres(lambda: vu.append(dict(base.tenus)))
        assert len(vu) == 1
    assert vu == ["hors verrou", {}]
    with pytest.raises(RuntimeError):              # écriture faite puis échec : on prévient
        with V.tenir(5):
            V.apres(lambda: vu.append("quand même"))
            raise RuntimeError
    assert vu[-1] == "quand même" and base.tenus == {}


def test_l_invite_d_un_partage_retenu_recoit_un_code_a_lui(monkeypatch):
    from oto_mcp import org_store, partage_en_attente as P
    from oto_mcp.capabilities.orgs import invites
    inv = {"id": 1, "resource_kind": "app", "resource_id": "5",
           "resource_role": "contributor", "invited_by": "u1"}
    monkeypatch.setattr(org_store, "get_invitation_by_token", lambda t: inv)
    monkeypatch.setattr(P, "prevenir_l_emetteur", lambda inv, **k: True)
    monkeypatch.setattr(P, "_reprise", lambda inv, sub: None)
    ctx = ResolvedCtx(sub="u9", org_id=None)
    monkeypatch.setattr(P, "_hors_standard", lambda inv, sub, reprise: sub == "u9")
    with pytest.raises(AuthzDenied) as e:
        invites._garde_partage_d_app_retenu(ctx, "jeton")
    assert (e.value.status, e.value.code) == (409, "app_pending_security_fix")
    assert "5" not in e.value.message
    monkeypatch.setattr(P, "_hors_standard", lambda inv, sub, reprise: False)
    invites._garde_partage_d_app_retenu(ctx, "jeton")


def test_restreindre_compare_aussi_le_type_des_valeurs():
    ancien = {"12": {"n": 1}}
    assert A._restreint(ancien, {"12": {"n": 1, "m": "x"}})
    for autre in (True, 1.0, "1"):
        assert not A._restreint(ancien, {"12": {"n": autre}}), autre


def test_l_emetteur_d_un_partage_retenu_est_prevenu_une_fois_par_jour(monkeypatch):
    from oto_mcp import config, db, email, partage_en_attente as P
    from oto_mcp.capabilities import resources
    from oto_mcp import ownership
    monkeypatch.setattr(P, "_prevenus", {})
    gouverne = {"oui": True}
    monkeypatch.setattr(ownership, "can_govern", lambda sub, kind, rid: gouverne["oui"])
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
    gouverne["oui"] = False                        # l'émetteur ne gouverne plus l'app
    assert not P.prevenir_l_emetteur({**inv, "id": 9}) and len(envois) == 3


def test_le_courriel_a_l_emetteur_ne_dit_rien_des_regles_violees(monkeypatch):
    from oto_mcp import email as E
    from oto_mcp import email_templates as T
    envois = []
    monkeypatch.setattr(E, "_send", lambda to, subject, html, **k:
                        envois.append(subject + html) or True)
    for locale in ("fr", "en"):
        for reprise in (False, True):
            assert T.send_app_share_on_hold_email("x@example.test", name="T",
                                                  invitee="n@example.test", reopens=reprise,
                                                  app_url="https://u", locale=locale)
    assert ["échéance" in x or "expired" in x for x in envois] == [False, True] * 2
    assert all("n@example.test" in x and "writes_without_roles" not in x for x in envois)
