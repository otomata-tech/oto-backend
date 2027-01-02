"""Les clés de réglage que le code LIT, par connecteur (`connector_settings`, et le coffre
pour les secrets d'application de l'instance).

Une clé absente d'ici n'a aucun lecteur : `oto_admin_connector_setting` la refuse, et le
journal des appels la masque (`journal_reglages`). `tests/test_cles_de_reglage.py` compare
cette table aux constantes des modules qui lisent, et échoue sur un nouveau lecteur.
"""
from __future__ import annotations

import re

#: Lues pour tout connecteur, à l'échelle de la plateforme, d'une org ou d'une équipe.
COMMUNES = frozenset({"cardinality", "personal_key", "access_level",
                      "runner.org_key_required"})

_APPLICATION = frozenset({"client_id", "client_secret"})

PAR_CONNECTEUR: dict[str, frozenset] = {
    "hubspot": _APPLICATION | {"user_client_id", "user_client_secret"},
    "jefacture": _APPLICATION,
    "linkedin_ads": _APPLICATION,
    "mento": _APPLICATION,
    "microsoft": _APPLICATION,
    "sellsy": _APPLICATION,
    "slack": _APPLICATION | {"signing_secret"},
    "stripe": _APPLICATION | {"authorize_url"},
    "instagram_meta": frozenset({"app_id", "app_secret"}),
    "meta_ads": frozenset({"app_id", "app_secret", "config_id"}),
    "planity": frozenset({"firebase_api_key", "firebase_app_id", "rest_api"}),
    "apify": frozenset({"default_max_charge_usd", "max_charge_cap_usd", "charge_cap_usd",
                        "byok_charge_cap_usd"}),
    "elevenlabs": frozenset({"platform.ops"}),
    "forager": frozenset({"platform.ops"}),
    "pipecorn": frozenset({"platform.ops"}),
}

#: Les clés formées avec l'adresse de retour d'une instance : la forme, et son nom.
PAR_ADRESSE: dict[str, tuple[re.Pattern, str]] = {
    "ubersuggest": (re.compile(r"client_id@https?://[A-Za-z0-9.-]+(?::\d+)?"
                               r"/api/ubersuggest/oauth/callback"),
                    "client_id@<this instance's Ubersuggest callback address>"),
}

CLES = COMMUNES.union(*PAR_CONNECTEUR.values())


def est_lue(connector: str, key: str) -> bool:
    if key in COMMUNES or key in PAR_CONNECTEUR.get(connector, ()):
        return True
    forme = PAR_ADRESSE.get(connector)
    return forme is not None and bool(forme[0].fullmatch(key))


def nommees(connector: str) -> str:
    """Les clés de `connector`, pour un refus."""
    propres = sorted(PAR_CONNECTEUR.get(connector, ()))
    if connector in PAR_ADRESSE:
        propres.append(PAR_ADRESSE[connector][1])
    return ", ".join(f"`{k}`" for k in [*propres, *sorted(COMMUNES)])
