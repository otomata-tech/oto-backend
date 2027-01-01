"""Le journal des lectures sensibles (`lectures_sensibles`) et sa conservation par org.

**Ajout seul, tenu par la base.** Ce module est le seul écrivain de la table, et il n'y
fait que deux gestes : `ecrire` (INSERT) et `purger`, qui appelle la fonction de purge
du propriétaire (`FONCTION_PURGE`, sans paramètre). Un déclencheur (`poser_ajout_seul`)
refuse tout UPDATE et tout DELETE, sauf dans la transaction où la fonction de purge a
posé `DRAPEAU_PURGE` ; un autre impose, à l'insertion par le service, `id`, `lu_le` et
`xact_id`. Le code est
tenu en plus par `tests/test_lectures_sensibles.py` (`test_ajout_seul`), qui lit toutes
les requêtes du dépôt nommant la table.

**Écrit sur SA connexion, validé avant de rendre.** `ecrire` emprunte une connexion au
pool et valide sa transaction avant de rendre la main, quelle que soit la portée de
l'appelant : une `transaction_d_ecriture()` englobante validerait plus tard (ou jamais),
et la lecture serait rendue sans ligne écrite ; une portée `reuse_connection()` est en
lecture seule. Les lignes d'un même appel partent dans UNE transaction.

**Le curseur sans perte** (`page`) : voir `docs/lectures-sensibles.md` §Curseur. L'ordre
est `(xact_id, id)` — jamais l'`id` seul : deux transactions concurrentes valident dans le
désordre de leurs `id`. Une ligne n'est servie que si la transaction qui l'a écrite est
sous un HORIZON en deçà duquel aucune ligne ne naîtra plus. Chaque écriture s'annonce
(`annoncer_ecriture` : un verrou consultatif PARTAGÉ, premier geste de sa transaction) ;
le lecteur regarde d'abord si une écriture est en vol : aucune → l'horizon est le
`xmax` de son instantané ; une au moins → le `xmin`, qui la retient. Le `xmin` seul
suffirait, mais il est celui de TOUT le cluster : la moindre transaction longue d'une
autre base (la base est partagée) gèlerait la route sans rien protéger.
"""
from __future__ import annotations

from typing import Optional

from . import _hors_boucle
from ._conn import _borner_la_transaction, _connect, _get_pool

# ── l'ajout seul, tenu par la base ────────────────────────────────────────────
#
# Hors du `_SCHEMA` assemblé (un bloc `DO $$ … $$` n'y a pas sa place) : la révision
# l'exécute, et le démarrage le pose par `poser_ajout_seul`, le
# déclencheur seulement s'il MANQUE (un `CREATE TRIGGER` prend un verrou `SHARE ROW
# EXCLUSIVE`, un `DROP TRIGGER` un `ACCESS EXCLUSIVE` — jamais pour rien, base partagée).
# La fonction, elle, se repose sans verrou de table.
NOM_FONCTION_AJOUT_SEUL = "lectures_sensibles_ajout_seul"
NOM_DECLENCHEUR_AJOUT_SEUL = "lectures_sensibles_ajout_seul"
#: Le drapeau de TRANSACTION que seule la purge datée pose (`set_config(…, true)`).
DRAPEAU_PURGE = "oto.purge_lectures_sensibles"

FONCTION_AJOUT_SEUL = f"""
CREATE OR REPLACE FUNCTION {NOM_FONCTION_AJOUT_SEUL}() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE'
       AND current_setting('{DRAPEAU_PURGE}', true) = 'on' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'lectures_sensibles is append-only: % refused', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END
$$
"""

DECLENCHEUR_AJOUT_SEUL = (
    f"CREATE TRIGGER {NOM_DECLENCHEUR_AJOUT_SEUL} BEFORE UPDATE OR DELETE "
    f"ON lectures_sensibles FOR EACH ROW EXECUTE FUNCTION {NOM_FONCTION_AJOUT_SEUL}()")



def _si_absent(nom: str, ddl: str, table: str = "lectures_sensibles") -> str:
    """`ddl` sous garde de catalogue, en une instruction (la révision)."""
    return ("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = "
            f"'{table}'::regclass AND tgname = '{nom}') "
            f"THEN EXECUTE '{ddl}'; END IF; END $$")


DECLENCHEUR_AJOUT_SEUL_SI_ABSENT = _si_absent(NOM_DECLENCHEUR_AJOUT_SEUL,
                                              DECLENCHEUR_AJOUT_SEUL)

#: Un `TRUNCATE` ne passe pas par les déclencheurs de ligne : le sien, par instruction,
#: appelle la même fonction, qui le refuse toujours (le drapeau de la purge n'ouvre qu'un
#: DELETE).
NOM_DECLENCHEUR_SANS_TRUNCATE = "lectures_sensibles_sans_truncate"
DECLENCHEUR_SANS_TRUNCATE = (
    f"CREATE TRIGGER {NOM_DECLENCHEUR_SANS_TRUNCATE} BEFORE TRUNCATE "
    f"ON lectures_sensibles FOR EACH STATEMENT EXECUTE FUNCTION {NOM_FONCTION_AJOUT_SEUL}()")
DECLENCHEUR_SANS_TRUNCATE_SI_ABSENT = _si_absent(NOM_DECLENCHEUR_SANS_TRUNCATE,
                                                 DECLENCHEUR_SANS_TRUNCATE)


#: La durée de conservation la plus courte que la plateforme peut poser.
JOURS_MIN = 180
JOURS_MAX = 3650
#: La durée appliquée à une org qui n'en a pas de posée : un an.
JOURS_DEFAUT = 365
#: Le délai d'une baisse de la durée : jusque-là, la purge applique la durée d'avant.
JOURS_DELAI_BAISSE = 30

# ── la fonction de purge du propriétaire ──────────────────────────────────────
#
# SECURITY DEFINER, sans aucun paramètre : elle lit elle-même la durée en vigueur pour
# chaque org (`lectures_sensibles_conservation` ; pendant le délai d'une baisse, la durée
# d'avant), applique le plancher `JOURS_MIN` et n'efface que les lignes au-delà.
# `search_path` fixé au schéma de l'application (lu à la pose), EXECUTE retiré à PUBLIC.
# Son texte fait foi pour le contrôle du rôle : `role_applicatif.SECURITY_DEFINER_ADMISES`
# compare le corps (`CORPS_PURGE`) et le `search_path` de la fonction posée.
NOM_FONCTION_PURGE = "lectures_sensibles_purger"

#: La durée en vigueur pour l'org de la ligne `l` : la durée posée, ou, pendant le délai
#: d'une baisse (`baisse_effective_le` à venir), la plus longue des deux.
_JOURS_EN_VIGUEUR = (
    "(SELECT CASE WHEN c.baisse_effective_le > now() "
    "THEN GREATEST(c.jours, c.jours_avant) ELSE c.jours END "
    "FROM lectures_sensibles_conservation c WHERE c.org_id = l.org_id)")

#: Une ligne échue : plus ancienne que la durée en vigueur pour son org, ou que
#: `JOURS_DEFAUT` quand l'org n'en a pas ; jamais avant `JOURS_MIN`.
ECHUE_EN_VIGUEUR = (f"l.lu_le < now() - make_interval(days => GREATEST({JOURS_MIN}, "
                    f"COALESCE({_JOURS_EN_VIGUEUR}, {JOURS_DEFAUT})))")

#: ⚠️ Tout changement de ce corps empêche la version précédente de redémarrer : son
#: contrôle compare la fonction posée à SON texte, et la révision qui pose le nouveau
#: corps la ferait refuser au démarrage (droit en trop : SECURITY DEFINER non admise).
#: Un nouveau corps se livre donc en deux tags : le premier admet l'ancien ET le
#: nouveau corps (`role_applicatif.SECURITY_DEFINER_ADMISES`, qui doit alors en porter
#: deux) et pose encore l'ancien ; le second pose le nouveau. Le retour arrière du
#: second au premier reste ainsi possible. L'empreinte figée de
#: `tests/test_lectures_sensibles.py` le rappelle.
CORPS_PURGE = f"""
DECLARE
    n bigint;
BEGIN
    PERFORM set_config('{DRAPEAU_PURGE}', 'on', true);
    DELETE FROM lectures_sensibles l WHERE {ECHUE_EN_VIGUEUR};
    GET DIAGNOSTICS n = ROW_COUNT;
    PERFORM set_config('{DRAPEAU_PURGE}', 'off', true);
    RETURN n;
END
"""

#: La pose, en une instruction (révision et démarrage) : le schéma courant est lu au
#: moment de la pose et fixé dans le `search_path` de la fonction.
FONCTION_PURGE = f"""
DO $pose$
BEGIN
    EXECUTE format($ddl$CREATE OR REPLACE FUNCTION %1$I.{NOM_FONCTION_PURGE}() RETURNS bigint
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = %1$I, pg_temp
        AS $corps${CORPS_PURGE}$corps$$ddl$, current_schema());
    EXECUTE format('REVOKE ALL ON FUNCTION %1$I.{NOM_FONCTION_PURGE}() FROM PUBLIC',
                   current_schema());
END
$pose$
"""


# ── les valeurs imposées à l'insertion ────────────────────────────────────────
#
# Pour toute insertion qui n'est pas jouée par le propriétaire de la table : `id` tiré de
# sa séquence, `lu_le` l'instant de l'insertion, `xact_id` la transaction courante. Une
# valeur fournie est ignorée. Le propriétaire (import de périmètre, bancs) garde les
# siennes.
NOM_FONCTION_VALEURS_IMPOSEES = "lectures_sensibles_valeurs_imposees"
NOM_DECLENCHEUR_VALEURS_IMPOSEES = "lectures_sensibles_valeurs_imposees"

FONCTION_VALEURS_IMPOSEES = f"""
CREATE OR REPLACE FUNCTION {NOM_FONCTION_VALEURS_IMPOSEES}() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT pg_has_role(current_user,
                       (SELECT c.relowner FROM pg_class c WHERE c.oid = TG_RELID),
                       'MEMBER') THEN
        NEW.id := nextval(pg_get_serial_sequence(
            format('%I.%I', TG_TABLE_SCHEMA, TG_TABLE_NAME), 'id'));
        NEW.lu_le := clock_timestamp();
        NEW.xact_id := pg_current_xact_id();
    END IF;
    RETURN NEW;
END
$$
"""

DECLENCHEUR_VALEURS_IMPOSEES = (
    f"CREATE TRIGGER {NOM_DECLENCHEUR_VALEURS_IMPOSEES} BEFORE INSERT "
    f"ON lectures_sensibles FOR EACH ROW EXECUTE FUNCTION {NOM_FONCTION_VALEURS_IMPOSEES}()")
DECLENCHEUR_VALEURS_IMPOSEES_SI_ABSENT = _si_absent(NOM_DECLENCHEUR_VALEURS_IMPOSEES,
                                                    DECLENCHEUR_VALEURS_IMPOSEES)

# ── la durée de conservation : une baisse attend son délai ────────────────────
#
# Sur `lectures_sensibles_conservation`, pour toute écriture : une durée posée plus courte
# que la durée en vigueur (un an sans ligne) ne prend effet qu'après `JOURS_DELAI_BAISSE`
# jours ; d'ici là, `jours_avant` garde la durée en vigueur et `baisse_effective_le` la
# date d'effet, que la fonction de purge lit. Une durée égale ou plus longue prend effet
# tout de suite. Hors du propriétaire de la table : `jours_avant` et `baisse_effective_le`
# ne s'écrivent pas directement, `org_id` ne change pas, une ligne ne se supprime pas.
NOM_FONCTION_CONSERVATION = "lectures_sensibles_conservation_garde"
NOM_DECLENCHEUR_CONSERVATION = "lectures_sensibles_conservation_garde"

FONCTION_CONSERVATION = f"""
CREATE OR REPLACE FUNCTION {NOM_FONCTION_CONSERVATION}() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    proprietaire boolean := pg_has_role(
        current_user, (SELECT c.relowner FROM pg_class c WHERE c.oid = TG_RELID), 'MEMBER');
    en_vigueur integer;
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF proprietaire THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'lectures_sensibles_conservation: DELETE refused'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF proprietaire AND (NEW.jours_avant IS NOT NULL
                             OR NEW.baisse_effective_le IS NOT NULL) THEN
            RETURN NEW;
        END IF;
        en_vigueur := {JOURS_DEFAUT};
    ELSE
        IF NEW.org_id IS DISTINCT FROM OLD.org_id AND NOT proprietaire THEN
            RAISE EXCEPTION 'lectures_sensibles_conservation: org_id is fixed'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.jours IS NOT DISTINCT FROM OLD.jours THEN
            IF NOT proprietaire THEN
                NEW.jours_avant := OLD.jours_avant;
                NEW.baisse_effective_le := OLD.baisse_effective_le;
            END IF;
            RETURN NEW;
        END IF;
        en_vigueur := CASE WHEN OLD.baisse_effective_le > now()
                           THEN GREATEST(OLD.jours, OLD.jours_avant) ELSE OLD.jours END;
    END IF;
    IF NEW.jours < en_vigueur THEN
        NEW.jours_avant := en_vigueur;
        NEW.baisse_effective_le := now() + make_interval(days => {JOURS_DELAI_BAISSE});
    ELSE
        NEW.jours_avant := NULL;
        NEW.baisse_effective_le := NULL;
    END IF;
    RETURN NEW;
END
$$
"""

DECLENCHEUR_CONSERVATION = (
    f"CREATE TRIGGER {NOM_DECLENCHEUR_CONSERVATION} BEFORE INSERT OR UPDATE OR DELETE "
    "ON lectures_sensibles_conservation FOR EACH ROW EXECUTE FUNCTION "
    f"{NOM_FONCTION_CONSERVATION}()")
DECLENCHEUR_CONSERVATION_SI_ABSENT = _si_absent(NOM_DECLENCHEUR_CONSERVATION,
                                                DECLENCHEUR_CONSERVATION,
                                                "lectures_sensibles_conservation")

#: Les déclencheurs que le démarrage pose s'ils manquent : (table, nom, DDL).
_DECLENCHEURS = (
    ("lectures_sensibles", NOM_DECLENCHEUR_AJOUT_SEUL, DECLENCHEUR_AJOUT_SEUL),
    ("lectures_sensibles", NOM_DECLENCHEUR_SANS_TRUNCATE, DECLENCHEUR_SANS_TRUNCATE),
    ("lectures_sensibles", NOM_DECLENCHEUR_VALEURS_IMPOSEES, DECLENCHEUR_VALEURS_IMPOSEES),
    ("lectures_sensibles_conservation", NOM_DECLENCHEUR_CONSERVATION,
     DECLENCHEUR_CONSERVATION),
)


def poser_ajout_seul(conn) -> bool:
    """Au démarrage, après `_SCHEMA` : les fonctions (reposées, sans verrou de table : celle
    de l'ajout seul, des valeurs imposées, de la conservation, et la fonction de purge) et
    les déclencheurs (`_DECLENCHEURS`), chacun posé seulement s'il MANQUE. Rend True si
    l'un vient d'être créé."""
    for ddl in (FONCTION_AJOUT_SEUL, FONCTION_VALEURS_IMPOSEES, FONCTION_CONSERVATION,
                FONCTION_PURGE):
        conn.execute(ddl)
    pose = False
    for table, nom, ddl in _DECLENCHEURS:
        if conn.execute("SELECT 1 AS ok FROM pg_trigger WHERE tgrelid = %s::regclass "
                        "AND tgname = %s", (table, nom)).fetchone():
            continue
        conn.execute(ddl)
        pose = True
    return pose

TABLE = "lectures_sensibles"
TABLE_CONSERVATION = "lectures_sensibles_conservation"
#: La colonne du curseur : l'identifiant de la transaction d'écriture (`xid8`).
COLONNE_XACT = "xact_id"

#: Les colonnes servies par la route de service — jamais `org_id` (la route le porte),
#: ni `xact_id` (il vit dans le curseur, opaque).
COLONNES_SERVIES = ("id", "lu_le", "utilisateur_id", "courriel", "token_kind", "voie",
                    "compte", "outil", "connecteur", "nature", "dossier", "patient",
                    "call_uid")

_INSERT = ("INSERT INTO lectures_sensibles (org_id, utilisateur_id, courriel, token_kind, "
           "voie, compte, outil, connecteur, nature, dossier, patient, call_uid) "
           "VALUES (%(org_id)s, %(utilisateur_id)s, %(courriel)s, %(token_kind)s, "
           "%(voie)s, %(compte)s, %(outil)s, %(connecteur)s, %(nature)s, %(dossier)s, "
           "%(patient)s, %(call_uid)s)")

#: L'écriture se fait sur le chemin d'un appel d'outil : bornée, jamais une attente.
_DELAI_ECRITURE_MS = 5000

#: Le verrou consultatif qu'une écriture tient, PARTAGÉ, le temps de sa transaction (deux
#: entiers : `classid`, `objid` dans `pg_locks`). Personne ne le prend exclusif : il ne
#: bloque rien, il se VOIT.
VERROU_ECRITURE = (2029, 1)


#: L'identifiant système du cluster PostgreSQL, lu une fois par processus.
_IDENTITE_CLUSTER: Optional[str] = None


def identite_du_cluster() -> str:
    """L'identifiant système du cluster qui sert le journal (`pg_control_system()`) : un
    `xact_id` n'a de sens que dans le cluster qui l'a émis. Il change avec le cluster
    (une base restaurée ou importée ailleurs), pas avec un redémarrage ni une bascule de
    réplique. Lu une fois par processus : changer de base demande de redémarrer."""
    global _IDENTITE_CLUSTER
    if _IDENTITE_CLUSTER is None:
        with _connect() as conn:
            _IDENTITE_CLUSTER = conn.execute(
                "SELECT system_identifier::text AS k FROM pg_control_system()").fetchone()["k"]
    return _IDENTITE_CLUSTER


def annoncer_ecriture(conn) -> None:
    """Avant toute écriture de la transaction dans le journal : avant lui, aucun
    identifiant de transaction ne doit être attribué (le lecteur en dépend ; un
    `SET LOCAL` n'en attribue pas)."""
    conn.execute("SELECT pg_advisory_xact_lock_shared(%s, %s)", VERROU_ECRITURE)


def role_de_membre(org_id: int, sub: str) -> Optional[str]:
    """Le rôle de `sub` dans l'org par sa SEULE ligne `org_members`, ou None : la garde
    d'une lecture sensible n'admet qu'une personne membre, quoi qu'on ajoute un jour à
    `org_store.get_org_role` (qui y joint déjà le compte de service de l'org)."""
    with _connect() as conn:
        row = conn.execute("SELECT org_role FROM org_members WHERE org_id = %s AND sub = %s",
                           (org_id, sub)).fetchone()
        return row["org_role"] if row else None


def ecrire(lignes: list[dict]) -> int:
    """Écrit les lignes d'UN appel dans une seule transaction, VALIDÉE au retour. Lève
    sur tout échec (rien n'est écrit) : c'est à l'appelant de refuser la lecture."""
    if not lignes:
        return 0
    _hors_boucle.verifier()
    with _get_pool().connection() as conn:
        with conn.transaction():
            _borner_la_transaction(conn)
            # La borne d'abord : elle couvre aussi l'attente du verrou consultatif.
            conn.execute(f"SET LOCAL statement_timeout = {_DELAI_ECRITURE_MS}")
            annoncer_ecriture(conn)
            with conn.cursor() as cur:
                cur.executemany(_INSERT, lignes)
    return len(lignes)


_HORIZON = (
    "SELECT CASE WHEN EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
    "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
    "AND classid = %s AND objid = %s AND objsubid = 2) "
    "THEN pg_snapshot_xmin(s) ELSE pg_snapshot_xmax(s) END::text AS horizon "
    "FROM pg_current_snapshot() s")


def horizon(conn) -> str:
    """L'horizon de lecture (`xid8`, en texte) : toute ligne d'une transaction en deçà est
    validée et VISIBLE de toute requête qui suit sur `conn`.

    Pourquoi c'est vrai. L'instantané `S1` de cette requête est pris AVANT qu'elle ne lise
    `pg_locks`. Une transaction d'écriture d'identifiant `X < xmax(S1)` a reçu `X` avant
    `S1`, donc après son annonce (premier geste) : au moment où `pg_locks` est lu, soit
    elle tient encore le verrou — l'horizon est alors `xmin(S1) ≤ X` —, soit elle est
    close, et une requête SUIVANTE (instantané plus tardif) voit ses lignes. Une écriture
    qui s'annonce après la lecture de `pg_locks` reçoit un identifiant `≥ xmax(S1)`."""
    return conn.execute(_HORIZON, VERROU_ECRITURE).fetchone()["horizon"]


def page(org_id: int, *, apres: Optional[tuple[str, int]], limite: int,
         connecteur: Optional[str] = None) -> list[dict]:
    """Les lignes de `org_id` après le curseur `(xact_id, id)`, dans l'ordre
    `(xact_id, id)`, limitées à celles dont la transaction d'écriture est sous l'horizon
    (`horizon` : aucune ligne ne naîtra plus en deçà). Une ligne importée d'une autre
    instance (`xact_id` NULL, colonne dérivée de l'export de périmètre) vaut l'origine :
    servie d'emblée.

    Deux requêtes, sur une connexion à elle et en `READ COMMITTED` : l'horizon d'abord, la
    page ensuite, sous un instantané plus tardif. Chaque ligne rend aussi `xact_id`
    (texte) : de quoi poser le curseur suivant."""
    x, i = apres if apres is not None else ("0", 0)
    filtre = "AND connecteur = %(connecteur)s " if connecteur else ""
    _hors_boucle.verifier()
    with _get_pool().connection() as conn:
        with conn.transaction():
            _borner_la_transaction(conn)
            conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            borne = horizon(conn)
            return conn.execute(
                "SELECT id, to_char(lu_le AT TIME ZONE 'UTC', "
                "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') AS lu_le, utilisateur_id, courriel, "
                "token_kind, voie, compte, outil, connecteur, nature, dossier, patient, "
                "call_uid, "
                "COALESCE(xact_id, '0'::xid8)::text AS xact_id "
                "FROM lectures_sensibles "
                "WHERE org_id = %(org)s "
                "AND (COALESCE(xact_id, '0'::xid8), id) > (%(x)s::xid8, %(i)s) "
                "AND COALESCE(xact_id, '0'::xid8) < %(borne)s::xid8 "
                + filtre +
                "ORDER BY COALESCE(xact_id, '0'::xid8), id LIMIT %(n)s",
                {"org": org_id, "x": str(x), "i": int(i), "n": int(limite),
                 "borne": borne, "connecteur": connecteur}).fetchall()


# ── conservation : la durée posée par la plateforme pour chaque org ─────────────

_COLONNES_CONSERVATION = ("jours, pose_le, pose_par, "
                          "CASE WHEN baisse_effective_le > now() "
                          "THEN GREATEST(jours, jours_avant) ELSE jours END AS en_vigueur, "
                          "CASE WHEN baisse_effective_le > now() "
                          "THEN baisse_effective_le END AS baisse_effective_le")


def conservation(org_id: int) -> Optional[dict]:
    """`{jours, pose_le, pose_par, en_vigueur, baisse_effective_le}` posé pour l'org, ou
    None (`JOURS_DEFAUT` s'applique). `en_vigueur` : la durée que la purge applique ;
    `baisse_effective_le` : la date d'effet d'une baisse en attente, sinon None."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_COLONNES_CONSERVATION} FROM lectures_sensibles_conservation "
            "WHERE org_id = %s", (org_id,)).fetchone()


def poser_conservation(org_id: int, jours: int, pose_par: str) -> dict:
    """Pose la durée et rend `{avant, jours, pose_le, pose_par, en_vigueur,
    baisse_effective_le}` — `avant` la durée remplacée (None s'il n'y en avait pas), lue
    sous le verrou de la ligne. Une baisse attend son délai (`FONCTION_CONSERVATION`)."""
    with _connect() as conn:
        with conn.transaction():
            avant = conn.execute(
                "SELECT jours FROM lectures_sensibles_conservation WHERE org_id = %s "
                "FOR UPDATE", (org_id,)).fetchone()
            r = conn.execute(
                "INSERT INTO lectures_sensibles_conservation (org_id, jours, pose_par) "
                "VALUES (%s, %s, %s) ON CONFLICT (org_id) DO UPDATE SET "
                "jours = EXCLUDED.jours, pose_le = now(), pose_par = EXCLUDED.pose_par "
                f"RETURNING {_COLONNES_CONSERVATION}", (org_id, jours, pose_par)).fetchone()
    return {**r, "avant": avant["jours"] if avant else None}


def baisses_en_attente(conn) -> list[dict]:
    """Les baisses de durée qui attendent leur délai, par date d'effet : `{org_id, jours,
    en_vigueur, baisse_effective_le}` (le jour UTC, AAAA-MM-JJ). Une information, pas un
    écart."""
    return conn.execute(
        "SELECT org_id, jours, GREATEST(jours, jours_avant) AS en_vigueur, "
        "(baisse_effective_le AT TIME ZONE 'UTC')::date::text AS baisse_effective_le "
        "FROM lectures_sensibles_conservation WHERE baisse_effective_le > now() "
        "ORDER BY 4, org_id").fetchall()


def compter_purgeables() -> int:
    """Ce que `purger` effacerait : le prédicat de la fonction de purge."""
    with _connect() as conn:
        return int(conn.execute(
            f"SELECT count(*) AS n FROM lectures_sensibles l WHERE {ECHUE_EN_VIGUEUR}"
        ).fetchone()["n"])


def purger() -> int:
    """La SEULE suppression du journal, par la fonction de purge du propriétaire : les
    lignes plus anciennes que la durée en vigueur pour leur org (jamais moins de
    `JOURS_MIN`), ou qu'un an (`JOURS_DEFAUT`) quand l'org n'en a pas de posée."""
    with _connect() as conn:
        with conn.transaction():
            return int(conn.execute(
                f"SELECT {NOM_FONCTION_PURGE}() AS n").fetchone()["n"])
