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

Trois modes :
- **à blanc** (défaut) : tout est lu, déchiffré, rechiffré et vérifié, rien n'est écrit.
  Les valeurs illisibles sont TOUTES listées (table, clé primaire), pas seulement la
  première.
- **`appliquer`** : écrit, par lots (`lot`) : une transaction par lot et par valeur
  chiffrée, validée seule ; les lignes sont parcourues dans l'ordre de leur clé
  primaire. Interrompue, la commande se reprend où elle en était : une ligne déjà sous la
  clé d'écriture n'est plus lue. Une valeur illisible arrête tout (`ValeurIllisible`, qui
  nomme la table et la clé primaire) ; le lot en cours n'écrit rien, les lots validés le
  restent.
- **`verifier`** : ouvre TOUTES les valeurs, celles déjà sous la clé d'écriture comprises,
  et n'écrit rien : la preuve qu'une base (une sauvegarde restaurée sous la seule clé
  `0x02`, par exemple) s'ouvre entièrement sous le trousseau de ce processus.

- **Écriture conditionnelle** : si la valeur a changé entre la lecture et l'écriture, la
  condition échoue ; c'est compté à part (`concurrentes`), sans erreur, et rien n'est
  perdu : la valeur de l'autre reste. Une relance reprend ce qui resterait.
- **Une session en cache devenue illisible** (un satellite scellé de `meta` qui ne
  s'authentifie plus, `EnveloppeIndechiffrable`, ou qui n'est pas une enveloppe) est
  retirée sous la même condition
  (`meta - '<nom>_enc'`) et comptée à part (`retirees`) : c'est un cache, la personne se
  reconnecte. Jamais pour une clé absente du trousseau (`CleInconnue`), jamais pour une
  autre colonne : celles-là restent des refus.
- Le chiffré change, pas la ligne : ni `version`, ni `set_at`, ni rien d'autre. Un
  écrivain qui avait lu la ligne avant garde son verrou optimiste valide.
- **Le rapport ne porte que des comptes** (par valeur chiffrée, les lignes par `key_ref`
  avant et après, ce qui a été rechiffré, retiré, les écritures concurrentes) et, pour
  une valeur illisible, sa table et sa clé primaire. Jamais une valeur, une enveloppe ni
  un fragment de l'une ou de l'autre.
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

A_BLANC, APPLIQUER, VERIFIER = "à blanc", "appliqué", "vérification"

#: Bornes de chaque lot : une écriture qui attend un verrou plus de 5 s abandonne le lot
#: (rien n'est écrit, relancer), elle ne gèle pas les écrivains du service.
_BORNES = ("SET LOCAL statement_timeout = '60s'", "SET LOCAL lock_timeout = '5s'")

_RECHIFFRER, _RETIRER = "rechiffrer", "retirer"


class ValeurIllisible(RuntimeError):
    """Une valeur chiffrée ne s'ouvre pas sous le trousseau de cette instance : clé
    absente du trousseau, enveloppe périmée ou corrompue, ou pas une enveloppe. Le message
    nomme la table et la clé primaire de la ligne, jamais la valeur."""

    def __init__(self, designation: str, motif: str):
        super().__init__(f"{designation} : la valeur ne s'ouvre pas sous le trousseau de "
                         f"cette instance ({motif})")
        self.designation, self.motif = designation, motif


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
        raise ValeurIllisible(_designation(c, ligne), type(e).__name__) from None


def _geste(c: Chiffree, ligne: dict) -> tuple[str, Optional[str]]:
    """Ce qu'il faut faire de la valeur de `ligne` : `(_RECHIFFRER, enveloppe neuve sous
    la clé d'écriture, vérifiée)`, ou `(_RETIRER, None)` pour un satellite scellé qui ne
    s'authentifie plus. Lève `ValeurIllisible` pour tout autre échec."""
    aad = c.aad(ligne)
    try:
        clair = crypto.decrypt(ligne["valeur"], aad)
    except (crypto.EnveloppeIndechiffrable, ValueError) as e:
        # Un satellite de `meta` qui ne s'authentifie plus, ou qui n'est pas une
        # enveloppe : un cache perdu, retiré (`credentials_store.satellites_suivent` et
        # `api_session.read_jar` le traitent de même). Toute autre colonne : un refus.
        if c.cle_meta is not None:
            return _RETIRER, None
        raise ValeurIllisible(_designation(c, ligne), type(e).__name__) from None
    except (RuntimeError, ValueError) as e:
        raise ValeurIllisible(_designation(c, ligne), type(e).__name__) from None
    neuve = crypto.encrypt(clair, aad)
    if crypto.decrypt(neuve, aad) != clair:
        raise ReouvertureEnEchec(f"{_designation(c, ligne)} : la nouvelle enveloppe ne se "
                                 "rouvre pas sur sa valeur — rien n'est écrit pour ce lot")
    return _RECHIFFRER, neuve


def _lot(conn, c: Chiffree, hors_de: Optional[int], apres: Optional[tuple],
         taille: int) -> list[dict]:
    """Les `taille` lignes suivantes (après la clé primaire `apres`, dans son ordre) qui
    portent une valeur — seulement celles dont la valeur n'est pas sous `hors_de`
    (illisibles comprises, `key_ref` NULL) si `hors_de` est donné."""
    valeur, p = c.valeur_sql()
    pk = ", ".join(c.cle_primaire)
    sql = (f"SELECT {', '.join(c.lues)}, {valeur} AS valeur FROM {c.table} "
           f"WHERE {valeur} IS NOT NULL")
    params = [*p, *p]
    if hors_de is not None:
        sql += f" AND ({key_ref_sql(valeur)}) IS DISTINCT FROM %s"
        params += [*p, *p, hors_de]
    if apres is not None:
        sql += f" AND ({pk}) > ({', '.join(['%s'] * len(apres))})"
        params += list(apres)
    sql += f" ORDER BY {pk} LIMIT %s"
    params.append(taille)
    return conn.execute(sql, params).fetchall()


def _condition(c: Chiffree, ligne: dict) -> tuple[str, list]:
    cle = [ligne[k] for k in c.cle_primaire]
    sql = " AND ".join(f"{k} = %s" for k in c.cle_primaire)
    if c.cle_meta is None:
        return f"{sql} AND {c.colonne} = %s", [*cle, ligne["valeur"]]
    return f"{sql} AND {c.colonne} ->> %s = %s", [*cle, c.cle_meta, ligne["valeur"]]


def _ecrire(conn, c: Chiffree, ligne: dict, neuve: str) -> bool:
    """Écrit `neuve` à la place de la valeur lue, si elle n'a pas changé depuis. Rend
    False si la condition échoue (une autre écriture est passée entre-temps)."""
    condition, params = _condition(c, ligne)
    if c.cle_meta is None:
        sql = f"UPDATE {c.table} SET {c.colonne} = %s WHERE {condition}"
        params = [neuve, *params]
    else:
        sql = (f"UPDATE {c.table} SET {c.colonne} = jsonb_set({c.colonne}, %s::text[], "
               f"to_jsonb(%s::text)) WHERE {condition}")
        params = [[c.cle_meta], neuve, *params]
    return (conn.execute(sql, params).rowcount or 0) == 1


def _retirer(conn, c: Chiffree, ligne: dict) -> bool:
    """Retire le satellite illisible de `ligne`, si sa valeur n'a pas changé depuis."""
    condition, params = _condition(c, ligne)
    sql = f"UPDATE {c.table} SET {c.colonne} = {c.colonne} - %s WHERE {condition}"
    return (conn.execute(sql, [c.cle_meta, *params]).rowcount or 0) == 1


def _avant_ecriture(conn, c: Chiffree, plan: list) -> None:
    """Le point entre la préparation d'un lot et son écriture : rien en production. Les
    bancs y simulent une écriture concurrente ou une interruption."""


def _traiter_colonne(c: Chiffree, ecriture: int, mode: str, taille: int,
                     illisibles: list[str]) -> dict:
    compte = {"a_rechiffrer": 0, "rechiffrees": 0, "a_retirer": 0, "retirees": 0,
              "concurrentes": 0, "ouvertes": 0}
    apres: Optional[tuple] = None
    hors_de = None if mode == VERIFIER else ecriture
    while True:
        with _connect() as conn, conn.transaction():
            for borne in _BORNES:
                conn.execute(borne)
            lignes = _lot(conn, c, hors_de, apres, taille)
            plan = []
            for ligne in lignes:
                try:
                    if mode == VERIFIER:
                        _ouvrir(c, ligne)
                        compte["ouvertes"] += 1
                        continue
                    geste = _geste(c, ligne)
                except ValeurIllisible as e:
                    # Appliqué : l'arrêt, avant toute écriture du lot. À blanc et en
                    # vérification : la liste entière.
                    if mode == APPLIQUER:
                        raise
                    illisibles.append(e.designation)
                    continue
                plan.append((ligne, geste))
                compte["a_rechiffrer" if geste[0] == _RECHIFFRER else "a_retirer"] += 1
            if mode == APPLIQUER and plan:
                _avant_ecriture(conn, c, plan)
                for ligne, (geste, neuve) in plan:
                    if geste == _RECHIFFRER:
                        fait, cle = _ecrire(conn, c, ligne, neuve), "rechiffrees"
                    else:
                        fait, cle = _retirer(conn, c, ligne), "retirees"
                    compte[cle if fait else "concurrentes"] += 1
        if len(lignes) < taille:
            return compte
        apres = tuple(lignes[-1][k] for k in c.cle_primaire)


def _compter() -> dict[str, dict[str, int]]:
    with _connect() as conn, conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '120s'")
        return compter_key_refs(conn)


def rechiffrer(*, appliquer: bool = False, verifier: bool = False,
               lot: int = LOT_PAR_DEFAUT) -> dict:
    """Le rapport : `{"mode", "ecriture", "lot", "illisibles": [désignation],
    "colonnes": {nom: {"avant", "apres", "a_rechiffrer", "rechiffrees", "a_retirer",
    "retirees", "concurrentes", "ouvertes"}}}` — des comptes, et pour une valeur
    illisible sa table et sa clé primaire.

    Lève `crypto.TrousseauRefuse` si l'instance ne déclare aucune clé ou une déclaration
    incohérente ; en mode `appliquer`, `ValeurIllisible` sur la première valeur qui ne
    s'ouvre pas."""
    if lot < 1:
        raise ValueError("lot : un entier positif")
    if appliquer and verifier:
        raise ValueError("appliquer et verifier ne se combinent pas")
    if not crypto.trousseau():
        raise crypto.TrousseauRefuse(
            "aucune clé de coffre déclarée : ni OTO_MCP_MASTER_KEY ni OTO_MCP_TROUSSEAU — "
            "lancer la commande sous le lanceur de l'instance")
    mode = APPLIQUER if appliquer else VERIFIER if verifier else A_BLANC
    ecriture = crypto.key_ref_d_ecriture()
    avant = _compter()
    faits, illisibles = {}, []
    for c in COLONNES_CHIFFREES:
        faits[c.nom] = _traiter_colonne(c, ecriture, mode, lot, illisibles)
        logger.info("rechiffrer-coffre %s (%s) : %s", c.nom, mode, faits[c.nom])
    apres = _compter() if appliquer else avant
    return {"mode": mode, "ecriture": f"0x{ecriture:02x}", "lot": lot,
            "illisibles": illisibles,
            "colonnes": {c.nom: {"avant": avant[c.nom], "apres": apres[c.nom],
                                 **faits[c.nom]} for c in COLONNES_CHIFFREES}}


def reste(rapport: dict) -> bool:
    """À blanc : il y a à rechiffrer ou à retirer. Appliqué : une valeur n'est toujours
    pas sous la clé d'écriture (une écriture concurrente sous une autre clé) — relancer.
    Vérification : rien ne « reste », seuls les illisibles comptent."""
    if rapport["mode"] == A_BLANC:
        return any(v["a_rechiffrer"] or v["a_retirer"] for v in rapport["colonnes"].values())
    if rapport["mode"] == VERIFIER:
        return False
    return any(k != rapport["ecriture"] and n
               for v in rapport["colonnes"].values() for k, n in v["apres"].items())


def _par_cle(compte: dict[str, int]) -> str:
    return " ".join(f"{k}={n}" for k, n in sorted(compte.items())) or "aucune"


def lignes_du_rapport(rapport: dict) -> list[str]:
    """Le rapport imprimable : des comptes par valeur chiffrée et par clé, et les
    valeurs illisibles par leur table et leur clé primaire — rien d'autre."""
    mode = rapport["mode"]
    entete = {A_BLANC: "À BLANC (rien n'est écrit)", APPLIQUER: "appliqué",
              VERIFIER: "VÉRIFICATION de toutes les valeurs (rien n'est écrit)"}[mode]
    lignes = [f"rechiffrer-coffre — {entete} — écriture sous key_ref={rapport['ecriture']}, "
              f"lots de {rapport['lot']}"]
    for nom, v in rapport["colonnes"].items():
        if mode == VERIFIER:
            lignes.append(f"  {nom} : {_par_cle(v['avant'])} ; ouvertes {v['ouvertes']}")
            continue
        ligne = f"  {nom} : avant {_par_cle(v['avant'])} ; à rechiffrer {v['a_rechiffrer']}"
        if v["a_retirer"]:
            ligne += f" ; sessions en cache illisibles à retirer {v['a_retirer']}"
        if mode == APPLIQUER:
            ligne += f" ; rechiffrées {v['rechiffrees']}"
            if v["retirees"]:
                ligne += f" ; retirées {v['retirees']}"
            ligne += (f" ; écritures concurrentes {v['concurrentes']} ; "
                      f"après {_par_cle(v['apres'])}")
        lignes.append(ligne)
    if rapport["illisibles"]:
        lignes.append(f"valeurs illisibles ({len(rapport['illisibles'])}) :")
        lignes += [f"  {d}" for d in rapport["illisibles"]]
    return lignes
