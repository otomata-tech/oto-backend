"""Le POOL d'org des abonnements : le MODE de l'org, et les PRÊTS de ses membres.

Deux tables (`db/schema/runs.py::MODEL_SUBSCRIPTION_POOL`) :

- `org_model_subscription_modes` — une ligne par (org, famille) qui a réglé son mode
  (ou son seul repli API : `mode` NULL). Sans mode réglé, le pool COMPLÈTE :
  l'abonnement du demandeur sert s'il le peut, le pool sert les autres — cf.
  `sql_par_le_pool` ;
- `user_model_subscription_loans` — une ligne par (COMPTE, org) : ce membre prête ce
  compte au pool de CETTE org. Opt-in, par compte et par org. Chaque compte prêté est
  un prêteur du pool : une personne qui en prête deux tient deux places.

La réservation (`runner_jobs.claim_next_job`) lit les deux tables en SQL ; ce module
porte les lectures et écritures des surfaces (réglage d'org, écran de la personne) et
celle de la pose (`taille_du_pool_a_la_pose` — PAS `taille_du_pool`, qui juge ce qui
peut servir à la seconde près ; voir leurs docstrings).

⚠️ Aucune session, aucun secret ici, comme dans `user_subscriptions` : un prêt dit
QUEL sandbox peut servir, jamais comment s'y connecter.
"""
from __future__ import annotations

import os
from typing import Iterable, Optional

from psycopg.types.json import Jsonb

from .. import interrupteurs, runner_models
from ._conn import _connect
from .user_subscriptions import (_CIBLE, _cible, pause_en_vigueur,
                                 retirer_les_lignes_sans_compte)

PERSONNEL = "personnel"
POOL = "pool"
MODES = (PERSONNEL, POOL)

# Un prêteur SERVABLE : abonnement avec sandbox, connecté — ou au plafond dont
# l'échéance est passée ou inconnue, exactement comme la clause « la personne qui ne
# peut pas servir attend » de la réservation (sans échéance connue, rien ne freine).
# `ab` = `user_model_subscriptions`. Une seule écriture, lue par la pose ET la file.
def preteur_servable(sonde: bool = False) -> str:
    """`PRETEUR_SERVABLE`, pour un worker qui sonde le forfait (`pause_en_vigueur`)."""
    return ("ab.sandbox_id IS NOT NULL "
            "AND ab.statut IN ('connected', 'paused_limit') "
            f"AND NOT {pause_en_vigueur('ab', sonde)}")


PRETEUR_SERVABLE = preteur_servable()

# Le prêt `l` vaut : son COMPTE existe, et son auteur est TOUJOURS membre de
# l'org. Quitter l'org rend le prêt inerte sans qu'aucun chemin de départ n'ait à
# penser à lui.
PRET_VIVANT = (
    "JOIN user_model_subscriptions ab ON ab.id = l.subscription_id "
    "JOIN org_members om ON om.org_id = l.org_id AND om.sub = l.sub")


def get_mode(org_id: Optional[int], famille: str) -> Optional[dict]:
    """La ligne de réglage de l'org pour cette famille, ou None. Son `mode` peut être
    NULL : une ligne née du seul repli API n'a choisi aucun mode."""
    if not org_id:
        return None
    with _connect() as conn:
        row = conn.execute(
            "SELECT org_id, famille, mode, repli_api, updated_at, updated_by, "
            "       repli_cle_plateforme, repli_cle_plateforme_by, repli_cle_plateforme_at, "
            "       repli_quand, repli_quand_by, repli_quand_at, "
            "       repli_modeles, repli_modeles_by, repli_modeles_at "
            "FROM org_model_subscription_modes WHERE org_id = %s AND famille = %s",
            (org_id, famille)).fetchone()
    return dict(row) if row else None


def mode_regle(org_id: Optional[int], famille: str) -> Optional[str]:
    """Le mode que l'org a CHOISI (`personnel` ou `pool`), ou None : rien choisi."""
    return (get_mode(org_id, famille) or {}).get("mode")


def en_pool(org_id: Optional[int], famille: str) -> bool:
    """L'org a-t-elle CHOISI le pool exclusif ? Un réglage d'admin. Sans choix, le pool
    ne sert que ceux dont l'abonnement ne sert pas (`sql_par_le_pool`) — la question
    se pose alors par travail, jamais pour toute l'org."""
    return mode_regle(org_id, famille) == POOL


#: Un prêt qui compte pour qu'une FLOTTE sans mode réglé passe par le pool : vivant
#: (`PRET_VIVANT`), sandbox posé, connecté ou au plafond QUELLE QUE SOIT son échéance —
#: les mêmes prêteurs que `taille_du_pool_a_la_pose`. Une flotte n'a pas d'autre voie :
#: sur la voie personnelle, la remise l'ARRÊTE (`_FLOTTE_HORS_POOL`). Un prêteur au
#: plafond la fait donc attendre son échéance, il ne la tue pas.
PRET_POUR_UNE_FLOTTE = ("ab.sandbox_id IS NOT NULL "
                        "AND ab.statut IN ('connected', 'paused_limit')")


def sql_propre_sert(sub: str, famille: str, ouvert_ici, sonde: bool = False) -> str:
    """SQL : un compte du demandeur `sub` peut-il servir ce travail — il existe,
    ouvert dans son org (`ouvert_ici(alias)`, l'expression de `runner_jobs`, par
    compte), ni à reconnecter, ni déconnecté, ni en pause qui freine
    (`pause_en_vigueur`, avec la même `sonde` que la réservation) ? La négation de ce
    qui fait ATTENDRE un travail sur la voie personnelle. Un compte occupé (un travail
    en vol) SERT : il sera libre au travail suivant, le pool n'a pas à le remplacer."""
    return f"""EXISTS (
                SELECT 1 FROM user_model_subscriptions ab
                 WHERE ab.sub = {sub} AND ab.famille = {famille}
                   AND ab.statut NOT IN ('needs_login', 'disconnected')
                   AND NOT {pause_en_vigueur('ab', sonde)}
                   AND {ouvert_ici('ab')})"""


def sql_par_le_pool(org: str, famille: str, flotte: str, propre_sert: str,
                    sonde: bool = False) -> str:
    """SQL : ce travail passe-t-il par le POOL de son org ? `org`, `famille` et
    `flotte` (« le travail est d'une flotte ») sont des expressions SQL ;
    `propre_sert` vient de `sql_propre_sert`.

    - Mode `pool` réglé : toujours (pool exclusif, un réglage d'admin).
    - Mode `personnel` réglé : jamais.
    - Rien réglé — le défaut (revue du 19/10/2026) : le pool COMPLÈTE. Un membre
      dont l'abonnement sert le garde ; le pool sert les autres (pas d'abonnement
      ouvert ici, à reconnecter, ou au plafond) s'il a un prêteur SERVABLE
      maintenant (`preteur_servable`) : un prêt déconnecté, à reconnecter ou au
      plafond ne compte pas, et ne fait attendre personne. Une flotte appartient à
      l'org : elle passe par le pool dès qu'un prêt pourra la servir
      (`PRET_POUR_UNE_FLOTTE`) ; sans aucun, elle reste sur la voie personnelle, où
      la remise la refuse en le disant.

    Prêter ne demande aucun admin ; passer l'org en pool exclusif, si."""
    def _un_pret(clause: str) -> str:
        return f"""EXISTS (SELECT 1 FROM user_model_subscription_loans l {PRET_VIVANT}
                            WHERE l.org_id = {org} AND l.famille = {famille}
                              AND {clause})"""
    return f"""(CASE (SELECT m.mode FROM org_model_subscription_modes m
                       WHERE m.org_id = {org} AND m.famille = {famille})
                 WHEN 'pool' THEN TRUE
                 WHEN 'personnel' THEN FALSE
                 ELSE {org} IS NOT NULL AND CASE
                        WHEN {flotte} THEN {_un_pret(PRET_POUR_UNE_FLOTTE)}
                        ELSE NOT {propre_sert} AND {_un_pret(preteur_servable(sonde))}
                      END
               END)"""


ENV_REPLI_PAR_DEFAUT = "OTO_REPLI_API_PAR_DEFAUT"


def repli_api_par_defaut() -> bool:
    """Le repli d'une org qui ne l'a jamais réglé : un choix de l'INSTANCE
    (`ENV_REPLI_PAR_DEFAUT`, décision du 08/10/2026). Fermé si elle ne déclare rien —
    les clés d'org déposées l'ont été pour des agents API, et y déplacer des travaux
    d'abonnement serait une dépense que personne n'a demandée (décision du 28/09) ;
    ouvert sur une instance qui le déclare. Lu à chaque appel, sans redémarrage ; une
    valeur illisible lève (`interrupteurs`)."""
    return interrupteurs.oui_non(ENV_REPLI_PAR_DEFAUT,
                                 os.environ.get("OTO_REPLI_API_PAR_DEFAUT"))


def repli_api_actif(org_id: Optional[int], famille: str) -> bool:
    """Un travail d'abonnement épuisé de cette org rejoue-t-il sur SA clé API plutôt
    que d'attendre la réinitialisation (OTO-130) ? Le réglage de l'org s'il existe,
    sinon le défaut de l'instance (`repli_api_par_defaut`).

    Le repli exige toujours que l'org ait dit « je paie » : sa clé déposée
    (`runner_jobs._cle_ok_pour_repli`), ou — sur une instance qui le permet — son
    réglage `repli_cle_plateforme` (19/11/2026). Sans l'un ni l'autre, rien ne change ;
    et ce booléen-ci reste la porte : fermé, aucun des deux ne replie. La réservation
    lit la même règle en SQL, avec le MÊME
    défaut passé en paramètre (`runner_jobs.candidats_repli_abonnement`) ; cette
    lecture sert l'écran."""
    ligne = get_mode(org_id, famille)
    return repli_api_par_defaut() if ligne is None else bool(ligne["repli_api"])


def set_repli_api(org_id: int, famille: str, actif: bool, par: Optional[str]) -> dict:
    """Ouvre ou referme le repli API de cette org. Fait NAÎTRE la ligne SANS mode
    (NULL) si l'org n'en a jamais réglé : rien ne change d'autre que l'interrupteur,
    le pool continue de compléter (`sql_par_le_pool`).

    ⚠️ Exige la révision `20261024_1100_pool_sans_mode` (la colonne accepte NULL) : elle
    se joue AVANT ce code."""
    sql = ("INSERT INTO org_model_subscription_modes "
           "  (org_id, famille, mode, repli_api, updated_by) "
           "VALUES (%s, %s, %s, %s, %s) "
           "ON CONFLICT (org_id, famille) DO UPDATE "
           "   SET repli_api = EXCLUDED.repli_api, updated_at = NOW(), "
           "       updated_by = EXCLUDED.updated_by "
           "RETURNING org_id, famille, mode, repli_api, updated_at, updated_by")
    with _connect() as conn:
        row = conn.execute(sql, (org_id, famille, None, bool(actif), par)).fetchone()
    return dict(row)


ENV_REPLI_CLE_PLATEFORME_PERMIS = "OTO_REPLI_CLE_PLATEFORME_PERMIS"


def repli_cle_plateforme_permis() -> bool:
    """L'INSTANCE permet-elle qu'un travail d'abonnement au plafond rejoue sur la clé de
    PLATEFORME (19/11/2026, `docs/repli-cle-plateforme.md`) ? Fermé si elle ne déclare
    rien : une instance qui ne refacture pas sa clé partagée ne doit pas offrir ce
    réglage — l'org y lirait « je paie » là où personne ne facture. Fermé, le réglage ne
    s'ouvre pas (refus nommé à la capacité) et un réglage déjà ouvert est IGNORÉ par le
    repli. Lu à chaque appel, sans redémarrage ; une valeur illisible lève
    (`interrupteurs`)."""
    return interrupteurs.oui_non(ENV_REPLI_CLE_PLATEFORME_PERMIS,
                                 os.environ.get("OTO_REPLI_CLE_PLATEFORME_PERMIS"))


def set_repli_cle_plateforme(org_id: int, famille: str, actif: bool,
                             par: Optional[str]) -> dict:
    """Ouvre ou referme, pour cette org, le repli sur la clé de PLATEFORME : le second
    moyen de dire « je paie » (19/11/2026). Qui (`par`) et quand s'écrivent sur des
    colonnes à lui, jamais sur `updated_by`, qui appartient au mode.

    ⚠️ Une ligne qui NAÎT ici n'a rien choisi du repli API ni du mode : `mode` NULL (le
    pool continue de compléter) et `repli_api` au DÉFAUT DE L'INSTANCE, comme
    `poser_mode`. La colonne a beau valoir `FALSE` par défaut, naître à `FALSE` sur une
    instance ouverte FERMERAIT le repli de l'org par effet de bord — l'inverse de ce
    qu'elle vient de demander. Une ligne existante garde son `repli_api`.

    La permission de l'instance se juge à la capacité (refus nommé), pas ici."""
    with _connect() as conn:
        row = conn.execute(
            """INSERT INTO org_model_subscription_modes
                           (org_id, famille, mode, repli_api, repli_cle_plateforme,
                            repli_cle_plateforme_by, repli_cle_plateforme_at)
                    VALUES (%s, %s, NULL, %s, %s, %s, NOW())
               ON CONFLICT (org_id, famille) DO UPDATE
                       SET repli_cle_plateforme = EXCLUDED.repli_cle_plateforme,
                           repli_cle_plateforme_by = EXCLUDED.repli_cle_plateforme_by,
                           repli_cle_plateforme_at = NOW()
            RETURNING org_id, famille, mode, repli_api, repli_cle_plateforme,
                      repli_cle_plateforme_by, repli_cle_plateforme_at""",
            (org_id, famille, repli_api_par_defaut(), bool(actif), par)).fetchone()
    return dict(row)


#: QUAND un travail d'abonnement se replie (22/11/2026, `docs/repli-cle-plateforme.md`
#: §Quand se replier) — le choix de l'org, une valeur de `repli_quand` :
#: - `plafond` (le défaut, et toute org qui n'a rien réglé) : seulement un forfait au
#:   plafond, la règle d'OTO-130 à l'identique ;
#: - `plafond_ou_deconnexion` : AUSSI un abonnement déconnecté ou à reconnecter — celui du
#:   demandeur, ou tous les prêteurs du pool (`runner_jobs._jointures_de_repli`).
#: Il ne choisit ni le repli (`repli_api` reste la porte) ni le payeur. ⚠️ Il n'existe
#: que sur une instance qui permet le repli sur la clé de plateforme
#: (`repli_cle_plateforme_permis`, décision du 15/12/2026) : ailleurs, ni sa route ne
#: l'écrit, ni le repli ne le lit.
REPLI_AU_PLAFOND = "plafond"
REPLI_AUSSI_DECONNECTE = "plafond_ou_deconnexion"
REPLI_QUAND = (REPLI_AU_PLAFOND, REPLI_AUSSI_DECONNECTE)


def set_repli_quand(org_id: int, famille: str, quand: str, par: Optional[str]) -> dict:
    """Pose QUAND les travaux d'abonnement de cette org se replient (22/11/2026). Qui
    (`par`) et quand s'écrivent sur des colonnes à lui, jamais sur `updated_by`, qui
    appartient au mode.

    ⚠️ Une ligne qui NAÎT ici n'a rien choisi du repli API ni du mode, comme
    `set_repli_cle_plateforme` : `mode` NULL (le pool continue de compléter) et
    `repli_api` au DÉFAUT DE L'INSTANCE — naître à `FALSE` fermerait le repli de l'org par
    effet de bord. Une ligne existante garde son `repli_api` et son payeur.

    La permission de l'instance se juge à la capacité (route absente), pas ici."""
    if quand not in REPLI_QUAND:
        raise ValueError(f"repli_quand hors contrat : {quand!r}")
    with _connect() as conn:
        row = conn.execute(
            """INSERT INTO org_model_subscription_modes
                           (org_id, famille, mode, repli_api, repli_quand, repli_quand_by,
                            repli_quand_at)
                    VALUES (%s, %s, NULL, %s, %s, %s, NOW())
               ON CONFLICT (org_id, famille) DO UPDATE
                       SET repli_quand = EXCLUDED.repli_quand,
                           repli_quand_by = EXCLUDED.repli_quand_by,
                           repli_quand_at = NOW()
            RETURNING org_id, famille, mode, repli_api, repli_quand, repli_quand_by,
                      repli_quand_at""",
            (org_id, famille, repli_api_par_defaut(), quand, par)).fetchone()
    return dict(row)


def modele_de_repli(org_id: Optional[int], famille: str,
                    modele: Optional[str]) -> Optional[str]:
    """Le modèle où CETTE org replie `modele` (22/12/2026) : celui qu'elle a choisi, sinon
    le même palier chez Anthropic (`runner_models.repli_api`). ⚠️ Interrupteur d'instance
    éteint (`repli_cle_plateforme_permis`) : un choix resté posé est ignoré, comme
    `repli_quand`. La réservation lit la même règle en SQL (`runner_jobs._ARRIVEE`)."""
    ligne = get_mode(org_id, famille) if repli_cle_plateforme_permis() else None
    return (((ligne or {}).get("repli_modeles") or {}).get(modele)
            or runner_models.repli_api(modele))


def set_repli_modeles(org_id: int, famille: str, modeles: dict[str, str],
                      par: Optional[str]) -> dict:
    """Pose VERS QUEL MODÈLE chaque modèle d'abonnement de cette org se replie (22/12/2026,
    `docs/repli-cle-plateforme.md` §Vers quel modèle) — toute la correspondance, qui
    remplace l'ancienne ; un modèle absent se replie au même palier. Qui (`par`) et quand
    s'écrivent sur des colonnes à lui, jamais sur `updated_by`.

    ⚠️ Une ligne qui NAÎT ici n'a rien choisi d'autre, comme `set_repli_quand` : `mode`
    NULL et `repli_api` au DÉFAUT DE L'INSTANCE. La permission de l'instance se juge à la
    capacité (route absente), pas ici."""
    for source, cible in modeles.items():
        if (source not in runner_models.MODELES_PERSONNELS
                or cible not in runner_models.MODELES_DE_REPLI_AU_CHOIX):
            raise ValueError(f"repli hors contrat : {source!r} vers {cible!r}")
    with _connect() as conn:
        row = conn.execute(
            """INSERT INTO org_model_subscription_modes
                           (org_id, famille, mode, repli_api, repli_modeles,
                            repli_modeles_by, repli_modeles_at)
                    VALUES (%s, %s, NULL, %s, %s, %s, NOW())
               ON CONFLICT (org_id, famille) DO UPDATE
                       SET repli_modeles = EXCLUDED.repli_modeles,
                           repli_modeles_by = EXCLUDED.repli_modeles_by,
                           repli_modeles_at = NOW()
            RETURNING org_id, famille, mode, repli_api, repli_modeles,
                      repli_modeles_by, repli_modeles_at""",
            (org_id, famille, repli_api_par_defaut(), Jsonb(modeles), par)).fetchone()
    return dict(row)


def poser_mode(org_id: int, famille: str, mode: str, par: str) -> dict:
    if mode not in MODES:
        raise ValueError(f"mode hors contrat : {mode!r}")
    with _connect() as conn:
        row = conn.execute(
            # Une ligne qui NAÎT ici n'a rien choisi du repli : elle naît au défaut de
            # l'instance, comme l'absence de ligne. Un réglage existant n'est pas touché.
            """INSERT INTO org_model_subscription_modes
                           (org_id, famille, mode, repli_api, updated_by)
                    VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (org_id, famille) DO UPDATE
                       SET mode = EXCLUDED.mode, updated_by = EXCLUDED.updated_by,
                           updated_at = NOW()
            RETURNING org_id, famille, mode, updated_at, updated_by""",
            (org_id, famille, mode, repli_api_par_defaut(), par)).fetchone()
    return dict(row)


def taille_du_pool(org_id: int, famille: str) -> int:
    """Combien de membres de l'org lui prêtent un abonnement SERVABLE (connecté, ou
    au plafond) — ce que la pose exige non nul, et ce que le réglage d'org montre."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM user_model_subscription_loans l {PRET_VIVANT} "
            f"WHERE l.org_id = %s AND l.famille = %s AND {PRETEUR_SERVABLE}",
            (org_id, famille)).fetchone()
    return int(row["n"]) if row else 0


def taille_du_pool_a_la_pose(org_id: int, famille: str) -> int:
    """Combien de membres prêtent un abonnement qui POURRA servir — connecté, ou au
    plafond QUEL QUE SOIT son échéance. `PRETEUR_SERVABLE` sans sa clause d'échéance.

    ⚠️ La pose et la RÉSERVATION ne posent pas la même question, et les confondre a
    bloqué une org réelle (27/09/2026). La réservation demande « qui peut servir CE
    travail, maintenant ? » — un prêteur au plafond non échu est sauté, le travail
    attend. La pose demande « cet agent pourra-t-il tourner un jour ? » — et un
    plafond est TEMPORAIRE : il tombe à son échéance, l'agent partira. Refuser la
    pose parce que l'unique prêteur est au plafond jusqu'à demain matin, c'est
    refuser pour une raison qui aura disparu avant la prochaine occurrence.

    C'est déjà la règle en mode PERSONNEL, où `servable()` rend `True` pour un
    `paused_limit` quelle que soit son échéance, délibérément. Le pool s'aligne :
    seule l'ABSENCE durable (personne ne prête, ou tous déconnectés / sans sandbox)
    refuse la pose — `subscription_pool_empty` veut dire « ça ne tournera jamais »,
    pas « pas tout de suite »."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM user_model_subscription_loans l {PRET_VIVANT} "
            f"WHERE l.org_id = %s AND l.famille = %s AND {PRET_POUR_UNE_FLOTTE}",
            (org_id, famille)).fetchone()
    return int(row["n"]) if row else 0


def taille_totale_du_pool(org_id: int, famille: str) -> int:
    """Combien de membres de l'org lui prêtent un abonnement, SERVABLE ou pas —
    à distinguer de `taille_du_pool` (0 est ambigu : personne ne prête, ou tout
    le monde est momentanément au plafond ?). Sert au DIAGNOSTIC d'une
    péremption (`capabilities._abonnement.raison_de_peremption`, 27/09/2026),
    jamais à une garde de pose — celle-ci lit `taille_du_pool_a_la_pose`."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM user_model_subscription_loans l {PRET_VIVANT} "
            f"WHERE l.org_id = %s AND l.famille = %s",
            (org_id, famille)).fetchone()
    return int(row["n"]) if row else 0


def pool_au_plafond(org_id: int, famille: str, depot: Optional[str]) -> dict:
    """Ce qui retient un pool AU PLAFOND, en UNE lecture bornée à l'org — le diagnostic
    d'une péremption (`capabilities._abonnement.raison_de_peremption`, 21/10/2026),
    jamais une garde :

    - `reprise` : la PLUS PROCHE échéance d'un prêteur au plafond (`limit_reset_at`
      futur), ou None ;
    - `repli_api` : l'interrupteur de repli de l'org, None si elle ne l'a jamais réglé
      (l'appelant lit alors `repli_api_par_defaut`, comme `repli_api_actif`) ;
    - `cle_org` : l'org a-t-elle déposé une clé `depot` — la présence, la même lecture
      que les candidats au repli (`runner_jobs.candidats_repli_abonnement`) ;
    - `repli_cle_plateforme` : le réglage de l'org pour le repli sur la clé de
      PLATEFORME (19/11/2026), FAUX sans ligne — l'appelant le croise avec la
      permission de l'instance (`repli_cle_plateforme_permis`)."""
    with _connect() as conn:
        row = conn.execute(
            f"""
            SELECT (SELECT MIN(ab.limit_reset_at)
                      FROM user_model_subscription_loans l {PRET_VIVANT}
                     WHERE l.org_id = %s AND l.famille = %s
                       AND ab.statut = 'paused_limit' AND ab.limit_reset_at > NOW())
                       AS reprise,
                   (SELECT m.repli_api FROM org_model_subscription_modes m
                     WHERE m.org_id = %s AND m.famille = %s) AS repli_api,
                   COALESCE((SELECT m.repli_cle_plateforme
                               FROM org_model_subscription_modes m
                              WHERE m.org_id = %s AND m.famille = %s), FALSE)
                       AS repli_cle_plateforme,
                   EXISTS (SELECT 1 FROM connector_credentials c
                            WHERE c.entity_type = 'org' AND c.entity_id = %s::text
                              AND c.connector = %s) AS cle_org
            """,
            (org_id, famille, org_id, famille, org_id, famille, org_id,
             depot or "")).fetchone()
    return dict(row)


def preteurs(org_id: int, famille: str) -> list[dict]:
    """QUI prête un abonnement au pool de cette org — une ligne par COMPTE prêté
    (`subscription_id` ; une personne qui en prête deux paraît deux fois), et
    `servable` : la même clause que la réservation (`PRETEUR_SERVABLE`). Les prêts
    VIVANTS seulement (abonnement existant, auteur toujours membre), servables ou
    non. Ni palier, ni état, ni échéance : un abonnement appartient à qui le paie,
    prêter n'en partage que la capacité. `limite_pct` (le plafond PERSO, NULL sans
    réglage) n'est SERVI qu'à l'org_admin — la capacité choisie, pas l'usage ; le
    tri se fait à la sortie (`model_subscriptions._servi`)."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT l.sub, l.subscription_id, ({PRETEUR_SERVABLE}) AS servable, "
            f"ab.limite_pct "
            f"FROM user_model_subscription_loans l {PRET_VIVANT} "
            f"WHERE l.org_id = %s AND l.famille = %s ORDER BY l.sub, l.subscription_id",
            (org_id, famille)).fetchall()
    return [dict(r) for r in rows]


def orgs_pretees(sub: str, famille: str, compte_id: Optional[int] = None) -> list[int]:
    """Les orgs au pool desquelles cette personne prête ce compte (`compte_id`, sinon
    son plus ancien)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT org_id FROM user_model_subscription_loans "
            f"WHERE subscription_id = {_CIBLE} ORDER BY org_id",
            _cible(sub, famille, compte_id)).fetchall()
    return [r["org_id"] for r in rows]


def est_prete(compte_id: int) -> bool:
    """Ce compte a-t-il un prêt, à n'importe quelle org ? La question que la réservation
    pose pour ramener sa borne à un (`runner_jobs._en_vol`)."""
    with _connect() as conn:
        return conn.execute(
            "SELECT 1 FROM user_model_subscription_loans WHERE subscription_id = %s "
            "LIMIT 1", (compte_id,)).fetchone() is not None


def poser_prets(sub: str, famille: str, org_ids: Iterable[int],
                compte_id: Optional[int] = None) -> list[int]:
    """Remplace l'ensemble des orgs auxquelles un compte (`compte_id`, sinon le plus
    ancien) est prêté. Un prêt conservé garde son `servi_at` (sa place dans le
    tourniquet) ; un prêt retiré part tout de suite — le travail SUIVANT ne le voit
    plus. Sans compte, ne prête rien."""
    voulus = sorted({int(o) for o in org_ids})
    with _connect() as conn:
        cible = conn.execute(f"SELECT {_CIBLE} AS id",
                             _cible(sub, famille, compte_id)).fetchone()["id"]
        if cible is None:
            return []
        conn.execute(
            "DELETE FROM user_model_subscription_loans "
            "WHERE subscription_id = %s AND NOT (org_id = ANY(%s))",
            (cible, voulus))
        # Sous la clé `(sub, famille, org_id)`, un prêt inerte ferait taire l'`INSERT`
        # ci-dessous.
        retirer_les_lignes_sans_compte(conn, "user_model_subscription_loans", sub, famille)
        for org_id in voulus:
            conn.execute(
                "INSERT INTO user_model_subscription_loans "
                "(sub, famille, org_id, subscription_id) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (sub, famille, org_id, cible))
    return voulus


def oublier_prets(sub: str, famille: str, conn=None,
                  compte_id: Optional[int] = None) -> None:
    """Retire tous les prêts d'un compte (`compte_id`, sinon le plus ancien) : son
    sandbox est effacé."""
    # Un compte NOMMÉ se vise directement (borné à la personne) : `oublier` appelle ceci
    # APRÈS avoir effacé la ligne du compte, que `_CIBLE` ne trouverait plus.
    if compte_id is not None:
        sql, args = ("DELETE FROM user_model_subscription_loans "
                     "WHERE subscription_id = %s AND sub = %s", (int(compte_id), sub))
    else:
        sql = f"DELETE FROM user_model_subscription_loans WHERE subscription_id = {_CIBLE}"
        args = _cible(sub, famille, None)
    if conn is not None:
        conn.execute(sql, args)
        return
    with _connect() as c:
        c.execute(sql, args)
