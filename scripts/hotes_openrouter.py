"""Les hôtes OpenRouter épinglés servent-ils encore leurs modèles ?

Compare `runner_models.Modele.providers` à ce qu'OpenRouter sert aujourd'hui, et donne
le prix de chaque hôte ($ par million de jetons : entrée / sortie / cache lu). Un hôte
peut cesser de servir un modèle sans prévenir : la liste perd alors un secours, et rien
d'autre ici ne le relève.

Lecture publique : ni clé, ni appel à un modèle. Elle dépend du réseau : à lancer à la
main, jamais en CI ordinaire.

Lancer :  PYTHONPATH=$PWD .venv/bin/python -m scripts.hotes_openrouter
Code de sortie : 0 si tous les hôtes servent, 1 si au moins un a disparu.
"""
from __future__ import annotations

import sys

import requests

from oto_mcp import runner_models

_URL = "https://openrouter.ai/api/v1/models/{}/endpoints"
_PRIX = ("prompt", "completion", "input_cache_read")


def servis(modele: str) -> dict[str, dict]:
    """Les endpoints qu'OpenRouter sert pour ce modèle, par slug. Lève si la lecture
    échoue ou ne rend aucun endpoint : une réponse vide ne dit pas « disparu »."""
    r = requests.get(_URL.format(modele), timeout=30)
    r.raise_for_status()
    endpoints = r.json()["data"]["endpoints"]
    if not endpoints:
        raise RuntimeError(f"OpenRouter ne rend aucun endpoint pour {modele}")
    return {e["tag"]: e for e in endpoints}


def _prix(endpoint: dict) -> str:
    return " / ".join(f"{float(endpoint['pricing'][cle]) * 1e6:.4g}"
                      if endpoint["pricing"].get(cle) is not None else "?" for cle in _PRIX)


def main() -> int:
    disparus = 0
    for m in runner_models.MODELES:
        if not m.providers:
            continue
        print(m.id)
        ici = servis(m.id)
        for slug in m.providers:
            if slug in ici:
                print(f"  ✓ {slug} : {_prix(ici[slug])}")
            else:
                disparus += 1
                print(f"  ✗ {slug} : ne sert plus ce modèle")
    if disparus:
        print(f"{disparus} hôte(s) épinglé(s) à remplacer dans oto_mcp/runner_models.py")
    return 1 if disparus else 0


if __name__ == "__main__":
    sys.exit(main())
