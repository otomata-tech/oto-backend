#!/usr/bin/env python3
"""Contrôle `noms-interdits` : aucun nom de la liste privée n'entre dans ce dépôt public.

La liste vit dans le secret de dépôt `NOMS_INTERDITS` (un nom par ligne), jamais dans
le code : un dépôt public qui écrirait la liste de ce qu'il ne doit pas nommer la
publierait. Le workflow `.github/workflows/noms-interdits.yml` appelle ce script sur :

- le titre et le corps d'une PR ou d'une issue (lus dans l'événement, `--evenement`) ;
- les messages des commits d'une PR (`--commits`, lignes JSON de l'API) ;
- le diff d'une PR (`--diff`, diff unifié de l'API) : lignes ajoutées et de contexte,
  chemins neufs, tout reste ; seules les lignes retirées et l'ancien côté des en-têtes
  sont ignorés.

Comparaison insensible à la casse et aux accents, sur des mots entiers : le texte et les
noms sont réduits à des mots en minuscules sans accent, `-`, `_`, `.`, `/` et une
transition camelCase séparent deux mots. « Globex » est trouvé dans `globex_api`,
`app.globex.io` ou `GlobexClient`, pas dans `globexcorp` (une forme collée se déclare
dans la liste comme un nom de plus).

LA SORTIE NE DIVULGUE RIEN : elle dit OÙ (titre, corps ligne N, commit <sha court>,
fichier:ligne), jamais QUOI — ni le nom, ni la ligne fautive, ni le rang du nom dans la
liste. Un chemin de fichier qui contient lui-même un nom est désigné par son rang dans le
diff.

Les journaux d'un dépôt public sont publics : pour un auteur hors de l'équipe
(`author_association`), une issue n'est pas vérifiée et une PR ne reçoit qu'un verdict,
sans lieu (cf. `main`), pour que personne ne puisse essayer des noms et lire où ça
échoue.

Codes de sortie : 0 rien trouvé, 1 un nom trouvé, 2 rien jugé (liste absente ou vide,
diff incohérent) : jamais vert.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from typing import Iterable, Iterator, NamedTuple

VARIABLE = "NOMS_INTERDITS"
TROUVE = 1
NON_JUGE = 2
CONFIANCE = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SEPARATEURS = re.compile(r"[^0-9a-z]+")
_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def normaliser(texte: str) -> str:
    """Mots en minuscules, sans accent, séparés et encadrés d'une espace."""
    sans_accent = "".join(c for c in unicodedata.normalize("NFKD", texte)
                          if not unicodedata.combining(c))
    mots = _SEPARATEURS.sub(" ", _CAMEL.sub(" ", sans_accent).casefold()).strip()
    return f" {mots} " if mots else ""


def lire_noms(brut: str | None) -> list[str]:
    """Un nom par ligne ; lignes vides ignorées. Liste vide ⇒ `ValueError`."""
    noms = [n for n in (normaliser(l) for l in (brut or "").splitlines()) if n]
    if not noms:
        raise ValueError(f"{VARIABLE} absent")
    return noms


def contient(texte: str, noms: list[str]) -> bool:
    norme = normaliser(texte)
    return bool(norme) and any(nom in norme for nom in noms)


class Constat(NamedTuple):
    lieu: str


def dans_texte(lieu: str, texte: str | None, noms: list[str]) -> Iterator[Constat]:
    for n, ligne in enumerate((texte or "").splitlines(), 1):
        if contient(ligne, noms):
            yield Constat(f"{lieu}, ligne {n}")


def dans_evenement(evenement: dict, noms: list[str]) -> Iterator[Constat]:
    """Titre et corps de la PR ou de l'issue de l'événement GitHub."""
    objet = evenement.get("pull_request") or evenement.get("issue")
    if objet is None:
        raise ValueError("événement sans pull_request ni issue")
    if contient(objet.get("title") or "", noms):
        yield Constat("titre")
    yield from dans_texte("corps", objet.get("body"), noms)


def dans_commits(lignes_json: Iterable[str], noms: list[str]) -> Iterator[Constat]:
    """Une ligne JSON par commit (`gh api …/pulls/N/commits --jq '.[]'`)."""
    for ligne in lignes_json:
        if not ligne.strip():
            continue
        commit = json.loads(ligne)
        message = commit["commit"]["message"]
        if contient(message, noms):
            yield Constat(f"message du commit {commit['sha'][:7]}")


def _chemin(brut: str, prefixe: bool) -> str:
    brut = brut.strip()
    if brut.startswith('"') and brut.endswith('"'):
        brut = brut[1:-1]
    return brut[2:] if prefixe and brut[:2] in ("a/", "b/") else brut


class DiffIncoherent(ValueError):
    """Le diff ne se lit pas comme annoncé : le contrôle refuse de conclure."""


def _lignes(diff: str) -> list[str]:
    """Découpe sur `\\n` SEULEMENT. `str.splitlines()` coupe aussi sur `\\r`, `\\x0b`,
    `\\x0c`, `\\x1c`-`\\x1e`, `\\x85`, `\\u2028`, `\\u2029` : une ligne ajoutée qui en
    porte un deviendrait deux lignes, les compteurs du hunk se décaleraient, et la
    suivante pourrait passer pour un en-tête. Seul un `\\r` FINAL est retiré."""
    lignes = diff.split("\n")
    if lignes and lignes[-1] == "":
        lignes.pop()
    return [l[:-1] if l.endswith("\r") else l for l in lignes]


def _chemin_du_diff_git(reste: str) -> str | None:
    """`a/P b/P` (même chemin des deux côtés) → P ; sinon None (renommage, chemin
    cité : le côté neuf se lit alors sur `rename to`, `copy to` ou `+++`)."""
    n = (len(reste) - 5) // 2
    p = reste[2:2 + n]
    return p if n > 0 and reste == f"a/{p} b/{p}" else None


# En-têtes qui ne décrivent que l'ANCIEN côté ou des métadonnées : un nom qu'on retire
# d'un chemin ne doit pas faire échouer la PR qui le retire.
_EN_TETES_ANCIENS = ("--- ", "rename from ", "copy from ", "index ", "old mode ",
                     "new mode ", "deleted file mode ", "new file mode ",
                     "similarity index ", "dissimilarity index ", "Binary files ")


def dans_diff(diff: str, noms: list[str]) -> Iterator[Constat]:
    """Lignes ajoutées ET de contexte, chemins neufs et tout reste d'un diff unifié, sans
    rien en citer. Seules les lignes retirées et l'ancien côté des en-têtes sont ignorés.

    Les compteurs du hunk (`@@ -a,b +c,d @@`) disent où il finit : une ligne AJOUTÉE qui
    commence par `++ ` s'écrit `+++ …` et ne doit pas passer pour un en-tête de fichier.
    Un compteur qui passe sous zéro, ou qui n'est pas retombé à zéro au `diff --git`
    suivant ou en fin d'entrée, lève `DiffIncoherent` : on ne conclut pas sur un diff
    qu'on ne lit pas comme il se décrit."""
    fichier: str | None = None
    rang = 0
    ligne_neuve = ancien = neuf = 0

    def lieu_du_chemin(chemin: str) -> Iterator[Constat]:
        nonlocal fichier
        anonyme = f"fichier n° {rang} du diff"
        if fichier == anonyme:  # déjà signalé par un en-tête précédent
            return
        if contient(chemin, noms):
            fichier = anonyme
            yield Constat(f"chemin du {fichier}")
        else:
            fichier = chemin

    for ligne in _lignes(diff):
        if ancien > 0 or neuf > 0:  # dans un hunk
            if ligne.startswith("\\"):  # « \ No newline at end of file »
                continue
            if ligne.startswith("diff --git "):
                raise DiffIncoherent(f"hunk inachevé (fichier n° {rang} du diff)")
            marque = ligne[:1]
            if marque == "-":
                ancien -= 1
            else:
                if contient(ligne[1:] if marque in "+ " else ligne, noms):
                    yield Constat(f"{fichier or f'fichier n° {rang} du diff'}:{ligne_neuve}")
                ligne_neuve += 1
                neuf -= 1
                if marque != "+":  # contexte (` …`), ligne vide ou tout reste
                    ancien -= 1
            if ancien < 0 or neuf < 0:
                raise DiffIncoherent(f"compteurs du hunk dépassés (fichier n° {rang} du diff)")
            continue
        if ligne.startswith("diff --git "):
            rang += 1
            fichier = None
            chemin = _chemin_du_diff_git(ligne[len("diff --git "):])
            if chemin is not None:
                yield from lieu_du_chemin(chemin)
            continue
        m = _HUNK.match(ligne)
        if m:
            ligne_neuve = int(m.group(2))
            ancien = int(m.group(1)) if m.group(1) is not None else 1
            neuf = int(m.group(3)) if m.group(3) is not None else 1
            continue
        if ligne.startswith("+++ "):
            nouveau, prefixe = ligne[4:], True
        elif ligne.startswith(("rename to ", "copy to ")):
            nouveau, prefixe = ligne.split(" to ", 1)[1], False
        elif ligne.startswith(_EN_TETES_ANCIENS):
            continue
        else:  # tout reste, hors hunk : vérifié aussi
            if contient(ligne, noms):
                yield Constat(f"en-tête du fichier n° {rang} du diff")
            continue
        if nouveau.strip() != "/dev/null":
            yield from lieu_du_chemin(_chemin(nouveau, prefixe))
    if ancien != 0 or neuf != 0:
        raise DiffIncoherent(f"diff tronqué (fichier n° {rang} du diff)")


def _echapper(message: str) -> str:
    """Échappement des commandes de workflow : un chemin ne doit pas en fabriquer."""
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def auteur_de_confiance(evenement: dict) -> bool:
    """L'auteur de la PR ou de l'issue est-il de l'équipe ? (`author_association`)"""
    objet = evenement.get("pull_request") or evenement.get("issue") or {}
    return objet.get("author_association") in CONFIANCE


def main(argv: list[str] | None = None) -> int:
    """Les journaux d'Actions d'un dépôt public sont PUBLICS : la sortie ne doit pas
    servir d'oracle à qui essaierait des noms. D'où trois régimes, selon l'auteur
    (`author_association` de l'événement ; sans événement, pas de confiance) :

    - issue d'un auteur hors de l'équipe : rien n'est vérifié (le risque visé, ce sont
      nos propres textes) ;
    - PR d'un auteur hors de l'équipe : un seul verdict, sans lieu ni ligne ;
    - auteur de l'équipe : le détail des lieux, jamais le nom."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--evenement", help="fichier JSON de l'événement GitHub")
    parser.add_argument("--commits", help="fichier : une ligne JSON par commit de la PR")
    parser.add_argument("--diff", help="fichier : diff unifié de la PR")
    args = parser.parse_args(argv)

    evenement: dict = {}
    if args.evenement:
        with open(args.evenement, encoding="utf-8") as f:
            evenement = json.load(f)
    confiance = auteur_de_confiance(evenement)
    if "issue" in evenement and not confiance:
        print("Issue d'un auteur hors de l'équipe : non vérifiée.")
        return 0

    try:
        noms = lire_noms(os.environ.get(VARIABLE))
    except ValueError as e:
        print(f"::error title=noms-interdits::{e} : le contrôle n'a rien jugé.")
        return NON_JUGE

    constats: list[Constat] = []
    try:
        if evenement:
            constats += dans_evenement(evenement, noms)
        if args.commits:
            with open(args.commits, encoding="utf-8") as f:
                constats += dans_commits(f, noms)
        if args.diff:
            # `newline=""` : aucune traduction des fins de ligne, `dans_diff` découpe seul.
            with open(args.diff, encoding="utf-8", errors="replace", newline="") as f:
                constats += dans_diff(f.read(), noms)
    except DiffIncoherent as e:
        print(f"::error title=noms-interdits::{e} : le contrôle n'a rien jugé.")
        return NON_JUGE

    if not constats:
        print("Aucun nom interdit.")
        return 0
    if not confiance:
        print("::error title=noms-interdits::Un nom interdit figure dans cette PR.")
        return TROUVE
    for c in dict.fromkeys(constats):
        print(f"::error title=noms-interdits::Nom interdit dans : {_echapper(c.lieu)}")
    print(f"{len(constats)} emplacement(s) à reformuler sans nom de client, de "
          "partenaire ni de personne (le nom n'est jamais cité ici).")
    return TROUVE


if __name__ == "__main__":
    sys.exit(main())
