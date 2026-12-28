"""HubSpot — push the rows of a table as contacts or companies, BY REFERENCE.

Second module of the connector (`hubspot` holds objects, lists and properties): it only
carries `hubspot_push_rows`. `hubspot_object op=create|update` took the record as
ARGUMENTS (`properties={"email": …, "firstname": …}`), one person per call. Here
the agent designates rows; the server reads them, creates or updates, associates, files into
a list, writes the HubSpot id and the state back on each row, and only returns
counts. The shared mechanics live in `datastore/par_reference.py`.

**Match without guessing.** Does a record already exist? We ask
HubSpot by the uniqueness property (`email` for a contact, `domain` for a
company), in ONE `IN` search call for the whole batch — never one call per row
(a private app's ceiling is 190 requests / 10 s). Two records for the
same value: the row fails (`hubspot_ambiguous_match`) rather than picking one.
A row that already carries its HubSpot id designates that record, without a search.

**An existing record is not touched by default** (`on_existing="skip"`): a customer CRM is not
rewritten with the values of a table without being asked (`update`), and the
answer says how many existing records were left intact and how to update them. Two
rows of the same batch with the same matching value designate ONE record: the
second finds the one the first just created.

**Every HubSpot id is judged before the first write**: `list_id` refuses the call, a row
whose own id or association id is not one is failed (`hubspot_id_malformed`,
`hubspot_association_id_malformed`) and the others go on. **A batch cut short still
answers its receipt**: `stopped` says why, `remaining` counts the rows not attempted, and
the row whose write got no answer is failed as `hubspot_unconfirmed`, to be checked in
HubSpot before it is retried.
"""
from __future__ import annotations

from typing import Literal, Optional, Union

from fastmcp import FastMCP

from .. import error_taxonomy, interrupted_write, path_ids, session_org
from ..connectors import health as connector_health
from ..datastore import par_reference as pr
from ..datastore.identite import AdresseJson as Adresse
from ..auth import hubspot as hubspot_auth
from . import hubspot_associate
from .hubspot import _scope_refusal
from .hubspot_scopes import unknown_properties

#: The property that says "it's the same record", per object type.
CLE_PAR_DEFAUT = {"contacts": "email", "companies": "domain"}
CREE, MAJ, EXISTE, ECHEC = "created", "updated", "exists", "failed"
#: HubSpot caps a search page, and a list of `IN` values, at 100.
_PAGE = 100


def _cle(v) -> Optional[str]:
    """The matching value, compared case-insensitively (HubSpot stores emails and
    domains in lowercase)."""
    if v is None:
        return None
    s = str(v).strip().lower()
    return s or None


def _constantes(constants, mapping: dict[str, str]) -> dict:
    """The FIXED properties of a batch (`lifecyclestage`, an import batch…), written
    on every record. Not a column: a value known to the caller, which
    says nothing about a person. A property that is both fixed and read from a column is
    refused rather than silently arbitrated."""
    if constants is None:
        return {}
    if not isinstance(constants, dict):
        raise pr.refus("hubspot_constants_shape",
                       "`constants` is an object {property: value}. Nothing was sent.")
    doublons = sorted(k for k in constants if k in mapping)
    if doublons:
        raise pr.refus("hubspot_constant_mapped",
                       f"propert(y/ies) both fixed and read from a column: "
                       f"{', '.join(doublons)}. Nothing was sent.")
    out: dict = {}
    for k, v in constants.items():
        if not (isinstance(k, str) and k) or not isinstance(v, (str, int, float, bool)):
            raise pr.refus("hubspot_constants_shape",
                           "`constants`: non-empty names, scalar values. "
                           "Nothing was sent.")
        out[k] = ("true" if v else "false") if isinstance(v, bool) else v
    return out


def _proprietes(ligne: dict, mapping: dict[str, str]) -> tuple[dict, Optional[str]]:
    props: dict = {}
    for prop, colonne in mapping.items():
        v = pr.valeur(ligne, colonne)
        if v is None:
            continue
        if isinstance(v, bool):
            props[prop] = "true" if v else "false"
        elif isinstance(v, (str, int, float)):
            props[prop] = v
        elif isinstance(v, list) and all(isinstance(x, (str, int, float)) for x in v):
            # A HubSpot multi-select property is written `a;b;c`.
            props[prop] = ";".join(str(x) for x in v)
        else:
            return {}, "unsupported_value"
    return props, None


def _id_mal_forme(connu, vers_id) -> Optional[str]:
    """The code of a row whose ids, read from the table, are not HubSpot ids."""
    for valeur, code in ((connu, "hubspot_id_malformed"),
                         (vers_id, "hubspot_association_id_malformed")):
        if valeur is not None and not path_ids.WORD.fullmatch(valeur):
            return code
    return None


def _echec_d_ecriture(e: Exception, object_type: str) -> tuple[str, Optional[str], list[str]]:
    """`(the row's code, what stops the batch or None, properties HubSpot lacks)` of an
    error raised by a record's write or its association."""
    from oto.tools.common.errors import UpstreamHTTPError
    if error_taxonomy._refused_identifier(e) is not None:
        return "hubspot_id_malformed", None, []
    if not isinstance(e, UpstreamHTTPError):
        lu = interrupted_write.read(e)
        return ("hubspot_unconfirmed" if lu.unconfirmed else lu.code), lu.code, []
    if _scope_refusal(e, object_type) is not None:
        return "hubspot_missing_scopes", "hubspot_missing_scopes", []
    inconnues = unknown_properties(e)
    if inconnues:
        # A mapped column HubSpot does not have: every row carries it, every row would
        # fail the same way — one stop, named.
        return "hubspot_property_doesnt_exist", "hubspot_property_doesnt_exist", inconnues
    code = "hubspot_conflict" if e.status_code == 409 else f"hubspot_http_{e.status_code}"
    if e.status_code in (401, 429):
        return code, "rate_limited" if e.status_code == 429 else code, []
    return code, None, []


def _avis_existants(n: int, on_existing: str) -> dict:
    """What the answer says about existing records left intact: how many, and how to
    update them. Nothing when none were."""
    if not n:
        return {}
    return {"existing_left_untouched": (
        f"{n} record(s) already in HubSpot were left untouched (on_existing="
        f"'{on_existing}'): their rows got status `exists` and their HubSpot id. "
        "To overwrite them with the row values, call again on those rows with "
        "on_existing='update'.")}


def _avis_mal_formes(n: int) -> dict:
    """What to write in the table instead of the ids refused. Nothing when none were."""
    if not n:
        return {}
    return {"malformed_ids": (f"{n} row(s) hold a HubSpot id that is not one: nothing was sent "
                              f"for them. {hubspot_associate.NOT_AN_ADDRESS}")}


def register(mcp: FastMCP) -> None:
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.hubspot.client import HubSpotClient

    def _client() -> HubSpotClient:
        key = hubspot_auth.bearer()
        return HubSpotClient(api_key=key)

    def _existants(c: HubSpotClient, object_type: str, prop: str,
                   valeurs: list[str]) -> dict[str, list[str]]:
        """{value: [ids]} for the values already present in HubSpot."""
        trouves: dict[str, list[str]] = {}
        for i in range(0, len(valeurs), _PAGE):
            tranche = valeurs[i:i + _PAGE]
            after = None
            while True:
                page = c.search_objects(
                    object_type, filters=[{"propertyName": prop, "operator": "IN",
                                           "values": tranche}],
                    properties=[prop], limit=_PAGE, after=after) or {}
                for rec in page.get("results") or []:
                    cle = _cle((rec.get("properties") or {}).get(prop))
                    if cle is not None:
                        trouves.setdefault(cle, []).append(str(rec.get("id")))
                after = ((page.get("paging") or {}).get("next") or {}).get("after")
                if not after:
                    break
        return trouves

    def _associer(c: HubSpotClient, object_type: str, object_id: str,
                  vers: str, vers_id: str) -> None:
        # HubSpot's DEFAULT association (API v4): no association type identifier
        # to guess, HubSpot picks the one for the object pair.
        c._request("PUT", f"/crm/v4/objects/{object_type}/{object_id}/associations/"
                          f"default/{vers}/{vers_id}")

    @mcp.tool()
    def hubspot_push_rows(
        datastore: Adresse,
        object_type: Literal["contacts", "companies"],
        field_mapping: dict[str, str],
        row_ids: Optional[list[str]] = None,
        filter: Optional[dict] = None,
        match_property: Optional[str] = None,
        associate_with: Optional[Literal["contacts", "companies", "deals"]] = None,
        associate_id_column: Optional[str] = None,
        list_id: Optional[str] = None,
        constants: Optional[dict[str, Union[str, int, float, bool]]] = None,
        on_existing: Literal["skip", "list_only", "update"] = "skip",
        id_column: str = "hubspot_id",
        status_column: str = "hubspot_status",
        batch_size: int = 25,
        dry_run: bool = False,
    ) -> dict:
        """Create or update HubSpot contacts/companies FROM DATASTORE ROWS — the bulk
        way; nothing personal goes through this call.

        Name the rows (`row_ids`, or a `filter`); oto reads them, finds existing
        records by `match_property` (one search for the whole batch), creates the
        missing ones, optionally associates each record and adds it to a list, and
        writes back `id_column` (the HubSpot id) and `status_column` (created |
        updated | exists | failed) on each row. The answer is counts plus
        `errors: [{row_id, code}]` — never a value read from a row. `stopped` = the batch
        was cut short; code `hubspot_unconfirmed` = HubSpot did not answer that row's
        write, check the record before retrying it.

        A record that ALREADY exists is left untouched by default: pass
        `on_existing="update"` to overwrite its properties with the row values.

        By `filter`, only rows whose `status_column` is empty are taken: call again
        with the same filter until `remaining` is 0; name a row in `row_ids` to retry
        it. A row that already carries its HubSpot id designates that record. Two
        HubSpot records for one match value fail the row (`hubspot_ambiguous_match`)
        rather than picking one. `dry_run` reads and checks, sends nothing.

        Args:
            datastore: the table, by its NUMBER (`ns_id`) — a name is refused.
            object_type: contacts | companies.
            field_mapping: {HubSpot INTERNAL property name: column} — names from
                hubspot_property (`firstname`, not "First name").
            row_ids: the rows to push (at most 50). Exclusive with `filter`.
            filter: data_rows filter grammar; `{}` = every row not yet treated.
            match_property: the property that identifies a record (default `email`
                for contacts, `domain` for companies); it must be in `field_mapping`.
            associate_with: object type to associate each record with.
            associate_id_column: column holding the HubSpot id to associate with
                (with `associate_with`).
            list_id: a MANUAL or SNAPSHOT list to add every pushed record to.
            constants: {property: value} written on every record created or
                updated (e.g. `lifecyclestage`, a batch tag) — a fixed value, not a
                column.
            on_existing: what a record that ALREADY exists gets — skip (default:
                left untouched, not listed), list_only (left untouched, but added to
                `list_id`) or update (its properties overwritten with the row
                values). Left untouched, its row gets status `exists`.
            id_column: where the HubSpot id is written back. It and
                `status_column` are declared (type text) when the table lacks
                them, before anything is sent; dry_run lists them
                (`would_create_columns`) or refuses as the real call would.
            status_column: where created | updated | exists | failed is written
                back; the code of a failure goes in its `comment` layer.
            batch_size: rows per call with `filter` (1-50).
            dry_run: read and check only — no HubSpot write, nothing written back.
        """
        mapping = pr.valider_correspondance(field_mapping)
        fixes = _constantes(constants, mapping)
        prop_cle = match_property or CLE_PAR_DEFAUT[object_type]
        if prop_cle not in mapping:
            raise pr.refus("hubspot_match_unmapped",
                           f"`{prop_cle}` (the matching property) must appear "
                           "in `field_mapping`. Nothing was sent.")
        if (associate_with is None) != (associate_id_column is None):
            raise pr.refus("hubspot_association_incomplete",
                           "`associate_with` and `associate_id_column` go together. "
                           "Nothing was sent.")
        if list_id is not None:
            list_id = path_ids.segment("list_id", list_id.strip(), form=path_ids.WORD,
                                       source="the list's id, as hubspot_list returns it")
        lot = pr.ouvrir(datastore, row_ids=row_ids, filter=filter,
                        colonne_etat=status_column, limite=batch_size)
        inconnues = pr.colonnes_inconnues(
            lot, [*mapping.values(), *([associate_id_column] if associate_id_column else [])])
        if inconnues:
            raise pr.refus("push_rows_unknown_columns",
                           f"columns missing from the table: {', '.join(inconnues)}. "
                           "Nothing was sent.", columns=inconnues)
        declarees = pr.colonnes_de_retour(
            lot, {id_column: "text", status_column: "text"}, dry_run=dry_run)

        recu = pr.Recu()
        # First pass, no call: what goes out, what is set aside, and why.
        a_pousser: list[tuple[str, dict, Optional[str], Optional[str]]] = []
        mal_formees: list[tuple[str, str]] = []
        traitees = 0
        for ligne in lot.lignes:
            traitees += 1
            rid = str(ligne.get("_id"))
            if pr.tenue_ailleurs(ligne):
                recu.ecarter(rid, "row_locked")
                continue
            props, code = _proprietes(ligne, mapping)
            if code:
                recu.ecarter(rid, code)
                continue
            connu = pr.valeur(ligne, id_column)
            cle = _cle(props.get(prop_cle))
            if connu is None and cle is None:
                recu.ecarter(rid, "missing_match_value")
                continue
            vers_id = pr.valeur(ligne, associate_id_column) if associate_id_column else None
            connu = str(connu).strip() if connu is not None else None
            vers_id = str(vers_id).strip() if vers_id is not None else None
            code = _id_mal_forme(connu, vers_id)
            if code:
                recu.echec(rid, code)
                mal_formees.append((rid, code))
                continue
            a_pousser.append((rid, props, connu, vers_id))

        if dry_run:
            recu.compter("would_push", len(a_pousser))
            return recu.rendre(lot, selectionnees=len(lot.lignes), dry_run=True,
                               traitees=traitees, object_type=object_type,
                               match_property=prop_cle,
                               written_back={"id_column": id_column,
                                             "status_column": status_column},
                               **pr.colonnes_annoncees(declarees, dry_run=True),
                               **_avis_mal_formes(len(mal_formees)))

        # The list's client FIRST: a personal connection is refused before anything is
        # written, and `bearer()` (records) sets the call's default owner last. The two
        # may be different rows (lists go through the team's or org's connection): each
        # is put back on the call's trace before the requests it serves, so that the
        # journal and the health tracking name the row that answered.
        lc, ligne_liste = None, {}
        if a_pousser and list_id:
            lc = HubSpotClient(api_key=hubspot_auth.bearer_for_lists())
            ligne_liste = hubspot_auth.served_row()
        c = _client() if a_pousser else None
        ligne_fiches = hubspot_auth.served_row()
        # `pousses` = what joins the list; `ecrits` = what was created or modified
        # in HubSpot (the billed quantity). An existing record left intact (`list_only`)
        # is in the first, never in the second.
        pousses: list[str] = []
        ecrits = 0
        proprietes_inconnues: list[str] = []
        sans_reponse = False
        try:
            if c is not None and list_id:
                hubspot_auth.serve_row(ligne_liste)
                fiche = lc.get_list(list_id) or {}
                hubspot_auth.serve_row(ligne_fiches)
                if (fiche.get("list") or fiche).get("processingType") == "DYNAMIC":
                    raise pr.refus("hubspot_list_dynamic",
                                   f"list {list_id} is DYNAMIC: its members are "
                                   "recomputed by HubSpot. Nothing was sent.")
            a_chercher = sorted({_cle(p.get(prop_cle)) for _, p, connu, _ in a_pousser
                                 if connu is None} - {None})
            existants = _existants(c, object_type, prop_cle, a_chercher) if a_chercher else {}
        except UpstreamHTTPError as e:
            scope = _scope_refusal(e, object_type)
            if scope is not None:
                raise scope from None
            raise

        for rid, code in mal_formees:
            ecrit = pr.ecrire(lot, rid, {status_column: ECHEC,
                                         f"{status_column}.comment": code})
            if ecrit:
                recu.echec(rid, pr.code_de_retour(ecrit))

        # A row not sent (budget, stop) is not "processed": it stays.
        traitees -= len(a_pousser)
        for rid, props, connu, vers_id in a_pousser:
            if recu.budget_epuise():
                recu.arret = "time_budget"
                break
            traitees += 1
            cible = connu
            if cible is None:
                ids = existants.get(_cle(props.get(prop_cle)), [])
                if len(ids) > 1:
                    recu.echec(rid, "hubspot_ambiguous_match")
                    pr.ecrire(lot, rid, {status_column: ECHEC,
                                         f"{status_column}.comment": "hubspot_ambiguous_match"})
                    continue
                cible = ids[0] if ids else None
            if cible is not None and on_existing != "update":
                # An existing record we do NOT touch: no property, no association. It
                # joins the list only if asked (`list_only`).
                recu.compter(EXISTE)
                if on_existing == "list_only":
                    pousses.append(cible)
                ecrit = pr.ecrire(lot, rid, {
                    id_column: cible, f"{id_column}.comment": f"hubspot {object_type}",
                    status_column: EXISTE})
                if ecrit:
                    recu.echec(rid, pr.code_de_retour(ecrit))
                continue
            etat = None
            try:
                if cible is None:
                    rec = c.create_object(object_type, hubspot_auth.default_owner(
                        object_type, {**fixes, **props})) or {}
                    cible = str(rec.get("id") or "")
                    if not cible:
                        recu.echec(rid, "hubspot_not_created")
                        pr.ecrire(lot, rid, {status_column: ECHEC,
                                             f"{status_column}.comment": "hubspot_not_created"})
                        continue
                    # The batch finds it again: a later row with the same value designates
                    # THIS record, instead of creating a second one.
                    cle = _cle(props.get(prop_cle))
                    if cle is not None:
                        existants[cle] = [cible]
                    etat = CREE
                else:
                    c.update_object(object_type, cible, {**fixes, **props})
                    etat = MAJ
                ecrits += 1
                if associate_with and vers_id:
                    _associer(c, object_type, cible, associate_with, vers_id)
                    recu.compter("associated")
            except Exception as e:  # noqa: BLE001, SILENT — the row carries its code, interrupted_write.read logs a fault
                code, arret, proprietes_inconnues = _echec_d_ecriture(e, object_type)
                if arret and etat is None and code != "hubspot_unconfirmed":
                    # Refused for a reason every row shares: this one stays to do.
                    recu.arret, traitees = arret, traitees - 1
                    break
                retour = {status_column: ECHEC, f"{status_column}.comment": code}
                if etat is not None:
                    # The record is written, its association is not: the row knows its id.
                    recu.compter(etat)
                    retour |= {id_column: cible,
                               f"{id_column}.comment": f"hubspot {object_type}"}
                recu.echec(rid, code)
                ecrit = pr.ecrire(lot, rid, retour)
                if ecrit:
                    recu.echec(rid, pr.code_de_retour(ecrit))
                if arret:
                    recu.arret, sans_reponse = arret, code == "hubspot_unconfirmed"
                    break
                continue
            recu.compter(etat)
            pousses.append(cible)
            ecrit = pr.ecrire(lot, rid, {
                id_column: cible, f"{id_column}.comment": f"hubspot {object_type}",
                status_column: etat})
            if ecrit:
                # The record EXISTS in HubSpot: this code says the row does not know it.
                recu.echec(rid, pr.code_de_retour(ecrit))

        if list_id and pousses and sans_reponse:
            # HubSpot no longer answers: one more wait could lose the receipt.
            recu.compter("not_added_to_list", len(pousses))
        elif list_id and pousses:
            hubspot_auth.serve_row(ligne_liste)
            try:
                for i in range(0, len(pousses), _PAGE):
                    lc.add_list_memberships(list_id, pousses[i:i + _PAGE])
                recu.compter("added_to_list", len(pousses))
            except Exception as e:  # noqa: BLE001, SILENT — `stopped` names it, interrupted_write.read logs a fault
                recu.compter("not_added_to_list", len(pousses))
                recu.arret = recu.arret or (
                    f"hubspot_list_http_{e.status_code}" if isinstance(e, UpstreamHTTPError)
                    else f"hubspot_list_{interrupted_write.read(e).code}")
                # The call still answers (records were written): the list's row is
                # marked if HubSpot refused its key, and never gets the success that
                # would lift a mark — the trace goes back to the records' row.
                if error_taxonomy.credential_rejected_in_chain(e):
                    connector_health.marquer_rejet_a_l_appel(
                        ligne_liste.get("credential_row"), str(e))
                hubspot_auth.serve_row(ligne_fiches)

        # The BILLED line counts the records written, as N calls to
        # hubspot_object would have (`tool_calls.quantity`).
        session_org.note_call_trace(quantity=ecrits)
        return recu.rendre(lot, selectionnees=len(lot.lignes), dry_run=False,
                           traitees=traitees, object_type=object_type,
                           match_property=prop_cle, on_existing=on_existing,
                           written_back={"id_column": id_column,
                                         "status_column": status_column},
                           **pr.colonnes_annoncees(declarees, dry_run=dry_run),
                           **_avis_mal_formes(len(mal_formees)),
                           **_avis_existants(recu.comptes.get(EXISTE, 0), on_existing),
                           **({"unknown_properties": proprietes_inconnues}
                              if proprietes_inconnues else {}))
