"""Registry declaration of the `nextmotion` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _c

# nextmotion: aesthetic-medicine clinic management, ADMINISTRATIVE side, read and
# write (clinics, practitioners, calendar, catalogue, sales, leads,
# calls and messages, statistics, stock, settings), plus the patient's IDENTITY.
# keyed api_key (Bearer), BYO only: a key acts on behalf of the
# user of the application that generated it, on the clinics where they are
# employed — a platform key would make no sense.
#
# ⚠️ Vendor of software that HOSTS HEALTH DATA. Medical content (visits,
# consultations, treatments, prescriptions, history, consent signatures) is served by
# `nextmotion_dossier` ONLY, read only, to the org's members on a direct call, each read
# logged per patient (`lectures_sensibles`); photos, recordings and documents as
# metadata only.
# Everything that goes out passes through an allowlist, so does everything that comes
# in, and every write is a preview (`dry_run`) unless told otherwise. The patient's
# identity is served only by `nextmotion_patient`, under the same rule as the record;
# elsewhere the patient is just an id — see `tools/nextmotion.py`.
#
# Eight modules, one key: the tools of `nextmotion.py` and its siblings, mounted
# together by `modules`. No tool of the connector leaves its error message in the call
# log nor in Sentry (`erreurs_tues`): only its code is kept. Served without retention
# (`sans_conservation`): a tool's result reaches its caller and is not kept afterwards,
# except the aggregates of `conserves`; `search`, `data` and `patient_id` are
# fingerprinted in the call log.
CONNECTOR = _c(
    "nextmotion", ["nextmotion"], auth_modes={"byo_user", "byo_org"}, keyed=True,
    secret_kind="api_key", label="Nextmotion",
    help="aesthetic clinic: calendar, catalogue, quotes, invoices, payments, leads, "
         "statistics, stock, settings — read and write; patient identity and the "
         "medical record (read only) for the org's members",
    href="https://www.nextmotion.net",
    modules=("nextmotion", "nextmotion_catalogue", "nextmotion_agenda",
             "nextmotion_ventes", "nextmotion_crm", "nextmotion_patient",
             "nextmotion_analyse", "nextmotion_dossier"),
    erreurs_tues=True,
    sans_conservation=True,
    conserves=("nextmotion_statistics", "nextmotion_catalog", "nextmotion_product",
               "nextmotion_clinic", "nextmotion_practitioner", "nextmotion_setting"),
    args_empreintes=("search", "data", "patient_id"),
)

CATEGORY = "Custom & industry apps"
PUBLISHER = "Nextmotion"
LOGO_DOMAIN = "nextmotion.net"

DESCRIPTION = (
    "The administrative side of an aesthetic-medicine clinic managed with "
    "Nextmotion, read and write: clinics, practitioners, calendar (rooms, "
    "devices, slots, absences, appointments, online requests, free slots), "
    "catalogue and packages, quotes, invoices, credit notes and payments, leads, calls and "
    "messages, revenue statistics, stock, templates and settings; patient base "
    "and device utilization as aggregates. Every write is a preview first. "
    "Patient identity (record, search, creation, modification) and the medical "
    "record (visits, consultations, treatments, prescriptions, history, consent "
    "signatures, read only) are served to the org's members, on a direct call "
    "by a person, each patient served logged; photos and recordings as metadata only."
)
