"""Le modèle de transcription est-il encore CELUI qu'on nomme ?

Un modèle retiré par Mistral est soit refusé (`400 invalid_model`), soit servi par son
remplaçant sous l'ancien nom (docs.mistral.ai/inference/model-lifecycle, lu le
29/12/2026). Le second cas ne se voit pas : l'audio partirait vers un modèle que personne
n'a choisi. Trois gardes, sur le modèle lui-même, jamais sur une date :

1. **Avant l'envoi** (`refus`), la liste des modèles de la clé (`GET /v1/models`, non
   facturée, aucune donnée envoyée) doit porter le nom exact, et cette entrée ne doit pas
   avoir pour alias un AUTRE modèle. Un alias a sa propre entrée dans cette liste : la
   seule présence du nom ne prouve donc pas qu'il désigne encore le même modèle.
2. **À la réponse** (`controler_reponse`), le modèle nommé doit être celui demandé. Cet
   audio-là est déjà parti ; aucun autre ne part ensuite de ce process. **Que faire** :
   vérifier chez Mistral ce que le nom désigne, puis relivrer. Un simple redémarrage
   rouvrirait l'envoi sans que rien soit vérifié.
3. **Au refus** (`est_modele_refuse`), un `invalid_model` est dit pour ce qu'il est.

Les champs `deprecation` et `deprecation_replacement_model` annoncent une fin : ils ne
prouvent pas qu'elle a eu lieu, et n'arrêtent rien. Une liste injoignable ou illisible non
plus : on transcrit, sans rien retenir.

État en mémoire, par process : la liste relue au plus toutes les `BON_S` par clé (elle
dépend de la clé), un refus relu plus tôt (`REFUS_S`) pour qu'une liste incomplète ne
coupe pas la transcription des heures durant.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from typing import Any, Optional

from .journal_erreurs import type_de

logger = logging.getLogger(__name__)

BON_S = 3 * 3600
REFUS_S = 10 * 60

ABSENT = "absent de la liste des modèles"
REDIRIGE = "désigne un autre modèle"
REFUSE = "refusé par le fournisseur"

_verrou = threading.Lock()
#: Empreinte de la clé → (expiration, cause du refus ou None).
_par_cle: dict[str, tuple[float, Optional[str]]] = {}
#: Une réponse a nommé un autre modèle : vrai pour toutes les clés, jusqu'au redémarrage.
#: La liste ne l'a pas montré, la relire ne lèverait donc aucun doute.
_reponse_redirigee = False


def modele() -> str:
    """Le modèle demandé : la version datée qu'oto-core épingle."""
    from oto.tools.mistral.transcription import DEFAULT_TRANSCRIPTION_MODEL
    return DEFAULT_TRANSCRIPTION_MODEL


def _meme_modele(nom: str, attendu: str) -> bool:
    """`nom` peut-il désigner `attendu` ? Le nom lui-même, un alias flottant (`-latest`),
    ou une graphie de la même version datée de la même famille (`voxtral-mini-…-2602`,
    `-26-02`) : une autre famille du même mois est un autre modèle."""
    if nom == attendu or nom.endswith("-latest"):
        return True
    date = re.search(r"^(.+)-(\d{2})(\d{2})$", attendu)
    return bool(date and re.fullmatch(
        rf"{re.escape(date[1])}(-.+)?-{date[2]}-?{date[3]}", nom))


def _lire(liste: Any, attendu: str) -> Optional[str]:
    """La cause du refus, `None` si le modèle est bien là. `ValueError` si la liste ne se
    lit pas (vide comprise) : elle ne dit alors rien du modèle."""
    entrees = liste.get("data") if isinstance(liste, dict) else None
    if not isinstance(entrees, list) or not entrees \
            or not all(isinstance(e, dict) and isinstance(e.get("id"), str) for e in entrees):
        raise ValueError("liste des modèles illisible")
    siennes = [e for e in entrees if e["id"] == attendu]
    if not siennes:
        return ABSENT
    for entree in siennes:
        for alias in entree.get("aliases") or []:
            if isinstance(alias, str) and not _meme_modele(alias, attendu):
                return REDIRIGE
    return None


def _alerter(attendu: str, cause: str) -> None:
    """Au journal ET au suivi d'erreurs, comme les autres défauts dits hors requête
    (`guide_store._alerte`) : le journal seul n'a pas de destinataire."""
    message = f"transcription : le modèle {attendu} est {cause}, l'audio n'est plus envoyé"
    if cause == REDIRIGE:
        message = f"transcription : {attendu} {cause}, l'audio n'est plus envoyé"
    logger.error(message)
    try:
        import sentry_sdk
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("oto.transcription", "modele")
            sentry_sdk.capture_message(message, level="error")
    # noqa: SILENT — le suivi d'erreurs indisponible n'empêche pas le refus
    except Exception:
        pass


def _empreinte(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def _retenir(api_key: str, cause: Optional[str]) -> None:
    maintenant = time.monotonic()
    with _verrou:
        for vieille in [k for k, (fin, _) in _par_cle.items() if fin <= maintenant]:
            del _par_cle[vieille]
        _par_cle[_empreinte(api_key)] = (
            maintenant + (BON_S if cause is None else REFUS_S), cause)


def _message() -> str:
    return (f"La transcription est arrêtée : Mistral ne propose plus le modèle {modele()}, "
            "ou l'a remplacé par un autre. L'audio n'a pas été envoyé et rien n'est "
            "facturé. Recommencer n'y changera rien ; le défaut est signalé.")


def refus(client: Any, api_key: str) -> Optional[str]:
    """Le message à rendre SANS envoyer l'audio, ou `None` : on transcrit."""
    if _reponse_redirigee:
        return _message()
    with _verrou:
        connu = _par_cle.get(_empreinte(api_key))
    if connu is not None and connu[0] > time.monotonic():
        return _message() if connu[1] else None
    try:
        cause = _lire(client.list_models(), modele())
    except Exception as e:  # noqa: BLE001 — sans liste lisible, on transcrit
        logger.warning("transcription : modèle non vérifié, la liste n'a pas pu être lue "
                       "(%s) ; l'audio est envoyé", type_de(e))
        return None
    _retenir(api_key, cause)
    if cause is None:
        return None
    _alerter(modele(), cause)
    return _message()


def controler_reponse(nomme: Any) -> None:
    """Compare le modèle que la réponse nomme à celui demandé. Un autre : alerte, et plus
    aucun audio ne part. Une réponse muette ne prouve rien."""
    global _reponse_redirigee
    if not isinstance(nomme, str) or not nomme or _meme_modele(nomme, modele()):
        return
    with _verrou:
        deja, _reponse_redirigee = _reponse_redirigee, True
    if not deja:
        _alerter(modele(), REDIRIGE)


def est_modele_refuse(e: Any) -> bool:
    """Mistral refuse-t-il le MODÈLE (`invalid_model`), et non le fichier ? Lu dans un
    champ du corps, jamais dans son texte, qui peut citer le nom du fichier."""
    corps = getattr(e, "body", None)
    if not isinstance(corps, dict):
        return False
    erreur = corps.get("error")
    champs = [corps, erreur] if isinstance(erreur, dict) else [corps]
    return any(c.get(k) == "invalid_model" for c in champs for k in ("type", "code", "error"))


def noter_refus(api_key: str) -> str:
    """Un `invalid_model` après l'envoi : retenu pour cette clé, signalé, et dit."""
    _retenir(api_key, REFUSE)
    _alerter(modele(), REFUSE)
    return (f"La transcription est arrêtée : Mistral refuse désormais le modèle {modele()}. "
            "Rien n'a été écrit. Recommencer n'y changera rien ; le défaut est signalé.")
