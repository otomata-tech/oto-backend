"""Les règles de routage OpenRouter (`runner_models.routage`) laissent-elles un hébergeur à
chaque modèle, et ceux qu'elles admettent déclarent-ils toujours ne pas conserver ?

1. Chaque hébergeur de `runner_models.HEBERGEURS` : sa page (`/provider/<hôte>`) déclare
   `retainsPrompts: false` et `safetyRetention: false`.
2. Chaque modèle routé : ses endpoints (`/api/v1/models/<id>/endpoints`) passés aux règles
   du catalogue (hébergeur admis, quantification, prix maximum) et à la liste ZDR
   (`/api/v1/endpoints/zdr`). Aucun ne reste : erreur. Un seul hébergeur : signalé.

Nomme aussi les hébergeurs qui rempliraient ces règles sans être admis au catalogue, et le
prix de chacun ($ par million de jetons : entrée / sortie / cache lu).

Il lit une politique DÉCLARÉE, il ne prouve rien de plus : `verifiedZdr`, que la page porte
aussi, dit si OpenRouter l'a vérifiée.

Lecture publique : ni clé, ni appel à un modèle. Elle dépend du réseau : jouée chaque jour
par `.github/workflows/hotes-openrouter.yml`, jamais en CI ordinaire.

Lancer :  PYTHONPATH=$PWD .venv/bin/python -m scripts.hotes_openrouter
Code de sortie : 1 si un hébergeur admis ne déclare plus sa politique, si un modèle n'a plus
d'hébergeur, ou si une lecture échoue (l'exception le dit) : ne pas savoir n'est pas un
succès. 0 sinon.
"""
from __future__ import annotations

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


def _hote(slug: str) -> str:
    return slug.split("/", 1)[0]


def conforme(endpoint: dict, regles: dict) -> bool:
    """L'endpoint passe-t-il la quantification et le prix maximum des règles ? L'hébergeur
    et la liste ZDR se jugent à part (`main`)."""
    return (endpoint.get("quantization") in regles["quantizations"]
            and all(round(float(endpoint["pricing"][cle]) * 1e6, 6) <= plafond
                    for cle, plafond in regles["max_price"].items()))


def main() -> int:
    erreurs = 0
    print("Hébergeurs admis")
    for hote in runner_models.HEBERGEURS:
        defauts = conservations(hote)
        erreurs += bool(defauts)
        print(f"  {'✗' if defauts else '✓'} {hote}"
              + (f" : {', '.join(defauts)} n'est pas `false`" if defauts else ""))
    zdr = liste_zdr()
    for m in runner_models.MODELES:
        regles = runner_models.routage(m.id)
        if not regles:
            continue
        print(m.id)
        passent = {slug: e for slug, e in servis(m.id).items()
                   if (m.id, slug) in zdr and conforme(e, regles)}
        admis = {slug for slug in passent if _hote(slug) in regles["only"]}
        for slug, e in sorted(passent.items()):
            print(f"  {'✓' if slug in admis else '·'} {slug} : {_prix(e)}"
                  + ("" if slug in admis else " (pas admis au catalogue)"))
        hebergeurs = {_hote(slug) for slug in admis}
        if not hebergeurs:
            erreurs += 1
            print("  ✗ aucun hébergeur ne remplit les règles : ses appels échouent")
        elif len(hebergeurs) == 1:
            print("  ⚠ un seul hébergeur : aucun secours s'il refuse")
    if erreurs:
        print(f"{erreurs} point(s) à corriger dans oto_mcp/runner_models.py")
    return 1 if erreurs else 0


if __name__ == "__main__":
    sys.exit(main())
