"""Les partages d'agents posés d'office : leur compte à blanc, et la révision qui retire le réglage.

Décision du 03/12/2026 : l'existant n'est pas rabattu. Un partage d'agent posé d'office
encore en écriture le reste ; son sort se réglera plus tard, avec celui du réglage d'org.
Un partage d'office : le partage d'un agent (`runner_trigger`) à une org entière, sous
l'une des deux marques d'un partage que personne n'a posé — celle de la révision 0035
(chaque agent d'avant le 02/10/2026) et celle de l'ancien réglage d'org
`partage_par_defaut`. Ces MARQUES (`granted_by`) sont ce qui le distingue d'un partage
voulu : rien dans ce lot ne les efface, et la suite en a besoin pour les reconnaître. Un
partage reposé par une personne a perdu la marque (l'upsert réécrit `granted_by`) : il
est voulu.

La révision `20261201_1720_agents_sans_office` ne touche aucun partage : elle retire des
réglages d'org la clé `agent` et la porte `preset_agent` (`RETIRER_LES_CLES_D_AGENT`).
Le compte à blanc (`oto-mcp maintenance agents-sans-office`, lecture seule) chiffre les
partages d'office encore en écriture et les réglages qui portent encore une clé d'agent,
avant comme après la révision.

⚠️ Les marques sont écrites en LITTÉRAL : une révision ne doit pas changer de sens quand
le code qui posait ces marques disparaît.
"""
from __future__ import annotations

from ._conn import _connect
from ._partage_vivant import PARTAGE_VIVANT, PARTAGE_VIVANT_G

#: Les `granted_by` des partages d'agents posés d'office, sans geste d'une personne.
MARQUES_D_OFFICE = ("migration:0035_agents_partages_a_l_org", "reglage:partage_par_defaut")
_MARQUES_SQL = ", ".join(repr(m) for m in MARQUES_D_OFFICE)


def partages_d_office_en_ecriture(colonnes: str) -> str:
    """Les partages d'agents posés d'office encore en écriture : le partage d'un agent à
    une org entière, en écriture, sous une marque d'office, et vivant (un partage échu ne
    donne plus rien, `PARTAGE_VIVANT`)."""
    return (f"SELECT {colonnes} FROM resource_grants "
            "WHERE resource_type = 'runner_trigger' AND principal_type = 'org' "
            "AND permission = 'write' "
            f"AND granted_by IN ({_MARQUES_SQL}) "
            f"AND {PARTAGE_VIVANT}")


def partages_sans_marque_en_ecriture(colonnes: str) -> str:
    """Les partages d'agents à une org entière en écriture, vivants, SANS marque d'office :
    posés au nom du propriétaire (son ancien préréglage personnel, indiscernable d'un
    partage qu'il a nommé) ou par un autre (un admin qui l'a reposé). `g` = le partage,
    `t` = l'agent."""
    return (f"SELECT {colonnes} FROM resource_grants g "
            "JOIN runner_triggers t ON t.id::text = g.resource_id "
            "WHERE g.resource_type = 'runner_trigger' AND g.principal_type = 'org' "
            "AND g.permission = 'write' "
            f"AND COALESCE(g.granted_by, '') NOT IN ({_MARQUES_SQL}) "
            f"AND {PARTAGE_VIVANT_G}")


#: Les réglages d'org qui portent une clé d'agent retirée.
REGLAGES_A_NETTOYER = ("jsonb_typeof(default_sharing) = 'object' "
                       "AND jsonb_exists_any(default_sharing, ARRAY['agent', 'preset_agent'])")

_PAR_LE_PROPRIETAIRE = "COALESCE(g.granted_by = t.sub, false) AS proprio"

#: Lecture seule, rejouable avant comme après la révision (après : `reglages` à 0, le
#: reste inchangé, puisqu'elle ne touche aucun partage) :
#: - `office_en_ecriture` : les partages d'agents posés d'office encore en écriture ;
#: - `agents`, `orgs` : leurs agents, leurs orgs ;
#: - `pretes` : parmi ces agents, ceux dont le forfait de leur propriétaire est prêté ;
#: - `reglages` : les réglages d'org qui portent encore une clé d'agent ;
#: - `sans_marque_proprietaire`, `sans_marque_autres` : les partages d'agents à l'org en
#:   écriture sans marque d'office, posés au nom du propriétaire (préréglage ou partage
#:   nommé) ou d'un autre (un admin qui l'a reposé).
COMPTER = (
    "SELECT (SELECT count(*) FROM ("
    f"{partages_d_office_en_ecriture('resource_id')}) p) AS office_en_ecriture, "
    "       (SELECT count(DISTINCT resource_id) FROM ("
    f"{partages_d_office_en_ecriture('resource_id')}) p) AS agents, "
    "       (SELECT count(DISTINCT principal_id) FROM ("
    f"{partages_d_office_en_ecriture('principal_id')}) p) AS orgs, "
    "       (SELECT count(DISTINCT p.resource_id) FROM ("
    f"{partages_d_office_en_ecriture('resource_id')}) p "
    "        JOIN runner_triggers t ON t.id::text = p.resource_id "
    "        WHERE t.forfait_prete_model IS NOT NULL) AS pretes, "
    f"       (SELECT count(*) FROM orgs WHERE {REGLAGES_A_NETTOYER}) AS reglages, "
    "       (SELECT count(*) FILTER (WHERE proprio) FROM ("
    f"{partages_sans_marque_en_ecriture(_PAR_LE_PROPRIETAIRE)}) r) "
    "AS sans_marque_proprietaire, "
    "       (SELECT count(*) FILTER (WHERE NOT proprio) FROM ("
    f"{partages_sans_marque_en_ecriture(_PAR_LE_PROPRIETAIRE)}) r) AS sans_marque_autres")

#: Ce que le compte imprime, dans cet ordre.
CLES_DU_COMPTE = ("office_en_ecriture", "agents", "orgs", "pretes", "reglages",
                  "sans_marque_proprietaire", "sans_marque_autres")

#: La révision : la clé `agent` et la porte `preset_agent` sortent du réglage d'org ; un
#: réglage vidé devient NULL (le défaut).
RETIRER_LES_CLES_D_AGENT = (
    "UPDATE orgs SET default_sharing = "
    "  NULLIF(default_sharing - 'agent' - 'preset_agent', '{}'::jsonb) "
    f"WHERE {REGLAGES_A_NETTOYER}")


def compter_a_blanc() -> dict[str, int]:
    """`{office_en_ecriture, agents, orgs, …}` (`COMPTER`), dans une transaction
    `READ ONLY` bornée à 15 s : rien ne s'écrit, une lecture qui traîne s'arrête. Des
    nombres, jamais un identifiant ni un contenu."""
    with _connect() as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '15s'")
            r = conn.execute(COMPTER).fetchone()
    return {k: int(r[k]) for k in CLES_DU_COMPTE}
