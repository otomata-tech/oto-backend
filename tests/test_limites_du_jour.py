"""Les limites de dépense du jour (`docs/limites-de-depense.md`) : le cœur APPLIQUE la liste
de blocages que pousse le commerce, il ne compte rien.

1. la liste en mémoire (`access/limite_du_jour`) : qui est bloqué, jusqu'à quand ;
   illisible, la dernière liste lue reste servie, et un processus qui ne l'a JAMAIS lue
   refuse les appels payants jusqu'à sa première lecture ;
2. la face de service (`service.org.spend_blocks.*`) : ce qu'elle refuse à la saisie ;
3. les trois portes — l'outil (le résolveur), le tour d'un agent hébergé (à la réservation
   du travail et à chaque tour), le tour de l'agent intégré ;
4. sur une vraie base : la liste se remplace d'un bloc, et la personne d'un appel remonte
   au commerce (mouvements de crédits, relevé de service) — jamais à la lentille membre.
"""
from __future__ import annotations

import pathlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from oto_mcp import db
from oto_mcp.access import limite_du_jour
from oto_mcp.capabilities import registry
from oto_mcp.capabilities import service_credits
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.db import spend_blocks
from oto_mcp.mcp_errors import McpError
from mcp.types import INVALID_PARAMS, ErrorData

MAINTENANT = datetime.now(timezone.utc)
DEMAIN = (MAINTENANT + timedelta(days=1)).replace(hour=0, minute=0, second=0,
                                                 microsecond=0)


def _bloc(org_id, sub="", scope="org", group_id=None, until=DEMAIN, cause="daily_limit"):
    return {"org_id": org_id, "sub": sub, "scope": scope, "group_id": group_id,
            "until": until, "cause": cause}


@pytest.fixture
def liste(monkeypatch):
    """La liste que rendrait la base ; `etat["panne"]` la rend illisible."""
    etat = {"blocs": [], "panne": None, "lectures": 0}

    def actifs():
        etat["lectures"] += 1
        if etat["panne"]:
            raise etat["panne"]
        return list(etat["blocs"])
    monkeypatch.setattr(spend_blocks, "actifs", actifs)
    monkeypatch.setattr(limite_du_jour, "_cache",
                        {"par_org": {}, "lu_a": None, "lue": False, "alerte_a": None})
    return etat


# ── 1. la liste en mémoire ───────────────────────────────────────────────────

def test_une_personne_bloquee_l_est_dans_son_org_seulement(liste):
    liste["blocs"] = [_bloc(7, "u-1", "member")]
    assert limite_du_jour.blocage("u-1", 7)["scope"] == "member"
    assert limite_du_jour.blocage("u-2", 7) is None, "un collègue n'est pas bloqué"
    assert limite_du_jour.blocage("u-1", 8) is None, "ses autres orgs restent ouvertes"
    assert limite_du_jour.blocage("u-1", None) is None


def test_un_blocage_d_org_touche_chaque_membre(liste):
    liste["blocs"] = [_bloc(7)]
    for sub in ("u-1", "u-2", None):
        assert limite_du_jour.blocage(sub, 7)["scope"] == "org"


def test_le_blocage_de_la_personne_passe_avant_celui_de_l_org(liste):
    liste["blocs"] = [_bloc(7), _bloc(7, "u-1", "group", group_id=3)]
    assert limite_du_jour.blocage("u-1", 7)["scope"] == "group"
    assert limite_du_jour.blocage("u-2", 7)["scope"] == "org"


def test_un_blocage_fini_ne_bloque_plus_meme_garde_en_memoire(liste):
    """La journée finie se rouvre seule, sans attendre que le commerce retire la ligne."""
    liste["blocs"] = [_bloc(7, "u-1", "member", until=MAINTENANT - timedelta(seconds=1))]
    assert limite_du_jour.blocage("u-1", 7) is None


def test_la_liste_est_lue_une_fois_par_fenetre(liste):
    liste["blocs"] = [_bloc(7)]
    for _ in range(5):
        limite_du_jour.blocage("u-1", 7)
    assert liste["lectures"] == 1
    limite_du_jour.invalider()
    limite_du_jour.blocage("u-1", 7)
    assert liste["lectures"] == 2


def test_une_liste_jamais_lue_refuse_les_appels_payants_jusqu_a_sa_lecture(liste):
    """Décision du 02/12/2026 : un processus qui n'a JAMAIS lu la liste ne sait pas qui est
    bloqué — il refuse les appels payants d'un refus à lui, à réessayer, distinct de celui
    d'un blocage. La première lecture réussie le lève (la liste vide : tout passe)."""
    liste["panne"] = RuntimeError("base injoignable")
    b = limite_du_jour.blocage("u-1", 7)
    assert b["cause"] == limite_du_jour.LISTE_INCONNUE
    assert (limite_du_jour.code(b), limite_du_jour.statut(b)) == (
        "spend_blocks_unavailable", 503)
    with pytest.raises(McpError) as e:
        limite_du_jour.exiger("u-1", 7)
    assert e.value.error.data == {"code": "spend_blocks_unavailable", "retryable": True}
    assert "Retry" in e.value.error.message
    assert limite_du_jour.blocage("u-1", None) is None, "sans org, aucun blocage possible"
    # La lecture se retente toutes les `RETRY_S` secondes : la panne levée, la liste lue
    # lève le refus.
    liste["panne"] = None
    limite_du_jour.invalider()
    assert limite_du_jour.blocage("u-1", 7) is None
    limite_du_jour.exiger("u-1", 7)
    assert limite_du_jour._cache["lue"] is True


def test_une_liste_jamais_lue_ne_fait_rien_planter(liste):
    """Le refus est un refus nommé, jamais une exception de la base : le démarrage et la
    porte n'en dépendent pas (la liste se lit au premier appel payant, pas avant)."""
    liste["panne"] = OSError("connexion refusée")
    assert liste["lectures"] == 0, "rien n'est lu avant le premier appel"
    for _ in range(3):
        assert limite_du_jour.blocage("u-1", 7)["cause"] == limite_du_jour.LISTE_INCONNUE
    assert liste["lectures"] == 1, "relue au plus toutes les `RETRY_S` secondes"


def test_une_relecture_illisible_garde_la_derniere_liste(liste):
    """Une fois la liste lue, une lecture qui échoue garde la dernière connue : la
    personne bloquée l'est encore, son collègue passe — pas de refus « liste inconnue »."""
    liste["blocs"] = [_bloc(7, "u-1", "member")]
    assert limite_du_jour.blocage("u-1", 7) is not None
    limite_du_jour.invalider()
    liste["panne"] = RuntimeError("base injoignable")
    assert limite_du_jour.blocage("u-1", 7)["cause"] == "daily_limit"
    assert limite_du_jour.blocage("u-2", 7) is None


def test_le_refus_d_outil_est_nomme_et_dit_quand_ca_reprend(liste):
    liste["blocs"] = [_bloc(7, "u-1", "member")]
    with pytest.raises(McpError) as e:
        limite_du_jour.exiger("u-1", 7)
    data = e.value.error.data
    assert data["code"] == "daily_spend_limit" and data["scope"] == "member"
    assert data["retryable"] is False
    assert datetime.fromisoformat(data["until"]) == DEMAIN
    assert "personal daily credit limit" in e.value.error.message
    assert "still work" in e.value.error.message, "ses propres clés restent servies"
    limite_du_jour.exiger("u-2", 7)  # le contrefactuel : un collègue passe
    assert data["cause"] == "daily_limit"


def test_le_refus_pour_credits_epuises_dit_sa_cause(liste):
    """Un blocage poussé pour crédits épuisés ne parle pas d'une limite posée par un
    admin : code, statut et message à lui."""
    liste["blocs"] = [_bloc(7, cause="credits_exhausted")]
    with pytest.raises(McpError) as e:
        limite_du_jour.exiger("u-1", 7)
    data, msg = e.value.error.data, e.value.error.message
    assert (data["code"], data["cause"], data["scope"]) == (
        "spend_credits_exhausted", "credits_exhausted", "org")
    assert "credits are used up" in msg and "admin of your organization" not in msg
    assert "daily credit limit" not in msg
    assert "still work" in msg, "ses propres clés restent servies"
    b = limite_du_jour.blocage("u-1", 7)
    assert (limite_du_jour.code(b), limite_du_jour.statut(b)) == (
        "spend_credits_exhausted", 402)


def test_chaque_cause_a_son_refus():
    from oto_mcp.db import spend_blocks as sb
    assert set(limite_du_jour.REFUS) == set(sb.CAUSES) | {limite_du_jour.LISTE_INCONNUE}
    assert limite_du_jour.LISTE_INCONNUE not in sb.CAUSES, "jamais une cause posée"
    assert limite_du_jour.REFUS[sb.LIMITE_DU_JOUR] == ("daily_spend_limit", 429)
    assert limite_du_jour.REFUS[sb.CREDITS_EPUISES] == ("spend_credits_exhausted", 402)
    assert limite_du_jour.REFUS[limite_du_jour.LISTE_INCONNUE] == (
        "spend_blocks_unavailable", 503)


def test_aucun_code_du_blocage_n_a_deja_un_autre_sens():
    """`credits_exhausted` est le refus d'un connecteur décrit dont le compte chez le
    FOURNISSEUR est à sec : un client qui branche sur `data.code` doit distinguer ce
    refus-là du blocage que pose l'exploitant. Aucun code du blocage n'est un code que
    rend un connecteur décrit."""
    from oto.connectors import descriptions

    def codes(x):
        if isinstance(x, dict):
            yield from ([x["code"]] if isinstance(x.get("code"), str) else [])
            for v in x.values():
                yield from codes(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                yield from codes(v)
    decrits = {c for nom in descriptions.NAMES for c in codes(descriptions.load(nom))}
    assert "credits_exhausted" in decrits, "la garde ne lit plus les refus décrits"
    assert not decrits & {c for c, _ in limite_du_jour.REFUS.values()}


def test_les_causes_sont_les_memes_partout():
    """Les valeurs de la cause vivent à trois endroits qui doivent dire la même chose : la
    base (CHECK), l'entrée de la face de service (Literal), le module (`CAUSES`)."""
    import re
    import typing
    from oto_mcp.db import spend_blocks as sb
    from oto_mcp.db.schema import credits as schema_credits
    check = re.search(r"cause IN \(([^)]*)\)", schema_credits.CAUSE_DES_BLOCAGES).group(1)
    assert tuple(v.strip().strip("'") for v in check.split(",")) == sb.CAUSES
    assert f"DEFAULT '{sb.LIMITE_DU_JOUR}'" in schema_credits.CAUSE_DES_BLOCAGES
    annot = service_credits.SpendBlock.model_fields["cause"]
    assert typing.get_args(annot.annotation) == sb.CAUSES
    assert annot.default == sb.LIMITE_DU_JOUR, "sans cause : le comportement d'avant"


# ── 1 bis. une liste illisible se voit ───────────────────────────────────────

@pytest.fixture
def signaux(monkeypatch):
    """Ce qui part à Sentry et au compteur, capté. Sentry RÉEL : un client dont le
    transport est une liste, le `before_send` de production — une alerte jetée deux
    gardes plus loin ne réveillerait personne. La requête en cours porte une personne et
    une miette nominative : rien ne doit en partir."""
    import sentry_sdk
    from oto_mcp import limite_refus_top, sentry_setup
    vu = {"events": [], "compteur": []}
    monkeypatch.setattr(limite_refus_top, "noter_blocages_illisibles",
                        lambda classe, t: vu["compteur"].append(classe))
    client = sentry_sdk.Client(dsn="https://cle@sentry.invalid/1",
                               transport=vu["events"].append,
                               before_send=sentry_setup._before_send,
                               default_integrations=False)
    with sentry_sdk.isolation_scope() as scope:
        scope.set_client(client)
        scope.set_user({"id": "alice-sub", "email": "alice@exemple.test"})
        scope.add_breadcrumb(category="log", message="appel de alice@exemple.test",
                             level="info")
        yield vu


def _alertes(vu) -> list[dict]:
    return [(e.get("level"), e.get("message") or (e.get("logentry") or {}).get("message"),
             e.get("tags") or {}, e) for e in vu["events"]]


def test_un_processus_qui_demarre_sans_liste_le_dit(liste, signaux):
    """Jamais lue et illisible, la liste fait refuser les appels payants — et le dit :
    une alerte `error` étiquetée et un compteur, classe `jamais_lue` — même après
    plusieurs essais (l'instant de relecture n'en fait pas une liste lue)."""
    liste["blocs"] = [_bloc(7)]
    liste["panne"] = RuntimeError("connexion à db.exemple.test:5432 refusée pour alice")
    inconnue = limite_du_jour.LISTE_INCONNUE
    assert limite_du_jour.blocage("u-1", 7)["cause"] == inconnue
    limite_du_jour.invalider()
    assert limite_du_jour.blocage("u-1", 7)["cause"] == inconnue
    assert signaux["compteur"] == ["jamais_lue", "jamais_lue"]
    alertes = _alertes(signaux)
    assert len(alertes) == 1, "une alerte par fenêtre, pas une par lecture"
    niveau, msg, tags, event = alertes[0]
    assert niveau == "error" and "jamais_lue" in msg
    assert tags["oto.limite_du_jour"] == "liste_illisible"
    assert tags["oto.limite_du_jour.classe"] == "jamais_lue"
    assert tags["oto.limite_du_jour.erreur"] == "RuntimeError"
    assert not event.get("user"), "la personne de la requête n'est pas partie"
    tout = repr(event)
    for fuite in ("alice", "db.exemple.test", "5432"):
        assert fuite not in tout, f"{fuite} est parti à Sentry"


def test_une_relecture_illisible_le_dit_aussi(liste, signaux):
    liste["blocs"] = [_bloc(7, "u-1", "member")]
    assert limite_du_jour.blocage("u-1", 7) is not None
    assert signaux["compteur"] == [] and signaux["events"] == []
    limite_du_jour.invalider()
    liste["panne"] = RuntimeError("base injoignable")
    assert limite_du_jour.blocage("u-1", 7) is not None, "la dernière liste reste servie"
    assert signaux["compteur"] == ["relecture_illisible"]
    alertes = _alertes(signaux)
    assert [a[0] for a in alertes] == ["error"]
    assert alertes[0][2]["oto.limite_du_jour.classe"] == "relecture_illisible"


def test_l_alerte_repart_a_chaque_episode_et_par_fenetre(liste, signaux, monkeypatch):
    liste["panne"] = RuntimeError("base injoignable")
    limite_du_jour.blocage("u-1", 7)
    limite_du_jour.invalider()
    limite_du_jour.blocage("u-1", 7)
    assert len(signaux["events"]) == 1
    # La fenêtre passée, l'épisode qui dure alerte à nouveau.
    limite_du_jour._cache["alerte_a"] -= limite_du_jour.ALERTE_S
    limite_du_jour.invalider()
    limite_du_jour.blocage("u-1", 7)
    assert len(signaux["events"]) == 2
    # La liste relue clôt l'épisode : la panne suivante alerte aussitôt.
    liste["panne"] = None
    limite_du_jour.invalider()
    limite_du_jour.blocage("u-1", 7)
    assert limite_du_jour._cache["alerte_a"] is None and limite_du_jour._cache["lue"]
    liste["panne"] = RuntimeError("base injoignable")
    limite_du_jour.invalider()
    limite_du_jour.blocage("u-1", 7)
    assert len(signaux["events"]) == 3
    assert signaux["compteur"] == ["jamais_lue"] * 3 + ["relecture_illisible"]


def test_le_compteur_est_un_palmares_du_processus():
    """Le compteur est celui des limiteurs (`limite_refus_top`) : écrit à la minute
    close, lu par `oto_admin_monitoring op=transport` — jamais une empreinte d'une
    personne : il n'y a pas de porteur, c'est le processus qui ne lit pas."""
    from oto_mcp import limite_refus_top as top
    top.noter_blocages_illisibles("jamais_lue", 0.0)
    assert top.PALMARES_BLOCAGES in top.palmares_du_processus()
    assert top.PALMARES_BLOCAGES.compteurs == {
        ("jamais_lue", top.empreinte("instance")): [1, 0.0, 0.0, "enforce"]}


# ── 2. la face de service ───────────────────────────────────────────────────

def _cap(cle):
    return next(c for c in registry.CAPABILITIES if c.key == cle)


def _poser(blocks, org_id=7):
    cap = _cap("service.org.spend_blocks.put")
    ctx = ResolvedCtx(sub="service:m2m-commerce", org_id=None, role="service:commerce")
    return cap.handler(ctx, cap.Input(org_id=org_id, blocks=blocks))


@pytest.fixture
def sans_base(monkeypatch):
    posees = {}
    monkeypatch.setattr(service_credits, "_org_ou_404", lambda org_id: None)

    def remplacer(org_id, lignes):
        posees[org_id] = lignes
        return [{**l, "org_id": org_id} for l in lignes]
    monkeypatch.setattr(service_credits.db_spend_blocks, "remplacer", remplacer)
    return posees


def test_les_capacites_sont_des_tuyaux_de_service():
    for cle in ("service.org.spend_blocks.put", "service.org.spend_blocks.get",
                "service.org.usage.calls"):
        cap = _cap(cle)
        assert cap.mcp is None and cap.rest.path.startswith("/api/service/")


def test_une_liste_se_pose_et_dit_ce_qui_est_actif(sans_base):
    r = _poser([{"scope": "org", "until": DEMAIN.isoformat()},
                {"sub": "u-1", "scope": "group", "group_id": 3,
                 "until": DEMAIN.isoformat()}])
    assert [(b["sub"], b["scope"], b["active"]) for b in r["blocks"]] == [
        (None, "org", True), ("u-1", "group", True)]
    assert [l["sub"] for l in sans_base[7]] == ["", "u-1"], "l'org = sub vide en base"


def test_la_cause_se_pose_et_se_relit(sans_base):
    r = _poser([{"scope": "org", "until": DEMAIN.isoformat(),
                 "cause": "credits_exhausted"},
                {"sub": "u-1", "scope": "member", "until": DEMAIN.isoformat()}])
    assert [(b["sub"], b["cause"]) for b in r["blocks"]] == [
        (None, "credits_exhausted"), ("u-1", "daily_limit")], "sans cause : la limite du jour"
    assert [l["cause"] for l in sans_base[7]] == ["credits_exhausted", "daily_limit"]


def test_une_cause_inconnue_est_refusee():
    import pydantic
    cap = _cap("service.org.spend_blocks.put")
    with pytest.raises(pydantic.ValidationError):
        cap.Input(org_id=7, blocks=[{"scope": "org", "until": DEMAIN.isoformat(),
                                     "cause": "autre"}])


@pytest.mark.parametrize("bloc, code", [
    ({"sub": "u-1", "scope": "org"}, "invalid_block"),
    ({"scope": "member"}, "invalid_block"),
    ({"sub": "u-1", "scope": "group"}, "invalid_block"),
    ({"sub": "u-1", "scope": "member", "group_id": 3}, "invalid_block"),
])
def test_portee_et_personne_doivent_s_accorder(sans_base, bloc, code):
    with pytest.raises(AuthzDenied) as e:
        _poser([{**bloc, "until": DEMAIN.isoformat()}])
    assert e.value.code == code


def test_une_personne_n_a_qu_un_blocage(sans_base):
    with pytest.raises(AuthzDenied) as e:
        _poser([{"sub": "u-1", "scope": "member", "until": DEMAIN.isoformat()},
                {"sub": "u-1", "scope": "group", "group_id": 3,
                 "until": DEMAIN.isoformat()}])
    assert e.value.code == "duplicate_block"


def test_un_blocage_du_jour_ne_dure_pas_des_mois(sans_base):
    with pytest.raises(AuthzDenied) as e:
        _poser([{"scope": "org", "until": (MAINTENANT + timedelta(days=3)).isoformat()}])
    assert e.value.code == "until_too_far"
    with pytest.raises(AuthzDenied) as e:
        _poser([{"scope": "org", "until": "2026-11-14T00:00:00"}])
    assert e.value.code == "until_without_timezone"
    assert 7 not in sans_base, "rien n'est posé sur un refus"


# ── 3. les trois portes ─────────────────────────────────────────────────────

def test_le_resolveur_passe_par_la_porte_sur_chaque_cle_refacturee():
    """Le résolveur s'ouvre avec dix gardes et un coffre : on vérifie le CÂBLAGE, comme
    `test_credits_appel` le fait pour la réservation — sur la clé de plateforme ET sur
    celle du tenant primaire, chaque réservation passe par la porte du jour."""
    src = (pathlib.Path(limite_du_jour.__file__).parent / "resolve.py").read_text()
    assert "credits.reserver(" not in src.replace("limite_du_jour.reserver(", "")
    for rang in ("tenant", "platform"):
        assert (f'limite_du_jour.reserver(sub, heritage.org_des_cles(sub, active_org), '
                f'"{rang}", provider)') in src


def test_la_porte_refuse_avant_de_reserver(liste, monkeypatch):
    from oto_mcp.access import credits
    vu = []
    monkeypatch.setattr(credits, "reserver", lambda *a: vu.append(a))
    limite_du_jour.reserver("u-1", 7, "platform")
    assert vu == [("u-1", 7, "platform")]
    liste["blocs"] = [_bloc(7, "u-1", "member")]
    limite_du_jour.invalider()
    with pytest.raises(McpError):
        limite_du_jour.reserver("u-1", 7, "platform")
    assert len(vu) == 1, "un refus ne laisse aucune réservation"


_MESSAGERIE = ("unipile", "linkedin_unipile", "whatsapp", "telegram", "instagram")


@pytest.mark.parametrize("connecteur", _MESSAGERIE)
def test_la_messagerie_hebergee_passe_meme_bloquee(liste, monkeypatch, connecteur):
    """La messagerie se paie au siège et au mois, pas à l'appel : une personne bloquée
    la garde — ses canaux compris, qui délèguent leur clé à `unipile`."""
    from oto_mcp.access import credits
    vu = []
    monkeypatch.setattr(credits, "reserver", lambda *a: vu.append(a))
    liste["blocs"] = [_bloc(7, "u-1", "member")]
    limite_du_jour.invalider()
    limite_du_jour.reserver("u-1", 7, "platform", connecteur)
    assert vu == [("u-1", 7, "platform")]
    with pytest.raises(McpError):  # le contrefactuel : un outil facturé à l'appel
        limite_du_jour.reserver("u-1", 7, "platform", "serper")
    with pytest.raises(McpError):  # connecteur inconnu de l'appelant : refusé
        limite_du_jour.reserver("u-1", 7, "platform", None)


def test_l_exemption_ne_couvre_aucun_connecteur_facture_a_l_appel():
    """La règle est DÉRIVÉE (`quotas.paid_option_for` + la délégation de clé du
    registre), pas une liste : on fige ce qu'elle exempte, et on vérifie qu'aucun
    connecteur exempté ne déclare de coût à l'appel dans `oto.connectors.declared` —
    une option payante posée demain sur un connecteur au coût déclaré rougit ici."""
    from oto.connectors.declared import DECLARED
    from oto_mcp import providers
    exemptes = {n for n in providers.REGISTRY if not limite_du_jour.facture_a_l_appel(n)}
    assert exemptes == set(_MESSAGERIE)
    for nom in exemptes:
        couts = [f for f, d in DECLARED.get(nom, {}).items() if "cost" in d]
        assert not couts, f"{nom} déclare un coût à l'appel ({couts}) : il ne peut être exempté"


class _Ctx:
    sub = "worker-1"


@pytest.fixture
def tour(monkeypatch, liste):
    from oto_mcp.capabilities import runner_jobs
    monkeypatch.setattr(runner_jobs.db, "tentative_en_cours", lambda job, sub: {
        "org_id": 7, "sub": "u-1", "attempts": 1, "run_id": "run-1",
        "model": "claude-sonnet-5", "cle_partagee": {"tentative": 1, "mode": "platform",
                                                      "depot": "anthropic"}})
    monkeypatch.setattr(runner_jobs.tours, "reserver_tour",
                        lambda *a, **k: {"held": True, "reserved": 10})
    return runner_jobs


def test_le_tour_d_un_agent_compte_pour_la_personne_sous_qui_il_tourne(tour, liste):
    assert tour._reserver_un_tour(_Ctx(), 5, 0, 1000)["held"] is True
    liste["blocs"] = [_bloc(7, "u-1", "member")]
    limite_du_jour.invalider()
    with pytest.raises(AuthzDenied) as e:
        tour._reserver_un_tour(_Ctx(), 5, 1, 1000)
    assert (e.value.status, e.value.code) == (429, "daily_spend_limit")


def test_le_tour_d_un_agent_dit_les_credits_epuises(tour, liste):
    liste["blocs"] = [_bloc(7, cause="credits_exhausted")]
    with pytest.raises(AuthzDenied) as e:
        tour._reserver_un_tour(_Ctx(), 5, 1, 1000)
    assert (e.value.status, e.value.code) == (402, "spend_credits_exhausted")
    assert "credits are used up" in str(e.value.message)


def test_le_tour_d_un_agent_sur_la_cle_de_l_org_n_est_jamais_bloque(tour, liste,
                                                                  monkeypatch):
    liste["blocs"] = [_bloc(7)]
    monkeypatch.setattr(tour.db, "tentative_en_cours", lambda job, sub: {
        "org_id": 7, "sub": "u-1", "attempts": 1, "cle_partagee": None})
    assert tour._reserver_un_tour(_Ctx(), 5, 0, 1000) == {"ok": True, "held": False}


def test_un_travail_d_une_personne_bloquee_ne_part_pas():
    """À la réservation du travail, sur la clé refacturée seulement, avant le plancher."""
    from oto_mcp.capabilities import runner_jobs
    src = pathlib.Path(runner_jobs.__file__).read_text()
    branche = src[src.index("payeur = budget.rang_refacture(partagee.mode"):
                  src.index("if payeur is not None and not db.estampiller_cle_partagee(")]
    garde = 'limite_du_jour.refus(job.get("sub"), job["org_id"])'
    assert "if payeur is not None and (" in branche and garde in branche
    assert branche.index(garde) < branche.index("tours.sous_le_plancher(")
    assert "_refuser_sans_cle(job, appelant, _limite_du_jour(job, bloc))" in branche


def test_la_raison_d_un_travail_arrete_dit_quand_relancer():
    from oto_mcp.capabilities import runner_jobs
    raison = runner_jobs._limite_du_jour({"id": 1}, _bloc(7, "u-1", "member"))
    assert raison.startswith("daily_spend_limit : ")
    assert DEMAIN.strftime("%Y-%m-%d %H:%M UTC") in raison


def test_la_raison_d_un_travail_arrete_dit_les_credits_epuises():
    from oto_mcp.capabilities import runner_jobs
    raison = runner_jobs._limite_du_jour({"id": 1}, _bloc(7, cause="credits_exhausted"))
    assert raison.startswith("spend_credits_exhausted : crédits épuisés")
    assert "limite de dépense" not in raison


def test_l_agent_integre_dit_les_credits_epuises(liste, monkeypatch):
    from oto_mcp.capabilities.copilot import cle as copilot_cle
    from oto_mcp.capabilities.copilot import routes
    from oto_mcp.capabilities.copilot.cle import Cle
    monkeypatch.setattr(routes.cles, "resoudre", lambda org, sub: Cle("sk", None, "platform"))
    liste["blocs"] = [_bloc(7, cause="credits_exhausted")]
    with pytest.raises(AuthzDenied) as e:
        routes._limite_du_jour(_ctx_copilot())
    assert (e.value.status, e.value.code) == (402, "spend_credits_exhausted")
    with pytest.raises(copilot_cle.SansCle) as e:
        copilot_cle.reserver(Cle("sk", None, "platform"), "copilot:t:000001", "u-1", 7,
                             "claude-sonnet-5", 1000, thread_id="t", run_id=None)
    assert (e.value.code, e.value.statut) == ("spend_credits_exhausted", 402)


def test_l_agent_integre_est_refuse_sur_la_cle_refacturee_seulement(liste):
    from oto_mcp.capabilities.copilot import cle as copilot_cle
    from oto_mcp.capabilities.copilot.cle import Cle
    liste["blocs"] = [_bloc(7, "u-1", "member")]
    with pytest.raises(copilot_cle.SansCle) as e:
        copilot_cle.reserver(Cle("sk", None, "platform"), "copilot:t:000001", "u-1", 7,
                             "claude-sonnet-5", 1000, thread_id="t", run_id=None)
    assert e.value.code == "daily_spend_limit" and e.value.statut == 429
    # La clé de l'org (aucun payeur refacturé) n'est jamais refusée.
    copilot_cle.reserver(Cle("sk", None, None), "copilot:t:000002", "u-1", 7,
                         "claude-sonnet-5", 1000, thread_id="t", run_id=None)


def _ctx_copilot():
    return ResolvedCtx(sub="u-1", org_id=7)


def test_l_agent_integre_est_refuse_avant_le_flux_sur_la_cle_refacturee(liste,
                                                                        monkeypatch):
    """Avant d'ouvrir le flux, le refus est un 429 nommé — celui que les trois capacités
    copilot déclarent."""
    from oto_mcp.capabilities.copilot import routes
    from oto_mcp.capabilities.copilot.cle import Cle
    monkeypatch.setattr(routes.cles, "resoudre", lambda org, sub: Cle("sk", None, "platform"))
    liste["blocs"] = [_bloc(7, "u-1", "member")]
    with pytest.raises(AuthzDenied) as e:
        routes._limite_du_jour(_ctx_copilot())
    assert (e.value.status, e.value.code) == (429, "daily_spend_limit")
    assert "personal daily credit limit" in str(e.value.message)


def test_avant_le_flux_la_cle_de_l_org_n_est_jamais_refusee(liste, monkeypatch):
    from oto_mcp.capabilities.copilot import routes
    from oto_mcp.capabilities.copilot.cle import Cle
    monkeypatch.setattr(routes.cles, "resoudre", lambda org, sub: Cle("sk", None, None))
    liste["blocs"] = [_bloc(7)]
    assert routes._limite_du_jour(_ctx_copilot()) is None


def test_avant_le_flux_une_cle_introuvable_reste_le_refus_du_flux(liste, monkeypatch):
    """Ce n'est pas ce refus-là : le flux résout la clé à nouveau et dit pourquoi,
    comme il l'a toujours fait."""
    from oto_mcp.capabilities.copilot import routes

    def sans_cle(org, sub):
        raise routes.cles.SansCle("no_model_key", "no key", 402)
    monkeypatch.setattr(routes.cles, "resoudre", sans_cle)
    liste["blocs"] = [_bloc(7)]
    assert routes._limite_du_jour(_ctx_copilot()) is None


def test_en_plein_flux_le_refus_porte_son_code(liste):
    """Une limite franchie pendant le tour : l'événement `error` dit `daily_spend_limit`,
    pour que le client distingue ce refus d'une panne."""
    import asyncio
    import json
    from oto_mcp.capabilities.copilot import routes

    async def travail():
        raise routes.cles.SansCle("daily_spend_limit", "limit reached", 429)
        yield  # pragma: no cover

    async def lire():
        return [x async for x in routes._sse(travail())]
    evts = [json.loads(b.decode()[len("data: "):]) for b in asyncio.run(lire())]
    assert evts == [{"type": "error", "message": "limit reached",
                     "code": "daily_spend_limit"}, {"type": "done"}]
    assert "code" in routes.CopilotEvent.model_fields


def test_le_code_litteral_est_celui_du_module():
    """Les refus déclarés sont lus en LITTÉRAL par `tests/_refus_atteignables.py` : les
    codes écrits en toutes lettres (`capabilities/_refus_de_depense`) doivent rester ceux
    de `limite_du_jour.REFUS`, au même statut."""
    from oto_mcp.capabilities import _refus_de_depense
    assert limite_du_jour.CODE == "daily_spend_limit"
    assert limite_du_jour.CODE_CREDITS == "spend_credits_exhausted"
    src = pathlib.Path(_refus_de_depense.__file__).read_text()
    for code_, statut_ in limite_du_jour.REFUS.values():
        assert f'AuthzDenied({statut_}, "{code_}", message' in src
        r = _refus_de_depense.refus(code_, "m")
        assert (r.status, r.code) == (statut_, code_)
        # Seul le refus de la liste inconnue passe : lui seul dit quand réessayer.
        assert r.retry_after == (int(limite_du_jour.RETRY_S)
                                 if code_ == limite_du_jour.CODE_LISTE_INCONNUE else None)
    with pytest.raises(ValueError):
        _refus_de_depense.refus("credits_exhausted", "m")


def test_chaque_porte_http_declare_chaque_cause():
    """Les capacités qui lèvent le refus le déclarent pour CHAQUE cause, au statut du
    module : le contrat promet ce que le serveur rend."""
    from oto_mcp.capabilities import registry as reg
    attendus = set(limite_du_jour.REFUS.values())
    for cle in ("copilot.turn", "copilot.client_result", "copilot.approval",
                "me.transcription.create"):
        cap = next(c for c in reg.CAPABILITIES if c.key == cle)
        assert attendus <= {(e.code, e.status) for e in cap.errors}, cle
    portes = [c for c in reg.CAPABILITIES
              if any(e.code == "daily_spend_limit" for e in c.errors)]
    assert len(portes) >= 5
    for cap in portes:
        assert attendus <= {(e.code, e.status) for e in cap.errors}, cap.key


@pytest.mark.parametrize("cause, attendu", [("daily_limit", (429, "daily_spend_limit")),
                                             ("credits_exhausted",
                                              (402, "spend_credits_exhausted")),
                                             (None, (503, "spend_blocks_unavailable"))])
def test_la_transcription_relaie_le_refus_tel_quel(liste, monkeypatch, cause, attendu):
    """La transcription résout la clé de plateforme pour son propre compte : un blocage
    y rend son refus, code et statut — pas un `credential_unavailable` 400 qui
    cacherait la cause dans le message. Tout autre refus de résolution garde le sien."""
    from types import SimpleNamespace

    from oto_mcp import access
    from oto_mcp.capabilities import transcription
    from oto_mcp.capabilities.docs import common as docs_common
    monkeypatch.setattr(docs_common, "can", lambda *a: True)
    fichier = SimpleNamespace(data=b"audio", filename="a.mp3", mime="audio/mpeg")
    if cause is None:  # la liste jamais lue
        liste["panne"] = RuntimeError("base injoignable")
    else:
        liste["blocs"] = [_bloc(7, cause=cause)]

    def bloque(*a, **k):
        limite_du_jour.exiger("u-1", 7)
    monkeypatch.setattr(access, "resolve_credential", bloque)
    with pytest.raises(AuthzDenied) as e:
        transcription.deposer("u-1", 1, lambda: fichier)
    assert (e.value.status, e.value.code) == attendu

    def sans_cle(*a, **k):
        raise McpError(ErrorData(code=INVALID_PARAMS, message="no key"))
    monkeypatch.setattr(access, "resolve_credential", sans_cle)
    with pytest.raises(AuthzDenied) as e:
        transcription.deposer("u-1", 1, lambda: fichier)
    assert (e.value.status, e.value.code) == (400, "credential_unavailable")


def test_chaque_porte_refuse_tant_que_la_liste_n_a_jamais_ete_lue(tour, liste,
                                                                   monkeypatch):
    """Chaque porte oppose le refus de la liste inconnue tant que ce processus ne l'a
    jamais lue — l'outil sans rien réserver, le tour d'un agent hébergé, l'agent intégré
    avant le flux et en plein flux — puis passe dès la première lecture réussie."""
    from oto_mcp.access import credits
    from oto_mcp.capabilities.copilot import cle as copilot_cle
    from oto_mcp.capabilities.copilot import routes
    from oto_mcp.capabilities.copilot.cle import Cle
    vu = []
    monkeypatch.setattr(credits, "reserver", lambda *a: vu.append(("outil", *a)))
    monkeypatch.setattr(routes.cles, "resoudre", lambda org, sub: Cle("sk", None, "platform"))
    monkeypatch.setattr(copilot_cle.tours, "reserver_tour",
                        lambda *a, **k: vu.append(("copilot", *a)) or {"held": True})
    liste["panne"] = RuntimeError("base injoignable")

    with pytest.raises(McpError) as e:
        limite_du_jour.reserver("u-1", 7, "platform", "serper")
    assert e.value.error.data["code"] == "spend_blocks_unavailable"
    with pytest.raises(AuthzDenied) as e:
        tour._reserver_un_tour(_Ctx(), 5, 0, 1000)
    assert (e.value.status, e.value.code) == (503, "spend_blocks_unavailable")
    with pytest.raises(AuthzDenied) as e:
        routes._limite_du_jour(_ctx_copilot())
    assert (e.value.status, e.value.code) == (503, "spend_blocks_unavailable")
    with pytest.raises(copilot_cle.SansCle) as e:
        copilot_cle.reserver(Cle("sk", None, "platform"), "copilot:t:000001", "u-1", 7,
                             "claude-sonnet-5", 1000, thread_id="t", run_id=None)
    assert (e.value.code, e.value.statut) == ("spend_blocks_unavailable", 503)
    assert vu == [], "un refus ne réserve rien"
    # La messagerie hébergée (facturée au siège) et la clé de l'org restent servies.
    monkeypatch.setattr(limite_du_jour, "facture_a_l_appel", lambda c: c != "unipile")
    limite_du_jour.reserver("u-1", 7, "platform", "unipile")
    copilot_cle.reserver(Cle("sk", None, None), "copilot:t:000002", "u-1", 7,
                         "claude-sonnet-5", 1000, thread_id="t", run_id=None)

    liste["panne"] = None
    limite_du_jour.invalider()
    vu.clear()
    limite_du_jour.reserver("u-1", 7, "platform", "serper")
    assert tour._reserver_un_tour(_Ctx(), 5, 1, 1000)["held"] is True
    assert routes._limite_du_jour(_ctx_copilot()) is None
    # `tours` est le même module pour le runner et l'agent intégré.
    assert [v[0] for v in vu] == ["outil", "copilot"] and vu[0][1:] == ("u-1", 7, "platform")


def test_un_travail_attend_la_liste_au_lieu_d_etre_arrete():
    """À la réservation du travail, la liste jamais lue ne l'arrête pas : rien à lui
    reprocher, il retourne à la file sans compter la tentative."""
    from oto_mcp.capabilities import runner_jobs
    src = pathlib.Path(runner_jobs.__file__).read_text()
    branche = src[src.index('bloc := limite_du_jour.refus(job.get("sub"), job["org_id"])'):
                  src.index("_refuser_sans_cle(job, appelant, _limite_du_jour(job, bloc))")]
    assert "limite_du_jour.code(bloc) == limite_du_jour.CODE_LISTE_INCONNUE" in branche
    assert ("db.rendre_a_la_file(job[\"id\"], appelant, _ATTEND_LA_LISTE_DES_BLOCAGES)"
            in branche)


def test_le_refus_rest_de_la_liste_inconnue_dit_quand_reessayer(liste):
    """Le 503 `spend_blocks_unavailable` passe : la face REST pose `Retry-After` (la
    liste se relit toutes les `RETRY_S` secondes). Un refus de blocage, lui, n'en porte
    pas : il dure jusqu'à sa fin (`until`) ou jusqu'à la recharge."""
    import asyncio
    import json

    from pydantic import BaseModel
    from starlette.requests import Request

    from oto_mcp.api.base import _json, _json_error
    from oto_mcp.capabilities import _refus_de_depense, _rest_adapter
    from oto_mcp.capabilities._types import Capability, RestBinding

    class _In(BaseModel):
        op: str = "run"

    def _porte(ctx, inp):
        if (bloc := limite_du_jour.refus(ctx.sub, 7)) is not None:
            raise _refus_de_depense.du_blocage(bloc)
        return {"ok": True}

    cap = Capability(key="test.porte", Input=_In, handler=_porte,
                     authz=lambda raw, inp: ResolvedCtx(sub=raw.sub),
                     rest=RestBinding(verb="POST", path="/api/test/porte"))

    async def _auth(request, verifier):
        return "u-1", None

    async def _receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    def _appel():
        handler = _rest_adapter._make_handler(cap, cap.rest, object(), _auth, _json,
                                              _json_error)
        return asyncio.run(handler(Request({
            "type": "http", "method": "POST", "path": "/api/test/porte", "headers": [],
            "query_string": b"", "root_path": "", "scheme": "http",
            "server": ("test", 80)}, _receive)))

    liste["panne"] = RuntimeError("base injoignable")
    rep = _appel()
    assert rep.status_code == 503
    assert rep.headers["Retry-After"] == str(int(limite_du_jour.RETRY_S))
    assert json.loads(bytes(rep.body))["error"] == "spend_blocks_unavailable"

    liste["panne"] = None
    liste["blocs"] = [_bloc(7)]
    limite_du_jour.invalider()
    rep = _appel()
    assert (rep.status_code, "Retry-After" in rep.headers) == (429, False)


# ── 3 bis. sans aucune limite posée : rien ne change ───────────────────────

@pytest.mark.parametrize("panne", [None, RuntimeError("base injoignable")])
def test_sans_aucune_limite_aucune_porte_ne_change_rien(tour, liste, monkeypatch, panne):
    """La limite est ÉTEINTE PAR DÉFAUT : sans blocage poussé (ou une relecture illisible
    d'une liste vide), chaque
    porte fait exactement ce qu'elle faisait — l'outil réserve, le tour d'un agent
    hébergé réserve, l'agent intégré réserve, et avant le flux AUCUNE clé n'est résolue."""
    from oto_mcp.access import credits
    from oto_mcp.capabilities.copilot import cle as copilot_cle
    from oto_mcp.capabilities.copilot import routes
    from oto_mcp.capabilities.copilot.cle import Cle
    if panne is not None:
        # Une liste déjà lue (vide), puis illisible : la dernière connue reste servie.
        assert limite_du_jour.blocage("u-1", 7) is None
        limite_du_jour.invalider()
    liste["panne"] = panne
    vu = []
    monkeypatch.setattr(credits, "reserver", lambda *a: vu.append(("outil", *a)))
    monkeypatch.setattr(routes.cles, "resoudre",
                        lambda *a: pytest.fail("clé résolue sans blocage"))

    for connecteur in (None, "serper", "unipile"):
        limite_du_jour.reserver("u-1", 7, "platform", connecteur)
    assert tour._reserver_un_tour(_Ctx(), 5, 0, 1000) == {"ok": True, "held": True,
                                                           "reserved": 10}
    # `tours` est le même module pour le runner et l'agent intégré : doublé après.
    monkeypatch.setattr(copilot_cle.tours, "reserver_tour",
                        lambda *a, **k: vu.append(("copilot", *a)) or {"held": True})
    copilot_cle.reserver(Cle("sk", None, "platform"), "copilot:t:000001", "u-1", 7,
                         "claude-sonnet-5", 1000, thread_id="t", run_id=None)
    assert routes._limite_du_jour(_ctx_copilot()) is None
    assert vu == [("outil", "u-1", 7, "platform")] * 3 + [
                  ("copilot", "copilot:t:000001", "u-1", 7, 1000, "claude-sonnet-5")]


# ── 4. sur une vraie base ───────────────────────────────────────────────────

def _org() -> int:
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return conn.execute("INSERT INTO orgs (name) VALUES (%s) RETURNING id",
                            (f"org-{uuid.uuid4().hex[:8]}",)).fetchone()["id"]


def test_la_liste_se_remplace_d_un_bloc_et_finit_seule(live):
    org = _org()
    spend_blocks.remplacer(org, [
        {"sub": "u-1", "scope": "member", "group_id": None, "until": DEMAIN,
         "cause": "daily_limit"},
        {"sub": "u-2", "scope": "member", "group_id": None,
         "until": MAINTENANT - timedelta(minutes=1), "cause": "daily_limit"}])
    assert {b["sub"] for b in spend_blocks.de_l_org(org)} == {"u-1", "u-2"}
    actifs = [b for b in spend_blocks.actifs() if b["org_id"] == org]
    assert [b["sub"] for b in actifs] == ["u-1"], "un blocage fini n'est plus actif"
    assert actifs[0]["until"] == DEMAIN and actifs[0]["until"].tzinfo is not None
    spend_blocks.remplacer(org, [{"sub": "", "scope": "org", "group_id": None,
                                  "until": DEMAIN, "cause": "daily_limit"}])
    assert [(b["sub"], b["scope"]) for b in spend_blocks.de_l_org(org)] == [("", "org")]
    spend_blocks.remplacer(org, [])
    assert spend_blocks.de_l_org(org) == []


def test_la_cause_se_garde_en_base(live):
    import psycopg
    from oto_mcp.db._conn import _connect
    org = _org()
    spend_blocks.remplacer(org, [
        {"sub": "", "scope": "org", "group_id": None, "until": DEMAIN,
         "cause": "credits_exhausted"},
        {"sub": "u-1", "scope": "member", "group_id": None, "until": DEMAIN,
         "cause": "daily_limit"}])
    assert [(b["sub"], b["cause"]) for b in spend_blocks.de_l_org(org)] == [
        ("", "credits_exhausted"), ("u-1", "daily_limit")]
    assert {b["cause"] for b in spend_blocks.actifs() if b["org_id"] == org} == {
        "credits_exhausted", "daily_limit"}
    # Une ligne écrite sans la colonne (l'ancien code) est une limite du jour.
    with _connect() as conn:
        conn.execute("INSERT INTO spend_blocks (org_id, sub, scope, until) "
                     "VALUES (%s, 'u-2', 'member', %s)", (org, DEMAIN))
    assert {b["sub"]: b["cause"] for b in spend_blocks.de_l_org(org)}["u-2"] == "daily_limit"
    with pytest.raises(psycopg.errors.CheckViolation):
        spend_blocks.remplacer(org, [{"sub": "", "scope": "org", "group_id": None,
                                      "until": DEMAIN, "cause": "autre"}])


def test_la_base_refuse_une_portee_incoherente(live):
    import psycopg
    org = _org()
    with pytest.raises(psycopg.errors.CheckViolation):
        spend_blocks.remplacer(org, [{"sub": "", "scope": "member", "group_id": None,
                                      "until": DEMAIN, "cause": "daily_limit"}])


def test_le_mouvement_d_un_appel_dit_qui_l_a_fait(live, monkeypatch):
    """Le flux rend, avec chaque règlement, la personne qui a agi (`acting_sub` de la
    réservation) ; un versement n'en a pas.

    Ce test lit la PROJECTION du flux, pas son horizon : le flux ne sert que sous
    l'horizon des transactions ouvertes de TOUT le serveur, qu'une transaction longue
    d'un autre test tient en arrière plus longtemps que n'importe quelle relecture. La
    lecture garde la requête servie, l'horizon (`xmin` de l'instantané) remplacé par sa
    borne haute (`xmax`) : tout ce qui est validé et visible est rendu. L'horizon a ses
    propres tests (`tests/test_credits_port_live.py`)."""
    from oto_mcp.db import credits as db_credits
    from oto_mcp.db._conn import _connect
    horizon = "pg_snapshot_xmin(pg_current_snapshot())"
    assert db_credits._PAGE.count(horizon) == 1, "l'horizon du flux a changé de forme"
    monkeypatch.setattr(db_credits, "_PAGE", db_credits._PAGE.replace(
        horizon, "pg_snapshot_xmax(pg_current_snapshot())"))
    org = _org()
    payeur = f"org:{org}"
    db_credits.verser(payeur, 1000, "pack", f"k-{uuid.uuid4().hex}")
    uid = f"copilot:{uuid.uuid4().hex}:000001"
    db_credits.reserver(call_uid=uid, payer=payeur, connector="anthropic",
                        function="messages:claude-sonnet-5", unit="output_tokens",
                        scale_version=1, quantity=100, reserved=10, deadline_s=600,
                        forcer=True, acting_sub="u-qui-agit")
    db_credits.regler(uid, montant=7, quantite=80, meta={})
    # Le curseur juste avant le versement de NOTRE payeur : la page ne dépend pas des
    # mouvements que les autres tests ont écrits avant.
    with _connect() as conn:
        premier = conn.execute(
            "SELECT xid::text AS xid, id FROM credit_movements WHERE payer = %s "
            "ORDER BY xid, id LIMIT 1", (payeur,)).fetchone()
    lu = db_credits.page_de_mouvements(int(premier["xid"]), premier["id"] - 1, 1000)
    mien = [m for m in lu["mouvements"] if m["call_uid"] == uid]
    assert [(m["kind"], m["payer"], m["sub"]) for m in mien] == [
        ("settle", payeur, "u-qui-agit")]
    versement = [m for m in lu["mouvements"] if m["payer"] == payeur
                 and m["kind"] == "deposit"]
    assert versement and versement[0]["sub"] is None, "un versement n'a pas de personne"


def test_le_releve_de_service_nomme_la_personne_pas_celui_des_membres(live):
    org = _org()
    sub = f"u-{uuid.uuid4().hex[:8]}"
    db.upsert_user(sub, email=f"{sub}@exemple.test")
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("INSERT INTO tool_calls (sub, org_id, tool, ok, key_mode, call_uid) "
                     "VALUES (%s, %s, 'serper_search', TRUE, 'platform', %s)",
                     (sub, org, uuid.uuid4().hex))
    service = db.list_billable_calls_for_org(org, "serper_search", avec_personne=True)
    assert [c["sub"] for c in service["calls"]] == [sub]
    membre = db.list_billable_calls_for_org(org, "serper_search")
    assert membre["total"] == 1 and "sub" not in membre["calls"][0]


def test_le_commerce_lit_chaque_equipe_avec_tous_ses_membres(live):
    """Le pot commun d'une équipe : tous ses membres, quelle que soit leur équipe active."""
    from oto_mcp import group_store
    org = _org()
    g = group_store.create_group(org, "Ventes")
    for sub in ("u-a", "u-b"):
        db.upsert_user(sub, email=f"{sub}@exemple.test")
        group_store.add_group_member(g, sub)
    cap = _cap("service.org.groups")
    ctx = ResolvedCtx(sub="service:m2m-commerce", org_id=None, role="service:commerce")
    lu = cap.handler(ctx, cap.Input(org_id=org))
    assert [(x["name"], sorted(x["members"])) for x in lu["groups"]] == [
        ("Ventes", ["u-a", "u-b"])]
