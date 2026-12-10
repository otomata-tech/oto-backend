"""Droits déclarés (ADR 0070 §7, #1066), sur une vraie base.

Ce que ces bancs tiennent :
- **la forme** : une ligne par (org, personne, droit, source) — une ligne d'org et une
  ligne de personne du même droit et de la même source coexistent, reposer remplace ;
- **les dates** : début inclus, fin exclue, borne nulle = non bornée, et ce filtre est
  celui de la BASE ;
- **le cumul** : le plus généreux gagne, org et personne confondues, toutes sources ;
- **le défaut** : sans ligne valide, le défaut DÉCLARÉ par l'instance — et une ligne
  moins généreuse que lui l'emporte quand même ;
- **le catalogue** : clé hors catalogue, valeur vide, valeur hors genre refusées à la
  pose, rien n'est écrit ;
- les listes (org, personne, droit), et la suppression de l'org qui emporte ses droits ;
- **la portée « personne, toutes orgs »** (`org_id` NULL) : lue dans toute org, tenue
  par l'unicité, refusée sans personne, retirée sans toucher les autres portées ;
- **une ligne par personne ne fait qu'ajouter** : la valeur de l'org (ses lignes, sinon
  le défaut) relevée par la personne, jamais abaissée — prouvé par propriété sur une
  grille exhaustive des trois portées et de défauts d'instance ;
- **la valeur effective servie** (#1096) : sur la même grille, la route de service
  rend la lecture des points d'usage, et les lignes dont elle vient.
"""
from __future__ import annotations

import uuid
import itertools
import json
from datetime import datetime, timedelta, timezone

import pytest

from oto_mcp import access
from oto_mcp import entitlements_catalogue as C
from oto_mcp.access.entitlements import org_has, value_for
from oto_mcp.db import entitlements as E
from oto_mcp.db._conn import _connect

MAINTENANT = datetime.now(timezone.utc)
HIER = MAINTENANT - timedelta(days=1)
DEMAIN = MAINTENANT + timedelta(days=1)
SIEGES = C.UNIPILE_SEATS
# Le défaut d'instance gréé par `tests/conftest.py` pour `unipile_seats`.
DEFAUT_SIEGES = 5


def _org() -> int:
    """Une org PROPRE au test : la CI répartit les tests un par un sur plusieurs
    processus, donc aucun test ne peut compter sur ce qu'un autre a écrit."""
    with _connect() as conn:
        return conn.execute("INSERT INTO orgs (name) VALUES (%s) RETURNING id",
                            (f"org-{uuid.uuid4().hex[:8]}",)).fetchone()["id"]


def _sub() -> str:
    return f"u-{uuid.uuid4().hex[:8]}"


# ── la forme ────────────────────────────────────────────────────────────────────

def test_ligne_d_org_et_ligne_de_personne_coexistent_meme_droit_meme_source(live):
    org, sub = _org(), _sub()
    E.grant(org, SIEGES, "subscription", value=3)
    E.grant(org, SIEGES, "subscription", value=7, sub=sub)
    lignes = E.list_for_org(org)
    assert [(r["sub"], r["value"]) for r in lignes] == [(None, 3), (sub, 7)]


def test_reposer_remplace_la_ligne_de_la_meme_portee_et_de_la_meme_source(live):
    org, sub = _org(), _sub()
    E.grant(org, SIEGES, "partner", value=3, expires_at=HIER, granted_by="a", sub=sub)
    E.grant(org, SIEGES, "partner", value=5, granted_by="b", sub=sub)
    (ligne,) = E.list_for_org(org)
    assert (ligne["sub"], ligne["value"], ligne["expires_at"], ligne["granted_by"]) == (
        sub, 5, None, "b")


def test_la_base_tient_l_unicite_sub_nul_compris(live):
    """La contrainte, pas le code : deux lignes d'org (`sub` NULL) du même droit et de
    la même source sont refusées par la base elle-même."""
    import psycopg
    org = _org()
    E.grant(org, SIEGES, "offered", value=1)
    with pytest.raises(psycopg.errors.UniqueViolation):
        with _connect() as conn:
            conn.execute("INSERT INTO org_entitlements (org_id, right_key, source, value) "
                         "VALUES (%s, %s, 'offered', 2)", (org, SIEGES))


def test_retirer_une_portee_laisse_l_autre(live):
    org, sub = _org(), _sub()
    E.grant(org, C.UNIPILE, "trial", value=1)
    E.grant(org, C.UNIPILE, "trial", value=1, sub=sub)
    assert E.revoke(org, C.UNIPILE, "trial", sub=sub)
    assert [r["sub"] for r in E.list_for_org(org)] == [None]
    assert not E.revoke(org, C.UNIPILE, "trial", sub=sub), "rien à retirer deux fois"
    assert E.revoke(org, C.UNIPILE, "trial")
    assert E.list_for_org(org) == []


# ── les dates ───────────────────────────────────────────────────────────────────

def test_une_ligne_echue_ou_pas_encore_commencee_ne_compte_pas(live):
    org = _org()
    E.grant(org, SIEGES, "trial", value=40, starts_at=HIER - timedelta(days=1),
            expires_at=HIER)
    E.grant(org, SIEGES, "subscription", value=50, starts_at=DEMAIN)
    assert value_for(None, org, SIEGES) == DEFAUT_SIEGES


def test_debut_inclus_fin_exclue(live):
    org = _org()
    debut, fin = MAINTENANT - timedelta(hours=1), MAINTENANT + timedelta(hours=1)
    E.grant(org, SIEGES, "offered", value=9, starts_at=debut, expires_at=fin)
    assert value_for(None, org, SIEGES, now=debut) == 9, "le début est inclus"
    assert value_for(None, org, SIEGES, now=fin - timedelta(microseconds=1)) == 9
    assert value_for(None, org, SIEGES, now=fin) == DEFAUT_SIEGES, "la fin est exclue"
    assert value_for(None, org, SIEGES, now=debut - timedelta(seconds=1)) == DEFAUT_SIEGES


def test_sans_borne_la_ligne_vaut_toujours(live):
    org = _org()
    E.grant(org, SIEGES, "contract", value=12, starts_at=HIER)
    assert value_for(None, org, SIEGES, now=MAINTENANT + timedelta(days=3650)) == 12


# ── le cumul ────────────────────────────────────────────────────────────────────

def test_le_plus_genereux_gagne_org_et_personne_confondues(live):
    org, sub, autre = _org(), _sub(), _sub()
    E.grant(org, SIEGES, "subscription", value=3)
    E.grant(org, SIEGES, "offered", value=10, sub=sub)
    assert value_for(sub, org, SIEGES) == 10, "la ligne de la personne, plus généreuse"
    assert value_for(autre, org, SIEGES) == 3, "une autre personne n'a que l'org"
    assert value_for(None, org, SIEGES) == 3, "l'org seule ne voit pas la personne"
    E.grant(org, SIEGES, "partner", value=20)
    assert value_for(sub, org, SIEGES) == 20, "l'org plus généreuse gagne à son tour"


def test_une_ligne_de_personne_ne_deborde_pas_sur_une_autre_org(live):
    org, ailleurs, sub = _org(), _org(), _sub()
    E.grant(ailleurs, SIEGES, "offered", value=30, sub=sub)
    assert value_for(sub, org, SIEGES) == DEFAUT_SIEGES


def test_un_non_explicite_ne_retire_pas_un_oui(live):
    org = _org()
    E.grant(org, C.UNIPILE, "offered", value=0)
    assert not org_has(org, C.UNIPILE), "une ligne à 0 dit « non »"
    E.grant(org, C.UNIPILE, "subscription", value=1)
    assert org_has(org, C.UNIPILE), "un don ne retire jamais ce qu'un abonnement donne"


# ── le défaut d'instance ────────────────────────────────────────────────────────

def test_sans_ligne_le_defaut_declare_par_l_instance(live, monkeypatch):
    org = _org()
    assert value_for(None, org, SIEGES) == DEFAUT_SIEGES
    assert value_for(None, None, SIEGES) == DEFAUT_SIEGES, "sans org, le défaut"
    assert value_for(None, org, C.platform_key("hunter")) == 0, "le joker"
    monkeypatch.setenv("OTO_ENTITLEMENT_DEFAULTS",
                       '{"unipile": 1, "platform_unmetered": 0, "unipile_seats": 2, '
                       '"members_max": "unlimited", "large_project_files": 0, "platform_key:*": 0, '
                       '"platform_key:hunter": 7}')
    assert org_has(org, C.UNIPILE), "une instance qui ouvre la messagerie à tous"
    assert value_for(None, org, C.platform_key("hunter")) == 7, "la surcharge"
    assert value_for(None, org, C.MEMBERS_MAX) == C.SANS_PLAFOND


def test_une_ligne_moins_genereuse_que_le_defaut_l_emporte(live):
    org = _org()
    E.grant(org, SIEGES, "contract", value=2)
    assert value_for(None, org, SIEGES) == 2 < DEFAUT_SIEGES


# ── le catalogue ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("cle, valeur, code", [
    ("members", 1, "entitlement_unknown_key"),
    ("beta", 1, "entitlement_unknown_key"),
    ("platform_key:connecteur-inconnu", 5, "entitlement_unknown_key"),
    (C.UNIPILE, None, "entitlement_value_required"),
    (SIEGES, None, "entitlement_value_required"),
    (C.UNIPILE, 2, "entitlement_value_invalid"),
    (SIEGES, -1, "entitlement_value_invalid"),
    (SIEGES, "5", "entitlement_value_invalid"),
    (C.UNIPILE, True, "entitlement_value_invalid"),
])
def test_la_pose_refuse_hors_catalogue_et_valeur_vide(live, cle, valeur, code):
    org = _org()
    with pytest.raises(ValueError) as e:
        E.grant(org, cle, "offered", value=valeur)
    assert str(e.value).startswith(code + ":")
    assert E.list_for_org(org) == [], "rien n'est écrit"


def test_la_pose_accepte_le_catalogue(live):
    org = _org()
    E.grant(org, C.platform_key("hunter"), "offered", value=50)
    E.grant(org, C.MEMBERS_MAX, "contract", value=C.SANS_PLAFOND)
    E.grant(org, C.PLATFORM_UNMETERED, "offered", value=1)
    assert value_for(None, org, C.platform_key("hunter")) == 50
    assert value_for(None, org, C.MEMBERS_MAX) == C.SANS_PLAFOND


def test_la_lecture_refuse_une_cle_hors_catalogue(live):
    with pytest.raises(ValueError, match="^entitlement_unknown_key:"):
        value_for(None, _org(), "members")


# ── les listes ──────────────────────────────────────────────────────────────────

def test_listes_par_personne_et_par_droit(live):
    org, ailleurs, sub = _org(), _org(), _sub()
    E.grant(org, C.UNIPILE, "trial", value=1, sub=sub)
    E.grant(ailleurs, C.UNIPILE, "offered", value=1, sub=sub)
    E.grant(org, C.UNIPILE, "subscription", value=1, expires_at=HIER,
            starts_at=HIER - timedelta(days=1))
    assert {r["org_id"] for r in E.list_for_person(sub)} == {org, ailleurs}
    assert [r["org_id"] for r in E.list_for_person(sub, org)] == [org]
    vivants = {(r["org_id"], r["sub"]) for r in E.list_for_right(C.UNIPILE)
               if r["org_id"] in (org, ailleurs)}
    assert vivants == {(org, sub), (ailleurs, sub)}, "l'échue n'est pas vivante"
    tous = {(r["org_id"], r["sub"]) for r in E.list_for_right(C.UNIPILE, live_only=False)
            if r["org_id"] in (org, ailleurs)}
    assert tous == vivants | {(org, None)}


def test_la_console_voit_le_droit_echu(live):
    org = _org()
    E.grant(org, C.UNIPILE, "trial", value=1, starts_at=HIER - timedelta(days=1),
            expires_at=HIER)
    (ligne,) = E.list_for_org(org)
    assert (ligne["right_key"], ligne["source"]) == (C.UNIPILE, "trial")
    assert ligne["expires_at"] is not None


def test_supprimer_l_org_emporte_ses_droits(live):
    org = _org()
    E.grant(org, C.UNIPILE, "trial", value=1)
    E.grant(org, C.UNIPILE, "trial", value=1, sub=_sub())
    with _connect() as conn:
        conn.execute("DELETE FROM orgs WHERE id = %s", (org,))
    assert E.list_for_org(org) == []


def test_le_point_de_lecture_est_sur_la_facade_access(live):
    assert access.org_has is org_has
    assert access.value_for is value_for


def test_la_fusion_de_comptes_emmene_les_droits_de_la_personne(live):
    """`migrate_sub` : un droit de personne SUIT la personne ; si les deux comptes
    portent la même ligne, la fusion ne lève pas et il en reste une."""
    from oto_mcp import db
    org, vieux, neuf = _org(), _sub(), _sub()
    for s in (vieux, neuf):
        db.upsert_user(s, email=f"{s}@exemple.invalid")
    E.grant(org, SIEGES, "offered", value=8, sub=vieux)
    E.grant(org, C.UNIPILE, "trial", value=1, sub=vieux)
    E.grant(org, C.UNIPILE, "trial", value=1, sub=neuf)
    assert db.migrate_sub(vieux, neuf, operator_source="test") is True
    assert sorted((r["right_key"], r["sub"]) for r in E.list_for_org(org)) == [
        (C.UNIPILE, neuf), (SIEGES, neuf)]
    assert value_for(neuf, org, SIEGES) == 8


# ── la portée « personne, toutes orgs » (`org_id` NULL) ─────────────────────────

def test_trois_portees_le_plus_genereux_gagne(live):
    """`value_for(sub, org, clé)` : le maximum des lignes valides de l'org, de la
    personne dans l'org et de la personne partout, sinon le défaut d'instance."""
    org, ailleurs, sub, autre = _org(), _org(), _sub(), _sub()
    E.grant(None, SIEGES, "subscription", value=12, sub=sub)
    assert value_for(sub, org, SIEGES) == 12, "la personne partout vaut dans cette org"
    assert value_for(sub, ailleurs, SIEGES) == 12, "et dans toute autre"
    assert value_for(sub, None, SIEGES) == 12, "et hors de toute org"
    assert value_for(None, org, SIEGES) == DEFAUT_SIEGES, "l'org seule ne la voit pas"
    assert value_for(autre, org, SIEGES) == DEFAUT_SIEGES, "une autre personne non plus"
    E.grant(org, SIEGES, "offered", value=20)
    assert value_for(sub, org, SIEGES) == 20, "l'org plus généreuse gagne"
    assert value_for(sub, ailleurs, SIEGES) == 12
    E.grant(ailleurs, SIEGES, "trial", value=30, sub=sub)
    assert value_for(sub, ailleurs, SIEGES) == 30, "la personne dans l'org plus généreuse"
    E.grant(None, SIEGES, "partner", value=40, sub=sub)
    assert (value_for(sub, org, SIEGES), value_for(sub, ailleurs, SIEGES)) == (40, 40)


def test_la_personne_partout_suit_les_dates(live):
    sub = _sub()
    E.grant(None, SIEGES, "trial", value=9, sub=sub,
            starts_at=HIER - timedelta(days=1), expires_at=HIER)
    assert value_for(sub, _org(), SIEGES) == DEFAUT_SIEGES, "échue : le défaut"
    assert value_for(sub, _org(), SIEGES, now=HIER - timedelta(hours=1)) == 9


def test_une_ligne_sans_org_ni_personne_est_refusee(live):
    """Par le code (erreur nommée, rien d'écrit), et par la base elle-même."""
    import psycopg
    with pytest.raises(ValueError, match="^entitlement_scope_required:"):
        E.grant(None, SIEGES, "offered", value=1)
    with pytest.raises(ValueError, match="^entitlement_scope_required:"):
        E.revoke(None, SIEGES, "offered")
    with pytest.raises(psycopg.errors.CheckViolation):
        with _connect() as conn:
            conn.execute("INSERT INTO org_entitlements (org_id, sub, right_key, source, "
                         "value) VALUES (NULL, NULL, %s, 'offered', 1)", (SIEGES,))


def test_la_base_tient_l_unicite_de_la_personne_partout(live):
    """`org_entitlements_une_ligne` (NULLS NOT DISTINCT) couvre `org_id` NULL : une
    ligne par (personne, droit, source), et reposer la remplace."""
    import psycopg
    sub = _sub()
    E.grant(None, SIEGES, "offered", value=1, sub=sub)
    E.grant(None, SIEGES, "offered", value=6, sub=sub, granted_by="b")
    (ligne,) = E.list_for_person_everywhere(sub)
    assert (ligne["org_id"], ligne["value"], ligne["granted_by"]) == (None, 6, "b")
    with pytest.raises(psycopg.errors.UniqueViolation):
        with _connect() as conn:
            conn.execute("INSERT INTO org_entitlements (org_id, sub, right_key, source, "
                         "value) VALUES (NULL, %s, %s, 'offered', 2)", (sub, SIEGES))


def test_retirer_la_personne_partout_ne_touche_aucune_autre_portee(live):
    org, sub = _org(), _sub()
    E.grant(org, C.UNIPILE, "subscription", value=1)
    E.grant(org, C.UNIPILE, "subscription", value=1, sub=sub)
    E.grant(None, C.UNIPILE, "subscription", value=1, sub=sub)
    E.grant(None, C.UNIPILE, "trial", value=1, sub=sub)
    assert E.revoke(None, C.UNIPILE, "subscription", sub=sub)
    assert [(r["sub"], r["source"]) for r in E.list_for_org(org)] == [
        (None, "subscription"), (sub, "subscription")], "org et personne dans l'org restent"
    assert [r["source"] for r in E.list_for_person_everywhere(sub)] == ["trial"], \
        "l'autre source reste"
    assert not E.revoke(None, C.UNIPILE, "subscription", sub=sub), "rien deux fois"
    # Et dans l'autre sens : retirer la ligne de la personne DANS l'org, puis celle de
    # l'org, laisse la personne partout.
    assert E.revoke(org, C.UNIPILE, "subscription", sub=sub)
    assert E.revoke(org, C.UNIPILE, "subscription")
    assert [r["source"] for r in E.list_for_person_everywhere(sub)] == ["trial"]


def test_les_listes_rangent_la_personne_partout_a_part(live):
    org, sub = _org(), _sub()
    E.grant(org, C.UNIPILE, "trial", value=1, sub=sub)
    E.grant(None, C.UNIPILE, "offered", value=1, sub=sub)
    assert [r["sub"] for r in E.list_for_org(org)] == [sub], "pas la ligne sans org"
    assert [r["org_id"] for r in E.list_for_person_everywhere(sub)] == [None]
    assert [r["org_id"] for r in E.list_for_person(sub)] == [org, None], \
        "toutes les lignes de la personne, celle de partout en dernier"
    assert (None, sub) in {(r["org_id"], r["sub"]) for r in E.list_for_right(C.UNIPILE)}


def test_supprimer_une_org_laisse_la_personne_partout(live):
    org, sub = _org(), _sub()
    E.grant(None, SIEGES, "offered", value=7, sub=sub)
    with _connect() as conn:
        conn.execute("DELETE FROM orgs WHERE id = %s", (org,))
    assert value_for(sub, None, SIEGES) == 7


def test_la_fusion_de_comptes_emmene_la_personne_partout(live):
    """`migrate_sub` sur la portée sans org : le dédoublonnage compare `org_id` NULL
    comme l'unicité (NULLS NOT DISTINCT) — sinon l'UPDATE lèverait et la fusion
    entière échouerait."""
    from oto_mcp import db
    vieux, neuf = _sub(), _sub()
    for s in (vieux, neuf):
        db.upsert_user(s, email=f"{s}@exemple.invalid")
    E.grant(None, SIEGES, "offered", value=8, sub=vieux)
    E.grant(None, C.UNIPILE, "trial", value=1, sub=vieux)
    E.grant(None, C.UNIPILE, "trial", value=1, sub=neuf)
    assert db.migrate_sub(vieux, neuf, operator_source="test") is True
    assert E.list_for_person_everywhere(vieux) == []
    assert sorted(r["right_key"] for r in E.list_for_person_everywhere(neuf)) == [
        C.UNIPILE, SIEGES]
    assert value_for(neuf, None, SIEGES) == 8


# ── une ligne par personne ne fait qu'ajouter ───────────────────────────────────

def test_une_ligne_de_personne_plus_basse_que_le_defaut_ne_retire_rien(live):
    """Une ligne d'ORG plus basse que le défaut le remplace ; une ligne de PERSONNE
    plus basse ne compte pas : elle ne fait qu'ajouter."""
    org, sub = _org(), _sub()
    E.grant(org, SIEGES, "offered", value=2, sub=sub)
    E.grant(None, SIEGES, "trial", value=1, sub=sub)
    assert value_for(sub, org, SIEGES) == DEFAUT_SIEGES
    assert value_for(sub, None, SIEGES) == DEFAUT_SIEGES, "hors org : le défaut aussi"
    E.grant(org, SIEGES, "contract", value=1)
    assert value_for(None, org, SIEGES) == 1, "la ligne d'org remplace le défaut"
    assert value_for(sub, org, SIEGES) == 2, "et la personne la relève"


def test_un_non_de_personne_ne_retire_pas_le_oui_de_l_org(live):
    org, sub = _org(), _sub()
    E.grant(org, C.UNIPILE, "subscription", value=1)
    E.grant(org, C.UNIPILE, "offered", value=0, sub=sub)
    E.grant(None, C.UNIPILE, "offered", value=0, sub=sub)
    assert value_for(sub, org, C.UNIPILE) == 1


# La grille : pour chaque portée, « absente » (None) ou une valeur ; des lignes d'org
# plus basses ET plus hautes que chaque défaut, le 0 et le sans-plafond compris.
_DEFAUTS = (0, 1, 5)
_ORG = (None, 0, 1, 3, 9, C.SANS_PLAFOND)
_PERSONNE_ORG = (None, 0, 2, 7)
_PERSONNE_PARTOUT = (None, 0, 4, C.SANS_PLAFOND)


def _lecture_d_org(defaut, ligne_org):
    """La lecture d'org d'avant la règle : sa ligne valide si elle en a une, sinon le
    défaut. Calculée ici, indépendamment du code servi."""
    return defaut if ligne_org is None else ligne_org


def _poser_la_grille():
    """Pose la grille : pour chaque cas (ligne d'org, ligne de personne dans l'org,
    ligne de personne partout), une org et une personne NEUVES — aucune ligne d'un cas
    ne fuit sur un autre —, plus une ligne échue de la personne et une ligne d'une
    autre personne, qui ne doivent rien changer. Rend `(cas, poses)`, alignés."""
    cas = list(itertools.product(_ORG, _PERSONNE_ORG, _PERSONNE_PARTOUT))
    poses = []
    for ligne_org, ligne_perso, ligne_partout in cas:
        org, sub = _org(), _sub()
        if ligne_org is not None:
            E.grant(org, SIEGES, "subscription", value=ligne_org)
        if ligne_perso is not None:
            E.grant(org, SIEGES, "offered", value=ligne_perso, sub=sub)
        if ligne_partout is not None:
            E.grant(None, SIEGES, "partner", value=ligne_partout, sub=sub)
        E.grant(org, SIEGES, "trial", value=C.SANS_PLAFOND, sub=sub,
                starts_at=HIER - timedelta(days=1), expires_at=HIER)
        E.grant(org, SIEGES, "trial", value=C.SANS_PLAFOND, sub=_sub())
        poses.append((org, sub))
    return cas, poses


def _sous_chaque_defaut(monkeypatch):
    """Chaque défaut d'instance de la grille, déclaré tour à tour."""
    for defaut in _DEFAUTS:
        monkeypatch.setenv("OTO_ENTITLEMENT_DEFAULTS", json.dumps({
            "unipile": 0, "platform_unmetered": 0, "unipile_seats": defaut,
            "members_max": "unlimited", "large_project_files": 0, "platform_key:*": 0}))
        yield defaut


def test_monotonie_par_propriete_sur_les_trois_portees(live, monkeypatch):
    """Pour tout défaut, toute ligne d'org, toute ligne de personne dans l'org et
    partout : `value_for(None, org) ==` la lecture d'org, `value_for(sub, org) >=` elle
    (exactement le plus grand des deux), et hors org la personne relève le défaut."""
    cas, poses = _poser_la_grille()
    verifies = 0
    for defaut in _sous_chaque_defaut(monkeypatch):
        for (ligne_org, ligne_perso, ligne_partout), (org, sub) in zip(cas, poses):
            ref = _lecture_d_org(defaut, ligne_org)
            personne = [v for v in (ligne_perso, ligne_partout) if v is not None]
            lu = value_for(sub, org, SIEGES)
            contexte = (defaut, ligne_org, ligne_perso, ligne_partout)
            assert value_for(None, org, SIEGES) == ref, contexte
            assert lu >= ref, contexte
            assert lu == max([ref] + personne), contexte
            hors_org = value_for(sub, None, SIEGES)
            assert hors_org >= defaut, contexte
            assert hors_org == max([defaut] + ([ligne_partout] if ligne_partout is not None
                                               else [])), contexte
            verifies += 1
    assert verifies == len(_DEFAUTS) * len(cas) == 288


def test_la_valeur_effective_servie_est_la_lecture_des_points_d_usage(live, monkeypatch):
    """#1096 : sur la même grille, la route de service `…/entitlements/{clé}/effective`
    rend EXACTEMENT ce que lisent les points d'usage (`value_for`, `has_right`), dans
    l'org et hors org ; `par` nomme les lignes valides lues, portée par portée (ni
    l'échue, ni celle d'une autre personne) ; `defaut` dit si la valeur de l'org vient
    du défaut d'instance."""
    from oto_mcp import db
    from oto_mcp.capabilities import registry
    from oto_mcp.capabilities._types import ResolvedCtx
    cap = next(c for c in registry.CAPABILITIES
               if c.key == "service.user.entitlement.effective")
    ctx = ResolvedCtx(sub="service:m2m-commerce", org_id=None, role="service:commerce")
    cas, poses = _poser_la_grille()
    for _, sub in poses:
        db.upsert_user(sub)
    verifies = 0
    for defaut in _sous_chaque_defaut(monkeypatch):
        for (ligne_org, ligne_perso, ligne_partout), (org, sub) in zip(cas, poses):
            contexte = (defaut, ligne_org, ligne_perso, ligne_partout)
            dans = cap.handler(ctx, cap.Input(sub=sub, right_key=SIEGES, org_id=org))
            assert dans["valeur"] == value_for(sub, org, SIEGES), contexte
            assert (dans["valeur"] >= 1) is access.has_right(sub, org, SIEGES), contexte
            assert dans["defaut"] is (ligne_org is None), contexte
            attendues = [(p, s, v) for p, s, v in (
                ("org", "subscription", ligne_org),
                ("personne_dans_org", "offered", ligne_perso),
                ("personne_partout", "partner", ligne_partout)) if v is not None]
            assert [(l["portee"], l["source"], l["valeur"]) for l in dans["par"]] == \
                attendues, contexte
            hors = cap.handler(ctx, cap.Input(sub=sub, right_key=SIEGES))
            assert hors["valeur"] == value_for(sub, None, SIEGES), contexte
            assert hors["defaut"] is True and hors["org_id"] is None, contexte
            assert [l["portee"] for l in hors["par"]] == \
                (["personne_partout"] if ligne_partout is not None else []), contexte
            verifies += 1
    assert verifies == len(_DEFAUTS) * len(cas) == 288
