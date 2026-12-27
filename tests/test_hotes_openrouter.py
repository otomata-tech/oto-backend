"""Le contrôle du routage OpenRouter (`scripts/hotes_openrouter.py`), sans réseau : un modèle
que les règles laissent sans hébergeur, ou un hébergeur admis dont la page ne déclare pas
écarter toute conservation, fait sortir en erreur ; une lecture qui échoue lève."""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from oto_mcp import runner_models  # noqa: E402
from scripts import hotes_openrouter  # noqa: E402

M3 = "minimax/minimax-m3"
HOTES = ("parasail/fp8", "deepinfra/fp8")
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


def _endpoint(tag, quantization="fp8", prompt="0.0000003", completion="0.0000012"):
    return {"tag": tag, "quantization": quantization,
            "pricing": {"prompt": prompt, "completion": completion}}


def _openrouter(monkeypatch, tags=HOTES, zdr=None, politiques=None, en_panne=None):
    """OpenRouter simulé pour le seul M3. `tags` : des slugs, ou des endpoints entiers ;
    `zdr` : tous par défaut. `politiques` remplace celle d'un hôte (None = une page sans
    politique) ; `en_panne` = le bout d'URL dont la lecture rend un 503."""
    monkeypatch.setattr(runner_models, "MODELES", (runner_models._PAR_ID[M3],))
    endpoints = [t if isinstance(t, dict) else _endpoint(t) for t in tags]
    zdr = [e["tag"] for e in endpoints] if zdr is None else zdr

    def get(url, timeout):
        if en_panne and en_panne in url:
            return _Reponse("", 503)
        if url.endswith("/endpoints/zdr"):
            return _Reponse({"data": [{"model_id": M3, "tag": t} for t in zdr]})
        if "/provider/" in url:
            hote = url.rsplit("/", 1)[1]
            politique = (politiques or {}).get(hote, _SANS)
            return _Reponse("<html></html>" if politique is None else _page(hote, politique))
        return _Reponse({"data": {"endpoints": endpoints}})
    monkeypatch.setattr(hotes_openrouter.requests, "get", get)


def test_tous_conviennent(monkeypatch, capsys):
    _openrouter(monkeypatch)
    assert hotes_openrouter.main() == 0
    sortie = capsys.readouterr().out
    assert "✓ parasail/fp8 : 0.3 / 1.2 / ?" in sortie and "un seul hébergeur" not in sortie


@pytest.mark.parametrize("ecarte", [
    _endpoint("deepinfra/fp4", quantization="fp4"),
    _endpoint("deepinfra", quantization="unknown"),
    _endpoint("deepinfra/fp8/priority", prompt="0.00000045"),
    _endpoint("deepinfra/fp8/priority", completion="0.0000018"),
    _endpoint("inconnu/fp8"),
])
def test_un_modele_que_les_regles_laissent_sans_hebergeur_est_une_erreur(
        monkeypatch, capsys, ecarte):
    _openrouter(monkeypatch, tags=[ecarte])
    assert hotes_openrouter.main() == 1
    assert "aucun hébergeur ne remplit les règles" in capsys.readouterr().out


def test_hors_de_la_liste_zdr_un_endpoint_ne_compte_pas(monkeypatch):
    _openrouter(monkeypatch, zdr=["deepinfra/fp8/flex"])
    assert hotes_openrouter.main() == 1


def test_un_seul_hebergeur_est_signale_sans_erreur(monkeypatch, capsys):
    _openrouter(monkeypatch, tags=["deepinfra/fp8", "deepinfra/fp8/flex"])
    assert hotes_openrouter.main() == 0
    assert "un seul hébergeur" in capsys.readouterr().out


def test_un_hebergeur_conforme_mais_pas_admis_est_nomme(monkeypatch, capsys):
    _openrouter(monkeypatch, tags=[*HOTES, "nouveau/fp8"])
    assert hotes_openrouter.main() == 0
    assert "· nouveau/fp8 : 0.3 / 1.2 / ? (pas admis au catalogue)" in capsys.readouterr().out


@pytest.mark.parametrize("cle", ["retainsPrompts", "safetyRetention"])
@pytest.mark.parametrize("valeur", [True, None])
def test_un_hote_qui_n_ecarte_pas_une_conservation_est_nomme(monkeypatch, capsys, cle, valeur):
    _openrouter(monkeypatch, politiques={"parasail": {**_SANS, cle: valeur}})
    assert hotes_openrouter.main() == 1
    assert f"✗ parasail : {cle} n'est pas `false`" in capsys.readouterr().out


@pytest.mark.parametrize("panne, motif", [
    ({"tags": [], "zdr": HOTES}, "aucun endpoint pour"),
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
