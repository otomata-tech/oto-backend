"""Le cycle d'un effacement, de la demande au reçu (docs/effacement-d-org.md).

Sur une vraie base : la demande part chez le titulaire (le mail est capturé, le lien
en est tiré), seul le titulaire confirme, la confirmation suspend l'org, l'annulation
la rouvre ; puis le travail de fond, au terme du délai, purge, écrit le reçu et retire
de la demande ce qui était personnel. Les gestes HORS base (stockage, Unipile, Logto,
archives du journal) sont remplacés : chacun a son banc. Le code joint la base sous le
rôle applicatif (`dsn_role_applicatif`), comme le service et le travail de fond.
"""
from __future__ import annotations

import json

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from _seau_versionne import FauxS3Versionne  # noqa: E402
from oto_mcp import alertes_equipe, config, email_templates, org_store  # noqa: E402
from oto_mcp.capabilities import org_erasure as cap  # noqa: E402
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx  # noqa: E402
from oto_mcp.effacement import demandes, externes, travail  # noqa: E402

TITULAIRE, MEMBRE, AUTRE = "cycle-titulaire", "cycle-membre", "cycle-autre"


@pytest.fixture(scope="module")
def base(dsn_role_applicatif, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        for s in (TITULAIRE, MEMBRE, AUTRE):
            c.execute("INSERT INTO users (sub, email) VALUES (%s, %s)", (s, f"{s}@exemple.test"))
        o = c.execute("INSERT INTO orgs (name, created_by) VALUES ('cycle', %s) RETURNING id",
                      (TITULAIRE,)).fetchone()["id"]
        autre = c.execute("INSERT INTO orgs (name) VALUES ('ailleurs') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO org_members (org_id, sub, org_role) VALUES (%s, %s, 'org_admin'),"
                  " (%s, %s, 'org_member'), (%s, %s, 'org_admin')",
                  (o, TITULAIRE, o, MEMBRE, autre, AUTRE))
        c.execute("INSERT INTO projects (owner_type, owner_id, name) VALUES ('org', %s, 'p')",
                  (str(o),))
    yield {"dsn": pg_module_dsn, "org": o}


# Partagé par les tests du module : ils se suivent comme les temps d'un même cycle.
_ENVOYES: list[dict] = []


@pytest.fixture
def mails(monkeypatch):
    # Une instance qui purge : sans l'interrupteur, demander et confirmer sont refusés.
    monkeypatch.setenv(travail.ENV_ACTIF, "1")
    envoyes = _ENVOYES
    monkeypatch.setattr(cap, "send_org_erasure_confirm_email",
                        lambda to, **kw: envoyes.append({"to": to, **kw}) or True)
    monkeypatch.setattr(travail, "_prevenir", lambda d, m: envoyes.append({"fin": d["id"]}))
    monkeypatch.setattr(config, "invite_base_url", lambda: "https://app.exemple.test")
    return envoyes


def _ctx(sub, org_id=None):
    return ResolvedCtx(sub=sub, org_id=org_id, role="member")


def _demander(org_id, sub=TITULAIRE, **kw):
    return cap._org_erasure(_ctx(sub, org_id), cap.OrgErasureInput(op="request", org_id=org_id, **kw))


def _jeton(mails) -> str:
    return mails[-1]["confirm_url"].rsplit("/", 1)[1]


def _confirmer(sub, jeton, op="confirm"):
    return cap._org_erasure_confirm(_ctx(sub), cap.ErasureConfirmInput(op=op, token=jeton))


# Ce qu'une demande ne garde pas une fois close, et sa valeur alors.
_D_UNE_PERSONNE = {"org_name": None, "reason": None, "requested_by": "", "confirm_sub": None,
                   "confirm_email": None, "cancelled_by": None, "snapshot": None,
                   "token_hash": None}


def _lignes(base, etat: str) -> list[dict]:
    with psycopg.connect(base["dsn"], row_factory=dict_row) as c:
        return c.execute("SELECT * FROM org_erasures WHERE org_id = %s AND state = %s "
                         "ORDER BY id", (base["org"], etat)).fetchall()


def _sans_personne(ligne: dict) -> None:
    assert {k: ligne[k] for k in _D_UNE_PERSONNE} == _D_UNE_PERSONNE
    # Par un second chemin : aucun compte ni adresse du banc, dans aucune colonne.
    texte = repr(ligne)
    for marque in (TITULAIRE, MEMBRE, AUTRE, "exemple.test", "motif du banc"):
        assert marque not in texte, marque


def test_une_instance_qui_ne_purge_pas_refuse_la_demande(base, mails, monkeypatch):
    monkeypatch.delenv(travail.ENV_ACTIF)
    with pytest.raises(AuthzDenied) as e:
        _demander(base["org"])
    assert e.value.code == "erasure_disabled"


def test_le_lien_part_chez_le_titulaire_et_lui_seul_confirme(base, mails):
    out = _demander(base["org"])
    assert out["erasure"]["state"] == "requested" and out["emailed"] is True
    assert mails[-1]["to"] == f"{TITULAIRE}@exemple.test"
    assert out["erasure"]["confirm_to"] == "c***@exemple.test"
    jeton = _jeton(mails)
    assert _confirmer(AUTRE, jeton, "preview")["is_recipient"] is False
    with pytest.raises(AuthzDenied) as e:
        _confirmer(AUTRE, jeton)
    assert e.value.status == 403
    with pytest.raises(AuthzDenied) as e:
        _demander(base["org"])
    assert e.value.code == "erasure_pending"
    # Ni en « voir en tant que » (un super admin sous l'identité du titulaire)…
    from oto_mcp import session_org
    vue = session_org.set_view_user(TITULAIRE)
    try:
        with pytest.raises(AuthzDenied) as e:
            _confirmer(TITULAIRE, jeton)
        assert e.value.code == "not_recipient"
    finally:
        session_org.reset_view_user(vue)
    # … ni par un titulaire qui n'est plus admin de l'org.
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_members SET org_role = 'org_member' WHERE org_id = %s AND sub = %s",
                  (base["org"], TITULAIRE))
    try:
        with pytest.raises(AuthzDenied) as e:
            _confirmer(TITULAIRE, jeton)
        assert e.value.code == "not_recipient"
    finally:
        with psycopg.connect(base["dsn"], autocommit=True) as c:
            c.execute("UPDATE org_members SET org_role = 'org_admin' "
                      "WHERE org_id = %s AND sub = %s", (base["org"], TITULAIRE))
    fait = _confirmer(TITULAIRE, jeton)
    assert fait["erasure"]["state"] == "scheduled"
    assert org_store.get_org_suspension(base["org"]) is not None
    # Usage unique : le même lien ne sert plus.
    with pytest.raises(AuthzDenied) as e:
        _confirmer(TITULAIRE, jeton)
    assert e.value.code == "invalid_link"


def test_annuler_rouvre_l_org(base, mails):
    out = cap._org_erasure(_ctx(TITULAIRE, base["org"]),
                           cap.OrgErasureInput(op="cancel", org_id=base["org"]))
    assert out["erasure"]["state"] == "cancelled"
    assert org_store.get_org_suspension(base["org"]) is None
    ligne, = _lignes(base, "cancelled")
    _sans_personne(ligne)
    assert ligne["cancelled_at"] is not None and ligne["plan"]


def test_une_demande_echue_ne_garde_rien_d_une_personne(base, mails):
    _demander(base["org"], sub=AUTRE, reason="motif du banc")
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET token_expires_at = NOW() - interval '1 second' "
                  "WHERE org_id = %s AND state = 'requested'", (base["org"],))
    assert demandes.expirer() == 1
    ligne, = _lignes(base, "expired")
    _sans_personne(ligne)


def test_une_demande_en_echec_garde_de_quoi_se_reprendre(base, mails):
    """Elle n'est pas close : elle garde tout, jusqu'à ce qu'elle aboutisse ou qu'une autre
    demande efface l'org (vérifié à la fin du cycle)."""
    d = _demander(base["org"], sub=AUTRE, reason="motif du banc")["erasure"]
    fige = {"org_id": base["org"], "groupes": [], "partants": [MEMBRE], "restants": []}
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET state = 'running', snapshot = %s, attempts = %s "
                  "WHERE id = %s", (json.dumps(fige), demandes.ESSAIS_MAX - 1, d["id"]))
        # Une demande close avant la règle : elle dit encore qui l'a annulée.
        c.execute("UPDATE org_erasures SET cancelled_by = %s WHERE org_id = %s AND "
                  "state = 'cancelled'", (MEMBRE, base["org"]))
    assert demandes.echec(d["id"], f"compte {MEMBRE}") == "failed"
    ligne, = _lignes(base, "failed")
    assert (ligne["org_name"], ligne["reason"], ligne["requested_by"], ligne["confirm_sub"],
            ligne["snapshot"]) == ("cycle", "motif du banc", AUTRE, TITULAIRE, fige)


def test_un_super_admin_non_membre_doit_donner_un_motif(base, mails):
    with pytest.raises(AuthzDenied) as e:
        _demander(base["org"], sub=AUTRE)
    assert e.value.code == "missing_reason"
    out = _demander(base["org"], sub=AUTRE, reason="motif du banc")
    assert out["erasure"]["via"] == "operator"
    assert mails[-1]["par_operateur"] is True


def test_l_org_reste_suspendue_tant_que_l_effacement_est_confirme(base, mails):
    from oto_mcp.capabilities import org_suspension as susp
    _confirmer(TITULAIRE, _jeton(mails))
    with pytest.raises(AuthzDenied) as e:
        susp._org_suspension(_ctx("operateur"), susp.OrgSuspensionInput(op="resume",
                                                                        org_id=base["org"]))
    assert e.value.code == "erasure_scheduled"
    assert org_store.get_org_suspension(base["org"]) is not None
    # Le message servi aux membres dit « restaurer », pas « prendre un plan ».
    from oto_mcp import org_suspension as garde
    assert "restaurer" in garde.message(base["org"])


def test_sans_l_interrupteur_le_travail_n_ecrit_rien(base, mails, monkeypatch):
    monkeypatch.delenv(travail.ENV_ACTIF, raising=False)
    d = demandes.vivante(base["org"])
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET scheduled_for = NOW() - interval '1 second' "
                  "WHERE id = %s", (d["id"],))
    assert travail.passer() == {"actif": False, "a_faire": [d["id"]]}
    assert demandes.lire(d["id"])["state"] == "scheduled"
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET scheduled_for = NOW() + interval '7 days' "
                  "WHERE id = %s", (d["id"],))


def test_le_travail_purge_au_terme_du_delai_puis_retire_le_personnel(base, mails, monkeypatch):
    monkeypatch.setenv(travail.ENV_ACTIF, "1")
    d = demandes.vivante(base["org"])
    # Avant le terme : rien ne bouge.
    monkeypatch.setattr(externes, "supprimer_objets", lambda cles: len(cles))
    monkeypatch.setattr(externes, "liberer_sieges_unipile", lambda o: {"rendus": 0})
    monkeypatch.setattr(externes, "supprimer_organisation_logto", lambda i: False)
    supprimes = []
    monkeypatch.setattr(externes, "supprimer_comptes_de_connexion",
                        lambda subs: supprimes.extend(subs) or {"supprimes": len(subs)})
    monkeypatch.setattr(travail.archives, "reecrire", lambda *a, **kw: {"mois_lus": 0})
    from oto_mcp import media_store
    monkeypatch.setattr(media_store, "public_base", lambda: "https://stockage.exemple.test")
    # Une clé de stockage qui n'a pas le droit de supprimer une version.
    seau = FauxS3Versionne("Enabled")
    seau.refus["DeleteObjectVersion"] = 1
    monkeypatch.setattr(media_store, "client_et_seau", lambda: (seau, "seau"))
    assert travail.passer() == {"expirees": 0, "terminees": 0, "en_attente": 0, "echecs": 0}
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET scheduled_for = NOW() - interval '1 second' "
                  "WHERE id = %s", (d["id"],))
    # La sonde refuse : l'effacement s'arrête AVANT tout geste irréversible, et l'équipe
    # l'apprend dès ce premier échec, sans le texte de l'erreur.
    alertes = []
    monkeypatch.setattr(alertes_equipe, "destinataires", lambda: ["a@equipe.test",
                                                                  "b@equipe.test"])
    monkeypatch.setattr(email_templates, "send_effacement_echec_email",
                        lambda to, **kw: alertes.append((to, kw)) or True)
    assert travail.passer()["echecs"] == 1
    dit = {"demande": d["id"], "org_id": base["org"], "essai": 1,
           "essais_max": demandes.ESSAIS_MAX, "erreur": "DroitManquant"}
    assert alertes == [("a@equipe.test", dit), ("b@equipe.test", dit)]
    arrete = demandes.lire(d["id"])
    assert "DeleteObjectVersion" in arrete["last_error"]
    assert not {"sonde", "repetition", "objets", "comptes", "base"} & set(arrete["receipt"])
    assert supprimes == []
    with psycopg.connect(base["dsn"], row_factory=dict_row) as c:
        assert c.execute("SELECT count(*) AS n FROM projects WHERE owner_type = 'org' "
                         "AND owner_id = %s", (str(base["org"]),)).fetchone()["n"] == 1
        assert c.execute("SELECT count(*) AS n FROM users WHERE sub = ANY(%s)",
                         ([TITULAIRE, MEMBRE],)).fetchone()["n"] == 2
    # Ce que CET effacement détachera n'est pas de l'ancien stock : la file est datée d'avant.
    with psycopg.connect(base["dsn"]) as c:
        assert c.execute("SELECT count(*) FROM objets_a_retirer_debut").fetchone()[0] == 1
    # Le droit accordé, le passage suivant reprend.
    # Les comptes de connexion partent, puis la base ATTEND l'échéance des jetons émis.
    assert travail.passer()["en_attente"] == 1
    assert sorted(supprimes) == sorted([TITULAIRE, MEMBRE])
    from datetime import datetime, timedelta, timezone
    il_y_a_2h = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET receipt = jsonb_set(receipt, '{comptes,le}', "
                  "to_jsonb(%s::text)) WHERE id = %s", (il_y_a_2h, d["id"]))
    assert travail.passer()["terminees"] == 1
    assert len(alertes) == 2                            # rien de plus sans échec
    fin = demandes.lire(d["id"])
    assert fin["state"] == "done"
    # La demande terminée, et celles, closes ou en échec, qui l'ont précédée.
    for etat in ("done", "cancelled", "expired", "failed"):
        ligne, = _lignes(base, etat)
        _sans_personne(ligne)
    assert fin["receipt"]["sonde"] == {"versionnement": "Enabled", "seau_versionne": True}
    assert seau.versions == {}
    assert fin["receipt"]["repetition"]["lignes"] > 0
    assert fin["receipt"]["base"]["total"] > 0
    assert {"fin": d["id"]} in mails
    with psycopg.connect(base["dsn"], row_factory=dict_row) as c:
        assert c.execute("SELECT count(*) AS n FROM projects WHERE owner_type = 'org' "
                         "AND owner_id = %s", (str(base["org"]),)).fetchone()["n"] == 0
        assert c.execute("SELECT count(*) AS n FROM users WHERE sub = ANY(%s)",
                         ([TITULAIRE, MEMBRE],)).fetchone()["n"] == 0
        assert c.execute("SELECT count(*) AS n FROM users WHERE sub = %s",
                         (AUTRE,)).fetchone()["n"] == 1
    # Le commerce voit l'effacement fini, l'acquitte, et ne le revoit plus.
    assert [e["id"] for e in demandes.pour_le_commerce()] == [d["id"]]
    assert cap._acquitter(_ctx("commerce"), cap.CommerceAckInput(erasure_id=d["id"]))
    assert demandes.pour_le_commerce() == []
    with pytest.raises(AuthzDenied) as e:
        _demander(base["org"], sub=AUTRE, reason="encore")
    assert e.value.code == "already_erased"


@pytest.mark.parametrize("essai, dit", [(1, "Il se rejoue"), (demandes.ESSAIS_MAX, "failed")])
def test_le_courriel_d_echec_dit_la_suite(monkeypatch, essai, dit):
    partis = []
    monkeypatch.setattr(email_templates._email, "_send",
                        lambda to, subject, html, **kw: partis.append((subject, html)) or True)
    assert email_templates.send_effacement_echec_email(
        "a@equipe.test", demande=7, org_id=12, essai=essai,
        essais_max=demandes.ESSAIS_MAX, erreur="<b>x</b>")
    (sujet, html), = partis
    assert f"demande 7, essai {essai}/{demandes.ESSAIS_MAX}" in sujet
    assert "#12" in html and dit in html and "<b>x</b>" not in html


@pytest.mark.parametrize("equipe, envoi", [
    (lambda: [], lambda a: pytest.fail("aucun envoi attendu")),
    (lambda: ["a@equipe.test"], lambda a: False),
    (lambda: 1 / 0, lambda a: True)])
def test_une_alerte_qui_ne_part_pas_se_dit_et_ne_leve_pas(monkeypatch, caplog, equipe, envoi):
    monkeypatch.setattr(alertes_equipe, "destinataires", equipe)
    with caplog.at_level("ERROR", logger="oto_mcp.alertes_equipe"):
        alertes_equipe.prevenir("alerte du banc", envoi)
    assert "alerte du banc" in caplog.text


def test_aucun_jeton_ni_agent_n_atteint_l_effacement():
    """Un geste de personne : aucune face MCP, et la face REST refuse tout jeton `oto_`
    (délégation d'un agent hébergé comprise) — session interactive seule."""
    from oto_mcp.capabilities import registry
    for cle in ("org.erasure", "org.erasure_confirm"):
        c = next(c for c in registry.CAPABILITIES if c.key == cle)
        assert c.mcp is None, cle
        assert all(not b.allow_api_token and not b.allow_issuer_token
                   for b in c.rest_bindings()), cle
