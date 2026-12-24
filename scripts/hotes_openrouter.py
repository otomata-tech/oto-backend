"""Les hôtes OpenRouter épinglés servent-ils encore, et déclarent-ils ne pas conserver ?

Juge chaque hôte de `runner_models.Modele.providers` sur trois points :

1. il sert encore ce modèle (`/api/v1/models/<id>/endpoints`) ;
2. son endpoint figure, pour ce modèle, dans la liste ZDR d'OpenRouter
   (`/api/v1/endpoints/zdr`) ;
3. sa page (`/provider/<hôte>`) déclare `retainsPrompts: false` et `safetyRetention: false`.

Il lit une politique DÉCLARÉE, il ne prouve rien de plus : `verifiedZdr`, que la page porte
aussi, dit si OpenRouter l'a vérifiée.

Donne aussi le prix de chacun ($ par million de jetons : entrée / sortie / cache lu).

Lecture publique : ni clé, ni appel à un modèle. Elle dépend du réseau : jouée chaque jour
par `.github/workflows/hotes-openrouter.yml`, jamais en CI ordinaire.

Lancer :  PYTHONPATH=$PWD .venv/bin/python -m scripts.hotes_openrouter
Code de sortie : 0 si tous les hôtes conviennent ; 1 si un hôte manque à l'un des trois
points, ou si une lecture échoue (l'exception le dit) : ne pas savoir n'est pas un succès.
"""
from __future__ import annotations

import functools
import json
import re
import sys

import requests

from oto_mcp import runner_models

_SITE = "https://openrouter.ai"
_PRIX = ("prompt", "completion", "input_cache_read")
#: Ce que la politique d'un hôte doit déclarer FAUX.
_CONSERVATIONS = ("retainsPrompts", "safetyRetention")


def _lire(chemin: str) -> requests.Response:
    r = requests.get(_SITE + chemin, timeout=30)
    r.raise_for_status()
    return r


def servis(modele: str) -> dict[str, dict]:
    """Les endpoints qu'OpenRouter sert pour ce modèle, par slug. Lève si la lecture
    échoue ou ne rend aucun endpoint : une réponse vide ne dit pas « disparu »."""
    endpoints = _lire(f"/api/v1/models/{modele}/endpoints").json()["data"]["endpoints"]
    if not endpoints:
        raise RuntimeError(f"OpenRouter ne rend aucun endpoint pour {modele}")
    return {e["tag"]: e for e in endpoints}


def liste_zdr() -> set[tuple[str, str]]:
    """Les couples (modèle, slug d'endpoint) de la liste ZDR d'OpenRouter. Lève si elle est vide."""
    endpoints = _lire("/api/v1/endpoints/zdr").json()["data"]
    if not endpoints:
        raise RuntimeError("OpenRouter rend une liste ZDR vide")
    return {(e["model_id"], e["tag"]) for e in endpoints}


def conservations(hote: str) -> list[str]:
    """Les conservations que cet hôte ne déclare pas écarter (vide = aucune). La politique
    est un objet JSON échappé dans la page, à la suite du slug de l'hôte ; introuvable ou
    incomplète, elle lève."""
    page = _lire(f"/provider/{hote}").text.replace('\\"', '"')
    trouve = re.search(rf'"slug":"{re.escape(hote)}"[^{{}}]*"dataPolicy":(\{{[^{{}}]*\}})', page)
    if not trouve:
        raise RuntimeError(f"politique de données introuvable sur la page de {hote}")
    politique = json.loads(trouve[1])
    return [cle for cle in _CONSERVATIONS if politique[cle] is not False]


def _prix(endpoint: dict) -> str:
    return " / ".join(f"{float(endpoint['pricing'][cle]) * 1e6:.4g}"
                      if endpoint["pricing"].get(cle) is not None else "?" for cle in _PRIX)


def main() -> int:
    refuses = 0
    zdr = liste_zdr()
    politique = functools.cache(conservations)
    for m in runner_models.MODELES:
        if not m.providers:
            continue
        print(m.id)
        ici = servis(m.id)
        for slug in m.providers:
            defauts = [f"{cle} n'est pas `false`" for cle in politique(slug.split("/", 1)[0])]
            if slug not in ici:
                defauts.append("ne sert plus ce modèle")
            if (m.id, slug) not in zdr:
                defauts.append("absent de la liste ZDR")
            if defauts:
                refuses += 1
                print(f"  ✗ {slug} : {', '.join(defauts)}")
            else:
                print(f"  ✓ {slug} : {_prix(ici[slug])}")
    if refuses:
        print(f"{refuses} hôte(s) épinglé(s) à remplacer dans oto_mcp/runner_models.py")
    return 1 if refuses else 0


if __name__ == "__main__":
    sys.exit(main())
