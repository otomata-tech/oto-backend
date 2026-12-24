"""Le contrôle des hôtes épinglés (`scripts/hotes_openrouter.py`), sans réseau : un hôte
disparu, absent de la liste ZDR, ou dont la page ne déclare pas écarter toute
conservation, est nommé et fait sortir en erreur ; une lecture qui échoue lève."""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from oto_mcp import runner_models  # noqa: E402
from scripts import hotes_openrouter  # noqa: E402

M3 = "minimax/minimax-m3"
HOTES = runner_models._PAR_ID[M3].providers
_SANS = {"training": False, "retainsPrompts": False, "safetyRetention": False}


def _page(hote: str, politique: dict) -> str:
    """La page d'un hôte telle qu'elle est servie : le JSON échappé dans un script."""
    objet = json.dumps({"slug": hote, "baseUrl": "https://x.test", "dataPolicy": politique},
                       separators=(",", ":")).replace('"', '\\"')
    return f'<script>self.__next_f.push([1,"9e:{objet}"])</script>'


class _Reponse:
    def __init__(self, corps, status=200):
        self._corps, self.text, self._status = corps, corps, status

    def raise_for_status(self):
        if self._status >= 400:
            raise hotes_openrouter.requests.HTTPError(str(self._status))

    def json(self):
        return self._corps


def _openrouter(monkeypatch, tags=HOTES, zdr=HOTES, politiques=None, en_panne=None):
    """OpenRouter simulé pour le seul M3. `politiques` remplace celle d'un hôte (None = une
    page sans politique) ; `en_panne` = le bout d'URL dont la lecture rend un 503."""
    monkeypatch.setattr(runner_models, "MODELES", (runner_models._PAR_ID[M3],))
    prix = {"prompt": "0.0000003", "completion": "0.0000012"}

    def get(url, timeout):
        if en_panne and en_panne in url:
            return _Reponse("", 503)
        if url.endswith("/endpoints/zdr"):
            return _Reponse({"data": [{"model_id": M3, "tag": t} for t in zdr]})
        if "/provider/" in url:
            hote = url.rsplit("/", 1)[1]
            politique = (politiques or {}).get(hote, _SANS)
            return _Reponse("<html></html>" if politique is None else _page(hote, politique))
        return _Reponse({"data": {"endpoints": [{"tag": t, "pricing": prix} for t in tags]}})
    monkeypatch.setattr(hotes_openrouter.requests, "get", get)


def test_tous_conviennent(monkeypatch, capsys):
    _openrouter(monkeypatch)
    assert hotes_openrouter.main() == 0
    assert "0.3 / 1.2 / ?" in capsys.readouterr().out


def test_un_hote_disparu_est_nomme(monkeypatch, capsys):
    premier, *autres = HOTES
    # Le même hôte sous un autre slug (palier, quantification) ne compte pas pour servi.
    _openrouter(monkeypatch, tags=[*autres, f"{premier}/flex"])
    assert hotes_openrouter.main() == 1
    assert f"✗ {premier} : ne sert plus ce modèle" in capsys.readouterr().out


def test_un_hote_absent_de_la_liste_zdr_est_nomme(monkeypatch, capsys):
    premier, *autres = HOTES
    _openrouter(monkeypatch, zdr=[*autres, f"{premier}/flex"])
    assert hotes_openrouter.main() == 1
    assert f"✗ {premier} : absent de la liste ZDR" in capsys.readouterr().out


@pytest.mark.parametrize("cle", ["retainsPrompts", "safetyRetention"])
@pytest.mark.parametrize("valeur", [True, None])
def test_un_hote_qui_n_ecarte_pas_une_conservation_est_nomme(monkeypatch, capsys, cle, valeur):
    premier = HOTES[0]
    _openrouter(monkeypatch,
                politiques={premier.split("/")[0]: {**_SANS, cle: valeur}})
    assert hotes_openrouter.main() == 1
    assert f"✗ {premier} : {cle} n'est pas `false`" in capsys.readouterr().out


@pytest.mark.parametrize("panne, motif", [
    ({"tags": []}, "aucun endpoint pour"),
    ({"zdr": []}, "liste ZDR vide"),
    ({"politiques": {"parasail": None}}, "introuvable sur la page de parasail"),
])
def test_une_lecture_inexploitable_leve(monkeypatch, panne, motif):
    _openrouter(monkeypatch, **panne)
    with pytest.raises(RuntimeError, match=motif):
        hotes_openrouter.main()


def test_une_politique_incomplete_leve(monkeypatch):
    _openrouter(monkeypatch, politiques={"parasail": {"retainsPrompts": False}})
    with pytest.raises(KeyError, match="safetyRetention"):
        hotes_openrouter.main()


@pytest.mark.parametrize("url", ["/endpoints/zdr", "/provider/", f"/models/{M3}"])
def test_une_lecture_en_erreur_leve(monkeypatch, url):
    _openrouter(monkeypatch, en_panne=url)
    with pytest.raises(hotes_openrouter.requests.HTTPError):
        hotes_openrouter.main()
