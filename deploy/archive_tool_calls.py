#!/usr/bin/env python3
"""Archive puis purge le journal d'appels au-delà de la fenêtre de rétention.

**Pourquoi ce script existe.** `tool_calls` n'avait AUCUNE rétention : 47 % de la base
le 2026-08-27, et une croissance passée de 9 600 à ~90 000 lignes/jour en deux semaines
(×10, tiré par une campagne de runner). La lecture, elle, a été réparée le même jour par
un index — mais une table qui ne fait que croître finit toujours par coûter ailleurs
(sauvegardes, vacuum, restauration). D'où : on garde 30 jours en ligne (90 jusqu'au
22/10/2026), le reste part en froid sur l'Object Storage avant d'être effacé, un objet
par JOUR calendaire depuis le 30/11/2026 (un par mois avant : la base gardait alors de 30
à 61 jours, et la pointe a rempli le disque de la base partagée).

**Pourquoi ce n'est PAS une simple purge de logs.** Cette table est à double emploi :
c'est le journal d'observabilité, ET la source de vérité des exécutions — un run n'est
pas stocké, il est RECONSTRUIT depuis ses faits, et ces faits sont deux lignes d'ici
(`run_start` / `run_finish`, cf. `db/usage.py::_runs_from_journal`). Les effacer
effacerait l'historique des runs, pas seulement du log. Ils sont donc **exemptés** :
ils pèsent ~3 % du volume, les garder indéfiniment est bon marché.
⚠️ Conséquence assumée : un run dont les appels ordinaires ont été archivés garde son
ouverture, sa clôture et son issue, mais son « dernier signe de vie » retombe sur sa date
d'ouverture (`last_seen_at` se dérive du dernier appel rattaché). Sans effet sur un run
clos ; un run resté ouvert au-delà de la rétention est de toute façon lu comme silencieux.

**Une page de run archivé le DIT** (#665, arbitrage du 23/09/2026, option B). Le run
reste listé avec ses bornes ; son corps, lui, est parti. Pour que sa page ne retombe
pas sur la page vide de #289, chaque jour archivé s'inscrit dans `journal_archives`
(colonne `mois` : `AAAA-MM-JJ`, ou `AAAA-MM` pour les inscriptions d'avant le grain du
jour ; objet S3, lignes relues, date) — APRÈS la relecture qui autorise la
suppression, AVANT la suppression elle-même : la page qui lit ce registre dit alors
« contenu archivé le … » à la place du contenu. ⚠️ Si l'inscription échoue (table
absente : backend pas encore déployé), le script s'arrête AVANT de supprimer — un
corps effacé sans registre, c'est exactement la page vide qu'on ferme.

**Ce que porte une archive, et combien de temps** : deux réglages, sans défaut. Aucun
n'est posé : l'archive porte tout, et rien n'en est jamais retiré.
- `OTO_JOURNAL_ARCHIVES_SANS_CONTENU=1` : les PROCHAINES archives partent sans les
  arguments ni les textes d'erreur (`COLONNES_GARDEES` dit ce qui reste : qui, quel outil,
  quand, réussite, durée). Les colonnes restent dans l'en-tête, vides : ce qui relit une
  archive (effacement d'une org, purge d'un tenant) la lit pareil. ⚠️ Les lignes quittant
  ensuite la base, ce contenu n'est alors plus nulle part ; le journal EN LIGNE, lui, ne
  change pas. Les archives déjà déposées ne sont pas réécrites.
- `OTO_JOURNAL_ARCHIVES_JOURS=N` : une archive est échue quand son dernier appel a plus de
  N jours, le temps en ligne compris. Posé seul, chaque passage COMPTE les échues ; il ne
  les retire qu'avec `OTO_JOURNAL_ARCHIVES_RETIRER=1`. L'inscription au registre reste,
  sans objet (`cle` et `lignes` vides) : la page d'un run dit toujours « contenu archivé
  le … ».

**Où il tourne, et pourquoi pas dans le backend.** Sur la box, en travail planifié — pas
dans le processus MCP. Celui-ci est mono-boucle : y loger un export de plusieurs
centaines de Mo et une suppression par lots reviendrait à réinstaller la panne que ce
même journal a causée (cf. `docs/event-loop-perf.md`). Un verrou consultatif protège de
toute façon contre deux exécutions simultanées — prod et preprod partagent la base.

**Un passage est reprenable, et ne réécrit jamais une archive** (oto-backend#1197). Le
travail tourne chaque jour ; un passage sans jour éligible ne fait rien. Pour chaque jour
éligible, l'état se LIT avant d'agir :
- ni inscription ni objet : export, puis l'objet déposé passe la même preuve qu'un objet
  adopté (ci-dessous), inscription, suppression (le cas nominal) ;
- inscrit, objet présent : c'est la reprise d'une suppression interrompue (délai du
  service, crash). L'objet est relu, recompté contre l'inscription, et CHAQUE ligne encore
  en base doit y figurer (par son `id`) — alors on finit la suppression, sans réexporter ;
- objet présent sans inscription (passage coupé entre dépôt et inscription, ou
  `--export-only`) : adopté seulement s'il porte EXACTEMENT les lignes encore en base
  (même compte, chaque `id` couvert, aucun doublon), puis inscrit ;
- tout le reste lève `ArchiveIncoherente`, qui dit quoi vérifier, et rien n'est supprimé.
Dans tous les cas, la suppression vise les `id` relus dans l'archive, un par un, jamais une
plage de dates : une ligne entrée dans le jour après la preuve reste en base, et le passage
s'arrête en erreur après avoir supprimé les autres (`_refuser_lignes_tardives`).
Deux refus le précèdent, pour tout jour éligible : un jour pas encore consolidé dans
`journal_jours_consolides` (ses totaux par jour se calculent depuis ces lignes : les
supprimer avant les consoliderait à zéro, en silence), et un jour dont le MOIS est inscrit
au grain du mois (suppression d'un mois interrompue avant le grain du jour : réexporter
ses lignes dans des objets de jour les doublerait au froid ; à reprendre à la main).
⚠️ L'objet S3 n'est JAMAIS écrasé : le versionnage du bucket n'est pas une garantie
(suspendu), et réécrire un objet avec le reste d'une suppression interrompue effaçait
pour de bon les lignes déjà supprimées.

**Chaque passage laisse sa trace** (`journal_archive_passages`, une ligne à la fin du
passage). Sans elle, un travail planifié qui ne tourne plus ne se voyait nulle part : le
registre ne trace qu'une période archivée, et rien n'y dit qu'un passage a tourné sans
rien trouver. Un passage sans jour éligible est RÉUSSI ; un refus (`ArchiveIncoherente`) ou
une exception est un ÉCHEC, noté avec sa cause, puis relevé tel quel. Ne laissent aucune
trace : le passage qui trouve le verrou pris (un autre tourne), le passage à blanc et
`--export-only` (des exercices à la main, qui ne purgent pas). La lecture :
`oto_admin_monitoring op=journal_archive`, en erreur `journal_archive_late` passé 48 h
sans passage réussi.

**Le jour est le jour UTC.** La connexion du passage fixe son fuseau à UTC
(`_connecter`) : le nom d'un jour et sa plage ne dépendent plus du fuseau par défaut de la
base, et ce jour est celui des lecteurs (`oto_mcp/db/_conn.py` force `TimeZone=UTC`) et
des totaux par jour (`journal_jours_consolides`, jours UTC).

**Ce que coûtent la preuve et la suppression.** La preuve relit l'objet en flux et le jour
en base par sa plage de `created_at` (index `idx_tool_calls_created_at`), jamais la table.
En mémoire : un bitmap des `id` de l'archive et 8 octets par ligne à supprimer, soit une
dizaine de Mo pour un million de lignes, quelle que soit la taille des arguments. La
suppression prend ces `id` par lots de 20 000, sur la clé primaire. La pause entre deux lots
(`--pause`) laisse au WAL et à l'autovacuum le temps de suivre (`docs/monitoring.md`
§Rétention, mesures).

Usage :
    archive_tool_calls.py [--dry-run] [--export-only] [--retention-days N] [--pause S]
                          [--archives-jours N]

`--dry-run --archives-jours N` compte les archives qu'une durée de N jours retirerait,
sans rien poser.

L'environnement est celui du backend (`/opt/oto-mcp/.env`) : `DATABASE_URL` et
`OTO_MCP_S3_{ENDPOINT,REGION,BUCKET,ACCESS_KEY,SECRET_KEY}`. Dès que la box est passée au
lanceur générique (#967 lot 5), les secrets n'y sont plus : le script se lance par
`deploy/lanceur_secrets.py --script deploy/archive_tool_calls.py [options]`
(`deploy/oto-journal-archive.service`).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import logging
import os
import shutil
import sys
import tempfile
import re
import time
from array import array
from datetime import datetime, timezone

import boto3
import psycopg
from botocore.exceptions import ClientError
from psycopg.rows import dict_row

# La rétention a UNE déclaration, dans le backend (`oto_mcp/maintenance.py`) : ce script
# tourne depuis l'arbre du tag, qui la porte (cf. `archive_connector_acl.py`).
_RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _RACINE not in sys.path:
    sys.path.insert(0, _RACINE)
from oto_mcp import retrait_seau  # noqa: E402
from oto_mcp.effacement.archives import origines  # noqa: E402
from oto_mcp.maintenance import journal_retention_days  # noqa: E402

# Les faits qui RECONSTRUISENT un run : jamais archivés, jamais supprimés. Toucher à
# cette liste, c'est décider d'oublier des exécutions — pas d'alléger un log.
RUN_FACTS = ("run_start", "run_finish")

# Ce qui reste d'un appel dans une archive sans contenu : qui, quel outil, quand, l'issue,
# la durée, les comptes, et de quoi relier les appels entre eux. Une colonne absente d'ici
# (`args`, `error`, et toute colonne à venir) part VIDE : un contenu neuf ne s'archive pas
# faute d'avoir été classé.
COLONNES_GARDEES = frozenset({
    "id", "created_at", "server", "kind", "sub", "email", "tool", "ok", "duration_ms",
    "result_size", "result_shape", "session_id", "run_id", "org_id", "client_id",
    "sentry_event_id", "request_id", "call_uid", "effective_sub", "view_as_sub",
    "error_kind", "token_id", "token_kind", "quantity", "key_mode", "provider_credits"})

# Préfixe S3. Déposé SANS ACL publique (le bucket porte les deux régimes : `upload_image`
# pose `public-read`, les blobs durables non — cf. `media_store.py`). Un journal porte des
# identifiants de compte et des arguments d'appel : il suit le régime privé.
S3_PREFIX = "journal/tool_calls"

# Suppression par lots : un DELETE de plusieurs millions de lignes tiendrait un lock long
# et gonflerait la table de tuples morts. La pause (réglable : `--pause`) laisse respirer
# l'autovacuum et étale le WAL : la base de prod checkpointe toutes les 30 s, et chaque
# page de tas touchée pour la première fois après un checkpoint s'écrit ENTIÈRE au WAL.
DELETE_BATCH = 20_000
DELETE_PAUSE_S = 1.0

# Verrou consultatif : deux exécutions concurrentes exporteraient le même mois deux fois,
# et la seconde supprimerait ce que la première est en train de lire.
LOCK_KEY = 0x07C11  # constante arbitraire, stable — ne la change pas sans raison

log = logging.getLogger("archive_tool_calls")


def _env(name: str, default: str | None = None) -> str:
    val = os.environ.get(name, default)
    if not val:
        raise SystemExit(f"variable d'environnement requise absente : {name}")
    return val


def _reglage_oui(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def archives_jours() -> int | None:
    """La durée d'une archive, en jours depuis l'appel, ou None (aucune durée posée)."""
    brut = os.environ.get("OTO_JOURNAL_ARCHIVES_JOURS", "").strip()
    if not brut:
        return None
    try:
        return int(brut)
    except ValueError:
        raise SystemExit(f"OTO_JOURNAL_ARCHIVES_JOURS={brut!r} : un nombre de jours est "
                         "attendu") from None


def _s3_client():
    return boto3.client(
        "s3",
        endpoint_url=_env("OTO_MCP_S3_ENDPOINT"),
        region_name=os.environ.get("OTO_MCP_S3_REGION", "fr-par"),
        aws_access_key_id=_env("OTO_MCP_S3_ACCESS_KEY"),
        aws_secret_access_key=_env("OTO_MCP_S3_SECRET_KEY"),
    )


class ArchiveIncoherente(RuntimeError):
    """L'état d'un jour ne permet ni d'exporter ni de reprendre sans risquer de perdre des
    lignes (ou leurs totaux). Le message dit quoi vérifier ; RIEN n'a été supprimé pour ce
    jour, sauf si le message dit le contraire (`_refuser_lignes_tardives`)."""


def _connecter() -> psycopg.Connection:
    """La connexion du passage, au fuseau UTC.

    Le nom d'un jour (`date_trunc('day', created_at)`) et sa plage (`'AAAA-MM-JJ'::date::
    timestamptz`) se calculent dans le fuseau de la session. Laissé au défaut de la base,
    un jour d'ici ne serait pas le jour des lecteurs, qui sont en UTC (`oto_mcp/db/
    _conn.py`, totaux par jour) : chaque nuit, `run_content_archived` pourrait rater ou
    attribuer à tort la clé d'un run proche de minuit, et la garde de consolidation
    comparerait deux jours différents. `SET` après l'ouverture : il prime sur tout réglage
    venu du DSN ou de l'environnement (`PGTZ`)."""
    conn = psycopg.connect(_env("DATABASE_URL"), autocommit=True)
    try:
        conn.execute("SET TIME ZONE 'UTC'")
    except BaseException:
        conn.close()
        raise
    return conn


def _cle(jour: str) -> str:
    return f"{S3_PREFIX}/{jour}.csv.gz"


def _bornes(conn: psycopg.Connection, jour: str) -> tuple[datetime, datetime]:
    """[début, fin) du jour calendaire, calculés PAR LA BASE dans le fuseau de la session :
    le même que celui de `date_trunc('day', created_at)` dans `_jours_a_archiver`. Le
    jour compté là et la plage relue ici sont donc le même ensemble de lignes. Ce fuseau
    est UTC, fixé à l'ouverture (`_connecter`) : le jour d'ici est celui des lecteurs.

    ⚠️ C'est ce qui rend ces lectures indexables : une PLAGE sur `created_at` se sert de
    `idx_tool_calls_created_at`, un prédicat sur `to_char(date_trunc(...))` d'aucun index."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", jour):
        raise ValueError(f"jour invalide : {jour!r} (attendu AAAA-MM-JJ)")
    row = conn.cursor(row_factory=dict_row).execute(
        "SELECT %(j)s::date::timestamptz AS debut, "
        "       %(j)s::date::timestamptz + interval '1 day' AS fin",
        {"j": jour},
    ).fetchone()
    return row["debut"], row["fin"]


# Les lignes archivables d'un jour : la plage, moins les faits de run. Une seule écriture,
# partagée par l'export et la preuve qui autorise la suppression.
_DU_JOUR = ("created_at >= %(debut)s AND created_at < %(fin)s "
            "AND coalesce(tool, '') <> ALL(%(facts)s)")

# Un lot de suppression : des `id` relus dans l'archive, et rien d'autre. Pas de plage de
# dates ici : elle prendrait une ligne entrée dans le jour après la preuve.
_SQL_LOT = "DELETE FROM tool_calls WHERE id = ANY(%(ids)s::bigint[])"


def _jours_a_archiver(conn: psycopg.Connection, retention_days: int) -> list[tuple[str, int]]:
    """Les jours CALENDAIRES entièrement sortis de la fenêtre, qui portent encore des
    lignes archivables.

    Le jour entier doit être derrière la borne : archiver un jour à cheval déposerait un
    fichier incomplet, que la prochaine passe ne saurait pas compléter (l'objet existe
    déjà) — on aurait effacé des lignes qui ne sont dans aucune archive.

    Le grain est le JOUR depuis le 30/11/2026 (c'était le mois) : au grain du mois, un mois
    ne partait qu'à sa fin + la rétention, la base gardait donc de 30 à 61 jours en ligne,
    et la pointe suivait le trafic jusqu'à remplir le disque de la base. Au grain du jour,
    la base garde la rétention, à un jour près. Les inscriptions mensuelles déjà au
    registre (`AAAA-MM`) restent valides telles quelles : aucune n'est réécrite.

    « Le jour finit avant `now() - rétention` » s'écrit `created_at < date_trunc('day',
    now() - rétention)` : une fin de jour est un début de jour, et le plus grand début de
    jour inférieur ou égal à la borne est sa troncature. Écrit ainsi, le prédicat se sert
    de l'index sur `created_at` — un passage sans jour éligible ne lit que les faits de
    run des jours déjà purgés."""
    rows = conn.cursor(row_factory=dict_row).execute(
        """
        SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS jour,
               count(*) AS lignes
          FROM tool_calls
         WHERE created_at < date_trunc('day', now() - %(retention)s * interval '1 day')
           AND coalesce(tool, '') <> ALL(%(facts)s)
         GROUP BY 1 ORDER BY 1
        """,
        {"facts": list(RUN_FACTS), "retention": retention_days},
    ).fetchall()
    for r in rows:
        log.info("jour archivable : %s (%s lignes)", r["jour"],
                 f"{r['lignes']:_}".replace("_", " "))
    return [(r["jour"], r["lignes"]) for r in rows]


def _inscription(conn: psycopg.Connection, jour: str) -> dict | None:
    """L'inscription d'une clé du registre (`cle`, `lignes`), ou None : un jour, ou un
    mois inscrit au grain d'avant le 30/11/2026."""
    return conn.cursor(row_factory=dict_row).execute(
        "SELECT cle, lignes FROM journal_archives WHERE mois = %s", (jour,)).fetchone()


def _refuser_mois_inscrit(conn: psycopg.Connection, jour: str) -> None:
    """Lève si le MOIS du jour est inscrit au grain du mois (`AAAA-MM`).

    Un mois inscrit qui porte encore des lignes, c'est une suppression mensuelle
    interrompue avant le passage au grain du jour. `_inscription(conn, jour)` ne lit que
    la clé du jour : sans cette garde, ces lignes partiraient dans des objets de jour sans
    qu'on vérifie qu'elles sont déjà dans l'objet du mois — des doublons au froid, comptés
    deux fois par l'extraction d'un tenant."""
    mois = jour[:7]
    inscription = _inscription(conn, mois)
    if inscription is not None:
        raise ArchiveIncoherente(
            f"{jour} : mois {mois} inscrit au grain du mois ({inscription['cle']}), lignes "
            "restantes : à reprendre à la main (vérifier qu'elles sont dans l'objet du mois "
            "avant de les supprimer) ; rien exporté, rien supprimé.")


def _refuser_jour_non_consolide(conn: psycopg.Connection, jour: str) -> None:
    """Lève si le jour n'est pas inscrit dans `journal_jours_consolides`.

    Les totaux par jour (facturation, monitoring) se calculent depuis ces lignes, et ne
    sont jamais purgés. Supprimer un jour avant sa consolidation (maintenance
    `journal-jour` en retard) le ferait consolider plus tard à zéro, sans erreur : des
    totaux faux en silence. Les deux registres comptent en jours UTC (`_connecter`)."""
    consolide = conn.cursor(row_factory=dict_row).execute(
        "SELECT EXISTS (SELECT 1 FROM journal_jours_consolides WHERE jour = %s::date) AS ok",
        (jour,)).fetchone()["ok"]
    if not consolide:
        raise ArchiveIncoherente(
            f"{jour} : jour absent de journal_jours_consolides (maintenance journal-jour en "
            "retard ?). Le supprimer maintenant figerait ses totaux à zéro : le consolider "
            "d'abord ; rien exporté, rien supprimé.")


def _objet_present(s3, bucket: str, key: str) -> int | None:
    """Taille de l'objet s'il existe, None s'il n'existe pas.

    ⚠️ Seul un « introuvable » vaut absence. Un refus d'accès ou une panne réseau n'est
    PAS une absence : le prendre pour tel ferait réexporter, donc écraser."""
    try:
        return s3.head_object(Bucket=bucket, Key=key)["ContentLength"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return None
        raise


def _colonnes(conn: psycopg.Connection) -> str:
    """Ce que l'export lit : tout, ou les seules `COLONNES_GARDEES`, les autres vides à
    leur place."""
    if not _reglage_oui("OTO_JOURNAL_ARCHIVES_SANS_CONTENU"):
        return "*"
    noms = [r[0] for r in conn.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid = 'tool_calls'::regclass "
        "AND attnum > 0 AND NOT attisdropped ORDER BY attnum").fetchall()]
    return ", ".join(f'"{n}"' if n in COLONNES_GARDEES else f'NULL AS "{n}"' for n in noms)


def _export_jour(conn: psycopg.Connection, s3, bucket: str, jour: str) -> str:
    """Exporte un jour en CSV gzip et le dépose sur l'Object Storage.

    Passe par un fichier temporaire plutôt qu'un flux en mémoire : un jour de forte
    charge pèse plusieurs centaines de Mo bruts. ⚠️ La box a un `/` étroit (incident disque du 2026-07-24) — l'espace est
    vérifié avant, et le temporaire est retiré quoi qu'il arrive.

    ⚠️ N'ÉCRASE JAMAIS un objet existant (#1197) : c'est ici, au point d'écriture, que la
    garde est posée, quel que soit le chemin qui y mène. Les lignes sortent dans l'ordre
    où la base les lit (un seul parcours, sans tri) : chacune porte son `id` et sa date."""
    key = _cle(jour)
    if _objet_present(s3, bucket, key) is not None:
        raise ArchiveIncoherente(
            f"s3://{bucket}/{key} existe déjà : export refusé, une archive n'est jamais "
            "écrasée. Lire l'état du jour (registre `journal_archives`, objet) avant tout.")
    free = shutil.disk_usage(tempfile.gettempdir()).free
    if free < 2 * 1024**3:
        raise SystemExit(
            f"moins de 2 Go libres sur {tempfile.gettempdir()} ({free // 1024**2} Mo) — "
            "export refusé plutôt que remplir le disque de la box")
    debut, fin = _bornes(conn, jour)

    fd, path = tempfile.mkstemp(prefix=f"tool_calls-{jour}-", suffix=".csv.gz")
    os.close(fd)
    try:
        # ⚠️ Ne PAS compter les enregistrements en comptant les sauts de ligne du flux :
        # `args` et `error` en contiennent, et le CSV les porte entre guillemets. Mesuré
        # le 2026-08-27 : 12 830 « lignes » annoncées pour 12 459 enregistrements réels.
        # Le seul compte juste est celui de la base — un compteur qui ment dans un log
        # d'archivage est pire qu'absent, c'est lui qu'on interrogera pour vérifier.
        with gzip.open(path, "wb") as gz:
            with conn.cursor().copy(
                f"COPY (SELECT {_colonnes(conn)} FROM tool_calls WHERE {_DU_JOUR}) "
                "TO STDOUT WITH (FORMAT csv, HEADER true)",
                {"facts": list(RUN_FACTS), "debut": debut, "fin": fin},
            ) as copy:
                for chunk in copy:
                    gz.write(chunk)
        taille = os.path.getsize(path)
        log.info("export %s : %s Mo compressés", jour, round(taille / 1024**2, 1))
        s3.upload_file(path, bucket, key)  # pas d'ACL : objet privé
    finally:
        os.unlink(path)

    meta = s3.head_object(Bucket=bucket, Key=key)
    if meta["ContentLength"] != taille:
        raise SystemExit(
            f"archive {key} déposée incomplète ({meta['ContentLength']} != {taille} "
            "octets) — AUCUNE suppression effectuée")
    log.info("archive déposée : s3://%s/%s (%s octets)", bucket, key, meta["ContentLength"])
    return key


class _Ids:
    """Ensemble d'`id` en bitmap par blocs de 65 536 (8 Ko le bloc) : un mois de 9 M
    lignes aux `id` contigus tient en ~1 Mo, là où un `set` Python en prendrait 500."""

    def __init__(self) -> None:
        self._blocs: dict[int, bytearray] = {}
        self.distincts = 0

    def ajouter(self, n: int) -> None:
        bloc = self._blocs.setdefault(n >> 16, bytearray(8192))
        octet, bit = (n & 0xFFFF) >> 3, 1 << (n & 7)
        if not bloc[octet] & bit:
            bloc[octet] |= bit
            self.distincts += 1

    def __contains__(self, n: int) -> bool:
        bloc = self._blocs.get(n >> 16)
        return bloc is not None and bool(bloc[(n & 0xFFFF) >> 3] & (1 << (n & 7)))


def _relire_archive(s3, bucket: str, key: str) -> tuple[int, int, _Ids]:
    """Relit l'archive DEPUIS l'Object Storage, en flux : (enregistrements, colonnes, ids).

    ⚠️ C'est la garantie qui autorise la suppression, et elle ne se déduit d'aucune autre.
    Comparer la taille du dépôt à celle du fichier local prouve que l'upload n'a rien
    perdu — pas que l'export contenait tout, ni qu'il se relit. La seule preuve est de
    refaire le chemin du jour où on en aura besoin : télécharger, décompresser, parser.

    Lu en flux : une archive pèse plusieurs centaines de Mo, la charger entière en
    mémoire sur la box la mettrait en difficulté."""
    # Un `args` peut être gros ; le défaut de `csv` coupe à 128 ko. ⚠️ La limite est
    # GLOBALE au processus : relevée sans être rendue, elle désarmait toute autre lecture
    # CSV du même processus — vécu le 09/10/2026 (#1111) : relu par un banc, ce script
    # laissait la limite à 10 Mo et la garde « cellule trop grosse » de
    # `oto_mcp/csv_tolerant.py` ne se déclenchait plus. Relevée le temps de la relecture,
    # rendue à la sortie, quoi qu'il arrive.
    limite_avant = csv.field_size_limit(10_000_000)
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"]
        ids = _Ids()
        with gzip.GzipFile(fileobj=body) as gz:
            lecteur = csv.reader(io.TextIOWrapper(gz, encoding="utf-8"))
            entete = next(lecteur, None)
            if not entete:
                raise SystemExit(f"archive {key} vide ou illisible — AUCUNE suppression effectuée")
            col, relus = entete.index("id"), 0
            for rec in lecteur:
                ids.ajouter(int(rec[col]))
                relus += 1
    finally:
        csv.field_size_limit(limite_avant)
    return relus, len(entete), ids


def _hors_archive(conn: psycopg.Connection, jour: str, ids: _Ids) -> tuple[array, int, list[int]]:
    """Lignes archivables du jour encore en base : (les `id` présents dans l'archive,
    combien en sont absentes, quelques `id` absents). Lu en flux, par la plage indexée.
    Les `id` présents sont les seuls que la suppression visera : 8 octets chacun."""
    debut, fin = _bornes(conn, jour)
    presentes, absentes, exemples = array("q"), 0, []
    with conn.cursor().copy(
        f"COPY (SELECT id FROM tool_calls WHERE {_DU_JOUR}) TO STDOUT",
        {"facts": list(RUN_FACTS), "debut": debut, "fin": fin},
    ) as copy:
        copy.set_types(["int8"])
        for (id_,) in copy.rows():
            if id_ in ids:
                presentes.append(id_)
            else:
                absentes += 1
                if len(exemples) < 5:
                    exemples.append(id_)
    return presentes, absentes, exemples


def _prouver(conn: psycopg.Connection, s3, bucket: str, jour: str,
             inscription: dict | None, objet_present: bool) -> tuple[int, array]:
    """Seule autorisation de supprimer, pour un objet qui vient d'être déposé comme pour une
    reprise : rend le compte de l'archive et les `id` à supprimer, tous relus dans l'archive.
    Lève sinon. Ne réexporte jamais.

    La preuve : l'objet se relit ; son compte est celui de l'inscription ; chaque ligne
    du jour encore en base y figure par son `id`. Sans inscription (dépôt de ce passage,
    passage coupé avant l'inscription, ou `--export-only`), l'objet n'est accepté que s'il porte
    EXACTEMENT les lignes en base — même compte, aucun doublon, chaque `id` couvert."""
    key = _cle(jour)
    if inscription is not None and inscription["cle"] != key:
        raise ArchiveIncoherente(
            f"{jour} : le registre désigne {inscription['cle']}, ce script écrit {key}. "
            "Vérifier lequel porte le jour avant toute suppression.")
    if not objet_present:
        raise ArchiveIncoherente(
            f"{jour} : inscrit au registre ({inscription['lignes']} lignes) mais "
            f"s3://{bucket}/{key} est ABSENT. Les lignes déjà supprimées ne sont peut-être "
            "plus nulle part : retrouver l'objet (versions, autre bucket) avant tout ; "
            "ne PAS retirer l'inscription pour réexporter.")
    relus, colonnes, ids = _relire_archive(s3, bucket, key)
    if ids.distincts != relus:
        raise ArchiveIncoherente(
            f"{jour} : s3://{bucket}/{key} porte {relus} enregistrements pour "
            f"{ids.distincts} id distincts — archive à examiner, rien supprimé.")
    if inscription is not None and relus != inscription["lignes"]:
        raise ArchiveIncoherente(
            f"{jour} : s3://{bucket}/{key} relu à {relus} enregistrements, le registre en "
            f"inscrit {inscription['lignes']}. L'objet a été remplacé ou tronqué : comparer "
            "aux versions de l'objet avant toute suppression.")
    presentes, absentes, exemples = _hors_archive(conn, jour, ids)
    restantes = len(presentes) + absentes
    if inscription is None and (absentes or relus != restantes):
        raise ArchiveIncoherente(
            f"{jour} : s3://{bucket}/{key} existe sans inscription et ne porte pas exactement "
            f"les {restantes} lignes en base ({relus} enregistrements, {absentes} lignes en "
            "base absentes de l'objet). Ce n'est pas l'export de ce qui reste : l'examiner "
            "(lignes entrées dans ce jour depuis l'export, dépôt d'un autre passage, autre "
            "base ?) ; il ne sera ni écrasé ni adopté, "
            "rien supprimé.")
    if absentes:
        raise ArchiveIncoherente(
            f"{jour} : {absentes} des {restantes} lignes encore en base ne sont PAS dans "
            f"s3://{bucket}/{key} (ex. id {exemples}). Des lignes sont entrées dans ce jour "
            "après l'export : les examiner ; rien supprimé.")
    log.info("%s : s3://%s/%s relu, %s enregistrements, %s colonnes, couvre les %s lignes "
             "encore en base (%s)", jour, bucket, key, relus, colonnes, restantes,
             "déjà inscrit" if inscription else "à inscrire")
    return relus, presentes


def _record_archive(conn: psycopg.Connection, jour: str, key: str, lignes: int) -> None:
    """Inscrit le jour au registre des archives (#665) — la source de « contenu
    archivé le … » sur la page d'un run.

    Une inscription ne se réécrit JAMAIS (#1197) : la réécrire avec le compte d'une
    reprise effaçait la trace des lignes déjà supprimées. Un jour déjà inscrit ici est
    une incohérence (le passage l'a lu non inscrit). Aucune exception n'est rattrapée :
    sans inscription, pas de suppression."""
    inseres = conn.execute(
        """
        INSERT INTO journal_archives (mois, cle, lignes) VALUES (%(mois)s, %(cle)s, %(lignes)s)
        ON CONFLICT (mois) DO NOTHING
        """,
        {"mois": jour, "cle": key, "lignes": lignes},
    ).rowcount
    if inseres != 1:
        raise ArchiveIncoherente(
            f"{jour} : déjà inscrit au registre alors que ce passage l'a lu non inscrit "
            "(autre exécution hors verrou ?). L'inscription existante est gardée ; rien "
            "supprimé.")
    log.info("registre : %s inscrit comme archivé (%s)", jour, key)


def _delete_jour(conn: psycopg.Connection, ids: array, pause_s: float = DELETE_PAUSE_S) -> int:
    """Supprime les lignes dont `_prouver` a relu l'`id` dans l'archive, par lots bornés sur
    la clé primaire. Chaque lot est sa propre transaction : interrompu, le passage suivant
    reprend là où la base en est."""
    total = 0
    for i in range(0, len(ids), DELETE_BATCH):
        # Un tableau PostgreSQL écrit en texte : en `list`, psycopg gardait en mémoire une
        # centaine d'octets par `id` d'un lot à l'autre (mesuré, +90 Mo au million).
        lot = "{" + ",".join(map(str, ids[i:i + DELETE_BATCH])) + "}"
        n = conn.execute(_SQL_LOT, {"ids": lot}).rowcount
        total += n
        log.info("  supprimé %s lignes (cumul %s)", n, total)
        time.sleep(pause_s)
    return total


def _refuser_lignes_tardives(conn: psycopg.Connection, jour: str, key: str) -> None:
    """Lève si le jour porte encore des lignes archivables une fois l'archive purgée : elles
    y sont entrées après la preuve, donc ne sont pas dans l'archive. Elles restent en base.
    La même fin que la reprise, qui les refuserait au passage suivant."""
    _, restantes, exemples = _hors_archive(conn, jour, _Ids())
    if restantes:
        raise ArchiveIncoherente(
            f"{jour} : {restantes} lignes entrées dans ce jour pendant la suppression ne sont "
            f"PAS dans {key} (ex. id {exemples}). Elles restent en base, à examiner ; les "
            "lignes archivées, elles, ont été supprimées.")


def _archives_echues(conn: psycopg.Connection, jours: int) -> list[dict]:
    """Les inscriptions dont le dernier appel possible a plus de `jours` jours et qui ont
    encore leur objet, aux deux grains (`AAAA-MM-JJ`, `AAAA-MM`)."""
    return conn.cursor(row_factory=dict_row).execute(
        """
        SELECT mois, cle, lignes FROM journal_archives
         WHERE cle <> ''
           AND CASE length(mois)
               WHEN 10 THEN mois::date::timestamptz + interval '1 day'
               ELSE (mois || '-01')::date::timestamptz + interval '1 month' END
               <= now() - %s * interval '1 day'
         ORDER BY mois
        """, (jours,)).fetchall()


def _retirer_archive(conn: psycopg.Connection, s3, bucket: str, statut: str | None,
                     archive: dict) -> None:
    """Retire l'objet d'une archive échue pour de bon (toutes ses versions, et celles des
    objets qu'une réécriture aurait laissés), le vérifie, PUIS vide l'inscription. Coupé
    entre les deux, le passage suivant recommence : retirer une clé absente ne coûte rien."""
    for cle in (archive["cle"], *(c for _, c in origines(archive["cle"]))):
        retrait_seau.retirer(s3, bucket, statut, cle)
        if retrait_seau.reste(s3, bucket, statut, cle):
            raise ArchiveIncoherente(
                f"{archive['mois']} : il reste une version de s3://{bucket}/{cle} après son "
                "retrait — l'inscription est gardée telle quelle.")
    n = conn.execute(
        "UPDATE journal_archives SET cle = '', lignes = 0 WHERE mois = %s AND cle = %s",
        (archive["mois"], archive["cle"])).rowcount
    if n != 1:
        raise ArchiveIncoherente(f"{archive['mois']} : l'inscription a changé pendant le "
                                 "retrait de son objet : à examiner.")


def _conserver_archives(conn: psycopg.Connection, bucket: str,
                        args: argparse.Namespace) -> str:
    """Applique la durée des archives, sous le verrou du passage. Rend ce qu'en dit la
    trace (vide sans durée posée)."""
    jours = args.archives_jours
    if jours is None:
        return ""
    if jours <= args.retention_days:
        raise SystemExit(f"durée des archives ({jours} j) : elle compte depuis l'appel, "
                         f"elle doit dépasser la rétention en ligne ({args.retention_days} j)")
    echues = _archives_echues(conn, jours)
    bilan = (f"archives de plus de {jours} j : {len(echues)} "
             f"({sum(a['lignes'] for a in echues)} appels)")
    if args.dry_run or args.export_only or not _reglage_oui("OTO_JOURNAL_ARCHIVES_RETIRER"):
        log.info("%s — comptées, aucune retirée", bilan)
        return f"{bilan}, comptées"
    if echues:
        s3 = _s3_client()
        statut = retrait_seau.statut_versionnement(s3, bucket)
        for archive in echues:
            _retirer_archive(conn, s3, bucket, statut, archive)
            log.info("archive %s retirée (%s appels)", archive["mois"], archive["lignes"])
    log.info("%s — retirées", bilan)
    return f"{bilan}, retirées"


# La cause d'un échec, telle que la trace la garde : assez pour savoir quoi lire dans le
# journal de l'unité, pas un second journal.
DETAIL_MAX = 2000


def _noter_passage(conn: psycopg.Connection, debut: datetime, *, ok: bool,
                   jours: list[str], detail: str) -> None:
    """Trace le passage dans `journal_archive_passages` (cf. l'en-tête). Aucune exception
    n'est rattrapée : un passage réussi qu'on ne sait pas tracer échoue, pour que l'unité
    le dise, plutôt que de laisser la lecture le croire en retard sans raison visible."""
    conn.execute(
        "INSERT INTO journal_archive_passages (started_at, ok, mois_archives, detail) "
        "VALUES (%s, %s, %s, %s)",
        (debut, ok, len(jours), detail[:DETAIL_MAX]),
    )
    log.info("passage tracé : %s, %s jours archivés", "réussi" if ok else "en échec", len(jours))


def _passage(conn: psycopg.Connection, bucket: str, args: argparse.Namespace,
             faits: list[str]) -> None:
    """Le passage lui-même, sous le verrou. Ajoute à `faits` chaque jour archivé PUIS
    purgé, au fil de l'eau : un échec au troisième jour laisse les deux premiers comptés."""
    jours = _jours_a_archiver(conn, args.retention_days)
    if not jours:
        log.info("rien à archiver : aucun jour entièrement sorti de la fenêtre.")
        return
    if args.dry_run:
        log.info("à blanc : %s jours partiraient (%s)", len(jours),
                 ", ".join(j for j, _ in jours))
        return

    s3 = _s3_client()
    for jour, _ in jours:
        _refuser_mois_inscrit(conn, jour)
        _refuser_jour_non_consolide(conn, jour)
        key = _cle(jour)
        inscription = _inscription(conn, jour)
        depose = _objet_present(s3, bucket, key) is not None
        if inscription is None and not depose:
            _export_jour(conn, s3, bucket, jour)
            depose = True
        lignes, ids = _prouver(conn, s3, bucket, jour, inscription, depose)
        if args.export_only:
            log.info("%s : %s lignes archivées dans %s — suppression NON demandée",
                     jour, lignes, key)
            continue
        if inscription is None:
            _record_archive(conn, jour, key, lignes)
        supprimees = _delete_jour(conn, ids, args.pause)
        _refuser_lignes_tardives(conn, jour, key)
        faits.append(jour)
        log.info("%s : %s lignes archivées dans %s, %s supprimées de la base",
                 jour, lignes, key, supprimees)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="n'exporte rien et ne supprime rien : dit seulement ce qui partirait")
    parser.add_argument("--export-only", action="store_true",
                        help="dépose et vérifie l'archive, mais NE SUPPRIME RIEN. C'est ce qui "
                             "permet d'exercer le chemin réel — export, upload, vérification — "
                             "sans engager la moitié irréversible ; à blanc on ne prouve rien.")
    parser.add_argument("--retention-days", type=int,
                        default=journal_retention_days(),
                        help="fenêtre gardée en ligne (OTO_JOURNAL_RETENTION_DAYS, défaut 30)")
    parser.add_argument("--pause", type=float, default=DELETE_PAUSE_S,
                        help=f"secondes entre deux lots de suppression (défaut {DELETE_PAUSE_S}) : "
                             "étale le WAL et laisse suivre l'autovacuum")
    parser.add_argument("--archives-jours", type=int, default=archives_jours(),
                        help="durée d'une archive, en jours depuis l'appel "
                             "(OTO_JOURNAL_ARCHIVES_JOURS ; sans elle, aucune n'est échue)")
    args = parser.parse_args()

    from oto_mcp import journal_erreurs
    journal_erreurs.configurer("%(asctime)s %(levelname)s %(message)s")
    log.info("=== archivage du journal d'appels — rétention %s j%s ===",
             args.retention_days, " (À BLANC)" if args.dry_run else "")

    bucket = _env("OTO_MCP_S3_BUCKET")
    with _connecter() as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
            log.warning("une autre exécution tient le verrou — abandon (rien n'a été touché)")
            return 0
        try:
            # Un exercice à la main (à blanc, `--export-only`) ne purge pas : il ne dit
            # rien de la santé du travail planifié, il ne laisse donc pas de trace.
            trace = not (args.dry_run or args.export_only)
            if trace and conn.execute(
                    "SELECT to_regclass('journal_archive_passages')").fetchone()[0] is None:
                # Comme pour le registre : AVANT toute suppression. Un passage qui purge
                # sans pouvoir le tracer laisserait l'alerte dire « en retard » alors que
                # l'archive a tourné (schéma plus ancien que le script : migration non
                # jouée, retour arrière de couleur).
                raise SystemExit("table journal_archive_passages absente : jouer "
                                 "`oto-mcp migrer upgrade head` — rien n'a été touché")
            debut = conn.execute("SELECT now()").fetchone()[0]
            faits: list[str] = []
            try:
                _passage(conn, bucket, args, faits)
                conservees = _conserver_archives(conn, bucket, args)
            except (Exception, SystemExit) as exc:
                if trace:
                    cause = f"{type(exc).__name__}: {exc}"
                    try:
                        _noter_passage(conn, debut, ok=False, jours=faits, detail=cause)
                    except Exception:
                        # L'échec du passage reste l'erreur relevée ; celui de sa trace
                        # est dit ici, et la lecture le verra en retard.
                        log.exception("trace de l'échec impossible")
                raise
            if trace:
                _noter_passage(conn, debut, ok=True, jours=faits, detail=(
                    "jours archivés : " + ", ".join(faits) if faits
                    else "aucun jour éligible") + (f" ; {conservees}" if conservees else ""))
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))

    log.info("=== terminé à %s ===", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
