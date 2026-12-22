"""Le rôle applicatif (docs/role-applicatif.md) : deux régimes déclarés par
`OTO_MCP_APP_ROLE`. Absente, rien ne change — le démarrage joue le schéma. Posée, le
démarrage ne joue plus aucun DDL, et l'étape des migrations (`oto-mcp base preparer`,
`oto-mcp migrer`) se joue sous l'URL du propriétaire."""
from __future__ import annotations

import os

import pytest

from oto_mcp import preparer_base, role_applicatif, server

ROLE, URL = role_applicatif.REGIME, role_applicatif.URL_DES_MIGRATIONS
EXIGE = role_applicatif.EXIGE


@pytest.fixture(autouse=True)
def _environnement(monkeypatch):
    monkeypatch.delenv(ROLE, raising=False)
    monkeypatch.delenv(URL, raising=False)
    monkeypatch.delenv(EXIGE, raising=False)
    monkeypatch.setattr(server, "_PREPARED", False, raising=False)


# --- l'URL des migrations ---------------------------------------------------------------

def test_sans_role_rien_ne_change(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://service.invalid/b")
    assert role_applicatif.role_declare() is None
    assert role_applicatif.prendre_l_url_des_migrations() == "DATABASE_URL"
    assert os.environ["DATABASE_URL"] == "postgresql://service.invalid/b"


def test_role_declare_l_url_du_proprietaire_remplace_celle_du_service(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid/b")
    monkeypatch.setenv(ROLE, "oto_app")
    monkeypatch.setenv(URL, "postgresql://proprietaire.invalid/b")
    assert role_applicatif.prendre_l_url_des_migrations() == URL
    assert os.environ["DATABASE_URL"] == "postgresql://proprietaire.invalid/b"


@pytest.mark.parametrize("valeur", [None, "", "  "])
def test_role_declare_sans_url_du_proprietaire_refuse(monkeypatch, valeur):
    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid/b")
    monkeypatch.setenv(ROLE, "oto_app")
    if valeur is not None:
        monkeypatch.setenv(URL, valeur)
    with pytest.raises(role_applicatif.RegimeIncoherent, match=URL):
        role_applicatif.prendre_l_url_des_migrations()
    assert os.environ["DATABASE_URL"] == "postgresql://role-applicatif.invalid/b"


def test_un_role_vide_est_le_regime_d_avant(monkeypatch):
    monkeypatch.setenv(ROLE, "  ")
    assert role_applicatif.role_declare() is None


# --- le démarrage -----------------------------------------------------------------------

def _compter_init_db(monkeypatch) -> list[int]:
    appels: list[int] = []
    monkeypatch.setattr(server.db, "init_db", lambda: appels.append(1))
    return appels


def test_sans_role_le_demarrage_joue_le_schema(monkeypatch):
    appels = _compter_init_db(monkeypatch)
    server._prepare_database()
    assert appels == [1]


def test_role_declare_le_demarrage_ne_joue_aucun_ddl(monkeypatch, caplog):
    monkeypatch.setenv(ROLE, "oto_app")
    appels = _compter_init_db(monkeypatch)
    controles: list[int] = []
    monkeypatch.setattr(role_applicatif, "controler_le_demarrage", lambda: controles.append(1))
    with caplog.at_level("INFO", logger="oto_mcp"):
        server._prepare_database()
    assert appels == [] and controles == [1]
    assert "boot: schéma non joué" in caplog.text


@pytest.mark.parametrize("role", [None, "oto_app"])
def test_l_url_du_proprietaire_dans_le_service_refuse_le_demarrage(monkeypatch, role):
    if role:
        monkeypatch.setenv(ROLE, role)
    monkeypatch.setenv(URL, "postgresql://proprietaire.invalid/b")
    appels = _compter_init_db(monkeypatch)
    with pytest.raises(role_applicatif.RegimeIncoherent, match="environnement du service"):
        server._prepare_database()
    assert appels == []


# --- l'instance qui se déclare basculée -------------------------------------------------

@pytest.mark.parametrize("valeur,exige", [
    (None, False), ("", False), ("0", False), ("off", False),
    ("1", True), ("true", True), (" ON ", True)])
def test_la_declaration_est_un_interrupteur(monkeypatch, valeur, exige):
    if valeur is not None:
        monkeypatch.setenv(EXIGE, valeur)
    assert role_applicatif.regime_exige() is exige


def test_une_declaration_illisible_leve(monkeypatch):
    from oto_mcp import interrupteurs
    monkeypatch.setenv(EXIGE, "peut-etre")
    with pytest.raises(interrupteurs.InterrupteurIllisible, match=EXIGE):
        role_applicatif.regime_exige()


def test_declaree_sans_role_le_demarrage_refuse_avant_tout_ordre(monkeypatch):
    monkeypatch.setenv(EXIGE, "1")
    appels = _compter_init_db(monkeypatch)
    with pytest.raises(role_applicatif.RegimeIncoherent, match=ROLE):
        server._prepare_database()
    assert appels == []


def test_declaree_sans_role_la_sonde_echoue_sans_se_connecter(monkeypatch):
    from oto_mcp.db import _conn
    monkeypatch.setenv(EXIGE, "1")
    monkeypatch.setattr(_conn, "_connect", lambda: pytest.fail("connexion inattendue"))
    with pytest.raises(role_applicatif.RegimeIncoherent, match=EXIGE):
        role_applicatif.sonde()


def test_sans_declaration_ni_role_le_demarrage_ne_change_pas(monkeypatch, caplog):
    appels = _compter_init_db(monkeypatch)
    with caplog.at_level("WARNING", logger="oto_mcp"):
        server._prepare_database()
    assert appels == [1]
    assert "régime d'avant la bascule" in caplog.text
    assert f"{EXIGE} absente" in caplog.text


@pytest.mark.parametrize("fn", ["controler_le_demarrage", "sonde"])
def test_une_declaration_illisible_leve_meme_avec_le_role(monkeypatch, fn):
    from oto_mcp import interrupteurs
    from oto_mcp.db import _conn
    monkeypatch.setenv(ROLE, "oto_app")
    monkeypatch.setenv(EXIGE, "peut-etre")
    monkeypatch.setattr(_conn, "_connect", lambda: pytest.fail("connexion inattendue"))
    with pytest.raises(interrupteurs.InterrupteurIllisible, match=EXIGE):
        getattr(role_applicatif, fn)()


# --- l'alerte du minuteur ---------------------------------------------------------------

@pytest.fixture
def suivi(monkeypatch):
    import sentry_sdk
    messages: list[str] = []
    monkeypatch.setattr(sentry_sdk, "capture_message",
                        lambda message, **kw: messages.append(message))
    return messages


@pytest.fixture
def alerte(monkeypatch, suivi):
    """Une instance basculée (rôle déclaré), dont la sonde trouve un écart."""
    from oto_mcp import alertes_equipe, email_templates
    monkeypatch.setenv(ROLE, "oto_app")
    envoyes: list[tuple[str, str]] = []
    monkeypatch.setattr(alertes_equipe, "destinataires", lambda: ["a@exemple.test",
                                                                  "b@exemple.test"])
    monkeypatch.setattr(email_templates, "send_role_applicatif_email",
                        lambda to, *, ecart: envoyes.append((to, ecart)) or True)

    def ecart():
        raise role_applicatif.RegimeIncoherent("droits du rôle applicatif : écart")
    monkeypatch.setattr(role_applicatif, "sonde", ecart)
    return envoyes


def test_un_ecart_de_la_sonde_alerte_l_equipe_et_sort_en_zero(alerte):
    from oto_mcp import maintenance
    assert maintenance.run(["role-applicatif"]) == 0
    assert [to for to, _ in alerte] == ["a@exemple.test", "b@exemple.test"]
    assert all("écart" in ecart for _, ecart in alerte)


def test_a_blanc_la_sonde_n_alerte_pas(alerte):
    from oto_mcp import maintenance
    assert maintenance.run(["role-applicatif"], dry_run=True) == 0
    assert alerte == []


def test_strict_un_ecart_sort_en_un(alerte):
    from oto_mcp import maintenance
    assert maintenance.run(["role-applicatif"], strict=True) == 1
    assert len(alerte) == 2


@pytest.mark.parametrize("exige", [None, "0"])
def test_instance_non_basculee_un_avertissement_sans_alerte(alerte, suivi, monkeypatch,
                                                            caplog, exige):
    from oto_mcp import maintenance
    monkeypatch.delenv(ROLE)
    if exige is not None:
        monkeypatch.setenv(EXIGE, exige)
    with caplog.at_level("WARNING", logger="oto_mcp.maintenance"):
        assert maintenance.run(["role-applicatif"]) == 0
    assert alerte == [] and suivi == []
    assert "ne déclare pas le régime" in caplog.text


@pytest.mark.parametrize("exige", ["1", "peut-etre"])
def test_instance_declaree_par_exige_alerte(alerte, monkeypatch, exige):
    from oto_mcp import maintenance
    monkeypatch.delenv(ROLE)
    monkeypatch.setenv(EXIGE, exige)
    assert maintenance.run(["role-applicatif"]) == 0
    assert len(alerte) == 2


def test_une_base_injoignable_n_envoie_pas_le_courriel_d_ecart(alerte, suivi, monkeypatch,
                                                               caplog):
    import psycopg
    from oto_mcp import maintenance

    def injoignable():
        raise psycopg.OperationalError("connection refused")
    monkeypatch.setattr(role_applicatif, "sonde", injoignable)
    with caplog.at_level("ERROR", logger="oto_mcp.maintenance"):
        assert maintenance.run(["role-applicatif"]) == 0
    assert alerte == []
    assert suivi == ["role-applicatif : base injoignable (OperationalError)"]
    assert "base injoignable" in caplog.text


def test_le_gabarit_de_l_alerte_echappe_l_ecart(monkeypatch):
    from oto_mcp import email_templates
    partis = []
    monkeypatch.setattr(email_templates._email, "_send",
                        lambda to, subject, html, **kw: partis.append(html) or True)
    assert email_templates.send_role_applicatif_email("a@exemple.test", ecart="<b>x</b>")
    assert "&lt;b&gt;x&lt;/b&gt;" in partis[0] and "<b>x</b>" not in partis[0]


# --- `oto-mcp base preparer` ------------------------------------------------------------

def test_preparer_refuse_un_regime_a_moitie_pose(monkeypatch, capsys):
    monkeypatch.setenv(ROLE, "oto_app")
    assert preparer_base.main(["preparer"]) == 1
    assert "REFUS" in capsys.readouterr().err


def test_preparer_exige_sa_sous_commande(capsys):
    assert preparer_base.main([]) == 2
    assert preparer_base.main(["autre"]) == 2


def test_preparer_joue_le_schema_du_demarrage_sous_le_proprietaire(pg_module_dsn, monkeypatch):
    """Sur une vraie base neuve : la commande pose le schéma ENTIER du démarrage (la tête
    Alembic comprise), sous l'URL du propriétaire, alors que `DATABASE_URL` désigne une
    base injoignable — celle du service, qui n'est jamais lue."""
    import psycopg

    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid:1/nope")
    monkeypatch.setenv(ROLE, "oto_app")
    monkeypatch.setenv(URL, pg_module_dsn)
    # La table des droits (rejouée dans la même transaction) a son banc, sous un vrai rôle :
    # `tests/test_role_applicatif_droits.py`. Ici, seulement l'appel, et son rôle.
    rejoues: list[str] = []
    monkeypatch.setattr(role_applicatif, "appliquer", lambda conn, role: rejoues.append(role))
    assert preparer_base.main(["preparer"]) == 0
    assert rejoues == ["oto_app"]
    with psycopg.connect(pg_module_dsn) as conn:
        tables = conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = "
                              "current_schema()").fetchone()[0]
        version = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    assert tables > 100 and len(version) == 1


# --- les commandes d'exploitation du propriétaire ---------------------------------------

def test_les_commandes_du_proprietaire_ne_sont_pas_dans_all():
    """`maintenance all` tourne sous le rôle applicatif (le timer) : rien qui exige le
    propriétaire n'y entre."""
    from oto_mcp import maintenance
    assert set(maintenance.SOUS_LE_PROPRIETAIRE) == {"check-boot", "index-concurrents"}
    assert not set(maintenance.SOUS_LE_PROPRIETAIRE) & set(maintenance._ALL)


@pytest.mark.parametrize("argv", [["check-boot"], ["index-concurrents", "0061"]])
def test_maintenance_du_proprietaire_refuse_sans_son_url(monkeypatch, capsys, argv):
    from oto_mcp import maintenance
    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid/b")
    monkeypatch.setenv(ROLE, "oto_app")
    joues: list[str] = []
    monkeypatch.setattr(maintenance, "index_concurrents", lambda a: joues.append("ic") or 0)
    monkeypatch.setattr(maintenance, "run", lambda *a, **k: joues.append("run") or 0)
    assert maintenance.main(argv) == 2 and joues == []
    err = capsys.readouterr().err
    assert f"oto-mcp maintenance {argv[0]}" in err and URL in err
    assert "propriétaire" in err


def test_maintenance_du_proprietaire_passe_avec_son_url(monkeypatch):
    from oto_mcp import maintenance
    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid/b")
    monkeypatch.setenv(ROLE, "oto_app")
    monkeypatch.setenv(URL, "postgresql://proprietaire.invalid/b")
    vu: list[str] = []
    monkeypatch.setattr(maintenance, "index_concurrents",
                        lambda a: vu.append(os.environ["DATABASE_URL"]) or 0)
    assert maintenance.main(["index-concurrents", "0061"]) == 0
    assert vu == ["postgresql://proprietaire.invalid/b"]


@pytest.mark.parametrize("argv,proprietaire", [
    (["naitre"], True),
    (["import", "f.jsonl"], True),
    (["journal", "import", "f.jsonl"], True),
    (["export", "--org", "1", "--sortie", "f.jsonl"], False),
])
def test_perimetre_les_gestes_du_proprietaire(argv, proprietaire):
    from oto_mcp.export_perimetre import commande
    args = commande._analyseur().parse_args(argv)
    assert commande._sous_le_proprietaire(args) is proprietaire


def test_perimetre_import_refuse_sans_l_url_du_proprietaire(monkeypatch, capsys):
    from oto_mcp.export_perimetre import commande
    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid/b")
    monkeypatch.setenv(ROLE, "oto_app")
    assert commande.main(["import", "f.jsonl"]) == 2
    err = capsys.readouterr().err
    assert "oto-mcp perimetre import" in err and URL in err


# --- `migrer` rejoue la table des droits -------------------------------------------------

@pytest.mark.parametrize("argv,rejoue", [
    (["upgrade", "head"], True),
    (["downgrade", "-1"], True),
    (["stamp", "head"], True),
    (["upgrade", "head", "--sql"], False),
    (["current"], False),
    (["history"], False),
])
def test_migrer_rejoue_les_droits_apres_ce_qui_ecrit(monkeypatch, argv, rejoue):
    from alembic.config import CommandLine
    from oto_mcp import migrer
    monkeypatch.setattr(CommandLine, "run_cmd", lambda self, config, options: None)
    rejeux: list[int] = []
    monkeypatch.setattr(role_applicatif, "rejouer_les_droits", lambda: rejeux.append(1))
    assert migrer.main(argv) == 0
    assert rejeux == ([1] if rejoue else [])


def test_migrer_dit_quand_le_rejeu_echoue(monkeypatch):
    from alembic.config import CommandLine
    from oto_mcp import migrer
    monkeypatch.setattr(CommandLine, "run_cmd", lambda self, config, options: None)

    def echec():
        raise role_applicatif.RegimeIncoherent("objets sans droits déclarés : intrus")
    monkeypatch.setattr(role_applicatif, "rejouer_les_droits", echec)
    with pytest.raises(SystemExit, match="migration faite, droits NON rejoués.*intrus"):
        migrer.main(["upgrade", "head"])


def test_sans_role_migrer_ne_rejoue_rien():
    assert role_applicatif.rejouer_les_droits() is False
