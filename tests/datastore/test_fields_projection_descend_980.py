"""`fields` doit projeter DÈS `_row_to_dict`, pas après coup (oto-backend#980, lot 2).

Mesuré (17/09/2026, oto cd) : un ramassage complet du vivier par `GET
/api/datastores/{datastore}/rows` coûtait 10,3 à 10,8 s de calcul Python et
70-76 Mo de JSON. Sur une page de 500 lignes, `_row_to_dict` faisait 0,56 s
cumulé, dont `flat_layers` appelée ~38 000 fois — chaque colonne DÉCLARÉE de
chaque ligne était aplatie et servie, `null` compris, avant d'être jetée par le
filtrage a posteriori (`_project_row`) pour les colonnes non demandées.

⚠️ Banc de PROPORTION, jamais de durée : une assertion en millisecondes mesure
la machine qui l'exécute, pas le code. Ce fichier compare des COMPTES d'appels
à `flat_layers`, avec et sans projection, sur la MÊME page."""
from __future__ import annotations

from _origine_servie import AVEC_ORIGINE, row_to_dict_avec_origine  # noqa: E402

from unittest.mock import patch

import pytest

from oto_mcp.datastore import core as D
from oto_mcp.datastore import layers as dsl
from oto_mcp.datastore import schema as dsv2

_SCHEMA = {"fields": [{"key": f"c{i}"} for i in range(20)]}
_ROW = {
    "row_id": "r01", "created_at": "t", "updated_at": "t",
    "data": {f"c{i}": f"v{i}" for i in range(20)},
}


def test_projection_reduit_les_appels_a_flat_layers():
    """Demander 2 colonnes sur 20 doit appeler `flat_layers` ~2 fois, pas ~20."""
    reel = dsv2.flat_layers
    with patch.object(dsv2, "flat_layers", wraps=reel) as espion:
        row_to_dict_avec_origine(_ROW, _SCHEMA, fields=frozenset({"c0", "c1"}))
        appels_projetes = espion.call_count
    espion.reset_mock()
    with patch.object(dsv2, "flat_layers", wraps=reel) as espion:
        row_to_dict_avec_origine(_ROW, _SCHEMA, fields=None)
        appels_complets = espion.call_count
    assert appels_projetes <= 2, appels_projetes
    assert appels_complets >= 20, appels_complets
    assert appels_projetes < appels_complets / 5


def test_sans_fields_le_payload_est_identique_a_avant_ce_lot():
    """`fields=None` (l'écrasante majorité des appelants existants) ne doit RIEN
    changer — même colonnes, mêmes clés méta."""
    out = row_to_dict_avec_origine(_ROW, _SCHEMA, fields=None)
    assert set(out) >= {"_id", "_created_at", "_updated_at"} | {f"c{i}" for i in range(20)}


def test_projection_garde_toujours_id_meme_non_demande():
    out = row_to_dict_avec_origine(_ROW, _SCHEMA, fields=frozenset({"c0"}))
    assert out == {"_id": "r01", "c0": "v0"}


def test_projection_TOUT_jamais_passee_ici_reste_hors_scope():
    """Le jeton `*` se résout en amont (`cursor_rows`/`page_rows`, `fields=None`
    passé au noyau) — `_row_to_dict` ne connaît que `None` ou un set concret."""
    out = row_to_dict_avec_origine(_ROW, _SCHEMA, fields=frozenset({"c0", "c1"}))
    assert set(out) == {"_id", "c0", "c1"}


def test_une_couche_ne_survit_que_nommee_elle_meme():
    """Demander `c0` ne fait pas apparaître `c0.origine` — même règle que l'ancien
    filtrage a posteriori (`_project_row`)."""
    row = {"row_id": "r02", "created_at": "t", "updated_at": "t",
           "data": {"c0": {"valeur": "v", "origine": "import"}}}
    out = row_to_dict_avec_origine(row, _SCHEMA, fields=frozenset({"c0"}))
    assert "c0.origine" not in out
    out2 = row_to_dict_avec_origine(row, _SCHEMA, fields=frozenset({"c0", "c0.origine"}))
    assert out2.get("c0.origine") == "import"


# ── trois cas posés par oto cd (17/09/2026) avant fusion de la PR #995 : la
# projection en amont sait-elle encore lire le suffixe de couche ? ──

_ROW_EMAIL = {"row_id": "r03", "created_at": "t", "updated_at": "t",
              "data": {"email": {"valeur": "a@b.c", "origine": "import"}}}
_SCHEMA_EMAIL = {"fields": [{"key": "email"}]}


def test_fields_email_point_origine_en_mode_plat_rend_la_couche():
    """`fields=["email.origine"]`, `layers="flat"` — la couche nommée survit à la
    projection en amont (elle sait reconnaître `email.origine` comme une couche
    de la colonne `email`, pas une colonne inconnue)."""
    out = row_to_dict_avec_origine(
        _ROW_EMAIL, _SCHEMA_EMAIL, fields=frozenset({"email.origine"}))
    assert out.get("email.origine") == "import"
    # Le nom nu n'a pas été demandé : il ne doit pas apparaître.
    assert "email" not in out


def test_fields_email_seul_en_mode_plat_ne_ramene_pas_ses_couches():
    """`fields=["email"]`, `layers="flat"` — la colonne rend sa valeur SANS ses
    couches : demander `email` ne fait pas apparaître `email.origine` (même
    règle que l'ancien filtrage a posteriori `_project_row`, INCHANGÉE par ce
    lot — ce n'est pas une régression, c'est le contrat déjà servi)."""
    out = row_to_dict_avec_origine(
        _ROW_EMAIL, _SCHEMA_EMAIL, fields=frozenset({"email"}))
    assert out.get("email") == "a@b.c"
    assert "email.origine" not in out


def test_fields_email_en_mode_nested_garde_ses_couches():
    """`fields=["email"]`, `layers="nested"` — en nested, `fields` nomme des
    COLONNES (jamais de couches) ; la cellule projetée garde sa forme nested
    complète (`valeur`/`origine`/…), rien n'est aplati à côté."""
    out = row_to_dict_avec_origine(
        _ROW_EMAIL, _SCHEMA_EMAIL, fields=frozenset({"email"}), layers=dsl.NESTED)
    assert out.get("email") == {"valeur": "a@b.c", "origine": "import"}
    assert "email.origine" not in out


# ── l'ordre, pas seulement le résultat : rougit si la projection repasse après ──

def test_ordre_la_projection_doit_operer_AVANT_l_aplatissement():
    """Un correctif qui calculerait la ligne complète puis filtrerait ferait le
    MÊME nombre d'appels à `flat_layers` qu'une lecture non projetée — c'est
    précisément le défaut que ce lot corrige. Ce banc rougit si quelqu'un
    réintroduit ce chemin."""
    reel = dsv2.flat_layers
    with patch.object(dsv2, "flat_layers", wraps=reel) as espion:
        row_to_dict_avec_origine(_ROW, _SCHEMA, fields=frozenset({"c0.comment"}))
    assert espion.call_count == 1, (
        "flat_layers a été appelée pour des colonnes non demandées : "
        "la projection est appliquée APRÈS l'aplatissement, pas avant")


def test_une_projection_sur_des_noms_nus_n_aplatit_rien():
    """16/10/2026 : demander `c0` NU ne sert aucune couche de `c0` — `flat_layers`
    n'a rien à fabriquer. Payée puis jetée pour chaque colonne, elle rendait une
    projection sur 260 noms nus plus chère que la ligne complète."""
    reel = dsv2.flat_layers
    with patch.object(dsv2, "flat_layers", wraps=reel) as espion:
        out = row_to_dict_avec_origine(_ROW, _SCHEMA, fields=frozenset(_ROW["data"]))
    assert espion.call_count == 0
    assert {k: out[k] for k in _ROW["data"]} == _ROW["data"]


# ── quadratique en clés-de-ligne × colonnes-de-fields, corrigé le 18/09/2026 ──
# (profil GIL de prod, oto cd : `_pertinente` reparcourait `fields` en entier
# pour CHAQUE clé de la ligne, deux fois — couches puis valeurs.)

class _FieldsCompteIterations(frozenset):
    """Un `frozenset` qui compte combien de fois on l'ITÈRE (`for f in fields`),
    par opposition au nombre de tests d'appartenance (`in`), qui restent O(1)
    et ne trahiraient pas un retour au balayage linéaire par clé."""
    iterations: list = None

    def __new__(cls, *args, **kwargs):
        obj = super().__new__(cls, *args, **kwargs)
        obj.iterations = []
        return obj

    def __iter__(self):
        self.iterations.append(1)
        return super().__iter__()


def test_le_balayage_de_fields_ne_depend_plus_du_nombre_de_cles_de_la_ligne():
    """Avant ce lot, `_pertinente` reparcourait `fields` (`any(f.startswith(...)
    for f in fields)`) pour CHAQUE clé de `data`, deux fois (couches puis
    valeurs) — un nombre d'itérations de `fields` proportionnel au nombre de
    clés de la ligne. Ce banc compare une ligne à 5 clés et une ligne à 200
    clés, MÊME `fields` : le nombre d'itérations de `fields` doit être IDENTIQUE
    dans les deux cas (le pré-calcul des bases n'itère `fields` qu'une fois, au
    début de l'appel — jamais par clé)."""
    schema_5 = {"fields": [{"key": f"c{i}"} for i in range(5)]}
    schema_200 = {"fields": [{"key": f"c{i}"} for i in range(200)]}
    row_5 = {"row_id": "r5", "created_at": "t", "updated_at": "t",
             "data": {f"c{i}": f"v{i}" for i in range(5)}}
    row_200 = {"row_id": "r200", "created_at": "t", "updated_at": "t",
               "data": {f"c{i}": f"v{i}" for i in range(200)}}

    fields_5 = _FieldsCompteIterations({"c0", "c1"})
    row_to_dict_avec_origine(row_5, schema_5, fields=fields_5)
    iterations_5_cles = len(fields_5.iterations)

    fields_200 = _FieldsCompteIterations({"c0", "c1"})
    row_to_dict_avec_origine(row_200, schema_200, fields=fields_200)
    iterations_200_cles = len(fields_200.iterations)

    assert iterations_5_cles == iterations_200_cles, (
        f"le nombre d'itérations de `fields` dépend du nombre de clés de la "
        f"ligne ({iterations_5_cles} pour 5 clés, {iterations_200_cles} pour "
        "200 clés) — le balayage est redevenu O(clés × champs), pas O(clés + "
        "champs)")
    assert iterations_5_cles <= 1, (
        "fields` est itéré plus d'une fois par appel à _row_to_dict — le "
        f"pré-calcul des bases n'est plus unique ({iterations_5_cles} fois)")


@pytest.fixture
def store(monkeypatch):
    rows = [{"row_id": f"r{i:02d}", "created_at": "t", "updated_at": "t",
             "data": {f"c{i}": f"v{i}" for i in range(20)}} for i in range(1, 4)]

    def _fake_page(ns_id, *, offset=0, limit=50, order_by=None, order_dir="desc",
                   q=None, filters=None, order_type=None, order_options=None, cles_data=None):
        return rows[offset:offset + limit]

    def _fake_count(ns_id, *, q=None, filters=None, jusqua=None):
        return len(rows)

    def _fake_page_mince(ns_id, *, offset=0, limit, order_by=None, order_dir="desc",
                         filters=None, cles_data=None):
        return rows[offset:offset + limit]

    monkeypatch.setattr(D.db, "datastore_list_rows", _fake_page)
    # Tri par défaut sans recherche : la page passe par le chemin mince.
    monkeypatch.setattr(D.db, "datastore_page_mince", _fake_page_mince)
    monkeypatch.setattr(D.db, "datastore_count_rows", _fake_count)
    s = D.DatastorePg("u1")
    monkeypatch.setattr(s, "_resolve", lambda ns, write=False: 1)
    monkeypatch.setattr(s, "_schema_of", lambda ns_id: _SCHEMA)
    return s


def test_page_rows_fields_absent_meme_payload_qu_avant(store):
    """Contrat REST inchangé sans `fields` (#980 lot 2 : additif, jamais cassant)."""
    page = store.page_rows("ns", limit=10)
    assert set(page["rows"][0]) == {"_id", "_created_at", "_updated_at"} | {
        f"c{i}" for i in range(20)}


def test_page_rows_fields_projette_chaque_ligne(store):
    page = store.page_rows("ns", limit=10, fields=["c0", "c1"])
    assert all(set(r) == {"_id", "c0", "c1"} for r in page["rows"])


def test_page_rows_fields_etoile_egale_absence(store):
    page = store.page_rows("ns", limit=10, fields=["*"])
    assert set(page["rows"][0]) == {"_id", "_created_at", "_updated_at"} | {
        f"c{i}" for i in range(20)}
