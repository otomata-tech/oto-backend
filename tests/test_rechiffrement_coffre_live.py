"""`oto-mcp maintenance rechiffrer-coffre` sur une vraie base : le rechiffrement de fond du
coffre sous la clé d'écriture.

Le banc pose une valeur dans CHAQUE entrée de `COLONNES_CHIFFREES` (le satellite JSONB
`meta.session_jar_enc` compris), sous `0x01`, avec un trousseau en transition (`0x01` clé
plate, `0x02` clé de données dont Key Manager est simulé). Il vérifie ce que le STOCKAGE
porte : à blanc rien ne bouge ; `--apply` passe tout sous `0x02`, puis, relancée sous
l'écriture `01`, ramène tout sous `0x01` ; une écriture concurrente fait échouer la
condition, est comptée à part, et sa valeur reste ; une interruption entre deux lots se
reprend ; une valeur illisible arrête tout en nommant sa ligne ; le rapport ne porte
aucune valeur, ni aucun fragment d'enveloppe.
"""
from __future__ import annotations

import base64
import json
import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

CLE_PLATE = "1f" * 32
CLE_DE_DONNEES = bytes(range(32))


def _commande(*args) -> int:
    from oto_mcp import maintenance
    return maintenance.main(["rechiffrer-coffre", *args])


def _conn():
    from psycopg.rows import dict_row
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row)


@pytest.fixture
def trousseau(live, monkeypatch):
    """Un trousseau en transition : la clé plate (`0x01`) et une clé de données (`0x02`)
    que Key Manager « ouvre » sans réseau. Rend `ecrire_sous(ref)`."""
    from oto_mcp import crypto
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", CLE_PLATE)
    monkeypatch.setenv("OTO_MCP_TROUSSEAU", json.dumps({"02": "cle-de-donnees-enveloppee"}))
    monkeypatch.setenv("OTO_MCP_KMS_CLE", "cle-de-banc")
    monkeypatch.setenv("OTO_MCP_KMS_REGION", "fr-par")
    monkeypatch.setenv("OTO_MCP_CLE_ECRITURE", "01")
    monkeypatch.setattr(crypto, "_OUVERTES", None)
    monkeypatch.setattr(crypto, "_jeton_key_manager", lambda: "jeton-de-banc")
    monkeypatch.setattr(crypto, "dechiffrer_par_key_manager", lambda *a: CLE_DE_DONNEES)
    return lambda ref: monkeypatch.setenv("OTO_MCP_CLE_ECRITURE", ref)


@pytest.fixture
def coffre(trousseau):
    """Une valeur sous `0x01` dans chaque entrée de `COLONNES_CHIFFREES` ; rend
    `{(nom, clé primaire): clair}`."""
    from oto_mcp import credentials_store as cs, crypto, runner_hook, transcription_worker
    from oto_mcp.db import jetons_de_lien
    u = uuid.uuid4().hex[:8]
    clairs = {}

    def secret(nom):
        return f"SECRET-{nom}-{u}-{uuid.uuid4().hex}"

    with _conn() as c:
        for et, eid, cn, acct in (("user", f"u1-{u}", "c_un", ""),
                                  ("member", f"1:u2-{u}", "c_deux", "compte@exemple.org"),
                                  ("platform", f"libelle-{u}", "c_trois", "")):
            s, jar = secret("cred"), secret("jar")
            meta = {"autre": "garde"}
            if et == "member":
                meta["session_jar_enc"] = crypto.encrypt(
                    jar, cs.aad_satellite(et, eid, cn, acct, "session_jar"))
                clairs[("connector_credentials.meta.session_jar_enc",
                        (et, eid, cn, acct))] = jar
            c.execute("INSERT INTO connector_credentials (entity_type, entity_id, connector, "
                      "account, secret_enc, meta) VALUES (%s, %s, %s, %s, %s, %s)",
                      (et, eid, cn, acct, crypto.encrypt(s, cs._aad(et, eid, cn, acct)),
                       json.dumps(meta)))
            clairs[("connector_credentials.secret_enc", (et, eid, cn, acct))] = s
        t = c.execute("INSERT INTO runner_triggers (org_id, sub, procedure, tools) "
                      "VALUES (1, %s, 'p', '[]') RETURNING id", (f"s-{u}",)).fetchone()["id"]
        s = secret("hook")
        c.execute("UPDATE runner_triggers SET hook_signing_secret_enc = %s WHERE id = %s",
                  (crypto.encrypt(s, runner_hook._aad_du_secret(t)), t))
        clairs[("runner_triggers.hook_signing_secret_enc", (t,))] = s
        projet = c.execute("INSERT INTO projects (owner_type, owner_id, name) "
                           "VALUES ('user', %s, 'p') RETURNING id", (f"u1-{u}",)
                           ).fetchone()["id"]
        cle_audio = f"audio/{u}"
        s = secret("transcription")
        j = c.execute("INSERT INTO transcription_jobs (project_id, sub, audio_key, filename, "
                      "api_key_enc) VALUES (%s, %s, %s, 'f', %s) RETURNING id",
                      (projet, f"u1-{u}", cle_audio,
                       crypto.encrypt(s, transcription_worker._aad(cle_audio)))
                      ).fetchone()["id"]
        clairs[("transcription_jobs.api_key_enc", (j,))] = s
        d = c.execute("INSERT INTO docs (project_id, title) VALUES (%s, 't') RETURNING id",
                      (projet,)).fetchone()["id"]
        s = secret("page")
        c.execute("UPDATE docs SET public_token_enc = %s WHERE id = %s",
                  (crypto.encrypt(s, jetons_de_lien.aad_page(d)), d))
        clairs[("docs.public_token_enc", (d,))] = s
        p = c.execute("INSERT INTO process_shares (instruction_id, created_by) "
                      "VALUES (1, %s) RETURNING id", (f"s-{u}",)).fetchone()["id"]
        s = secret("partage")
        c.execute("UPDATE process_shares SET token_enc = %s WHERE id = %s",
                  (crypto.encrypt(s, jetons_de_lien.aad_partage(p)), p))
        clairs[("process_shares.token_enc", (p,))] = s
    assert _key_refs() == {"0x01"}, "la base du banc n'est pas vide"
    yield clairs
    with _conn() as c:
        for table in ("connector_credentials", "runner_triggers", "transcription_jobs",
                      "docs", "process_shares"):
            c.execute(f"DELETE FROM {table}")
        c.execute("DELETE FROM projects WHERE id = %s", (projet,))


def _bruts() -> dict:
    """`{(nom, clé primaire): enveloppe}` pour toute valeur de `COLONNES_CHIFFREES`."""
    from oto_mcp.export_perimetre.rechiffrement import COLONNES_CHIFFREES
    out = {}
    with _conn() as conn:
        for c in COLONNES_CHIFFREES:
            valeur, p = c.valeur_sql()
            for r in conn.execute(f"SELECT {', '.join(c.lues)}, {valeur} AS valeur "
                                  f"FROM {c.table} WHERE {valeur} IS NOT NULL", p * 2):
                out[(c.nom, tuple(r[k] for k in c.cle_primaire))] = (c, r)
    return out


def _lus() -> dict:
    """`{(nom, clé primaire): (key_ref, clair)}`, déchiffré par le trousseau courant."""
    from oto_mcp import crypto
    return {k: (f"0x{base64.b64decode(r['valeur'])[0]:02x}",
                crypto.decrypt(r["valeur"], c.aad(r))) for k, (c, r) in _bruts().items()}


def _key_refs() -> set[str]:
    from oto_mcp.export_perimetre.rechiffrement import compter_key_refs
    with _conn() as conn:
        return {k for v in compter_key_refs(conn).values() for k, n in v.items() if n}


def _rien_dans_le_rapport(sortie: str, clairs: dict, enveloppes: list[str]) -> None:
    for clair in clairs.values():
        assert clair not in sortie
        assert clair.split("-")[-1][:12] not in sortie
    for e in enveloppes:
        assert not any(e[i:i + 12] in sortie for i in range(0, len(e) - 12)), \
            "un fragment d'enveloppe est dans le rapport"


def _enveloppes() -> list[str]:
    return [r["valeur"] for _, r in _bruts().values()]


def test_a_blanc_rien_n_est_ecrit(coffre, trousseau, capsys, caplog):
    trousseau("02")
    avant = _enveloppes()
    assert _commande() == 3
    sortie = capsys.readouterr()
    assert "À BLANC" in sortie.out and "key_ref=0x02" in sortie.out
    assert "connector_credentials.meta.session_jar_enc : avant 0x01=1 ; à rechiffrer 1" \
        in sortie.out
    assert _enveloppes() == avant
    _rien_dans_le_rapport(sortie.out + sortie.err + caplog.text, coffre, avant)


def test_de_01_a_02_puis_retour_de_02_a_01(coffre, trousseau, capsys, caplog, monkeypatch):
    avant = _enveloppes()
    trousseau("02")
    assert _commande("--apply", "--lot", "2") == 0
    sortie = capsys.readouterr()
    lus = _lus()
    assert {k: c for k, (_, c) in lus.items()} == coffre
    assert {r for r, _ in lus.values()} == {"0x02"}
    assert _key_refs() == {"0x02"}
    assert "connector_credentials.secret_enc : avant 0x01=3 ; à rechiffrer 3 ; " \
           "rechiffrées 3 ; écritures concurrentes 0 ; après 0x02=3" in sortie.out
    milieu = _enveloppes()
    # La preuve du retrait : sous Key Manager seul, déclaré, sans la clé plate, tout s'ouvre.
    monkeypatch.delenv("OTO_MCP_MASTER_KEY")
    monkeypatch.setenv("OTO_MCP_COFFRE_MODE", "key_manager")
    assert {k: c for k, (_, c) in _lus().items()} == coffre
    monkeypatch.delenv("OTO_MCP_COFFRE_MODE")
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", CLE_PLATE)
    # Rejouée sous la même écriture, elle n'a plus rien à faire.
    assert _commande("--apply") == 0
    assert _enveloppes() == milieu
    # Le retour arrière : écriture 01, trousseau gardé, puis la même commande.
    trousseau("01")
    assert _commande("--apply") == 0
    sortie_retour = capsys.readouterr()
    lus = _lus()
    assert {k: c for k, (_, c) in lus.items()} == coffre
    assert {r for r, _ in lus.values()} == {"0x01"}
    # Le méta voisin du satellite est intact.
    with _conn() as c:
        metas = [r["meta"] for r in c.execute("SELECT meta FROM connector_credentials")]
    assert all(m["autre"] == "garde" for m in metas)
    _rien_dans_le_rapport(sortie.out + sortie.err + sortie_retour.out + sortie_retour.err
                + caplog.text, coffre, avant + milieu + _enveloppes())


def test_une_ecriture_concurrente_est_comptee_a_part_et_rien_n_est_perdu(
        coffre, trousseau, capsys, monkeypatch):
    from oto_mcp import credentials_store as cs, crypto
    from oto_mcp import rechiffrement_coffre as rc
    trousseau("02")
    nouveaux = {}

    def concurrent(conn, c, plan):
        """Un écrivain d'avant (écriture 01) repose le premier secret du lot pendant que
        le lot est préparé, sur une autre connexion."""
        if c.nom not in ("connector_credentials.secret_enc",
                         "connector_credentials.meta.session_jar_enc") or nouveaux.get(c.nom):
            return
        ligne, _ = plan[0]
        cle = tuple(ligne[k] for k in c.cle_primaire)
        nouveau = f"NOUVEAU-{uuid.uuid4().hex}"
        monkeypatch.setenv("OTO_MCP_CLE_ECRITURE", "01")
        try:
            if c.cle_meta is None:
                env = crypto.encrypt(nouveau, cs._aad(*cle))
                sql = ("UPDATE connector_credentials SET secret_enc = %s WHERE entity_type "
                       "= %s AND entity_id = %s AND connector = %s AND account = %s")
            else:
                env = crypto.encrypt(nouveau, cs.aad_satellite(*cle, "session_jar"))
                sql = ("UPDATE connector_credentials SET meta = jsonb_set(meta, "
                       "'{session_jar_enc}', to_jsonb(%s::text)) WHERE entity_type = %s "
                       "AND entity_id = %s AND connector = %s AND account = %s")
        finally:
            monkeypatch.setenv("OTO_MCP_CLE_ECRITURE", "02")
        with _conn() as autre:
            autre.execute(sql, (env, *cle))
        nouveaux[c.nom] = (cle, nouveau)

    monkeypatch.setattr(rc, "_avant_ecriture", concurrent)
    assert _commande("--apply") == 3, "deux valeurs restent sous 0x01 : relancer"
    sortie = capsys.readouterr().out
    assert "connector_credentials.secret_enc : avant 0x01=3 ; à rechiffrer 3 ; " \
           "rechiffrées 2 ; écritures concurrentes 1 ; après 0x01=1 0x02=2" in sortie
    assert "connector_credentials.meta.session_jar_enc : avant 0x01=1 ; à rechiffrer 1 ; " \
           "rechiffrées 0 ; écritures concurrentes 1 ; après 0x01=1" in sortie
    attendu = dict(coffre)
    for nom, (cle, nouveau) in nouveaux.items():
        attendu[(nom, cle)] = nouveau
    assert {k: c for k, (_, c) in _lus().items()} == attendu, "la valeur de l'autre reste"
    # La relance reprend ce qui reste, sans rien perdre.
    monkeypatch.setattr(rc, "_avant_ecriture", lambda *a: None)
    assert _commande("--apply") == 0
    lus = _lus()
    assert {k: c for k, (_, c) in lus.items()} == attendu
    assert {r for r, _ in lus.values()} == {"0x02"}
    assert all(n not in sortie for _, n in nouveaux.values())


def test_une_interruption_entre_deux_lots_se_reprend(coffre, trousseau, monkeypatch):
    from oto_mcp import rechiffrement_coffre as rc
    trousseau("02")
    lots = []

    def coupure(conn, c, plan):
        lots.append(c.nom)
        if len(lots) == 2:
            raise RuntimeError("coupure entre deux lots")

    monkeypatch.setattr(rc, "_avant_ecriture", coupure)
    with pytest.raises(RuntimeError, match="coupure"):
        rc.rechiffrer(appliquer=True, lot=1)
    lus = _lus()
    assert {k: c for k, (_, c) in lus.items()} == coffre, "tout reste lisible"
    sous_02 = sorted(k for k, (r, _) in lus.items() if r == "0x02")
    assert len(sous_02) == 1 and sous_02[0][0] == "connector_credentials.secret_enc", \
        "le premier lot est validé, le second n'a rien écrit"
    monkeypatch.setattr(rc, "_avant_ecriture", lambda *a: None)
    rapport = rc.rechiffrer(appliquer=True, lot=1)
    assert rapport["colonnes"]["connector_credentials.secret_enc"]["a_rechiffrer"] == 2
    assert not rc.reste(rapport)
    lus = _lus()
    assert {k: c for k, (_, c) in lus.items()} == coffre
    assert {r for r, _ in lus.values()} == {"0x02"}


@pytest.mark.parametrize("illisible", ["pas une enveloppe", "autre ligne", "clé inconnue"])
def test_une_valeur_illisible_arrete_avec_un_refus_nomme(coffre, trousseau, capsys,
                                                         illisible):
    from oto_mcp import credentials_store as cs, crypto
    if illisible == "pas une enveloppe":
        valeur = "!pas du base64"
    elif illisible == "autre ligne":   # sous 0x01, mais scellée pour une autre ligne
        valeur = crypto.encrypt("x", cs._aad("user", "quelqu-un-d-autre", "c_un", ""))
    else:
        valeur = base64.b64encode(b"\x03" + bytes(40)).decode()
    trousseau("02")
    with _conn() as c:
        c.execute("INSERT INTO connector_credentials (entity_type, entity_id, connector, "
                  "secret_enc) VALUES ('user', 'ligne-illisible', 'c_un', %s)", (valeur,))
    avant = _enveloppes()
    try:
        assert _commande("--apply") == 1
        sortie = capsys.readouterr()
        assert "REFUS" in sortie.err and "connector_credentials" in sortie.err
        assert "entity_id='ligne-illisible'" in sortie.err
        assert valeur not in sortie.err + sortie.out
        assert _enveloppes() == avant, "le lot de la ligne illisible n'a rien écrit"
    finally:
        with _conn() as c:
            c.execute("DELETE FROM connector_credentials WHERE entity_id = 'ligne-illisible'")


def test_sans_aucune_cle_la_commande_refuse(live, monkeypatch, capsys):
    for nom in ("OTO_MCP_MASTER_KEY", "OTO_MCP_TROUSSEAU", "OTO_MCP_KMS_CLE",
                "OTO_MCP_KMS_REGION", "OTO_MCP_CLE_ECRITURE", "OTO_MCP_COFFRE_MODE"):
        monkeypatch.delenv(nom, raising=False)
    assert _commande("--apply") == 2
    assert "aucune clé de coffre" in capsys.readouterr().err


def _une_session_en_cache(etat: str):
    """Une ligne `connector_credentials` dont la session en cache ne s'ouvre pas :
    `perimee` (scellée pour une autre identité, sous 0x01), `pas_enveloppe` (pas du
    base64), `vide`, `inconnue` (key_ref absent du trousseau)."""
    from oto_mcp import credentials_store as cs, crypto
    ligne = ("user", f"cache-{etat}", "c_quatre", "")
    jar = {"perimee": lambda: crypto.encrypt("JAR", cs.aad_satellite(
               "user", "autrefois", "c_quatre", "", "session_jar")),
           "pas_enveloppe": lambda: "!pas une enveloppe",
           "vide": lambda: "",
           "inconnue": lambda: base64.b64encode(b"\x03" + bytes(40)).decode()}[etat]()
    with _conn() as c:
        c.execute("INSERT INTO connector_credentials (entity_type, entity_id, connector, "
                  "account, secret_enc, meta) VALUES (%s, %s, %s, %s, %s, %s)",
                  (*ligne, crypto.encrypt("S", cs._aad(*ligne)),
                   json.dumps({"session_jar_enc": jar, "autre": "garde"})))
    return ligne


def _meta(ligne) -> dict:
    with _conn() as c:
        return c.execute("SELECT meta FROM connector_credentials WHERE entity_type = %s "
                         "AND entity_id = %s AND connector = %s AND account = %s",
                         ligne).fetchone()["meta"]


@pytest.mark.parametrize("etat", ["perimee", "pas_enveloppe", "vide"])
def test_une_session_en_cache_illisible_est_retiree_et_comptee_a_part(coffre, trousseau,
                                                                      capsys, etat):
    ligne = _une_session_en_cache(etat)
    trousseau("02")
    assert _commande() == 3
    assert "sessions en cache illisibles à retirer 1" in capsys.readouterr().out
    assert "session_jar_enc" in _meta(ligne), "à blanc, rien n'est retiré"
    assert _commande("--apply") == 0
    sortie = capsys.readouterr().out
    assert "à rechiffrer 1 ; sessions en cache illisibles à retirer 1 ; rechiffrées 1 ; " \
           "retirées 1" in sortie
    assert "valeurs illisibles" not in sortie
    assert "!pas une enveloppe" not in sortie
    assert _meta(ligne) == {"autre": "garde"}
    assert {r for r, _ in _lus().values()} == {"0x02"}


def test_une_session_sous_une_cle_inconnue_n_est_jamais_retiree(coffre, trousseau, capsys):
    ligne = _une_session_en_cache("inconnue")
    trousseau("02")
    assert _commande("--apply") == 1
    assert "entity_id='cache-inconnue'" in capsys.readouterr().err
    assert "session_jar_enc" in _meta(ligne)


def test_a_blanc_toutes_les_valeurs_illisibles_sont_listees(coffre, trousseau, capsys):
    from oto_mcp import credentials_store as cs, crypto
    trousseau("01")
    autre = crypto.encrypt("x", cs._aad("user", "quelqu-un-d-autre", "c_un", ""))
    with _conn() as c:
        c.execute("INSERT INTO connector_credentials (entity_type, entity_id, connector, "
                  "secret_enc) VALUES ('user', 'illisible-a', 'c_un', %s), "
                  "('user', 'illisible-b', 'c_un', '!pas du base64')", (autre,))
        d = c.execute("SELECT id FROM docs LIMIT 1").fetchone()["id"]
        c.execute("UPDATE docs SET public_token_enc = %s WHERE id = %s", (autre, d))
    trousseau("02")
    avant = _enveloppes()
    assert _commande() == 1
    sortie = capsys.readouterr()
    assert "valeurs illisibles (3) :" in sortie.out
    for attendu in ("entity_id='illisible-a'", "entity_id='illisible-b'",
                    f"docs.public_token_enc, ligne docs (id={d})"):
        assert attendu in sortie.out
    assert autre not in sortie.out and "!pas du base64" not in sortie.out
    assert _enveloppes() == avant


def test_verifier_ouvre_toutes_les_valeurs_y_compris_sous_la_cle_d_ecriture(
        coffre, trousseau, capsys, monkeypatch):
    trousseau("02")
    assert _commande("--apply") == 0
    capsys.readouterr()
    # La base « restaurée » s'ouvre sous Key Manager seul, déclaré.
    monkeypatch.delenv("OTO_MCP_MASTER_KEY")
    monkeypatch.setenv("OTO_MCP_COFFRE_MODE", "key_manager")
    avant = _enveloppes()
    assert _commande("--verifier") == 0
    sortie = capsys.readouterr().out
    assert "VÉRIFICATION" in sortie
    assert "connector_credentials.secret_enc : 0x02=3 ; ouvertes 3" in sortie
    assert _enveloppes() == avant
    # Une valeur sous la clé d'écriture mais qui ne s'ouvre pas : vue, listée, code 1.
    with _conn() as c:
        p = c.execute("SELECT id, token_enc FROM process_shares").fetchone()
        c.execute("UPDATE runner_triggers SET hook_signing_secret_enc = %s",
                  (p["token_enc"],))
    assert _commande("--verifier") == 1
    assert "runner_triggers.hook_signing_secret_enc, ligne runner_triggers" \
        in capsys.readouterr().out
    with pytest.raises(SystemExit):
        _commande("--verifier", "--apply")


def test_une_autre_cle_de_meta_modifiee_pendant_le_rechiffrement_reste(
        coffre, trousseau, monkeypatch):
    from oto_mcp import rechiffrement_coffre as rc
    trousseau("02")

    def concurrent(conn, c, plan):
        if c.nom == "connector_credentials.meta.session_jar_enc":
            ligne, _ = plan[0]
            with _conn() as autre:
                autre.execute(
                    "UPDATE connector_credentials SET meta = jsonb_set(meta, '{autre}', "
                    "'\"changée\"') WHERE entity_type = %s AND entity_id = %s",
                    (ligne["entity_type"], ligne["entity_id"]))

    monkeypatch.setattr(rc, "_avant_ecriture", concurrent)
    assert _commande("--apply") == 0
    lus = _lus()
    assert {k: c for k, (_, c) in lus.items()} == coffre
    assert {r for r, _ in lus.values()} == {"0x02"}
    with _conn() as c:
        metas = [r["meta"] for r in c.execute(
            "SELECT meta FROM connector_credentials WHERE meta ? 'session_jar_enc'")]
    assert [m["autre"] for m in metas] == ["changée"]


def test_une_cle_de_transcription_a_null_est_ignoree(coffre, trousseau, capsys):
    with _conn() as c:
        projet = c.execute("SELECT project_id FROM transcription_jobs LIMIT 1"
                           ).fetchone()["project_id"]
        c.execute("INSERT INTO transcription_jobs (project_id, sub, audio_key, filename, "
                  "api_key_enc) VALUES (%s, 's', 'audio/sans-cle', 'f', NULL)", (projet,))
    trousseau("02")
    assert _commande("--apply") == 0
    assert "transcription_jobs.api_key_enc : avant 0x01=1 ; à rechiffrer 1 ; " \
           "rechiffrées 1" in capsys.readouterr().out
