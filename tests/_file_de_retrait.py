"""La file des objets à retirer (`oto_mcp/objets_a_retirer.py`) sans base ni stockage, pour les
bancs qui n'observent que ce qu'un geste y met. Non collecté (pas de préfixe `test_`)."""
from __future__ import annotations

import contextlib


def sans_base(monkeypatch) -> list[str]:
    """Rend la liste des clés mises dans la file ; `reprendre` n'y touche pas."""
    from oto_mcp import db, objets_a_retirer, org_store
    from oto_mcp.db import _conn, objets_a_retirer as file
    cles: list[str] = []
    monkeypatch.setattr(_conn, "transaction_d_ecriture", contextlib.nullcontext)
    monkeypatch.setattr(file, "noter", lambda nouvelles, **kw: cles.extend(nouvelles))
    monkeypatch.setattr(file, "image_en_place", lambda quoi, de: (
        (db.get_user(de) or {}).get("avatar_url") if quoi == "avatar"
        else (org_store.get_org(de) or {}).get("logo_url")))
    monkeypatch.setattr(objets_a_retirer, "reprendre",
                        lambda c=None, **kw: objets_a_retirer.Bilan())
    return cles
