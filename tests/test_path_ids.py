"""`path_ids.segment` : un identifiant d'appel tient en un segment de chemin, de forme close."""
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
