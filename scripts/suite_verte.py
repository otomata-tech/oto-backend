#!/usr/bin/env python3
"""La suite COMPLÈTE est-elle déjà verte sur ce commit exact ? Appelé par `deploy.yml`.

Rien ne part en production sans elle. Trouvée, elle ne se rejoue pas au tag ; absente,
`deploy.yml` la joue avant de déployer ; illisible, il refuse.

CE QUI VAUT PREUVE, sur le sha exact, dans un run terminé en `success` :

1. un run de `ci.yml` poussé sur `main`, ou lancé à la main sur n'importe quelle branche ; ou un
   run de `deploy.yml` lancé par la poussée du tag. Pas un run de PR : il teste la fusion
   essayée, pas le commit. Pas un `deploy.yml` lancé à la main : son sha est celui de la
   branche d'où on le lance, pas celui du tag qu'il teste ;
2. son job `test` conclut `success` ;
3. son job « suite / Aucun test perdu » conclut `success`, étape « Durées mesurées par fichier »
   comprise. `suite-tests.yml` ne joue cette étape que sur la suite complète, verte et sans test
   perdu : c'est elle qui distingue la suite complète d'une sélection de volets, tout aussi verte.

Un run annulé, en cours, rouge, un job sauté : ne comptent pas.

Sortie : `passage=<id du run>`, ou `passage=` si aucun ne convient (code 0) ; 2 si GitHub n'a
pas répondu lisiblement. Un refus n'est jamais rendu comme une absence.

Usage : suite_verte.py <tag ou sha>   (GITHUB_REPOSITORY, GITHUB_TOKEN)
"""

from __future__ import annotations

import os
import re
import sys

from garde_tronc_vert import CODE_INJUGEABLE, Injugeable, _api

PREUVES = {
    (".github/workflows/ci.yml", "push"),
    (".github/workflows/ci.yml", "workflow_dispatch"),
    (".github/workflows/deploy.yml", "push"),
}
JOB_TEST = "test"
JOB_VERDICT = "suite / Aucun test perdu"
ETAPE_COMPLETE = "Durées mesurées par fichier"

_SHA = re.compile(r"^[0-9a-f]{40}$")


def _seul(elements: list, nom: str) -> dict:
    """L'élément de ce nom s'il est seul à le porter ; deux homonymes ne prouvent rien."""
    trouves = [e for e in elements if e.get("name") == nom]
    return trouves[0] if len(trouves) == 1 else {}


def suite_complete(jobs: list) -> bool:
    verdict = _seul(jobs, JOB_VERDICT)
    return all(
        element.get("conclusion") == "success"
        for element in (_seul(jobs, JOB_TEST), verdict, _seul(verdict.get("steps") or [], ETAPE_COMPLETE))
    )


def trouver(sha: str, runs: list, jobs_de) -> int | None:
    """Le run le plus récent qui prouve la suite complète de CE commit. Pure de ses entrées."""
    for run in sorted(runs, key=lambda r: r.get("created_at") or "", reverse=True):
        if (
            run.get("head_sha") == sha
            and (run.get("path"), run.get("event")) in PREUVES
            and run.get("status") == "completed"
            and run.get("conclusion") == "success"
            and suite_complete(jobs_de(run["id"]))
        ):
            return run["id"]
    return None


def _liste(chemin: str, cle: str, jeton: str) -> list:
    reponse = _api(chemin, jeton)
    if not isinstance(reponse, dict) or not isinstance(reponse.get(cle), list):
        raise Injugeable("GET {} : réponse sans « {} »".format(chemin, cle))
    return reponse[cle]


def main(argv: list) -> int:
    ref = (argv[1] if len(argv) > 1 else "").strip()
    depot = os.environ.get("GITHUB_REPOSITORY", "").strip()
    jeton = os.environ.get("GITHUB_TOKEN", "").strip()
    try:
        if not ref or not depot or not jeton:
            raise Injugeable("il manque la ref, le dépôt ou le jeton")
        base = "/repos/{}".format(depot)
        commit = _api("{}/commits/{}".format(base, ref), jeton)
        sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not _SHA.match(sha):
            raise Injugeable("{} ne se résout sur aucun commit".format(ref))
        runs = _liste("{}/actions/runs?head_sha={}&per_page=100".format(base, sha), "workflow_runs", jeton)
        passage = trouver(sha, runs, lambda rid: _liste("{}/actions/runs/{}/jobs?per_page=100".format(base, rid), "jobs", jeton))
    except Injugeable as erreur:
        print(
            "::error title=Suite complète injugeable::{} Rien ne se déploie. Relancer ce job ; si GitHub ne "
            "répond toujours pas, « Deploy prod » à la main avec sans_garde_tronc rejoue la suite sans rien "
            "chercher.".format(erreur),
            file=sys.stderr,
        )
        return CODE_INJUGEABLE

    if passage is None:
        print("Aucune suite complète verte sur {} : elle se joue avant de déployer.".format(sha), file=sys.stderr)
        print("passage=")
    else:
        print("Suite complète verte sur {} : https://github.com/{}/actions/runs/{}".format(sha, depot, passage), file=sys.stderr)
        print("passage={}".format(passage))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
