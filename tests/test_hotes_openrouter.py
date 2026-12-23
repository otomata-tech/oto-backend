"""Le contrôle des hôtes épinglés (`scripts/hotes_openrouter.py`), sans réseau : un hôte
disparu est nommé et fait sortir en erreur, une lecture vide lève au lieu d'accuser."""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from oto_mcp import runner_models  # noqa: E402
from scripts import hotes_openrouter  # noqa: E402

M3 = "minimax/minimax-m3"


class _Reponse:
    def __init__(self, endpoints):
        self._endpoints = endpoints

    def raise_for_status(self):
        return None

    def json(self):
        return {"data": {"endpoints": self._endpoints}}


def _openrouter(monkeypatch, tags):
    monkeypatch.setattr(runner_models, "MODELES", (runner_models._PAR_ID[M3],))
    prix = {"prompt": "0.0000003", "completion": "0.0000012"}
    monkeypatch.setattr(hotes_openrouter.requests, "get", lambda url, timeout: _Reponse(
        [{"tag": t, "pricing": prix} for t in tags]))


def test_tous_servis(monkeypatch, capsys):
    _openrouter(monkeypatch, runner_models._PAR_ID[M3].providers)
    assert hotes_openrouter.main() == 0
    assert "0.3 / 1.2 / ?" in capsys.readouterr().out


def test_un_hote_disparu_est_nomme(monkeypatch, capsys):
    premier, *autres = runner_models._PAR_ID[M3].providers
    # Le même hôte sous un autre slug (palier, quantification) ne compte pas pour servi.
    _openrouter(monkeypatch, [*autres, f"{premier}/flex"])
    assert hotes_openrouter.main() == 1
    assert f"✗ {premier}" in capsys.readouterr().out


def test_une_lecture_vide_leve(monkeypatch):
    _openrouter(monkeypatch, [])
    with pytest.raises(RuntimeError, match="aucun endpoint"):
        hotes_openrouter.main()
