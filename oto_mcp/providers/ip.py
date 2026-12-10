"""Registry declaration of the `ip` connector.

Single home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _c

# ip: industrial property, registered trademarks for now. Its own card, not a
# namespace of `droit`: the call reaches INPI (the publisher its licence asks to
# cite), not Légifrance, and INPI's quota is low and shared by every user of the
# data service — opening the card is a choice made for it, not a side effect of
# opening the legal sources.
CONNECTOR = _c(
    "ip", ["ip"], secret_kind="none",
    label="Trademarks (INPI)",
    help="registered trademarks — French, EU and international marks searched by name, "
         "with the goods and services they cover (INPI, read live)",
    href="https://data.inpi.fr",
)

CATEGORY = "Public data"
PUBLISHER = "INPI"
DESCRIPTION = (
    "Registered trademarks from the INPI databases: French, European Union and "
    "international marks searched by the words of their name, filtered by Nice "
    "class and status, and each mark's record with the goods and services it "
    "covers. Read live, nothing kept; not a legal opinion on availability."
)
LOGO_DOMAIN = "inpi.fr"
