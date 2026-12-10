"""`db.projects.duplicate_project` — copie profonde d'un projet (ADR 0032 §7 B5a).

On monkeypatche les sous-fonctions de domaine (pas de DB) pour vérifier la logique
de remap de l'arbre des docs, la préservation des liens, et la copie S3 des fichiers.
"""
import oto_mcp.db.projects as PJ
import oto_mcp.media_store as MS
import oto_mcp.org_store as OS

# Le copieur lit tout : ce banc décrit la copie, pas la garde de lecture (tests dédiés
# en bas : `test_duplicate_skips_*_the_copier_cannot_read`).
_LIT = lambda t, rid: True  # noqa: E731


def _wire(monkeypatch, *, src):
    """Câble les seams de domaine + un compteur d'id pour les créations."""
    created = {"projects": [], "docs": [], "links": [], "files": [], "activity": []}
    counter = {"pid": 100, "doc": 200}

    def create_project(ot, oid, name, brief_md="", created_by=None, context_org_id=None):
        # `context_org_id` (ADR 0068) : une copie PERSONNELLE est rangée dans l'org où
        # l'on travaille sans y être partagée. Le stub le RETIENT plutôt que de
        # l'avaler — un seam qui accepte tout et ne garde rien ne prouve plus rien.
        counter["pid"] += 1
        created["projects"].append((counter["pid"], ot, oid, name, brief_md, created_by,
                                    context_org_id))
        return counter["pid"]

    def create_doc(pid, title, *, parent_id=None, body_md="", kind="doc", created_by=None):
        counter["doc"] += 1
        created["docs"].append({"new_id": counter["doc"], "pid": pid, "title": title,
                                "parent_id": parent_id, "body_md": body_md, "kind": kind})
        return counter["doc"]

    monkeypatch.setattr(PJ, "get_project_by_id", lambda pid: src["project"] if pid == 7 else None)
    monkeypatch.setattr(PJ, "create_project", create_project)
    monkeypatch.setattr(PJ, "list_docs_for_project", lambda pid: list(src["docs"]))
    monkeypatch.setattr(PJ, "create_doc", create_doc)
    def _liens(pid):
        # La forme RÉELLE de `db.list_project_links` : un lien tableau/procédure DANS la
        # portée du projet porte son `datastore_id` / `procedure_id` — la clé que la
        # copie lit. Ce banc tient tout lien numérique pour dans la portée, sauf ceux
        # que `src["hors_portee"]` nomme.
        hors = set(src.get("hors_portee", ()))
        out = []
        for l in src["links"]:
            l = dict(l)
            ref = str(l.get("target_ref") or "")
            if ref.isdigit() and ref not in hors:
                if l["target_type"] == "tableau":
                    l["datastore_id"] = int(ref)
                elif l["target_type"] == "procedure":
                    l["procedure_id"] = int(ref)
            out.append(l)
        return out

    monkeypatch.setattr(PJ, "list_project_links", _liens)
    monkeypatch.setattr(PJ, "add_project_link",
                        lambda pid, tt, tr, label=None, role=None, config=None, slot=None:
                        created["links"].append((pid, tt, tr, label, role, config)))
    monkeypatch.setattr(PJ, "list_project_files", lambda pid: list(src["files"]))
    monkeypatch.setattr(PJ, "add_project_file",
                        lambda pid, key, fn, **kw: created["files"].append((pid, key, fn, kw)))
    monkeypatch.setattr(PJ, "log_project_activity",
                        lambda pid, sub, action, detail=None: created["activity"].append((pid, action, detail)))
    monkeypatch.setattr(MS, "copy_object", lambda src_key, prefix, owner_id: f"{prefix}/{owner_id}/copied/{src_key.split('/')[-1]}")

    # Seams datastore (provisioning tableau, ADR 0032 §6) — store en mémoire.
    ns_store = {n["id"]: n for n in src.get("datastores", [])}
    ns_rows = src.get("ns_rows", {})
    counter["ns"] = 500
    provisioned = created["provisioned_ns"] = []
    created["schemas_set"] = []
    created["rows_inserted"] = []

    def create_datastore(ot, oid, name, *, context_org_id):
        if any(p["key"] == (ot, oid, name) for p in provisioned):
            raise ValueError("exists")          # simule l'unicité (owner, name)
        counter["ns"] += 1
        provisioned.append({"id": counter["ns"], "key": (ot, oid, name),
                            "owner": (ot, oid), "name": name,
                            "context_org_id": context_org_id})
        return counter["ns"]

    monkeypatch.setattr(PJ, "get_datastore_by_id", lambda nid: ns_store.get(nid))
    monkeypatch.setattr(PJ, "create_datastore", create_datastore)
    monkeypatch.setattr(PJ, "set_datastore_schema",
                        lambda nid, schema: created["schemas_set"].append((nid, schema)))
    monkeypatch.setattr(PJ, "datastore_list_rows",
                        lambda nid, limit=None: list(ns_rows.get(nid, [])))
    monkeypatch.setattr(PJ, "datastore_insert_row",
                        lambda nid, row_id, data: created["rows_inserted"].append((nid, row_id, data)))
    return created


def test_duplicate_copies_brief_and_owner(monkeypatch):
    src = {"project": {"id": 7, "brief_md": "le brief"}, "docs": [], "links": [], "files": []}
    created = _wire(monkeypatch, src=src)
    new_id, warnings = PJ.duplicate_project(7, "Copie", "org", "42", copied_by="u1", lisible=_LIT)
    assert new_id == 101 and warnings == []
    # Le dernier None = `context_org_id` : NULL pour une copie d'ORG, dont le contexte
    # se dérive de son propriétaire (ADR 0030 amendé).
    assert created["projects"] == [(101, "org", "42", "Copie", "le brief", "u1", None)]
    assert created["activity"] == [(101, "project.copy", "from #7")]


def test_une_copie_PERSONNELLE_garde_son_org_de_contexte(monkeypatch):
    """ADR 0068 : `op=copy` rendait la copie possédée par l'ORG active, même en
    dupliquant un projet perso — son propre travail se publiait aux collègues sans
    qu'aucun paramètre ne l'ait demandé.

    La copie perso doit néanmoins rester RANGÉE quelque part : `context_org_id` dit où
    elle apparaît, pas qui la voit. Sans lui, elle serait invisible dans l'org où on
    travaille — et on aurait remplacé un excès de partage par une disparition."""
    src = {"project": {"id": 7, "brief_md": "b"}, "docs": [], "links": [], "files": []}
    created = _wire(monkeypatch, src=src)
    PJ.duplicate_project(7, "La mienne", "user", "u1", copied_by="u1", context_org_id=35, lisible=_LIT)
    (_pid, ot, oid, _n, _b, _by, ctx_org) = created["projects"][0]
    assert (ot, oid) == ("user", "u1"), "la copie appartient à la personne"
    assert ctx_org == 35, "et reste rangée dans l'org où elle a été faite"


def test_duplicate_remaps_doc_tree(monkeypatch):
    # Arbre : racine(1) → enfant(2) → petit-enfant(3) + une 2e racine(4).
    docs = [
        {"id": 1, "parent_id": None, "title": "R", "body_md": "r", "kind": "doc"},
        {"id": 2, "parent_id": 1, "title": "C", "body_md": "c", "kind": "note"},
        {"id": 3, "parent_id": 2, "title": "GC", "body_md": "gc", "kind": "doc"},
        {"id": 4, "parent_id": None, "title": "R2", "body_md": "r2", "kind": "doc"},
    ]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": docs, "links": [], "files": []}
    created = _wire(monkeypatch, src=src)
    PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    by_title = {d["title"]: d for d in created["docs"]}
    # Hiérarchie préservée : chaque parent pointe sur le NOUVEL id de son parent.
    assert by_title["R"]["parent_id"] is None
    assert by_title["C"]["parent_id"] == by_title["R"]["new_id"]
    assert by_title["GC"]["parent_id"] == by_title["C"]["new_id"]
    assert by_title["R2"]["parent_id"] is None
    assert by_title["C"]["kind"] == "note"   # kind préservé


def test_duplicate_preserves_links(monkeypatch):
    links = [{"target_type": "connecteur", "target_ref": "fr", "label": "Entreprises",
              "role": "données société", "config": {"identity_id": "acc_1"}}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": []}
    created = _wire(monkeypatch, src=src)
    PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    assert created["links"] == [
        (101, "connecteur", "fr", "Entreprises", "données société", {"identity_id": "acc_1"})]


def test_duplicate_provisions_empty_tableau(monkeypatch):
    # Template de campagne : le vivier est provisionné FRAIS à la copie (§6, mode empty).
    links = [{"target_type": "tableau", "target_ref": "5", "label": "Vivier",
              "role": "leads", "config": {"provision": "empty"}}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": [],
           "datastores": [{"id": 5, "datastore": "vivier",
                           "schema": {"fields": [{"key": "name"}]}}],
           "ns_rows": {5: [{"row_id": "r1", "data": {"name": "A"}}]}}
    created = _wire(monkeypatch, src=src)
    PJ.duplicate_project(7, "Campagne 1", "org", "42", lisible=_LIT)
    # Datastore frais possédé par la copie (org 42), nom dérivé du source.
    assert len(created["provisioned_ns"]) == 1
    new_ns = created["provisioned_ns"][0]
    assert new_ns["owner"] == ("org", "42") and new_ns["name"] == "vivier"
    # Schéma cloné, rows NON copiées (mode empty).
    assert created["schemas_set"] == [(new_ns["id"], {"fields": [{"key": "name"}]})]
    assert created["rows_inserted"] == []
    # Le lien pointe sur le NOUVEAU datastore, pas la source "5" ; config.provision préservé.
    assert created["links"] == [
        (101, "tableau", str(new_ns["id"]), "Vivier", "leads", {"provision": "empty"})]


def test_duplicate_seeds_tableau(monkeypatch):
    # Mode seeded : schéma ET rows d'amorce recopiés dans le datastore frais.
    links = [{"target_type": "tableau", "target_ref": "5", "label": "Réf",
              "role": None, "config": {"provision": "seeded"}}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": [],
           "datastores": [{"id": 5, "datastore": "ref", "schema": {"fields": []}}],
           "ns_rows": {5: [{"row_id": "r1", "data": {"k": 1}},
                           {"row_id": "r2", "data": {"k": 2}}]}}
    created = _wire(monkeypatch, src=src)
    PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    new_ns = created["provisioned_ns"][0]
    assert created["rows_inserted"] == [
        (new_ns["id"], "r1", {"k": 1}), (new_ns["id"], "r2", {"k": 2})]
    assert created["links"][0][2] == str(new_ns["id"])   # target_ref rewrité


def test_duplicate_shared_tableau_stays_pointer(monkeypatch):
    # Défaut (provision absent) MÊME propriétaire : le lien reste un pointeur vers le
    # MÊME datastore (réutilisation intra-org intentionnelle).
    links = [{"target_type": "tableau", "target_ref": "5", "label": "Commun",
              "role": None, "config": {}}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": [],
           "datastores": [{"id": 5, "datastore": "suppression", "schema": None,
                           "owner_type": "org", "owner_id": "42"}]}
    created = _wire(monkeypatch, src=src)
    new_id, warnings = PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    assert created["provisioned_ns"] == []               # rien de provisionné
    assert created["links"] == [(101, "tableau", "5", "Commun", None, None)]
    assert warnings == []


def test_duplicate_reprovisions_cross_owner_tableau(monkeypatch):
    # Fuite inter-org (oto-backend#112) : un lien `shared` vers un datastore d'un AUTRE
    # propriétaire (org 2) copié dans l'org 42 → NE pointe PAS vers la source, il est
    # re-provisionné à vide (schéma cloné, 0 row) + warning.
    links = [{"target_type": "tableau", "target_ref": "5", "label": "Réseau N1",
              "role": "leads", "config": {}}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": [],
           "datastores": [{"id": 5, "datastore": "reseau-n1", "owner_type": "org",
                           "owner_id": "2", "schema": {"fields": [{"key": "urn"}]}}],
           "ns_rows": {5: [{"row_id": "r1", "data": {"urn": "secret"}}]}}
    created = _wire(monkeypatch, src=src)
    new_id, warnings = PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    # Un datastore frais possédé par l'org 42, schéma cloné, AUCUNE row de la source.
    assert len(created["provisioned_ns"]) == 1
    new_ns = created["provisioned_ns"][0]
    assert new_ns["owner"] == ("org", "42")
    assert created["schemas_set"] == [(new_ns["id"], {"fields": [{"key": "urn"}]})]
    assert created["rows_inserted"] == []                # zéro donnée de l'org source
    # Le lien pointe sur le NOUVEAU datastore, jamais "5" (celui de l'org 2).
    assert created["links"] == [(101, "tableau", str(new_ns["id"]), "Réseau N1", "leads", None)]
    assert len(warnings) == 1 and "autre org" in warnings[0]


def test_duplicate_skips_dead_tableau_link(monkeypatch):
    # Lien mort dans la source (datastore disparu) : NON répliqué (pas de dead_link hérité)
    # + warning — oto-backend#112.
    links = [{"target_type": "tableau", "target_ref": "5", "label": "Fantôme",
              "role": None, "config": {}}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": [],
           "datastores": []}                              # ns 5 n'existe plus
    created = _wire(monkeypatch, src=src)
    new_id, warnings = PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    assert created["links"] == []                         # lien mort non copié
    assert created["provisioned_ns"] == []
    assert len(warnings) == 1 and "ne résout plus" in warnings[0]


def test_apply_tableau_names_resolves_by_id():
    # Adressage par rôle (ADR 0032 §6) : un lien tableau porte le NOM de son datastore.
    links = [
        {"target_type": "tableau", "target_ref": "6"},        # résolu
        {"target_type": "tableau", "target_ref": "nope"},     # ref non numérique → ignoré
        {"target_type": "tableau", "target_ref": "99"},       # datastore disparu → pas de clé
        {"target_type": "connecteur", "target_ref": "6"},     # pas un tableau → ignoré
    ]
    PJ._apply_tableau_names(links, {6: "vivier-6"})
    assert links[0]["datastore"] == "vivier-6"
    assert "datastore" not in links[1]
    assert "datastore" not in links[2]
    assert "datastore" not in links[3]


def test_apply_procedure_titles_resolves_by_id():
    # Un lien procédure sans label doit rester lisible : `title` résolu depuis l'id
    # stable du guide (ADR 0032 « stop using slug »).
    links = [
        {"target_type": "procedure", "target_ref": "25"},       # résolu
        {"target_type": "procedure", "target_ref": "recette"},  # slug legacy → ignoré
        {"target_type": "procedure", "target_ref": "99"},       # guide disparu → pas de clé
        {"target_type": "tableau", "target_ref": "25"},         # pas une procédure → ignoré
    ]
    PJ._apply_procedure_titles(links, {25: "Recette unitaire"})
    assert links[0]["title"] == "Recette unitaire"
    assert "title" not in links[1]
    assert "title" not in links[2]
    assert "title" not in links[3]


def test_duplicate_copies_files_via_s3(monkeypatch):
    files = [{"id": 9, "s3_key": "project-files/7/abc/doc.pdf", "filename": "doc.pdf",
              "mime": "application/pdf", "size_bytes": 123, "title": "Doc", "description": "d",
              "public": True, "public_url": "https://x"}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": [], "files": files}
    created = _wire(monkeypatch, src=src)
    PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    assert len(created["files"]) == 1
    pid, key, fn, kw = created["files"][0]
    assert pid == 101 and fn == "doc.pdf"
    assert key == "project-files/101/copied/doc.pdf"   # nouvelle clé S3
    # public ne se propage pas : add_project_file n'accepte pas `public` → la copie repart privée.
    assert "public" not in kw


def test_duplicate_ne_recopie_pas_un_gros_fichier(monkeypatch):
    """Un gros fichier (`large_uploads`, `expires_at` renseigné) ne vit que par le droit
    et sous le plafond de son org, jugés au dépôt : la copie d'un projet ne le recopie
    pas (sinon elle les contournerait), et un avertissement le dit."""
    from datetime import datetime, timedelta, timezone
    files = [{"id": 9, "s3_key": "project-files/7/abc/doc.pdf", "filename": "doc.pdf",
              "mime": "application/pdf", "size_bytes": 123, "title": "Doc",
              "description": None, "expires_at": None},
             {"id": 10, "s3_key": "project-files/7/def/film.mp4", "filename": "film.mp4",
              "mime": "video/mp4", "size_bytes": 9 * 2**30, "title": None,
              "description": None,
              "expires_at": datetime.now(timezone.utc) + timedelta(days=3)}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": [], "files": files}
    created = _wire(monkeypatch, src=src)
    _pid, warnings = PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    assert [f[2] for f in created["files"]] == ["doc.pdf"]
    assert "expires_at" not in created["files"][0][3]
    assert any("film.mp4" in w and "non copié" in w for w in warnings)


# ── Procédures : copiées dans l'org cible quand la source appartient à une autre org ──
def _wire_procedures(monkeypatch, *, instr):
    """Câble org_store pour les liens `procedure` : lookup + copie cross-org."""
    copied = {"copies": []}

    def _copy(iid, owner_type, owner_id, set_by=None):
        copied["copies"].append((iid, int(owner_id), set_by))
        return {"id": 900 + iid, "slug": "proc-copy", "owner_type": owner_type,
                "owner_id": str(owner_id), "org_id": int(owner_id)}
    monkeypatch.setattr(OS, "get_instruction_by_id", lambda iid: instr.get(iid))
    monkeypatch.setattr(OS, "copy_instruction_to_owner", _copy)
    return copied


def test_duplicate_copies_procedure_from_other_org(monkeypatch):
    # La procédure #11 appartient à l'org source (77) ; la copie va dans l'org 42 →
    # la procédure est COPIÉE dans 42 et le lien repointe sur la copie.
    links = [{"target_type": "procedure", "target_ref": "11", "label": "Enrichir",
              "role": "étapes", "config": None, "slot": None}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": []}
    created = _wire(monkeypatch, src=src)
    proc = _wire_procedures(monkeypatch, instr={11: {"id": 11, "org_id": 77, "owner_type": "org",
                                                     "owner_id": "77", "title": "Enrichir"}})
    PJ.duplicate_project(7, "Copie", "org", "42", copied_by="u1", lisible=_LIT)
    assert proc["copies"] == [(11, 42, "u1")]                 # copiée dans l'org cible
    assert created["links"] == [(101, "procedure", "911", "Enrichir", "étapes", None)]


def test_duplicate_keeps_procedure_pointer_same_org(monkeypatch):
    # Copie DANS la même org (42) : la procédure #11 y appartient déjà → on garde le
    # pointeur (savoir partagé de l'org), pas de copie.
    links = [{"target_type": "procedure", "target_ref": "11", "label": "Enrichir",
              "role": None, "config": None, "slot": None}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": []}
    created = _wire(monkeypatch, src=src)
    proc = _wire_procedures(monkeypatch, instr={11: {"id": 11, "org_id": 42, "owner_type": "org",
                                                     "owner_id": "42", "title": "Enrichir"}})
    PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    assert proc["copies"] == []                               # aucune copie
    assert created["links"] == [(101, "procedure", "11", "Enrichir", None, None)]


def test_duplicate_copies_a_team_procedure_of_the_same_org(monkeypatch):
    """Une procédure d'ÉQUIPE de l'org cible n'appartient PAS à l'org : elle se copie.

    Le test qui manquait (#681). La comparaison portait sur `org_id`, l'org PARENTE —
    identique pour l'org 42 et pour une équipe de 42 — donc ce lien était « déjà chez
    la cible » et le projet copié pointait une procédure que son propriétaire ne
    possède pas. Rien ne le signalait : ni erreur, ni warning."""
    links = [{"target_type": "procedure", "target_ref": "11", "label": "Enrichir",
              "role": None, "config": None, "slot": None}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": []}
    created = _wire(monkeypatch, src=src)
    proc = _wire_procedures(monkeypatch, instr={11: {"id": 11, "org_id": 42, "owner_type": "group",
                                                     "owner_id": "9", "title": "Enrichir"}})
    PJ.duplicate_project(7, "Copie", "org", "42", copied_by="u1", lisible=_LIT)
    assert proc["copies"] == [(11, 42, "u1")]
    assert created["links"] == [(101, "procedure", "911", "Enrichir", None, None)]


def test_duplicate_skips_dead_procedure(monkeypatch):
    # Procédure introuvable (supprimée) : lien ignoré (pas de dead_link répliqué) + warning.
    links = [{"target_type": "procedure", "target_ref": "11", "label": "Fantôme",
              "role": None, "config": None, "slot": None}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": []}
    created = _wire(monkeypatch, src=src)
    _wire_procedures(monkeypatch, instr={})                   # #11 absente
    _new, warnings = PJ.duplicate_project(7, "Copie", "org", "42", lisible=_LIT)
    assert created["links"] == []
    assert any("Fantôme" in w for w in warnings)


def test_duplicate_skips_a_seeded_tableau_the_copier_cannot_read(monkeypatch):
    """F-063 : lire le projet n'est pas lire son tableau. Le lien `seeded` est écarté
    (ni lignes, ni schéma recopiés), la copie aboutit et le dit."""
    links = [{"target_type": "tableau", "target_ref": "5", "label": "Vivier",
              "role": None, "config": {"provision": "seeded"}}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": [],
           "datastores": [{"id": 5, "datastore": "vivier", "schema": {"fields": []}}],
           "ns_rows": {5: [{"row_id": "r1", "data": {"name": "A"}}]}}
    created = _wire(monkeypatch, src=src)
    lus = []
    _new, warnings = PJ.duplicate_project(
        7, "Copie", "org", "42", copied_by="u1",
        lisible=lambda t, rid: lus.append((t, rid)) or False)
    assert lus == [("datastore_namespace", "5")]
    assert created["links"] == [] and created["provisioned_ns"] == []
    assert created["rows_inserted"] == [] and created["schemas_set"] == []
    assert warnings == ["tableau « Vivier » : lien ignoré (source illisible pour toi)."]


def test_duplicate_skips_a_procedure_the_copier_cannot_read(monkeypatch):
    links = [{"target_type": "procedure", "target_ref": "11", "label": "Enrichir",
              "role": None, "config": None, "slot": None}]
    src = {"project": {"id": 7, "brief_md": ""}, "docs": [], "links": links, "files": []}
    created = _wire(monkeypatch, src=src)
    proc = _wire_procedures(monkeypatch, instr={11: {"id": 11, "org_id": 77, "owner_type": "org",
                                                     "owner_id": "77", "title": "Enrichir"}})
    _new, warnings = PJ.duplicate_project(7, "Copie", "org", "42", copied_by="u1",
                                          lisible=lambda t, rid: t != "doctrine")
    assert proc["copies"] == [] and created["links"] == []
    assert warnings == ["procédure « Enrichir » : lien ignoré (source illisible pour toi)."]
