"""Relecture et remplacement d'un secret sur un coffre EN MÉMOIRE : pour les essais qui
remplacent déjà `get_credential_with_meta` et `set_credential`. La vraie table :
`test_renouvellement_ligne_relue.py`."""
from contextlib import nullcontext
from types import SimpleNamespace

from oto_mcp import credentials_store as cs


def relire(conn, entity_type, entity_id, connector, account=""):
    return cs.get_credential_with_meta(entity_type, entity_id, connector, account=account)


def remplacer(conn, entity_type, entity_id, connector, account="", *, attendu, nouveau):
    ligne = cs.get_credential_for_update(conn, entity_type, entity_id, connector, account)
    if ligne is None or ligne["secret"] != attendu:
        return False
    if nouveau != attendu:
        cs.set_credential(entity_type, entity_id, connector, nouveau,
                          set_by=ligne.get("set_by"), meta=ligne["meta"], conn=conn,
                          account=account)
    return True


def brancher(monkeypatch, connexion=False):
    """`connexion` : le renouvellement ouvre lui-même la sienne, sans `_verrou_ligne`."""
    if connexion:
        conn = SimpleNamespace(execute=lambda *a, **k: None)      # le verrou de la ligne
        monkeypatch.setattr("oto_mcp.db._connect", lambda: nullcontext(conn))
    monkeypatch.setattr(cs, "get_credential_for_update", relire)
    monkeypatch.setattr(cs, "remplacer_secret", remplacer)
