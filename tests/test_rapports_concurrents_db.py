"""Deux runs du même abonnement qui concluent l'un après l'autre, EN BASE.

Chacun rapporte ce qu'il a vu du forfait, dans n'importe quel ordre : ce qu'un run rapporte
ne doit pas défaire un état plus fort écrit APRÈS sa prise. La garde vit dans le `WHERE` de
`user_subscriptions.marquer_statut` et compare deux instants de la base : une doublure n'en
dirait rien. Chaque cas passe par la prise réelle (`claim_next_job`, qui date) et par le
rapport réel (`noter_rapport_du_travail`).
"""
from __future__ import annotations

import time

import pytest

from test_pool_abonnements_db import (_F, _abonne, _claim, _etat, _org, _travail,
                                      live)  # noqa: F401 — `live` est une fixture

_LIBRE = {"etat": "allowed", "fenetres": {"five_hour": {"utilization": 0.1,
                                                       "resetsAt": time.time() + 3600}}}
_DECONNECTE = {"deconnecte": True}


def _refus(dans_s, fenetre="five_hour"):
    return {"etat": "rejected", "fenetre": fenetre, "echeance": time.time() + dans_s}


def _seuil(dans_s, part=0.9, fenetre="seven_day"):
    return {"etat": "allowed", "fenetres": {fenetre: {"utilization": part,
                                                      "resetsAt": time.time() + dans_s}}}


@pytest.fixture(autouse=True)
def deux(monkeypatch):
    monkeypatch.setenv("OTO_ABONNEMENT_RUNS_PAR_COMPTE", "2")


@pytest.fixture
def paire(live, request):
    """Une personne, deux de ses travaux pris ensemble : `(sub, oid, a, b)`."""
    sub = "rc-" + request.node.name.replace("[", "-").replace("]", "")[-50:]
    oid = _org(f"o-{sub}", sub, mode=None)
    _abonne(sub)
    for _ in range(2):
        _travail(oid, sub)
    return sub, oid, _claim(oid)["id"], _claim(oid)["id"]


def _dire(job, ok, rapport):
    from oto_mcp.capabilities import _abonnement
    _abonnement.noter_rapport_du_travail(job, ok, {"abonnement": rapport} if rapport else None)


def _ligne(sub):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return dict(conn.execute(
            "SELECT statut, limit_epuise, limit_fenetre, last_ok_at::text AS ok, "
            "updated_at::text AS vu, "
            "EXTRACT(EPOCH FROM limit_reset_at - NOW())::int AS reste "
            "FROM user_model_subscriptions WHERE sub = %s", (sub,)).fetchone())


def _vieillir(sub, secondes=3600):
    """La ligne telle qu'écrite il y a `secondes`."""
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("UPDATE user_model_subscriptions SET updated_at = NOW() - "
                     "make_interval(secs => %s) WHERE sub = %s", (secondes, sub))


# ── un succès n'efface pas ce qu'un autre run vient de voir ─────────────────────
@pytest.mark.parametrize("vu,statut", [(_refus(3600), "paused_limit"),
                                       (_seuil(3600), "paused_limit"),
                                       (_DECONNECTE, "needs_login")])
@pytest.mark.parametrize("succes", [_LIBRE, None])
def test_un_succes_pris_AVANT_n_efface_rien(paire, vu, statut, succes):
    sub, _, a, b = paire
    _dire(a, False, vu)
    avant = _ligne(sub)
    assert avant["statut"] == statut
    _dire(b, True, succes)
    assert _ligne(sub) | {"reste": 0} == avant | {"reste": 0}, "rien ne s'écrit, ni `last_ok_at`"


def test_un_travail_pris_APRES_leve_la_pause(live):
    """Une pause posée, puis échue pour la file : le run suivant la lève, comme avant."""
    from oto_mcp.db import user_subscriptions as US
    sub = "rc-apres"
    oid = _org("o-rc-apres", sub, mode=None)
    _abonne(sub)
    a = _travail(oid, sub)
    assert _claim(oid)["id"] == a
    _dire(a, False, _refus(3600))
    _vieillir(sub)
    # Prise directe d'un travail postérieur à la pause : la date de la prise décide.
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        maintenant = conn.execute("SELECT to_jsonb(NOW()) #>> '{}' AS t").fetchone()["t"]
    assert US.marquer_statut(sub, _F, US.CONNECTE, ok=True, observe=True,
                             prise_le=maintenant)["statut"] == "connected"


def test_une_pause_ECHUE_n_arrete_pas_un_succes(paire):
    sub, _, a, b = paire
    _dire(a, False, _refus(-60))
    assert _ligne(sub)["statut"] == "paused_limit"
    _dire(b, True, _LIBRE)
    assert _ligne(sub)["statut"] == "connected"


def test_un_travail_SANS_date_de_prise_ecrit_comme_avant(paire):
    from oto_mcp.db._conn import _connect
    sub, _, a, b = paire
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET payload = payload #- '{_plateforme,prise_le}' "
                     "WHERE id = %s", (b,))
    _dire(a, False, _refus(3600))
    _dire(b, True, _LIBRE)
    assert _ligne(sub)["statut"] == "connected"


def test_la_personne_se_reconnecte_toujours(paire):
    from oto_mcp.db import user_subscriptions as US
    sub, _, a, b = paire
    _dire(a, False, _DECONNECTE)
    US.marquer_statut(sub, _F, US.CONNECTE, ok=True)
    assert _ligne(sub)["statut"] == "connected"


# ── deux pauses, dans les deux ordres : la plus forte reste ─────────────────────
@pytest.mark.parametrize("forte,faible", [
    (_refus(3600), _seuil(500_000)),                     # un refus avant notre seuil
    (_refus(400_000, "seven_day"), _refus(3600)),        # puis l'échéance lointaine
    (_seuil(400_000), _seuil(3600, fenetre="five_hour")),
])
@pytest.mark.parametrize("forte_dabord", [True, False])
def test_la_pause_la_plus_forte_reste(paire, forte, faible, forte_dabord):
    sub, _, a, b = paire
    for job, vu in zip((a, b), (forte, faible) if forte_dabord else (faible, forte)):
        _dire(job, False, vu)
    ligne = _ligne(sub)
    attendue = forte.get("echeance") or next(iter(forte["fenetres"].values()))["resetsAt"]
    assert ligne["limit_epuise"] is (forte["etat"] == "rejected")
    assert abs(ligne["reste"] - (attendue - time.time())) < 5


@pytest.mark.parametrize("deconnecte_dabord", [True, False])
def test_needs_login_l_emporte_sur_une_pause(paire, deconnecte_dabord):
    sub, _, a, b = paire
    vus = [_DECONNECTE, _refus(3600)]
    for job, vu in zip((a, b), vus if deconnecte_dabord else vus[::-1]):
        _dire(job, False, vu)
    assert _ligne(sub)["statut"] == "needs_login"


def test_une_deconnexion_voulue_tient_toujours(paire):
    from oto_mcp.db import user_subscriptions as US
    sub, _, a, _b = paire
    US.marquer_statut(sub, _F, US.DECONNECTE)
    for vu in (_LIBRE, _refus(3600), _DECONNECTE):
        _dire(a, True, vu)
        assert _ligne(sub)["statut"] == "disconnected"


# ── la sonde (`op=forfait`) et la date de la prise ──────────────────────────────
def _sonder(job, rapport, worker="w-sonde"):
    from types import SimpleNamespace
    from oto_mcp.capabilities import runner_jobs as RJ
    return RJ._trancher_le_forfait(
        SimpleNamespace(platform_worker=True, sub=worker),
        SimpleNamespace(job_id=job, result={"abonnement": rapport}))


def _prise_sondee(oid):
    from oto_mcp import db
    return db.claim_next_job(oid, "w-sonde", lease_seconds=60, depot=_F,
                             famille_seule=True, sonde=True)


def _en_pause_ancienne(sub):
    from oto_mcp.db import user_subscriptions as US
    from oto_mcp.db._conn import _connect
    oid = _org(f"o-{sub}", sub, mode=None)
    _abonne(sub)
    with _connect() as conn:
        futur = conn.execute("SELECT NOW() + interval '5 days' AS t").fetchone()["t"]
    US.marquer_statut(sub, _F, US.PLAFOND, limit_reset_at=futur, utilisation=0.9)
    _vieillir(sub)
    return oid


def test_la_sonde_leve_une_pause_ANCIENNE_et_le_run_part(live):
    sub = "rc-sonde"
    oid = _en_pause_ancienne(sub)
    travail = _travail(oid, sub)
    assert _prise_sondee(oid)["id"] == travail
    assert _sonder(travail, _LIBRE) == {"ok": True, "servable": True}
    assert _ligne(sub)["statut"] == "connected"
    _dire(travail, True, _LIBRE)
    assert _ligne(sub)["statut"] == "connected"


def test_deux_sondes_le_refus_de_l_une_tient_et_l_autre_rend_son_travail(live):
    sub = "rc-sondes"
    oid = _en_pause_ancienne(sub)
    a, b = _travail(oid, sub), _travail(oid, sub)
    assert [_prise_sondee(oid)["id"] for _ in range(2)] == [a, b]
    assert _sonder(a, _refus(3600))["servable"] is False
    assert _sonder(b, _LIBRE)["servable"] is False, "sondé avant le refus : il attend"
    assert _ligne(sub)["limit_epuise"] is True
    assert _etat(b) == {"status": "pending", "attempts": 0}


def test_un_reglage_du_plafond_PENDANT_la_sonde_ne_fait_que_retarder(live):
    """`poser_limite` rajeunit `updated_at` sans changer l'état : la levée est ignorée à
    tort une fois, le travail est rendu, et la prise suivante lève."""
    from oto_mcp.db import user_subscriptions as US
    from oto_mcp.db._conn import _connect
    sub = "rc-reglage"
    oid = _en_pause_ancienne(sub)
    travail = _travail(oid, sub)
    _prise_sondee(oid)
    US.poser_limite(sub, _F, 50)
    assert _sonder(travail, _LIBRE)["servable"] is False
    _vieillir(sub)
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW() WHERE id = %s", (travail,))
    assert _prise_sondee(oid)["id"] == travail
    assert _sonder(travail, _LIBRE)["servable"] is True


def test_chaque_prise_se_date_a_neuf_et_une_relance_n_herite_rien(live):
    from oto_mcp import db
    sub = "rc-date"
    oid = _org("o-rc-date", sub, mode=None)
    _abonne(sub)
    travail = _travail(oid, sub)
    assert db.porteur_et_famille(travail)["prise_le"] is None
    pris = _claim(oid)
    premiere = db.porteur_et_famille(travail)["prise_le"]
    assert premiere and premiere == pris["payload"]["_plateforme"]["prise_le"]
    db.rendre_a_la_file(travail, "w-pool", "test", delai_s=0)
    assert _claim(oid)["id"] == travail
    assert db.porteur_et_famille(travail)["prise_le"] > premiere
    relance = db.enqueue_job(oid, "start", sub=sub, payload=dict(pris["payload"]))
    assert db.porteur_et_famille(relance["id"])["prise_le"] is None
