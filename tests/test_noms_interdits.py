"""Le contrôle `noms-interdits` trouve un nom de la liste privée et ne le DIT jamais.

`scripts/noms_interdits.py` lit la liste dans le secret `NOMS_INTERDITS` ; ces tests
n'emploient que des noms inventés (« Acmé », « globex », « Initech Labs »).
"""
from __future__ import annotations

import importlib.util
import json
import pathlib

import pytest

_RACINE = pathlib.Path(__file__).resolve().parents[1]
_CHEMIN = _RACINE / "scripts" / "noms_interdits.py"
_spec = importlib.util.spec_from_file_location("noms_interdits", _CHEMIN)
ni = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ni)

LISTE = "Acmé\n\n  globex  \nInitech Labs\n"
NOMS = ni.lire_noms(LISTE)
_FRAGMENTS_DU_SECRET = ("acme", "acmé", "globex", "initech")


# --- casse, accents, mots entiers -----------------------------------------------

@pytest.mark.parametrize("texte", [
    "Un retour d'ACME ce matin",          # casse
    "le client acme",                      # sans accent alors que la liste en porte un
    "Acmè et Âcme",                        # accents ailleurs
    "voir globex_api.py",                  # snake_case
    "https://app.globex.io/org/1",         # domaine
    "client globex-preprod",               # tiret
    "GlobexClient()",                      # camelCase
    "INITECH LABS et les autres",          # nom en deux mots
    "initech-labs",                        # deux mots joints par un tiret
])
def test_un_nom_est_trouve_quelle_que_soit_sa_forme(texte):
    assert ni.contient(texte, NOMS)


@pytest.mark.parametrize("texte", [
    "globexcorp",            # mot inclus dans un autre
    "acmeologie",
    "megaglobex",
    "Initech seul",          # un nom en deux mots exige les deux
    "Labs initech",          # ... dans l'ordre
    "rien à signaler",
    "",
])
def test_un_mot_qui_en_contient_un_autre_ne_suffit_pas(texte):
    assert not ni.contient(texte, NOMS)


def test_la_liste_ignore_les_lignes_vides_et_les_espaces():
    assert NOMS == [" acme ", " globex ", " initech labs "]


@pytest.mark.parametrize("brut", [None, "", "\n  \n"])
def test_une_liste_absente_ou_vide_est_refusee(brut):
    with pytest.raises(ValueError, match="NOMS_INTERDITS absent"):
        ni.lire_noms(brut)


# --- les endroits ------------------------------------------------------------------

def test_titre_et_corps_d_une_pr_ou_d_une_issue():
    pr = {"pull_request": {"title": "Pour Globex", "body": "ok\n\nvu avec acmé\n"}}
    assert [c.lieu for c in ni.dans_evenement(pr, NOMS)] == ["titre", "corps, ligne 3"]
    issue = {"issue": {"title": "Panne", "body": None}}
    assert list(ni.dans_evenement(issue, NOMS)) == []


def test_messages_de_commit():
    lignes = [
        json.dumps({"sha": "a" * 40, "commit": {"message": "fix: rien\n\nCorps neutre"}}),
        "",
        json.dumps({"sha": "b1c2d3e4f5" + "0" * 30, "commit": {"message": "fix\n\nDemandé par Globex"}}),
    ]
    assert [c.lieu for c in ni.dans_commits(lignes, NOMS)] == ["message du commit b1c2d3e"]


DIFF = """\
diff --git a/oto/x.py b/oto/x.py
index 1111111..2222222 100644
--- a/oto/x.py
+++ b/oto/x.py
@@ -10,4 +10,5 @@ def f():
     garde = 1
-    ancien = "acme"
+    neuf = "neutre"
     contexte = 2
+    autre = "globex"
     fin = 3
diff --git a/docs/globex.md b/docs/globex.md
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/docs/globex.md
@@ -0,0 +1,2 @@
+# Titre
+Pour Acme
diff --git a/a.txt b/a.txt
--- a/a.txt
+++ b/a.txt
@@ -1 +1,2 @@
 un
+++ ceci est une ligne ajoutée, pas un en-tête : initech labs
diff --git a/old.txt b/neutre.txt
similarity index 100%
rename from old.txt
rename to neutre.txt
diff --git a/retire.txt b/retire.txt
deleted file mode 100644
--- a/retire.txt
+++ /dev/null
@@ -1 +0,0 @@
-acme
"""


def test_diff_lignes_ajoutees_contexte_et_chemins_neufs_pas_les_lignes_retirees():
    assert [c.lieu for c in ni.dans_diff(DIFF, NOMS)] == [
        "oto/x.py:13",                       # ligne ajoutée, numéro dans le fichier neuf
        "chemin du fichier n° 2 du diff",    # le chemin lui-même porte un nom
        "fichier n° 2 du diff:2",            # ... et n'est donc jamais cité
        "a.txt:2",                           # `+++` DANS un hunk = ligne ajoutée
    ]                                         # lignes retirées et fichier supprimé : rien


# --- ce que dit la sortie : l'endroit, jamais le nom ---------------------------------

_PR_MEMBRE = json.dumps({"pull_request": {"title": "ok", "body": "", "author_association": "MEMBER"}})

def _lancer(tmp_path, monkeypatch, capsys, liste, **fichiers):
    if liste is None:
        monkeypatch.delenv("NOMS_INTERDITS", raising=False)
    else:
        monkeypatch.setenv("NOMS_INTERDITS", liste)
    args = []
    for option, contenu in fichiers.items():
        chemin = tmp_path / option
        chemin.write_text(contenu, encoding="utf-8")
        args += [f"--{option}", str(chemin)]
    code = ni.main(args)
    return code, capsys.readouterr()


def test_la_sortie_dit_ou_jamais_quoi(tmp_path, monkeypatch, capsys):
    evenement = json.dumps({"pull_request": {"title": "Globex", "body": "Avec Acmé\nInitech Labs",
                                             "author_association": "MEMBER"}})
    commits = json.dumps({"sha": "c" * 40, "commit": {"message": "pour GLOBEX"}}) + "\n"
    code, sortie = _lancer(tmp_path, monkeypatch, capsys, LISTE,
                           evenement=evenement, commits=commits, diff=DIFF)
    assert code == ni.TROUVE
    texte = (sortie.out + sortie.err).casefold()
    for fragment in _FRAGMENTS_DU_SECRET:
        assert fragment not in texte, fragment
    erreurs = [l for l in sortie.out.splitlines() if l.startswith("::error")]
    assert "::error title=noms-interdits::Nom interdit dans : titre" in erreurs
    assert "::error title=noms-interdits::Nom interdit dans : corps, ligne 1" in erreurs
    assert "::error title=noms-interdits::Nom interdit dans : message du commit ccccccc" in erreurs
    assert "::error title=noms-interdits::Nom interdit dans : oto/x.py:13" in erreurs
    assert len(erreurs) == 8  # titre, 2 lignes du corps, 1 commit, 4 dans le diff


def test_rien_trouve_sort_vert(tmp_path, monkeypatch, capsys):
    evenement = json.dumps({"issue": {"title": "Panne du coffre", "body": "rien",
                                      "author_association": "OWNER"}})
    code, sortie = _lancer(tmp_path, monkeypatch, capsys, LISTE, evenement=evenement)
    assert code == 0
    assert "::error" not in sortie.out


@pytest.mark.parametrize("liste", [None, "", "\n \n"])
def test_sans_liste_le_controle_echoue_et_le_dit(tmp_path, monkeypatch, capsys, liste):
    evenement = json.dumps({"issue": {"title": "Globex", "body": "",
                                      "author_association": "COLLABORATOR"}})
    code, sortie = _lancer(tmp_path, monkeypatch, capsys, liste, evenement=evenement)
    assert code == ni.NON_JUGE
    assert "NOMS_INTERDITS absent" in sortie.out


def test_un_chemin_ne_fabrique_pas_de_commande_de_workflow(tmp_path, monkeypatch, capsys):
    diff = ("diff --git a/x b/x\n--- a/x\n+++ \"b/x%0A::warning::y\"\n@@ -0,0 +1 @@\n+globex\n")
    code, sortie = _lancer(tmp_path, monkeypatch, capsys, LISTE, diff=diff, evenement=_PR_MEMBRE)
    assert code == ni.TROUVE
    assert "%250A::warning" in sortie.out


# --- auteur hors de l'équipe : pas d'oracle dans des journaux publics -----------------

@pytest.mark.parametrize("association", ["NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", None])
def test_pr_d_un_auteur_hors_equipe_un_seul_verdict_sans_lieu(tmp_path, monkeypatch, capsys, association):
    pr = {"title": "Pour Globex", "body": "x\nAvec Acmé"}
    if association is not None:
        pr["author_association"] = association
    commits = json.dumps({"sha": "c" * 40, "commit": {"message": "pour GLOBEX"}}) + "\n"
    code, sortie = _lancer(tmp_path, monkeypatch, capsys, LISTE,
                           evenement=json.dumps({"pull_request": pr}), commits=commits, diff=DIFF)
    assert code == ni.TROUVE
    assert sortie.out.splitlines() == ["::error title=noms-interdits::Un nom interdit figure dans cette PR."]
    assert sortie.err == ""
    texte = sortie.out.casefold()
    for indice in ("titre", "corps", "ligne", "commit", "ccccccc", "x.py", ":13", "fichier", "emplacement"):
        assert indice not in texte, indice


def test_pr_d_un_auteur_hors_equipe_sans_nom_sort_verte(tmp_path, monkeypatch, capsys):
    evenement = json.dumps({"pull_request": {"title": "ok", "body": "", "author_association": "NONE"}})
    code, sortie = _lancer(tmp_path, monkeypatch, capsys, LISTE, evenement=evenement)
    assert code == 0 and "::error" not in sortie.out


@pytest.mark.parametrize("liste", [LISTE, None])
def test_issue_d_un_auteur_hors_equipe_n_est_pas_verifiee(tmp_path, monkeypatch, capsys, liste):
    evenement = json.dumps({"issue": {"title": "Globex", "body": "Acmé", "author_association": "NONE"}})
    code, sortie = _lancer(tmp_path, monkeypatch, capsys, liste, evenement=evenement)
    assert code == 0
    assert "::error" not in sortie.out and "non vérifiée" in sortie.out


# --- le diff se lit comme il se décrit, ou le contrôle refuse de conclure -------------

_SEPARATEURS_UNICODE = ["\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


@pytest.mark.parametrize("sep", _SEPARATEURS_UNICODE, ids=[f"U+{ord(c):04X}" for c in _SEPARATEURS_UNICODE])
def test_un_separateur_unicode_ne_decale_pas_les_compteurs(tmp_path, monkeypatch, capsys, sep):
    """`splitlines()` couperait la 1re ligne ajoutée en deux : le hunk (2 lignes) finirait
    une ligne trop tôt et la ligne fautive, lue hors hunk comme un en-tête `+++ `, serait
    prise pour un chemin neutre."""
    diff = ("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +1,2 @@\n"
            f"+neutre{sep}suite\n++++ b/neutre globex\n")
    assert [c.lieu for c in ni.dans_diff(diff, NOMS)] == ["x:2"]
    code, sortie = _lancer(tmp_path, monkeypatch, capsys, LISTE, diff=diff, evenement=_PR_MEMBRE)
    assert code == ni.TROUVE
    assert "::error title=noms-interdits::Nom interdit dans : x:2" in sortie.out.splitlines()


def test_un_nom_dans_une_ligne_de_contexte_est_trouve():
    diff = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n globex\n-a\n+b\n"
    assert [c.lieu for c in ni.dans_diff(diff, NOMS)] == ["x:1"]


def test_un_crlf_final_est_retire_sans_decalage():
    diff = "diff --git a/x b/x\r\n--- a/x\r\n+++ b/x\r\n@@ -0,0 +1,2 @@\r\n+a\r\n+globex\r\n"
    assert [c.lieu for c in ni.dans_diff(diff, NOMS)] == ["x:2"]


@pytest.mark.parametrize("diff", [
    # hunk annoncé à 3 lignes, 2 reçues, puis le fichier suivant
    "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +1,3 @@\n+a\n+b\n"
    "diff --git a/y b/y\n--- a/y\n+++ b/y\n@@ -0,0 +1 @@\n+c\n",
    # hunk annoncé à 3 lignes, fin d'entrée après 2
    "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +1,3 @@\n+a\n+b\n",
    # plus de lignes retirées qu'annoncé
    "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,1 +1,1 @@\n-a\n-b\n+c\n",
], ids=["avant-diff-git", "fin-d-entree", "sous-zero"])
def test_des_compteurs_incoherents_font_echouer_ferme(tmp_path, monkeypatch, capsys, diff):
    with pytest.raises(ni.DiffIncoherent):
        list(ni.dans_diff(diff, NOMS))
    code, sortie = _lancer(tmp_path, monkeypatch, capsys, LISTE, diff=diff, evenement=_PR_MEMBRE)
    assert code == ni.NON_JUGE
    assert "le contrôle n'a rien jugé" in sortie.out


# --- le workflow : secrets, permissions, aucun code de la PR -------------------------

def _workflow():
    import yaml
    return yaml.safe_load((_RACINE / ".github" / "workflows" / "noms-interdits.yml").read_text())


def test_le_workflow_ne_prend_jamais_le_code_de_la_pr():
    wf = _workflow()
    texte = (_RACINE / ".github" / "workflows" / "noms-interdits.yml").read_text()
    assert "head.sha" not in texte and "head.ref" not in texte and "merge_commit_sha" not in texte
    assert wf["permissions"] == {}
    assert wf["jobs"]["pr"]["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert wf["jobs"]["issue"]["permissions"] == {"contents": "read", "issues": "write"}
    for job in wf["jobs"].values():
        for etape in job["steps"]:
            if "uses" in etape:
                assert "ref" not in etape.get("with", {})
                assert etape["with"]["persist-credentials"] is False
            if "NOMS_INTERDITS" in etape.get("env", {}):
                assert etape["run"].lstrip().startswith("set +x")
                assert "echo" not in etape["run"]
