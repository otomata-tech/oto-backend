"""Utilisateurs : identité, migration tenant Logto, accès plateforme & quota, rôle, avatar, profil onboarding.

Extrait de l'ex-monolithe `db.py` (barreau final). Fonctions de domaine — la
plomberie est dans `_conn`. Ré-exporté par `db/__init__`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
from contextlib import nullcontext
from datetime import date, datetime, timezone
from typing import Any, Iterator, Optional

import psycopg
from .. import inscriptions
from ..journal_erreurs import type_de
from ..journal_verrou import ecarter_l_archivage

logger = logging.getLogger(__name__)

from ._conn import _connect, dans_la_transaction
from .lecture_d_appel import lecture_d_appel


class OnboardingIncomplet(RuntimeError):
    """Une première inscription n'a pas produit ce qu'elle promet.

    Le compte existe (la ligne `users` est écrite et validée), mais l'un de ses deux
    effets de naissance a échoué : l'org maison, ou l'invitation d'org à honorer.
    Ces deux échecs étaient avalés — `except Exception: pass` — jusqu'au 2026-08-27
    (`docs/silences-2026-08-27.md`, sites B8 et B9). Un compte sans org maison ne
    plante pas là où il naît : il plante plus tard, ailleurs, et sans cause
    remontable (cf. `backfill_member_scope`, qui logue « pas d'org maison pour %s »
    sans jamais pouvoir dire pourquoi).

    ⚠️ **Ce que ce refus ne fait PAS** : annuler la ligne `users`. Elle est validée
    par sa propre transaction avant que les effets ne tournent, et le gate
    `inserted` ne se re-déclenche pas au login suivant — donc un échec DURABLE
    laisse un compte sans espace après ce seul cri. Le rattrapage reste
    `org_store.backfill_personal_orgs`, rejoué à chaque boot. Rendre la naissance
    ATOMIQUE est un lot à part, hors du périmètre de la correction des silences.
    """

    def __init__(self, sub: str, manques: list):
        self.sub, self.manques = sub, list(manques)
        super().__init__(
            f"inscription incomplète pour {sub} : " + ", ".join(self.manques) +
            " — le compte existe mais pas ce qui devait naître avec lui")


class CompteEnPause(RuntimeError):
    """Le geste refusé porte sur un compte MIS EN PAUSE (`users.suspended_at`).

    Levée par les deux écritures qui, sans elle, feraient revenir un compte
    neutralisé : `upsert_user` (qui RECRÉE une ligne absente) et `migrate_sub`
    (le seul `DELETE FROM users` du dépôt).

    Une exception plutôt qu'un retour falsy parce que les appelants d'`upsert_user`
    ignorent tous sa valeur de retour : un refus muet y serait indistinguable d'un
    succès — et un refus indistinguable d'un succès est exactement le mode d'échec
    que cette pause existe pour fermer.

    `code` est la chaîne servie aux DEUX faces, sans traduction : un signal remonté
    par un agent se retrouve tel quel dans le journal."""

    code = "account_suspended"

    def __init__(self, sub: str, motif: str, quoi: str):
        self.sub, self.motif = sub, motif
        super().__init__(f"{quoi} : le compte {sub} est en pause ({motif})")


#: L'adresse qu'`upsert_user` laisse sur une ligne en place : celle du jeton s'il la dit
#: vérifiée, sinon celle de la ligne, que celle du jeton ne fait que remplir si elle manque.
_ADRESSE_RETENUE_SQL = """CASE WHEN %(verifiee)s
                              THEN COALESCE(%(email)s::text, users.email)
                              ELSE COALESCE(users.email, %(email)s::text) END"""


def upsert_user(sub: str, email: Optional[str] = None, name: Optional[str] = None,
                locale: Optional[str] = None, *, email_verified: bool = False,
                mention_absente: bool = False,
                par_jeton: bool = False, invitation: Optional[str] = None) -> None:
    """Create the user row if missing, refresh email/name if known.

    `mention_absente` : le jeton présenté ne porte pas `email_verified` du tout. Seul ce
    cas fait consulter l'annuaire sur une adresse nouvelle (`auth.adresse_annuaire`) ;
    une mention fausse ou illisible ne consulte rien.

    `email_verified` : le claim OIDC du jeton qui présente `email` (vrai SEULEMENT si
    le jeton le dit). Il ouvre, à la naissance du compte, l'acceptation automatique des
    invitations et partages en attente pour cette adresse — fermée sans lui. Et lui seul
    REMPLACE une adresse déjà enregistrée (#1986) : sans lui, `email` ne remplit qu'une
    ligne neuve ou sans adresse, le nom et la langue suivent comme d'habitude. L'adresse
    remplacée d'un compte d'administration est signalée à l'ancienne adresse et à
    l'équipe (`auth.alerte_adresse_admin`), après le commit.

    `par_jeton` : l'appelant est une porte d'entrée (REST, MCP) qui présente un jeton. Si
    les inscriptions sont fermées, le compte ne naît alors qu'en acceptant une invitation
    (`inscriptions.admettre`, avec le jeton d'`invitation` reçu s'il y en a un), dans la
    transaction de sa naissance : les deux restent, ou aucun.

    ⚠️ **N'écrit que si une colonne posée CHANGE.** Appelée à chaque requête REST
    authentifiée et à chaque message MCP : l'ancien `INSERT … ON CONFLICT DO UPDATE`
    réécrivait la ligne (et `updated_at`) à chaque fois, donc un verrou de ligne et un
    COMMIT par requête — les appels parallèles d'un même compte se sérialisaient sur
    sa ligne `users`. Une seule requête, deux CTE : l'UPDATE ne vise la ligne que si
    `(email, name, locale)` change vraiment (`IS DISTINCT FROM`, donc NULL compris) ;
    l'INSERT ne part que si la ligne manque. Ligne en place et rien de neuf = une
    lecture pure, ni verrou ni écriture. Pas de `DO UPDATE … WHERE` : PostgreSQL y
    VERROUILLE la ligne en conflit même quand la condition est fausse.
    ⟹ `updated_at` date le dernier CHANGEMENT de la ligne, pas la dernière requête :
    l'activité d'un compte se lit dans `tool_calls`, et rien ne la lisait ici.

    `inserted` (un `EXISTS` sur ce que l'INSERT a rendu) distingue la naissance sans
    SELECT préalable — ce qui permet de ne déclencher les effets de première
    inscription (réconciliation d'invitation, org maison) qu'au vrai INSERT. Deux
    premières requêtes simultanées : l'une insère, l'autre bute sur le conflit
    (`DO NOTHING`) et rend `inserted=False`, comme l'UPDATE d'avant.

    `locale` (oto-backend#701) : signal DÉDUIT (`Accept-Language`, chemin REST
    interactif — cf. `api/base._authenticate`), jamais un choix. `COALESCE(users.locale,
    %(locale)s)` — dans ce sens précis, pas celui d'email/name — pose la valeur
    déduite UNIQUEMENT si la ligne n'en porte aucune : un `PUT /api/me/locale`
    (`me.locale.set`) reste prioritaire à vie, y compris face aux logins suivants.
    Les 14 autres sites d'appel ne passent rien (`None`) → `COALESCE(x, NULL) = x`,
    sans effet, comportement inchangé.
    """
    sur_invitation = par_jeton and inscriptions.fermees_pour(sub)
    admise: Optional[dict] = None     # l'invitation que la naissance a acceptée
    suites: list = []                 # ce que cette acceptation fait après le commit
    with _connect() as conn, (conn.transaction() if sur_invitation else nullcontext()):
        row = conn.execute(
            f"""
            WITH maj AS (
                UPDATE users SET
                    email = {_ADRESSE_RETENUE_SQL},
                    name  = COALESCE(%(name)s,  users.name),
                    locale = COALESCE(users.locale, %(locale)s),
                    updated_at = NOW()
                  FROM users AS avant
                 WHERE users.sub = %(sub)s AND avant.sub = users.sub
                   AND (users.email, users.name, users.locale) IS DISTINCT FROM
                       ({_ADRESSE_RETENUE_SQL}, COALESCE(%(name)s, users.name),
                        COALESCE(users.locale, %(locale)s))
                RETURNING avant.email AS ancienne, users.email AS nouvelle
            ), ins AS (
                INSERT INTO users (sub, email, name, locale)
                SELECT %(sub)s::text, %(email)s::text, %(name)s::text, %(locale)s::text
                 WHERE NOT EXISTS (SELECT 1 FROM users WHERE sub = %(sub)s)
                ON CONFLICT (sub) DO NOTHING
                RETURNING 1
            )
            SELECT EXISTS (SELECT 1 FROM ins) AS inserted,
                   (SELECT ancienne FROM maj) AS ancienne,
                   (SELECT nouvelle FROM maj) AS nouvelle,
                   (SELECT email FROM users WHERE sub = %(sub)s) AS enregistree
            """,
            {"sub": sub, "email": email, "name": name, "locale": locale,
             "verifiee": email_verified},
        ).fetchone()
        # ⚠️ Une ligne qui vient de NAÎTRE peut être la résurrection d'un compte
        # qu'on a délibérément neutralisé, et le scénario n'a rien de théorique : un
        # compte fusionné laisse son ancien identifiant dans `sub_aliases`, et ce
        # jeton-là reste signé et valide jusqu'à son expiration. S'il se présente
        # sans avoir été canonicalisé (drain désarmé, ou chaîne d'alias à plus d'un
        # maillon — `resolve_sub` ne fait QU'UN saut), on arrive ici avec un sub
        # inconnu : l'INSERT réussit, l'org maison naît, et la personne mise en pause
        # est de retour sous une identité neuve, vierge de toute marque. C'est mot
        # pour mot ce qui s'est produit avec la SUPPRESSION — 884 appels sous une
        # identité morte.
        #
        # ⚠️ **Sous le gate `inserted`, et il n'est pas décoratif.** Une première
        # version fusionnait ce contrôle dans l'INSERT lui-même : `sub_aliases` était
        # alors jointe à CHAQUE requête REST. C'est exactement la lecture que le
        # désarmement du rapprochement (2026-09-03) vient de retirer de ce chemin, et
        # pour la raison dite plus bas — c'est le chemin qui a déjà gelé la
        # production. Ici, le coût est d'une lecture UNE FOIS dans la vie d'un
        # compte, et le chemin chaud est identique à ce qu'il était.
        #
        # Posé AVANT les effets de naissance : rien n'a encore été créé quand il
        # refuse, et la levée annule la transaction — la ligne insérée repart avec.
        if row and row.get("inserted"):
            bloquant = conn.execute(
                """
                -- La CHAÎNE d'alias, pas le premier saut. `migrate_sub` écrit
                -- `(old → new)` sans aplatir les alias qui pointaient déjà vers
                -- `old` : deux fusions successives laissent A→B→C, et une chaîne à
                -- trois maillons a été mesurée en production. Une garde qui ne
                -- regarde qu'un saut trouve B — supprimé par la fusion, donc ni
                -- vivant ni en pause — et laisse passer, ce qui est très exactement
                -- la résurrection qu'elle existe pour interdire.
                --
                -- Clause `CYCLE` native : c'est la convention du dépôt pour toute
                -- récursion sur un graphe auto-référent, et un cliquet la vérifie
                -- (`tests/test_node_parent_cycle.py`). Rien n'interdit
                -- structurellement A→B→A ; sans elle la remontée tournerait jusqu'au
                -- timeout, sur le chemin de naissance d'un compte. La borne de
                -- profondeur qui l'accompagne est une seconde ceinture, contre une
                -- chaîne longue mais acyclique.
                WITH RECURSIVE chaine(sub, profondeur) AS (
                    SELECT a.new_sub, 1
                      FROM sub_aliases a WHERE a.old_sub = %s
                    UNION ALL
                    SELECT a.new_sub, c.profondeur + 1
                      FROM chaine c JOIN sub_aliases a ON a.old_sub = c.sub
                     WHERE c.profondeur < 16
                ) CYCLE sub SET boucle USING chemin
                SELECT u.sub, u.suspended_reason
                  FROM chaine c JOIN users u ON u.sub = c.sub
                 WHERE u.suspended_at IS NOT NULL AND NOT c.boucle
                 LIMIT 1
                """,
                (sub,)).fetchone()
            if bloquant and bloquant.get("sub"):
                logger.error(
                    "upsert_user: RÉSURRECTION refusée — l'identifiant %s redirige "
                    "vers %s, qui est en pause ; la ligne n'est pas créée",
                    sub, bloquant["sub"])
                raise CompteEnPause(bloquant["sub"],
                                    bloquant.get("suspended_reason") or "sans motif",
                                    f"l'identifiant {sub} y redirige")
            # Un tenant DÉSACTIVÉ ne fait naître aucun compte (oto-backend#1165) : son
            # annuaire peut continuer d'émettre des jetons valides, la première
            # présentation d'une identité neuve ne crée rien chez nous. Même gate
            # `inserted` (une lecture une fois dans la vie d'un compte), et seulement
            # pour un sub QUALIFIÉ — un sub nu relève du tenant primaire, que rien ne
            # désactive. La levée annule la transaction : la ligne repart avec.
            if ":" in sub:
                from .tenants import TenantDesactive, _TENANT_DESACTIVE_DU_SUB_SQL
                coupe = conn.execute(_TENANT_DESACTIVE_DU_SUB_SQL, {"sub": sub}).fetchone()
                if coupe:
                    logger.warning("upsert_user: compte du tenant désactivé %s non créé "
                                   "(sub=%s)", coupe["slug"], sub)
                    raise TenantDesactive(coupe["slug"],
                                          coupe.get("disabled_reason") or "sans motif",
                                          f"le compte {sub} n'est pas créé")
            if sur_invitation:
                with dans_la_transaction(conn, suites):
                    admise = inscriptions.admettre(sub, email, email_verified, invitation)
    for suite in suites:
        suite()
    if row and row.get("ancienne") and row["ancienne"] != row.get("nouvelle"):
        from ..auth import alerte_adresse_admin
        alerte_adresse_admin.signaler(sub, row["ancienne"], row["nouvelle"])
    enregistree = row.get("enregistree") if row else None
    if (mention_absente and email and enregistree
            and enregistree.strip().lower() != email.strip().lower()):
        from ..auth import adresse_annuaire
        adresse_annuaire.confirmer(sub, email)
    # Les DEUX effets de première inscription sont tentés, PUIS l'échec est rendu :
    # que l'un tombe ne dispense pas de l'autre, et l'erreur finale dit lesquels ont
    # manqué. Ils n'étaient ni journalisés ni remontés jusqu'au 2026-08-27 (sites B8
    # et B9 de `docs/silences-2026-08-27.md`) — un compte naissait alors à moitié, et
    # tout ce qui en dépendait échouait plus tard, ailleurs, sans cause remontable.
    manques: list = []
    if row and row.get("inserted") and email and not email_verified:
        # Une adresse que le jeton ne dit pas vérifiée ne désigne pas une invitation :
        # rien n'est accepté d'office, tout reste en attente (lien du mail, réclamation).
        logger.info("upsert_user: adresse non vérifiée par le jeton (sub=%s) — aucune "
                    "invitation ni aucun partage accepté d'office", sub)
    if row and row.get("inserted") and email and email_verified:
        # Réconciliation invitation↔signup : un invité d'org qui s'inscrit (par
        # n'importe quel chemin, pas seulement le lien /invite) voit son invitation
        # d'org en attente honorée par l'email VÉRIFIÉ (claim du jeton) → il rejoint
        # directement l'org au lieu de rester avec une invitation orpheline — si elle
        # relève de son tenant (`org_store.tenant_de_l_invitation`). Synchrone (une
        # fois, au 1er insert). Déjà fait quand la naissance a accepté une invitation
        # d'org ou de plateforme (`inscriptions.admettre`).
        try:
            from .. import org_store
            if admise is None or admise.get("resource_kind"):
                org_store.reconcile_signup_with_invitation(sub, email)
        except Exception:
            logger.error("upsert_user: invitation d'org NON honorée au signup "
                         "(sub=%s email=%s) — l'invité ne rejoint pas son org",
                         sub, email, exc_info=True)
            manques.append("reconcile_signup_with_invitation")
        # Les partages en attente d'UN objet (projet, tableau…) adressés à cette
        # adresse : l'accès à chaque objet, jamais une adhésion.
        try:
            from .. import partage_en_attente
            partage_en_attente.honorer_au_signup(sub, email)
        except Exception:
            logger.error("upsert_user: partages en attente NON honorés au signup "
                         "(sub=%s email=%s) — l'invité n'a pas ses objets", sub, email,
                         exc_info=True)
            manques.append("partage_en_attente")
    if row and row.get("inserted"):
        # Tout user a TOUJOURS une org maison. Si l'inscription ne l'a pas déjà
        # rattaché à une org (invitation d'org ci-dessus), on lui pose une org
        # ORDINAIRE (`ensure_home_org` — plus jamais d'org perso, 05/11/2026), et
        # SEULEMENT dans ce cas : un invité n'en reçoit pas à côté de celle qu'il vient
        # de rejoindre. Idempotent, hors gate email.
        try:
            from .. import org_store
            if not org_store.list_orgs_for_user(sub):
                org_store.ensure_home_org(sub, email=email, name=name)
        except Exception:
            logger.error("upsert_user: org maison NON créée (sub=%s email=%s) — "
                         "le compte naîtrait sans espace", sub, email, exc_info=True)
            manques.append("ensure_home_org")
    if manques:
        raise OnboardingIncomplet(sub, manques)
    # ⚠️ Le RAPPROCHEMENT d'identités a été retiré de ce chemin le 2026-09-03. Il
    # fusionnait à chaque login l'ancien compte de même email dans le nouveau
    # (`reconcile_tenant_migration`, toujours défini plus bas mais plus appelé par
    # aucun chemin servi). Trois raisons, dans cet ordre :
    #  - il ne servait plus : zéro rapprochement sur les 20 jours précédents ;
    #  - sa commande était réglée sur NOTRE émetteur, pas sur celui d'un tiers, donc
    #    il se déclenchait à CHAQUE connexion de CHACUN de nos comptes — et coûtait un
    #    `SELECT … WHERE lower(email)=…` sur `users` (aucun index ne le sert) en tête
    #    de chaque requête REST, sur le chemin qui a déjà gelé la production ;
    #  - il a ressuscité un compte supprimé, qui a ensuite servi 884 appels sous une
    #    identité morte.
    # Le DRAIN d'alias, lui, reste armé : c'est LUI qui empêche cette résurrection
    # (cf. `tenant_migration`). Les deux ne s'arrêtent pas ensemble — et surtout pas
    # dans cet ordre-là.
    # Le rapprochement reste possible en acte d'OPÉRATEUR : `migrate_sub(old, new,
    # operator_source=…)`, où « ces deux subs sont la même personne » est tranché hors
    # du code (ADR 0052 §6). Ce qui est retiré, c'est son déclenchement automatique.


def remplacer_adresse(sub: str, adresse: str) -> None:
    """Remplace l'adresse d'un compte EXISTANT par une adresse que l'annuaire garantit
    (`auth.adresse_annuaire`), et signale le remplacement comme `upsert_user`. Ne crée
    aucune ligne."""
    with _connect() as conn:
        row = conn.execute(
            "UPDATE users SET email = %(email)s, updated_at = NOW() FROM users AS avant "
            "WHERE users.sub = %(sub)s AND avant.sub = users.sub "
            "AND users.email IS DISTINCT FROM %(email)s "
            "RETURNING avant.email AS ancienne",
            {"sub": sub, "email": adresse}).fetchone()
    if row and row["ancienne"]:
        from ..auth import alerte_adresse_admin
        alerte_adresse_admin.signaler(sub, row["ancienne"], adresse)


@lecture_d_appel
def get_user(sub: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE sub = %s", (sub,)).fetchone()
        return dict(row) if row else None


_MAX_EMAILS_BY_SUBS = 200


def emails_by_subs(subs: list) -> dict:
    """`{sub: email}` pour un LOT de subs, en UNE requête.

    Sert les surfaces qui rendent « qui a fait ce geste » à partir d'un journal
    (`tool_calls.email` n'est pas peuplé à l'insert : le sink ne connaît que le
    `sub` du JWT). Résoudre à la LECTURE plutôt qu'à l'écriture vaut aussi pour
    les lignes déjà en base — aucun backfill — et garde le chemin chaud à zéro
    requête. Un sub inconnu (compte supprimé) est simplement absent. Lot borné."""
    wanted = [str(s) for s in dict.fromkeys(subs or []) if s][:_MAX_EMAILS_BY_SUBS]
    if not wanted:
        return {}
    with _connect() as conn:
        rows = conn.execute(
            "SELECT sub, email FROM users WHERE sub = ANY(%s)", (wanted,)
        ).fetchall()
        return {r["sub"]: r["email"] for r in rows if r.get("email")}


# --- Bascule de tenant Logto (B1, otomata#35) -------------------------------
# Tables d'APPARTENANCE `(scope_id, sub)` portant un `is_active` unique par sub
# (index partiel `*_one_active`) : elles ne peuvent PAS passer par l'UPDATE nu de
# `_SUB_COLUMNS` — cf. l'étape 2 bis de `migrate_sub`. Toute nouvelle table de ce
# genre s'ajoute ICI (garde-fou : `tests/test_migrate_sub_inventory.py`).
_MEMBERSHIP_TABLES = (("org_members", "org_id"), ("org_group_members", "group_id"))

# Tables dont la **clé primaire CONTIENT** une colonne de sub : l'`UPDATE` nu de
# `_SUB_COLUMNS` y lève `UniqueViolation` dès que les deux comptes portent la même
# ligne (même canal opéré, même prêt) — et cette exception fait échouer TOUT le merge,
# pas seulement cette table. Même patron que les appartenances : on jette la ligne de
# l'ancien (le canonique est le nouveau), puis on repointe.
#
# ⚠️ Ces quatre colonnes portent des données que personne ne peut recréer de mémoire :
# le canal de messagerie opéré et les prêts de compte (ADR 0044 §H / #55). Elles
# étaient **hors inventaire** — donc emportées par le `DELETE FROM users` de l'étape 4,
# en silence. Trouvées le 13/08 en dérivant les FK `ON DELETE CASCADE` du DDL plutôt
# qu'en relisant la liste (garde-fou `tests/test_migrate_sub_cascade.py`).
# `(table, colonne de sub, reste de la PK)`.
_PK_SUB_TABLES = (
    ("unipile_operated_accounts", "sub", ("provider",)),
    # Les comptes de messagerie hébergée : PK `(sub, org_id, provider, slot)` (et
    # `uq_unipile_accounts_slot`, son arbitre tant que la base a la PK d'avant). Les
    # deux comptes de la personne tiennent le même emplacement du même canal dans la
    # même org ⟹ celui du compte survivant reste, l'autre tombe — sinon l'UPDATE nu
    # lève et fait échouer TOUT le merge. Le compte Unipile de la ligne retirée n'est
    # pas supprimé chez le fournisseur : le relevé des sièges le montre orphelin.
    ("unipile_accounts", "sub", ("org_id", "provider", "slot")),
    # Un tableau ouvert à une personne À TRAVERS une app (`app_table_access`, PK
    # `(app_id, ns_id, principal_type, principal_id)`) : il suit la personne. Les deux
    # comptes tenant la même ligne ⟹ celle du survivant reste. `principal_id` mêle sub et
    # ids d'org/équipe, mais un sub n'est jamais un entier : seules les lignes user bougent.
    ("app_table_access", "principal_id", ("app_id", "ns_id", "principal_type")),
    # Le journal des lectures d'app (`app_reads`, PK `(app_id, day, ns_id, sub, access)`) :
    # les compteurs suivent le lecteur. Les deux comptes ayant lu le même tableau par la
    # même app le même jour ⟹ la ligne du survivant reste, ses compteurs seuls (ceux de
    # l'absorbé pour ce jour-là se perdent : un journal, pas une facture).
    ("app_reads", "sub", ("app_id", "day", "ns_id", "access")),
    # L'abonnement d'une personne (OTO-130) suit le compte fusionné : sa ligne porte
    # le `sandbox_id`, que le worker relit — le sandbox reste celui où elle s'est connectée.
    ("user_model_subscriptions", "sub", ("famille",)),
    # Ses PRÊTS au pool de ses orgs le suivent aussi : un prêt est un consentement, il
    # ne se redemande pas parce que le compte a changé d'identifiant.
    ("user_model_subscription_loans", "sub", ("famille", "org_id")),
    # Et les orgs où il sert : même raison, c'est un choix de la personne.
    ("user_model_subscription_orgs", "sub", ("famille", "org_id")),
    ("connector_account_grants", "owner_sub", ("provider", "grantee_sub")),
    ("connector_account_grants", "grantee_sub", ("owner_sub", "provider")),
    # Le même prêt, cible GROUPE (oto#40) : `owner_sub` entre dans la PK
    # `(owner_sub, provider, grantee_group_id)` — l'UPDATE nu de `_SUB_COLUMNS` y
    # lèverait `UniqueViolation`, et donc ferait échouer TOUT le merge, dès que les
    # deux comptes de la personne ont prêté le même canal au même groupe (le cas
    # n'est pas tordu : c'est le même geste, refait après la bascule). Sans ce
    # pré-traitement, la ligne partait en CASCADE avec l'ancien compte à l'étape 4 :
    # le groupe perdait l'accès en silence, et le propriétaire fusionné n'avait plus
    # aucune trace de ce qu'il avait prêté — un partage d'équipe ne se re-consent pas
    # de mémoire.
    ("connector_account_group_grants", "owner_sub",
     ("provider", "grantee_group_id")),
    # Dossier du 23/08 (les colonnes à sub que le merge ABANDONNAIT — cf. le tripwire
    # `test_migrate_sub_sub_bearing_columns_are_triaged`) :
    # - l'acceptation CGU suit la personne : sans repointage, le compte fusionné se
    #   voyait redemander des CGU déjà acceptées. Les deux comptes ont accepté ⟹ en
    #   doublon on garde la ligne du canonique (l'acceptation la plus fraîche).
    #   ⚠️ Ceci est la PROJECTION (#487) : elle garde sa PK `(sub, doc_slug)`, donc
    #   son patron ne change pas. Le JOURNAL, lui, n'a aucune unicité et se repointe
    #   nu — cf. `legal_acceptance_events` dans `_SUB_COLUMNS`.
    ("legal_acceptances", "sub", ("doc_slug",)),
    # - une option offerte (comp) cessait de s'appliquer au compte fusionné — le
    #   symptôme nommé par la carte CLAUDE.md. `entity_id` mélange org_id numérique
    #   et sub : même argument de non-collision.
    ("option_comps", "entity_id", ("entity_type", "option")),
    # - le rôle d'admin de tenant (L-clés PR 2) : PK (slug, sub) ⟹ jeter la ligne de
    #   l'ancien si le canonique l'a déjà, repointer sinon. Une bascule reste bornée à
    #   UN MÊME tenant (R3), donc le rôle garde son slug.
    ("tenant_admins", "sub", ("slug",)),
    # Le refus de recevoir nos relances : PK = `sub` SEUL (reste de PK vide).
    # Un UPDATE nu lèverait `UniqueViolation` — et ferait échouer TOUT le merge —
    # dès que les deux comptes de la personne se sont désinscrits. Le refus suit
    # la personne : ne pas le repointer la ré-abonnerait en silence à la fusion,
    # ce qui est exactement ce qu'un opt-out interdit.
    ("outreach_optouts", "sub", ()),
    # Le refus de recevoir le digest de signaux (oto#150, 15/09/2026) — même
    # raison, même forme (PK `sub` seul) que `outreach_optouts` juste au-dessus,
    # et trouvé par la même garde qu'elle avait fermée : la colonne porte
    # `ON DELETE CASCADE` vers `users(sub)`, donc sans repointage la ligne
    # disparaissait en silence à l'étape 4 (`DELETE FROM users`) — une personne
    # désinscrite se serait remise à recevoir des digests après une fusion de
    # compte, sans erreur, sans trace. Un opt-out qui ne survit pas à une
    # migration de compte est exactement le tort que ce lot existe pour fermer.
    ("signal_digest_optouts", "sub", ()),
    # Le refus du résumé des LECTEURS d'une procédure partagée — même forme et même
    # raison que les deux refus au-dessus : il suit la personne.
    ("process_readers_digest_optouts", "sub", ()),
    # Le refus de recevoir par courriel les alertes de ses agents — même forme, même
    # raison : il suit la personne.
    ("agent_alert_email_optouts", "sub", ()),
    # Le LECTEUR d'une procédure partagée par lien : PK `(share_id, reader_sub)`. Les
    # deux comptes de la personne ont lu le même lien ⟹ on garde la ligne du canonique.
    ("process_share_readers", "reader_sub", ("share_id",)),
)

# Colonnes de sub sous un INDEX UNIQUE qui n'est PAS la clé primaire — partiel ou
# non. Troisième famille, et elle existe parce que les deux premières répondent à des
# questions différentes : `_PK_SUB_TABLES` dédoublonne sur la PK (garde-fou
# `test_pk_sub_tables_reste_matches_the_real_primary_key`, qui refuse à juste titre
# une entrée dont la PK ne porte pas le sub), et `_SUB_COLUMNS` fait un UPDATE nu qui
# lèverait `UniqueViolation` ici. Y ranger une table par défaut d'un meilleur bac,
# c'était se tromper deux fois : le DELETE de l'étape 2 ter aurait supprimé TROP (il
# aurait pris `kind` pour une colonne de clé et jeté un essai en croyant dédupliquer
# un envoi).
#
# `(table, colonne de sub, AUTRES colonnes de l'index, prédicat partiel ou None)`.
# Le prédicat est un GABARIT : `{a}` reçoit l'alias de la ligne examinée, pour que la
# même chaîne serve les deux côtés du DELETE.
#
# ⚠️ Chaque entrée DOIT s'accompagner de son `(table, colonne)` dans `_SUB_COLUMNS` :
# cette liste ne fait que RETIRER la ligne en trop, c'est l'UPDATE nu qui repointe.
# Sans le doublon, on supprimerait sans jamais repointer — garde-fou
# `test_migrate_sub_unique_index.py`.
_UNIQUE_INDEX_SUB_TABLES = (
    # Les relances déjà reçues : `idx_outreach_once` = `(campaign, sub) WHERE
    # kind='send'`. Une trace d'envoi SUIT la personne — la FK est en CASCADE, donc
    # ne pas la repointer ne la « conserve » pas, elle la supprime à l'étape 4 : le
    # compte fusionné ressortirait « jamais relancé » et recevrait une seconde fois
    # le même mail, ce que la campagne promet d'éviter. Les lignes `kind='test'` ne
    # sont sous aucune unicité et suivent toutes, sans dédoublonnage.
    ("outreach_sends", "sub", ("campaign",), "{a}.kind = 'send'"),
    # Les droits déclarés d'une PERSONNE dans une org (#1066) : unicité
    # `org_entitlements_une_ligne` = `(org_id, sub, right_key, source)`. Un droit suit la
    # personne ; si les deux comptes portent la même ligne, celle du compte survivant
    # reste (le producteur la repose de toute façon à sa prochaine réconciliation).
    # `org_id` est NULL pour une ligne de la personne partout : l'unicité étant NULLS NOT
    # DISTINCT, la comparaison du dédoublonnage l'est aussi (`IS NOT DISTINCT FROM`).
    ("org_entitlements", "sub", ("org_id", "right_key", "source"), None),
    # Les demandes d'accès EN ATTENTE : `uq_access_requests_en_attente` =
    # `(org_id, requester_sub, kind, cle_cible) WHERE status = 'pending'`. Les deux
    # comptes ont demandé la même chose DANS LA MÊME ORG ⟹ celle du compte survivant
    # reste, l'autre tombe (une demande en attente n'accorde rien ; la personne en garde
    # une). La même demande dans deux orgs n'est pas un doublon : les deux restent.
    ("access_requests", "requester_sub", ("org_id", "kind", "cle_cible"),
     "{a}.status = 'pending'"),
    # Les règles d'accès des comptes (#1499) : une règle par (compte, sujet),
    # `connector_account_rules_instance_subject_key` NULLS NOT DISTINCT. Les deux
    # comptes de la personne nommés sur le même compte ⟹ la règle du survivant reste.
    ("connector_account_rules", "subject_user",
     ("instance_id", "subject_group", "subject_org"), None),
    # Les favoris PERSONNELS d'un membre (`org_favorites_une_ligne`, NULLS NOT DISTINCT) :
    # les deux comptes ont épinglé le même objet dans la même org ⟹ une ligne reste, à la
    # date la plus ancienne des deux (posée juste avant le retrait, étape 2 quinquies).
    ("org_favorites", "owner_sub", ("org_id", "kind", "ref_id"), None),
)

# Colonnes JSONB qui NOMMENT une personne (`user:<sub>`) et la SUIVENT à la fusion :
# étape 3 quater de `repointer_patrimoine` — `credentials_store.suivre_les_prets_recus`
# (prêts, #1251) et `credentials_store.suivre_les_accords_recus` (accords et refus d'une
# clé plateforme, #1258 : `share_down`, et dans `meta` les seules clés `share_denied` et
# `rate_limit_by`). Hors AAD du coffre, donc un UPDATE suffit. Toute colonne JSONB du
# DDL est triée — ici, ou dans l'allowlist motivée du garde-fou
# `test_migrate_sub_inventory.py::test_toute_colonne_jsonb_est_triee_pour_la_fusion`.
_JSONB_SUB_COLUMNS = (
    ("connector_credentials", "share_side"),
    ("connector_credentials", "share_services"),
    ("connector_credentials", "share_down"),
    ("connector_credentials", "meta"),
)

# Inventaire des colonnes keyed-by-sub à repointer (issue oto-backend#56). Plain
# UPDATE : le nouveau sub est frais → aucun conflit de PK, SAUF user_account_profile
# (PK sub), les appartenances ci-dessus et connector_credentials (coffre user),
# traités à part.
_SUB_COLUMNS = [
    # ⚠️ Chaque entrée DOIT exister en DB : la boucle fait des UPDATE nus dans UNE
    # transaction — une table absente fait échouer TOUT le merge (vécu : `user_grants`,
    # droppée par 0044 §F mais restée listée → migrate_sub cassé jusqu'au nettoyage
    # Phase H B1 du 10/07, qui a aussi sorti les reliques datastore `user_datastores.sub`
    # et `datastore_shares` : colonnes mortes, plus rien ne les lit, DROP en B2).
    # données de l'user
    ("apify_runs", "sub"),
    ("travaux_lances", "sub"),
    ("higgsfield_jobs", "sub"),
    ("usage", "sub"), ("tool_calls", "sub"), ("usage_signals", "sub"),
    # Les totaux du journal par jour (#1147) suivent le journal : sans unicité (un
    # total en double s'additionne juste), UPDATE nu — sinon le compte fusionné
    # compterait deux personnes dans les comptes actifs et l'adoption.
    ("journal_totaux_jour", "sub"),
    ("usage_signal_occurrences", "sub"),
    ("user_disabled_tools", "sub"), ("user_enabled_tools", "sub"),
    ("org_members", "sub"), ("org_group_members", "sub"),
    # Le journal des entrées/sorties d'org (oto#145) suit la personne et celui qui a
    # agi : sans index unique, un UPDATE nu suffit ; laissé en place, l'historique
    # désignerait un compte disparu.
    ("org_member_events", "sub"), ("org_member_events", "actor_sub"),
    ("user_api_tokens", "sub"), ("unipile_accounts", "sub"), ("unipile_pending", "sub"),
    # Qui a RÉVOQUÉ un jeton (#523) : la trace suit le compte qui a coupé. Qui a ÉMIS
    # une clé d'org, et le compte de service de l'org (#1188) : idem.
    ("user_api_tokens", "revoked_by"), ("user_api_tokens", "created_by"),
    ("org_service_accounts", "created_by"),
    # Le PROPRIÉTAIRE d'un canal opéré : hors PK `(sub, provider)`, donc UPDATE nu
    # (le TITULAIRE, lui, est en PK → `_PK_SUB_TABLES`).
    ("unipile_operated_accounts", "owner_sub"),
    # Le TITULAIRE d'un compte LinkedIn sous ses limites d'envoi et son compte glissant :
    # hors PK (clé = le compte Unipile), UPDATE nu — ses limites le suivent.
    ("unipile_sending_limits", "sub"), ("unipile_sending_log", "sub"),
    # ressources possédées + grants (ère ownership 0030/0042/0048 — ajoutées Phase H B1 :
    # l'inventaire n'avait jamais suivi, une bascule de tenant orphelinait les ressources
    # user-owned et les grants nominatifs). `owner_id`/`principal_id` mélangent sub et
    # ids numériques d'org/groupe : un sub Logto n'est jamais un entier → l'UPDATE nu
    # `col=old_sub` ne peut toucher que les lignes user.
    ("user_datastores", "owner_id"), ("projects", "owner_id"),
    # Une app possédée par une personne (kind `app`, `owner_type='user'`) : même règle.
    ("apps", "owner_id"),
    ("resource_grants", "principal_id"), ("resource_grants", "granted_by"),
    # Les couches de contexte d'une personne (sa note, ses guides perso) : des NŒUDS
    # depuis le lot M1. (La table `guides` a quitté cet inventaire le 23/09/2026 avec
    # le reste du code qui la touchait, oto#239 — la repointer revenait à écrire dans
    # une table morte, et l'y laisser aurait fait échouer un merge de comptes après
    # son DROP.)
    ("nodes", "owner_id"),
    # Les VERSIONS gardées de ces couches suivent la même clé naturelle (owner_type,
    # owner_id, slug) : sans repointage, l'historique de la note d'une personne
    # resterait sous son ancien sub. `edited_by` : qui a remplacé une version —
    # signature d'auteur, hors PK, indexée, UPDATE nu.
    ("guide_revisions", "owner_id"), ("guide_revisions", "edited_by"),
    # Les fonctions personnelles (ADR 0073) suivent la personne, comme ses projets.
    # ⚠️ `functions` porte UNIQUE (owner_type, owner_id, slug) : si les deux comptes ont
    # chacun une fonction PERSONNELLE du même slug, l'UPDATE lève et le merge échoue EN
    # ENTIER — bruyamment, sans rien perdre. Cas jugé improbable (une fonction se crée
    # d'abord au palier org) ; il se résout en renommant l'une des deux avant de rejouer.
    ("functions", "owner_id"),
    # Les recettes personnelles suivent la personne, comme ses fonctions — même
    # risque d'unicité (owner_type, owner_id, slug), même issue bruyante.
    ("recipes", "owner_id"),
    # L'identité qu'un travail programmé PORTE — celle au nom de laquelle l'agent
    # agira (chantier agents autonomes, 02/09). Elle se repointe pour la même
    # raison que le reste : un travail `pending` doit s'exécuter au nom de la
    # PERSONNE, qui existe toujours sous son nouveau compte.
    # ⚠️ Et ne pas repointer ne conserverait RIEN : il n'y a pas de clé étrangère
    # entre un travail et son porteur, donc la ligne survivrait en désignant un
    # compte disparu. On ne préserverait pas une trace historique, on
    # fabriquerait un pointeur mort — et l'agent s'arrêterait en disant que
    # l'identité n'est plus valide, alors qu'elle l'est, sous un autre nom.
    # Hors PK (`runner_jobs` a `id` pour clé) : UPDATE nu, pas de `_PK_SUB_TABLES`.
    ("runner_jobs", "sub"),
    # Même raison que `runner_jobs.sub` juste au-dessus : l'identité au nom de
    # laquelle le worker de transcription écrira la page (ADR 0074, #674). Hors PK
    # (`transcription_jobs` a `id`), aucune FK vers `users` : sans repointage, le
    # travail terminé écrirait sous un compte disparu — ou, en cours, échouerait au
    # droit d'écriture pour un compte qui n'a jamais cessé d'exister, seulement
    # changé de nom.
    ("transcription_jobs", "sub"),
    # Même raison encore : l'identité sous laquelle `jev_jobs_worker` joue chaque
    # tranche d'un `jev_rows(background=true)` (droit d'écriture, clé, appartenance).
    # Hors PK (`id`), aucune FK : non repointé, un travail en cours s'arrêterait
    # (« plus membre ») pour un compte qui a seulement changé de nom.
    ("jev_jobs", "sub"),
    # Qui a commandé un reveal de téléphone Apollo (`apollo_receiver.py`). Hors PK
    # (`token_hash`), sans FK ni unicité sur `sub` : UPDATE nu. Non repointée, une
    # commande en attente appartiendrait à un compte disparu pendant ses trente jours.
    ("apollo_phone_reveals", "sub"),
    # Qui a publié le lien d'une procédure : le résumé quotidien des lecteurs lui est
    # adressé. Hors PK, sans unicité : UPDATE nu.
    ("process_shares", "created_by"),
    # Qui a écrit un commentaire de procédure : une signature d'auteur (`mine`, le droit
    # de retirer le sien), hors PK, indexée, UPDATE nu.
    ("procedure_comments", "auteur_sub"),
    # Qui a accepté ou refusé une suggestion de commentaire : une signature, hors PK,
    # sans unicité : UPDATE nu (de même sur `doc_comments`, plus bas).
    ("procedure_comments", "resolved_by"),
    # l'HISTORIQUE de la personne (dossier du 23/08 — ces lignes survivaient au merge
    # rattachées à un identifiant mort, donc invisibles au compte fusionné : déroulés
    # et activité perdus de vue, déclencheurs orphelins) :
    ("runs", "sub"), ("project_activity", "sub"), ("runner_triggers", "sub"),
    # `runner_triggers.updated_by` = l'AUTEUR de la dernière retouche d'un agent,
    # colonne d'auteur hors PK, sans FK ni unicité : UPDATE nu. Non repointée, le
    # propriétaire lirait « modifié par » un compte disparu.
    ("runner_triggers", "updated_by"),
    # `runner_fleets.sub` = qui a DÉCLARÉ le passage (R4). Même raison que les
    # déclencheurs : une flotte rattachée à un identifiant mort devient invisible au
    # compte fusionné, et son auteur n'est plus lisible dans l'audit d'un passage.
    ("runner_fleets", "sub"),
    # `runner_trigger_links.created_by` = qui a POSÉ un lien entre agents — colonne
    # d'AUTEUR, hors PK et sans FK : relue par l'écran des liens, elle suit la personne.
    ("runner_trigger_links", "created_by"),
    # `org_favorites.added_by` = qui a ÉPINGLÉ un favori de l'org — colonne d'AUTEUR, hors
    # de l'unicité et sans FK : la liste des favoris la sert, elle suit la personne.
    ("org_favorites", "added_by"),
    # `org_favorites.owner_sub` = le PROPRIÉTAIRE d'un favori personnel : sous l'unicité
    # `org_favorites_une_ligne`, dédoublonné d'abord (`_UNIQUE_INDEX_SUB_TABLES`, étape
    # 2 quinquies, qui garde la date la plus ancienne), puis repointé ici.
    ("org_favorites", "owner_sub"),
    # `api_apps.created_by` / `updated_by` = qui a créé une application de Custom API, et
    # qui l'a retouchée en dernier — colonnes d'AUTEUR, hors de l'unicité et sans FK :
    # UPDATE nu, elles suivent la personne.
    ("api_apps", "created_by"), ("api_apps", "updated_by"),
    ("tool_calls", "effective_sub"),
    # Le JOURNAL des acceptations légales (#487) — la source de vérité du gate, donc
    # ce qui décide si le compte fusionné se voit redemander ses CGU. Aucune unicité :
    # un UPDATE nu est à la fois suffisant et le seul geste CORRECT ici — dédupliquer
    # SUPPRIMERAIT des preuves de consentement pour cause de doublon, alors que deux
    # acceptations du même document par deux comptes de la même personne sont deux
    # faits distincts, tous deux vrais.
    ("legal_acceptance_events", "sub"),
    # attribution (soft)
    ("projects", "created_by"),
    # Qui a créé une fonction, proposé ou jugé une de ses versions (ADR 0073).
    ("functions", "created_by"), ("function_versions", "proposed_by"),
    ("function_versions", "decided_by"),
    # Qui a créé une recette, proposé ou jugé une de ses versions.
    ("recipes", "created_by"), ("recipe_versions", "proposed_by"),
    ("recipe_versions", "decided_by"),
    ("orgs", "created_by"),
    ("org_invitations", "invited_by"), ("org_invitations", "accepted_sub"),
    # Qui a REFUSÉ l'invitation (#654) : même nature qu'`accepted_sub`, donc même
    # repointage — la trace du refus pointerait sinon un compte mort, et l'idempotence
    # du refus (« déjà refusée par toi ») cesserait de reconnaître la personne.
    ("org_invitations", "declined_sub"),
    ("org_groups", "created_by"), ("org_instructions", "set_by"),
    # ⚠️ La bibliothèque est le SEUL endroit du code qui nomme encore sa table plutôt
    # que sa vue `guide_library` (#519 lot B4), et c'est délibéré : cet inventaire est
    # vérifié CONTRE LE DDL (`test_migrate_sub_inventory`), où une vue n'apparaît pas.
    # Y mettre la vue rendrait le garde-fou aveugle à une entrée réellement morte —
    # or c'est lui qui empêche `migrate_sub` d'échouer en entier sur une table
    # disparue. Cette ligne suit la table au lot D (#526).
    ("org_instruction_revisions", "set_by"), ("doctrine_library", "published_by"),
    # attribution (soft), dossier du 23/08 — qui a écrit/résolu/accordé quoi. Sans
    # repointage ces signatures pointaient un compte supprimé (affichage « inconnu »
    # au mieux, jointure vide au pire). `set_by` du coffre est HORS AAD (`_aad` =
    # entity/connector/account) : le repointer ne rend rien indéchiffrable.
    ("usage_signals", "resolved_by"), ("docs", "created_by"),
    ("project_files", "created_by"),
    ("doc_change_requests", "requested_by"), ("doc_change_requests", "resolved_by"),
    # Le RESPONSABLE d'une page ou d'une procédure (`db/responsables.py`) : la personne à
    # qui s'adresser. La fusion donne un nouvel identifiant à la MÊME personne — elle
    # reste responsable de ce qu'on lui avait confié.
    ("docs", "owner_sub"), ("org_instructions", "owner_sub"),
    ("scheduled_emails", "created_by"), ("connector_credentials", "set_by"),
    ("connector_account_grants", "granted_by"),
    # Le pendant GROUPE (oto#40). Colonne d'AUTEUR, hors PK et SANS FK : elle
    # survit donc au `DELETE FROM users` de l'étape 4 en désignant une ligne `users`
    # qui n'existe plus. Ne pas la repointer ne CONSERVE pas la trace — ça la rend
    # illisible (jointure vide, « inconnu » à l'affichage). Et le merge ne change
    # pas d'auteur : il donne un nouvel identifiant à la MÊME personne (borné à un
    # tenant, ADR 0052 §6). Sur ce chemin l'auteur EST le propriétaire
    # (`granted_by=ctx.sub`, le même sub qu'`owner_sub`) : repointer l'un sans
    # l'autre ferait dire à la ligne « accordé par un identifiant mort de celui qui
    # la possède ». L'identifiant d'origine reste retrouvable par `sub_aliases`.
    ("connector_account_group_grants", "granted_by"),
    ("option_comps", "granted_by"), ("grants", "created_by"),
    # Qui a posé un droit déclaré (ADR 0070 §7) : colonne d'AUTEUR, hors PK et sans FK.
    # L'UPDATE nu ne touche que les lignes signées par l'ancien compte ; une étiquette
    # de producteur (qui n'est pas un sub) reste telle quelle.
    ("org_entitlements", "granted_by"),
    # La PORTÉE personne d'un droit déclaré (#1066) : sous index unique, dédoublonnée
    # d'abord par `_UNIQUE_INDEX_SUB_TABLES`, puis repointée ici.
    ("org_entitlements", "sub"),
    # Qui a déclaré un abonnement réglé hors plateforme — colonne d'AUTEUR, sans FK.
    ("billing_contracts", "granted_by"),
    # Qui a posé une surcharge de propriété de connecteur (L6 pièce 2 c2). Colonne
    # d'AUTEUR, pas d'identité : un UPDATE nu suffit, comme pour les voisines.
    ("connector_settings", "set_by"),
    # Qui a déclaré un admin de tenant (L-clés PR 2) — colonne d'auteur.
    ("tenant_admins", "granted_by"),
    # Qui a réglé le plafond des abonnements d'une org — colonne d'AUTEUR, sans FK.
    ("org_model_subscription_limits", "updated_by"),
    # Qui a réglé le MODE (personnel / pool) d'une org — colonne d'AUTEUR, sans FK.
    ("org_model_subscription_modes", "updated_by"),
    # Qui a ouvert ou fermé le repli sur la clé de PLATEFORME (19/11/2026) — même
    # nature : une signature d'admin, sans FK.
    ("org_model_subscription_modes", "repli_cle_plateforme_by"),
    # Qui a choisi QUAND l'abonnement se replie (22/11/2026) — même nature.
    ("org_model_subscription_modes", "repli_quand_by"),
    # Qui a choisi les MODÈLES de repli (22/12/2026) — même nature.
    ("org_model_subscription_modes", "repli_modeles_by"),
    # Les relances reçues, et qui les a déclenchées. Le TITULAIRE (`sub`) est sous
    # index unique partiel : l'UPDATE nu ci-dessous ne suffit pas seul, il est
    # précédé du retrait de l'étape 2 quinquies (`_UNIQUE_INDEX_SUB_TABLES`).
    ("outreach_sends", "sub"), ("outreach_sends", "sent_by"),
    # Qui a mis un compte en pause — colonne d'AUTEUR sur `users` elle-même, hors PK
    # (la PK est `sub`). Sans FK : la ligne survivrait au `DELETE` de l'étape 4 en
    # désignant un identifiant disparu, donc la signature ne deviendrait pas
    # historique, elle deviendrait illisible. L'étape 3 tourne AVANT ce DELETE.
    ("users", "suspended_by"),
    # Qui a suspendu une ORG (`org_suspension`) — même nature : une signature
    # d'auteur, repointée vers le compte qui survit à la fusion.
    ("orgs", "suspended_by"),
    # Qui a désactivé un TENANT (oto-backend#1165) — même nature, signature d'auteur.
    ("tenants", "disabled_by"),
    # Dossier du 29/09 (#439) — neuf colonnes à sub que la garde d'inventaire ne VOYAIT
    # pas : sa famille de noms (`created_by`, `set_by`…) ignorait `updated_by`,
    # `edited_by`, `disabled_by` et tout `*_sub` qui n'était pas dans sa liste. Elle
    # attrape désormais toute la forme (`*sub`, `*_by`), et chacune est triée ici :
    # - attribution (soft) — qui a édité un document, une révision, les instructions
    #   de plateforme, qui a masqué un outil pour son org ou son équipe. Hors PK
    #   (PK `(org_id|group_id, tool_name)` pour les masquages), sans FK ni unicité :
    #   UPDATE nu. Laissées, elles désignaient un compte disparu (« inconnu ») ;
    ("docs", "updated_by"), ("docs", "verified_by"), ("doc_revisions", "edited_by"),
    ("apps", "created_by"), ("apps", "updated_by"), ("app_revisions", "edited_by"),
    ("app_revisions", "author"),
    # l'auteur du brouillon d'une app : il borne son aperçu, il suit la personne.
    ("apps", "draft_by"),
    # la personne dont l'app PRÊTE l'accès (`op=act_as`) : ses droits, ils la suivent —
    # laissée, l'app ne prêterait plus rien (l'ancien compte n'est membre de rien).
    ("apps", "acts_as"),
    # qui a écrit l'app ou son brouillon sans en être l'auteur : le journal suit la personne.
    ("apps", "edited_by"), ("apps", "draft_edited_by"),
    # qui a écrit le manifeste et le HTML (`db/app_ecrivains.py`) : pareil.
    ("apps", "manifest_by"), ("apps", "html_by"),
    ("apps", "draft_manifest_by"), ("apps", "draft_html_by"),
    ("app_revisions", "manifest_by"), ("app_revisions", "html_by"),
    # à qui un consentement de geste d'app a été donné — c'est aussi le journal des
    # gestes d'app : il suit la personne. Un consentement non brûlé ne vaut que deux
    # minutes ; repointé, il ne gêne rien (aucune unicité sur `sub`).
    ("app_consents", "sub"),
    # qui a rangé une app dans un projet : attribution, hors PK, UPDATE nu.
    ("app_projects", "filed_by"),
    # qui a déposé un fichier dans une app : c'est aussi qui le LIT (lui seul, et ses
    # runs) — il suit la personne, sinon ses fichiers lui deviendraient illisibles.
    ("app_files", "sub"),
    # à qui était un objet qui attend son effacement : attribution, hors PK, UPDATE nu.
    ("objets_a_retirer", "sub"),
    # qui a joint un fichier à une ligne : attribution (`mine`), hors PK, UPDATE nu.
    ("app_row_files", "uploaded_by"),
    # qui l'avait joint, et qui l'a retiré : la trace suit la personne (l'effacement de son
    # compte, lui, vide la colonne : `ON DELETE SET NULL`).
    ("app_row_file_deletions", "uploaded_by"), ("app_row_file_deletions", "deleted_by"),
    # qui a ouvert un tableau à travers une app : attribution, hors PK, UPDATE nu.
    ("app_table_access", "granted_by"),
    # - qui a écrit un commentaire de ligne : une signature d'auteur (`mine`, le droit
    #   de retirer le sien se lisent par elle), hors PK, indexée, UPDATE nu.
    ("datastore_row_comments", "auteur_sub"),
    # - qui a créé un formulaire public ou un de ses liens : attribution, hors PK,
    #   indexée, UPDATE nu (le formulaire est à l'org, pas à son créateur).
    ("datastore_forms", "created_by"), ("datastore_form_links", "created_by"),
    # - qui a écrit un commentaire de page : même signature, même UPDATE nu.
    ("doc_comments", "auteur_sub"),
    ("doc_comments", "resolved_by"),
    # - qui a ouvert un tableau à un service écrivain : une signature, hors PK,
    #   sans unicité, UPDATE nu.
    ("datastore_service_writers", "granted_by"),
    # - qui a demandé un accès, et qui l'a décidé : des signatures (la boîte « envoyées »
    #   se lit par la première), hors PK, indexées. Le demandeur est sous index unique
    #   partiel : dédoublonné d'abord par `_UNIQUE_INDEX_SUB_TABLES`, puis repointé ici.
    ("access_requests", "requester_sub"), ("access_requests", "decided_by"),
    ("platform_instructions", "updated_by"),
    ("org_disabled_tools", "disabled_by"), ("group_disabled_tools", "disabled_by"),
    # - le journal : la CIBLE d'un « voir en tant que » est une personne, et la
    #   lentille de son compte la cherche sous son sub canonique ;
    ("tool_calls", "view_as_sub"),
    # - les relevés d'alerte (clé disparue, portée élargie) : l'acteur et le
    #   propriétaire lésé sont des personnes, et « que s'est-il passé pour CETTE
    #   personne » se lit par son sub (`idx_portee_proprietaire`).
    ("credential_disparitions", "acteur_sub"),
    ("portee_elargissements", "acteur_sub"), ("portee_elargissements", "proprietaire_sub"),
    # - le journal des prêts : qui a prêté ou repris est une personne, comme l'acteur
    #   des relevés ci-dessus (l'adresse de la ligne prêtée suit, elle, le rechiffrement).
    ("connector_loan_events", "actor_sub"),
    # Les RÈGLES d'accès des comptes (#1499) : le sujet nommé suit la personne (son
    # doublon est retiré d'abord, `_UNIQUE_INDEX_SUB_TABLES`), l'auteur aussi ; et
    # l'auteur d'un geste du journal des partages, comme celui des prêts. Le SUJET d'un
    # événement du journal (`subject_id`) garde la personne telle qu'elle a été nommée.
    ("connector_account_rules", "subject_user"),
    ("connector_account_rules", "created_by"),
    ("connector_account_share_events", "actor_sub"),
]


# Le DRAIN (la LECTURE de `sub_aliases`) vit dans son propre module depuis le
# 2026-09-03 : il ne faisait qu'UN saut alors que la table porte des CHAÎNES, et le
# corriger demande une récursion bornée et protégée du cycle — trop de matière pour
# rester une note en marge du merge. `migrate_sub` ci-dessous reste le seul ÉCRIVAIN
# de la table ; `sub_aliases.resolve_sub` en est le seul lecteur servi. Ré-exporté ici
# pour que la surface plate `db.resolve_sub` ne bouge pas.
from .sub_aliases import AliasNonResolvable, resolve_sub  # noqa: E402,F401


_ROLE_RANK = {"member": 0, "admin": 1, "super_admin": 2}


def _stronger_role(a: Optional[str], b: Optional[str]) -> str:
    """Le plus haut des deux rôles (une fusion n'enlève pas un privilège)."""
    ra, rb = _ROLE_RANK.get(a or "member", 0), _ROLE_RANK.get(b or "member", 0)
    return (a if ra >= rb else b) or "member"


def repointer_patrimoine(conn, old_sub: str, new_sub: str, *,
                         sauf: frozenset = frozenset()) -> dict:
    """Repointe TOUT ce qui porte `old_sub` vers `new_sub` — étapes 2 à 3 quater de
    `migrate_sub`, dans la transaction de l'appelant. Rend le bilan du coffre.

    Sortie de `migrate_sub` pour avoir DEUX appelants et une seule écriture
    (oto-backend#439) : la fusion elle-même, et la reprise des RÉSIDUS d'une fusion
    passée (`scripts/repointer_residus_alias.py`) — des lignes écrites sous l'ancien
    identifiant APRÈS la bascule (journal REST attribué au sub revendiqué, avant que
    l'authentification ne publie le porteur résolu) ou abandonnées par elle (clés
    personnelles, que la fusion ne rechiffrait pas). Rejouer ce repointage sur un
    ancien identifiant sans ligne `users` est sans effet sur ce qui a déjà suivi :
    chaque étape ne touche que les lignes qui le portent encore. Ne touche ni
    `users` (rôle, suppression) ni `sub_aliases` : c'est le métier de la fusion.

    `sauf` : des `(table, colonne)` de `_SUB_COLUMNS` que l'appelant repointe LUI-MÊME,
    hors de cette transaction — la reprise des résidus les traite par lots bornés sur
    la clé primaire, parce qu'un `UPDATE … WHERE col = …` sans index sur `col` balaie
    la table entière (constaté le 30/09 : `statement_timeout` sur la reprise, #439).
    Une entrée hors de l'inventaire LÈVE : un « sauf » qui n'exclut rien serait une
    colonne crue traitée et jamais touchée."""
    inconnues = set(sauf) - set(_SUB_COLUMNS)
    if inconnues:
        raise ValueError(f"repointer_patrimoine: `sauf` hors de _SUB_COLUMNS : {sorted(inconnues)}")
    # Le journal (`tool_calls`) est de l'inventaire : ses lignes ne se réécrivent pas pendant
    # qu'on les archive. En tête : un refus (`ArchivageEnCours`) ne laisse rien d'entamé.
    ecarter_l_archivage(conn)
    # 2. user_account_profile (PK sub) : retirer le frais du new PUIS repointer
    #    l'ancien (garde l'historique). DELETE d'abord → pas de conflit PK.
    #    (La NOTE de l'user suit désormais par `("nodes", "owner_id")` dans
    #    `_SUB_COLUMNS` — elle a quitté `user_agent_readme` avec l'ADR 0042, puis
    #    la table `guides` avec le lot M1.)
    #    ⚠️ SEULEMENT si l'ancien en porte un : sans lui, le DELETE effaçait le
    #    profil du canonique pour rien — sans conséquence tant que le canonique était
    #    un stub frais, destructeur dès qu'on rejoue ce repointage sur des RÉSIDUS
    #    (`scripts/repointer_residus_alias.py`, #439), où le canonique est établi.
    if conn.execute("SELECT 1 FROM user_account_profile WHERE sub=%s",
                    (old_sub,)).fetchone():
        conn.execute("DELETE FROM user_account_profile WHERE sub=%s", (new_sub,))
        conn.execute("UPDATE user_account_profile SET sub=%s WHERE sub=%s",
                     (new_sub, old_sub))
    # 2 bis. APPARTENANCES (org_members / org_group_members) : elles ne se repointent
    #    pas en bloc, à cause de DEUX invariants que l'`UPDATE … SET sub=` de l'étape 3
    #    violerait. Vécu prod 2026-07-28 (un user à 2 comptes) : merge en échec
    #    à CHAQUE requête de l'user, donc jamais fusionné + un round-trip Logto et un
    #    traceback par appel.
    #    (a) PK (org_id, sub) : si les deux comptes sont dans la MÊME org, repointer
    #        crée un doublon → on garde la ligne du compte canonique (le new, dont le
    #        rôle vient d'être fusionné au plus fort) et on jette celle de l'ancien.
    #    (b) index partiel `*_one_active` (≤ 1 appartenance ACTIVE par sub) : l'ancien
    #        apporte SA ligne active → deux actives après repointage. Le contexte
    #        courant appartient au compte canonique : les appartenances reprises
    #        arrivent INACTIVES (elles restent accessibles via `oto_use_org`).
    #        ⚠️ Désactivation CONDITIONNELLE : si le new n'a AUCUNE active (stub frais),
    #        celle de l'ancien est la seule → la garder, sinon le compte fusionné se
    #        retrouverait sans org maison.
    for table, key in _MEMBERSHIP_TABLES:
        conn.execute(
            f"DELETE FROM {table} WHERE sub=%s AND {key} IN "
            f"(SELECT {key} FROM {table} WHERE sub=%s)", (old_sub, new_sub))
        conn.execute(
            f"UPDATE {table} SET is_active=FALSE WHERE sub=%s "
            f"AND EXISTS (SELECT 1 FROM {table} WHERE sub=%s AND is_active)",
            (old_sub, new_sub))
    # 2 ter. Colonnes de sub ENTRANT DANS UNE PK (canal opéré, prêts de compte) :
    #    même raison qu'en 2 bis — l'UPDATE nu violerait la PK quand les deux
    #    comptes portent la même ligne. On jette celle de l'ancien, puis on
    #    repointe. Sans ce pré-traitement, ces lignes partaient en CASCADE avec
    #    l'ancien compte à l'étape 4 : un canal de messagerie à reconnecter et
    #    des prêts à re-consentir, sans trace de ce qui a disparu.
    #    L'abonnement d'abord : à famille égale, la règle générale garde la ligne du
    #    survivant. Or une connexion ouverte puis abandonnée laisse une ligne SANS bac à
    #    sable (`user_subscriptions.ouvrir_compte`) : elle cède la place au compte connecté
    #    de l'ancien, qui serait sinon effacé avec sa session.
    conn.execute(
        "DELETE FROM user_model_subscriptions a WHERE a.sub = %s AND a.sandbox_id IS NULL "
        "AND EXISTS (SELECT 1 FROM user_model_subscriptions b WHERE b.sub = %s "
        "             AND b.famille = a.famille AND b.sandbox_id IS NOT NULL)",
        (new_sub, old_sub))
    #    Et le nom d'un compte est unique par personne, sans casse : un nom que le
    #    survivant porte déjà prend son identifiant en suffixe, plutôt que de faire
    #    échouer la fusion.
    conn.execute(
        "UPDATE user_model_subscriptions a "
        "   SET label = left(a.label, 55) || ' (' || a.id || ')' "
        " WHERE a.sub = %s AND EXISTS (SELECT 1 FROM user_model_subscriptions b "
        "                               WHERE b.sub = %s AND lower(b.label) = lower(a.label))",
        (old_sub, new_sub))
    for table, col, reste in _PK_SUB_TABLES:
        # `reste` VIDE = la colonne de sub est à elle seule la clé (PK `sub`
        # nue) : « la même ligne » veut alors dire « une ligne, n'importe
        # laquelle ». Sans ce repli, le `AND` resterait suspendu et le SQL
        # serait invalide — un merge qui échoue en entier sur une syntaxe.
        meme_ligne = " AND ".join(f"a.{c} = b.{c}" for c in reste) or "TRUE"
        conn.execute(
            f"DELETE FROM {table} a WHERE a.{col}=%s AND EXISTS ("
            f"SELECT 1 FROM {table} b WHERE b.{col}=%s AND {meme_ligne})",
            (old_sub, new_sub))
        conn.execute(f"UPDATE {table} SET {col}=%s WHERE {col}=%s",
                     (new_sub, old_sub))
    #    Un prêt ou une ouverture désigne un COMPTE d'abonnement (`subscription_id`) :
    #    ceux de l'ancien, dont l'abonnement vient de tomber au profit de celui du
    #    survivant (même famille), désignent désormais ce dernier. Sinon ils resteraient
    #    sur un identifiant effacé, donc inertes.
    for table in ("user_model_subscription_loans", "user_model_subscription_orgs"):
        conn.execute(
            f"UPDATE {table} t SET subscription_id = ("
            "    SELECT MIN(ab.id) FROM user_model_subscriptions ab"
            "     WHERE ab.sub = t.sub AND ab.famille = t.famille) "
            "WHERE t.sub = %s AND NOT EXISTS ("
            "    SELECT 1 FROM user_model_subscriptions c WHERE c.id = t.subscription_id) "
            "  AND EXISTS ("
            "    SELECT 1 FROM user_model_subscriptions ab"
            "     WHERE ab.sub = t.sub AND ab.famille = t.famille)", (new_sub,))
    # 2 quinquies. Colonnes de sub sous un INDEX UNIQUE qui n'est PAS la PK.
    #    Même geste qu'en 2 ter, mais la clé de « la même ligne » est celle de
    #    l'INDEX, pas celle de la table : la ranger en 2 ter aurait pris ses
    #    colonnes de prédicat (`kind`) pour des colonnes de clé et supprimé des
    #    lignes qu'aucune contrainte ne menaçait. Le prédicat partiel est
    #    reporté sur LES DEUX côtés — sans lui, on dédoublonnerait des lignes
    #    que l'index ne regarde même pas.
    #    Le repointage lui-même reste l'UPDATE nu de l'étape 3.
    # Un favori personnel posé par LES DEUX comptes : celui qui reste garde la date
    # de pose la plus ancienne — l'ordre de la liste est celui des poses, et la
    # personne a épinglé l'objet dès la première fois.
    conn.execute(
        "UPDATE org_favorites n SET added_at = o.added_at FROM org_favorites o "
        "WHERE n.owner_sub = %s AND o.owner_sub = %s AND o.org_id = n.org_id "
        "AND o.kind = n.kind AND o.ref_id = n.ref_id AND o.added_at < n.added_at",
        (new_sub, old_sub))
    for table, col, autres, predicat in _UNIQUE_INDEX_SUB_TABLES:
        meme_ligne = " AND ".join(f"a.{c} IS NOT DISTINCT FROM b.{c}"
                                  for c in autres) or "TRUE"
        filtre_a = f" AND {predicat.format(a='a')}" if predicat else ""
        filtre_b = f" AND {predicat.format(a='b')}" if predicat else ""
        conn.execute(
            f"DELETE FROM {table} a WHERE a.{col}=%s{filtre_a} AND EXISTS ("
            f"SELECT 1 FROM {table} b WHERE b.{col}=%s{filtre_b} AND {meme_ligne})",
            (old_sub, new_sub))
    # 2 quater. La MARQUE d'espace personnel (`orgs.personal_of`) : hors de
    #    `_SUB_COLUMNS` parce qu'un UPDATE nu y violerait l'index unique
    #    `uq_orgs_personal_of` — et pas dans un cas tordu, dans le cas NOMINAL :
    #    le login crée le stub (donc son espace) AVANT que le merge ne le fusionne,
    #    si bien que les deux comptes en ont un.
    #    Sans ce traitement, la marque restait sur un identifiant qui n'existe plus.
    #    `get_personal_org` ne trouvait donc plus rien pour le compte survivant, et
    #    `ensure_personal_org` fabriquait un espace NEUF au boot suivant : deux
    #    organisations au même nom dans la liste de l'utilisateur, dont l'ancienne —
    #    celle qui porte son historique — n'est plus reconnue comme son espace.
    #    Constaté le 2026-08-14 sur 14 comptes, dont les 9 de la bascule de tenant
    #    du 13/08 (un espace en double par personne migrée).
    #    Règle : l'espace de l'ANCIEN compte porte l'historique ⟹ c'est lui qui
    #    reste l'espace personnel. Celui du nouveau est simplement DÉMARQUÉ — il
    #    redevient une organisation ordinaire, que son propriétaire peut supprimer.
    #    On ne l'archive pas ici : « cet espace n'a jamais servi » ne se décide pas
    #    au fond d'une transaction de merge, et un archivage automatique effacerait
    #    de la vue un espace qui, lui, aurait servi. L'avertissement ci-dessous le
    #    nomme pour que le ménage reste un acte explicite.
    perso_ancienne = conn.execute(
        "SELECT id FROM orgs WHERE personal_of=%s AND archived_at IS NULL",
        (old_sub,)).fetchone()
    if perso_ancienne:
        demarquees = conn.execute(
            "UPDATE orgs SET personal_of=NULL WHERE personal_of=%s "
            "AND archived_at IS NULL RETURNING id", (new_sub,)).fetchall()
        conn.execute("UPDATE orgs SET personal_of=%s WHERE id=%s",
                     (new_sub, perso_ancienne["id"]))
        if demarquees:
            logger.warning(
                "tenant migration: espace personnel conservé = org #%s (celui de %s) ; "
                "org(s) %s démarquée(s), à archiver si elles n'ont jamais servi",
                perso_ancienne["id"], old_sub, [r["id"] for r in demarquees])
    # 3. repointer toutes les colonnes sub.
    for table, col in _SUB_COLUMNS:
        if (table, col) in sauf:
            continue
        conn.execute(f"UPDATE {table} SET {col}=%s WHERE {col}=%s", (new_sub, old_sub))
    # 3 bis. Les ARÊTES du modèle d'accès (blueprint ADR 0053, L5) : `grantee_id`
    #    porte un sub quand `grantee_kind='user'` — sans repointage, un compte
    #    fusionné perdait ses grants de clé plateforme (la chaîne dit MUET, repli
    #    free-tier au mieux, rien au pire). Filtré par kind, pas dans
    #    `_SUB_COLUMNS` : `grantee_id` porte aussi des ids d'org. Pas de contrainte
    #    unique sur (resource, grantee) : si les DEUX comptes portaient une arête
    #    vivante vers la même instance, les deux survivent et « la plus favorable
    #    gagne » (sémantique 0053-D5, déjà celle des arêtes multiples). Les
    #    compteurs suivent l'arête par id — rien à toucher.
    conn.execute(
        "UPDATE grants SET grantee_id=%s WHERE grantee_kind='user' AND grantee_id=%s",
        (new_sub, old_sub))
    # 3 ter. Le COFFRE personnel : l'AUTEUR se repointe (hors AAD, cf.
    #    `_SUB_COLUMNS`), et l'ENTITÉ se RECHIFFRE (#439). Pendant des mois, l'entité
    #    était abandonnée derrière — parce qu'un `UPDATE entity_id` nu rend la ligne
    #    indéchiffrable (l'AAD dérive de l'entité). Mais l'abandon rendait la clé
    #    INVISIBLE à son propriétaire, qui ne savait pas qu'il devait la reposer :
    #    constaté après la bascule du 13/08, 13 clés membre sur 43 restées sous un
    #    identifiant pré-alias. Le rechiffrement lève l'obstacle au lieu de le
    #    contourner ; une collision ou une ligne illisible reste en place, et le dit.
    from .. import credentials_store
    bilan = credentials_store.rekey_personal_credentials(conn, old_sub, new_sub)
    # 3 quater. Les PRÊTS faits À la personne (#1251) : `user:<old_sub>` dans le
    #    `share_side` (et `share_services`) de la ligne d'un PRÊTEUR devient
    #    `user:<new_sub>`, sans doublon, `group:`/`org:` intacts — colonnes hors AAD,
    #    un UPDATE suffit (`_JSONB_SUB_COLUMNS`). Sans lui, le compte prêté par son nom
    #    cessait de servir l'emprunteur fusionné, sans refus qui l'explique.
    #    ⚠️ Le journal des prêts (`connector_loan_events.target`) garde la cible TELLE
    #    QU'ELLE a été nommée : c'est un journal, on ne le réécrit pas.
    credentials_store.suivre_les_prets_recus(conn, old_sub, new_sub)
    #    Et les ACCORDS d'une clé plateforme (#1258) : `share_down`, `meta.share_denied`
    #    (la révocation F-046 — sans elle, le compte fusionné était servi à nouveau) et
    #    `meta.rate_limit_by` (deux quotas qui se rencontrent : le plus restrictif).
    credentials_store.suivre_les_accords_recus(conn, old_sub, new_sub)
    #    Les SOUS-INSTANCES de ses comptes de messagerie (#1499) : propriétaire
    #    `'<org>:<sub>'`, sans ligne de coffre, donc hors du rechiffrement ci-dessus ;
    #    elles suivent `unipile_accounts.sub`, avec les règles qui les visent.
    from . import sous_instances
    sous_instances.suivre(conn, old_sub, new_sub)
    # 3 quinquies. Le SOLDE personnel du budget d'unités (`user:<sub>`) : versé par le
    #    commerce à la personne, il la suit, réservations ouvertes comprises. Deux
    #    mouvements `transfer` le disent ; le journal des mouvements ne se réécrit pas.
    from . import credits
    credits.suivre_le_solde(conn, old_sub, new_sub)
    return bilan


def migrate_sub(old_sub: str, new_sub: str, *, operator_source: str = "") -> bool:
    """MERGE transactionnel ancien→nouveau compte (bascule de tenant, issue #56).
    Hérite les champs d'accès de l'ancien, repointe TOUTES les tables keyed-by-sub
    (les 3 FK `ON DELETE CASCADE` incluses, AVANT de supprimer l'ancien → pas de
    cascade destructrice) **et la marque d'espace personnel** (`orgs.personal_of`,
    hors inventaire car son index unique interdit l'UPDATE nu — étape 2 quater),
    supprime l'ancienne ligne users, pose l'alias. Idempotent
    (no-op si l'ancien sub n'existe plus). True si une migration a eu lieu.

    ⚠️ Le merge **par email** est borné à UN MÊME tenant (ADR 0052, R3 tranché le
    08/08). Entre deux émetteurs, il serait une fédération d'identités — ce que le §6
    interdit nommément : quiconque s'inscrit chez un tenant tiers sous l'adresse d'un
    autre absorberait son compte oto (rôle, orgs, coffre). Le garde-fou est ici plutôt
    qu'à l'appelant parce que c'est le SEUL endroit qui écrit `sub_aliases` : un alias
    cross-tenant ne peut donc pas naître d'un login, et `resolve_sub` ne peut pas en
    drainer un.

    `operator_source` est la SEULE porte cross-tenant, et elle n'est pas atteignable
    depuis un login : c'est un acte d'opérateur (déclarer un tenant qualifie ses subs
    ⟹ il faut repointer ce qui existait sous la forme nue). Elle ouvre le passage
    délibéré, jamais le merge automatique — l'appelant du chemin chaud
    (`reconcile_tenant_migration`) ne la renseigne pas, donc reste fermé. Ce qui la
    distingue d'un contournement : la décision « ces deux subs sont la même personne »
    est prise HORS du code, et la trace de qui l'a prise part au journal."""
    if not old_sub or not new_sub or old_sub == new_sub:
        return False
    from ..tenancy import current as _tenants
    if not _tenants().same_tenant(old_sub, new_sub) and not operator_source:
        logger.warning(
            "tenant migration REFUSÉE : %s et %s ne relèvent pas du même tenant "
            "(ADR 0052 §6 — pas de fédération d'identités entre tenants)",
            old_sub, new_sub)
        return False
    with _connect() as conn:
        old = conn.execute("SELECT * FROM users WHERE sub=%s", (old_sub,)).fetchone()
        if not old:
            return False  # déjà migré / inexistant
        # ⚠️ Un compte EN PAUSE ne se fusionne pas, dans aucun des deux sens. C'est
        # la seconde moitié de la garde d'`upsert_user`, et elle ferme le seul autre
        # chemin par lequel une pause peut disparaître :
        #  - source en pause ⟹ l'étape 4 (`DELETE FROM users`) emporterait la marque
        #    ET repointerait tout le patrimoine vers un compte vivant : le geste de
        #    neutralisation serait annulé par un geste qui ne le mentionne même pas ;
        #  - cible en pause ⟹ on verserait le patrimoine d'un compte vivant dans un
        #    compte neutralisé, donc on le rendrait inatteignable sans le vouloir.
        # Ce refus vaut aussi pour l'acte d'OPÉRATEUR (`operator_source`) : le
        # rapprochement automatique a été désarmé le 2026-09-03, mais la porte
        # manuelle reste ouverte, et c'est celle qui reste. Un opérateur qui veut
        # vraiment fusionner réveille d'abord — explicitement, avec sa trace.
        # Il LÈVE, il ne rend pas False : `False` veut déjà dire « déjà migré /
        # inexistant » sur ce chemin, et un refus indistinguable d'un no-op n'est
        # pas un refus.
        pause = old.get("suspended_at") and old_sub or None
        new_row = conn.execute("SELECT role, suspended_at, suspended_reason FROM users "
                               "WHERE sub=%s", (new_sub,)).fetchone() or {}
        if new_row.get("suspended_at"):
            pause = new_sub
        if pause:
            motif = (old if pause == old_sub else new_row).get("suspended_reason")
            logger.error("migrate_sub REFUSÉ : %s est en pause (%s → %s)",
                         pause, old_sub, new_sub)
            raise CompteEnPause(pause, motif or "sans motif",
                                f"fusion {old_sub} → {new_sub} refusée")
        # 1. fusionner le rôle SANS JAMAIS RÉTROGRADER : on prend le rôle le plus
        #    fort. ⚠️ Le naïf « hérite de l'ancien » downgrade le nouveau si l'ancien
        #    est un stub frais (member) re-fusionné par-dessus un compte établi
        #    (vécu 2026-06-23 : alexis super_admin repassé member).
        new = new_row  # déjà lu par la garde de pause ci-dessus
        conn.execute(
            """UPDATE users SET
                 role = %(role)s,
                 avatar_url = COALESCE(users.avatar_url, %(av)s), updated_at = NOW()
               WHERE sub = %(new)s""",
            {"role": _stronger_role(old["role"], new.get("role")),
             "av": old.get("avatar_url"), "new": new_sub},
        )
        repointer_patrimoine(conn, old_sub, new_sub)
        # 4. supprimer l'ancienne ligne users (enfants FK déjà repointés).
        conn.execute("DELETE FROM users WHERE sub=%s", (old_sub,))
        # 5. alias (drain des vieux tokens → compte canonique).
        conn.execute(
            "INSERT INTO sub_aliases (old_sub, new_sub) VALUES (%s,%s) "
            "ON CONFLICT (old_sub) DO UPDATE SET new_sub=EXCLUDED.new_sub, migrated_at=NOW()",
            (old_sub, new_sub),
        )
    logger.info("tenant migration: merged %s → %s (%s)", old_sub, new_sub,
                operator_source or "par email")
    return True


def reconcile_tenant_migration(new_sub: str, email_hint: Optional[str] = None) -> bool:
    """Au login sur le nouveau tenant : récupère l'email AUTORITATIF du compte depuis
    Logto (Management API — le `primaryEmail` n'existe qu'après vérification, donc
    fiable même si le token ment) puis, si EXACTEMENT un autre compte partage cet email
    (l'ancien sub), le migre vers new_sub. No-op si email introuvable, 0 (rien à migrer)
    ou >1 (ambigu — on ne touche pas). Idempotent (l'ancien disparaît après migration).

    `email_hint` (claim email du token) n'est qu'un PRÉ-FILTRE pour éviter un appel
    Logto à chaque requête : si aucun autre compte ne porte cet email, rien à migrer →
    on ne sollicite pas Logto. Il n'entre JAMAIS dans la décision de merge (sécurité)."""
    if not new_sub:
        return False
    try:
        # Pré-filtre cheap sur le claim (non fiable) : court-circuite le cas courant
        # (déjà migré / rien à fusionner) sans round-trip Logto.
        if email_hint:
            with _connect() as conn:
                pre = conn.execute(
                    "SELECT 1 FROM users WHERE lower(email)=lower(%s) AND sub<>%s LIMIT 1",
                    (email_hint, new_sub),
                ).fetchone()
            if not pre:
                return False
        # Email AUTORITATIF (source de vérité) — la décision de merge se prend ici.
        from ..auth.annuaire import logto_user_primary_email
        from ..tenancy import ForeignTenantDirectory
        try:
            email = logto_user_primary_email(new_sub)
        except ForeignTenantDirectory as e:
            # Compte d'un tenant tiers : son email autoritatif vit dans SON annuaire,
            # que nous n'administrons pas. Rien à réconcilier ici — et on le dit en
            # une ligne (sans traceback) plutôt qu'à chaque requête de l'user, ce
            # chemin étant sur le trajet chaud d'`upsert_user`.
            logger.warning("reconcile_tenant_migration ignorée pour %s : %s", new_sub, type_de(e))
            return False
        if not email:
            return False
        with _connect() as conn:
            rows = conn.execute(
                "SELECT sub FROM users WHERE lower(email)=lower(%s) AND sub<>%s",
                (email, new_sub),
            ).fetchall()
        if len(rows) != 1:
            return False
        return migrate_sub(rows[0]["sub"], new_sub)
    except Exception:
        logger.warning("reconcile_tenant_migration échoué pour %s", new_sub, exc_info=True)
        return False


def get_user_by_email(email: str) -> Optional[dict]:
    """Le premier compte portant cette adresse — ⚠️ une adresse n'est PAS unique.

    Un même email peut porter plusieurs comptes : le nôtre et celui d'un tenant
    tiers (`<slug>:…`), qualifiés par émetteur (ADR 0052). `fetchone()` en rend
    un, dans un ordre que rien ne fixe. Pour DÉCIDER (résoudre une cible,
    suspendre, changer un rôle), passer par `get_users_by_email` et refuser
    l'ambiguïté — cf. `capabilities/orgs/members._resolve_target`.
    """
    with _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = %s", (email,)).fetchone()
        return dict(row) if row else None


def get_users_by_email(email: str) -> list[dict]:
    """TOUS les comptes portant cette adresse, du plus ancien au plus récent.

    Existe parce qu'une adresse ne désigne pas un compte : mesuré le 05/09/2026,
    une adresse personnelle en porte deux — un sub nu chez nous, un sub qualifié
    `<tenant>:…` chez un tiers —, avec 91 et 98 appels sur trente jours. Un appelant qui
    filtrait par cette adresse en voyait 91 et ignorait les 98 autres — sans
    qu'aucun zéro ne l'alerte. Un chiffre plausible ne fait douter de rien.
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM users WHERE email = %s ORDER BY created_at, sub",
            (email,)).fetchall()
        return [dict(r) for r in rows]


def list_users() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT sub, email, name, role, created_at, updated_at FROM users ORDER BY created_at"
        ).fetchall()
        return [dict(r) for r in rows]


def operateurs_de_plateforme(admin_sub: Optional[str] = None) -> list[dict]:
    """`{sub, email, role}` des comptes NON suspendus dont `users.role` est un rôle
    plateforme (`admin`, `super_admin`), plus `admin_sub` (le compte d'amorçage
    `OTO_MCP_ADMIN_SUB`) quel que soit son rôle en base, avec une adresse. Ordre de
    création. Le verdict reste à `access.is_operator_role` : cette lecture ne fait que
    borner les lignes candidates (`alertes_equipe.destinataires`)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT sub, email, role FROM users "
            "WHERE (role IN ('admin', 'super_admin') OR sub = %s) "
            "  AND suspended_at IS NULL AND COALESCE(email, '') <> '' "
            "ORDER BY created_at, sub", (admin_sub or "",)).fetchall()
        return [dict(r) for r in rows]


def set_user_role(sub: str, role: str) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE users SET role = %s, updated_at = NOW() WHERE sub = %s",
            (role, sub),
        )


@lecture_d_appel
def get_suspension(sub: str) -> Optional[dict]:
    """L'état d'ENTRÉE d'un compte — sa pause et son instant « révoqué avant » —, ou
    `None` s'il n'a ni l'une ni l'autre (le cas de tout le monde).

    `{sub, suspended_at, suspended_by, suspended_reason, revoque_avant}` : les trois
    premiers champs disent la pause (`suspended_at` NULL = pas en pause), le dernier
    l'instant avant lequel tout jeton du compte est refusé (`revocations_comptes`,
    `session_revoquee.py`), en secondes depuis l'époque, NULL s'il n'y en a pas. En
    nombre, pas en date : la fabrique de lignes rend une date en texte à la seconde,
    et la comparaison veut la microseconde.

    UNE lecture sur deux clés primaires, la seule que la garde d'identité fait par
    requête : la date de révocation y est jointe pour ne coûter aucun aller-retour de
    plus sur le chemin de chaque appel. C'est la SOURCE UNIQUE des deux prédicats — le
    seam `account_suspension` est le seul appelant prévu. Ne jamais dériver « en pause »
    d'autre chose (une absence de ligne, un rôle, une appartenance) : ce sont des faits
    différents, et le compte en pause a précisément une ligne et un rôle intacts."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT k.sub, u.suspended_at, u.suspended_by, u.suspended_reason, "
            "EXTRACT(EPOCH FROM r.revoque_avant)::float8 AS revoque_avant "
            "FROM (SELECT %s::text AS sub) k "
            "LEFT JOIN users u ON u.sub = k.sub AND u.suspended_at IS NOT NULL "
            "LEFT JOIN revocations_comptes r ON r.sub = k.sub "
            "WHERE u.sub IS NOT NULL OR r.sub IS NOT NULL", (sub,)).fetchone()
    return dict(row) if row else None


def suspend_account(sub: str, *, by: str, reason: str) -> Optional[dict]:
    """Met un compte en pause. Rend l'état posé, ou `None` si le compte n'existe pas.

    Idempotent au sens où re-poser une pause ne casse rien, mais **ne réécrit pas**
    une pause en cours : ni l'auteur, ni la date, ni le motif d'origine. Une pause
    est un fait daté ; l'écraser ferait perdre qui l'a décidée et quand, c'est-à-dire
    la seule chose que cette colonne existe pour retenir.

    ⚠️ Ce verbe n'écrit QUE ces trois colonnes. Rien n'est supprimé, rien n'est
    détaché : appartenances, projets, documents, lignes de tableau, credentials du
    coffre et journal restent en place et continuent de désigner ce compte."""
    with _connect() as conn:
        row = conn.execute(
            "UPDATE users SET suspended_at = COALESCE(suspended_at, NOW()), "
            "  suspended_by = COALESCE(suspended_by, %s), "
            "  suspended_reason = COALESCE(suspended_reason, %s), updated_at = NOW() "
            "WHERE sub = %s "
            "RETURNING sub, suspended_at, suspended_by, suspended_reason",
            (by, reason, sub)).fetchone()
    return dict(row) if row else None


def resume_account(sub: str) -> bool:
    """Réveille un compte en pause. True si une pause a bien été levée.

    Efface les trois colonnes : l'état courant est la seule chose qu'elles portent.
    L'historique — qui a mis en pause, quand, pourquoi, qui a réveillé — vit dans le
    journal des appels, où l'acte est enregistré avec son auteur et ses arguments.
    Rendre `False` sur un compte déjà vivant permet à l'appelant de distinguer
    « réveillé » de « il ne dormait pas », au lieu d'annoncer un geste qui n'a rien
    fait."""
    with _connect() as conn:
        row = conn.execute(
            "UPDATE users SET suspended_at = NULL, suspended_by = NULL, "
            "  suspended_reason = NULL, updated_at = NOW() "
            "WHERE sub = %s AND suspended_at IS NOT NULL RETURNING sub",
            (sub,)).fetchone()
    return bool(row)


def set_avatar_url(sub: str, url: Optional[str], *, seulement_si_absent: bool = False) -> bool:
    """Pose (ou efface si url=None) l'URL publique de l'avatar du user.

    URL publique servie depuis l'Object Storage — pas un secret, colonne en
    clair (hors coffre chiffré).

    `seulement_si_absent` : ne pose que sur une ligne SANS avatar, dans le même
    UPDATE (`avatar_url IS NULL`) — l'import d'une photo de profil
    (`POST /api/me/avatar/import`) ne doit jamais écraser un upload, y compris un
    upload arrivé entre sa lecture et son écriture. Rend True si la ligne a changé."""
    upsert_user(sub)
    with _connect() as conn:
        if seulement_si_absent:
            cur = conn.execute(
                "UPDATE users SET avatar_url = %s, updated_at = NOW() "
                "WHERE sub = %s AND avatar_url IS NULL",
                (url, sub),
            )
        else:
            cur = conn.execute(
                "UPDATE users SET avatar_url = %s, updated_at = NOW() WHERE sub = %s",
                (url, sub),
            )
        return bool(cur.rowcount)


def set_user_locale(sub: str, locale: str) -> None:
    """Pose la préférence de langue de l'UI dashboard ('en'|'fr').

    La validation de l'énum vit dans la capacité `me.locale.set` (Input pydantic) —
    ici on écrit la valeur telle quelle. Colonne en clair (préférence, pas un secret)."""
    upsert_user(sub)
    with _connect() as conn:
        conn.execute(
            "UPDATE users SET locale = %s, updated_at = NOW() WHERE sub = %s",
            (locale, sub),
        )


def get_account_profile(sub: str) -> dict:
    """Fiche « situation avec oto » de l'user : {profile, updated_at}.

    Jamais None — un sub sans ligne renvoie l'état par défaut (profile vide).
    Lecture seule (ne crée pas la ligne)."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT profile, updated_at FROM user_account_profile WHERE sub = %s",
            (sub,),
        ).fetchone()
    if not row:
        return {"profile": {}, "updated_at": None}
    profile = row["profile"]
    if isinstance(profile, str):  # selon le driver, JSONB peut revenir en texte
        try:
            profile = json.loads(profile)
        # noqa: SILENT — profil d'onboarding illisible ⇒ fiche sans profil, jamais d'échec d'auth
        except Exception:
            profile = {}
    return {"profile": profile or {}, "updated_at": row["updated_at"]}


def update_account_profile(sub: str, fields: Optional[dict] = None) -> dict:
    """Met à jour la fiche « situation avec oto » (upsert). `fields` est **shallow-mergé**
    dans le JSONB `profile` (clés existantes écrasées, les autres conservées). Renvoie
    l'état résultant (comme `get_account_profile`)."""
    upsert_user(sub)
    patch = json.dumps(fields or {})
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO user_account_profile (sub, profile, updated_at, embed_dirty)
            VALUES (%s, %s::jsonb, NOW(), TRUE)
            ON CONFLICT (sub) DO UPDATE SET
                profile = user_account_profile.profile || EXCLUDED.profile,
                updated_at = NOW(), embed_dirty = TRUE
            """,
            (sub, patch),
        )
    return get_account_profile(sub)
