"""Un satellite scellé de `meta` suit sa ligne quand elle change d'identité.

`meta.<nom>_enc` est scellé sous l'AAD de SA ligne (`credentials_store.aad_satellite`).
Une ligne qui change d'identité — renommage du compte (`rename_account`), fusion de
comptes (`rekey_personal_credentials`), passage au scope membre (`backfill_member_scope`)
— rechiffre son secret sous la nouvelle AAD ; le satellite doit suivre
(`satellites_suivent`), sinon il reste lié à une ligne qui n'existe plus et ne se relit
jamais. Un satellite déjà illisible est retiré (c'est un cache) ; une clé absente du
trousseau lève.
"""
from __future__ import annotations

import base64
import json
import uuid

import pytest

pytestmark = pytest.mark.usefixtures("cle_maitre")


def test_le_satellite_est_rescelle_sous_la_nouvelle_identite():
    from oto_mcp import credentials_store as cs, crypto
    ancienne, nouvelle = ("user", "u1", "api", ""), ("member", "7:u1", "api", "")
    meta = {"session_jar_enc": crypto.encrypt("JAR", cs.aad_satellite(*ancienne,
                                                                       "session_jar")),
            "autre": "garde"}
    suivi = cs.satellites_suivent(meta, ancienne, nouvelle)
    assert suivi["autre"] == "garde"
    assert crypto.decrypt(suivi["session_jar_enc"],
                          cs.aad_satellite(*nouvelle, "session_jar")) == "JAR"
    assert meta["session_jar_enc"] != suivi["session_jar_enc"], "meta d'origine intact"


def test_un_satellite_deja_illisible_est_retire_une_cle_inconnue_leve():
    from oto_mcp import credentials_store as cs, crypto
    ancienne, nouvelle = ("user", "u1", "api", ""), ("user", "u2", "api", "")
    perime = crypto.encrypt("JAR", cs.aad_satellite("user", "u0", "api", "", "session_jar"))
    assert cs.satellites_suivent({"session_jar_enc": perime, "a": 1},
                                 ancienne, nouvelle) == {"a": 1}
    assert cs.satellites_suivent({"session_jar_enc": "!pas une enveloppe"},
                                 ancienne, nouvelle) == {}
    inconnue = base64.b64encode(b"\x03" + bytes(40)).decode()
    with pytest.raises(crypto.CleInconnue):
        cs.satellites_suivent({"session_jar_enc": inconnue}, ancienne, nouvelle)


def test_le_renommage_du_compte_fait_suivre_la_session(live):
    from oto_mcp import credentials_store as cs
    org = str(900000 + int(uuid.uuid4().int % 1000))
    secret = cs.pack_secret("api", {"base_url": "https://api.exemple.test",
                                     "auth_mode": "bearer", "token": "T"})
    cs.set_credential("org", org, "api", secret, set_by="u", account="avant")
    assert cs.seal_satellite("org", org, "api", "avant", "session_jar", "JAR")
    assert cs.rename_account("org", org, "api", "avant", "apres").renamed
    assert cs.unseal_satellite("org", org, "api", "apres", "session_jar") == "JAR"


def test_la_fusion_de_comptes_fait_suivre_la_session(live):
    from oto_mcp import credentials_store as cs, crypto
    from oto_mcp.db._conn import _connect
    u = uuid.uuid4().hex[:8]
    ancien, nouveau = f"ancien-{u}", f"nouveau-{u}"
    ligne = ("user", ancien, "api", "")
    jar = crypto.encrypt("JAR", cs.aad_satellite(*ligne, "session_jar"))
    with _connect() as c:
        c.execute("INSERT INTO connector_credentials (entity_type, entity_id, connector, "
                  "account, secret_enc, meta) VALUES (%s, %s, %s, %s, %s, %s)",
                  (*ligne, crypto.encrypt("S", cs._aad(*ligne)),
                   json.dumps({"session_jar_enc": jar, "autre": "garde"})))
        bilan = cs.rekey_personal_credentials(c, ancien, nouveau)
    assert bilan["rekeyed"] == 1
    assert cs.unseal_satellite("user", nouveau, "api", "", "session_jar") == "JAR"
