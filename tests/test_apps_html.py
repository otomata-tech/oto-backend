"""`apps_html.avertissements` — ce que le HTML d'une app demande hors de son manifeste.

Lecture du texte, jamais une exécution : un appel écrit en clair est jugé, un appel
passé par variable ne l'est pas. Les assertions portent sur le champ et la ligne
nommés, pas sur la phrase entière.
"""
import pytest

from oto_mcp.capabilities.apps_html import MAX_APPELS, MAX_WARNINGS, avertissements

M = {"tables": {
    "leads": {"table": "12", "fields": ["name", "status", "tags"]},
    "all": {"table": "13", "fields": None},
}}


def _w(html, manifest=M):
    return avertissements(manifest, html)


def test_rien_a_dire():
    html = """<script>
      oto.rows("leads", {orderBy: "name", filter: {status: "new", _created_at: {gte: d}}});
      oto.rows("leads", {orderBy: "_created_at", orderDir: "desc"});
      oto.rows('all', {orderBy: 'anything', q: 'acme'});
      oto.aggregate("leads", {groupBy: "status", metrics: [{op: "count_rows"}]});
      oto.aggregate("leads", {groupBy: "tags[]"});
    </script>"""
    assert _w(html) == []


def test_tri_non_declare_nomme_champ_et_ligne():
    html = '<p>x</p>\n<script>\noto.rows("leads", {limit: 50, orderBy: "score"})\n</script>'
    (w,) = _w(html)
    assert w.startswith("Line 3:") and '"score"' in w and "tables.leads.fields" in w
    assert "_created_at" in w


def test_filtre_regroupement_mesure_recherche():
    html = """
      oto.rows("leads", {filter: {"owner": "me", status: "x", city}});
      oto.rows("leads", {q: "acme"});
      oto.aggregate("leads", {groupBy: "stage"});
      oto.aggregate("leads", {metrics: [{op: "sum", field: "amount"}, {op: "count_rows"}]});
    """
    w = _w(html)
    assert len(w) == 4
    assert "owner, city" in w[0]
    assert "`q`" in w[1]
    assert '"stage"' in w[2]
    assert '"amount"' in w[3]


def test_table_non_declaree():
    (w,) = _w('oto.rows("contacts")')
    assert '"contacts"' in w and "leads, all" in w


def test_appel_par_variable_non_juge():
    assert _w("oto.rows(t, opts); oto.rows('leads', opts)") == []


def test_tri_hors_appel_juge_contre_tous_les_tableaux():
    # Une fonction d'aide : la table ne se lit pas, le tri si.
    m = {"tables": {"leads": {"table": "12", "fields": ["name"]}}}
    w = _w('const OPTS = {orderBy: "score"}; load("leads", OPTS);', m)
    assert len(w) == 1 and '"score"' in w[0]
    assert _w('const OPTS = {orderBy: "name"};', m) == []
    assert _w('const OPTS = {orderBy: "_updated_at"};', m) == []
    # Un tableau sans liste de champs lit tout : rien à dire.
    assert _w('const OPTS = {orderBy: "score"};') == []


def test_chaines_et_commentaires_ne_trompent_pas_l_equilibrage():
    html = """oto.rows("leads", {
      // a ) in a comment, and one in a string: ")"
      filter: {status: "a) b"},
      orderBy: "score",
    })"""
    (w,) = _w(html)
    assert '"score"' in w


def test_borne_et_sans_html():
    html = "\n".join(f'oto.rows("leads", {{orderBy: "f{i}"}})' for i in range(50))
    assert len(_w(html)) == MAX_WARNINGS
    assert _w(None) == [] and _w("") == []


def test_meme_phrase_une_fois():
    assert len(_w('oto.rows("leads", {orderBy: "x"}); oto.rows("leads", {orderBy: "x"})')) == 1


def test_seul_le_script_est_lu():
    """Le texte de la page (« don't », un `oto.rows` cité en exemple) n'est pas du
    code ; un gabarit sur plusieurs lignes ne décale rien ; la ligne reste juste."""
    html = """<p>Don't sort by oto.rows("leads", {orderBy: "nope"}) here.</p>
<script>
  const row = r => `<li>
    ${r.name}</li>`;
  oto.rows("leads", {orderBy: "score"});
</script>
<p>It's fine.</p>"""
    (w,) = _w(html)
    assert w.startswith("Line 5:") and '"score"' in w


def test_le_pont_sous_un_autre_nom():
    html = """<script>
const T = window.oto;
T.rows("leads", {orderBy: "score"});
window.oto.aggregate("leads", {groupBy: "stage"});
</script>"""
    w = _w(html)
    assert len(w) == 2 and w[0].startswith("Line 3:") and '"stage"' in w[1]


def test_au_plus_max_appels_examines():
    """La lecture est bornée : au-delà de `MAX_APPELS` appels, plus rien n'est jugé."""
    sages = "\n".join('oto.rows("leads", {orderBy: "name"})' for _ in range(MAX_APPELS))
    assert _w(sages + '\noto.rows("leads", {orderBy: "score"})') == []
    assert len(_w('oto.rows("leads", {orderBy: "score"})\n' + sages)) == 1


def test_balises_et_parentheses_jamais_fermees_ne_font_pas_tout_relire():
    """Un `<script` sans `>` et un `(` jamais fermé, répétés : chacun s'arrête vite au
    lieu de relire le reste du texte (sinon ce test ne finit pas)."""
    html = "<script" * 50_000 + '\noto.rows("leads", {orderBy: "score"})'
    (w,) = _w(html)
    assert '"score"' in w
    assert _w('oto.rows("leads", {' * 20_000) == []


# ── Les écritures ───────────────────────────────────────────────────────────

E = {"tables": {
    "leads": {"table": "12", "fields": ["email", "status", "note", "score"],
              "set": {"status": ["new", "won"], "note": "text", "score": "number",
                      "due": "date", "hot": "boolean", "vide": []},
              "add": ["email", "status", "note", "city"]},
    "ro": {"table": "13", "fields": ["name"], "set": {}, "add": []},
}}


def test_ecritures_valides_ou_dynamiques_rien_a_dire():
    html = """
      oto.set("leads", id, "status", "won");
      oto.set("leads", id, "note", "");
      oto.set("leads", id, "status", next);
      oto.set("leads", id, field, "anything");
      oto.set("leads", id, "status", ok ? "won" : "lost");
      oto.set("leads", ...args);
      oto.set(t, id, "nope", "x");
      oto.update("leads", id, {status: "new", score: 3.5, due: "2027-01-02", hot: false});
      oto.update("leads", id, {score: null, note: `a ${b}`, nope: undefined});
      oto.update("leads", id, values);
      oto.update("leads", id, {status: "bad", ...values});
      oto.update("leads", id, {status: "bad", [k]: v});
      oto.update("leads", id, {note: v.replace(/'/g, ""), nope: "', x"});
      oto.add("leads", {email, status: "anything goes", city: "Paris"});
      oto.add("leads", Object.fromEntries(new FormData(f)));
      oto.upsert("leads", {email: e, status: "new", note: "n"});
      oto.remove("ro", id);
      oto.add("ro", v);
      oto.upsert("ro", v);
    """
    assert _w(html, E) == []


def test_ecriture_table_non_declaree():
    w = _w('oto.set("x1", id, "a", "b"); oto.update("x2", id, v);'
           'oto.add("x3", v); oto.upsert("x4", v)', E)
    assert [f'"x{i}"' in m for i, m in enumerate(w, 1)] == [True] * 4


def test_ecriture_champ_non_declare():
    w = _w("""oto.set("leads", id, "owner", v);
oto.update("leads", id, {status: "won", owner: v, city});
oto.add("leads", {email: e, "owner": v, ...rest});
oto.set("leads", id, "vide", v);
oto.set("ro", id, "name", v);
oto.add("ro", {name: v});
oto.upsert("ro", {name: v});""", E)
    assert len(w) == 7
    assert "changes owner," in w[0] and "tables.leads.set" in w[0]
    assert w[1].startswith("Line 2:") and "owner, city" in w[1]
    assert "fills owner," in w[2] and "tables.leads.add" in w[2]
    assert "changes vide," in w[3]
    assert "declared: none" in w[4]
    assert "tables.ro.add" in w[5] and "tables.ro.add" in w[6]


def test_ecriture_valeur_hors_de_set():
    w = _w("""oto.set("leads", id, "status", "lost");
oto.update("leads", id, {status: "lost", score: "3", due: "tomorrow", hot: 1, note: 4});
oto.upsert("leads", {email: e, status: 'lost'});
oto.set("leads", id, "score", v);
oto.set("leads", id, "status", null);""", E)
    assert len(w) == 9
    assert "lost" in w[0] and "allowed: new, won" in w[0]
    assert [m.startswith("Line 2:") for m in w].count(True) == 5
    assert w[6].startswith("Line 3:")
    assert "oto.update" in w[7]


def test_upsert_un_seul_champ_hors_de_set_peut_etre_la_cle():
    assert _w('oto.upsert("leads", {email: e, status: s})', E) == []
    (w,) = _w('oto.upsert("leads", {email: e, city: c})', E)
    assert "email, city" in w and "unique key" in w
    (w,) = _w('oto.upsert("leads", {email: e, score: 1})', E)
    assert "fills score," in w


def test_un_champ_impose_par_le_perimetre_d_un_role_passe_a_l_ajout():
    m = {**E, "roles": {"rep": {"rows": {"leads": {"owner": "$email"}}}}}
    assert _w('oto.add("leads", {email: e, owner: me})', m) == []
    assert len(_w('oto.add("leads", {email: e, owner: me})', E)) == 1


def test_pont_renomme_homonyme_d_un_set_ou_d_une_map():
    html = """const s = window.oto;
s.set("leads", id, "owner", v);
function f() { const s = new Set(); s.add("seen"); }
function g() { const s = new Map(); s.set("k", v); }"""
    (w,) = _w(html, E)
    assert w.startswith("Line 2:")


def test_un_champ_ecrit_nomme_orderby_n_est_pas_un_tri():
    m = {"tables": {"views": {"table": "1", "fields": ["orderBy"], "set": {"orderBy": "text"}}}}
    assert _w('oto.update("views", id, {orderBy: "score"})', m) == []


def test_ecritures_bornees():
    assert _w('oto.update("leads", id, {' * 20_000, E) == []
    html = "\n".join(f'oto.set("leads", id, "f{i}", v)' for i in range(50))
    assert len(_w(html, E)) == MAX_WARNINGS


# ── Le second nom du pont ───────────────────────────────────────────────────

@pytest.mark.parametrize("appel", [
    'acme.rows("leads", {filter: {zip: 1}})',
    'window.acme.rows("leads", {filter: {zip: 1}})',
    'const T = window.acme;T.rows("leads", {filter: {zip: 1}})',
    'const T = window.acme || window.oto;T.rows("leads", {filter: {zip: 1}})',
    'acme.set("leads", id, "owner", v)',
    'const T = acme;T.update("leads", id, {owner: v})',
])
def test_le_pont_sous_le_nom_du_produit(appel):
    assert len(avertissements(E, appel, ["acme"])) == 1
    assert avertissements(E, appel) == []        # aucun nom déclaré : pas le pont
    # `oto` reste lu à côté.
    assert len(avertissements(E, appel.replace("acme", "oto"), ["acme"])) == 1


def test_nombre_d_arguments_direct_ou_renomme():
    # Direct : jugé comme `oto`. Une copie renommée : l'appel complet seulement.
    assert len(avertissements(E, 'acme.add("nope")', ["acme"])) == 1
    assert avertissements(E, 'const s = window.acme; s.add("nope")', ["acme"]) == []


@pytest.mark.parametrize("nom", ["", "ac-me", "2acme", "a.b", "a|b", "acme "])
def test_un_nom_qui_n_est_pas_un_identifiant_est_ignore(nom):
    html = 'acme.rows("leads", {filter: {zip: 1}}); b.rows("nope")'
    assert avertissements(E, html, [nom]) == []
    assert len(avertissements(E, 'oto.rows("nope")', [nom])) == 1


def test_un_nom_plus_long_n_est_pas_le_pont():
    html = 'const T = window.acmeConfig; T.rows("nope"); const U = acme.manifest; U.rows("nope")'
    assert avertissements(E, html, ["acme"]) == []
