"""Nos appels à Mistral nomment des modèles en service général, par leur version.

Un alias (`-latest`) change de modèle sans préavis ; un modèle Labs ou en préversion peut
changer ou disparaître. La règle porte sur tout ce que ce dépôt nomme : le catalogue des
agents hébergés, la transcription et les embeddings.
"""
from __future__ import annotations

import re

import pytest

from oto_mcp import embeddings, runner_models

#: Les modèles en préversion : leur nom n'est pas toujours reconnaissable à sa forme.
PREVERSIONS = ("mistral-5-flash", "mistral-5-nano")
#: Les noms officiels en service général qui ne portent pas de version datée.
SANS_VERSION_ADMIS = frozenset({"mistral-embed"})


def _defaut(model: str) -> str | None:
    """Ce qui écarte cet id de la règle, ou None s'il la tient."""
    if model in SANS_VERSION_ADMIS:
        return None
    if model.endswith("-latest"):
        return "alias"
    if model.startswith("labs-"):
        return "Labs"
    if model.startswith(PREVERSIONS):
        return "préversion"
    if not re.search(r"-\d{4}$", model):
        return "sans version datée"
    return None


def test_le_catalogue_ne_nomme_que_des_modeles_mistral_dates_et_en_service_general():
    mistral = [m.id for m in runner_models.MODELES
               if m.family == "mistral" or "mistral" in m.id]
    assert mistral, "le banc ne juge plus rien"
    assert {i: _defaut(i) for i in mistral if _defaut(i)} == {}


def test_les_embeddings_nomment_un_modele_en_service_general():
    assert _defaut(embeddings.MODEL) is None


def test_la_transcription_nomme_un_modele_date():
    """`transcription_worker` ne nomme aucun modèle : c'est celui de la bibliothèque."""
    from oto.tools.mistral import DEFAULT_TRANSCRIPTION_MODEL
    assert _defaut(DEFAULT_TRANSCRIPTION_MODEL) is None


@pytest.mark.parametrize("model, defaut", [
    ("mistral-large-latest", "alias"),
    ("labs-mistral-small-2603", "Labs"),
    ("mistral-5-flash", "préversion"),
    ("mistral-5-nano-2612", "préversion"),
    ("mistral-large", "sans version datée"),
    ("mistral-embed-latest", "alias"),
])
def test_la_regle_ecarte_ce_qu_elle_dit_ecarter(model, defaut):
    assert _defaut(model) == defaut
