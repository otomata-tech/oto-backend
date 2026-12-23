"""`path_ids` : un identifiant d'appel tient en un segment de chemin, de forme close ; il se lit
aussi dans l'adresse de sa page, à sa place, sans requête."""
from __future__ import annotations

import re

import pytest

from oto_mcp import path_ids
from oto_mcp.mcp_errors import McpError


@pytest.mark.parametrize("value", ["5e66b6381e05b4008c8331b8", "3KH8gEpp4d8uQSe8T", "a" * 16, "0" * 64])
def test_an_identifier_is_returned_unchanged(value):
    assert path_ids.segment("run_id", value, source="it") == value


@pytest.mark.parametrize("value", [
    "", "a", "a" * 15, "a" * 65, "é" * 16, "a" * 16 + "\n", " " + "a" * 16, "a" * 16 + "/b", "a" * 16 + "?b",
    "a" * 16 + "#", "a" * 16 + "%2f", "a" * 16 + ".", "a" * 8 + "_" + "a" * 8, "a" * 8 + "-" + "a" * 8])
def test_anything_else_is_refused_by_name(value):
    with pytest.raises(McpError, match="`run_id`.*not sent.*Pass the run's id, unchanged"):
        path_ids.segment("run_id", value, source="the run's id")


def test_the_form_with_a_uuid_takes_both():
    uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    for value in ("a" * 16, uuid, uuid.upper()):
        assert path_ids.segment("x", value, source="it", form=path_ids.OPAQUE_OR_UUID) == value
    for value in ("a" * 15, uuid[:-1], uuid + "a", uuid + "\n", "x/" + uuid, uuid[:18]):
        with pytest.raises(McpError):
            path_ids.segment("x", value, source="it", form=path_ids.OPAQUE_OR_UUID)


def test_a_documented_form_replaces_the_default():
    form = re.compile(r"[a-z]+~[a-z]+")
    assert path_ids.segment("x", "a~b", source="it", form=form) == "a~b"
    with pytest.raises(McpError):
        path_ids.segment("x", "a" * 16, source="it", form=form)


def test_a_hint_follows_the_refusal():
    with pytest.raises(McpError, match="Pass the run's id, unchanged\\. Open it first\\.$"):
        path_ids.segment("run_id", "", source="the run's id", hint="Open it first.")


PLACES = {"exemple.test": re.compile(r"/runs/([^/#]+)[/#]"), "app.exemple.test": re.compile(r"/#/runs/([^/#]+)(?:/|$)")}


@pytest.fixture(autouse=True)
def aucune_requete(monkeypatch):
    from requests.adapters import HTTPAdapter
    monkeypatch.setattr(HTTPAdapter, "send", lambda *a, **k: pytest.fail("une requête est partie"))


@pytest.mark.parametrize("value", [
    "R1", " R1 ", "\tR1\n", "https://exemple.test/runs/R1", "http://exemple.test/runs/R1", "exemple.test/runs/R1",
    "HTTPS://Exemple.Test/runs/R1", "https://exemple.test/runs/R1/", "https://exemple.test/runs/R1/log",
    "https://exemple.test/runs/R1?u=https://autre.test/runs/R2", "https://exemple.test/runs/R1#/runs/R2",
    " https://exemple.test/runs/R1\n", "https://app.exemple.test/#/runs/R1", "https://app.exemple.test/#/runs/R1/x",
    "https://app.exemple.test/#/runs/R1?tab=a/b", "app.exemple.test/#/runs/R1"])
def test_an_identifier_is_read_at_its_place(value):
    assert path_ids.written_in(value, PLACES) == "R1"


@pytest.mark.parametrize("value", [
    # un autre hôte, ou un hôte qui n'est pas celui que l'œil lit
    "https://autre.test/runs/R1", "https://exemple.test.autre.test/runs/R1", "https://xexemple.test/runs/R1",
    "https://www.exemple.test/runs/R1", "https://exemple.test./runs/R1", "https://еxemple.test/runs/R1",
    "https://autre.test/exemple.test/runs/R1", "https://autre.test/?u=https://exemple.test/runs/R1",
    "https://autre.test#exemple.test/runs/R1", "autre.test/exemple.test/runs/R1",
    # un nom d'utilisateur, un port, une barre oblique inverse
    "https://exemple.test@autre.test/runs/R1", "https://u@exemple.test/runs/R1", "https://u:p@exemple.test/runs/R1",
    "exemple.test@autre.test/runs/R1", "https://exemple.test:8443/runs/R1", "https://exemple.test:443/runs/R1",
    "https://exemple.test\\@autre.test/runs/R1", "https://autre.test\\@exemple.test/runs/R1",
    "https://exemple.test\\runs\\R1", "https://exemple.test/runs/R1\\x", "https:\\\\exemple.test/runs/R1",
    # un autre schéma, ou aucun hôte lisible
    "ftp://exemple.test/runs/R1", "file://exemple.test/runs/R1", "httpx://exemple.test/runs/R1",
    "//exemple.test/runs/R1", "https:exemple.test/runs/R1", "https://[exemple.test/runs/R1", "/runs/R1", "https://",
    # un espace à l'intérieur
    "https://exemple.test/runs/R1 R2", "https://exemple.test/runs/R1?a=b c", "https://exemple.test/ runs/R1",
    "https://exemple.test/runs/R1\n?x", "R1 R2",
    # une autre page, ou l'identifiant hors de sa place
    "https://exemple.test/", "https://exemple.test/runs/", "https://exemple.test/runs//R1", "https://exemple.test/x/runs/R1",
    "https://exemple.test//runs/R1", "https://exemple.test/run/R1", "https://exemple.test/RUNS/R1",
    "https://exemple.test/?x=/runs/R1", "https://exemple.test/#/runs/R1", "https://app.exemple.test/runs/R1",
    "https://app.exemple.test/#/x/runs/R1", "https://app.exemple.test/?x=#runs/R1"])
def test_any_other_address_is_returned_as_it_came(value):
    assert path_ids.written_in(value, PLACES) == value.strip()


@pytest.mark.parametrize("written", ["..", "%2e%2e", "R1%2f..", "R1%3Fa", "R1;a", "R1%00", "é"])
def test_what_an_address_carries_is_judged_like_any_value(written):
    with pytest.raises(McpError, match="not sent"):
        path_ids.segment("x", path_ids.written_in(f"https://exemple.test/runs/{written}", PLACES), source="it",
                         form=re.compile("[A-Z0-9]+"))
