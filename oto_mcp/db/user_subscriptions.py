"""L'ABONNEMENT d'une personne à un fournisseur de modèles (OTO-130).

Une ligne par COMPTE dans `user_model_subscriptions` — une personne peut en connecter
plusieurs par famille, autant que l'instance le permet (`comptes_par_personne`, un par
défaut). Ce qu'elle porte : le sandbox où le
programme officiel du fournisseur est installé, et l'état de la connexion que la
personne y a ouverte ELLE-MÊME.

**Qui vise une écriture.** Chaque fonction prend `(sub, famille)` et, en option,
`compte_id` : le compte VISÉ, toujours borné à la personne (`sub`) — un identifiant qui
n'est pas le sien ne désigne rien. Sans `compte_id`, le PLUS ANCIEN compte de la
personne (`_CIBLE`) : l'alias des chemins d'avant les comptes multiples (les routes sans
identifiant, un travail pris avant `_plateforme.abonnement_id`).

⚠️ **Rien ici n'est un secret, et rien ne doit le devenir.** La session Claude
vit dans le sandbox, écrite par le programme au terme de sa propre procédure
de connexion. La collecter, la stocker ou la relayer nous est INTERDIT (politique
Anthropic) et nous est inutile : le travail s'exécute dans le sandbox, où le
programme lit sa session tout seul. Une fonction qui rendrait une session n'a
donc pas sa place dans ce module — ni ailleurs.

⚠️ **Par PERSONNE, jamais par org.** Un abonnement appartient à qui le paie. La
réservation refuse d'y faire tourner l'agent d'un autre (`capabilities/
_abonnement`), et cette table n'a pas de colonne `org_id` pour qu'aucun chemin ne
puisse en fabriquer un.
"""
from __future__ import annotations

import os
from typing import Any, Optional

from .. import interrupteurs
from ._conn import _connect

#: Les états d'une connexion, et ce que chacun veut dire pour la réservation.
CONNECTE = "connected"          # sert des travaux
A_RECONNECTER = "needs_login"   # le programme ne trouve plus de session valide
PLAFOND = "paused_limit"        # forfait épuisé jusqu'à `limit_reset_at`
DECONNECTE = "disconnected"     # la personne a coupé, ou n'a jamais connecté

_CHAMPS = ("id, sub, famille, sandbox_id, statut, plan, method, limit_reset_at, "
           "last_ok_at, created_at, updated_at, limite_pct, limit_fenetre, label")

ENV_COMPTES_PAR_PERSONNE = "OTO_ABONNEMENT_COMPTES_PAR_PERSONNE"
#: Le plus haut que le réglage accepte.
COMPTES_MAX = 10


def comptes_par_personne() -> int:
    """Combien de comptes une personne peut avoir par famille : un choix de l'INSTANCE
    (`ENV_COMPTES_PAR_PERSONNE`, de 1 à 10 ; 1 si elle ne déclare rien). Lu aux deux
    portes par où un compte arrive : l'ouverture (`ouvrir_compte`) et la fusion de deux
    personnes (`fusion_abonnements.reunir`). Baisser le réglage n'efface aucun compte :
    ceux qui existent servent toujours, aucun ne s'ajoute. Une valeur illisible lève
    (`interrupteurs`), et refuse le démarrage (`server.main`)."""
    return interrupteurs.entier_borne(
        ENV_COMPTES_PAR_PERSONNE, os.environ.get("OTO_ABONNEMENT_COMPTES_PAR_PERSONNE"),
        defaut=1, mini=1, maxi=COMPTES_MAX)


def verrou_des_comptes(conn, sub: str, famille: str) -> None:
    """Un seul geste à la fois sur le NOMBRE de comptes d'une personne, jusqu'à la fin de la
    transaction : sous la clé `id`, la base n'en refuse plus aucun."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                 (f"abonnement-comptes:{famille}:{sub}",))


#: Le compte visé : `compte_id` s'il est donné (et à la personne), sinon son PLUS
#: ANCIEN compte de la famille, un compte déjà connecté (un sandbox posé) avant une
#: connexion ouverte et pas finie. Trois paramètres : `sub`, `famille`, `compte_id`.
_CIBLE = ("(SELECT c.id FROM user_model_subscriptions c "
          "WHERE c.sub = %s AND c.famille = %s "
          "AND (%s::bigint IS NULL OR c.id = %s::bigint) "
          "ORDER BY c.sandbox_id IS NULL, c.id LIMIT 1)")


def _cible(sub: str, famille: str, compte_id: Optional[int]) -> tuple:
    """Les paramètres de `_CIBLE`."""
    cid = int(compte_id) if compte_id is not None else None
    return (sub, famille, cid, cid)


class TropDeComptes(Exception):
    """La personne a déjà autant de comptes de cette famille que l'instance en permet."""


class UnSeulCompte(Exception):
    """La personne a un compte et n'en aura pas d'autre : l'instance n'en permet qu'un
    (`comptes_par_personne`), ou la clé `(sub, famille)` tient encore (révision
    `20270101_2200_abo_comptes_pk` non jouée). Se connecter reconnecte ce compte."""


class NomDejaPris(Exception):
    """La personne a déjà un compte de ce nom, sans tenir compte de la casse."""


#: Le NOM qu'une personne donne à un compte. La règle d'oto-core (`accounts.label`) : 80
#: caractères au plus, unique sans casse par propriétaire. Un compte sans nom ne prend la
#: place de personne. Mêmes formes dans le `CREATE TABLE` (`db/schema/runs.py`), dans la
#: révision `20270101_2100_abo_comptes` et au démarrage.
COLONNE_LABEL = "label"
LABEL_MAX = 80
DDL_COLONNE_LABEL = (f"ALTER TABLE user_model_subscriptions "
                     f"ADD COLUMN IF NOT EXISTS {COLONNE_LABEL} TEXT")
INDEX_LABEL = "uq_user_model_subscriptions_label"
DDL_INDEX_LABEL = (f"CREATE UNIQUE INDEX IF NOT EXISTS {INDEX_LABEL} "
                   f"ON user_model_subscriptions (sub, lower({COLONNE_LABEL})) "
                   f"WHERE {COLONNE_LABEL} IS NOT NULL")

# Le plafond PERSO de consommation (% de l'usage total du compte). Même forme dans le
# `CREATE TABLE` (`db/schema/runs.py`), dans la révision `0019` et au démarrage : une
# base neuve, une base migrée et une base que le démarrage rattrape ont la même colonne.
COLONNE_LIMITE = "limite_pct"
#: Le plus HAUT qu'une personne peut se poser (`_abonnement.seuil`) : son plafond perso
#: remplace celui de l'org, mais garde toujours 5 % du compte pour elle. Une ligne
#: posée plus haut avant cette borne (jusqu'à 100) se LIT à cette valeur.
LIMITE_PERSO_MAX = 95
DDL_COLONNE_LIMITE = (f"ALTER TABLE user_model_subscriptions ADD COLUMN IF NOT EXISTS "
                      f"{COLONNE_LIMITE} SMALLINT "
                      f"CHECK ({COLONNE_LIMITE} BETWEEN 1 AND 100)")


#: La FENÊTRE dont une pause attend l'échéance (`paused_limit` seulement, NULL sinon) :
#: celle que le fournisseur NOMME sur un refus (`rateLimitType`, rapportée par oto-runner),
#: ou celle qui a passé le seuil. NULL = inconnue : un refus sans fenêtre nommée, ou une
#: pause écrite avant cette colonne. Même forme dans le `CREATE TABLE`
#: (`db/schema/runs.py`), dans la révision `20261022_2112_forfait_fenetre` et au démarrage.
COLONNE_FENETRE = "limit_fenetre"
DDL_COLONNE_FENETRE = (f"ALTER TABLE user_model_subscriptions ADD COLUMN IF NOT EXISTS "
                       f"{COLONNE_FENETRE} TEXT")

#: Les fenêtres du COMPTE, communes à tous les modèles. Toute autre fenêtre nommée
#: (`seven_day_opus`, `seven_day_sonnet`, ou une fenêtre que le fournisseur ajouterait)
#: est PROPRE À UN MODÈLE : la sonde d'un autre modèle n'en dit rien.
FENETRES_DU_COMPTE = ("five_hour", "seven_day")


def propre_a_un_modele(fenetre: Optional[str]) -> bool:
    """La pause attend-elle une fenêtre propre à un modèle ? Une fenêtre inconnue l'est :
    dans le doute, une sonde ne lève pas ce qu'elle ne mesure peut-être pas."""
    return bool(fenetre) and fenetre not in FENETRES_DU_COMPTE


#: Combien de temps une pause fait foi sans être revérifiée, pour un worker qui SONDE le
#: forfait (`forfait_sonde` à la réservation). Au-delà, le travail est servi et la sonde
#: tranche : une pause posée par un rapport faux ou ancien ne fige plus le forfait
#: jusqu'à sa réinitialisation — sans travail servi, aucun rapport ne venait la corriger.
#: Fenêtre connue ou non (28/10/2026) : une pause posée par NOTRE seuil dépend d'un
#: réglage qui bouge (plafond perso, plafond d'org), et se fier à son échéance a figé
#: une semaine un forfait à 27 % dont le plafond venait de passer de 25 à 75 %. Seule
#: une fenêtre PROPRE À UN MODÈLE n'est pas sondée : la sonde n'en mesure rien.
VERIFICATION_S = 600

#: Le délai d'un travail rendu à la file en mode POOL quand le prêteur choisi est au
#: plafond : un AUTRE prêteur peut le servir tout de suite — la réservation saute celui-ci,
#: dont la pause vient d'être écrite. Le délai ne fait qu'éviter de reprendre le travail
#: dans la même seconde.
RENDU_EN_POOL_S = 5


def pause_en_vigueur(ab: str, sonde: bool = False) -> str:
    """SQL : la ligne `ab` est-elle en pause qui FREINE la réservation ? Jamais NULL.

    `sonde` : le worker sondera le forfait avant de lancer — une pause plus vieille que
    `VERIFICATION_S` ne freine plus, que sa fenêtre soit connue ou non : la sonde lit la
    capacité RÉELLE sous le plafond du moment. Deux exceptions : une fenêtre propre à un
    modèle (`propre_a_un_modele`), que la sonde ne mesure pas, et un refus du
    fournisseur sur une fenêtre connue, dont l'échéance est la sienne. ⚠️ L'horloge est `updated_at` : toute autre écriture
    de la ligne (plafond perso, sandbox, connexion) la rajeunit, ce qui ne fait que
    retarder la revérification — le sens sûr. Ne pas la « corriger » en colonne dédiée
    sans raison."""
    du_compte = ", ".join(f"'{f}'" for f in FENETRES_DU_COMPTE)
    # Un refus du FOURNISSEUR (`limit_epuise`) sur une fenêtre connue garde son
    # échéance : c'est la sienne, et la sonder ne coûterait que des appels — seule une
    # pause de NOTRE seuil dépend d'un réglage qui bouge.
    fraiche = (f" AND ({ab}.{COLONNE_FENETRE} NOT IN ({du_compte}) "
               f"OR ({ab}.limit_epuise AND {ab}.{COLONNE_FENETRE} IS NOT NULL) "
               f"OR {ab}.updated_at > "
               f"NOW() - make_interval(secs => {int(VERIFICATION_S)}))"
               if sonde else "")
    return (f"COALESCE({ab}.statut = '{PLAFOND}' AND {ab}.limit_reset_at > NOW()"
            f"{fraiche}, false)")


def get_subscription(sub: str, famille: str,
                     compte_id: Optional[int] = None) -> Optional[dict]:
    """Un compte d'une personne pour une famille (`compte_id`, sinon le plus ancien),
    ou None."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_CHAMPS} FROM user_model_subscriptions WHERE id = {_CIBLE}",
            _cible(sub, famille, compte_id),
        ).fetchone()
    return dict(row) if row else None


def comptes(sub: str, famille: str) -> list[dict]:
    """Tous les comptes d'une personne pour une famille, du plus ancien au plus récent."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_CHAMPS} FROM user_model_subscriptions "
            f"WHERE sub = %s AND famille = %s ORDER BY id",
            (sub, famille),
        ).fetchall()
    return [dict(r) for r in rows]


def list_subscriptions(sub: str) -> list[dict]:
    """Tous les comptes d'une personne — ce que l'écran « Fournisseurs de modèles »
    affiche. Plusieurs peuvent partager une famille."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_CHAMPS} FROM user_model_subscriptions "
            f"WHERE sub = %s ORDER BY famille, id",
            (sub,),
        ).fetchall()
    return [dict(r) for r in rows]


def _connectes(conn, sub: str, famille: str) -> int:
    """Combien de comptes déjà connectés un jour (un sandbox posé)."""
    return conn.execute(
        "SELECT COUNT(*) AS n FROM user_model_subscriptions "
        "WHERE sub = %s AND famille = %s AND sandbox_id IS NOT NULL",
        (sub, famille)).fetchone()["n"]


def _en_attente(conn, sub: str, famille: str) -> Optional[dict]:
    return conn.execute(
        f"SELECT {_CHAMPS} FROM user_model_subscriptions "
        f"WHERE sub = %s AND famille = %s AND sandbox_id IS NULL "
        f"ORDER BY id DESC LIMIT 1", (sub, famille)).fetchone()


def place_libre(sub: str, famille: str) -> bool:
    """La personne peut-elle avoir un compte connecté de PLUS dans cette famille ? Une
    connexion commencée ne se finit que si oui : le réglage a pu baisser entre-temps."""
    with _connect() as conn:
        return _connectes(conn, sub, famille) < comptes_par_personne()


def compte_en_attente(sub: str, famille: str) -> Optional[dict]:
    """Le compte dont la connexion est EN COURS : ouvert par `POST …/login` (`ouvrir_compte`),
    jamais connecté (aucun sandbox posé), le plus récent. None s'il n'y en a pas, ou si la
    personne n'a plus de place pour lui (`place_libre`)."""
    with _connect() as conn:
        if _connectes(conn, sub, famille) >= comptes_par_personne():
            return None
        row = _en_attente(conn, sub, famille)
    return dict(row) if row else None


def ouvrir_compte(sub: str, famille: str, label: Optional[str] = None) -> dict:
    """Ouvre un compte NEUF, sans sandbox ni connexion (`disconnected`) : la connexion
    le complète (`upsert_sandbox` avec son `compte_id`). Réutilise un compte déjà en
    attente plutôt que d'en empiler un par tentative.

    Au nombre permis par l'instance (`comptes_par_personne`), lève `UnSeulCompte` s'il est
    d'un — et tant que la base garde la clé `(sub, famille)` (révision
    `20270101_2200_abo_comptes_pk` non jouée) —, `TropDeComptes` au-delà."""
    import psycopg
    permis = comptes_par_personne()
    with _connect() as conn, conn.transaction():
        # Le compte des comptes et l'insertion sous un même verrou par personne : deux
        # ouvertures simultanées ne dépassent pas le nombre permis.
        verrou_des_comptes(conn, sub, famille)
        n = _connectes(conn, sub, famille)
        if n >= permis:
            raise (UnSeulCompte if permis == 1 else TropDeComptes)(
                f"{n} compte(s) `{famille}` pour {permis} permis")
        attente = _en_attente(conn, sub, famille)
        if attente is None:
            try:
                with conn.transaction():
                    return dict(conn.execute(
                        f"INSERT INTO user_model_subscriptions (sub, famille, label) "
                        f"VALUES (%s, %s, %s) RETURNING {_CHAMPS}",
                        (sub, famille, label or None)).fetchone())
            except psycopg.errors.UniqueViolation as e:
                if e.diag.constraint_name == INDEX_LABEL:
                    raise NomDejaPris(label) from e
                raise UnSeulCompte(str(e)) from e
    if label and not attente.get("label"):
        return poser_label(sub, famille, label, compte_id=attente["id"]) or dict(attente)
    return dict(attente)


def upsert_sandbox(sub: str, famille: str, sandbox_id: str,
                   compte_id: Optional[int] = None) -> dict:
    """Pose le sandbox d'un compte (`compte_id`, sinon le plus ancien), sans toucher à
    son état ; sans aucun compte, en crée un.

    ⚠️ Le statut n'est PAS remis à `connected` ici : poser un sandbox n'est pas
    s'y connecter. C'est la sonde (`claude auth status`, rapportée par
    `marquer_statut`) qui l'établit — elle seule a vu une session valide.

    ⚠️ Plus d'`ON CONFLICT (sub, famille)` : cette clé n'est plus unique (révision
    `20270101_2200_abo_comptes_pk`)."""
    with _connect() as conn, conn.transaction():
        # Sans compte nommé, deux connexions simultanées n'en créent qu'un.
        verrou_des_comptes(conn, sub, famille)
        row = conn.execute(
            f"""UPDATE user_model_subscriptions
                   SET sandbox_id = %s, updated_at = NOW()
                 WHERE id = {_CIBLE}
             RETURNING {_CHAMPS}""",
            (sandbox_id, *_cible(sub, famille, compte_id)),
        ).fetchone()
        if row is None and compte_id is None:
            row = conn.execute(
                f"""INSERT INTO user_model_subscriptions (sub, famille, sandbox_id)
                         VALUES (%s, %s, %s) RETURNING {_CHAMPS}""",
                (sub, famille, sandbox_id),
            ).fetchone()
    if row is None:
        raise LookupError(f"aucun compte {compte_id} `{famille}` pour cette personne")
    return dict(row)


def poser_label(sub: str, famille: str, label: Optional[str],
                compte_id: Optional[int] = None) -> Optional[dict]:
    """Nomme un compte (`None` : retire le nom). Ne crée rien. Lève `NomDejaPris` si un
    autre compte de la personne porte ce nom : l'index tranche, jamais une lecture avant.

    ⚠️ `updated_at` ne bouge pas : il date l'ÉTAT (`marquer_statut`, `pause_en_vigueur`),
    et renommer un compte ne dit rien de son forfait."""
    import psycopg
    try:
        with _connect() as conn, conn.transaction():
            row = conn.execute(
                f"""UPDATE user_model_subscriptions SET label = %s
                     WHERE id = {_CIBLE} RETURNING {_CHAMPS}""",
                ((label or None), *_cible(sub, famille, compte_id)),
            ).fetchone()
    except psycopg.errors.UniqueViolation as e:
        raise NomDejaPris(label) from e
    return dict(row) if row else None


def marquer_statut(sub: str, famille: str, statut: str, *,
                   plan: Optional[str] = None, method: Optional[str] = None,
                   limit_reset_at: Optional[Any] = None,
                   epuise: bool = False,
                   utilisation: Optional[float] = None,
                   fenetre: Optional[str] = None,
                   ok: bool = False,
                   observe: bool = False,
                   compte_id: Optional[int] = None,
                   prise_le: Optional[str] = None) -> Optional[dict]:
    """Écrit l'état observé du compte `compte_id` (sinon le plus ancien de la personne).
    Ne crée RIEN : sans sandbox, il n'y a rien à
    décrire, et une ligne née d'un rapport de worker serait une connexion qui
    n'a jamais eu lieu.

    ⚠️ `observe=True` = cet état a été OBSERVÉ par un worker, pas VOULU par la
    personne — et une observation ne défait JAMAIS une déconnexion (revue du
    21/09/2026). Le cas est banal : elle se déconnecte pendant qu'un de ses
    travaux tourne, et la conclusion de ce travail la remettait `connected` — ou
    `paused_limit`, servable dès l'échéance passée. Son « non » était annulé par
    un travail parti avant lui. La garde vit ICI, dans l'écriture, pour qu'aucun
    appelant ne puisse l'oublier ; seuls les gestes de la personne (connexion,
    déconnexion) écrivent sans elle. Rend `None` quand elle a mordu.

    `prise_le` (avec `observe`) = quand le travail qui rapporte a été PRIS. Plusieurs runs
    d'un même abonnement finissent dans n'importe quel ordre (`runner_jobs.
    runs_par_compte`), et le dernier à conclure effaçait ce qu'un autre venait de voir.
    Un état écrit APRÈS cette prise (`updated_at`) tient donc :

    - contre un SUCCÈS : `needs_login`, et une pause à l'échéance future ;
    - contre une PAUSE : `needs_login`, et une pause en vigueur plus FORTE — un refus du
      fournisseur avant un seuil de chez nous, puis l'échéance la plus lointaine, puis la
      part la plus chargée. L'ordre d'arrivée ne change pas le résultat ;
    - contre `needs_login` : rien. La ferme le lit à la FIN du run (`claude auth
      status`), pas à la prise : c'est toujours l'observation la plus fraîche.

    Un travail pris après l'état le remplace comme avant : la sonde (`op=forfait`) lève
    une pause ancienne, un run lève une pause échue. Sans `prise_le` (travail pris avant
    ce champ), rien n'est comparé. ⚠️ Quand la garde mord, RIEN ne s'écrit, `last_ok_at`
    et `updated_at` compris : rajeunir l'un rouvrirait une alerte de déconnexion
    (`alertes_agents`), l'autre retarderait la revérification de la pause.

    ⚠️ `updated_at` bouge aussi sans changement d'état (`poser_limite`, `upsert_sandbox`).
    Un succès pris juste avant est alors ignoré à tort, sans suite durable : le prochain
    travail servi, donc pris après, lève la pause. Le sens sûr, comme `pause_en_vigueur`.

    `plan` / `method` : ce que la sonde a lu (`Max`, `claude.ai`). `None` laisse la
    valeur d'avant — un worker qui rapporte un plafond ne sait rien du palier.

    ⚠️ `limit_reset_at` s'écrit TOUJOURS avec le statut `paused_limit`, y compris
    à `None` : une échéance dépassée qu'on garderait ferait sauter la personne
    dans la réservation pour toujours (`claim_next_job` lit `limit_reset_at >
    NOW()`), et une échéance sans statut ne freine rien.

    `epuise` / `utilisation` : ce qui a posé la pause (`paused_limit` seulement,
    remis à FALSE / NULL par tout autre statut) — le fournisseur a refusé, ou la
    part de la fenêtre la plus chargée. Le repli vers la clé d'une org les relit
    (`runner_jobs.PAUSE_POUR_L_ORG`) : il n'en part que si le forfait est épuisé, ou
    si le seuil de l'org du TRAVAIL est lui-même dépassé.

    `fenetre` : la fenêtre dont la pause attend l'échéance (`COLONNE_FENETRE`), `None`
    quand on ne la connaît pas — et c'est alors seulement que la sonde la revérifie."""
    en_vigueur = f"statut = '{PLAFOND}' AND limit_reset_at > NOW()"
    # Dans le WHERE de l'écriture, jamais une lecture avant : deux conclusions simultanées
    # se suivent sur le verrou de la ligne, et la seconde relit ce que la première a écrit.
    with _connect() as conn:
        row = conn.execute(
            f"""UPDATE user_model_subscriptions
                   SET statut = %s,
                       plan = COALESCE(%s, plan),
                       method = COALESCE(%s, method),
                       limit_reset_at = CASE WHEN %s = '{PLAFOND}' THEN %s::timestamptz
                                             ELSE NULL END,
                       limit_epuise = %s = '{PLAFOND}' AND %s::boolean,
                       limit_utilisation = CASE WHEN %s = '{PLAFOND}'
                                                THEN %s::double precision END,
                       limit_fenetre = CASE WHEN %s = '{PLAFOND}' THEN %s::text END,
                       last_ok_at = CASE WHEN %s THEN NOW() ELSE last_ok_at END,
                       updated_at = NOW()
                 WHERE id = {_CIBLE}
                   AND (NOT %s::boolean OR statut <> '{DECONNECTE}')
                   AND (NOT %s::boolean OR %s::timestamptz IS NULL
                        OR updated_at <= %s::timestamptz
                        OR NOT COALESCE(CASE %s::text
                            WHEN '{CONNECTE}' THEN
                                 statut = '{A_RECONNECTER}' OR ({en_vigueur})
                            WHEN '{PLAFOND}' THEN
                                 statut = '{A_RECONNECTER}' OR ({en_vigueur}
                                 AND (limit_epuise, limit_reset_at,
                                      COALESCE(limit_utilisation, 0))
                                   > (%s::boolean,
                                      COALESCE(%s::timestamptz, '-infinity'),
                                      COALESCE(%s::double precision, 0)))
                            ELSE FALSE END, FALSE))
             RETURNING {_CHAMPS}""",
            (statut, plan, method, statut, limit_reset_at, statut, bool(epuise),
             statut, utilisation, statut, fenetre, bool(ok),
             *_cible(sub, famille, compte_id),
             bool(observe), bool(observe), prise_le, prise_le, statut,
             bool(epuise), limit_reset_at, utilisation),
        ).fetchone()
    return dict(row) if row else None


def poser_limite(sub: str, famille: str, limite_pct: Optional[int],
                 compte_id: Optional[int] = None) -> Optional[dict]:
    """Pose (ou retire, `None`) le plafond PERSO d'une personne sur UN de ses comptes
    (`compte_id`, sinon le plus ancien) — un plafond par compte. Ne crée
    rien : sans abonnement, il n'y a rien à plafonner — rend `None`.

    Le plafond s'applique au PROCHAIN rapport de forfait (`_abonnement.noter_rapport`),
    jamais au run en cours — sauf pour LEVER une pause qu'il ne justifie plus
    (28/10/2026) : posée par le seul seuil (`limit_epuise` faux) à une charge que le
    nouveau plafond tolère, elle attendait sinon l'échéance de la fenêtre, sept jours
    pour la semaine (mesuré : 27 % sous un plafond de 25 %, relevé à 75 %, en pause
    jusqu'à la réinitialisation hebdomadaire). Un refus du fournisseur, lui, reste :
    le plafond n'y peut rien. Retirer le plafond perso (`None`) ne lève rien — le
    seuil retombe sur celui de l'org, que cette écriture ne lit pas."""
    with _connect() as conn:
        row = conn.execute(
            f"""UPDATE user_model_subscriptions
                   SET limite_pct = %s, updated_at = NOW()
                 WHERE id = {_CIBLE}
             RETURNING {_CHAMPS}""",
            (limite_pct, *_cible(sub, famille, compte_id)),
        ).fetchone()
        if row and limite_pct is not None:
            levee = conn.execute(
                f"""UPDATE user_model_subscriptions
                       SET statut = '{CONNECTE}', limit_reset_at = NULL,
                           limit_epuise = FALSE, limit_utilisation = NULL,
                           limit_fenetre = NULL, updated_at = NOW()
                     WHERE id = %s
                       AND statut = '{PLAFOND}' AND NOT limit_epuise
                       AND limit_utilisation IS NOT NULL
                       AND limit_utilisation < LEAST(%s, {LIMITE_PERSO_MAX}) / 100.0
                 RETURNING {_CHAMPS}""",
                (row["id"], limite_pct),
            ).fetchone()
            row = levee or row
    return dict(row) if row else None


def oublier(sub: str, famille: str, compte_id: Optional[int] = None) -> Optional[str]:
    """Efface UN compte (`compte_id`, sinon le plus ancien) et rend le sandbox à
    détruire, s'il y en avait un.

    ⚠️ L'ordre importe : la ligne part d'abord, la destruction suit côté
    infrastructure. Une destruction qui échoue laisse un sandbox orphelin —
    coûteux, mais muet ; l'inverse laisserait une personne « connectée » sur un sandbox
    à sable qui n'existe plus, donc des travaux réservés qui ne tourneront jamais."""
    from .org_subscription_pool import oublier_prets
    with _connect() as conn:
        row = conn.execute(
            f"DELETE FROM user_model_subscriptions WHERE id = {_CIBLE} "
            "RETURNING id, sandbox_id",
            _cible(sub, famille, compte_id),
        ).fetchone()
        if row is None:
            return None
        # Ses PRÊTS aux pools d'org partent avec lui, dans la même transaction : un
        # abonnement reconnecté plus tard ne reprête rien sans un nouveau geste.
        oublier_prets(sub, famille, conn=conn, compte_id=row["id"])
        # Et les orgs où il servait : se reconnecter les rouvre une à une.
        conn.execute("DELETE FROM user_model_subscription_orgs "
                     "WHERE subscription_id = %s", (row["id"],))
    return dict(row).get("sandbox_id")


def retirer_les_lignes_sans_compte(conn, table: str, sub: str, famille: str) -> None:
    """Retire de `table` (prêts ou ouvertures) les lignes de la personne qui ne désignent
    AUCUN compte : jamais rempli, ou un compte effacé depuis (une fusion jouée par une
    version d'avant les comptes). Inertes, elles ne servaient rien, mais empêchaient d'en
    poser une vraie."""
    conn.execute(
        f"DELETE FROM {table} t WHERE t.sub = %s AND t.famille = %s "
        "AND NOT EXISTS (SELECT 1 FROM user_model_subscriptions c "
        "                 WHERE c.id = t.subscription_id)", (sub, famille))


# ── où l'abonnement sert (`user_model_subscription_orgs`) ───────────────────
def orgs_servies(sub: str, famille: str, compte_id: Optional[int] = None) -> list[int]:
    """Les orgs où un compte de `sub` (`compte_id`, sinon le plus ancien) sert ses
    agents (mode personnel).

    Seulement celles dont `sub` est TOUJOURS membre — la même règle que la
    réservation (`runner_jobs._ouvert_ici`) : une org quittée ne sert plus,
    ne se rend plus, et ne bloque donc pas le PATCH qui renvoie l'ensemble."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT u.org_id FROM user_model_subscription_orgs u "
            "JOIN org_members om ON om.org_id = u.org_id AND om.sub = u.sub "
            f"WHERE u.subscription_id = {_CIBLE} ORDER BY u.org_id",
            _cible(sub, famille, compte_id)).fetchall()
    return [r["org_id"] for r in rows]


def comptes_ouverts_dans(sub: str, famille: str, org_id: Optional[int]) -> list[dict]:
    """Les comptes de `sub` ouverts dans `org_id` (`sub` toujours membre), du plus
    ancien au plus récent. Sans org : tous ses comptes de la famille."""
    if org_id is None:
        return comptes(sub, famille)
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {', '.join('ab.' + c.strip() for c in _CHAMPS.split(','))} "
            "FROM user_model_subscriptions ab "
            "JOIN user_model_subscription_orgs u ON u.subscription_id = ab.id "
            "JOIN org_members om ON om.org_id = u.org_id AND om.sub = u.sub "
            "WHERE ab.sub = %s AND ab.famille = %s AND u.org_id = %s ORDER BY ab.id",
            (sub, famille, org_id)).fetchall()
    return [dict(r) for r in rows]


def sert_dans(sub: str, famille: str, org_id: Optional[int]) -> bool:
    """Un compte de `sub` sert-il dans `org_id` ? Un travail sans org (aucun
    aujourd'hui pour un agent hébergé) n'est pas borné ici."""
    if org_id is None:
        return True
    with _connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM user_model_subscription_orgs u "
            "JOIN user_model_subscriptions ab ON ab.id = u.subscription_id "
            "WHERE ab.sub = %s AND ab.famille = %s AND u.org_id = %s LIMIT 1",
            (sub, famille, org_id)).fetchone()
    return row is not None


def poser_orgs_servies(sub: str, famille: str, org_ids,
                       compte_id: Optional[int] = None) -> list[int]:
    """Remplace l'ensemble des orgs où un compte (`compte_id`, sinon le plus ancien)
    sert. Une org retirée vaut pour le travail SUIVANT : le run en cours finit. Sans
    compte, ne pose rien."""
    voulus = sorted({int(o) for o in org_ids})
    with _connect() as conn:
        cible = conn.execute(f"SELECT {_CIBLE} AS id",
                             _cible(sub, famille, compte_id)).fetchone()["id"]
        if cible is None:
            return []
        conn.execute(
            "DELETE FROM user_model_subscription_orgs "
            "WHERE subscription_id = %s AND NOT (org_id = ANY(%s))",
            (cible, voulus))
        # Tant que la clé `(sub, famille, org_id)` tient, une ouverture inerte ferait taire
        # l'`INSERT` ci-dessous.
        retirer_les_lignes_sans_compte(conn, "user_model_subscription_orgs", sub, famille)
        for org_id in voulus:
            conn.execute(
                "INSERT INTO user_model_subscription_orgs "
                "(sub, famille, org_id, subscription_id) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (sub, famille, org_id, cible))
    return voulus
