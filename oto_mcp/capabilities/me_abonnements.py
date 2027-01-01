"""Mes ABONNEMENTS de modèles — les lire, me connecter, me déconnecter, effacer mon
sandbox, plafonner ma consommation.

L'écran « Fournisseurs de modèles » d'une personne (OTO-130). Six gestes, tous
au palier MEMBRE : un abonnement appartient à qui le paie, et personne d'autre —
pas même un admin de son org — n'a à le lire ni à le couper.

**Ce qui n'est PAS ici, et ne le sera pas :**

- *Poser un identifiant.* Il n'y en a aucun à poser. La personne se connecte
  DANS son sandbox, par la procédure du fournisseur, et la session n'en sort
  jamais. Une route qui recevrait un jeton d'abonnement serait exactement ce que
  la politique du fournisseur interdit (« developers may not collect, store, or
  intermediate »), et rendrait illicite tout le chemin.

**Prêter au pool d'une org** (`lent_to`, sur le même `PATCH` que le plafond) : opt-in
explicite, PAR ORG — une personne de deux orgs choisit laquelle son forfait sert. Le
prêt ne sert que si l'org est en mode `pool` et que la personne en est membre ; il se
retire pour le travail suivant, jamais pour celui en cours.

**Plusieurs comptes par famille** (18/12/2026) : une personne peut en connecter autant que
l'instance le permet (`user_subscriptions.comptes_par_personne`, un par défaut) ; chacun a son identifiant
(`subscription_id`), son sandbox, son état, son plafond, ses prêts et ses orgs. Les
routes sans identifiant (`…/{family}`) visent le PLUS ANCIEN compte : l'alias de
l'écran d'avant. `POST …/login` sans identifiant ouvre un compte NEUF ; avec, reconnecte
celui-là. Où un seul compte est permis, il se reconnecte sans identifiant.

**Se connecter** passe par la ferme (`oto_mcp.ferme`) en deux temps : la route rend
l'URL du fournisseur, que la personne ouvre dans SON navigateur ; elle y colle le
code affiché, que la route remet au programme du sandbox. Ce code est à usage unique et
inutilisable hors du sandbox : la session naît et reste dans le sandbox.

**Pas de face MCP** (`mcp=None`) : ces gestes sont ceux d'un écran de réglages,
et « déconnecte-moi » n'est pas une capacité qu'un agent doive pouvoir invoquer
au milieu d'un run.
"""
from __future__ import annotations

import logging
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from .. import db, ferme, org_store
from . import _abonnement
from ._authz import SUB_ONLY
from ._types import (AuthzDenied, Capability, DeclaredError, ResolvedCtx,
                     RestBinding)
from .registry import CAPABILITIES

logger = logging.getLogger(__name__)

_PATH = "/api/me/model-subscriptions"
_PATH_UN = "/api/me/model-subscriptions/{family}"
_PATH_COMPTE = "/api/me/model-subscriptions/{family}/{subscription_id}"
_PATH_CONNEXION = "/api/me/model-subscriptions/{family}/login"
_PATH_CODE = "/api/me/model-subscriptions/{family}/login/code"


class AbonnementsInput(BaseModel):
    pass


class AbonnementInput(BaseModel):
    family: str = Field(
        description=("The model family this subscription serves, e.g. "
                     "`claude_subscription`."))
    # ⚠️ Deux gestes distincts, et la distinction est la seule chose qui compte
    # ici : se DÉCONNECTER laisse le sandbox (se reconnecter ne recommence
    # pas de zéro) ; EFFACER détruit le sandbox, donc la session avec.
    #
    # ⚠️ En QUERY (`?destroy=true`), pas dans un corps : l'adaptateur ne lit un
    # corps sur DELETE que sur opt-in (`reads_body`), et aucune route du dépôt ne
    # le fait. Un corps silencieusement ignoré aurait rendu `destroy` INERTE —
    # la route aurait répondu 200 en ne détruisant rien.
    destroy: bool = Field(
        False,
        description=("`false` (default): sign out — the sandbox is kept, so "
                     "reconnecting later is one sign-in away. `true`: destroy the "
                     "sandbox itself, and everything in it. Irreversible."))


class CompteInput(AbonnementInput):
    subscription_id: int = Field(
        description="Which of your subscription accounts of this family (its `id`).")


class ConnexionInput(BaseModel):
    family: str = Field(description="The model family to connect, e.g. `claude_subscription`.")
    email: Optional[str] = Field(
        None, description="Pre-fills the provider's sign-in page. Optional. Not kept.")
    subscription_id: Optional[int] = Field(
        None, description=("The account to reconnect (its `id`). Omitted: a NEW account "
                           "is opened (up to 10 per family) where several are enabled; "
                           "otherwise your existing account is reconnected. While one of "
                           "yours is still being connected, that one is used."))


class ConnexionOuverte(BaseModel):
    url: str = Field(description=("The provider's sign-in page. Open it in YOUR browser, "
                                  "sign in, then send the code it shows to "
                                  "`PUT …/login/code`."))
    subscription_id: int = Field(
        description="The account being connected: send it back with the code.")


class CodeInput(BaseModel):
    family: str = Field(description="The model family being connected.")
    code: str = Field(description="The code the provider's page showed after sign-in.")
    subscription_id: Optional[int] = Field(
        None, description=("The account being connected, as `POST …/login` returned it. "
                           "Omitted: the account whose sign-in is pending, else your "
                           "oldest one."))


class PlafondInput(BaseModel):
    family: str = Field(description="The model family, e.g. `claude_subscription`.")
    # Omis = inchangé, `null` = retiré : la distinction passe par `model_fields_set`,
    # que la face REST (seule face de ce geste) garde intacte. Au moins un des deux
    # champs doit être là.
    limit_pct: Optional[int] = Field(
        None, description=("Your own consumption cap, in % (1..95) of your provider "
                           "account's TOTAL usage (5-hour and 7-day windows, your "
                           "personal use included). `null` removes it; omitted leaves "
                           "it unchanged."))
    lent_to: Optional[list[int]] = Field(
        None, description=("The orgs whose POOL you lend this subscription to — the "
                           "whole set, replacing the previous one (`[]` lends to none). "
                           "Opt-in, per org: it serves an org's jobs only while that "
                           "org runs in `pool` mode and you are a member. Its members "
                           "then see THAT you lend and whether your subscription is "
                           "usable right now — never your tier or your usage. "
                           "Removing an org applies from its next job; a running one "
                           "is never cut. Omitted leaves it unchanged."))
    used_in: Optional[list[int]] = Field(
        None, description=("The orgs where this subscription runs YOUR agents (the org's "
                           "personal mode) — the whole set, replacing the previous one. "
                           "Connecting doesn't open it everywhere: each org is opened "
                           "on its own, by you, and only orgs you are a member of. "
                           "Omitted leaves it unchanged."))
    label: Optional[str] = Field(
        None, max_length=db.user_subscriptions.LABEL_MAX,
        description=("A name for this account, shown to you only (e.g. which Claude "
                     "account it is). Up to 80 characters, and no two of your accounts "
                     "may share one, whatever the case. `null` or empty removes it; "
                     "omitted leaves it unchanged."))

    @field_validator("label", mode="before")
    @classmethod
    def _sans_bords(cls, v):
        # Avant la borne de longueur : les espaces du bord ne comptent pas.
        return v.strip() or None if isinstance(v, str) else v


class PlafondCompteInput(PlafondInput):
    subscription_id: int = Field(
        description="Which of your subscription accounts of this family (its `id`).")


class Abonnement(BaseModel):
    """Un abonnement tel qu'un écran le montre.

    ⚠️ Ni adresse e-mail, ni organisation du fournisseur, ni rien qui approche
    une session : la sonde les lit, la plateforme n'en garde rien. `label` est le nom que
    la PERSONNE a posé (`PATCH`), jamais ce que la sonde a lu ni l'adresse tapée pour
    se connecter."""
    id: int = Field(description=("This account's id. One person may connect several "
                                 "accounts of the same family: they share `family`, not "
                                 "`id`."))
    family: str
    label: Optional[str] = Field(
        None, description=("The name you gave this account (`PATCH`). Never read from "
                           "the provider."))
    statut: str = Field(
        description=("`connected` | `needs_login` | `paused_limit` | "
                     "`disconnected`."))
    plan: Optional[str] = Field(
        None, description="The plan tier the provider reported, e.g. `max`.")
    limit_reset_at: Optional[str] = Field(
        None, description=("When the plan limit lifts, if the person is waiting on "
                           "one. Their jobs stay queued until then — none fail."))
    last_ok_at: Optional[str] = None
    limit_pct: Optional[int] = Field(
        None, description=("YOUR own consumption cap, in % of the account's total usage "
                           "(`null` = none, your org's cap applies, default 80 %). "
                           "When set, it replaces your org's cap, higher or lower."))
    lent_to: list[int] = Field(
        default_factory=list,
        description=("The orgs whose pool you lend this subscription to. Each lender's "
                     "own cap still applies to their account."))
    used_in: list[int] = Field(
        default_factory=list,
        description=("The orgs where this subscription runs your agents. In any other "
                     "org, agents on it can't be set up and their jobs wait."))
    waiting_jobs: int = Field(
        0, description=("How many of your jobs of this family are queued right now — "
                        "the same count on each of your accounts of the family: a job "
                        "takes an account only when it starts. While no account can "
                        "serve them (signed out, to reconnect, or at a plan limit), "
                        "they WAIT — none fail — and they resume on "
                        "their own once you are back."))


class AbonnementsListe(BaseModel):
    subscriptions: list[Abonnement]


class AbonnementRetire(BaseModel):
    ok: bool
    family: str
    subscription_id: Optional[int] = Field(
        None, description="The account signed out or removed.")
    sandbox_destroyed: bool = Field(
        description=("Whether the sandbox itself was destroyed. `false` = signed "
                     "out only, the sandbox is still there."))


def _servi(ligne: dict) -> dict:
    def _txt(v):
        return v.isoformat() if hasattr(v, "isoformat") else (v or None)
    return {"id": ligne["id"], "family": ligne["famille"], "label": ligne.get("label"),
            "statut": ligne["statut"],
            "plan": ligne.get("plan"),
            "limit_reset_at": _txt(ligne.get("limit_reset_at")),
            "last_ok_at": _txt(ligne.get("last_ok_at")),
            "limit_pct": ligne.get("limite_pct")}


def _complet(sub: str, ligne: dict) -> dict:
    """Un compte tel que l'écran le montre : son état, ses prêts, ses orgs, la file de
    la famille."""
    famille, compte = ligne["famille"], ligne["id"]
    return {**_servi(ligne),
            "lent_to": db.org_subscription_pool.orgs_pretees(sub, famille, compte),
            "used_in": db.user_subscriptions.orgs_servies(sub, famille, compte),
            "waiting_jobs": db.travaux_en_attente_d_abonnement(sub, famille)}


# ⚠️ `def`, pas `async def` (`docs/event-loop-perf.md`) : ces deux handlers ne font que
# de l'I/O BLOQUANTE (psycopg). Un `async def` sans `await` s'exécute DANS la boucle
# et gèle tout le serveur le temps de la requête ; un `def` part en threadpool.
# Écrits `async` au premier jet — les bancs passaient, c'est la prod qui aurait gelé.
def _liste(ctx: ResolvedCtx, inp: AbonnementsInput) -> dict:
    return {"subscriptions": [
        _complet(ctx.sub, l) for l in db.user_subscriptions.list_subscriptions(ctx.sub)
        # Une connexion ouverte et pas finie n'est pas un abonnement : rien à montrer.
        if l.get("sandbox_id")]}


def _exiger_famille(famille: str) -> None:
    if not _abonnement.est_abonnement(famille):
        raise AuthzDenied(
            400, "unknown_family",
            f"`{famille}` n'est pas une famille servie par abonnement "
            f"({', '.join(sorted(_abonnement.FAMILLES))}).")


def _par_la_ferme(geste):
    """Un geste de la ferme, ou un refus nommé : l'échec d'un sandbox ne sort jamais en 500."""
    try:
        return geste()
    except ferme.FermeNonConfiguree:
        # Gardé en amont (`_abonnement.exiger_propose`) ; ici, la même phrase si un
        # chemin l'a manqué — jamais un 500.
        raise AuthzDenied(403, "subscription_not_offered",
                          "cette instance n'a pas de ferme : l'abonnement personnel n'y "
                          "est pas proposé.")
    except ferme.FermeIndisponible as e:
        if e.statut == 409:
            raise AuthzDenied(409, "login_failed",
                              "aucune connexion en attente (expirée ?). Recommence depuis le début.")
        if e.statut == 422:
            raise AuthzDenied(422, "login_failed",
                              f"le fournisseur a refusé la connexion : {e}. Recommence depuis le début.")
        raise AuthzDenied(502, "farm_unavailable", f"la ferme ne répond pas : {e}")


def _compte(sub: str, famille: str, compte_id: Optional[int]) -> Optional[dict]:
    """Le compte visé : `compte_id` (borné à la personne), sinon le plus ancien DÉJÀ
    CONNECTÉ — une connexion ouverte et pas finie n'est pas un abonnement. Un
    identifiant nommé qui n'est pas à elle est un 404 nommé, jamais un autre compte."""
    ligne = db.user_subscriptions.get_subscription(sub, famille, compte_id)
    if compte_id is None:
        return ligne if ligne and ligne.get("sandbox_id") else None
    if not ligne:
        raise AuthzDenied(404, "subscription_not_found",
                          f"aucun compte `{famille}` #{compte_id} pour toi.")
    return ligne


def _sandbox_du_compte(sub: str, ligne: dict) -> str:
    """Le sandbox d'un compte : celui qu'il porte (un compte connecté garde le sien,
    jamais recalculé), sinon celui de son identifiant (`ferme.sandbox_de`)."""
    return ligne.get("sandbox_id") or ferme.sandbox_de(sub, ligne["id"])


def _peut_se_connecter(sub: str, famille: str, ligne: dict) -> bool:
    """Un compte déjà connecté un jour se reconnecte toujours ; une connexion jamais finie
    ne se finit que s'il reste une place (`user_subscriptions.place_libre`)."""
    return bool(ligne.get("sandbox_id")) or db.user_subscriptions.place_libre(sub, famille)


def _trop_de_comptes(famille: str) -> AuthzDenied:
    permis = db.user_subscriptions.comptes_par_personne()
    return AuthzDenied(
        409, "too_many_subscriptions",
        f"tu as déjà autant de comptes `{famille}` que cette instance en permet "
        f"({permis} par personne). Pour en reconnecter un, envoie son `subscription_id` ; "
        "pour en connecter un autre, efface d'abord l'un des tiens (`?destroy=true`).")


def _compte_a_connecter(sub: str, famille: str, compte_id: Optional[int]) -> dict:
    """Le compte que `POST …/login` connecte : celui nommé, sinon un compte NEUF.

    Où un seul compte est permis (`user_subscriptions.UnSeulCompte`), la connexion sans
    identifiant RECONNECTE celui qui existe : le geste de l'écran d'avant. Au-delà, une
    personne au nombre permis est refusée, et le refus dit quoi faire."""
    if compte_id is not None:
        ligne = _compte(sub, famille, compte_id)
        if not _peut_se_connecter(sub, famille, ligne):
            raise _trop_de_comptes(famille)
        return ligne
    try:
        # `email` ne nomme PAS le compte : la plateforme ne garde aucune adresse du
        # compte du fournisseur (docs/runner-et-automatisations.md) — le nom se pose
        # par `PATCH`, choisi par la personne.
        return db.user_subscriptions.ouvrir_compte(sub, famille)
    except db.user_subscriptions.TropDeComptes:
        raise _trop_de_comptes(famille)
    except db.user_subscriptions.UnSeulCompte:
        logger.info("un seul compte `%s` par personne : la connexion reconnecte celui "
                    "qui existe", famille)
        return db.user_subscriptions.get_subscription(sub, famille)


def _connecter(ctx: ResolvedCtx, inp: ConnexionInput) -> dict:
    _exiger_famille(inp.family)
    _abonnement.exiger_ouvert(ctx.sub, inp.family)
    ligne = _compte_a_connecter(ctx.sub, inp.family, inp.subscription_id)
    sandbox = _sandbox_du_compte(ctx.sub, ligne)
    _par_la_ferme(lambda: ferme.creer(sandbox))
    return {"url": _par_la_ferme(lambda: ferme.demarrer_connexion(sandbox, inp.email)),
            "subscription_id": ligne["id"]}


def _valider_code(ctx: ResolvedCtx, inp: CodeInput) -> dict:
    _exiger_famille(inp.family)
    _abonnement.exiger_ouvert(ctx.sub, inp.family)
    # Sans identifiant : le compte dont la connexion est en cours, sinon le plus ancien
    # — l'écran d'avant n'envoie pas d'identifiant. Sans aucun compte, le sandbox
    # d'avant les comptes multiples (la ligne naît à la réussite).
    if inp.subscription_id is not None:
        ligne = _compte(ctx.sub, inp.family, inp.subscription_id)
        if not _peut_se_connecter(ctx.sub, inp.family, ligne):
            raise AuthzDenied(
                409, "login_failed",
                "cette connexion ne peut plus se finir : tu as déjà autant de comptes "
                f"`{inp.family}` que cette instance en permet. Efface d'abord l'un des "
                "tiens (`?destroy=true`), puis recommence depuis le début.")
    else:
        ligne = (db.user_subscriptions.compte_en_attente(ctx.sub, inp.family)
                 or db.user_subscriptions.get_subscription(ctx.sub, inp.family))
    sandbox = _sandbox_du_compte(ctx.sub, ligne) if ligne else ferme.sandbox_de(ctx.sub)
    etat = _par_la_ferme(lambda: ferme.transmettre_code(sandbox, inp.code))
    if not etat.get("loggedIn"):
        raise AuthzDenied(422, "login_failed",
                          "le fournisseur n'a pas ouvert de session. Recommence depuis le début.")
    # La connexion est un geste de la PERSONNE (pas une observation) : elle défait
    # une déconnexion. Le palier est ce que le programme a lu — ni adresse ni org.
    compte = db.user_subscriptions.upsert_sandbox(
        ctx.sub, inp.family, sandbox, compte_id=ligne["id"] if ligne else None)["id"]
    ligne = db.user_subscriptions.marquer_statut(
        ctx.sub, inp.family, db.user_subscriptions.CONNECTE,
        plan=etat.get("subscriptionType"), method=etat.get("authMethod"), ok=True,
        compte_id=compte)
    return _complet(ctx.sub, ligne)


def _retirer(ctx: ResolvedCtx, inp: AbonnementInput) -> dict:
    _exiger_famille(inp.family)
    ligne = _compte(ctx.sub, inp.family, getattr(inp, "subscription_id", None))
    if not ligne:
        raise AuthzDenied(404, "not_connected",
                          f"aucun abonnement `{inp.family}` pour toi.")
    compte_id = ligne["id"]
    fait = {"ok": True, "family": inp.family, "subscription_id": compte_id}
    if not ligne.get("sandbox_id"):
        # Un compte JAMAIS connecté (sa connexion a été ouverte, pas finie) : rien à
        # mettre en pause — il part, et son sandbox avec, s'il a été créé.
        detruit = _abonnement.propose()
        if detruit:
            _par_la_ferme(lambda: ferme.detruire(ferme.sandbox_de(ctx.sub, compte_id)))
        db.user_subscriptions.oublier(ctx.sub, inp.family, compte_id)
        return {**fait, "sandbox_destroyed": detruit}
    if not inp.destroy:
        # ⚠️ On marque `disconnected` SANS toucher au sandbox, et c'est le
        # geste courant : la session y dort encore, mais plus aucun travail n'y
        # part (`claim`). Détruire par défaut ferait payer une reconnexion
        # complète à qui voulait juste mettre en pause.
        db.user_subscriptions.marquer_statut(
            ctx.sub, inp.family, db.user_subscriptions.DECONNECTE, compte_id=compte_id)
        return {**fait, "sandbox_destroyed": False}

    # ⚠️ Le sandbox est DÉTRUIT avant que la ligne parte (revue du 23/09/2026). L'ordre
    # inverse rendait `sandbox_destroyed: true` sans rien détruire, et l'identifiant
    # du sandbox ne survivait que dans un log : la session de la personne restait chez
    # nous alors qu'on lui disait l'inverse. Une destruction qui échoue se DIT (502),
    # la ligne reste, et le geste se refait.
    sandbox = ligne.get("sandbox_id")
    if sandbox:
        # Sans ferme, rien à détruire ne se joint : le refus le dit AVANT de couper.
        _abonnement.exiger_propose(inp.family)
        # D'abord couper : plus aucun travail ne part vers un sandbox en cours de destruction.
        db.user_subscriptions.marquer_statut(
            ctx.sub, inp.family, db.user_subscriptions.DECONNECTE, compte_id=compte_id)
        _par_la_ferme(lambda: ferme.detruire(sandbox))
    db.user_subscriptions.oublier(ctx.sub, inp.family, compte_id)
    return {**fait, "sandbox_destroyed": bool(sandbox)}


def _exiger_membre_de(sub: str, org_ids: list[int]) -> None:
    """On ne prête son abonnement, et on ne l'ouvre, qu'aux orgs dont on est membre —
    et il ne sert, de toute façon, que tant qu'on l'est
    (`org_subscription_pool.PRET_VIVANT`, `runner_jobs._ouvert_ici`)."""
    etrangeres = sorted({o for o in org_ids if not org_store.get_org_role(o, sub)})
    if etrangeres:
        raise AuthzDenied(
            403, "not_org_member",
            f"tu n'es pas membre de l'org {', '.join(f'#{o}' for o in etrangeres)} : "
            "on ne prête ni n'ouvre son abonnement que dans une org dont on est membre.")


def _plafonner(ctx: ResolvedCtx, inp: PlafondInput) -> dict:
    """Mon plafond PERSO, et mes PRÊTS au pool de mes orgs. Ils ne s'écrivent que sur
    MA ligne : sans abonnement, rien à plafonner ni à prêter (404) ; le plafond ne
    remplace celui de l'org (`_abonnement.seuil`), et il s'applique à MON
    compte aussi quand il sert le pool d'une org."""
    _exiger_famille(inp.family)
    poser_plafond = "limit_pct" in inp.model_fields_set
    poser_nom = "label" in inp.model_fields_set
    if (not poser_plafond and not poser_nom and inp.lent_to is None
            and inp.used_in is None):
        raise AuthzDenied(400, "nothing_to_change",
                          "rien à changer : envoie `limit_pct`, `lent_to`, `used_in` "
                          "ou `label`.")
    if poser_plafond:
        _abonnement.exiger_limite_perso_valide(inp.limit_pct)
    if inp.lent_to:
        # Prêter, c'est ouvrir SON forfait au travail des autres : réservé, comme se
        # connecter, aux personnes qui portent l'option. Retirer ses prêts, jamais.
        _abonnement.exiger_ouvert(ctx.sub, inp.family)
        _exiger_membre_de(ctx.sub, inp.lent_to)
    if inp.used_in:
        _abonnement.exiger_ouvert(ctx.sub, inp.family)
        _exiger_membre_de(ctx.sub, inp.used_in)
    ligne = _compte(ctx.sub, inp.family, getattr(inp, "subscription_id", None))
    if not ligne:
        raise AuthzDenied(404, "not_connected",
                          f"aucun abonnement `{inp.family}` pour toi.")
    compte = ligne["id"]
    if poser_nom:
        # En premier : seul geste que la base peut refuser, il ne laisse rien à moitié.
        try:
            ligne = db.user_subscriptions.poser_label(
                ctx.sub, inp.family, inp.label, compte) or ligne
        except db.user_subscriptions.NomDejaPris:
            raise AuthzDenied(409, "label_taken",
                              f"un autre de tes comptes s'appelle déjà « {inp.label} » "
                              "(majuscules ou non) : choisis un autre nom.")
    if poser_plafond:
        ligne = db.user_subscriptions.poser_limite(ctx.sub, inp.family,
                                                   inp.limit_pct, compte) or ligne
    if inp.lent_to is not None:
        db.org_subscription_pool.poser_prets(ctx.sub, inp.family, inp.lent_to, compte)
    if inp.used_in is not None:
        db.user_subscriptions.poser_orgs_servies(ctx.sub, inp.family, inp.used_in,
                                                 compte)
    return _complet(ctx.sub, ligne)


_DOC_LISTE = """List YOUR model subscriptions and their state.

A subscription lets your own agents run on the plan you already pay for, inside a
sandbox that belongs to you. The platform never holds your provider session: you
sign in inside that sandbox, through the provider's own flow.

Where several accounts per family are enabled (up to 10), each is one item,
with its own `id`, state, cap, loans and orgs. Your jobs run on whichever of your
accounts is free and under its cap, least recently used first.

This is member-scope only, always: a subscription belongs to whoever pays for it,
and no one else — not even an admin of your organisation — reads or cuts it."""

_DOC_CONNECTER = """Start connecting a model subscription: returns the provider's sign-in URL.

Open the URL in YOUR browser and sign in with your own account; the provider then
shows a code. Send it to `PUT /api/me/model-subscriptions/{family}/login/code`.
Your session is created inside your sandbox and never leaves it — the platform
never sees your credentials. Open to named people only.

Without `subscription_id`, a NEW account is opened (up to 10 per family) where several
are enabled, otherwise your existing account is reconnected; the response gives the
`subscription_id` being connected, to send back with the code. With it, that account is
reconnected in its own sandbox."""

_DOC_CODE = """Finish connecting a model subscription with the code the provider showed.

The code is single-use and only works inside your sandbox. On success the
subscription is `connected`; your agents run on it in the orgs where you opened it
(`used_in`). Send the `subscription_id` that `POST …/login` returned."""

_DOC_PLAFOND = """Set YOUR own consumption cap on a model subscription, the orgs where it runs your agents, and/or the orgs you lend it to.

`limit_pct`: a share, in % (1..95), of your provider account's TOTAL usage — the
5-hour and 7-day windows the provider reports, your personal use included (`null`
removes it). Once a window reaches it, the next jobs on your subscription WAIT for the
window to reset; a job already running is never cut. Your organisation sets its own
cap (80 % unless it chose otherwise), which applies while you set none; yours, once
set, replaces it on your subscription — lower or higher, up to 95 %.

`lent_to`: the orgs whose POOL you lend this subscription to (the whole set; `[]`
lends to none). Explicit and per org: nothing is lent by default. It only serves an
org that runs its jobs in `pool` mode, and only while you are a member; the pool
takes the least recently used free lender, so your subscription runs one job at a
time, yours included. Your cap applies to those jobs too. Removing an org applies
from its next job.

`used_in`: the orgs where this subscription runs YOUR agents (an org in personal
mode) — the whole set, replacing the previous one. Connecting opens it nowhere: each
org is opened on its own, by you, and only orgs you are a member of; elsewhere your
agents on it are refused at setup and their jobs wait. Leaving an org closes it there.

Send at least one of the three (or `label`); an omitted field is left unchanged. This
route acts on your OLDEST account of the family; `PATCH …/{family}/{subscription_id}`
names one."""

_DOC_RETIRER_COMPTE = """Sign out of ONE of your model subscription accounts, or destroy its sandbox.

`subscription_id` names which. An account
whose sign-in was never finished is simply removed. Default (`?destroy=false`): signed
out, the sandbox is kept. `?destroy=true`: the sandbox itself is destroyed, with its
loans and the orgs it served. Irreversible."""

_DOC_PLAFOND_COMPTE = """Update ONE of your model subscription accounts: its cap, where it runs your agents, which org pools it is lent to, and its name.

Same fields as `PATCH /api/me/model-subscriptions/{family}` (`limit_pct`, `lent_to`,
`used_in`), applied to the account `subscription_id` only — each account has its own
cap, loans and orgs — plus `label`, the name you give the account. Send at least one;
an omitted field is left unchanged."""

_DOC_RETIRER = """Sign out of a model subscription, or destroy its sandbox.

Default (`?destroy=false`): you are signed out. Your agents stop running on
that plan, and nothing is destroyed — reconnecting is one sign-in away.

With `?destroy=true`: the sandbox itself is destroyed, and everything in it.
Irreversible.

This route acts on your OLDEST account of the family;
`DELETE …/{family}/{subscription_id}` names one."""


CAPABILITIES += [
    Capability(
        key="me.model_subscriptions.list", handler=_liste, Input=AbonnementsInput,
        authz=SUB_ONLY, Output=AbonnementsListe, description=_DOC_LISTE,
        mcp=None,
        rest=RestBinding("GET", _PATH),
    ),
    Capability(
        key="me.model_subscriptions.remove", handler=_retirer, Input=AbonnementInput,
        authz=SUB_ONLY, Output=AbonnementRetire, description=_DOC_RETIRER,
        mcp=None,
        errors=(
            DeclaredError(400, "unknown_family",
                          "une famille qui n'est pas servie par abonnement"),
            DeclaredError(403, "subscription_not_offered",
                          "l'instance n'a pas de ferme : l'abonnement personnel n'y est "
                          "pas proposé"),
            DeclaredError(404, "not_connected",
                          "aucun abonnement de cette famille pour cette personne"),
            DeclaredError(502, "farm_unavailable",
                          "la destruction du sandbox a échoué : rien n'est effacé"),
        ),
        rest=RestBinding("DELETE", _PATH_UN),
    ),
    Capability(
        key="me.model_subscriptions.set_limit", handler=_plafonner, Input=PlafondInput,
        authz=SUB_ONLY, Output=Abonnement, description=_DOC_PLAFOND,
        mcp=None,
        errors=(
            DeclaredError(400, "unknown_family",
                          "une famille qui n'est pas servie par abonnement"),
            DeclaredError(400, "invalid_limit", "`limit_pct` hors de 1..95"),
            DeclaredError(400, "nothing_to_change", "ni `limit_pct`, ni `lent_to`, ni `used_in`"),
            DeclaredError(403, "subscription_not_offered",
                          "l'instance n'a pas de ferme : l'abonnement personnel n'y est "
                          "pas proposé"),
            DeclaredError(403, "subscription_not_enabled",
                          "prêter n'est pas ouvert à cette personne"),
            DeclaredError(403, "not_org_member",
                          "`lent_to` ou `used_in` nomme une org dont la personne n'est "
                          "pas membre"),
            DeclaredError(404, "not_connected",
                          "aucun abonnement de cette famille pour cette personne"),
            DeclaredError(409, "label_taken",
                          "un autre compte de cette personne porte déjà ce nom, sans "
                          "tenir compte de la casse"),
        ),
        rest=RestBinding("PATCH", _PATH_UN),
    ),
    # Les mêmes gestes, sur UN compte nommé (18/12/2026) — les routes sans identifiant
    # ci-dessus en sont l'alias sur le plus ancien.
    Capability(
        key="me.model_subscriptions.account.remove", handler=_retirer,
        Input=CompteInput, authz=SUB_ONLY, Output=AbonnementRetire,
        description=_DOC_RETIRER_COMPTE, mcp=None,
        errors=(
            DeclaredError(400, "unknown_family",
                          "une famille qui n'est pas servie par abonnement"),
            DeclaredError(403, "subscription_not_offered",
                          "l'instance n'a pas de ferme : l'abonnement personnel n'y est "
                          "pas proposé"),
            DeclaredError(404, "subscription_not_found",
                          "aucun compte de cet identifiant pour cette personne"),
            DeclaredError(502, "farm_unavailable",
                          "la destruction du sandbox a échoué : rien n'est effacé"),
        ),
        rest=RestBinding("DELETE", _PATH_COMPTE),
    ),
    Capability(
        key="me.model_subscriptions.account.update", handler=_plafonner,
        Input=PlafondCompteInput, authz=SUB_ONLY, Output=Abonnement,
        description=_DOC_PLAFOND_COMPTE, mcp=None,
        errors=(
            DeclaredError(400, "unknown_family",
                          "une famille qui n'est pas servie par abonnement"),
            DeclaredError(400, "invalid_limit", "`limit_pct` hors de 1..95"),
            DeclaredError(400, "nothing_to_change",
                          "ni `limit_pct`, ni `lent_to`, ni `used_in`, ni `label`"),
            DeclaredError(403, "subscription_not_offered",
                          "l'instance n'a pas de ferme : l'abonnement personnel n'y est "
                          "pas proposé"),
            DeclaredError(403, "subscription_not_enabled",
                          "prêter n'est pas ouvert à cette personne"),
            DeclaredError(403, "not_org_member",
                          "`lent_to` ou `used_in` nomme une org dont la personne n'est "
                          "pas membre"),
            DeclaredError(404, "subscription_not_found",
                          "aucun compte de cet identifiant pour cette personne"),
            DeclaredError(409, "label_taken",
                          "un autre compte de cette personne porte déjà ce nom, sans "
                          "tenir compte de la casse"),
        ),
        rest=RestBinding("PATCH", _PATH_COMPTE),
    ),
    Capability(
        key="me.model_subscriptions.connect", handler=_connecter, Input=ConnexionInput,
        authz=SUB_ONLY, Output=ConnexionOuverte, description=_DOC_CONNECTER,
        mcp=None,
        errors=(
            DeclaredError(400, "unknown_family",
                          "une famille qui n'est pas servie par abonnement"),
            DeclaredError(403, "subscription_not_offered",
                          "l'instance n'a pas de ferme : l'abonnement personnel n'y est "
                          "pas proposé"),
            DeclaredError(403, "subscription_not_enabled",
                          "ce chemin n'est pas ouvert à cette personne"),
            DeclaredError(404, "subscription_not_found",
                          "`subscription_id` ne nomme aucun compte de cette personne"),
            DeclaredError(409, "too_many_subscriptions",
                          "la personne a déjà le nombre maximal de comptes de la famille"),
            DeclaredError(502, "farm_unavailable", "la ferme des sandboxes ne répond pas"),
        ),
        rest=RestBinding("POST", _PATH_CONNEXION),
    ),
    Capability(
        key="me.model_subscriptions.login_code", handler=_valider_code, Input=CodeInput,
        authz=SUB_ONLY, Output=Abonnement, description=_DOC_CODE,
        mcp=None,
        errors=(
            DeclaredError(400, "unknown_family",
                          "une famille qui n'est pas servie par abonnement"),
            DeclaredError(403, "subscription_not_offered",
                          "l'instance n'a pas de ferme : l'abonnement personnel n'y est "
                          "pas proposé"),
            DeclaredError(403, "subscription_not_enabled",
                          "ce chemin n'est pas ouvert à cette personne"),
            DeclaredError(404, "subscription_not_found",
                          "`subscription_id` ne nomme aucun compte de cette personne"),
            DeclaredError(409, "login_failed", "aucune connexion en attente"),
            DeclaredError(422, "login_failed", "le fournisseur n'a pas ouvert de session"),
            DeclaredError(502, "farm_unavailable", "la ferme des sandboxes ne répond pas"),
        ),
        rest=RestBinding("PUT", _PATH_CODE),
    ),
]
