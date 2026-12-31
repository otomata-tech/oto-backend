"""Le banc du jeton qui ne fait que lire une org : une org inventée, ses voisins, et les
routes que le processus sert vraiment, authentification et journal compris.

`semer()` crée l'org lue (A) et une autre org du même administrateur (B). Trois mots
témoins marquent ce qu'aucune réponse ne doit contenir : ce qui appartient à une personne
(`PERSO`), ce qui appartient à B (`AILLEURS`), ce qui ouvre un accès (`OUVRE`).
"""
from __future__ import annotations

import base64
import types
import uuid

import pytest
from psycopg.types.json import Json
from starlette.applications import Starlette
from starlette.testclient import TestClient

from oto_mcp import db, group_store, org_store, server
from oto_mcp.api.routes import RestCallLogger, ViewAsMiddleware
from oto_mcp.auth import lecture_d_org
from oto_mcp.db import apps, functions, nodes, recipes, runner_fleets
from oto_mcp.org_store import instructions

ADMIN, MEMBRE, COLLEGUE, DEHORS = ("u-lit-admin", "u-lit-membre", "u-lit-collegue",
                                   "u-lit-dehors")
PERSO, AILLEURS, OUVRE = "temoinperso", "temoinailleurs", "temoinouvre"
DOMAINE = "@courriel.test"
TABLEAU_DE_BORD = "spa-tableau-de-bord"
ANNUAIRE = "https://auth.exemple.test"

A_NOUS = "chez nous"


class Session:
    """Un JWT vérifié : le bearer du banc est `session~<sub>~<application>`."""
    async def verify_token(self, token):
        genre, _, reste = token.partition("~")
        if genre != "session":
            return None
        sub, _, client = reste.partition("~")
        return types.SimpleNamespace(claims={
            "sub": sub, "iss": f"{ANNUAIRE}/oidc", "client_id": client or TABLEAU_DE_BORD})


def poser_l_environnement(monkeypatch) -> None:
    for cle, valeur in {
            "OTO_MCP_MASTER_KEY": base64.b64encode(b"b" * 32).decode(),
            "LOGTO_ENDPOINT": ANNUAIRE, "OTO_APP_URL": "https://tableau.exemple.test",
            "OTO_DASHBOARD_CLIENT_IDS": TABLEAU_DE_BORD,
            "OTO_MCP_S3_ENDPOINT": "https://stockage.exemple.test",
            "OTO_MCP_S3_ACCESS_KEY": "banc", "OTO_MCP_S3_SECRET_KEY": "banc",
            "OTO_MCP_S3_BUCKET": "banc",
            "OTO_MCP_S3_PUBLIC_BASE_URL": f"https://{OUVRE}.exemple.test"}.items():
        monkeypatch.setenv(cle, valeur)


def client() -> TestClient:
    """Le montage du serveur : les routes de `server.routes_rest`, sous les deux
    middlewares qui les entourent."""
    session = Session()
    return TestClient(RestCallLogger(ViewAsMiddleware(
        Starlette(routes=server.routes_rest(session)), session)))


def jeton(m, sub: str = ADMIN, org: int | None = None, **k) -> str:
    """Le jeton tel que la création l'écrit, sans en repasser les refus."""
    org = org or m.a
    return db.create_api_token(sub, label="transfert", scopes={"orgs": {str(org): "read"}},
                               verrou_org=True, verrou_org_id=org, **({"ttl_days": 1} | k))


def appeler(c: TestClient, bearer: str, verbe: str, chemin: str, *, org=None,
            corps=None, **entetes):
    poses = {"authorization": f"Bearer {bearer}"}
    if org is not None:
        poses["x-oto-org"] = str(org)
    extra = {} if corps is None else {"json": corps}
    return c.request(verbe, chemin, headers=poses | entetes, **extra)


def requetes(m) -> list[tuple[tuple[str, str], str, dict | None]]:
    """Au moins un appel par lecture admise, sur ce que l'org et ses équipes possèdent :
    `(route, chemin, corps)`."""
    p, d, t, f = m.projet, m.page, m.tableau, m.fichier
    r = "/api/resources"
    vus = [
        ("GET", "/api/orgs/{id}", f"/api/orgs/{m.a}", None),
        ("GET", "/api/orgs/{id}/groups", f"/api/orgs/{m.a}/groups", None),
        ("GET", "/api/orgs/{id}/transfer-scope", f"/api/orgs/{m.a}/transfer-scope", None),
        ("POST", "/api/me/projects", "/api/me/projects", {"op": "list"}),
        ("POST", "/api/me/projects", "/api/me/projects",
         {"op": "list", "include": ["links", "audit"], "fields": ["*"]}),
        ("POST", "/api/me/projects", "/api/me/projects", {"op": "list", "archived": True}),
        *[("POST", "/api/me/projects", "/api/me/projects", {"op": "get", "project_id": i})
          for i in (p, m.projet_equipe, m.projet_archive)],
        ("POST", "/api/me/projects", "/api/me/projects",
         {"op": "get", "project_id": p, "audit": "full"}),
        ("GET", "/api/me/projects/{project_id:int}/files", f"/api/me/projects/{p}/files", None),
        ("GET", "/api/me/projects/{project_id:int}/files/{file_id:int}",
         f"/api/me/projects/{p}/files/{f}", None),
        ("POST", "/api/me/docs", "/api/me/docs", {"op": "list", "project_id": p}),
        ("POST", "/api/me/docs", "/api/me/docs", {"op": "get", "doc_id": d}),
        ("GET", "/api/datastores", "/api/datastores", None),
        ("GET", "/api/datastores/{datastore}", f"/api/datastores/{t}", None),
        ("GET", "/api/datastores/{datastore}/schema", f"/api/datastores/{t}/schema", None),
        ("GET", "/api/datastores/{datastore}/rows", f"/api/datastores/{t}/rows?limit=50", None),
        ("GET", "/api/datastores/{datastore}/rows",
         f"/api/datastores/{m.tableau_equipe}/rows?limit=50", None),
        ("GET", "/api/me/instructions", "/api/me/instructions?scope=org", None),
        ("GET", "/api/me/instructions/{slug}", "/api/me/instructions/relance?scope=org", None),
        ("GET", "/api/me/instructions/{slug}/versions",
         "/api/me/instructions/relance/versions", None),
        ("GET", "/api/me/guides", "/api/me/guides", None),
        ("GET", "/api/me/guides/{scope}/{slug}", "/api/me/guides/org/readme", None),
        ("GET", "/api/me/guides/{guide_id}", f"/api/me/guides/{m.procedure}", None),
        ("GET", "/api/orgs/{id}/guides/{scope}/{slug}", f"/api/orgs/{m.a}/guides/org/readme",
         None),
        ("GET", "/api/groups/{id}/instructions", f"/api/groups/{m.equipe}/instructions", None),
        ("GET", "/api/groups/{id}/instructions/{slug}",
         f"/api/groups/{m.equipe}/instructions/equipe", None),
        ("GET", "/api/groups/{id}/instructions/{slug}/versions",
         f"/api/groups/{m.equipe}/instructions/equipe/versions", None),
        ("POST", "/api/me/runner/triggers", "/api/me/runner/triggers", {"op": "list"}),
        ("POST", "/api/me/runner/fleets", "/api/me/runner/fleets", {"op": "list"}),
        ("GET", "/api/orgs/{id}/scheduled-emails", f"/api/orgs/{m.a}/scheduled-emails", None),
        ("GET", "/api/orgs/{id}/usage/tools", f"/api/orgs/{m.a}/usage/tools", None),
        ("POST", "/api/me/recipes", "/api/me/recipes", {"op": "list", "scope": "org"}),
        ("POST", "/api/me/functions", "/api/me/functions", {"op": "list", "scope": "org"}),
        ("POST", "/api/me/apps", "/api/me/apps", {"op": "list"}),
        ("POST", r, r, {"op": "list", "resource_type": "doc"}),
        *[("POST", r, r, {"op": "get", "resource_type": g, "resource_id": str(i)})
          for g, i in (("project", p), ("datastore_namespace", t), ("procedure", m.procedure),
                       ("doc", d), ("app", m.app))],
        ("GET", "/api/me/docs/{doc_id}/comments", f"/api/me/docs/{d}/comments", None),
        ("GET", "/api/me/processes/{guide_id}/comments",
         f"/api/me/processes/{m.procedure}/comments", None),
        ("GET", "/api/datastores/{datastore}/comments/counts",
         f"/api/datastores/{t}/comments/counts?row_ids={m.ligne}", None),
        ("GET", "/api/datastores/{datastore}/rows/{row_id}/comments",
         f"/api/datastores/{t}/rows/{m.ligne}/comments", None),
    ]
    assert {(v, g) for v, g, *_ in vus} == set(lecture_d_org.LECTURES)
    return [((v, g), chemin, corps) for v, g, chemin, corps in vus]


def _sql(requete: str, *args):
    with db._connect() as conn:
        lu = conn.execute(requete, args)
        return lu.fetchone() if lu.description else None


def _lot(qui: str, id_: str, org: int, auteur: str, mot: str) -> types.SimpleNamespace:
    """Un projet, sa page, son fichier, un tableau et sa ligne, au même propriétaire."""
    p = int(db.create_project(qui, id_, f"Projet {mot}", brief_md=f"Brief {mot}",
                              created_by=auteur, context_org_id=org))
    page = int(db.create_doc(p, f"Page {mot}", body_md=f"Corps {mot}", created_by=auteur))
    fichier = db.add_project_file(p, f"prive/{mot}.pdf", f"{mot}.pdf",
                                  mime="application/pdf", size_bytes=3,
                                  created_by=auteur)["id"]
    t = int(db.create_datastore(qui, id_, f"tableau-{mot.replace(' ', '-')}",
                                context_org_id=org))
    ligne = uuid.uuid4().hex
    _sql("INSERT INTO datastore_rows (ns_id, row_id, data) VALUES (%s, %s, %s)",
         t, ligne, Json({"nom": f"Ligne {mot}"}))
    _sql("INSERT INTO datastore_row_comments (ns_id, row_id, auteur_sub, body) "
         "VALUES (%s, %s, %s, %s)", t, ligne, auteur, f"Note {mot}")
    _sql("INSERT INTO doc_comments (doc_id, auteur_sub, body) VALUES (%s, %s, %s)",
         page, auteur, f"Avis {mot}")
    app = apps.create((qui, id_), org, title=f"App {mot}", manifest={}, html="<p></p>", thumbnail=None,
                      by=auteur)["id"]
    return types.SimpleNamespace(projet=p, page=page, fichier=fichier, tableau=t,
                                 ligne=ligne, app=app)


def _procedure(qui: str, id_, slug: str, mot: str) -> int:
    instructions.set_instruction(qui, id_, slug, f"Corps {mot}", title=f"Procédure {mot}",
                                 set_by=ADMIN)
    instructions.set_instruction(qui, id_, slug, f"Corps {mot} bis", set_by=ADMIN)
    i = _sql("SELECT id FROM org_instructions WHERE owner_type = %s AND owner_id = %s "
             "AND slug = %s", qui, str(id_), slug)["id"]
    _sql("INSERT INTO procedure_comments (instruction_id, version, auteur_sub, body) "
         "VALUES (%s, 1, %s, %s)", i, ADMIN, f"Avis {mot}")
    return i


def semer() -> types.SimpleNamespace:
    for sub in (ADMIN, MEMBRE, COLLEGUE, DEHORS):
        # Un compte sans nom : son adresse ne doit pas en tenir lieu.
        db.upsert_user(sub, email=f"{sub}{DOMAINE}", name=None if sub == ADMIN else sub)
    a = org_store.create_org("Org lue", created_by=ADMIN)
    b = org_store.create_org(f"Org {AILLEURS}", created_by=ADMIN)
    for org, membres in ((a, (MEMBRE, COLLEGUE)), (b, (DEHORS,))):
        org_store.add_org_member(org, ADMIN, "org_admin")
        for sub in membres:
            org_store.add_org_member(org, sub, "org_member")
    org_store.set_active_org(ADMIN, a)
    equipe = group_store.create_group(a, "Équipe", created_by=MEMBRE)
    group_store.add_group_member(equipe, MEMBRE, "group_admin")
    equipe_b = group_store.create_group(b, f"Équipe {AILLEURS}", created_by=ADMIN)

    nous = _lot("org", str(a), a, ADMIN, A_NOUS)
    eux = _lot("group", str(equipe), a, MEMBRE, "equipe")
    perso = _lot("user", ADMIN, a, ADMIN, PERSO)
    perso_membre = _lot("user", MEMBRE, a, MEMBRE, f"{PERSO} membre")
    ailleurs = _lot("org", str(b), b, ADMIN, AILLEURS)
    ailleurs_equipe = _lot("group", str(equipe_b), b, ADMIN, f"{AILLEURS} equipe")
    archive = int(db.create_project("org", str(a), "Projet archivé", created_by=ADMIN,
                                    context_org_id=a))
    _sql("UPDATE projects SET archived_at = now() WHERE id = %s", archive)

    procedure = _procedure("org", a, "relance", A_NOUS)
    procedure_equipe = _procedure("group", equipe, "equipe", "equipe")
    procedure_perso = _procedure("user", ADMIN, "perso", PERSO)
    procedure_ailleurs = _procedure("org", b, "ailleurs", AILLEURS)
    db.set_guide_db("org", str(a), "readme", "Règles de l'org")
    db.set_guide_db("org", str(b), "readme", f"Règles {AILLEURS}")

    # Ce qui ouvre un accès par son adresse seule.
    db.set_project_mcp_publication(nous.projet, slug=f"{OUVRE}-annuaire", access="anonymous",
                                   tools=["fr_search"], expose_docs=True)
    db.set_project_mcp_publication(eux.projet, slug=f"{OUVRE}-secret", access="secret",
                                   tools=["fr_search"])
    db.set_doc_public(nous.page, True)
    db.set_project_file_public(nous.fichier, True, f"https://{OUVRE}.exemple.test/f.pdf")
    outils = dict(tz="Europe/Paris", tools=[], recipe=None)
    agent = db.create_trigger(a, ADMIN, procedure="relance", kind="webhook",
                              label="Agent partagé", **outils)["id"]
    db.poser_adresse_de_hook(agent, a, f"{OUVRE}-hook")
    db.grant_resource("runner_trigger", str(agent), "org", str(a), role="viewer",
                      granted_by=ADMIN)
    for sub in (ADMIN, MEMBRE):
        db.create_trigger(a, sub, procedure="relance", cron="0 8 * * *",
                          label=f"Agent {PERSO}", **outils)
    runner_fleets.create_fleet(a, ADMIN, label="Campagne", procedure="relance", tools=[])
    from datetime import datetime, timedelta, timezone
    db.enqueue_scheduled_email(
        org_id=a, created_by=ADMIN, to_email=f"client{DOMAINE}", subject="Sujet",
        body_html="Corps", from_email=f"nous{DOMAINE}", from_name="Nous", reply_to=None,
        transport="smtp", scheduled_at=datetime.now(timezone.utc) + timedelta(days=2))
    recipes.create_recipe(owner_type="org", owner_id=str(a), slug="recette", title="Recette",
                          description="", created_by=ADMIN, body={"steps": []}, note=None)
    functions.create_function(owner_type="org", owner_id=str(a), slug="fonction",
                              title="Fonction", description="", created_by=ADMIN,
                              sources={"main.py": "x = 1"}, entrypoint="main.py",
                              requirements=[], note=None)

    # Partages : avec une personne de l'org et une qui n'en est pas ; et un tableau de B
    # reçu par A, lié à son projet.
    for sub in (COLLEGUE, DEHORS):
        db.grant_resource("project", str(nous.projet), "user", sub, role="viewer",
                          granted_by=ADMIN)
    for genre, i in (("project", ailleurs.projet), ("datastore_namespace", ailleurs.tableau)):
        db.grant_resource(genre, str(i), "org", str(a), role="viewer", granted_by=ADMIN)
    db.grant_resource("project", str(perso_membre.projet), "user", ADMIN, role="editor",
                      granted_by=MEMBRE)
    for t in (nous.tableau, ailleurs.tableau):
        db.add_project_link(nous.projet, "tableau", str(t),
                            label=AILLEURS if t == ailleurs.tableau else "Suivi")
    db.add_project_link(nous.projet, "procedure", str(procedure))

    nodes.create_page(owner_type="org", owner_id=str(a), title="Nœud natif")
    for genre, entite in (("org", str(a)), ("group", str(equipe)), ("member", f"{a}:{MEMBRE}"),
                          ("org", str(b))):
        _sql("INSERT INTO connector_credentials (entity_type, entity_id, connector, account, "
             "secret_enc) VALUES (%s, %s, 'hunter', %s, %s)", genre, entite,
             f"compte{DOMAINE}", "chiffré")
    return types.SimpleNamespace(
        a=a, b=b, equipe=equipe, equipe_b=equipe_b, projet=nous.projet, page=nous.page,
        fichier=nous.fichier, tableau=nous.tableau, ligne=nous.ligne, app=nous.app,
        projet_equipe=eux.projet, tableau_equipe=eux.tableau, projet_archive=archive,
        procedure=procedure, procedure_equipe=procedure_equipe, agent=agent,
        perso=perso, perso_membre=perso_membre, ailleurs=ailleurs,
        ailleurs_equipe=ailleurs_equipe,
        procedure_perso=procedure_perso, procedure_ailleurs=procedure_ailleurs)


@pytest.fixture(scope="module")
def monde(live):
    """L'org semée, sous l'environnement du banc, pour tout le module."""
    with pytest.MonkeyPatch.context() as mp:
        poser_l_environnement(mp)
        yield semer()


@pytest.fixture(scope="module")
def http(monde):
    with client() as c:
        yield c
