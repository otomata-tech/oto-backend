"""Clé métier = contrainte (#109 ch.3) — cycle de vie + convergence sous course.

Le SQL (index d'expression UNIQUE partiel, merge des doublons, plan indexé) a été
validé empiriquement sur PG 16 (2026-07-06). Ici : la logique du STORE, seams db
stubés — (1) set_schema refuse une clé sur données sales, pose/dépose l'index ;
(2) le batch write convertit une UniqueViolation (course perdue) en update-merge,
et relève franchement une violation inexpliquée.
"""
import pytest
from psycopg.errors import UniqueViolation

from oto_mcp.datastore import core as dsm
from oto_mcp.datastore.core import DatastorePg

#: Le tableau des bancs d'écriture : clé métier déclarée, colonnes écrites déclarées.
SCHEMA = {"key": "member_id",
          "fields": [{"key": k} for k in ("member_id", "x", "y", "autre")]}


def _fake_merge_locked(rows):
    """Stub de `db.datastore_merge_row_locked` (seam verrou de ligne #197) sur un
    dict `rows` en mémoire : reproduit get -> apply_fn -> update de façon
    séquentielle. Renvoie (row, merged) ou None si la row n'existe pas."""
    def merge_locked(ns_id, row_id, apply_fn, updated_at, **k):
        if row_id not in rows:
            return None
        merged = apply_fn(dict(rows[row_id]))
        rows[row_id] = dict(merged)
        return ({"row_id": row_id, "created_at": "t0", "updated_at": updated_at,
                 "data": dict(merged)}, merged)
    return merge_locked


@pytest.fixture()
def store(monkeypatch):
    st = DatastorePg("u", acting_org=35)
    monkeypatch.setattr(st, "_resolve", lambda ns, write=False: 7)
    calls = {"set": [], "dups": []}
    monkeypatch.setattr(dsm.db, "set_datastore_schema",
                        lambda ns_id, schema: calls["set"].append((ns_id, schema)))
    monkeypatch.setattr(dsm.db, "datastore_key_dup_groups",
                        lambda ns_id, key: calls["dups"].append((ns_id, key)) or [])
    # `set_schema` RELIT le schéma en place avant de le remplacer, pour nommer ce
    # qu'il efface (#388) : sans ce stub le banc part chercher une vraie table.
    monkeypatch.setattr(st, "_ns_of", lambda ns_id: {})
    # oto-backend#479 : le relevé des lignes en place compte d'abord le tableau — vide ici.
    monkeypatch.setattr(dsm.db, "datastore_count_rows", lambda *a, **k: 0)
    return st, calls


# ── set_schema : cycle de vie de la contrainte ───────────────────────────────

def test_set_schema_with_new_key_checks_duplicates_and_writes_no_ddl(store):
    """Une clé NEUVE se contrôle (doublons) puis s'écrit avec le schéma : la colonne
    `bkey` se recalcule en base, par déclencheur — aucun index à poser
    (`db/cle_metier.py`)."""
    st, calls = store
    st.set_schema("t", {"key": "member_id", "fields": []})
    assert calls["dups"] == [(7, "member_id")]
    assert calls["set"] == [(7, {"key": "member_id", "fields": []})]


def test_set_schema_without_key_checks_nothing(store):
    st, calls = store
    st.set_schema("t", {"fields": []})
    assert calls["dups"] == [] and len(calls["set"]) == 1


def test_set_schema_keeping_the_key_rereads_no_row(store, monkeypatch):
    """oto#82 : une pose qui GARDE la clé (un libellé) ne relit aucune ligne."""
    st, calls = store
    champ = {"key": "member_id", "type": "text"}
    monkeypatch.setattr(st, "_ns_of", lambda ns_id: {"schema": {"key": "member_id",
                                                                "fields": [champ]}})
    monkeypatch.setattr(dsm.db, "datastore_row_keys", lambda ns_id, sample=1000: [])
    st.set_schema("t", {"key": "member_id", "fields": [{**champ, "label": "x"}]})
    assert calls["dups"] == []


def test_set_schema_refuses_key_on_dirty_data(store, monkeypatch):
    st, calls = store
    monkeypatch.setattr(dsm.db, "datastore_key_dup_groups",
                        lambda ns_id, key: [{"value": "m-42", "n": 3}])
    with pytest.raises(ValueError, match="DOUBLON"):
        st.set_schema("t", {"key": "member_id"})
    assert calls["set"] == []   # rien persisté sur refus


def test_a_duplicate_written_during_the_pose_is_the_same_refusal(store, monkeypatch):
    """Course : le contrôle ne voit rien, l'écriture du schéma heurte l'index (le
    recalcul de `bkey`). Le refus est celui du contrôle, relu — jamais un 500."""
    st, calls = store
    vu = {"n": 0}

    def dups(ns_id, key):
        vu["n"] += 1
        return [] if vu["n"] == 1 else [{"value": "m-42", "n": 2}]

    def heurte(ns_id, schema):
        raise UniqueViolation("duplicate key uq_datastore_rows_bkey")

    monkeypatch.setattr(dsm.db, "datastore_key_dup_groups", dups)
    monkeypatch.setattr(dsm.db, "set_datastore_schema", heurte)
    with pytest.raises(ValueError, match="DOUBLON"):
        st.set_schema("t", {"key": "member_id", "fields": []})


# ── batch write : convergence sous course (UniqueViolation → update) ─────────

@pytest.fixture()
def race(monkeypatch):
    """Simule la course : le lookup ne voit rien, l'insert viole (un write
    concurrent a gagné), la ligne gagnante devient trouvable au 2e lookup."""
    st = DatastorePg("u", acting_org=35)
    state = {"rows": {"winner": {"member_id": "A", "x": 1}}, "lookups": 0}

    def find(ns_id, key, kv):
        state["lookups"] += 1
        return "winner" if state["lookups"] > 1 and str(kv) == "A" else None

    monkeypatch.setattr(dsm.db, "datastore_find_row_id_by_key", find)
    monkeypatch.setattr(dsm.db, "datastore_insert_row",
                        lambda ns_id, rid, data: (_ for _ in ()).throw(
                            UniqueViolation("duplicate key uq_datastore_rows_bkey")))
    monkeypatch.setattr(dsm.db, "datastore_merge_row_locked",
                        _fake_merge_locked(state["rows"]))
    # Le lot juge ses doublons de clé sur le texte que la base rend (oto#141) : sans PG, `str`.
    monkeypatch.setattr(dsm.db, "datastore_textes_de_cle",
                        lambda valeurs: [str(v) for v in valeurs])
    monkeypatch.setattr(dsm.db, "get_datastore_by_id",
                        lambda ns_id: {"id": ns_id, "schema": SCHEMA})
    return st, state


def test_lost_race_converges_to_update(race):
    st, state = race
    out = st._write_rows_to_ns(7, [{"member_id": "A", "y": 2}], key="member_id",
                               cle_passee=True)
    # oto#141 : la fusion de la course perdue est DITE, rang et clé compris.
    assert out == {"inserted": 0, "updated": 1, "count": 1,
                   "key": "member_id", "ids": ["winner"],
                   "fusions": [{"rang": 1, "dans_rang": None, "id": "winner",
                                "cle": {"member_id": "A"}}]}
    assert state["rows"]["winner"] == {"member_id": "A", "x": 1, "y": 2}  # merge


def test_unexplained_violation_raises(race, monkeypatch):
    # La violation ne s'explique pas par la clé déclarée (row sans cette clé) →
    # erreur FRANCHE, jamais un repli muet.
    st, _ = race
    with pytest.raises(UniqueViolation):
        st._write_rows_to_ns(7, [{"autre": "champ"}], key=None)


# ── append unitaire : même dédup clé-métier que le batch (Sentry ds_bkey_109, avant `bkey`) ──

def test_append_row_existing_key_merges_not_500(monkeypatch):
    """Régression Sentry STARLETTE-3B : un append REST unitaire qui demande la fusion
    (`upsert=True`) sur une clé métier DÉJÀ présente doit MERGER (comme le batch), pas
    remonter une UniqueViolation."""
    st = DatastorePg("u", acting_org=35)
    monkeypatch.setattr(st, "_resolve", lambda ns, write=False: 7)
    monkeypatch.setattr(st, "declared_key", lambda ns: "member_id")
    monkeypatch.setattr(dsm.db, "get_datastore_by_id",
                        lambda ns_id: {"id": ns_id, "schema": SCHEMA})
    rows = {"r1": {"member_id": "A", "x": 1}}
    monkeypatch.setattr(dsm.db, "datastore_find_row_id_by_key",
                        lambda ns_id, key, kv: "r1" if str(kv) == "A" else None)
    monkeypatch.setattr(dsm.db, "datastore_merge_row_locked", _fake_merge_locked(rows))
    # insert ne doit JAMAIS être atteint (la clé existe) — le câbler à un raise le prouve
    monkeypatch.setattr(dsm.db, "datastore_insert_row",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("insert appelé")))

    out = st.append_row("t", {"member_id": "A", "y": 2}, upsert=True)
    assert out["_id"] == "r1"
    assert rows["r1"] == {"member_id": "A", "x": 1, "y": 2}  # merge, pas d'écrasement


def test_append_row_lost_race_converges(monkeypatch):
    """Course : lookup ne voit rien, l'insert viole l'index, le 2e lookup trouve la
    gagnante → merge au lieu de 500 (l'ajout demande la fusion, `upsert=True`)."""
    st = DatastorePg("u", acting_org=35)
    monkeypatch.setattr(st, "_resolve", lambda ns, write=False: 7)
    monkeypatch.setattr(st, "declared_key", lambda ns: "member_id")
    monkeypatch.setattr(dsm.db, "get_datastore_by_id",
                        lambda ns_id: {"id": ns_id, "schema": SCHEMA})
    rows = {"winner": {"member_id": "A", "x": 1}}
    state = {"lookups": 0}
    def find(ns_id, key, kv):
        state["lookups"] += 1
        return "winner" if state["lookups"] > 1 and str(kv) == "A" else None
    monkeypatch.setattr(dsm.db, "datastore_find_row_id_by_key", find)
    monkeypatch.setattr(dsm.db, "datastore_insert_row",
                        lambda ns_id, rid, data: (_ for _ in ()).throw(
                            UniqueViolation("duplicate key uq_datastore_rows_bkey")))
    monkeypatch.setattr(dsm.db, "datastore_merge_row_locked", _fake_merge_locked(rows))

    out = st.append_row("t", {"member_id": "A", "y": 2}, upsert=True)
    assert out["_id"] == "winner"
    assert rows["winner"] == {"member_id": "A", "x": 1, "y": 2}


# ── update ciblé : collision clé-métier = erreur actionnable, pas 500 ──────────

def _fusion_en_violation(ns_id, rid, apply_fn, updated_at, **k):
    """La violation d'unicité part de l'UPDATE, donc de la fusion sous verrou où le patch
    par `id` écrit depuis le 12/09/2026 : `apply_fn` a tourné, l'UPDATE lève."""
    apply_fn(dict(dsm.db.datastore_get_row(ns_id, rid)["data"]))
    raise UniqueViolation("duplicate key uq_datastore_rows_bkey")


def test_update_row_key_collision_raises_valueerror_not_500(monkeypatch):
    """Régression Sentry ds_bkey_139 (avant `bkey`) : un `data_write` avec `id` (update ciblé) qui
    pousse la clé métier vers une valeur DÉJÀ tenue par une AUTRE row viole l'index
    UNIQUE. Contrairement au batch (merge), un update ciblé ne peut pas basculer sur
    une autre row → ValueError (→ INVALID_PARAMS actionnable), jamais un 500 opaque."""
    st = DatastorePg("u", acting_org=35)
    monkeypatch.setattr(st, "_resolve", lambda ns, write=False: 7)
    monkeypatch.setattr(dsm.db, "datastore_get_row",
                        lambda ns_id, rid: {"data": {"siren": "111", "x": 1}})
    monkeypatch.setattr(st, "_ns_of",
                        lambda ns_id: {"datastore": "t",
                                       "schema": {"key": "siren", "fields": []}})
    monkeypatch.setattr(st, "_check_row", lambda *a, **k: None)
    monkeypatch.setattr(dsm.db, "datastore_active_lease", lambda ns_id, rid: None)
    monkeypatch.setattr(dsm.db, "datastore_merge_row_locked", _fusion_en_violation)

    with pytest.raises(ValueError, match="siren=852238906"):
        st.update_row("t", "row-x", {"siren": "852238906"})


def test_update_row_unexplained_violation_reraises(monkeypatch):
    """Violation SANS clé métier déclarée → on relève franchement (pas de repli muet)."""
    st = DatastorePg("u", acting_org=35)
    monkeypatch.setattr(st, "_resolve", lambda ns, write=False: 7)
    monkeypatch.setattr(dsm.db, "datastore_get_row",
                        lambda ns_id, rid: {"data": {"x": 1}})
    monkeypatch.setattr(st, "_ns_of",  # pas de key
                        lambda ns_id: {"datastore": "t", "schema": {"fields": []}})
    monkeypatch.setattr(st, "_check_row", lambda *a, **k: None)
    monkeypatch.setattr(dsm.db, "datastore_active_lease", lambda ns_id, rid: None)
    monkeypatch.setattr(dsm.db, "datastore_merge_row_locked", _fusion_en_violation)

    with pytest.raises(UniqueViolation):
        st.update_row("t", "row-x", {"x": 2})
