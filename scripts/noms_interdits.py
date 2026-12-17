#!/usr/bin/env python3
"""Contrôle `noms-interdits` : aucun nom de la liste privée n'entre dans ce dépôt public.

La liste vit dans le secret de dépôt `NOMS_INTERDITS` (un nom par ligne), jamais dans
le code : un dépôt public qui écrirait la liste de ce qu'il ne doit pas nommer la
publierait. Le workflow `.github/workflows/noms-interdits.yml` appelle ce script sur :

- le titre et le corps d'une PR ou d'une issue (lus dans l'événement, `--evenement`) ;
- les messages des commits d'une PR (`--commits`, lignes JSON de l'API) ;
- les lignes AJOUTÉES du diff d'une PR (`--diff`, diff unifié de l'API), et les chemins
  des fichiers ajoutés ou renommés.

Comparaison insensible à la casse et aux accents, sur des mots entiers : le texte et les
noms sont réduits à des mots en minuscules sans accent, `-`, `_`, `.`, `/` et une
transition camelCase séparent deux mots. « Globex » est trouvé dans `globex_api`,
`app.globex.io` ou `GlobexClient`, pas dans `globexcorp` (une forme collée se déclare
dans la liste comme un nom de plus).

LA SORTIE NE DIVULGUE RIEN : elle dit OÙ (titre, corps ligne N, commit <sha court>,
fichier:ligne), jamais QUOI — ni le nom, ni la ligne fautive, ni le rang du nom dans la
liste. Un chemin de fichier qui contient lui-même un nom est désigné par son rang dans le
diff.

Codes de sortie : 0 rien trouvé, 1 un nom trouvé, 2 liste absente ou vide (le contrôle
n'a rien jugé : jamais vert).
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


def dans_diff(diff: str, noms: list[str]) -> Iterator[Constat]:
    """Lignes ajoutées et chemins nouveaux d'un diff unifié, sans rien en citer.

    Les compteurs du hunk (`@@ -a,b +c,d @@`) disent où il finit : une ligne AJOUTÉE qui
    commence par `++ ` s'écrit `+++ …` et ne doit pas passer pour un en-tête de fichier."""
    fichier: str | None = None
    rang = 0
    ligne_neuve = ancien = neuf = 0
    for ligne in diff.splitlines():
        if ancien > 0 or neuf > 0:  # dans un hunk
            if ligne.startswith("\\"):
                continue
            marque = ligne[:1]
            if marque == "+":
                if fichier is not None and contient(ligne[1:], noms):
                    yield Constat(f"{fichier}:{ligne_neuve}")
                ligne_neuve += 1
                neuf -= 1
            elif marque == "-":
                ancien -= 1
            else:  # contexte (` …`, ou ligne vide d'un diff rogné)
                ligne_neuve += 1
                ancien -= 1
                neuf -= 1
            continue
        if ligne.startswith("diff --git "):
            rang += 1
            fichier = None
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
        else:
            continue
        if nouveau.strip() == "/dev/null":
            fichier = None
        elif contient(_chemin(nouveau, prefixe), noms):
            fichier = f"fichier n° {rang} du diff"
            yield Constat(f"chemin du {fichier}")
        else:
            fichier = _chemin(nouveau, prefixe)


def _echapper(message: str) -> str:
    """Échappement des commandes de workflow : un chemin ne doit pas en fabriquer."""
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--evenement", help="fichier JSON de l'événement GitHub")
    parser.add_argument("--commits", help="fichier : une ligne JSON par commit de la PR")
    parser.add_argument("--diff", help="fichier : diff unifié de la PR")
    args = parser.parse_args(argv)

    try:
        noms = lire_noms(os.environ.get(VARIABLE))
    except ValueError as e:
        print(f"::error title=noms-interdits::{e} : le contrôle n'a rien jugé.")
        return NON_JUGE

    constats: list[Constat] = []
    if args.evenement:
        with open(args.evenement, encoding="utf-8") as f:
            constats += dans_evenement(json.load(f), noms)
    if args.commits:
        with open(args.commits, encoding="utf-8") as f:
            constats += dans_commits(f, noms)
    if args.diff:
        with open(args.diff, encoding="utf-8", errors="replace") as f:
            constats += dans_diff(f.read(), noms)

    for c in dict.fromkeys(constats):
        print(f"::error title=noms-interdits::Nom interdit dans : {_echapper(c.lieu)}")
    if constats:
        print(f"{len(constats)} emplacement(s) à reformuler sans nom de client, de "
              "partenaire ni de personne (le nom n'est jamais cité ici).")
        return TROUVE
    print("Aucun nom interdit.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
