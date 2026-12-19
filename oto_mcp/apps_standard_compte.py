"""Le compte à blanc du standard de sécurité des apps — `oto-mcp maintenance apps-standard`.

Avant d'allumer `OTO_APPS_STANDARD_SECURITE_EXIGE` (`capabilities/apps.py`), l'exploitant
doit savoir quelles apps il refuserait. Ce module les compte avec le jugement servi
(`capabilities/apps_garde_fous.violations`), jamais une copie en SQL :

- **chaque app**, archivées comprises (une app désarchivée se rejuge, mais autant la
  connaître) ;
- **son exposition** : partages Utiliser (`contributor`) vivants à un autre que son
  propriétaire, partages Utiliser en attente (une adresse sans compte), prêt `act_as` ;
- **les violations de la version en ligne**, avec les périmètres posés par `set_scope`
  sur ses partages vivants, puis **celles du brouillon** (avec les mêmes périmètres) ;
- **les tableaux bornés sous plusieurs alias** : un rôle qui déclare des `rows` sous
  un alias d'un tableau que le manifeste déclare sous plusieurs alias (son périmètre
  vaut sous tous, en ET, `lignes_du_lecteur` ; avant, le dernier alias l'emportait).

Lecture seule : UNE transaction `READ ONLY`, bornée (`statement_timeout` 15 s). Le
rapport ne porte que des identifiants d'app et des comptes, jamais un nom, un manifeste
ni un contenu.
"""
from __future__ import annotations

from collections import Counter

from .db._partage_vivant import PARTAGE_VIVANT

_BORNES = ("SET LOCAL statement_timeout = '15s'", "SET LOCAL lock_timeout = '5s'")

_APPS = ("SELECT id, archived_at IS NOT NULL AS archivee, owner_type, owner_id, manifest, "
         "acts_as IS NOT NULL AS prete, "
         "CASE WHEN draft_html IS NOT NULL THEN draft_manifest END AS brouillon "
         "FROM apps ORDER BY id")


def _partages_sql() -> str:
    """Les partages VIVANTS des apps (`PARTAGE_VIVANT`). Le rôle d'un partage d'avant
    les rôles : `permission` seule (`ownership.list_grants`)."""
    return ("SELECT resource_id, principal_type, principal_id, app_scope, "
            "COALESCE(role, CASE WHEN permission = 'write' THEN 'editor' ELSE 'viewer' "
            "END) AS role FROM resource_grants "
            f"WHERE resource_type = 'app' AND {PARTAGE_VIVANT}")


_EN_ATTENTE = ("SELECT resource_id, count(*) AS n FROM org_invitations "
               "WHERE resource_kind = 'app' AND resource_role = 'contributor' "
               "AND accepted_at IS NULL AND declined_at IS NULL AND expires_at > NOW() "
               "GROUP BY resource_id")


def alias_multiples(manifest: dict) -> int:
    """Le nombre de (rôle, tableau) où le rôle borne (`rows`) un tableau que le
    manifeste déclare sous plusieurs alias."""
    m = manifest or {}
    numero = {a: str((t or {}).get("table")) for a, t in (m.get("tables") or {}).items()
              if isinstance(t, dict)}
    plusieurs = {ns for ns, c in Counter(numero.values()).items() if c > 1}
    n = 0
    for r in (m.get("roles") or {}).values():
        n += len({numero[a] for a, champs in ((r or {}).get("rows") or {}).items()
                  if a in numero and champs and numero[a] in plusieurs})
    return n


def juger(apps: list[dict], partages: list[dict], en_attente: dict[str, int]) -> list[dict]:
    """Une ligne par app : `{app_id, archivee, use, attente, act_as, en_ligne: {règle:
    n}, brouillon: {règle: n} | None, alias_multiples}`. Logique pure."""
    from .capabilities import apps_garde_fous as G

    par_app: dict[str, list[dict]] = {}
    for g in partages:
        par_app.setdefault(str(g["resource_id"]), []).append(g)
    out = []
    for a in apps:
        rid = str(a["id"])
        proprietaire = (a.get("owner_type"), str(a.get("owner_id")))
        vivants = par_app.get(rid, [])
        use = sum(1 for g in vivants if g["role"] == "contributor"
                  and (g["principal_type"], str(g["principal_id"])) != proprietaire)
        portees = [g["app_scope"] for g in vivants if g.get("app_scope")]
        en_ligne = Counter(v["rule"] for v in G.violations(a.get("manifest") or {}, portees))
        brouillon = (Counter(v["rule"] for v in G.violations(a["brouillon"], portees))
                     if a.get("brouillon") is not None else None)
        out.append({"app_id": int(a["id"]), "archivee": bool(a.get("archivee")),
                    "use": use, "attente": int(en_attente.get(rid, 0)),
                    "act_as": bool(a.get("prete")), "en_ligne": dict(en_ligne),
                    "brouillon": dict(brouillon) if brouillon is not None else None,
                    "alias_multiples": alias_multiples(a.get("manifest") or {})})
    return out


def exposee(ligne: dict) -> bool:
    return bool(ligne["use"] or ligne["attente"] or ligne["act_as"])


def compter() -> list[dict]:
    """Lit la base en une transaction READ ONLY et juge chaque app (`juger`)."""
    from .db import _connect

    with _connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        for sql in _BORNES:
            conn.execute(sql)
        apps = [dict(r) for r in conn.execute(_APPS).fetchall()]
        partages = [dict(r) for r in conn.execute(_partages_sql()).fetchall()]
        en_attente = {str(r["resource_id"]): int(r["n"])
                      for r in conn.execute(_EN_ATTENTE).fetchall()}
    return juger(apps, partages, en_attente)


def _regles(c: dict) -> str:
    return ",".join(f"{k}={c[k]}" for k in sorted(c)) or "0"


def lignes_du_rapport(lignes: list[dict]) -> list[str]:
    """Le rapport imprimé : identifiants d'app et comptes. Une ligne par app exposée,
    hors standard (en ligne ou au brouillon), ou bornée sous plusieurs alias."""
    out = ["apps-standard : LECTURE SEULE — exposition, violations en ligne et au "
           "brouillon, tableaux bornés sous plusieurs alias"]
    for x in lignes:
        if not (exposee(x) or x["en_ligne"] or x["brouillon"] or x["alias_multiples"]):
            continue
        out.append(
            f"  app #{x['app_id']}{' (archivée)' if x['archivee'] else ''} : "
            f"use={x['use']} attente={x['attente']} act_as={int(x['act_as'])} ; "
            f"en ligne {_regles(x['en_ligne'])} ; brouillon "
            f"{'-' if x['brouillon'] is None else _regles(x['brouillon'])} ; "
            f"alias_multiples={x['alias_multiples']}")
    exposees = [x for x in lignes if exposee(x)]
    refusees = [x for x in exposees if x["en_ligne"]]
    out.append(
        f"  total : {len(lignes)} app(s), {len(exposees)} exposée(s), "
        f"{len(refusees)} exposée(s) hors standard en ligne "
        f"({sum(1 for x in refusees if not x['archivee'])} non archivée(s)), "
        f"{sum(1 for x in exposees if x['brouillon'])} exposée(s) au brouillon hors "
        f"standard, {sum(1 for x in lignes if x['en_ligne'])} hors standard en ligne au "
        f"total, {sum(1 for x in lignes if x['alias_multiples'])} app(s) bornée(s) sous "
        "plusieurs alias")
    return out


def reste(lignes: list[dict]) -> bool:
    """Allumer le réglage refuserait des gestes : une app exposée est hors standard."""
    return any(exposee(x) and x["en_ligne"] for x in lignes)
