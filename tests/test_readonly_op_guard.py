"""Garde LECTURE SEULE op-aware (consultation d'org / view-as). Le dashboard LIT en
POST `{op:…}` : la garde ne peut pas se baser sur la méthode HTTP, elle lit l'`op` du
corps (`_peek_op`) et n'autorise que les ops de lecture (`_READ_OPS`), en rejouant le
corps intact au handler aval.
"""
import asyncio
import json

import pytest

from oto_mcp.api.routes import _peek_op, _READ_OPS


def _single_body(body: bytes):
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}
    return receive


@pytest.mark.asyncio
async def test_extracts_read_op_and_replays_body():
    body = json.dumps({"op": "list", "project_id": 8}).encode()
    op, replay = await _peek_op(_single_body(body))
    assert op == "list" and op in _READ_OPS
    assert (await replay())["body"] == body  # corps rejoué INTACT au handler


@pytest.mark.asyncio
async def test_write_op_not_in_read_set():
    op, _ = await _peek_op(_single_body(b'{"op":"create","name":"x"}'))
    assert op == "create" and op not in _READ_OPS  # → rejeté par le middleware


@pytest.mark.asyncio
async def test_no_op_is_treated_as_write():
    # POST sans `op` (ex. setLocale {locale}, upload) → op=None ∉ _READ_OPS → rejeté.
    op, _ = await _peek_op(_single_body(b'{"locale":"fr"}'))
    assert op is None and op not in _READ_OPS


@pytest.mark.asyncio
async def test_malformed_body_is_write():
    op, _ = await _peek_op(_single_body(b'not json'))
    assert op is None and op not in _READ_OPS


@pytest.mark.asyncio
async def test_multi_chunk_body_reassembled():
    chunks = [
        {"type": "http.request", "body": b'{"op":', "more_body": True},
        {"type": "http.request", "body": b'"get"}', "more_body": False},
    ]
    it = iter(chunks)

    async def receive():
        return next(it)
    op, replay = await _peek_op(receive)
    assert op == "get"
    # rejeu : les deux chunks reviennent dans l'ordre
    assert (await replay())["body"] == b'{"op":'
    assert (await replay())["body"] == b'"get"}'


def _suite(*messages):
    """Un `receive` qui rend `messages` dans l'ordre, puis attend ; `lus` les compte."""
    reste, lus = list(messages), []

    async def receive():
        if not reste:
            await asyncio.Event().wait()
        lus.append(reste.pop(0))
        return lus[-1]
    return receive, lus


PARTI = {"type": "http.disconnect"}


@pytest.mark.asyncio
@pytest.mark.parametrize("corps", [
    [b'{"op":"list"}'], [b'{"op":', b'"list"', b"}"], [b""]])
async def test_le_corps_rejoue_la_suite_vient_du_vrai_receive(corps):
    messages = [{"type": "http.request", "body": c, "more_body": i < len(corps) - 1}
                for i, c in enumerate(corps)]
    receive, lus = _suite(*messages, PARTI)
    _, replay = await _peek_op(receive)
    assert lus == messages
    assert [await replay() for _ in messages] == messages
    assert await replay() == PARTI


@pytest.mark.asyncio
async def test_le_corps_rejoue_la_lecture_attend_le_depart_du_client():
    receive, _ = _suite({"type": "http.request", "body": b"{}", "more_body": False})
    _, replay = await _peek_op(receive)
    await replay()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(replay(), 0.05)


@pytest.mark.asyncio
async def test_un_depart_pendant_le_corps_est_rejoue_puis_reste_dit():
    debut = {"type": "http.request", "body": b'{"op":', "more_body": True}
    receive, lus = _suite(debut, PARTI)
    op, replay = await _peek_op(receive)
    assert op is None
    rendus = [await asyncio.wait_for(replay(), 1) for _ in range(4)]
    assert rendus == [debut, PARTI, PARTI, PARTI] and lus == [debut, PARTI]


def test_read_ops_cover_dashboard_reads():
    for o in ("list", "get", "search", "revisions", "inventory", "list_templates",
              "state"):  # `state` : compteurs d'une campagne (oto#221)
        assert o in _READ_OPS


# ── Chaque op est CLASSÉE (oto#221) ─────────────────────────────────────────
# `_READ_OPS` est une liste à la main, par NOM d'op, commune à toutes les routes :
# `fleets op=state` y manquait, et les compteurs d'une campagne étaient illisibles en
# consultation. Ce test classe chaque op de chaque capacité op-aware (corps `{op}`
# sur une route non-GET) : ce qui n'est pas une lecture est nommé ici comme ÉCRITURE.
# Une op neuve non classée rougit — on décide, on ne découvre pas en production.
ECRITURES = {
    "admin.account": {"suspend", "resume"},
    "admin.org_suspension": {"suspend", "resume"},
    "admin.tenant_disablement": {"disable", "enable"},
    "service.org.suspension": {"suspend", "resume"},
    "admin.outreach": {"test", "send", "optout_clear"},
    # `file`/`unfile` rangent l'app dans un projet ; `put_file` y range un fichier.
    # `publish` rend un brouillon vivant, `delete_draft` le jette, `set_drafts` règle le
    # passage par un brouillon.
    "me.app": {"create", "update", "patch", "archive", "unarchive", "restore", "file",
               "unfile", "put_file", "publish", "delete_draft", "set_drafts", "act_as",
               # les rôles, le périmètre et l'accès par l'app de ses partages
               "set_role", "set_scope", "grant_through_app", "revoke_through_app",
               # les fichiers d'une app en plusieurs fichiers
               "split", "join", "put_source", "delete_source", "move_source"},
    "me.doc": {"create", "bulk_create", "update", "patch", "delete", "move", "revert",
               "set_public", "archive", "unarchive", "verify", "set_owner"},
    "me.function": {"create", "propose", "run", "test", "publish", "refuse"},
    # `sample` appelle un outil facturé, `describe` écrit l'affichage de la recette.
    "me.recipe": {"create", "propose", "describe", "sample", "test", "publish", "run"},
    "me.kb": {"create", "ensure"},
    "me.node.edit": {"create", "update", "move", "delete"},
    # oto#106 : frapper un lien de dépôt prépare une ÉCRITURE (la cible est scellée).
    "me.upload_url": {"create", "update"},
    "me.project": {"create", "update", "archive", "unarchive", "copy", "link", "unlink",
                   "rank_link", "publish_mcp", "unpublish_mcp"},
    "platform.connector.setting": {"reload", "clear", "set"},
    "platform.runner.worker": {"create", "revoke"},
    "resources.govern": {"share", "unshare", "transfer"},
    "resources.govern.v2": {"share", "unshare", "transfer"},
    "runner.fleets": {"create", "update", "launch", "stop", "take", "beat", "ack_stop"},
    "runner.jobs": {"enqueue", "claim", "bind_run", "extend", "complete", "defer", "reserve",
                    "meter", "forfait",
                    # N'écrit rien, mais n'est servie qu'aux workers : une consultation
                    # n'a pas à tenir une requête ouverte. Refusée, comme le reste.
                    "wait"},
    "runner.triggers": {"create", "update", "delete", "clear_queue", "rotate_secret",
                        "take_over", "give", "rotate_address", "share", "unshare",
                        "connect_source", "disconnect_source", "run_now", "rerun", "link",
                        "unlink", "lend", "unlend", "default_sharing"},
    "runs.thread": {"append"},
    "me.datastore.form": {"create", "update", "close", "reopen", "link", "revoke_link",
                           "publish", "delete_draft"},
    "usage.notify_reporters": {"send"},
    "org.instruction.share.write": {"publish", "set", "unpublish"},
    # Effacer une org : demander (un lien part), annuler, confirmer (l'org est suspendue
    # et sa purge fixée). `plan`/`status`/`preview` sont des lectures.
    "org.erasure": {"request", "cancel"},
    "org.erasure_confirm": {"confirm"},
}

# Capacités dont l'`op` est un texte LIBRE (pas un `Literal`) : leurs ops ne se lisent
# pas dans le schéma, elles sont donc énumérées ici, à la main et en entier.
OPS_LIBRES = {
    "platform.connector.setting": {"list", "reload", "clear", "set"},
}


def _ops_des_capacites() -> dict[str, set]:
    """{clé de capacité : ops} pour chaque capacité dont une route non-GET lit `op`."""
    import typing

    from oto_mcp.capabilities import registry

    def valeurs(annotation) -> set:
        if typing.get_origin(annotation) is typing.Literal:
            return set(typing.get_args(annotation))
        return set().union(*(valeurs(a) for a in typing.get_args(annotation)))

    out: dict[str, set] = {}
    for cap in registry.CAPABILITIES:
        champ = cap.Input.model_fields.get("op")
        if champ is None or all(b.verb == "GET" for b in cap.rest_bindings()):
            continue
        ops = valeurs(champ.annotation)
        if not ops:
            assert cap.key in OPS_LIBRES, (
                f"{cap.key} : `op` n'est pas un Literal — énumérer ses ops dans "
                "OPS_LIBRES, sinon ce test ne peut pas les classer")
            ops = OPS_LIBRES[cap.key]
        out[cap.key] = ops
    return out


def test_chaque_op_est_classee_lecture_ou_ecriture():
    ops = _ops_des_capacites()
    assert ops.keys() >= OPS_LIBRES.keys(), "OPS_LIBRES nomme une capacité disparue"
    for cle, les_ops in ops.items():
        ecritures = ECRITURES.get(cle, set())
        assert ecritures <= les_ops, f"{cle} : écritures classées inconnues {ecritures - les_ops}"
        ambigues = ecritures & _READ_OPS
        assert not ambigues, (
            f"{cle} : {sorted(ambigues)} est une ÉCRITURE ici et une lecture dans "
            "`_READ_OPS` — la liste est par NOM : renommer l'op, jamais l'ouvrir")
        non_classees = les_ops - ecritures - _READ_OPS
        assert not non_classees, (
            f"{cle} : ops ni lecture ni écriture {sorted(non_classees)} — lecture pure "
            "⇒ `_READ_OPS` (oto_mcp/api/routes.py), sinon ⇒ ECRITURES ci-dessus")


def test_READ_OPS_ne_porte_que_des_lectures_servies():
    """Une entrée que plus aucune capacité ne sert est une porte ouverte à la
    prochaine op de ce nom, lecture ou pas : elle sort de la liste."""
    servies = set().union(*_ops_des_capacites().values())
    assert not _READ_OPS - servies, f"lectures sans capacité : {sorted(_READ_OPS - servies)}"
