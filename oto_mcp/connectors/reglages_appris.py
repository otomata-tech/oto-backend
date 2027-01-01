"""The settings of a described connector kept in `meta` beside its token, and those its probe gives.

A connector whose tokens were set before its description declared a setting keeps that setting in `meta`
(`providers._model._decrit(settings_in_meta=True)`): the encrypted record does not change. When the probe's answer holds
the value (`settings_from_probe={setting: key of the answer}`), nobody has to type it: the reader
(`tools/decrits.py`) reads it once with the token already set, and keeps it here. A value typed by hand is never
replaced: one that is not the token's is refused by the probe.
"""
from __future__ import annotations

from typing import Optional

from .. import access, credentials_store, egress, providers
from ..db import _connect


class LigneChangee(RuntimeError):
    """The vault row is no longer the one the cascade chose: removed or set again meanwhile."""


def fiche(nom: str) -> tuple[access.ChampsResolus, tuple]:
    """`(every field of the account, its vault row)`: the encrypted record and the settings of `meta`, read together
    in ONE row, so that a failed read is never taken for a missing setting. The row is chosen as for any key
    (`access.resolve_credential`)."""
    rc = access.resolve_credential(nom, want="byo")
    porteur = providers.credential_provider(nom)
    lue = credentials_store.get_credential_with_meta(rc.entity_type, rc.entity_id, porteur, rc.account)
    if lue is None:
        raise LigneChangee(nom)
    champs = access.ChampsResolus({**credentials_store.unpack_secret(porteur, lue["secret"]),
                                   **credentials_store.meta_fields(porteur, lue["meta"])})
    champs.titulaire = egress.titulaire_de(rc.entity_type, rc.entity_id)
    return champs, (rc.entity_type, rc.entity_id, rc.account)


def description_de_la_sonde(description: dict, appris: dict[str, str]) -> dict:
    """`description` without the settings the probe gives: what the engine reads to play it before they are known (it
    refuses a call as soon as one declared setting is missing). Left whole without any. `ValueError` when the probe
    itself, an address or a header needs one of them: it could then never be read."""
    if not appris:
        return description
    connecteur = description["connector"]
    sonde = next(f for f in description["functions"] if f["name"] == connecteur["probe"]["function"])
    hors_reglages = str({k: v for k, v in connecteur.items() if k not in ("settings", "description", "errors")})
    cites = set((sonde["call"].get("query_settings") or {}).values())
    pris = sorted(r for r in appris if r in cites or "{" + r + "}" in hors_reglages)
    if pris:
        raise ValueError(f"{connecteur['name']}: the probe needs {', '.join(pris)}, which it is to give")
    restants = [r for r in connecteur["settings"] if r["name"] not in appris]
    reduit = {k: v for k, v in connecteur.items() if k != "settings"}
    return {**description, "connector": {**reduit, **({"settings": restants} if restants else {})},
            "functions": [sonde]}


def de_la_sonde(appris: dict[str, str], reponse) -> dict[str, str]:
    """The settings an answer of the probe gives, as text; one it does not hold is left out."""
    lus = {r: reponse.get(cle) for r, cle in appris.items()} if isinstance(reponse, dict) else {}
    return {r: str(v) for r, v in lus.items() if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v)}


def ranger(nom: str, ligne: Optional[tuple], secrets: dict, valeurs: dict[str, str]) -> None:
    """Keep `valeurs` in the `meta` of `ligne`, for the settings it does not hold, provided it still holds the token
    they were read with (`secrets`): a token set again meanwhile learns its own. Neither the secret, nor `version`,
    nor `set_at` moves."""
    if not ligne or not valeurs:
        return
    porteur = providers.credential_provider(nom)
    entity_type, entity_id, account = ligne
    with _connect() as conn, conn.transaction():
        lue = credentials_store.get_credential_for_update(conn, entity_type, entity_id, porteur, account)
        if lue is None or credentials_store.unpack_secret(porteur, lue["secret"]) != secrets:
            return
        neuves = {r: v for r, v in valeurs.items() if not lue["meta"].get(r)}
        if neuves:
            credentials_store.update_meta(entity_type, entity_id, porteur, account, neuves, conn=conn)
