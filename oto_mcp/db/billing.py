"""Les tables de facturation du cœur, en LECTURE seule : plus aucun écrivain.

La facturation est tenue par oto-commerce depuis la coupure du cœur (#1097), et son code
est sorti du cœur (#1104). Les tables (`org_subscriptions`, `billing_payments`,
`billing_identities`, `billing_invoices`, `billing_contracts`, `option_comps`) restent
en base jusqu'à leur export puis leur retrait, deux gestes d'exploitation. Un seul lecteur
demeure : l'export de reprise du commerce (`export_commerce`, tant que le commerce
l'appelle).
"""
from __future__ import annotations

from ._conn import _connect

# ── l'export pour la reprise par oto-commerce (#1085) ────────────────────────
#
# ⚠️ TEMPORAIRE : lu par la seule route `service.billing.export`, retirée quand le
# commerce n'appelle plus sa reprise. Les dates sortent en ISO 8601 UTC EXPLICITE, formées
# par PostgreSQL : la fabrique de lignes du store rendrait sinon du texte sans fuseau.

def _utc(col: str) -> str:
    return (f"to_char({col} AT TIME ZONE 'UTC', "
            f"'YYYY-MM-DD\"T\"HH24:MI:SS.US\"+00:00\"') AS {col.rsplit('.', 1)[-1]}")


def export_commerce() -> dict[str, list[dict]]:
    """L'état de facturation entier, bloc par bloc, en une transaction (un seul instantané)."""
    requetes = {
        "subscriptions": (
            "SELECT org_id, provider, plan, status, method, customer_id, mandate_id, "
            f"{_utc('current_period_end')}, {_utc('next_billing_at')}, "
            f"{_utc('grace_until')}, {_utc('canceled_at')}, block_code "
            "FROM org_subscriptions ORDER BY org_id"),
        "contracts": (
            "SELECT org_id, seats, unit_amount, currency, interval, reference, granted_by, "
            f"{_utc('starts_at')}, {_utc('ends_at')} FROM billing_contracts ORDER BY org_id"),
        "option_comps": (
            "SELECT entity_type, entity_id, option, granted_by, "
            f"{_utc('granted_at')}, {_utc('expires_at')} "
            "FROM option_comps ORDER BY entity_type, entity_id, option"),
        "identities": (
            "SELECT org_id, legal_name, country_code, vat_number, address_line, postal_code, "
            "city, billing_email FROM billing_identities ORDER BY org_id"),
        "payments": (
            "SELECT id, org_id, kind, amount, amount_ht, vat_rate_bps, vat_amount, "
            "country_code, vat_scheme, payment_intent_id, payment_id, customer_id, status, "
            f"attempt, {_utc('created_at')} FROM billing_payments ORDER BY id"),
        "invoices": (
            "SELECT id, org_id, payment_ref, kind, status, number, currency, amount_ht, "
            "vat_rate_bps, vat_amount, amount_ttc, vat_scheme, "
            f"{_utc('period_start')}, {_utc('period_end')}, {_utc('issued_at')}, "
            "pdf_filename, encode(pdf, 'base64') AS pdf_base64 "
            "FROM billing_invoices ORDER BY id"),
        "purchase_acceptances": (
            "SELECT sub, org_id, doc_slug, version, ip, user_agent, "
            f"{_utc('accepted_at')} FROM legal_acceptance_events "
            "WHERE context = 'purchase' ORDER BY id"),
    }
    with _connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return {bloc: [dict(r) for r in conn.execute(sql).fetchall()]
                for bloc, sql in requetes.items()}
