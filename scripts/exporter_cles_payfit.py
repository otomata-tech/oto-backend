"""Exporte les clés PayFit d'UNE équipe, en clair, vers la sortie standard d'un tuyau —
pour les verser dans le gestionnaire de secrets d'un autre outil sans jamais les
afficher ni les écrire sur disque.

Ce qu'il lit, une ligne du coffre par société, selon le mode :
- **mode équipe** (défaut) : les clés posées AU NIVEAU de l'équipe,
  `(group, <équipe>, payfit, <compte>)` ;
- **mode membre** (`--membre <sub>`) : les clés PERSONNELLES d'un membre de l'org,
  `(member, credentials_store.member_id(<org>, <sub>), payfit, <compte>)`, et parmi
  elles SEULEMENT celles qu'il prête à l'équipe. Le prêt est lu par le mécanisme même
  qui les sert à l'équipe : `group_store.lent_instances(<équipe>, "payfit")` (le
  `share_side` de la ligne contient `group:<équipe>`, le prêteur est toujours membre de
  l'org, ni suspendu ni en pause, la clé personnelle n'est pas interdite par l'org),
  restreint au prêteur `<sub>`. Une clé du membre qui n'est pas prêtée ainsi est EXCLUE
  et signalée sur stderr par son compte. La personne doit être membre de l'org
  (`roles.is_org_member`), l'équipe doit appartenir à l'org.

Chaque clé est déchiffrée par `credentials_store.get_credential_with_meta` (jamais à
la main : le chiffré est lié par AAD aux quatre colonnes de sa ligne), puis relue par
`credentials_store.unpack_secret` (PayFit : un seul champ, la valeur brute de la clé).

Ce qu'il écrit sur stdout, et RIEN d'autre : une seule ligne JSON, sans saut de ligne
final, `[{"societe":"…","cle":"…"}, …]` — aucun autre champ.

- `societe` = `meta.label` de la ligne, sinon son `account`, normalisé : minuscules,
  accents ôtés, tout ce qui n'est pas `[a-z0-9]` remplacé par un tiret, tirets répétés
  réduits, tirets de bord ôtés ; le résultat doit vérifier `^[a-z0-9][a-z0-9-]*$`.
- `cle` = la clé telle que stockée.

Sur stderr : des comptes, et pour chaque ligne son `account` en face de son nom court
(de quoi retrouver la ligne) — jamais une valeur de clé, jamais le `sub` du membre.

**Tout ou rien.** Le JSON n'est écrit qu'une fois TOUTES les lignes lues et validées,
en un seul `write`. Toute anomalie lève, et rien ne sort sur stdout :
- l'équipe n'existe pas, ou n'appartient pas à l'org passée en argument ;
- (mode membre) la personne n'est pas membre de l'org ;
- aucune ligne PayFit dans l'équipe (mode membre : chez ce membre dans l'org) ;
- aucune ligne retenue une fois les exclues ôtées ;
- un nom court vide ou hors du motif, ou deux lignes qui donnent le même nom court
  (aucun suffixe n'est inventé) ;
- une clé de moins de `LONGUEUR_MIN` caractères ;
- une ligne qui ne se déchiffre pas ou ne se relit pas.

**Une ligne suspendue (`meta.suspended`) est EXCLUE**, et signalée sur stderr avec son
compte : la résolution la saute déjà (`credentials_store.instance_suspended`), la
verser ailleurs rendrait vivante une clé qu'on a voulu éteindre. Si aucune ligne n'est
retenue (toutes suspendues, ou en mode membre aucune prêtée à l'équipe), rien ne sort
(erreur).

**Refus si stdout est un terminal** : la sortie ne s'écrit que dans un tuyau.

**Le canal est protégé avant tout import d'oto** (`proteger_stdout`, premier geste de
`main`) : le vrai stdout est gardé sur un descripteur PRIVÉ, puis le descripteur 1 est
renvoyé vers stderr. Un `print` ou un journal émis par l'import d'`oto_mcp` ou par une
bibliothèque part donc sur stderr, jamais dans le tuyau : seul le JSON s'écrit sur le
descripteur privé. Le test de terminal porte sur ce descripteur.

Le récapitulatif final (`JSON écrit : N société(s)`) n'est imprimé sur stderr qu'APRÈS
l'écriture réussie du JSON : sa présence dit que le tuyau a été servi.

**Aucune valeur dans une trace.** Une exception levée pendant la lecture est réduite
à son type ; sa chaîne (qui pourrait recopier un fragment déchiffré) ne s'affiche pas,
et `main` n'imprime jamais de pile.

`--compter` ne sort RIEN sur stdout et accepte un terminal : il fait toutes les
lectures et toutes les vérifications, déchiffrement compris, puis n'écrit sur stderr
que le nombre de lignes, les exclues, et chaque `account` en face de son nom court.
C'est lui qu'on lance d'abord.

Le connecteur est figé (`payfit`) : le script ne sert à rien d'autre. Lecture seule.

    deploy/lanceur_secrets.py --script scripts/exporter_cles_payfit.py \\
        --org <id> --equipe <id> --compter
    deploy/lanceur_secrets.py --script scripts/exporter_cles_payfit.py \\
        --org <id> --equipe <id> | <commande qui lit stdin>
    deploy/lanceur_secrets.py --script scripts/exporter_cles_payfit.py \\
        --org <id> --equipe <id> --membre <sub> --compter
    deploy/lanceur_secrets.py --script scripts/exporter_cles_payfit.py \\
        --org <id> --equipe <id> --membre <sub> | <commande qui lit stdin>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from typing import Optional, TextIO

CONNECTEUR = "payfit"
LONGUEUR_MIN = 20
MOTIF_NOM = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class Refus(Exception):
    """Une anomalie : rien ne sort sur stdout. Le message ne porte jamais de valeur."""


@dataclass(frozen=True)
class Ligne:
    account: str
    meta: dict


def nom_court(brut: str) -> str:
    """`meta.label` ou `account` → nom court `^[a-z0-9][a-z0-9-]*$`, ou `Refus`."""
    decompose = unicodedata.normalize("NFKD", brut or "")
    sans_accent = "".join(c for c in decompose if not unicodedata.combining(c))
    nom = re.sub(r"[^a-z0-9]+", "-", sans_accent.lower()).strip("-")
    if not MOTIF_NOM.match(nom):
        raise Refus(f"nom court vide ou invalide pour le libellé {brut!r}")
    return nom


# --- Lectures (une fonction chacune : les tests les remplacent) ----------------------

def lire_equipe(equipe: int) -> Optional[dict]:
    from oto_mcp import group_store
    return group_store.get_group(equipe)


def est_membre(sub: str, org: int) -> bool:
    from oto_mcp import roles
    return roles.is_org_member(sub, org)


def entite_membre(org: int, sub: str) -> tuple[str, str]:
    """`(entity_type, entity_id)` des clés personnelles de `sub` dans `org`."""
    from oto_mcp import credentials_store as cs
    return cs.MEMBER, cs.member_id(org, sub)


def lire_lignes(entite: tuple[str, str]) -> list[Ligne]:
    """Les lignes PayFit d'une entité du coffre, SANS leur secret (compte et meta)."""
    from oto_mcp.db import _connect
    with _connect() as conn:
        rows = conn.execute(
            "SELECT account, meta FROM connector_credentials "
            "WHERE entity_type = %s AND entity_id = %s AND connector = %s "
            "ORDER BY account",
            (entite[0], entite[1], CONNECTEUR),
        ).fetchall()
    return [Ligne(account=r["account"] or "", meta=r["meta"] or {}) for r in rows]


def lire_prets(equipe: int, sub: str) -> set[str]:
    """Les comptes PayFit que `sub` prête VIVANTS à l'équipe — la lecture même qui
    les sert à l'équipe (`group_store.lent_instances`), restreinte à ce prêteur."""
    from oto_mcp import group_store
    return {i["account"] for i in group_store.lent_instances(equipe, CONNECTEUR)
            if i["lender"] == sub}


def lire_cle(entite: tuple[str, str], account: str) -> str:
    """La clé en clair d'une ligne, par le coffre. Toute erreur est réduite à son type."""
    from oto_mcp import credentials_store as cs
    try:
        lue = cs.get_credential_with_meta(entite[0], entite[1], CONNECTEUR, account)
        if lue is None:
            raise Refus(f"compte {account!r} : la ligne a disparu pendant la lecture")
        champs = cs.unpack_secret(CONNECTEUR, lue["secret"])
    except Refus:
        raise
    except Exception as e:  # noqa: BLE001 — réduite à son type : jamais sa chaîne
        raise Refus(f"compte {account!r} : clé illisible ({type(e).__name__})") from None
    if len(champs) != 1:
        raise Refus(f"compte {account!r} : {len(champs)} champs, un seul attendu")
    (cle,) = champs.values()
    if not isinstance(cle, str):
        raise Refus(f"compte {account!r} : la clé n'est pas une chaîne")
    return cle


# --- Le cœur ----------------------------------------------------------------------

def collecter(org: int, equipe: int, err: TextIO,
              membre: Optional[str] = None) -> tuple[list[dict], str]:
    """Lit et valide TOUT ; rend la liste à écrire et son récapitulatif, ou lève
    `Refus` sans rien rendre. `membre` (un `sub`) : mode membre, sinon mode équipe."""
    groupe = lire_equipe(equipe)
    if groupe is None:
        raise Refus(f"l'équipe {equipe} n'existe pas")
    if int(groupe["org_id"]) != org:
        raise Refus(f"l'équipe {equipe} n'appartient pas à l'org {org}")

    partagees: Optional[set[str]] = None
    if membre is None:
        entite = ("group", str(equipe))
        lignes = lire_lignes(entite)
        if not lignes:
            raise Refus(f"aucune clé {CONNECTEUR} dans l'équipe {equipe}")
    else:
        if not membre or not est_membre(membre, org):
            raise Refus(f"la personne n'est pas membre de l'org {org}")
        entite = entite_membre(org, membre)
        lignes = lire_lignes(entite)
        if not lignes:
            raise Refus(f"aucune clé {CONNECTEUR} chez ce membre dans l'org {org}")
        partagees = lire_prets(equipe, membre)

    sortie: list[dict] = []
    vus: dict[str, str] = {}
    exclues = 0
    for ligne in lignes:
        if ligne.meta.get("suspended"):
            # Signalée par son seul compte : un libellé invalide sur une ligne exclue
            # ne doit rien bloquer.
            exclues += 1
            print(f"exclue (suspendue) : compte {ligne.account!r}", file=err)
            continue
        if partagees is not None and ligne.account not in partagees:
            exclues += 1
            print(f"exclue (non prêtée à l'équipe {equipe}) : compte {ligne.account!r}",
                  file=err)
            continue
        nom = nom_court(ligne.meta.get("label") or ligne.account)
        if nom in vus:
            raise Refus(f"nom court {nom!r} en double : comptes {vus[nom]!r} et "
                        f"{ligne.account!r}")
        vus[nom] = ligne.account
        cle = lire_cle(entite, ligne.account)
        if len(cle) < LONGUEUR_MIN:
            raise Refus(f"compte {ligne.account!r} : clé de {len(cle)} caractères, "
                        f"{LONGUEUR_MIN} au moins")
        print(f"compte {ligne.account!r} → {nom}", file=err)
        sortie.append({"societe": nom, "cle": cle})

    if not sortie:
        raise Refus(f"aucune ligne retenue : {exclues} exclue(s) sur {len(lignes)}")
    return sortie, (f"{len(lignes)} ligne(s) lue(s), {len(sortie)} retenue(s), "
                    f"{exclues} exclue(s)")


def executer(org: int, equipe: int, compter: bool,
             out: TextIO = sys.stdout, err: TextIO = sys.stderr,
             membre: Optional[str] = None) -> int:
    if not compter and out.isatty():
        print("REFUS — la sortie est un terminal : elle ne s'écrit que dans un tuyau "
              "(ou --compter)", file=err)
        return 2
    try:
        sortie, recap = collecter(org, equipe, err, membre)
    except Refus as refus:
        print(f"REFUS — {refus} ; rien n'est sorti", file=err)
        return 1
    if compter:
        print(f"{recap} — --compter : aucune clé écrite", file=err)
        return 0
    out.write(json.dumps(sortie, ensure_ascii=False, separators=(",", ":")))
    out.flush()
    print(f"{recap} — JSON écrit : {len(sortie)} société(s)", file=err)
    return 0


def proteger_stdout() -> TextIO:
    """Garde le vrai stdout sur un descripteur privé et renvoie le descripteur 1 vers
    stderr. À appeler AVANT tout import d'oto : tout ce qui écrirait ensuite sur
    stdout (print, journal, bibliothèque) part sur stderr, jamais dans le tuyau."""
    sys.stdout.flush()
    prive = os.dup(1)
    os.dup2(2, 1)
    return os.fdopen(prive, "w", encoding="utf-8", closefd=True)


def main(argv: Optional[list] = None, canal: Optional[TextIO] = None) -> int:
    """`canal` : le descripteur où écrire le JSON ; par défaut, le vrai stdout, protégé
    par `proteger_stdout` avant toute autre chose."""
    if canal is None:
        canal = proteger_stdout()
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--org", type=int, required=True, help="org qui possède l'équipe")
    p.add_argument("--equipe", type=int, required=True,
                   help="équipe qui porte les clés, ou à qui le membre les prête")
    p.add_argument("--membre", metavar="SUB",
                   help="lit les clés personnelles de ce membre de l'org prêtées à "
                        "l'équipe, au lieu des clés de l'équipe")
    p.add_argument("--compter", action="store_true",
                   help="lit et vérifie tout, n'écrit que des comptes sur stderr")
    a = p.parse_args(argv)
    try:
        return executer(a.org, a.equipe, a.compter, out=canal, membre=a.membre)
    except Exception as e:  # noqa: SILENT — jamais de pile : elle pourrait porter une valeur ; le type seul sort
        print(f"ERREUR — {type(e).__name__} ; rien n'est sorti", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
