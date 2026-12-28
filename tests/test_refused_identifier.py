"""Un refus d'identifiant se dit dans les noms de l'outil appelé, jamais dans ceux de la
bibliothèque."""
from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

import pytest

from oto.tools.common.path_segment import PathSegmentRefused, path_segment
from oto_mcp import error_taxonomy, refused_identifier
from oto_mcp.mcp_errors import McpError
from oto_mcp.middleware.call_context import CallContextMiddleware
from mcp.types import INVALID_PARAMS, ErrorData
from tests._client_hors_reseau import appeler, envois  # noqa: F401


def _refus(valeur, nom="internal_name", **k) -> PathSegmentRefused:
    with pytest.raises(PathSegmentRefused) as e:
        path_segment(valeur, nom, **k)
    return e.value


@pytest.fixture
def pendant():
    poses = []

    def poser(arguments):
        poses.append(refused_identifier.note(arguments))
    yield poser
    for jeton in reversed(poses):
        refused_identifier.forget(jeton)


def _dit(refus: PathSegmentRefused, a_la_place_du_nom: str) -> str:
    """La phrase de la bibliothèque, un autre nom à la place du sien."""
    return str(refus).replace("internal_name", a_la_place_du_nom, 1)


@pytest.mark.parametrize("valeur", ["a/b", "a%b", "a\\b", "..", 1.5])
def test_le_refus_nomme_l_argument_qui_porte_la_valeur(pendant, valeur):
    pendant({"op": "get", "limit": 5, "full": True, "item": valeur, "other": "ok"})
    refus = _refus(valeur)
    assert refused_identifier.sentence(refus) == _dit(refus, "`item`")


@pytest.mark.parametrize("valeur", ["", "  "])
def test_un_argument_vide_est_nomme_et_peut_etre_omis(pendant, valeur):
    pendant({"op": "get", "item": valeur})
    refus = _refus(valeur)
    assert refused_identifier.sentence(refus) == (
        f"{_dit(refus, '`item`')} Leave the argument out only for what the tool does without one.")


def test_la_valeur_d_une_liste_est_situee(pendant):
    pendant({"record_ids": ["ok", "a/b"], "rows": [{"key": "ok"}]})
    refus = _refus("a/b")
    assert refused_identifier.sentence(refus) == _dit(refus, "`record_ids[1]`")


def test_une_cle_d_objet_n_est_pas_repetee(pendant):
    pendant({"rows": [{"personne@exemple.test": "a/b"}]})
    refus = _refus("a/b")
    assert refused_identifier.sentence(refus) == _dit(refus, "`rows[0]`")


def test_un_chemin_est_reconnu_sous_sa_propre_regle(pendant):
    pendant({"file": "a//b"})
    refus = _refus("a//b", slashes="kept")
    assert refused_identifier.sentence(refus).startswith(_dit(refus, "`file`"))


def test_plusieurs_arguments_possibles_sont_tous_nommes(pendant):
    pendant({"a": "", "b": "x", "c": " "})
    assert refused_identifier.sentence(_refus("")).startswith("`a` or `c` must not be empty")


def test_le_nom_de_la_bibliotheque_reste_quand_c_est_celui_de_l_outil(pendant):
    pendant({"item": "a/b", "other": "a/b"})
    refus = _refus("a/b", "item")
    assert refused_identifier.sentence(refus) == str(refus)


def test_il_ne_reste_pas_quand_la_valeur_est_celle_d_un_autre_argument(pendant):
    pendant({"item": "ok", "other": "a/b"})
    assert refused_identifier.sentence(_refus("a/b", "item")).startswith("`other` must not")


def test_sans_argument_reconnu_la_phrase_n_en_nomme_aucun(pendant):
    pendant({"query": "x"})
    for refus in (_refus("a/b"), _refus("abc", pattern="[0-9]+")):
        assert refused_identifier.sentence(refus) == _dit(refus, "An identifier of this call")
    pendant({"item": "abc"})
    refus = _refus("abc", "item", pattern="[0-9]+")
    assert refused_identifier.sentence(refus) == str(refus)


def test_le_refus_repete_par_un_outil_est_traduit_aussi(pendant):
    pendant({"invoice": "a/b"})
    try:
        try:
            raise _refus("a/b")
        except ValueError as e:
            raise McpError(ErrorData(code=INVALID_PARAMS, message=f"op='get': {e}")) from None
    except McpError as e:
        info = error_taxonomy.classify(e)
    assert info.message == f"op='get': {_dit(_refus('a/b'), '`invoice`')}"


def test_le_nom_n_est_plus_connu_apres_l_appel():
    refused_identifier.forget(refused_identifier.note({"item": ""}))
    refus = _refus("")
    assert refused_identifier.sentence(refus) == str(refus)


def test_une_ligne_de_recu_le_dit_dans_les_memes_mots(pendant):
    pendant({"items": ["a/b"]})
    refus = _refus("a/b")
    assert refused_identifier.said(refus) == _dit(refus, "`items[0]`")
    assert refused_identifier.said(ValueError("autre")) == "autre"


#: Des outils dont l'argument ne porte pas le nom que la bibliothèque lui donne.
@pytest.mark.parametrize("module, outil, arguments, fautif", [
    ("folk", "folk_record", {"op": "get", "entity": "person", "id": "a/b"}, "id"),
    ("leexi", "leexi_calls", {"op": "get", "call_uuid": "a/b"}, "call_uuid"),
    ("stripe", "stripe_balance", {"op": "transaction", "transaction_id": "a/b"},
     "transaction_id"),
    ("wttj", "wttj_job", {"op": "get", "job_reference": "a/b"}, "job_reference"),
    ("lemlist", "lemlist_enrich_result", {"enrichment_id": "a/b"}, "enrichment_id"),
    ("sharepoint", "sharepoint_file", {"op": "list", "item_id": "a/b"}, "item_id"),
    ("sharepoint", "sharepoint_file",
     {"op": "create_folder", "name": "n", "item_id": "a/b"}, "item_id"),
])
def test_un_refus_ne_cite_que_des_arguments_de_l_outil(envois, module, outil, arguments,
                                                       fautif):
    refuse, texte, connus = appeler(module, outil, **arguments)
    assert refuse, texte
    phrase = re.search(r"(\S+) must not hold a slash", texte)
    assert phrase, texte
    cite = re.sub(r"\[\d+\]", "", phrase[1].strip("`"))
    assert cite == fautif and cite in connus


@pytest.mark.parametrize("module, outil, arguments, fautif", [
    ("calendar", "calendar_event", {"op": "list", "calendar_id": ""}, "calendar_id"),
    ("calendar", "calendar_event", {"op": "get", "event_id": " "}, "event_id"),
    ("tasks", "tasks_task", {"op": "list", "tasklist": ""}, "tasklist"),
    ("github", "github_actions", {"op": "runs", "owner": "o", "repo": "r", "workflow": ""},
     "workflow"),
])
def test_un_vide_refuse_nomme_l_argument_de_l_outil(envois, module, outil, arguments, fautif):
    refuse, texte, connus = appeler(module, outil, **arguments)
    assert refuse and envois == [], texte
    assert re.match(f"`?{fautif}`? must not be empty", texte), texte
    assert "Leave the argument out only for what the tool does without one." in texte and fautif in connus


def test_un_nom_cite_par_la_bibliotheque_est_reconnu(pendant):
    pendant({"model": "a/b", "other": "a/b"})
    refus = _refus("a/b", "`model`")
    assert refused_identifier.sentence(refus) == str(refus)


def test_un_refus_apres_lecture_designe_la_valeur_a_barre(pendant):
    pendant({"message_ids": ["ok", "a/b"]})
    refus = PathSegmentRefused("internal_name holds a slash, and it was not read back.")
    assert refused_identifier.sentence(refus) == _dit(refus, "`message_ids[1]`")


def test_les_arguments_ne_survivent_pas_a_l_appel(envois):
    refus = _refus("a/b")

    async def outil(context):
        return refused_identifier.sentence(refus)

    async def jouer():
        contexte = SimpleNamespace(message=SimpleNamespace(name="t", arguments={"item": "a/b"}))
        pendant = await CallContextMiddleware().on_call_tool(contexte, outil)
        return pendant, refused_identifier.sentence(refus)
    assert asyncio.run(jouer()) == (_dit(refus, "`item`"), str(refus))


def test_le_recu_d_un_lot_nomme_l_argument_de_l_outil(envois):
    refuse, texte, _ = appeler("resend", "resend_contact", op="upsert",
                               contacts=[{"email": "a/b@example.com"}])
    assert refuse is False and envois == [], texte
    assert "`contacts[0]` must not hold a slash" in texte


def test_le_recu_d_un_lot_dit_qu_un_facultatif_vide_s_omet(envois):
    refuse, texte, _ = appeler("folk", "folk_record", op="create", entity="deal",
                               group_id="grp_" + "a" * 36, object_type=" ",
                               items=[{"name": "n"}])
    assert refuse is False and envois == [], texte
    assert "object_type must not be empty" in texte
    assert "Leave the argument out only for what the tool does without one." in texte


def test_une_table_nommee_avec_une_barre_dit_ou_prendre_son_numero(envois):
    refuse, texte, _ = appeler("airtable", "airtable_record", op="create",
                               base_id="app12345678901234", table="A / B", fields={"a": "b"})
    assert refuse and envois == []
    assert texte.startswith("table must not hold a slash")
    assert "airtable_table(op='schema')" in texte
