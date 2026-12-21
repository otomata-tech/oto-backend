"""Le rechiffrement de fond du coffre — `oto-mcp maintenance rechiffrer-coffre`.

Passe sous la clé d'ÉCRITURE de l'instance (`crypto.key_ref_d_ecriture`,
`OTO_MCP_CLE_ECRITURE`) toute valeur de `export_perimetre.rechiffrement.COLONNES_CHIFFREES`
qui n'y est pas encore. Générique : il ne connaît aucun `key_ref` en dur. Sous l'écriture
`02`, il porte les enveloppes `0x01` vers la clé Key Manager ; relancé sous l'écriture
`01` (trousseau gardé), il fait le chemin inverse — c'est le retour arrière
(docs/connector-vault.md §Le rechiffrement de fond).

Pour chaque valeur : déchiffrer par le trousseau (`crypto.decrypt`, le `key_ref` de
l'enveloppe choisit la clé), rechiffrer sous la clé d'écriture et l'AAD de la MÊME ligne
(`crypto.encrypt`), rouvrir la nouvelle enveloppe et la comparer au clair, puis
`UPDATE … WHERE <clé primaire> AND <valeur> = <ancienne enveloppe>` — pour un satellite
de `meta`, `jsonb_set` sous la même condition sur `meta ->> '<nom>_enc'`.

- **À blanc par défaut** : tout est lu, déchiffré, rechiffré et vérifié, rien n'est écrit.
  Une valeur illisible s'y voit donc aussi.
- **Par lots** (`lot`) : une transaction par lot et par valeur chiffrée, validée seule ;
  les lignes sont parcourues dans l'ordre de leur clé primaire. Interrompue, la commande
  se reprend où elle en était : une ligne déjà sous la clé d'écriture n'est plus lue.
- **Écriture conditionnelle** : si la valeur a changé entre la lecture et l'écriture
  (quelqu'un a reposé ce secret), la condition échoue ; c'est compté à part
  (`concurrentes`), sans erreur, et rien n'est perdu : la valeur de l'autre reste.
  Une relance reprend ce qui ne serait pas encore sous la clé d'écriture.
- **Une valeur illisible arrête tout** (`ValeurIllisible`, qui nomme la table et la clé
  primaire de la ligne) : jamais ignorée. Le lot en cours n'écrit rien ; les lots déjà
  validés le restent.
- Le chiffré change, pas la ligne : ni `version`, ni `set_at`, ni rien d'autre. Un
  écrivain qui avait lu la ligne avant garde son verrou optimiste valide.
- **Le rapport ne porte que des comptes** : par valeur chiffrée, les lignes par `key_ref`
  avant et après (`compter_key_refs`), ce qui a été rechiffré et les écritures
  concurrentes. Jamais une valeur, une enveloppe ni un fragment de l'une ou de l'autre.
"""
from __future__ import annotations

import logging
from typing import Optional

from . import crypto
from .db import _connect
from .export_perimetre.rechiffrement import (COLONNES_CHIFFREES, Chiffree,
                                             compter_key_refs, key_ref_sql)

logger = logging.getLogger(__name__)

LOT_PAR_DEFAUT = 200

#: Bornes de chaque lot : une écriture qui attend un verrou plus de 5 s abandonne le lot
#: (rien n'est écrit, relancer), elle ne gèle pas les écrivains du service.
_BORNES = ("SET LOCAL statement_timeout = '60s'", "SET LOCAL lock_timeout = '5s'")


class ValeurIllisible(RuntimeError):
    """Une valeur chiffrée ne s'ouvre pas sous le trousseau de cette instance : clé
    absente du trousseau, enveloppe périmée ou corrompue, ou pas une enveloppe. Le message
    nomme la table et la clé primaire de la ligne, jamais la valeur."""


class ReouvertureEnEchec(RuntimeError):
    """La nouvelle enveloppe ne se rouvre pas sur le clair dont elle vient : rien n'est
    écrit pour ce lot."""


def _designation(c: Chiffree, ligne: dict) -> str:
    cle = ", ".join(f"{k}={ligne[k]!r}" for k in c.cle_primaire)
    return f"{c.nom}, ligne {c.table} ({cle})"


def _ouvrir(c: Chiffree, ligne: dict) -> str:
    try:
        return crypto.decrypt(ligne["valeur"], c.aad(ligne))
    except (RuntimeError, ValueError) as e:
        # `from None` : aucune cause chaînée, rien de la valeur ne remonte.
        raise ValeurIllisible(
            f"{_designation(c, ligne)} : la valeur ne s'ouvre pas sous le trousseau de "
            f"cette instance ({type(e).__name__}) — arrêt ; le lot en cours n'a rien écrit, "
            "les lots déjà validés le restent") from None


def _rechiffrer(c: Chiffree, ligne: dict) -> str:
    """L'enveloppe neuve de la valeur de `ligne`, sous la clé d'écriture, vérifiée."""
    aad = c.aad(ligne)
    clair = _ouvrir(c, ligne)
    neuve = crypto.encrypt(clair, aad)
    if crypto.decrypt(neuve, aad) != clair:
        raise ReouvertureEnEchec(f"{_designation(c, ligne)} : la nouvelle enveloppe ne se "
                                 "rouvre pas sur sa valeur — rien n'est écrit pour ce lot")
    return neuve


def _lot(conn, c: Chiffree, ecriture: int, apres: Optional[tuple], taille: int) -> list[dict]:
    """Les `taille` lignes suivantes (après la clé primaire `apres`, dans son ordre) dont
    la valeur n'est pas sous `ecriture` — illisibles comprises (`key_ref` NULL)."""
    valeur, p = c.valeur_sql()
    pk = ", ".join(c.cle_primaire)
    sql = (f"SELECT {', '.join(c.lues)}, {valeur} AS valeur FROM {c.table} "
           f"WHERE {valeur} IS NOT NULL AND ({key_ref_sql(valeur)}) IS DISTINCT FROM %s")
    params = [*p, *p, *p, *p, ecriture]
    if apres is not None:
        sql += f" AND ({pk}) > ({', '.join(['%s'] * len(apres))})"
        params += list(apres)
    sql += f" ORDER BY {pk} LIMIT %s"
    params.append(taille)
    return conn.execute(sql, params).fetchall()


def _ecrire(conn, c: Chiffree, ligne: dict, neuve: str) -> bool:
    """Écrit `neuve` à la place de la valeur lue, si elle n'a pas changé depuis. Rend
    False si la condition échoue (une autre écriture est passée entre-temps)."""
    condition = " AND ".join(f"{k} = %s" for k in c.cle_primaire)
    cle = [ligne[k] for k in c.cle_primaire]
    if c.cle_meta is None:
        sql = (f"UPDATE {c.table} SET {c.colonne} = %s "
               f"WHERE {condition} AND {c.colonne} = %s")
        params = [neuve, *cle, ligne["valeur"]]
    else:
        sql = (f"UPDATE {c.table} SET {c.colonne} = jsonb_set({c.colonne}, %s::text[], "
               f"to_jsonb(%s::text)) WHERE {condition} AND {c.colonne} ->> %s = %s")
        params = [[c.cle_meta], neuve, *cle, c.cle_meta, ligne["valeur"]]
    return (conn.execute(sql, params).rowcount or 0) == 1


def _avant_ecriture(conn, c: Chiffree, plan: list) -> None:
    """Le point entre la préparation d'un lot et son écriture : rien en production. Les
    bancs y simulent une écriture concurrente ou une interruption."""


def _rechiffrer_colonne(c: Chiffree, ecriture: int, appliquer: bool, taille: int) -> dict:
    compte = {"a_rechiffrer": 0, "rechiffrees": 0, "concurrentes": 0}
    apres: Optional[tuple] = None
    while True:
        with _connect() as conn, conn.transaction():
            for borne in _BORNES:
                conn.execute(borne)
            lignes = _lot(conn, c, ecriture, apres, taille)
            # Tout le lot est ouvert et rechiffré AVANT la première écriture : une valeur
            # illisible arrête le lot sans qu'il ait rien écrit.
            plan = [(ligne, _rechiffrer(c, ligne)) for ligne in lignes]
            compte["a_rechiffrer"] += len(plan)
            if appliquer and plan:
                _avant_ecriture(conn, c, plan)
                for ligne, neuve in plan:
                    cle = "rechiffrees" if _ecrire(conn, c, ligne, neuve) else "concurrentes"
                    compte[cle] += 1
        if len(lignes) < taille:
            return compte
        apres = tuple(lignes[-1][k] for k in c.cle_primaire)


def _compter() -> dict[str, dict[str, int]]:
    with _connect() as conn, conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '120s'")
        return compter_key_refs(conn)


def rechiffrer(*, appliquer: bool, lot: int = LOT_PAR_DEFAUT) -> dict:
    """Le rapport : `{"applique", "ecriture", "lot", "colonnes": {nom: {"avant",
    "apres", "a_rechiffrer", "rechiffrees", "concurrentes"}}}` — des comptes seulement.

    Lève `crypto.TrousseauRefuse` si l'instance ne déclare aucune clé ou une déclaration
    incohérente, `ValeurIllisible` sur la première valeur qui ne s'ouvre pas."""
    if lot < 1:
        raise ValueError("lot : un entier positif")
    if not crypto.trousseau():
        raise crypto.TrousseauRefuse(
            "aucune clé de coffre déclarée : ni OTO_MCP_MASTER_KEY ni OTO_MCP_TROUSSEAU — "
            "lancer la commande sous le lanceur de l'instance")
    ecriture = crypto.key_ref_d_ecriture()
    avant = _compter()
    faits = {}
    for c in COLONNES_CHIFFREES:
        faits[c.nom] = _rechiffrer_colonne(c, ecriture, appliquer, lot)
        logger.info("rechiffrer-coffre %s%s : %s", c.nom, "" if appliquer else " (à blanc)",
                    faits[c.nom])
    apres = _compter() if appliquer else avant
    return {"applique": appliquer, "ecriture": f"0x{ecriture:02x}", "lot": lot,
            "colonnes": {c.nom: {"avant": avant[c.nom], "apres": apres[c.nom],
                                 **faits[c.nom]} for c in COLONNES_CHIFFREES}}


def reste(rapport: dict) -> bool:
    """À blanc : il y a à rechiffrer. Appliqué : une valeur n'est toujours pas sous la
    clé d'écriture (une écriture concurrente sous une autre clé) — relancer."""
    if not rapport["applique"]:
        return any(v["a_rechiffrer"] for v in rapport["colonnes"].values())
    return any(k != rapport["ecriture"] and n
               for v in rapport["colonnes"].values() for k, n in v["apres"].items())


def _par_cle(compte: dict[str, int]) -> str:
    return " ".join(f"{k}={n}" for k, n in sorted(compte.items())) or "aucune"


def lignes_du_rapport(rapport: dict) -> list[str]:
    """Le rapport imprimable : des comptes par valeur chiffrée et par clé, rien d'autre."""
    mode = "appliqué" if rapport["applique"] else "À BLANC (rien n'est écrit)"
    lignes = [f"rechiffrer-coffre — {mode} — écriture sous key_ref={rapport['ecriture']}, "
              f"lots de {rapport['lot']}"]
    for nom, v in rapport["colonnes"].items():
        ligne = (f"  {nom} : avant {_par_cle(v['avant'])} ; à rechiffrer {v['a_rechiffrer']}")
        if rapport["applique"]:
            ligne += (f" ; rechiffrées {v['rechiffrees']} ; écritures concurrentes "
                      f"{v['concurrentes']} ; après {_par_cle(v['apres'])}")
        lignes.append(ligne)
    return lignes
