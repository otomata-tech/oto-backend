"""Les formulaires PUBLICS d'un tableau et leurs liens : `datastore_forms`,
`datastore_form_links` (`docs/datastore.md` §Formulaires publics).

NON aplati dans `db.*` : les appelants écrivent `db.formulaires.<fn>` — `creer`,
`lister`… sont trop communs pour la surface plate.

Ce module ne juge rien : la forme d'un formulaire et le droit de le poser se décident
dans `datastore/formulaires.py` et la capacité. Il garde trois choses que seule la base
sait tenir à plusieurs processus : le PLAFOND du jour (`prendre_une_place`, un seul
`UPDATE … RETURNING`), l'usage UNIQUE d'un lien (`consommer`), et l'unicité du lien
public vivant (index partiel `uq_datastore_form_links_public`).
"""
from __future__ import annotations

import json
from typing import Optional

from ._conn import _connect

#: Sans les pages (jusqu'à un million de caractères chacune) : une liste ne les porte
#: jamais — seulement si un brouillon attend (`has_draft`).
_FORM = ("id, org_id, ns_id, title, page_rev, published_at, version_note, draft_rev, "
         "(draft_page IS NOT NULL) AS has_draft, fields, hidden, prefill, trigger_id, "
         "daily_cap, day_start, day_count, expires_at, closed_at, created_by, created_at, "
         "updated_at")
_LIEN = ("id, form_id, row_id, token_enc, single_use, expires_at, used_at, submissions, "
         "revoked_at, created_by, created_at")

#: Les colonnes qu'une mise à jour peut toucher — rien d'autre (jamais `org_id`, `ns_id`).
MODIFIABLES = ("title", "page", "fields", "hidden", "prefill", "trigger_id",
               "daily_cap", "expires_at")
_JSON = ("fields", "hidden")


def _val(col: str, v):
    return json.dumps(v) if col in _JSON and v is not None else v


def creer(*, org_id: int, ns_id: int, title: str, page: str, fields: list,
          hidden: dict, prefill: bool, trigger_id: Optional[int],
          daily_cap: int, expires_at, created_by: str) -> dict:
    """La page naît BROUILLON (`draft_rev` 1) : rien n'est en ligne avant `publier`."""
    with _connect() as conn:
        return dict(conn.execute(
            f"INSERT INTO datastore_forms (org_id, ns_id, title, draft_page, draft_rev, "
            f"fields, hidden, prefill, trigger_id, daily_cap, expires_at, created_by) "
            f"VALUES (%s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s) RETURNING {_FORM}",
            (int(org_id), int(ns_id), title, page, json.dumps(fields), json.dumps(hidden),
             bool(prefill), trigger_id, int(daily_cap), expires_at,
             created_by)).fetchone())


def lire(form_id: int, *, avec_page: bool = False) -> Optional[dict]:
    cols = _FORM + (", page, draft_page" if avec_page else "")
    with _connect() as conn:
        r = conn.execute(f"SELECT {cols} FROM datastore_forms WHERE id = %s",
                         (int(form_id),)).fetchone()
        return dict(r) if r else None


def lister(org_id: int, ns_id: Optional[int] = None) -> list[dict]:
    clauses, params = ["org_id = %s"], [int(org_id)]
    if ns_id is not None:
        clauses.append("ns_id = %s")
        params.append(int(ns_id))
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT {_FORM} FROM datastore_forms WHERE {' AND '.join(clauses)} "
            "ORDER BY id DESC LIMIT 200", params).fetchall()]


def modifier(form_id: int, changes: dict) -> Optional[dict]:
    """`page` s'écrit au BROUILLON (`draft_page`, `draft_rev` + 1) : la page en ligne
    ne change que par `publier`. Le reste (champs, titre, plafond…) vaut tout de suite."""
    cols = [c for c in changes if c in MODIFIABLES]
    if not cols:
        return lire(form_id)
    sets = ", ".join(f"{'draft_page' if c == 'page' else c} = %s" for c in cols)
    if "page" in cols:
        sets += ", draft_rev = draft_rev + 1"
    with _connect() as conn:
        r = conn.execute(
            f"UPDATE datastore_forms SET {sets}, updated_at = now() WHERE id = %s "
            f"RETURNING {_FORM}",
            (*[_val(c, changes[c]) for c in cols], int(form_id))).fetchone()
        return dict(r) if r else None


def publier(form_id: int, *, expected_rev: int, note: Optional[str]) -> Optional[dict]:
    """Promeut le brouillon VU (`draft_rev` = `expected_rev`) en page en ligne et le
    vide, d'un seul ordre ; None si aucun brouillon ou s'il a changé (l'appelant relit
    pour dire lequel). `draft_rev` ne recule jamais : un vieux numéro ne retombe pas
    sur un brouillon plus récent."""
    with _connect() as conn:
        r = conn.execute(
            "UPDATE datastore_forms SET page = draft_page, page_rev = draft_rev, "
            "published_at = now(), version_note = %s, draft_page = NULL, "
            "updated_at = now() WHERE id = %s AND draft_page IS NOT NULL "
            f"AND draft_rev = %s RETURNING {_FORM}",
            (note, int(form_id), int(expected_rev))).fetchone()
        return dict(r) if r else None


def jeter_brouillon(form_id: int) -> Optional[dict]:
    """Jette le brouillon (la page en ligne reste) ; None s'il n'y en avait pas."""
    with _connect() as conn:
        r = conn.execute(
            "UPDATE datastore_forms SET draft_page = NULL, updated_at = now() "
            f"WHERE id = %s AND draft_page IS NOT NULL RETURNING {_FORM}",
            (int(form_id),)).fetchone()
        return dict(r) if r else None


def fermer(form_id: int, *, rouvrir: bool = False) -> Optional[dict]:
    """Fermer pose `closed_at` (rien n'est détruit) ; rouvrir le retire."""
    with _connect() as conn:
        r = conn.execute(
            "UPDATE datastore_forms SET closed_at = "
            + ("NULL" if rouvrir else "COALESCE(closed_at, now())")
            + f", updated_at = now() WHERE id = %s RETURNING {_FORM}",
            (int(form_id),)).fetchone()
        return dict(r) if r else None


# ── Plafond du jour ────────────────────────────────────────────────────────────────

def prendre_une_place(form_id: int) -> bool:
    """Prend UNE réception du jour (UTC), ou False si le plafond est atteint. Un seul
    ordre : le compteur repart à 1 quand le jour a changé."""
    with _connect() as conn:
        return conn.execute(
            "UPDATE datastore_forms SET "
            " day_count = CASE WHEN day_start = (now() AT TIME ZONE 'UTC')::date "
            "                  THEN day_count + 1 ELSE 1 END, "
            " day_start = (now() AT TIME ZONE 'UTC')::date "
            "WHERE id = %s AND (day_start IS DISTINCT FROM (now() AT TIME ZONE 'UTC')::date "
            "                   OR day_count < daily_cap) RETURNING id",
            (int(form_id),)).fetchone() is not None


def rendre_une_place(form_id: int) -> None:
    """La réception n'a rien écrit : sa place revient au jour."""
    with _connect() as conn:
        conn.execute("UPDATE datastore_forms SET day_count = GREATEST(day_count - 1, 0) "
                     "WHERE id = %s AND day_start = (now() AT TIME ZONE 'UTC')::date",
                     (int(form_id),))


# ── Liens ──────────────────────────────────────────────────────────────────────────

def creer_lien(*, form_id: int, row_id: Optional[str], token_hash: str,
               single_use: bool, expires_at, created_by: str) -> dict:
    with _connect() as conn:
        return dict(conn.execute(
            f"INSERT INTO datastore_form_links (form_id, row_id, token_hash, single_use, "
            f"expires_at, created_by) VALUES (%s, %s, %s, %s, %s, %s) RETURNING {_LIEN}",
            (int(form_id), row_id, token_hash, bool(single_use), expires_at,
             created_by)).fetchone())


def sceller_lien(link_id: int, token_enc: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE datastore_form_links SET token_enc = %s WHERE id = %s",
                     (token_enc, int(link_id)))


def prolonger_lien(link_id: int, expires_at) -> dict:
    """Une nouvelle échéance, même adresse."""
    with _connect() as conn:
        return dict(conn.execute(
            f"UPDATE datastore_form_links SET expires_at = %s WHERE id = %s RETURNING {_LIEN}",
            (expires_at, int(link_id))).fetchone())


def lien_public(form_id: int) -> Optional[dict]:
    """Le lien public non révoqué, échu compris (`expired`, jugé par la base)."""
    with _connect() as conn:
        r = conn.execute(
            f"SELECT {_LIEN}, COALESCE(expires_at <= now(), FALSE) AS expired FROM datastore_form_links WHERE form_id = %s "
            "AND row_id IS NULL AND revoked_at IS NULL", (int(form_id),)).fetchone()
        return dict(r) if r else None


def liens(form_id: int) -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT {_LIEN} FROM datastore_form_links WHERE form_id = %s "
            "ORDER BY id DESC LIMIT 500", (int(form_id),)).fetchall()]


def par_empreinte(token_hash: str, *, avec_page: bool = False) -> Optional[dict]:
    """Le lien ET son formulaire, ou None. Révoqué compris : l'appelant dit pourquoi.
    La `page` (la version PUBLIÉE, jamais le brouillon) seulement si on la sert."""
    with _connect() as conn:
        r = conn.execute(
            "SELECT l.id AS link_id, l.row_id, l.single_use, l.expires_at AS link_expires_at, "
            "l.used_at, l.revoked_at, f.id, f.org_id, f.ns_id, f.title, f.fields, "
            "f.hidden, f.prefill, f.trigger_id, f.daily_cap, f.expires_at, "
            "f.closed_at, f.created_by, f.page_rev, (f.page IS NOT NULL) AS published, "
            + ("f.page, " if avec_page else "") +
            # Échu, jugé par la BASE : les dates sortent du pool en texte nu
            # (`_conn._str_dict_row`), une comparaison en Python se tromperait.
            "(f.expires_at IS NOT NULL AND f.expires_at <= now()) AS form_expired, "
            "(l.expires_at IS NOT NULL AND l.expires_at <= now()) AS link_expired "
            "FROM datastore_form_links l "
            "JOIN datastore_forms f ON f.id = l.form_id WHERE l.token_hash = %s",
            (token_hash,)).fetchone()
        return dict(r) if r else None


def revoquer_lien(form_id: int, link_id: int) -> bool:
    with _connect() as conn:
        return conn.execute(
            "UPDATE datastore_form_links SET revoked_at = now() WHERE id = %s "
            "AND form_id = %s AND revoked_at IS NULL RETURNING id",
            (int(link_id), int(form_id))).fetchone() is not None


def consommer(link_id: int) -> bool:
    """L'usage unique, tenu par la base : vrai pour UN seul appelant."""
    with _connect() as conn:
        return conn.execute(
            "UPDATE datastore_form_links SET used_at = now() WHERE id = %s "
            "AND used_at IS NULL AND revoked_at IS NULL RETURNING id",
            (int(link_id),)).fetchone() is not None


def rendre(link_id: int) -> None:
    """L'écriture a échoué : le lien à usage unique n'a pas servi."""
    with _connect() as conn:
        conn.execute("UPDATE datastore_form_links SET used_at = NULL WHERE id = %s",
                     (int(link_id),))


def compter_reception(link_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE datastore_form_links SET submissions = submissions + 1, "
                     "used_at = COALESCE(used_at, now()) WHERE id = %s", (int(link_id),))
