"""folk_record op=create/update/delete/add_to_group — un tool par OBJET, le verbe
en `op=` (ADR 0047 §Amendement), solo OU bulk selon le param passé (`item`/`id` vs
`items`/`ids`). Seuls les NOMS de surface ont changé (ex-`folk_record` →
`folk_record(op="create")`, ex-`folk_*_webhook` → `folk_webhook(op=…)`) : le
comportement verrouillé ici est le même qu'avant. Verrouille :
la validation "exactement un des deux" (ni les deux, ni aucun), le for-loop
server-side en mode bulk pour les entités sans endpoint batch natif (note,
interaction, task… ; le chemin batch de person/company/deal est verrouillé dans
`test_folk_batch.py`), le reçu allégé (compte +
erreurs par item, IDs pour create), l'abandon immédiat du lot sur erreur
d'auth/connexion (vs. continuer sur une erreur par item), le cap de taille,
l'entity allow-list élargie (note/reminder acceptés en solo comme en bulk),
et dry_run (diff pour update, preview pour create/delete, dégradation
gracieuse pour l'entité note qui n'a pas de get-par-id côté Folk).
"""
import asyncio
from unittest.mock import MagicMock, patch

import pytest
from oto_mcp.mcp_errors import McpError
def _register_and_call(tool_name: str, **kwargs):
    from fastmcp import FastMCP
    from oto_mcp.tools import folk as folk_tool

    m = FastMCP("t")
    folk_tool.register(m)
    fn = asyncio.run(m.get_tool(tool_name)).fn
    return fn(**kwargs)


@pytest.fixture(autouse=True)
def _fake_key(monkeypatch):
    monkeypatch.setattr(
        "oto_mcp.access.resolve_api_key", lambda provider, account=None: ("k", False)
    )


@pytest.fixture
def client_cls():
    with patch("oto.tools.folk.client.FolkClient") as cls:
        yield cls


def _instance(client_cls):
    return client_cls.return_value


# --- folk_record op="create" -------------------------------------------------------------

def test_create_solo_returns_record_directly(client_cls):
    inst = _instance(client_cls)
    inst.create_person.return_value = {"id": "per_1"}
    r = _register_and_call("folk_record", op="create", entity="person", item={"first_name": "Ada"})
    assert r == {"id": "per_1"}
    inst.create_person.assert_called_once_with(first_name="Ada")


def test_create_requires_exactly_one_of_item_or_items(client_cls):
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="create", entity="person")  # neither
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="create", entity="person",
                           item={"first_name": "A"}, items=[{"first_name": "B"}])  # both


def test_create_bulk_success_returns_ids(client_cls):
    # Keyed par le contenu de l'appel (pas une liste positionnelle) : le lot
    # tourne maintenant en PARALLÈLE (`_bulk_run`), l'ordre d'appel réel n'est
    # plus garanti suivre l'ordre des items — seul l'`index` porté par chaque
    # tuple de résultat l'est (vérifié ci-dessous).
    inst = _instance(client_cls)
    inst.create_note.side_effect = lambda **fields: {"id": f"nte_{fields['content']}"}
    r = _register_and_call(
        "folk_record", op="create", entity="note",
        items=[{"entity_id": "per_1", "content": "A"},
               {"entity_id": "per_1", "content": "B"}])
    assert r["total"] == 2
    assert r["succeeded"] == 2
    assert r["created"] == [{"index": 0, "id": "nte_A"}, {"index": 1, "id": "nte_B"}]
    assert r["failed"] == []


def test_create_bulk_partial_failure_continues_batch(client_cls):
    from oto.tools.common.errors import UpstreamHTTPError
    inst = _instance(client_cls)

    def _side_effect(**fields):
        if fields["content"] == "B":
            raise UpstreamHTTPError(422, {"message": "invalid entity"}, service="folk")
        return {"id": f"nte_{fields['content']}"}

    inst.create_note.side_effect = _side_effect
    r = _register_and_call(
        "folk_record", op="create", entity="note",
        items=[{"entity_id": "per_1", "content": c} for c in "ABC"])
    assert inst.create_note.call_count == 3  # le lot n'est pas interrompu
    assert r["total"] == 3
    assert r["succeeded"] == 2
    assert [c["index"] for c in r["created"]] == [0, 2]
    assert len(r["failed"]) == 1 and r["failed"][0]["index"] == 1


def test_create_bulk_auth_error_aborts_whole_batch(client_cls):
    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.tools.folk import _BULK_CONCURRENCY
    inst = _instance(client_cls)
    inst.create_note.side_effect = UpstreamHTTPError(401, {"message": "bad key"}, service="folk")
    with pytest.raises(UpstreamHTTPError):
        _register_and_call(
            "folk_record", op="create", entity="note",
            items=[{"entity_id": "per_1", "content": str(i)} for i in range(20)])
    # Abandon anticipé : dès la 1re erreur fatale vue, les futures pas encore
    # démarrées sont annulées. Le lot tourne en parallèle (`_BULK_CONCURRENCY`
    # appels en vol) donc "exactement 1 appel" n'est plus un invariant garanti
    # (plusieurs workers peuvent avoir démarré avant que le 1er échec soit
    # détecté) — l'invariant qui tient est que le lot entier (20) n'est
    # JAMAIS entièrement exécuté.
    assert inst.create_note.call_count < 20


def test_create_bulk_rejects_over_cap(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError):
        _register_and_call(
            "folk_record", op="create", entity="person",
            items=[{"first_name": str(i)} for i in range(51)])
    inst.create_person.assert_not_called()


def test_create_unknown_entity_rejected_before_any_call(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="create", entity="bogus", items=[{}])
    inst.create_person.assert_not_called()


def test_create_deal_requires_group_id(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="create", entity="deal", items=[{"name": "Deal A"}])
    inst.create_deal.assert_not_called()


def test_create_rejects_unknown_field_for_person(client_cls):
    # Régression : FolkClient.create_person accepte **kwargs côté oto-core —
    # sans l'allow-list, une clé mal casée (camelCase au lieu de snake_case)
    # serait avalée SILENCIEUSEMENT dans le payload plutôt que rejetée ici.
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="firstName"):
        _register_and_call("folk_record", op="create", entity="person", item={"firstName": "Ada"})
    inst.create_person.assert_not_called()


@pytest.mark.parametrize("colliding", ["group_id", "object_type", "dry_run", "entity"])
def test_create_item_key_colliding_with_a_param_is_a_clean_refusal(client_cls, colliding):
    """Une clé d'item homonyme d'un paramètre interne = refus actionnable, pas un 500.

    `item={'group_id': 'grp_…'}` sur une person levait un TypeError (« multiple
    values for keyword argument ») rendu en « erreur interne du serveur », là où
    l'utilisateur attendait le « champ inconnu » que l'allow-list sait produire
    (signal #353). L'item est désormais passé comme DICT : aucune clé, présente
    ou future, ne peut plus percuter la signature."""
    inst = _instance(client_cls)
    with pytest.raises(McpError, match=colliding):
        _register_and_call("folk_record", op="create", entity="person",
                           item={"first_name": "Ada", colliding: "x"})
    inst.create_person.assert_not_called()


def test_create_bulk_item_key_collision_is_a_per_item_failure(client_cls):
    """Même garantie en lot : l'item fautif échoue seul, le reste passe."""
    inst = _instance(client_cls)
    inst.create_people_batch.side_effect = lambda recs: [
        {"status": "succeeded", "data": {"id": "p1"}} for _ in recs]
    out = _register_and_call("folk_record", op="create", entity="person", items=[
        {"first_name": "Ada"},
        {"first_name": "Bob", "group_id": "grp_1"},
    ])
    assert out["succeeded"] == 1
    assert [f["index"] for f in out["failed"]] == [1]
    assert "group_id" in str(out["failed"][0]["error"])


def test_create_rejects_unknown_field_for_deal(client_cls):
    # Avant l'allow-list, ceci levait un TypeError brut de create_deal (pas
    # de **kwargs côté client) — désormais un McpError propre, même message
    # que pour person/company.
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="bogusField"):
        _register_and_call("folk_record", op="create", entity="deal", group_id="g1",
                           item={"name": "Deal A", "bogusField": 1})
    inst.create_deal.assert_not_called()


def test_create_rejects_unknown_field_in_dry_run_too(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="firstName"):
        _register_and_call("folk_record", op="create", entity="person",
                           item={"firstName": "Ada"}, dry_run=True)
    inst.create_person.assert_not_called()


def test_create_rejects_unknown_field_in_bulk_item(client_cls):
    # En mode bulk, une erreur de validation par item ne lève pas — elle est
    # capturée par `_bulk_run` (comme toute erreur non-fatale) et remonte dans
    # `failed`, sans abandonner le lot.
    inst = _instance(client_cls)
    r = _register_and_call("folk_record", op="create", entity="person", items=[{"firstName": "Ada"}])
    inst.create_person.assert_not_called()
    assert r["succeeded"] == 0
    assert len(r["failed"]) == 1 and "firstName" in r["failed"][0]["error"]


def test_create_solo_dry_run_makes_no_network_call(client_cls):
    inst = _instance(client_cls)
    r = _register_and_call("folk_record", op="create", entity="person", item={"first_name": "Ada"}, dry_run=True)
    inst.create_person.assert_not_called()
    assert r["dry_run"] is True
    assert r["would_create"]["first_name"] == "Ada"


def test_create_bulk_dry_run_makes_no_network_call(client_cls):
    inst = _instance(client_cls)
    r = _register_and_call(
        "folk_record", op="create", entity="person",
        items=[{"first_name": "A"}, {"first_name": "B"}], dry_run=True)
    inst.create_person.assert_not_called()
    assert r["dry_run"] is True
    assert r["total"] == 2
    assert r["would_create"] == [
        {"index": 0, "would_create": {"first_name": "A"}},
        {"index": 1, "would_create": {"first_name": "B"}}]
    assert r["failed"] == []


# --- folk_record op="update" ---------------------------------------------------------

def test_update_solo_returns_record_directly(client_cls):
    inst = _instance(client_cls)
    inst.update_person.return_value = {"id": "per_1"}
    r = _register_and_call(
        "folk_record", op="update", entity="person", id="per_1", fields={"jobTitle": "CEO"})
    assert r == {"id": "per_1"}


def test_update_requires_exactly_one_of_id_or_items(client_cls):
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="update", entity="person")  # neither
    with pytest.raises(McpError):
        _register_and_call(
            "folk_record", op="update", entity="person", id="per_1",
            items=[{"id": "per_2", "fields": {}}])  # both


def test_update_solo_now_accepts_note_and_reminder(client_cls):
    inst = _instance(client_cls)
    inst.update_note.return_value = {"id": "nte_1"}
    r = _register_and_call("folk_record", op="update", entity="note", id="nte_1", fields={"content": "x"})
    assert r == {"id": "nte_1"}
    inst.update_note.assert_called_once_with("nte_1", content="x")


def test_update_bulk_success(client_cls):
    inst = _instance(client_cls)
    inst.update_note.side_effect = [{"id": "nte_1"}, {"id": "nte_2"}]
    r = _register_and_call(
        "folk_record", op="update", entity="note",
        items=[{"id": "nte_1", "fields": {"content": "x"}},
               {"id": "nte_2", "fields": {"content": "y"}}])
    assert r == {"total": 2, "succeeded": 2, "failed": []}


def test_update_bulk_partial_failure_reports_id(client_cls):
    from oto.tools.common.errors import UpstreamHTTPError
    inst = _instance(client_cls)

    def _side_effect(id, **fields):
        if id == "nte_404":
            raise UpstreamHTTPError(404, {"message": "not found"}, service="folk")
        return {"id": id}

    inst.update_note.side_effect = _side_effect
    r = _register_and_call(
        "folk_record", op="update", entity="note",
        items=[{"id": "nte_1", "fields": {"content": "x"}},
               {"id": "nte_404", "fields": {"content": "y"}}])
    assert r["succeeded"] == 1
    assert r["failed"] == [{"index": 1, "id": "nte_404", "error": str(
        UpstreamHTTPError(404, {"message": "not found"}, service="folk"))}]


def test_update_bulk_missing_id_is_per_item_failure_not_abort(client_cls):
    inst = _instance(client_cls)
    inst.update_note.side_effect = [{"id": "nte_2"}]
    r = _register_and_call(
        "folk_record", op="update", entity="note",
        items=[{"fields": {"content": "x"}},  # pas d'id
               {"id": "nte_2", "fields": {"content": "y"}}])
    assert r["succeeded"] == 1
    assert r["failed"][0]["index"] == 0
    assert inst.update_note.call_count == 1


def test_update_interaction_rejected():
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="update", entity="interaction", id="x", fields={})


def test_update_solo_dry_run_shows_diff(client_cls):
    inst = _instance(client_cls)
    inst.get_person.return_value = {"jobTitle": "CTO"}
    r = _register_and_call(
        "folk_record", op="update", entity="person", id="per_1",
        fields={"jobTitle": "CEO"}, dry_run=True)
    inst.update_person.assert_not_called()
    assert r == {"dry_run": True, "id": "per_1",
                 "changes": {"jobTitle": {"from": "CTO", "to": "CEO"}}}


def test_update_bulk_dry_run_shows_diff_and_writes_nothing(client_cls):
    inst = _instance(client_cls)
    inst.get_person.return_value = {"id": "per_1", "jobTitle": "CTO"}
    r = _register_and_call(
        "folk_record", op="update", entity="person",
        items=[{"id": "per_1", "fields": {"jobTitle": "CEO"}}], dry_run=True)
    inst.update_person.assert_not_called()
    inst.get_person.assert_called_once_with("per_1")
    assert r["dry_run"] is True
    assert r["would_update"] == [
        {"index": 0, "id": "per_1", "changes": {"jobTitle": {"from": "CTO", "to": "CEO"}}}]
    assert r["failed"] == []


def test_update_bulk_dry_run_note_entity_degrades_gracefully(client_cls):
    inst = _instance(client_cls)
    r = _register_and_call(
        "folk_record", op="update", entity="note",
        items=[{"id": "nte_1", "fields": {"content": "new text"}}], dry_run=True)
    inst.update_note.assert_not_called()
    assert r["would_update"] == [
        {"index": 0, "id": "nte_1", "fields": {"content": "new text"},
         "current_available": False}]


def test_update_bulk_dry_run_partial_failure_still_continues(client_cls):
    from oto.tools.common.errors import UpstreamHTTPError
    inst = _instance(client_cls)

    def _side_effect(id):
        if id == "per_404":
            raise UpstreamHTTPError(404, {"message": "not found"}, service="folk")
        return {"id": id, "jobTitle": "CTO"}

    inst.get_person.side_effect = _side_effect
    r = _register_and_call(
        "folk_record", op="update", entity="person",
        items=[{"id": "per_404", "fields": {"jobTitle": "X"}},
               {"id": "per_2", "fields": {"jobTitle": "CEO"}}], dry_run=True)
    assert inst.get_person.call_count == 2  # le lot continue après l'échec
    assert len(r["would_update"]) == 1 and r["would_update"][0]["index"] == 1
    assert len(r["failed"]) == 1 and r["failed"][0]["index"] == 0
    inst.update_person.assert_not_called()


# --- folk_record op="delete" -----------------------------------------------------------

def test_delete_requires_exactly_one_of_id_or_ids(client_cls):
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="delete", entity="person")  # neither
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="delete", entity="person", id="per_1", ids=["per_2"])  # both


def test_delete_solo_now_accepts_note_and_reminder(client_cls):
    inst = _instance(client_cls)
    inst.delete_note.return_value = {}
    r = _register_and_call("folk_record", op="delete", entity="note", id="nte_1")
    assert r == {}
    inst.delete_note.assert_called_once_with("nte_1")


def test_delete_bulk_success(client_cls):
    inst = _instance(client_cls)
    inst.delete_person.side_effect = [{}, {}]
    r = _register_and_call("folk_record", op="delete", entity="person", ids=["per_1", "per_2"])
    assert r == {"total": 2, "succeeded": 2, "failed": []}
    assert inst.delete_person.call_args_list == [(("per_1",),), (("per_2",),)]


def test_delete_interaction_rejected():
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="delete", entity="interaction", id="x")


def test_delete_solo_dry_run(client_cls):
    inst = _instance(client_cls)
    inst.get_company.return_value = {"id": "com_1", "name": "Acme"}
    r = _register_and_call("folk_record", op="delete", entity="company", id="com_1", dry_run=True)
    inst.delete_company.assert_not_called()
    assert r == {"dry_run": True, "id": "com_1", "would_delete": {"id": "com_1", "name": "Acme"}}


def test_delete_bulk_dry_run_shows_would_delete_and_writes_nothing(client_cls):
    inst = _instance(client_cls)
    inst.get_person.return_value = {"id": "per_1", "firstName": "Ada"}
    r = _register_and_call(
        "folk_record", op="delete", entity="person", ids=["per_1"], dry_run=True)
    inst.delete_person.assert_not_called()
    inst.get_person.assert_called_once_with("per_1")
    assert r["dry_run"] is True
    assert r["would_delete"] == [
        {"index": 0, "id": "per_1", "would_delete": {"id": "per_1", "firstName": "Ada"}}]


def test_delete_bulk_dry_run_note_entity_degrades_gracefully(client_cls):
    inst = _instance(client_cls)
    r = _register_and_call(
        "folk_record", op="delete", entity="note", ids=["nte_1"], dry_run=True)
    inst.delete_note.assert_not_called()
    assert r["would_delete"] == [
        {"index": 0, "id": "nte_1", "would_delete": None, "current_available": False}]


# --- folk_record op="add_to_group" -------------------------------------------------------

def test_add_to_group_requires_exactly_one_of_id_or_ids(client_cls):
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="add_to_group", entity="person", group_id="g1")  # neither
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="add_to_group", entity="person", group_id="g1",
                           id="per_1", ids=["per_2"])  # both


def test_add_to_group_solo_preserves_existing_groups(client_cls):
    inst = _instance(client_cls)
    inst.get_person.return_value = {"groups": [{"id": "g1"}]}
    inst.update_person.return_value = {"id": "per_1"}
    r = _register_and_call("folk_record", op="add_to_group", entity="person", id="per_1", group_id="g2")
    assert r == {"id": "per_1"}
    inst.update_person.assert_called_once_with("per_1", groups=[{"id": "g1"}, {"id": "g2"}])


def test_add_to_group_bulk_preserves_existing_groups(client_cls):
    inst = _instance(client_cls)
    inst.get_person.return_value = {"groups": [{"id": "g1"}]}
    inst.update_people_batch.side_effect = lambda recs: [
        {"status": "succeeded", "data": {"id": r["id"]}} for r in recs]
    r = _register_and_call(
        "folk_record", op="add_to_group", entity="person", ids=["per_1"], group_id="g2")
    assert r == {"total": 1, "succeeded": 1, "failed": []}
    inst.update_people_batch.assert_called_once_with(
        [{"id": "per_1", "groups": [{"id": "g1"}, {"id": "g2"}]}])


def test_add_to_group_already_member_is_noop_success(client_cls):
    inst = _instance(client_cls)
    inst.get_person.return_value = {"groups": [{"id": "g1"}]}
    inst.update_people_batch.side_effect = lambda recs: [
        {"status": "succeeded", "data": {"id": r["id"]}} for r in recs]
    r = _register_and_call(
        "folk_record", op="add_to_group", entity="person", ids=["per_1"], group_id="g1")
    assert r["succeeded"] == 1
    inst.update_people_batch.assert_called_once_with([{"id": "per_1", "groups": [{"id": "g1"}]}])


def test_add_to_group_deal_entity_rejected():
    with pytest.raises(McpError):
        _register_and_call("folk_record", op="add_to_group", entity="deal", ids=["x"], group_id="g1")


def test_add_to_group_solo_dry_run_shows_diff(client_cls):
    inst = _instance(client_cls)
    inst.get_person.return_value = {"groups": [{"id": "g1"}]}
    r = _register_and_call(
        "folk_record", op="add_to_group", entity="person", id="per_1", group_id="g2", dry_run=True)
    inst.update_person.assert_not_called()
    assert r == {"dry_run": True, "id": "per_1",
                 "changes": {"groups": {"from": [{"id": "g1"}], "to": [{"id": "g1"}, {"id": "g2"}]}}}


def test_add_to_group_bulk_dry_run_shows_diff_and_writes_nothing(client_cls):
    inst = _instance(client_cls)
    inst.get_person.return_value = {"groups": [{"id": "g1"}]}
    r = _register_and_call(
        "folk_record", op="add_to_group", entity="person", ids=["per_1"], group_id="g2", dry_run=True)
    inst.update_person.assert_not_called()
    assert r["dry_run"] is True
    assert r["would_add"] == [
        {"index": 0, "id": "per_1",
         "changes": {"groups": {"from": [{"id": "g1"}], "to": [{"id": "g1"}, {"id": "g2"}]}}}]


def test_add_to_group_bulk_dry_run_already_member_shows_noop(client_cls):
    inst = _instance(client_cls)
    inst.get_person.return_value = {"groups": [{"id": "g1"}]}
    r = _register_and_call(
        "folk_record", op="add_to_group", entity="person", ids=["per_1"], group_id="g1", dry_run=True)
    changes = r["would_add"][0]["changes"]["groups"]
    assert changes["from"] == changes["to"] == [{"id": "g1"}]


# --- folk_webhook op="list" / "create" / "update" --------

def test_list_webhooks(client_cls):
    inst = _instance(client_cls)
    inst.list_webhooks.return_value = [{"id": "wbk_1"}]
    r = _register_and_call("folk_webhook")
    assert r == {"webhooks": [{"id": "wbk_1"}]}


def test_create_webhook_happy_path(client_cls):
    inst = _instance(client_cls)
    inst.create_webhook.return_value = {"id": "wbk_1", "signingSecret": "whsec_x"}
    events = [{"eventType": "person.created", "filter": {"groupId": "grp_1"}}]
    r = _register_and_call(
        "folk_webhook", op="create", name="My app", target_url="https://example.com/hook",
        subscribed_events=events)
    assert r == {"id": "wbk_1", "signingSecret": "whsec_x"}
    inst.create_webhook.assert_called_once_with("My app", "https://example.com/hook", events)


def test_create_webhook_rejects_invalid_event_type(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="person.made_up"):
        _register_and_call(
            "folk_webhook", op="create", name="My app", target_url="https://example.com/hook",
            subscribed_events=[{"eventType": "person.made_up"}])
    inst.create_webhook.assert_not_called()


def test_create_webhook_rejects_empty_events(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError):
        _register_and_call(
            "folk_webhook", op="create", name="My app", target_url="https://example.com/hook",
            subscribed_events=[])
    inst.create_webhook.assert_not_called()


def test_create_webhook_dry_run_makes_no_network_call(client_cls):
    inst = _instance(client_cls)
    events = [{"eventType": "company.updated"}]
    r = _register_and_call(
        "folk_webhook", op="create", name="My app", target_url="https://example.com/hook",
        subscribed_events=events, dry_run=True)
    inst.create_webhook.assert_not_called()
    assert r == {"dry_run": True, "would_create": {
        "name": "My app", "targetUrl": "https://example.com/hook",
        "subscribedEvents": events,
    }}


def test_update_webhook_happy_path(client_cls):
    inst = _instance(client_cls)
    inst.update_webhook.return_value = {"id": "wbk_1", "status": "inactive"}
    r = _register_and_call("folk_webhook", op="update", webhook_id="wbk_1",
                           fields={"status": "inactive"})
    assert r == {"id": "wbk_1", "status": "inactive"}
    inst.update_webhook.assert_called_once_with("wbk_1", status="inactive")


def test_update_webhook_rejects_empty_fields(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError):
        _register_and_call("folk_webhook", op="update", webhook_id="wbk_1", fields={})
    inst.update_webhook.assert_not_called()


def test_update_webhook_rejects_invalid_event_type(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="bogus"):
        _register_and_call(
            "folk_webhook", op="update", webhook_id="wbk_1",
            fields={"subscribedEvents": [{"eventType": "bogus"}]})
    inst.update_webhook.assert_not_called()


def test_update_webhook_dry_run_shows_diff(client_cls):
    inst = _instance(client_cls)
    inst.get_webhook.return_value = {"status": "active"}
    r = _register_and_call(
        "folk_webhook", op="update", webhook_id="wbk_1",
        fields={"status": "inactive"}, dry_run=True)
    inst.update_webhook.assert_not_called()
    assert r == {"dry_run": True, "id": "wbk_1",
                 "changes": {"status": {"from": "active", "to": "inactive"}}}


# --- folk_group op="list" / "create" / "update" -----------------------------

def test_list_groups(client_cls):
    inst = _instance(client_cls)
    inst.list_groups.return_value = [{"id": "grp_1", "name": "Leads"}]
    r = _register_and_call("folk_group")
    assert r == {"groups": [{"id": "grp_1", "name": "Leads"}]}


def test_create_group_happy_path(client_cls):
    inst = _instance(client_cls)
    inst.create_group.return_value = {"id": "grp_1", "name": "Leads", "visibility": "private"}
    r = _register_and_call("folk_group", op="create", name="Leads", visibility="private")
    assert r == {"id": "grp_1", "name": "Leads", "visibility": "private"}
    inst.create_group.assert_called_once_with("Leads", "private")


def test_create_group_requires_name_and_visibility(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="visibility"):
        _register_and_call("folk_group", op="create", name="Leads")
    inst.create_group.assert_not_called()


def test_create_group_dry_run_makes_no_network_call(client_cls):
    inst = _instance(client_cls)
    r = _register_and_call("folk_group", op="create", name="Leads", visibility="public",
                           dry_run=True)
    inst.create_group.assert_not_called()
    assert r == {"dry_run": True, "would_create": {"name": "Leads", "visibility": "public"}}


def test_update_group_happy_path(client_cls):
    inst = _instance(client_cls)
    inst.update_group.return_value = {"id": "grp_1", "visibility": "public"}
    r = _register_and_call("folk_group", op="update", group_id="grp_1", visibility="public")
    assert r == {"id": "grp_1", "visibility": "public"}
    inst.update_group.assert_called_once_with("grp_1", visibility="public")


def test_update_group_requires_group_id(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="group_id"):
        _register_and_call("folk_group", op="update", visibility="public")
    inst.update_group.assert_not_called()


def test_update_group_requires_at_least_one_field(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError):
        _register_and_call("folk_group", op="update", group_id="grp_1")
    inst.update_group.assert_not_called()


def test_update_group_dry_run_shows_diff(client_cls):
    inst = _instance(client_cls)
    inst.list_groups.return_value = [{"id": "grp_1", "visibility": "private"}]
    r = _register_and_call("folk_group", op="update", group_id="grp_1",
                           visibility="public", dry_run=True)
    inst.update_group.assert_not_called()
    assert r == {"dry_run": True, "group_id": "grp_1",
                 "changes": {"visibility": {"from": "private", "to": "public"}}}


def test_update_group_dry_run_unknown_id_raises(client_cls):
    inst = _instance(client_cls)
    inst.list_groups.return_value = [{"id": "grp_1"}]
    with pytest.raises(McpError, match="grp_bogus"):
        _register_and_call("folk_group", op="update", group_id="grp_bogus",
                           name="x", dry_run=True)


# --- folk_group op="custom_fields" / "get_custom_field" ---------------------

def test_list_group_custom_fields(client_cls):
    inst = _instance(client_cls)
    inst.get_group_custom_fields.return_value = [{"name": "Status"}]
    r = _register_and_call("folk_group", op="custom_fields", group_id="grp_1")
    assert r == {"custom_fields": [{"name": "Status"}]}
    inst.get_group_custom_fields.assert_called_once_with("grp_1", "person")


def test_custom_fields_requires_group_id(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="group_id"):
        _register_and_call("folk_group", op="custom_fields")
    inst.get_group_custom_fields.assert_not_called()


def test_get_group_custom_field(client_cls):
    inst = _instance(client_cls)
    inst.get_group_custom_field.return_value = {"name": "Status", "type": "textField"}
    r = _register_and_call("folk_group", op="get_custom_field", group_id="grp_1",
                           entity_type="company", custom_field_name="Status")
    assert r == {"name": "Status", "type": "textField"}
    inst.get_group_custom_field.assert_called_once_with("grp_1", "company", "Status")


def test_get_custom_field_requires_custom_field_name(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="custom_field_name"):
        _register_and_call("folk_group", op="get_custom_field", group_id="grp_1")
    inst.get_group_custom_field.assert_not_called()


# --- folk_group op="create_custom_field" / "update_custom_field" -----------

def test_create_custom_field_happy_path(client_cls):
    inst = _instance(client_cls)
    inst.create_group_custom_field.return_value = {"name": "Status", "type": "textField"}
    field = {"type": "textField", "name": "Status"}
    r = _register_and_call("folk_group", op="create_custom_field", group_id="grp_1",
                           custom_field=field)
    assert r == {"name": "Status", "type": "textField"}
    inst.create_group_custom_field.assert_called_once_with("grp_1", "person", **field)


def test_create_custom_field_requires_custom_field(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="custom_field"):
        _register_and_call("folk_group", op="create_custom_field", group_id="grp_1")
    inst.create_group_custom_field.assert_not_called()


def test_create_custom_field_rejects_reserved_key_collision(client_cls):
    """`custom_field` splatte sur `create_group_custom_field(group_id, entity_type,
    **field)` — une clé `group_id` dans le dict lèverait sinon un TypeError opaque
    (« multiple values »), même famille que le signal #353 sur folk_record."""
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="group_id"):
        _register_and_call(
            "folk_group", op="create_custom_field", group_id="grp_1",
            custom_field={"type": "textField", "name": "Status", "group_id": "grp_evil"})
    inst.create_group_custom_field.assert_not_called()


def test_create_custom_field_dry_run_makes_no_network_call(client_cls):
    inst = _instance(client_cls)
    field = {"type": "singleSelect", "name": "Stage",
             "options": [{"label": "New", "color": "#5738ff"}]}
    r = _register_and_call("folk_group", op="create_custom_field", group_id="grp_1",
                           custom_field=field, dry_run=True)
    inst.create_group_custom_field.assert_not_called()
    assert r == {"dry_run": True, "would_create": field}


def test_update_custom_field_happy_path(client_cls):
    inst = _instance(client_cls)
    inst.update_group_custom_field.return_value = {"name": "Status"}
    r = _register_and_call("folk_group", op="update_custom_field", group_id="grp_1",
                           custom_field_name="Status", fields={"name": "Stage"})
    assert r == {"name": "Status"}
    inst.update_group_custom_field.assert_called_once_with(
        "grp_1", "person", "Status", name="Stage")


def test_update_custom_field_rejects_empty_fields(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError):
        _register_and_call("folk_group", op="update_custom_field", group_id="grp_1",
                           custom_field_name="Status", fields={})
    inst.update_group_custom_field.assert_not_called()


def test_update_custom_field_rejects_reserved_key_collision(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="entity_type"):
        _register_and_call(
            "folk_group", op="update_custom_field", group_id="grp_1",
            custom_field_name="Status", fields={"name": "Stage", "entity_type": "company"})
    inst.update_group_custom_field.assert_not_called()


def test_update_custom_field_dry_run_shows_diff(client_cls):
    inst = _instance(client_cls)
    inst.get_group_custom_field.return_value = {"name": "Status"}
    r = _register_and_call(
        "folk_group", op="update_custom_field", group_id="grp_1",
        custom_field_name="Status", fields={"name": "Stage"}, dry_run=True)
    inst.update_group_custom_field.assert_not_called()
    assert r == {"dry_run": True, "custom_field_name": "Status",
                 "changes": {"name": {"from": "Status", "to": "Stage"}}}


# --- folk_group op="members" / "add_member" / "remove_member" / "update_member" --

def test_list_group_members(client_cls):
    inst = _instance(client_cls)
    inst.list_group_members.return_value = [
        {"id": "usr_1", "fullName": "Ada", "email": "ada@x.com", "role": "admin"}]
    r = _register_and_call("folk_group", op="members", group_id="grp_1")
    assert r == {"members": [
        {"id": "usr_1", "fullName": "Ada", "email": "ada@x.com", "role": "admin"}]}
    inst.list_group_members.assert_called_once_with("grp_1")


def test_members_requires_group_id(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="group_id"):
        _register_and_call("folk_group", op="members")
    inst.list_group_members.assert_not_called()


def test_add_member_happy_path(client_cls):
    inst = _instance(client_cls)
    inst.add_group_member.return_value = {"id": "usr_1", "role": "admin"}
    r = _register_and_call("folk_group", op="add_member", group_id="grp_1",
                           user_id="usr_1", role="admin")
    assert r == {"id": "usr_1", "role": "admin"}
    inst.add_group_member.assert_called_once_with("grp_1", "usr_1", "admin")


def test_add_member_requires_user_id_and_role(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="role"):
        _register_and_call("folk_group", op="add_member", group_id="grp_1", user_id="usr_1")
    inst.add_group_member.assert_not_called()


def test_add_member_dry_run_makes_no_network_call(client_cls):
    inst = _instance(client_cls)
    r = _register_and_call("folk_group", op="add_member", group_id="grp_1",
                           user_id="usr_1", role="reader", dry_run=True)
    inst.add_group_member.assert_not_called()
    assert r == {"dry_run": True, "would_add": {"id": "usr_1", "role": "reader"}}


def test_remove_member_happy_path(client_cls):
    inst = _instance(client_cls)
    inst.remove_group_member.return_value = {"id": "usr_1"}
    r = _register_and_call("folk_group", op="remove_member", group_id="grp_1", user_id="usr_1")
    assert r == {"id": "usr_1"}
    inst.remove_group_member.assert_called_once_with("grp_1", "usr_1")


def test_remove_member_requires_user_id(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="user_id"):
        _register_and_call("folk_group", op="remove_member", group_id="grp_1")
    inst.remove_group_member.assert_not_called()


def test_remove_member_dry_run_shows_would_remove(client_cls):
    inst = _instance(client_cls)
    inst.list_group_members.return_value = [
        {"id": "usr_1", "fullName": "Ada", "role": "admin"}]
    r = _register_and_call("folk_group", op="remove_member", group_id="grp_1",
                           user_id="usr_1", dry_run=True)
    inst.remove_group_member.assert_not_called()
    assert r == {"dry_run": True,
                 "would_remove": {"id": "usr_1", "fullName": "Ada", "role": "admin"}}


def test_remove_member_dry_run_unknown_user_id_raises(client_cls):
    inst = _instance(client_cls)
    inst.list_group_members.return_value = [{"id": "usr_1"}]
    with pytest.raises(McpError, match="usr_bogus"):
        _register_and_call("folk_group", op="remove_member", group_id="grp_1",
                           user_id="usr_bogus", dry_run=True)


def test_update_member_happy_path(client_cls):
    inst = _instance(client_cls)
    inst.update_group_member.return_value = {"id": "usr_1", "role": "contributor"}
    r = _register_and_call("folk_group", op="update_member", group_id="grp_1",
                           user_id="usr_1", role="contributor")
    assert r == {"id": "usr_1", "role": "contributor"}
    inst.update_group_member.assert_called_once_with("grp_1", "usr_1", "contributor")


def test_update_member_requires_role(client_cls):
    inst = _instance(client_cls)
    with pytest.raises(McpError, match="role"):
        _register_and_call("folk_group", op="update_member", group_id="grp_1", user_id="usr_1")
    inst.update_group_member.assert_not_called()


def test_update_member_dry_run_shows_diff(client_cls):
    inst = _instance(client_cls)
    inst.list_group_members.return_value = [{"id": "usr_1", "role": "reader"}]
    r = _register_and_call("folk_group", op="update_member", group_id="grp_1",
                           user_id="usr_1", role="admin", dry_run=True)
    inst.update_group_member.assert_not_called()
    assert r == {"dry_run": True, "user_id": "usr_1",
                 "changes": {"role": {"from": "reader", "to": "admin"}}}


# --- a batch cut short after a write ---------------------------------------------------

def _echoue_a(n, erreur):
    """`create_note` : the item of content `n` waits for the first, then raises."""
    import threading
    premiere = threading.Event()

    def creer(entity_id, content, **k):
        if content == n:
            premiere.wait(5)
            raise erreur
        premiere.set()
        return {"id": f"nte_{content}"}
    return creer


@pytest.mark.parametrize("statut", [401, None])
def test_bulk_cut_short_after_a_write_returns_the_receipt(client_cls, statut):
    import requests
    from oto.tools.common.errors import UpstreamHTTPError
    erreur = (UpstreamHTTPError(statut, {"message": "bad key"}, service="folk")
              if statut else requests.ConnectionError("c"))
    _instance(client_cls).create_note.side_effect = _echoue_a("1", erreur)
    r = _register_and_call("folk_record", op="create", entity="note", items=[
        {"entity_id": "per_1", "content": str(i)} for i in range(30)])
    assert "1" in [str(f["index"]) for f in r["failed"]] and r["stopped"]
    assert r["succeeded"] == len(r["created"]) >= 1
    assert r["unconfirmed"] == ([] if statut else [1])
    vus = [c["index"] for c in r["created"] + r["failed"]] + r["not_attempted"]
    assert sorted(vus) == list(range(30)), "chaque élément est dit une fois"


def test_bulk_delete_cut_short_counts_only_what_was_done(client_cls):
    import requests
    inst = _instance(client_cls)
    inst.delete_person.side_effect = [None, requests.ConnectionError("c")] + [None] * 48
    r = _register_and_call("folk_record", op="delete", entity="person",
                           ids=[f"per_{i}" for i in range(50)])
    assert r["succeeded"] + len(r["failed"]) + len(r["not_attempted"]) == 50
    assert r["succeeded"] < 50 and r["stopped"] == "upstream_unreachable"


def test_bulk_dry_run_cut_short_raises(client_cls):
    import requests
    inst = _instance(client_cls)
    inst.get_person.side_effect = [{"id": "per_0"}, requests.ConnectionError("c")]
    with pytest.raises(requests.ConnectionError):
        _register_and_call("folk_record", op="delete", entity="person",
                           ids=["per_0", "per_1"], dry_run=True)
