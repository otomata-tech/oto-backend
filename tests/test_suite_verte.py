"""Rien ne se déploie sans la suite complète verte sur le commit EXACT du tag.

Deux moitiés : `scripts/suite_verte.py` ne prend pour preuve qu'un vrai passage complet, et
`deploy.yml` ne déploie que sur cette preuve ou sur la suite qu'il vient de jouer. Le piège
central : une sélection de volets et la suite complète donnent des runs identiques vus de loin
(mêmes jobs, même vert). Seule l'étape « Durées mesurées par fichier » les distingue.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
SHA = "40227af8eaba5fa47daa85265d96b01178c47bd3"
AUTRE = "d" * 40
CI = ".github/workflows/ci.yml"
DEPLOY = ".github/workflows/deploy.yml"


@pytest.fixture
def sv(monkeypatch):
    monkeypatch.syspath_prepend(str(RACINE / "scripts"))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "jeton-de-test")
    return importlib.import_module("suite_verte")


def run(rid=7, **champs):
    return {"id": rid, "path": CI, "event": "push", "status": "completed", "conclusion": "success",
            "head_sha": SHA, "created_at": "2026-12-28T09:00:00Z", **champs}


def jobs(test="success", verdict="success", etape="success"):
    return [
        {"name": "selection", "conclusion": "success", "steps": []},
        {"name": "test", "conclusion": test, "steps": []},
        {"name": "suite / Aucun test perdu", "conclusion": verdict,
         "steps": [{"name": "Durées mesurées par fichier", "conclusion": etape}]},
    ]


# ── Ce qui vaut preuve ───────────────────────────────────────────────────────


@pytest.mark.parametrize("champs", [
    {},
    {"event": "workflow_dispatch", "head_branch": "une-branche"},
    {"path": DEPLOY, "head_branch": "v1.2.3"},
])
def test_un_passage_complet_du_commit_exact_est_trouve(sv, champs):
    assert sv.trouver(SHA, [run(**champs)], lambda _: jobs()) == 7


@pytest.mark.parametrize("champs", [
    {"head_sha": AUTRE},
    {"conclusion": "failure"},
    {"conclusion": "cancelled"},
    {"conclusion": "skipped"},
    {"status": "in_progress", "conclusion": None},
    {"status": "in_progress"},
    {"event": "pull_request"},
    {"event": "schedule"},
    {"path": ".github/workflows/cla.yml"},
    {"path": DEPLOY, "event": "workflow_dispatch"},
    {"path": None},
])
def test_un_autre_run_ne_prouve_rien(sv, champs):
    assert sv.trouver(SHA, [run(**champs)], lambda _: jobs()) is None


@pytest.mark.parametrize("liste", [
    jobs(etape="skipped"),  # une sélection de volets, verte
    jobs(etape=None),
    jobs(verdict="failure"),
    jobs(verdict="skipped"),
    jobs(test="failure"),
    jobs(test="skipped"),
    jobs()[:2],
    [jobs()[0], jobs()[2]],
    jobs() + jobs(test="failure")[1:2],
    [*jobs()[:2], {"name": "suite / Aucun test perdu", "conclusion": "success"}],
    [],
])
def test_un_run_vert_sans_la_suite_complete_ne_prouve_rien(sv, liste):
    assert sv.trouver(SHA, [run()], lambda _: liste) is None


def test_un_passage_plus_ancien_suffit(sv):
    runs = [run(1, created_at="2026-12-27T09:00:00Z"), run(2)]
    assert sv.trouver(SHA, runs, lambda rid: jobs() if rid == 1 else jobs(etape="skipped")) == 1


def test_les_noms_lus_sont_ceux_des_workflows(sv):
    """Renommer un job ou l'étape rendrait la recherche muette : toute livraison rejouerait la suite."""
    wfs = {nom: _workflow(nom) for nom in ("ci.yml", "deploy.yml")}
    verdict = _workflow("suite-tests.yml")["jobs"]["verdict"]
    assert sv.JOB_VERDICT == "suite / " + verdict["name"]
    etape = next(s for s in verdict["steps"] if s.get("name") == sv.ETAPE_COMPLETE)
    assert etape["if"] == "success() && inputs.cible == '' && needs.part.result == 'success'"
    for wf in wfs.values():
        assert wf["jobs"]["suite"]["uses"] == "./.github/workflows/suite-tests.yml"
        assert "name" not in wf["jobs"]["suite"] and sv.JOB_TEST in wf["jobs"]
    for chemin, _ in sv.PREUVES:
        assert (RACINE / chemin).is_file()


# ── Ce que rend la commande ──────────────────────────────────────────────────


def _api(reponses):
    def api(chemin, _jeton):
        for debut, reponse in reponses.items():
            if debut in chemin:
                if isinstance(reponse, Exception):
                    raise reponse
                return reponse
        raise AssertionError(chemin)
    return api


@pytest.mark.parametrize("vus, attendu", [([run()], "passage=7\n"), ([], "passage=\n")])
def test_la_commande_rend_le_run_ou_rien(sv, monkeypatch, capsys, vus, attendu):
    monkeypatch.setattr(sv, "_api", _api({"/commits/v1.2.3": {"sha": SHA}, "/jobs": {"jobs": jobs()},
                                          "runs?head_sha=" + SHA: {"workflow_runs": vus}}))
    assert sv.main(["x", "v1.2.3"]) == 0
    assert capsys.readouterr().out == attendu


@pytest.mark.parametrize("panne", ["/commits/", "runs?", "/jobs"])
@pytest.mark.parametrize("reponse", [None, [], {}, {"message": "Not Found"}, "injugeable"])
def test_une_reponse_illisible_est_un_refus_jamais_une_absence(sv, monkeypatch, capsys, panne, reponse):
    if reponse == "injugeable":
        reponse = sv.Injugeable("HTTP 502")
    bonnes = {"/commits/": {"sha": SHA}, "/jobs": {"jobs": jobs()}, "runs?": {"workflow_runs": [run()]}}
    monkeypatch.setattr(sv, "_api", _api({**bonnes, panne: reponse}))
    assert sv.main(["x", "v1.2.3"]) == 2
    sortie = capsys.readouterr()
    assert sortie.out == "" and "sans_garde_tronc" in sortie.err


def test_sans_jeton_ou_sans_ref_c_est_un_refus(sv, monkeypatch, capsys):
    assert sv.main(["x", ""]) == 2
    monkeypatch.delenv("GITHUB_TOKEN")
    assert sv.main(["x", "v1.2.3"]) == 2
    assert capsys.readouterr().out == ""


# ── Ce que `deploy.yml` en fait ──────────────────────────────────────────────


def _workflow(nom: str) -> dict:
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load((RACINE / ".github" / "workflows" / nom).read_text(encoding="utf-8"))


def _besoins(job: dict) -> list:
    besoins = job.get("needs", [])
    return besoins if isinstance(besoins, list) else [besoins]


def jouer(trouve="", sans_garde=False, **issues) -> dict:
    """Le résultat de chaque job de `deploy.yml`, `if` et `needs` lus dans le fichier. Comme
    GitHub : sans fonction d'état dans son `if`, un job saute dès qu'un ancêtre n'est pas vert."""
    faits: dict[str, dict] = {}
    for nom, job in _workflow("deploy.yml")["jobs"].items():
        ancetres = {a for b in _besoins(job) for a in {b, *faits[b]["ancetres"]}}
        si = str(job.get("if", "success()")).strip().removeprefix("${{").removesuffix("}}").strip()
        etat = re.search(r"\b(always|cancelled|success|failure)\(\)", si)

        def lire(m):
            fait = faits[m[1]]
            return repr(fait["result"] if m[2] == "result" else fait["passage"])

        expression = re.sub(r"needs\.([\w-]+)\.(result|outputs\.passage)", lire, si)
        expression = expression.replace("inputs.sans_garde_tronc != true", str(not sans_garde))
        for motif, valeur in {"!cancelled()": "True", "always()": "True", "&&": " and ", "||": " or ",
                              "success()": str(all(faits[a]["result"] == "success" for a in ancetres))}.items():
            expression = expression.replace(motif, valeur)
        vrai = eval(expression, {"__builtins__": {}})  # noqa: S307 - le fichier du dépôt, réduit à des littéraux
        vrai = vrai and (etat or all(faits[a]["result"] == "success" for a in ancetres))
        resultat = issues.get(nom.replace("-", "_"), "success") if vrai else "skipped"
        if nom == "test" and vrai:
            resultat = _agreger(job, faits)
        faits[nom] = {"result": resultat, "ancetres": ancetres,
                      "passage": trouve if nom == "passage" and resultat == "success" else ""}
    return {nom: fait["result"] for nom, fait in faits.items()}


def _agreger(job: dict, faits: dict) -> str:
    """La première étape de `test`, vraiment jouée par bash."""
    import subprocess

    env = {}
    for cle, valeur in job["steps"][0]["env"].items():
        m = re.fullmatch(r"\$\{\{ needs\.([\w-]+)\.(result|outputs\.passage) \}\}", valeur)
        env[cle] = faits[m[1]]["result" if m[2] == "result" else "passage"]
    env |= {"PATH": "/usr/bin:/bin", "GITHUB_STEP_SUMMARY": "/dev/null"}
    fin = subprocess.run(["bash", "-eo", "pipefail", "-c", job["steps"][0]["run"]], env=env, capture_output=True)
    return "success" if fin.returncode == 0 else "failure"


def test_une_suite_deja_verte_ne_se_rejoue_pas_et_le_deploiement_part():
    fait = jouer(trouve="7")
    assert (fait["suite"], fait["test"], fait["deploy"]) == ("skipped", "success", "success")


def test_une_suite_absente_se_joue_puis_le_deploiement_part():
    fait = jouer()
    assert (fait["suite"], fait["test"], fait["deploy"]) == ("success", "success", "success")


@pytest.mark.parametrize("trouve", ["", "7"])
def test_sans_garde_tronc_ne_cherche_rien_et_rejoue_toujours_la_suite(trouve):
    fait = jouer(trouve=trouve, sans_garde=True)
    assert (fait["passage"], fait["suite"], fait["deploy"]) == ("skipped", "success", "success")
    assert jouer(sans_garde=True, suite="failure")["deploy"] == "skipped"


@pytest.mark.parametrize("cas", [
    {"suite": "failure"},
    {"suite": "cancelled"},
    {"passage": "failure"},
    {"passage": "failure", "trouve": "7"},
    {"passage": "cancelled", "trouve": "7"},
    {"tag": "failure", "trouve": "7"},
    {"syntaxe_plancher": "failure", "trouve": "7"},
])
def test_rien_ne_se_deploie_sans_suite_verte(cas):
    fait = jouer(**cas)
    assert fait["deploy"] == "skipped"
    if "syntaxe_plancher" not in cas:
        assert fait["test"] == "failure"


def test_la_recherche_vient_du_commit_du_workflow_et_peut_lire_les_runs():
    """Un ancien tag ne porte pas le script : extraire son arbre casserait le retour arrière."""
    job = _workflow("deploy.yml")["jobs"]["passage"]
    extraction = next(s for s in job["steps"] if "checkout" in s.get("uses", ""))
    assert "with" not in extraction
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert "secrets." not in str(job)
