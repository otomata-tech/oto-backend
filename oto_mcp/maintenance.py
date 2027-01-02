"""Les travaux de maintenance du backend — hors du démarrage (ADR 0065, lot 0).

Quatre travaux tournaient à la fin d'`init_db`, donc **à chaque boot de chaque
environnement**, dans une fenêtre de healthcheck finie (120 s, sonde directe
`127.0.0.1:9103`). Ils avaient la forme d'un cron et le coût d'un cron : purger,
re-projeter, poser des index — le seul poste du démarrage dont la durée suit la
taille de la base, donc le seul qui transformera un jour un déploiement sain en
rollback sans que rien n'ait changé dans le lot.

Ils sont ici, chacun nommé, chacun jouable seul :

    oto-mcp maintenance retention     purge du fil des runs + des runs sans faits
    oto-mcp maintenance revisions     purge du journal des révisions de ligne au-delà
                                          de OTO_JOURNAL_REVISIONS_RETENTION_DAYS (90 j),
                                          sauf l'import d'une ligne vivante (oto#273)
    oto-mcp maintenance blocks        re-projection du corps des nœuds en blocs
    oto-mcp maintenance key-indexes   vérification EN LECTURE SEULE de la clé métier
                                          matérialisée (index unique valide, aucun
                                          `ds_bkey_*` survivant, aucune `bkey` fausse)
    oto-mcp maintenance instagram-tokens  renouvellement des autorisations
                                          Instagram avant leur terme
    oto-mcp maintenance unipile-fin-de-droit  préavis puis suppression chez unipile
                                          des comptes sur la clé plateforme d'une org
                                          qui a perdu le droit `unipile` (#806) —
                                          À BLANC tant que OTO_UNIPILE_FIN_DE_DROIT
                                          n'est pas posé
    oto-mcp maintenance unipile-orphelins  suppression chez unipile des comptes de la
                                          clé plateforme qu'aucune ligne ne rattache,
                                          créés depuis plus d'1 h et après la borne
                                          OTO_UNIPILE_ORPHELINS_DEPUIS (#2211) — À
                                          BLANC tant que OTO_UNIPILE_ORPHELINS et
                                          OTO_UNIPILE_CLE_EXCLUSIVE ne sont pas
                                          posés tous les deux
    oto-mcp maintenance check-boot    rejoue l'ordre du boot en transaction ANNULÉE
    oto-mcp maintenance apollo-phones facture les reveals de téléphone de la clé
                                          plateforme que personne n'a relus, puis
                                          retire ceux reçus au-delà de trente jours
    oto-mcp maintenance digest-lecteurs  résumé quotidien des lecteurs d'une procédure
                                          partagée par lien, à son propriétaire —
                                          À BLANC tant que OTO_DIGEST_LECTEURS
                                          n'est pas posé
    oto-mcp maintenance journal-jour  totaux du journal par jour UTC : consolide la
                                          veille et les jours clos qui suivent le dernier
                                          consolidé, au plus 7 (#1147) — l'historique se
                                          rattrape à la main (scripts/rattraper_journal_jour.py)
    oto-mcp maintenance slack-agent-posts  retire les messages Slack notés sous un agent
                                          au-delà de trente jours
    oto-mcp maintenance copilot       purge des conversations de l'agent intégré sans vie
                                          depuis 30 jours (leurs annulations avec) et de
                                          ses jours de dépense de plus de 30 jours
    oto-mcp maintenance app-row-files purge des fichiers joints à une ligne de tableau
                                          supprimée depuis 30 jours (aucune rétention sinon)
                                          et de la trace des retraits de plus de 12 mois
    oto-mcp maintenance app-files     passage sur la file des objets à retirer du stockage
                                          (ce qui était échu avant elle attend
                                          OTO_EFFACEMENTS_ANCIENS), où entrent les
                                          fichiers déposés dans une app depuis
                                          30 jours (l'objet d'abord, puis la ligne)
    oto-mcp maintenance app-reads     purge du journal des lectures d'app au-delà de
                                          180 jours (jours UTC)
    oto-mcp maintenance emails-planifies  réduit les emails planifiés finis depuis 7 jours
                                          (envoyés) ou 30 (échoués, annulés) ; ceux finis
                                          avant cette règle sont COMPTÉS, pas touchés, tant
                                          qu'OTO_EMAILS_PLANIFIES_ANCIENS n'est pas posé ;
                                          rien n'est réduit sans OTO_CONTENUS_REDUITS
    oto-mcp maintenance higgsfield-jobs facture les travaux Higgsfield de la clé plateforme
                                          aboutis que personne n'a relus, sous l'org qui
                                          les a soumis
    oto-mcp maintenance transcriptions  durée de conservation des travaux de
                                          transcription ; les travaux finis avant cette
                                          règle sont COMPTÉS, pas touchés, tant que
                                          OTO_TRANSCRIPTIONS_ANCIENNES n'est pas posé ;
                                          rien n'est vidé sans OTO_CONTENUS_REDUITS
    oto-mcp maintenance transcriptions-audio  l'audio de travail resté après la fin de
                                          son travail — même réglage pour les anciens
    oto-mcp maintenance all           ceux du timer quotidien, dans l'ordre

    oto-mcp maintenance index-concurrents <révision>
                                            pose à la main les index CONCURRENTLY
                                            d'une révision que sa migration refuse de
                                            construire (docs/migrations-versionnees.md
                                            §5.1) — PAS un travail : voir plus bas
    oto-mcp maintenance orphelins [--appliquer]
                                            retire les références à un connecteur absent
                                            du catalogue servi (#905) — À BLANC par
                                            défaut ; jamais les credentials sans
                                            `--credentials --preavis-echu AAAA-MM-JJ`
                                            échu — PAS un travail : voir plus bas
    oto-mcp maintenance jetons-en-meta [--appliquer] [--connecteur NOM ...]
                                            retire de `connector_credentials.meta` les
                                            clés de forme jeton (liste fermée
                                            `BEARER_META_KEYS`) des connecteurs google,
                                            memento, atlassian, folkmcp — À BLANC par
                                            défaut ; pour google, APRÈS le déploiement
                                            du code qui n'y range plus le jeton — PAS
                                            un travail : voir plus bas
    oto-mcp maintenance secrets-d-application [--appliquer] [--sans-effacer]
                                            scelle au coffre les secrets d'application
                                            OAuth de l'instance encore en clair dans
                                            `connector_settings`, puis efface le clair —
                                            À BLANC par défaut — PAS un travail : voir
                                            plus bas
    oto-mcp maintenance jetons-de-lien [--appliquer] [--sans-effacer]
                                            scelle les jetons de lien (page publique,
                                            procédure partagée) encore en clair :
                                            enveloppe et empreinte, relecture vérifiée,
                                            puis clair vidé — À BLANC par défaut —
                                            PAS un travail : voir plus bas
    oto-mcp maintenance apps-lecteurs-actifs [--appliquer] [--jours N]
                                            les partages d'app `viewer` par lesquels
                                            quelqu'un a fait un geste (écrire, lancer,
                                            déposer) dans les N derniers jours (30), et
                                            qui ne cliquerait plus sans Use : à blanc,
                                            l'audit ; `--appliquer` les passe en
                                            `contributor`, APRÈS `migrer upgrade head`
                                            — PAS un travail : voir plus bas
    oto-mcp maintenance images-connues-reprise [--appliquer]
                                            apprend les images du HTML et du manifeste
                                            (vivants et brouillons) des apps enregistrées
                                            avant le lot `images_connues`, rattachées à
                                            l'org de l'app : à blanc, le compte ;
                                            `--appliquer` (lot allumé par
                                            `OTO_IMAGES_CONNUES_ENABLED=1`) les pose au
                                            registre — PAS un travail : voir plus bas
    oto-mcp maintenance copies-du-coffre
                                            copie le coffre d'un connecteur renommé
                                            sous son nouveau nom — l'étape que le
                                            démarrage joue aussi ; la porte d'une cible
                                            la joue AVANT `migrer upgrade head`
                                            (une révision de renommage lit ces
                                            copies) — PAS un travail : voir plus bas
    oto-mcp maintenance agents-sans-office
                                            compte à blanc (lecture seule) : partages
                                            d'agents posés d'office encore en écriture,
                                            leurs agents et orgs, forfaits prêtés,
                                            réglages d'org qui portent encore une clé
                                            d'agent, partages en écriture sans marque —
                                            des nombres, rejouable, PAS un travail
    oto-mcp maintenance empreintes-2fa [--appliquer]
                                            pose l'empreinte de double authentification
                                            des comptes qui n'en ont pas, lue chez
                                            Logto, sans jamais fermer de session —
                                            À BLANC par défaut — PAS un travail : voir
                                            plus bas
    oto-mcp maintenance assistant-logto <assistant> [--appliquer]
                                            crée chez Logto l'application tierce d'un
                                            assistant sans CIMD (le-chat, grok), ou d'une
                                            personne pour Gemini, la relit et affiche son
                                            identifiant — À BLANC par défaut ; ne modifie
                                            ni ne supprime aucune application — PAS un
                                            travail : voir plus bas
    oto-mcp maintenance rechiffrer-coffre [--apply | --verifier] [--lot N]
                                            passe sous la clé d'écriture du coffre
                                            (`OTO_MCP_CLE_ECRITURE`) toute valeur de
                                            `COLONNES_CHIFFREES` qui n'y est pas encore,
                                            par lots validés un à un, sous condition —
                                            À BLANC par défaut ; relancée sous
                                            l'écriture `01`, c'est le retour arrière
                                            (docs/connector-vault.md) — PAS un travail :
                                            voir plus bas
    oto-mcp maintenance cles-en-doublon     fusionne les lignes d'un même tableau qui
                                            portent la même clé métier (la révision de
                                            `bkey` les refuse) — À BLANC par défaut,
                                            `--apply` pour écrire, PAS dans `all`
    oto-mcp maintenance journal-tokens      purge rétroactive des jetons écrits en
                                            clair dans le journal (#558) — À BLANC
                                            par défaut, `--apply` pour écrire
    oto-mcp maintenance cles-plateforme-au-format
                                            réécrit au format du coffre les clés
                                            plateforme posées brutes d'un connecteur
                                            multi-champs — À BLANC par défaut,
                                            `--apply` pour écrire, `--strict` pour
                                            qu'une clé illisible sorte en erreur
    oto-mcp maintenance cles-transcription-finies
                                            vide la clé d'API chiffrée des travaux de
                                            transcription finis qui la portent encore,
                                            par lots — À BLANC par défaut (des comptes
                                            par statut), `--apply` pour écrire ; jamais
                                            un travail en file ou en cours ; s'il reste
                                            des clés après `--apply`, sortie 1 même
                                            sans `--strict`

Trois propriétés qu'aucun de ces travaux ne perd en changeant de porte :
**idempotents** (les rejouer ne change rien), **fail-open par travail** (un échec
est journalisé, les autres continuent, le code de sortie reste 0 sauf `--strict`),
**journalisés** (une ligne par travail, avec sa durée et son compte).

⚠️ **Un seul exécutant par base.** Le timer est posé par la livraison
(`deploy/oto-backend.sh`), une fois par instance : deux exécutants sur la même base ne
feraient que se disputer les mêmes lignes.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("oto_mcp.maintenance")

# Fenêtre de rétention du JOURNAL d'appels, en jours — **une seule politique** (#426),
# le même nom d'environnement et le même défaut que `deploy/archive_tool_calls.py`.
# C'était le point du lot : il y en avait DEUX, 30 j au boot et 90 j au timer, et la
# plus courte gagnait en silence — le boot supprimait sans exporter, donc l'archive S3
# posée le 27/08 n'aurait jamais trouvé un mois complet à prendre (mesuré le 28/08 :
# 0 ligne au-delà de 30 j sur 969 314). Ce module ne purge PAS le journal (c'est
# l'archive qui le fait, après l'avoir exporté) ; il purge à la MÊME borne ce qui
# n'a pas d'archive : les étiquettes de runs devenues orphelines.
# 30 jours en ligne depuis le 22/10/2026 (90 avant) ; au-delà, chaque jour clos est
# archivé sur S3 et lisible à la demande. C'est la SEULE déclaration du défaut : le
# script d'archive la lit d'ici (`journal_retention_days`), il n'en a pas de copie.
JOURNAL_RETENTION_DEFAULT_DAYS = 30


def journal_retention_days() -> int:
    """La rétention EN LIGNE du journal d'appels, en jours : `OTO_JOURNAL_RETENTION_DAYS`,
    sinon `JOURNAL_RETENTION_DEFAULT_DAYS`. Lue à l'appel : le script d'archive la lit
    à son lancement, ce module une fois à l'import."""
    return int(os.environ.get("OTO_JOURNAL_RETENTION_DAYS",
                              str(JOURNAL_RETENTION_DEFAULT_DAYS)))


_JOURNAL_RETENTION_DAYS = journal_retention_days()
# Le fil des runs hébergés a SA fenêtre, et ce n'est pas une seconde politique de
# rétention du journal : c'est un autre objet. Le fil est l'état d'exécution d'un
# run, pas sa vérité — celle-ci est au journal, et un run se reprend par le journal
# (ADR 0064-D3). On l'efface donc plus court, sans archive.
_RUN_THREAD_RETENTION_DAYS = int(
    os.environ.get("OTO_MCP_RUN_THREAD_RETENTION_DAYS", "30"))


# --------------------------------------------------------------------------- #
# Les travaux
# --------------------------------------------------------------------------- #

def retention(*, dry_run: bool = False) -> dict:
    """Purge bornée : les runs sans faits, puis le fil des runs hébergés.

    **Ne touche pas `tool_calls`.** La rétention du journal appartient à
    `deploy/archive_tool_calls.py` (timer `oto-journal-archive`), qui EXPORTE le mois
    au froid S3 avant de le supprimer. Le boot, lui, supprimait à 30 jours *sans rien
    exporter* — mesuré le 2026-08-28 : 0 ligne au-delà de 30 j dans une table de
    969 314 lignes, donc l'archive posée le 27/08 n'aurait jamais trouvé un seul mois
    à archiver. Ce n'était pas une politique en double, c'était une politique qui en
    annulait une autre.

    Un run dont les faits sont partis au froid devient une étiquette qui annonce
    « prospection Q3 → done » au-dessus d'une page vide (#289) : on l'efface, à la
    même borne que le journal.
    """
    from .db import run_thread, usage
    out: dict = {"retention_days": _JOURNAL_RETENTION_DAYS,
                 "run_thread_days": _RUN_THREAD_RETENTION_DAYS}
    if dry_run:
        out["orphan_runs"] = usage.count_orphan_runs(_JOURNAL_RETENTION_DAYS)
        out["run_messages"] = run_thread.count_prunable_run_messages(
            _RUN_THREAD_RETENTION_DAYS)
        return out
    out["orphan_runs"] = usage.prune_orphan_runs(_JOURNAL_RETENTION_DAYS)
    out["run_messages"] = run_thread.prune_run_messages(_RUN_THREAD_RETENTION_DAYS)
    return out


def revisions(*, dry_run: bool = False) -> dict:
    """Purge le journal des révisions de ligne au-delà de sa rétention (oto#273).

    `OTO_JOURNAL_REVISIONS_RETENTION_DAYS` jours, 90 par défaut, lu à CHAQUE tir (le
    changer ne demande pas de redémarrer) ; illisible, le travail lève — journalisé en
    échec, les autres continuent. Les révisions `import` d'une ligne qui existe encore
    sont gardées : c'est l'origine de la donnée. Par lots bornés, chacun sa transaction
    (`db/retention_revisions.py`) : jamais un verrou long sur une table que chaque
    écriture de ligne alimente.

    Un travail à part de `retention`, et pas une ligne de plus dedans : chacun a son
    réglage, et un réglage illisible ici ne doit pas priver les runs de leur purge."""
    from .db import journal_revisions, retention_revisions
    jours = journal_revisions.retention_jours()
    if dry_run:
        return {"retention_days": jours,
                "purgeables": retention_revisions.compter_purgeables(jours)}
    return {"retention_days": jours, **retention_revisions.purger_revisions(jours)}


def blocks(*, dry_run: bool = False) -> dict:
    """Re-projette en blocs le corps des nœuds dont le marqueur ne correspond plus.

    Sorti du boot alors même que son régime stable y coûtait 130 ms : ce n'est pas le
    régime stable qui décide, c'est la ROTATION DE MARQUEUR. Le jour où le marqueur
    est passé de `blocks_md5` à `blocks_md5_v2`, les 1 526 nœuds ont été re-parsés au
    démarrage — 4 allers-retours chacun sur une base managée à 3,1 ms, soit ~19 s
    ajoutés à la fenêtre du healthcheck par un lot qui ne savait pas les ajouter.
    C'est exactement le déploiement sain que l'ADR 0065 veut cesser de rollbacker.

    Sortir est sûr parce que les blocs sont une PROJECTION : leur seul lecteur est la
    vue d'un nœud (`db/node_view.py`), et un retard d'un tir de timer y est visible
    comme un corps affiché depuis sa source, pas comme une erreur.
    """
    from .db import blocks as db_blocks
    if dry_run:
        return {"stale": db_blocks.count_stale_nodes()}
    return {"parsed": db_blocks.backfill_node_blocks()}


def key_indexes(*, dry_run: bool = False) -> dict:
    """VÉRIFIE la clé métier matérialisée, en lecture seule (`db/cle_metier.py`).

    Ce travail posait l'index `ds_bkey_<ns>` des tableaux à clé qui en manquaient, et
    fusionnait leurs doublons au passage : du DDL et des suppressions, chaque jour, sous
    le compte du service. La clé vit désormais dans `datastore_rows.bkey`, sous UN index
    unique posé par révision : plus rien à poser. Il reste à VOIR, chaque jour :

    - l'index `uq_datastore_rows_bkey` posé et valide ;
    - aucun `ds_bkey_*` survivant (l'ancien code, servi pendant une bascule, en reposait
      un à chaque pose de clé ; il impose son unicité à une clé qui peut changer) — le
      retrait est `DROP INDEX CONCURRENTLY <nom>`, sous le propriétaire ;
    - aucune ligne dont la `bkey` n'est pas celle que la règle rend.

    Un écart se JOURNALISE en erreur, nommé ; rien n'est corrigé ici. `dry_run` ne change
    rien : ce travail n'écrit jamais."""
    from .db import cle_metier
    from .db._conn import _connect
    with _connect() as conn:
        out = cle_metier.verifier(conn)
    if not out["ok"]:
        logger.error("clé métier : écart — index %s, anciens index %s, lignes fausses %s",
                     out["index"], out["anciens_index"], out["ecarts"])
    return out


def cles_en_doublon(*, dry_run: bool = True) -> dict:
    """Fusionne les lignes d'un même tableau qui portent la même clé métier DÉCLARÉE.

    Le remède que nomme la révision de `bkey` quand elle refuse (`DoublonsDeCle`) : un
    tableau dont la clé n'avait pas son `ds_bkey_<ns>` a pu recevoir des doublons, et
    l'index unique ne se construit pas par-dessus. La fusion est celle que faisait la
    maintenance quotidienne avant elle (`datastore_merge_key_duplicates`) : les données
    se fusionnent dans la ligne la plus ancienne, les autres sont SUPPRIMÉES. C'est un
    acte : à blanc par défaut (la liste des tableaux et des clés en doublon), `--apply`
    pour écrire. Une fois l'index posé, aucun doublon ne naît plus."""
    from . import geste
    from .db import datastore as ds
    tableaux = []
    for ns in ds.datastores_with_key():
        groupes = ds.datastore_key_dup_groups(ns["id"], ns["key"])
        if groupes:
            tableaux.append({"ns_id": int(ns["id"]), "cle": ns["key"], "groupes": groupes})
    if dry_run:
        return {"tableaux": tableaux}
    fusionnees = 0
    for t in tableaux:
        # Travail de fond : `system` / `service:maintenance` au journal (oto#273).
        with geste.interne("maintenance"):
            n = ds.datastore_merge_key_duplicates(t["ns_id"], t["cle"])
        logger.info("cles-en-doublon ns=%s key=%s : %d ligne(s) fusionnée(s)",
                    t["ns_id"], t["cle"], n)
        fusionnees += n
    return {"tableaux": tableaux, "lignes_supprimees": fusionnees}


def journal_tokens(*, dry_run: bool = True) -> dict:
    """Purge RÉTROACTIVE des jetons écrits en clair dans le journal (#558).

    Le masquage à l'écriture ne vaut que pour les lignes à venir : celles déjà
    posées portent, sur toute la fenêtre de rétention, des jetons d'upload, de
    partage et d'invitation en clair. Cette commande les ramène à la route réduite
    — une RÉPARATION, pas une suppression : la télémétrie de surface (qui, quand,
    quel code, quelle durée) reste, elle cesse seulement de nommer le secret.

    ⚠️ **À BLANC PAR DÉFAUT, et hors de `all`.** Elle réécrit des lignes servies
    aux lentilles de supervision de l'instance : la lancer est une décision, pas un
    effet de bord de sortie de maintenance. `--apply` pour
    écrire.

    Ce qu'elle purge est DÉRIVÉ de la table de routes servie et du registre de
    capacités, jamais d'une liste tenue à la main — c'est la même déclaration que
    le masquage à l'écriture, et deux listes divergeraient.
    """
    from . import journal_secrets
    from .api import routes as api_routes
    from .db import journal_purge
    from .journal_verrou import ArchivageEnCours
    # `make_routes` ne fait que capturer le verifier au montage (cf.
    # `tests/api/test_api_routes_table_frozen.py`) : un objet nu suffit à obtenir
    # la table, et c'est elle qui déclare `{token}` / `{code}`.
    api_routes.make_routes(object(), mcp_instance=None)
    plans = journal_secrets.journal_purge_plans()
    if not plans:
        raise RuntimeError(
            "aucune route à paramètre secret déclarée — la table de routes n'a pas "
            "été montée, la purge ne saurait pas quoi chercher")
    out: dict = {"applied": not dry_run}
    try:
        out["routes"] = journal_purge.purge_route_tokens(plans, dry_run=dry_run)
        out["args"] = journal_purge.purge_arg_tokens(
            journal_secrets.secret_arg_names_by_tool(), journal_secrets.mask,
            dry_run=dry_run)
    except ArchivageEnCours as e:
        raise ActeInacheve(f"journal-tokens : {e}") from e
    return out


class ActeInacheve(RuntimeError):
    """Un acte appliqué n'est pas allé au bout : `run` sort en erreur même sans
    `--strict` (le fail-open vaut pour les routines du timer, pas pour un acte lancé à
    la main, dont l'opérateur doit savoir qu'il faut le relancer)."""


def cles_transcription_finies(*, dry_run: bool = True) -> dict:
    """Vide la clé d'API chiffrée des travaux de transcription FINIS (`done`, `failed`)
    qui la portent encore : ceux finis avant que la fin ne la vide d'elle-même
    (`db/transcription.py`). Une clé de client dont on n'a plus l'usage ne se garde pas.

    ⚠️ **C'est une SUPPRESSION, et un acte** : à blanc par défaut et hors de `all`. Sur
    une base servie, elle se lance à part, sur accord, `--apply` pour écrire. À blanc,
    elle compte par statut ; appliquée, elle vide par lots courts
    (`LOT_PURGE_CLES`) jusqu'à ce qu'il n'y ait plus rien. Un travail `pending` ou
    `running` n'est jamais touché : le worker en a besoin. Le rapport ne porte que des
    comptes, jamais une valeur. Rejouée, elle ne trouve plus rien.

    Usage : `oto-mcp maintenance cles-transcription-finies` (à blanc), puis
    `oto-mcp maintenance cles-transcription-finies --apply`. Si des clés restent après
    `--apply` (lignes tenues par une autre écriture, sautées), elle lève `ActeInacheve`
    et la commande sort en code 1, même sans `--strict` : la relancer."""
    from .db import transcription as tr
    out: dict = {"applied": not dry_run, "a_vider": tr.compter_cles_des_travaux_finis()}
    if dry_run:
        return out
    videes = {s: 0 for s in tr.STATUTS_FINIS}
    lots = 0
    while True:
        lot = tr.vider_cles_des_travaux_finis()
        if not any(lot.values()):
            break
        lots += 1
        for s, n in lot.items():
            videes[s] += n
    out.update(videes=videes, lots=lots, reste=tr.compter_cles_des_travaux_finis())
    if any(out["reste"].values()):
        # Des lignes sautées (`SKIP LOCKED` : une autre écriture les tenait) : l'acte n'est
        # pas allé au bout, la sortie le dit, `--strict` ou non.
        raise ActeInacheve(f"cles-transcription-finies : il reste des clés à vider {out}")
    return out


def check_boot(*, dry_run: bool = True) -> dict:
    """Rejoue l'ORDRE DU BOOT (DDL assemblé PUIS les ALTER) en transaction ANNULÉE.

    Le garde-fou qui manquait le 2026-08-27 (#450) : un index posé dans le DDL de base
    sur une colonne qui naît d'un ALTER. Le DDL seul passait, la migration seule
    passait — **c'est leur ordre qui échouait**, et rien ne jouait cet ordre ailleurs
    qu'au démarrage d'un vrai serveur. Ici, il se joue contre n'importe quelle base,
    y compris une base SERVIE, sans y laisser de trace : la transaction est annulée.

    `dry_run` n'est pas optionnel dans les faits — cette commande n'écrit jamais.
    """
    from .db._conn import _connect
    from .db._init import replay_boot_schema_dry
    with _connect() as conn:
        replay_boot_schema_dry(conn)
    return {"replayed": True, "committed": False}


# Ce que `all` enchaîne — l'ordre compte : les purges d'abord (elles réduisent ce que les
# deux suivants ont à regarder), la re-projection ensuite, les index en dernier
# Aucun ne pose de DDL. `check-boot` n'y est PAS : c'est un diagnostic.
def residu_projete(*, dry_run: bool = True) -> dict:
    """Retire de `nodes` l'image que la recopie y déposait à chaque boot.

    Cinq conversions ont tourné au démarrage jusqu'au 2026-09-01 : elles copiaient
    projets, pages, procédures, tableaux et lignes dans `nodes`, chaque copie marquée
    `props.legacy`. Elles préparaient une bascule de lecture qui n'aura pas lieu — les
    deux univers vivent désormais côte à côte, chacun avec ses verbes. La copie n'a
    donc plus ni écrivain (l'arrêt est dans `db/_init.py`) ni lecteur, et ce travail
    la retirait : 75 668 nœuds sur 75 721 et 34 314 blocs à son plus haut, le
    2026-09-01. ⚠️ **Le stock n'est plus là** — relevé en lecture seule sur la base
    servie le 2026-09-01 à 21:27 UTC : 0 nœud recopié, 0 bloc orphelin. Le geste
    reste, son stock est fait. C'est le mode à blanc qui dit l'état du jour, et
    **jamais** un chiffre recopié d'ici.

    ⚠️ **Ce chiffre se DATE et se REFAIT avant de jouer.** Il valait 70 876 quatre
    heures plus tôt : la recopie a tourné jusqu'au déploiement de son arrêt. Et
    depuis cet arrêt, la PURGE ne tourne plus non plus (elle vivait dans la même
    fonction) — donc une page supprimée laisse désormais une copie entière que
    rien ne retire. Le décompte à blanc est là pour ça : on le relit, on ne le
    récite pas.

    **Ici et pas au boot** : le coût suit la taille de la base, la fenêtre du
    healthcheck est finie (ADR 0065). Et **à blanc par défaut** : c'est un ACTE, pas
    une routine — il n'est dans aucun timer, `--apply` l'exécute.

    ⚠️ **Le compte est un DIFFÉRENTIEL d'inventaire, jamais la réponse du geste.** Un
    `DELETE` qui ne trouve rien annonce « zéro ligne » exactement comme un `DELETE`
    qui vient de finir son travail : lire son retour, c'est confondre « fait » et
    « rien à faire ». On compte donc avant, on retire, on recompte — et `retires` est
    la soustraction.

    ⚠️ **Une passe peut ne pas tout prendre** et c'est voulu : `delete_projected_nodes`
    a un plafond de lots. Le retour porte `restants` — non nul, il dit de rappeler,
    pas que quelque chose a échoué.

    ⚠️ **Le mode à blanc annonce TOUTE la surface qu'`--apply` emporterait**, blocs
    attachés compris (#800). Il n'annonçait que les nœuds et les orphelins et taisait
    les blocs qui pendent aux nœuds recopiés — 34 314 au 2026-09-01, la plus grosse
    part de ce qui partait. Un inventaire incomplet est pire qu'aucun inventaire : il
    donne confiance à tort.

    ⚠️ **Ce travail ne touche plus RIEN qui ne soit marqué `props.legacy`** (#800,
    point ③). Il balayait aussi les blocs orphelins, sans prédicat de provenance —
    donc du contenu NATIF dont le nœud avait pu être supprimé par erreur, sous un nom
    qui promettait le contraire. `blocs_orphelins` reste dans l'inventaire, mais comme
    TÉMOIN : la contrainte `blocks_node_fk` rend l'orphelin impossible, ce compte doit
    valoir 0, et un non-zéro dit que la contrainte manque sur cette base — pas qu'il
    reste du ménage.
    """
    from .db import nodes as db_nodes
    avant = db_nodes.count_projected_nodes()
    blocs_avant = db_nodes.count_projected_blocks()
    orphelins = db_nodes.count_orphan_blocks()
    if dry_run:
        return {"projetes": avant, "blocs_attaches": blocs_avant,
                "blocs_orphelins": orphelins}
    db_nodes.delete_projected_nodes()
    apres = db_nodes.count_projected_nodes()
    return {
        "retires": avant - apres,
        "restants": apres,
        "blocs_attaches_retires": blocs_avant - db_nodes.count_projected_blocks(),
        "blocs_orphelins": db_nodes.count_orphan_blocks(),
    }


def portee_observation(*, dry_run: bool = True) -> dict:
    """Rend le volume d'alertes que l'ADR 0068 §4 aurait envoyées — sans rien envoyer.

    Période d'OBSERVATION (décision d'Alexis, 04/09/2026) : `portee_elargissements`
    enregistre chaque fois qu'un AGENT fait sortir un contenu du périmètre de son
    propriétaire, avec les destinataires qu'on aurait prévenus. Aucun message ne part
    tant que ce comptage n'a pas dit ce que le canal coûterait.

    ⚠️ **Ce travail ne fait que LIRE, et n'a pas de mode `--apply`.** Il n'écrit rien,
    ne notifie rien, n'efface rien — le mettre dans `_ACTES` suffirait à laisser croire
    qu'il existe une version qui agit.

    Ce qu'il faut regarder, et dans cet ordre : `sans_login` (ces alertes-là partiraient
    IMMÉDIATEMENT, et une seule de trop est un incident) puis `personnes` — trente
    élargissements vers une seule personne ne font pas le même produit que trente
    élargissements vers trente personnes. Le volume brut, lui, ne décide de rien."""
    from .db import portee as db_portee

    lignes = db_portee.compter_par_vers()
    total = sum(int(l["n"]) for l in lignes)
    sans_login = sum(int(l["n"]) for l in lignes if l["immediat"])
    personnes = max((int(l["proprietaires"]) for l in lignes), default=0)
    return {"observation": "aucun message envoyé (ADR 0068 §4)",
            "elargissements": total, "sans_login": sans_login,
            "personnes_concernees_max": personnes,
            "detail": [dict(l) for l in lignes]}


#: L'interrupteur de l'alerte. **OFF par défaut, et c'est le cœur du dispositif** : le
#: mécanisme part au tag, l'effet attend une décision (oto#59). Un canal qu'on ouvre en
#: devinant son volume est un canal qu'on referme au bout d'une semaine, après avoir
#: appris à ses destinataires à l'ignorer.
#:
#: ⚠️ Lu à CHAQUE tir, jamais mis en cache au boot : ouvrir le canal ne doit pas
#: demander de redémarrer le service.
_ENV_ALERTE = "OTO_ALERTE_CREDENTIAL"


def _alerte_activee() -> bool:
    return os.environ.get(_ENV_ALERTE, "").strip().lower() in ("1", "true", "yes", "on")


def _cles_ko_par_org() -> dict[int, list[dict]]:
    """Les clés rouges à annoncer, par org, **gardées seulement si un agent programmé
    actif en dépend** : une clé morte que rien ne fait tourner n'a pas d'urgence hors
    bande, sa carte rouge suffit. Chaque ligne porte les libellés de ces agents.

    Clôt d'abord les épisodes des clés redevenues vertes : leur prochaine chute sera
    annoncée de nouveau."""
    from .db import alertes_credential as db_alertes
    from .db import runner_triggers

    db_alertes.clore_episodes_gueris()
    par_org: dict[int, list[dict]] = {}
    for l in db_alertes.cles_ko_a_annoncer():
        if l.get("org_id") is None:
            continue
        agents = runner_triggers.triggers_actifs_utilisant(int(l["org_id"]), l["connector"])
        if not agents:
            continue
        par_org.setdefault(int(l["org_id"]), []).append(
            {**dict(l), "agents": _agents_nommes(agents)})
    return par_org


def _agents_nommes(triggers: list[dict]) -> list[dict]:
    """`[{id, label}]` des déclencheurs : l'alerte NOMME chaque agent et le relie à sa
    page — un nombre seul laisse le destinataire chercher lesquels."""
    return [{"id": t.get("id"), "label": t.get("label") or t.get("procedure"),
             "proprietaire": t.get("sub")}
            for t in triggers]


def _agents_du_retrait(org_id: int, connecteurs: list) -> dict[str, list[dict]]:
    """Par connecteur retiré, les agents programmés actifs qui en dépendent encore."""
    from .db import runner_triggers
    return {c: _agents_nommes(runner_triggers.triggers_actifs_utilisant(org_id, c))
            for c in connecteurs or []}


def _cles_du_membre(org_id: int, sub: str, cles_ko: list[dict]) -> list[dict]:
    """Ce que l'alerte de clé montre à un MEMBRE non admin : ses clés personnelles dans
    l'org (palier `member`, `<org>:<sub>`) en panne, avec ses seuls agents. Plus
    étroit que ce qu'il a le droit de voir (`_acces_agent.niveaux`) : un agent qu'on lui
    partage tourne sous son propriétaire, donc sur la clé de ce dernier, pas sur la
    sienne. Une clé d'org ou d'équipe relève des admins."""
    a_lui = f"{int(org_id)}:{sub}"
    out = []
    for l in cles_ko:
        if l.get("entity_type") != "member" or str(l.get("entity_id")) != a_lui:
            continue
        siens = [a for a in l.get("agents") or [] if a.get("proprietaire") == sub]
        if siens:
            out.append({**l, "agents": siens})
    return out


def alertes_credential(*, dry_run: bool = False) -> dict:
    """Prévient le titulaire d'une org qu'une clé est partie, refusée ou à sec sous ses
    agents programmés.

    Le 03/09/2026, une clé a disparu et **une douzaine de passages programmés ont tourné
    à l'aveugle pendant 36 heures**. Le canal qui aurait annoncé la panne tournait sur le
    credential tombé : six fois par jour, un run découvrait qu'il était cassé, l'inscrivait
    sur une ligne que personne ne regardait, et se taisait — correctement, selon ses
    propres règles. La panne était silencieuse **par construction** (oto#59). Une clé
    REFUSÉE par le fournisseur ou un compte À SEC font la même panne, plus souvent :
    33 passages d'une même org sur une clé morte, sans personne de prévenu (signaux oto
    #1168, #1189). Ils passent par ce même travail.

    **Une alerte par clé et par épisode** : une clé rouge est annoncée au premier passage
    qui la voit rouge alors qu'un agent programmé actif en dépend, puis plus jamais tant
    qu'elle reste rouge. Redevenue verte, sa prochaine chute est un épisode neuf
    (`db.alertes_credential.clore_episodes_gueris`).

    ⚠️ **Le courriel part par le courrier de PLATEFORME** (le relais, sous l'expéditeur
    de la marque de l'org), jamais par un connecteur de l'org. C'est la seule propriété qui distingue cette alerte du registre qu'elle
    remplace : le canal qui prévient ne doit pas pouvoir mourir avec ce dont il annonce
    la mort.

    ⚠️ **UN courriel par org**, pas un par ligne : trois clés retirées ou refusées le
    même jour font un message. Un destinataire qui en reçoit trois pour un incident
    apprend à les ignorer.

    ⚠️ **Rien ne part tant que `OTO_ALERTE_CREDENTIAL` n'est pas posé**, et le travail
    le DIT dans son retour plutôt que de rendre un zéro qui se lirait « rien à
    signaler ». `dry_run` fait la même chose en le disant autrement — les deux comptent
    ce qui partirait.

    ⚠️ Le marquage vient APRÈS l'envoi. Marquer d'abord transformerait un envoi raté en
    silence définitif, c'est-à-dire en la panne même que ce travail supprime.

    **Qui** (`alerte_agents_bloques.destinataires`) : les titulaires des agents touchés
    encore membres, puis les admins clients. Un admin reçoit tout ; un membre, sa seule
    clé personnelle en panne sous ses agents (`_cles_du_membre`), ou rien. L'équipe de la
    plateforme — ses admins de plateforme (`alertes_equipe.destinataires`) — reçoit un
    courriel SÉPARÉ par org, envoi ouvert et hors `dry_run` ; sans aucun admin de
    plateforme, une ligne ERROR par org, et les clients reçoivent le leur.
    """
    # Le gabarit vit dans `email_templates` et part par son `_envoyer`, le seul point
    # d'envoi d'un gabarit : cette alerte partait de ce module par `_email._send`, sous
    # le nom et la langue de l'INSTANCE, et oubliait l'expéditeur du tenant de l'org.
    from . import email_templates as _gabarits
    from .db import alertes_credential as db_alertes
    from .alerte_agents_bloques import destinataires, sans_refus
    from .db import users as db_users
    from . import alertes_equipe, org_store

    actif = _alerte_activee()
    # Le courriel d'équipe (les admins de plateforme), lu au premier courriel d'équipe
    # à envoyer : jamais à blanc ni envoi fermé.
    equipe: Optional[list] = None
    retraits = {int(g["org_id"]): g for g in db_alertes.a_notifier()}
    cles_ko = _cles_ko_par_org()
    envoyes, marques, sans_destinataire, refuses = 0, 0, 0, 0
    equipe_partis, equipe_rates = 0, 0
    for org_id in sorted(set(retraits) | set(cles_ko)):
        g, ko = retraits.get(org_id), cles_ko.get(org_id, [])
        if g:
            g = {**dict(g), "agents": _agents_du_retrait(org_id, list(g.get("connectors") or []))}
        # Les titulaires des agents touchés, puis tous les admins CLIENTS de l'org
        # (`alerte_agents_bloques.destinataires`) — plus le seul premier admin, qui était
        # souvent un opérateur de la plateforme.
        touches = [a for l in ko for a in l.get("agents") or []]
        for agents in ((g or {}).get("agents") or {}).values():
            touches += agents
        dest = destinataires(org_id, proprietaires=[a.get("proprietaire") for a in touches])
        if not dest:
            # On ne marque PAS : sans destinataire, la ligne reste à notifier. Le jour
            # où l'org gagne un admin, elle partira — la perdre ici serait la perdre
            # exactement quand elle devient délivrable.
            sans_destinataire += 1
            continue
        if not actif or dry_run:
            continue
        # La marque sous laquelle CETTE org nous connaît (`orgs.front_brand`, NULL ⟹
        # l'instance) — son nom, son expéditeur, sa langue ; la préférence de l'admin
        # (`users.locale`) prime sur la langue de la marque. Le gabarit vit dans
        # `email_templates` et part par `_envoyer`, comme tous les autres.
        # Les personnes qui ont coupé ces courriels ne reçoivent rien
        # (`alerte_agents_bloques.sans_refus`). Si TOUS les ont coupés, l'alerte est
        # marquée quand même (sinon elle partirait, périmée, au jour où l'un d'eux les
        # réactive) et l'équipe reçoit la sienne.
        gardes, ecartes = sans_refus(
            [{"sub": d.sub, "d": d} for d in dest])
        refuses += ecartes
        dest = [g["d"] for g in gardes]
        _base, marque = org_store.org_front(org_id)
        partis = concernes = 0
        for d in dest:
            # Un admin reçoit tout. Ce qui relève de l'org (retraits, clés d'org ou
            # d'équipe, gestes d'admin) ne part qu'aux admins : un membre ne reçoit que
            # SA clé en panne sous SES agents (`_cles_du_membre`), ou rien.
            retrait, siennes = (g, ko) if d.admin else (None, _cles_du_membre(org_id, d.sub, ko))
            if not retrait and not siennes:
                continue
            concernes += 1
            fiche = db_users.get_user(d.sub) or {}
            partis += bool(_gabarits.send_credential_alert_email(
                d.adresse, retrait=retrait, cles_ko=siennes, brand=marque,
                locale=fiche.get("locale"), org_id=org_id, sub=d.sub))
        # Marqué dès qu'UN destinataire l'a reçu : rejouer pour celui qu'un envoi a raté
        # renverrait le même message à tous les autres. Marqué aussi quand PERSONNE
        # n'avait rien à recevoir — ceux qui l'auraient reçue ont coupé ces courriels, et
        # ceux qui restent ne sont pas concernés (un membre sans clé à lui en panne) :
        # sinon l'épisode resterait en suspens, recalculé à chaque passage sans que
        # personne, pas même l'équipe, en soit prévenu.
        if not concernes:
            logger.info("alertes-credential : org %s, personne n'a rien à recevoir "
                        "(%d refus) — épisode marqué, copie d'équipe seule", org_id, ecartes)
        if partis or not concernes:
            envoyes += 1
            if g:
                marques += db_alertes.marquer_notifie(list(g["ids"] or []))
            if ko:
                marques += db_alertes.marquer_cles_annoncees(ko)
            # L'équipe : un courriel SÉPARÉ, le contenu de l'org, sous la marque de
            # l'instance et sans lien (aucun compte de l'org derrière). Raté : dit,
            # compté, jamais rejoué (l'épisode est marqué pour le client).
            if equipe is None:
                equipe = alertes_equipe.destinataires()
            if not equipe:
                alertes_equipe.signaler_sans_equipe("alertes-credential", org_id)
                continue
            entete = alertes_equipe.entete(org_id, partis, ecartes)
            for adresse in equipe:
                if _gabarits.send_credential_alert_email(
                        adresse, retrait=g, cles_ko=ko, brand=None, locale="fr",
                        entete=entete):
                    equipe_partis += 1
                else:
                    equipe_rates += 1
                    logger.warning("alertes-credential : courriel d'équipe refusé pour "
                                   "l'org %s (non rejoué)", org_id)
    return {"orgs_a_prevenir": len(set(retraits) | set(cles_ko)),
            "cles_en_panne": sum(len(v) for v in cles_ko.values()),
            "envoyes": envoyes, "marques": marques,
            "equipe": equipe_partis, "equipe_rates": equipe_rates,
            "sans_destinataire": sans_destinataire,
            "refus": refuses,
            "actif": actif,
            "note": (None if actif else
                     f"aucun envoi : {_ENV_ALERTE} n'est pas posé — le mécanisme "
                     "tourne, l'effet attend une décision")}


def instagram_tokens(*, dry_run: bool = False) -> dict:
    """Renouvelle les autorisations Instagram qui approchent du terme.

    **Le seul travail de cette liste qu'on ne peut pas se contenter de rattraper
    plus tard.** Une purge sautée se rejoue ; celui-ci, non : un jeton Instagram
    ne se renouvelle que TANT QU'IL VIT — Meta n'émet pas de `refresh_token` sur
    ce produit. Un renouvellement seulement paresseux (à l'usage) meurt donc de
    non-usage : une personne qui ne consulte pas ses statistiques pendant soixante
    jours perd sa connexion sans avoir rien fait, et doit refaire un consentement
    que personne ne peut faire à sa place.

    C'est pour ça qu'il est ici et pas ailleurs : il fallait un déclencheur qui ne
    dépende pas de l'utilisatrice, et ce timer en est un — il existe, il est
    quotidien, et il tourne côté PROD seulement (la base est partagée : deux
    exécutants se disputeraient les mêmes lignes).

    Idempotent : une autorisation déjà renouvelée ce jour-là n'a plus besoin de
    l'être, la passe suivante ne la touchera pas.
    """
    # Le balayage vit avec le reste du renouvellement (`tools/…_session.py`),
    # pas ici : il partage son écriture de coffre avec le chemin d'appel, et
    # les séparer aurait fait deux façons de réécrire une échéance.
    from .tools import instagram_meta_session as ig
    return ig.renouveler_les_jetons(dry_run=dry_run)


def unipile_fin_de_droit(*, dry_run: bool = False) -> dict:
    """Préavis puis suppression chez unipile des comptes d'une org sans droit `unipile`.

    Dans `_ALL` ET fermé par `OTO_UNIPILE_FIN_DE_DROIT` : même dispositif que
    `alertes-credential` — le passage quotidien dit ce qu'il ferait dès le tag, l'effet
    attend une décision. Le détail, et pourquoi le drapeau plutôt qu'une garde sur la
    table des droits, sont dans `unipile_fin_de_droit.py`."""
    from . import unipile_fin_de_droit as fdd
    return fdd.balayer(dry_run=dry_run)


#: Interrupteur de `unipile-orphelins`. Lu à CHAQUE passage : l'ouvrir ne demande pas
#: de redémarrer.
_ENV_UNIPILE_ORPHELINS = "OTO_UNIPILE_ORPHELINS"
#: Borne de mise en service : un compte créé chez unipile AVANT elle n'est jamais touché.
_ENV_UNIPILE_ORPHELINS_DEPUIS = "OTO_UNIPILE_ORPHELINS_DEPUIS"
#: Déclare que la clé plateforme ne sert QUE cette instance. Une clé partagée avec un
#: autre produit liste aussi SES comptes, sans ligne chez nous : « aucune ligne » n'y
#: prouve pas « à personne ». Absente, le travail reste à blanc.
_ENV_UNIPILE_CLE_EXCLUSIVE = "OTO_UNIPILE_CLE_EXCLUSIVE"
#: Vie d'une demande de liaison : `db/unipile.create_unipile_pending` purge à 1 h, et
#: `resolve_unipile_pending` ne rend plus une demande plus vieille.
_VIE_DEMANDE_UNIPILE = timedelta(hours=1)


def _unipile_orphelins_actif() -> bool:
    return os.environ.get(_ENV_UNIPILE_ORPHELINS, "").strip().lower() in (
        "1", "true", "yes", "on")


def _unipile_cle_exclusive() -> bool:
    return os.environ.get(_ENV_UNIPILE_CLE_EXCLUSIVE, "").strip().lower() in (
        "1", "true", "yes", "on")


def unipile_orphelins_depuis() -> datetime:
    """La borne de mise en service, en UTC. Absente ou illisible, elle LÈVE : sans elle,
    tous les sièges anciens deviendraient candidats, y compris ceux qu'on ne sait plus
    attribuer — un défaut ne la remplace pas en silence."""
    brut = os.environ.get(_ENV_UNIPILE_ORPHELINS_DEPUIS, "").strip()
    if not brut:
        raise ValueError(f"{_ENV_UNIPILE_ORPHELINS_DEPUIS} n'est pas posée : la borne de "
                         "mise en service est un réglage explicite, sans défaut "
                         "(AAAA-MM-JJ ou ISO 8601, UTC si sans fuseau)")
    try:
        borne = datetime.fromisoformat(brut)
    except ValueError:
        raise ValueError(f"{_ENV_UNIPILE_ORPHELINS_DEPUIS}={brut!r} : une date ISO 8601 "
                         "est attendue (AAAA-MM-JJ ou AAAA-MM-JJThh:mm:ss)")
    return borne if borne.tzinfo else borne.replace(tzinfo=timezone.utc)


def unipile_orphelins(*, dry_run: bool = False) -> dict:
    """Supprime chez unipile les comptes ORPHELINS de la clé plateforme (#2211).

    Un compte créé sur la clé plateforme et que la réconciliation n'a pas rattaché
    (refus d'ambiguïté, preuve manquante, parcours abandonné) n'a aucune ligne
    `unipile_accounts` : `unipile-fin-de-droit` ne le voit pas, et il se paie tant
    qu'un super-admin ne le libère pas à la main. Passé la vie d'une demande de liaison
    (`_VIE_DEMANDE_UNIPILE`) plus la marge d'horloge de la garde
    (`unipile_binding.MARGE_HORLOGE`), plus personne ne peut le rattacher : la garde
    exige une ligne du réclamant (un orphelin n'en a pas) ou une création postérieure à
    une demande encore vivante.

    Candidat = listé par l'instance de la clé plateforme, dans l'état `orphan` de
    `capabilities/unipile_seats._seat_state` (aucune ligne, morte comprise), créé chez
    unipile après la borne `OTO_UNIPILE_ORPHELINS_DEPUIS` et depuis plus longtemps que
    ce délai. Une date de création absente ou illisible ne prouve rien : le compte est
    épargné et compté. La suppression passe par `unipile_seats.liberer`, le geste de
    `oto_admin_unipile_seat release`, sans binding à délier.

    Dans `_ALL` ET fermé par `OTO_UNIPILE_ORPHELINS` : même dispositif que
    `unipile-fin-de-droit` — le passage quotidien journalise ce qu'il supprimerait,
    l'effet attend une décision prise après lecture du mode à blanc.

    ⚠️ Il ne supprime rien non plus sans `OTO_UNIPILE_CLE_EXCLUSIVE` : si un autre
    produit branche des comptes sur la même clé, l'instance les liste et aucune ligne ne
    les nomme ici. Ils sont en service ailleurs, et la suppression est irréversible."""
    from . import db
    from .capabilities import unipile_seats
    from .unipile_binding import MARGE_HORLOGE
    from .unipile_connect import _parse_dt

    client = unipile_seats._platform_client()
    if client is None:
        return {"configured": False,
                "note": "aucune clé plateforme unipile : aucun siège à payer"}
    ouvert = _unipile_orphelins_actif()
    exclusive = _unipile_cle_exclusive()
    ecrit = ouvert and exclusive and not dry_run
    manquants = [nom for nom, pose in ((_ENV_UNIPILE_ORPHELINS, ouvert),
                                       (_ENV_UNIPILE_CLE_EXCLUSIVE, exclusive)) if not pose]
    borne = unipile_orphelins_depuis()
    age_minimal = _VIE_DEMANDE_UNIPILE + MARGE_HORLOGE
    maintenant = datetime.now(timezone.utc)

    lignes: dict[str, list[dict]] = {}
    for r in db.unipile_account_owners(include_disconnected=True):
        lignes.setdefault(r["account_id"], []).append(r)

    orphelins = recents = anterieurs = sans_date = 0
    candidats: list[tuple] = []
    for a in client.list_accounts():
        aid = a.get("id")
        if not aid or unipile_seats._seat_state(lignes.get(aid, [])) != "orphan":
            continue
        orphelins += 1
        cree_le = _parse_dt(a.get("created_at"))
        if cree_le is None:
            sans_date += 1
        elif cree_le < borne:
            anterieurs += 1
        elif maintenant - cree_le <= age_minimal:
            recents += 1
        else:
            candidats.append((aid, a.get("provider") or a.get("type"), cree_le))

    supprimes: list[str] = []
    echecs = 0
    for aid, canal, cree_le in candidats:
        if not ecrit:
            logger.info("unipile orphelins (à blanc) : supprimerait %s (%s, créé le %s)",
                        aid, canal, cree_le.isoformat())
            supprimes.append(aid)
            continue
        try:
            unipile_seats.liberer(client, aid, [])
        except Exception:  # noqa: BLE001 — un compte récalcitrant n'arrête pas les autres
            echecs += 1
            logger.error("unipile orphelins : suppression de %s ÉCHOUÉE — reprise au "
                         "passage suivant", aid, exc_info=True)
            continue
        supprimes.append(aid)
        logger.info("unipile orphelins : compte %s SUPPRIMÉ chez unipile (%s, créé le %s, "
                    "aucune ligne unipile_accounts)", aid, canal, cree_le.isoformat())

    return {
        "configured": True,
        "actif": ouvert,
        "cle_exclusive": exclusive,
        "a_blanc": not ecrit,
        "borne": borne.isoformat(),
        "orphelins": orphelins,
        "recents": recents,
        "anterieurs_a_la_borne": anterieurs,
        "date_illisible": sans_date,
        "supprimes": supprimes,
        "echecs": echecs,
        "note": (None if ecrit else
                 "à blanc : rien n'a été supprimé — `supprimes` dit ce qu'un passage "
                 "ouvert supprimerait"
                 + (f" (non posé : {', '.join(manquants)})" if manquants else "")),
    }


def activation(*, dry_run: bool = False) -> dict:
    """Les emails d'activation des tenants qui les ont déclarés (`OTO_ACTIVATION`) :
    brancher le connecteur, lancer un premier processus, le programmer — chacun une
    fois, à l'étape que le journal lit pour la personne.

    Dans `_ALL` ET fermé par `OTO_ACTIVATION_ENVOI` : même dispositif que
    `alertes-credential` — le passage quotidien dit qui le recevrait, l'envoi attend la
    décision ET un essai reçu pour le contenu servi (`activation.py`)."""
    from . import activation
    return activation.balayer(dry_run=dry_run)


def cles_plateforme_au_format(*, dry_run: bool = True) -> dict:
    """Réécrit au format du coffre les clés plateforme posées BRUTES avant que leur pose
    passe par `preparer_pose` (`cles_plateforme_format`). Le rapport ne porte que
    connecteur, libellé, compte et verdict — jamais une valeur.

    ⚠️ **À BLANC PAR DÉFAUT, et hors de `all`** : elle réécrit le coffre de l'instance,
    une fois. Une clé illisible lève AVANT toute écriture : rien
    n'est réécrit, et `--strict` en fait un code de sortie 1."""
    from . import cles_plateforme_format
    return cles_plateforme_format.remettre_au_format(dry_run=dry_run)


def apollo_phones(*, dry_run: bool = False) -> dict:
    """Facture les reveals de téléphone commandés sur la clé plateforme que personne n'a
    relus (`apollo_releve.py`), puis retire ceux reçus au-delà de trente jours.

    La rétention d'Apollo lui-même : passé ce délai, son sondage ne rend plus rien, et
    une commande gardée ici ne servirait qu'à garder des numéros. La lecture filtre
    déjà l'échéance (`db/apollo_reveals.lire`) : ce travail retire ce qu'on ne sert
    plus, il ne décide pas de ce qu'on sert."""
    from . import apollo_releve
    from .db import apollo_reveals
    # Le relevé AVANT la purge : une commande de la clé plateforme que personne n'a
    # relue est facturée (`apollo_releve.py`) bien avant ses trente jours. Un relevé qui
    # lève (deux clés plateforme Apollo, `PlusieursClesPlateforme`) lève APRÈS la purge,
    # jamais à sa place : sinon les numéros reçus resteraient au-delà de trente jours.
    releve: dict = {}
    try:
        releve = apollo_releve.maintenance(dry_run=dry_run)
    finally:
        cle, n = (("purgeables", apollo_reveals.compter_purgeables()) if dry_run
                  else ("purged", apollo_reveals.purger()))
    return {**releve, cle: n}


def slack_agent_posts(*, dry_run: bool = False) -> dict:
    """Retire les messages Slack notés sous un agent au-delà de trente jours.

    La lecture filtre déjà l'âge (`db/slack_agent_posts.lire`) : une réponse plus
    tardive n'atteint plus l'agent. Ce travail retire ce qu'on ne sert plus — le texte
    d'un message gardé ne servirait qu'à le garder."""
    from .db import slack_agent_posts as db_posts
    if dry_run:
        return {"purgeables": db_posts.compter_purgeables()}
    return {"purged": db_posts.purger()}


def lectures_sensibles(*, dry_run: bool = False) -> dict:
    """Purge le journal des lectures sensibles (#2029, `docs/lectures-sensibles.md`) au-delà
    de la durée posée pour CHAQUE org, ou d'un an sans durée posée — la seule suppression
    de ce journal en ajout seul. Timer quotidien."""
    from .db import lectures_sensibles as journal
    if dry_run:
        return {"purgeables": journal.compter_purgeables()}
    return {"purged": journal.purger()}


def emails_planifies(*, dry_run: bool = False) -> dict:
    """La durée de conservation des emails planifiés (`db/conservation_emails.py`, qui porte
    les durées et la règle).

    Ceux finis AVANT cette règle sont comptés à chaque passage (`anciens`), et n'y entrent
    que si `OTO_EMAILS_PLANIFIES_ANCIENS` est posé. Sans `OTO_CONTENUS_REDUITS`, rien n'est
    réduit, ce second réglage posé ou non."""
    from . import contenus_reduits
    from .db import conservation_emails as c
    if not contenus_reduits.actif():
        return {"contenus_reduits": False, "anciens": c.compter_anciens()}
    ouvert = os.environ.get("OTO_EMAILS_PLANIFIES_ANCIENS", "").strip().lower() in (
        "1", "true", "yes", "on")
    out: dict = {"jours": dict(c.JOURS), "anciens_ouvert": ouvert, "anciens": c.compter_anciens()}
    if dry_run:
        return {**out, "a_terme": c.compter_a_terme()}
    if ouvert:
        out["anciens_repris"] = c.reprendre_anciens()
    return {**out, "reduits": c.reduire_a_terme()}


_ENV_TRANSCRIPTIONS_ANCIENNES = "OTO_TRANSCRIPTIONS_ANCIENNES"


def _transcriptions_anciennes() -> bool:
    return os.environ.get(_ENV_TRANSCRIPTIONS_ANCIENNES, "").strip().lower() in (
        "1", "true", "yes", "on")


def transcriptions(*, dry_run: bool = False) -> dict:
    """La durée de conservation des travaux de transcription
    (`db/conservation_transcriptions.py`, qui porte la durée et la règle).

    Les travaux finis AVANT cette règle n'en portent pas la marque : ils sont comptés à
    chaque passage (`anciens`), et n'y entrent que si `OTO_TRANSCRIPTIONS_ANCIENNES` est
    posé. `--dry-run` détaille ce que ce réglage ferait d'eux, réglage posé ou non. Sans
    `OTO_CONTENUS_REDUITS`, rien n'est vidé, l'un ou l'autre posé ou non."""
    from . import contenus_reduits
    from .db import conservation_transcriptions as c
    if not contenus_reduits.actif():
        return {"contenus_reduits": False, "anciens": c.compter_anciens()}
    ouvert = _transcriptions_anciennes()
    out: dict = {"retention_days": c.RETENTION_JOURS, "anciens_ouvert": ouvert}
    if dry_run:
        return {**out, "anciens": c.compter_anciens(), "detail_anciens": c.reprendre_anciens(
            dry_run=True), "a_terme": c.compter_a_terme(), "sans_page": c.compter_sans_page()}
    out["anciens"] = c.compter_anciens()
    if ouvert:
        out["anciens_repris"] = c.reprendre_anciens()
    out["sans_page"] = c.vider_sans_page()
    out["a_terme"] = c.vider_a_terme()
    return out


def transcriptions_audio(*, dry_run: bool = False) -> dict:
    """L'audio de travail qui a survécu à la fin de son travail (processus arrêté en plein
    appel, purge refusée par le stockage) : effacé. Ses anciennes versions ne partent aussitôt
    que si la fin réussie l'a demandé (`transcription_worker._conclure`), et sept jours après
    un échec (`echecs_a_terme`). Un travail en file ou en cours garde le sien. Celui d'un
    travail d'avant la règle attend `OTO_TRANSCRIPTIONS_ANCIENNES` ; un objet qu'aucun travail
    ne désigne est compté, jamais retiré : rien ne dit ici à qui il est. Un effacement refusé
    est compté, gardé dans la file des objets à retirer, et n'arrête pas les suivants."""
    from . import media_store, objets_a_retirer
    from .db import conservation_transcriptions as c, objets_a_retirer as file_de_retrait
    if not c.un_travail_existe():
        return {"objets": 0}
    a_terme = [] if dry_run else c.deposer_audios_echoues()
    cles = media_store.cles_sous("transcription-jobs")
    ouvert = _transcriptions_anciennes()
    sort = c.sort_des_audios(cles)
    a_retirer = sort["fini"] + (sort["ancien"] if ouvert else [])
    out = {"objets": len(cles), "anciens_ouvert": ouvert,
           "echecs_a_terme": c.compter_audios_echoues() if dry_run else len(a_terme),
           **{nom: len(v) for nom, v in sort.items()}}
    if dry_run:
        return {**out, "a_retirer": len(a_retirer)}
    file_de_retrait.noter(a_retirer)
    bilan = objets_a_retirer.reprendre(dict.fromkeys(a_retirer + a_terme))
    return {**out, "retires": bilan.retires, **bilan.comptes()}


#: Ce que l'agent intégré garde d'une conversation sans vie, et de sa dépense d'un jour.
COPILOT_RETENTION_JOURS = 30


def copilot(*, dry_run: bool = False) -> dict:
    """Purge l'état de l'agent intégré (`docs/copilot.md`) : les conversations sans vie
    depuis `COPILOT_RETENTION_JOURS` jours — leurs annulations partent avec elles — et
    les jours de dépense plus anciens (le plafond ne lit que le jour courant), et les
    fichiers joints du même âge — la ligne passe dans la file des objets à retirer, qui la
    garde tant que le stockage n'a pas effacé l'objet (`objets_a_retirer.py`). Rien du
    journal : chaque appel d'outil reste dans `tool_calls`. Ici et pas au boot : son
    coût suit la taille des tables."""
    from . import objets_a_retirer
    from .db import copilot as store, objets_a_retirer as file_de_retrait
    seuil = file_de_retrait.pas_avant(MARGE_DES_PURGES, a_blanc=dry_run)
    pieces = store.pieces_purgeables(COPILOT_RETENTION_JOURS, seuil)
    anciens = store.pieces_anciennes(COPILOT_RETENTION_JOURS, seuil)
    if dry_run:
        return {"retention_days": COPILOT_RETENTION_JOURS,
                **store.compter_purgeables(COPILOT_RETENTION_JOURS),
                "attachments": len(pieces), "attachments_anciens": anciens,
                "depuis": file_de_retrait.depuis()}
    out = {"retention_days": COPILOT_RETENTION_JOURS, **store.purger(COPILOT_RETENTION_JOURS)}
    cles = store.oublier_pieces([p["id"] for p in pieces])
    return {**out, "attachments": len(cles), "attachments_anciens": anciens,
            "depuis": file_de_retrait.depuis(), **objets_a_retirer.reprendre(cles).comptes()}


#: Le retard d'une purge jouée chaque nuit (`db/objets_a_retirer.pas_avant`).
MARGE_DES_PURGES = timedelta(hours=48)

#: Ce qu'une app garde d'un fichier déposé par un lecteur : comme les pièces jointes de
#: l'agent intégré (oto-backend#1420), décision du 28/10/2026.
APP_FILES_RETENTION_JOURS = 30
#: Au plus par passage : une purge en retard se rattrape sur plusieurs jours, sans
#: tenir le timer.
APP_FILES_PAR_PASSAGE = 5000


def app_files(*, dry_run: bool = False) -> dict:
    """Purge les fichiers déposés dans une app (`docs/apps.md`, « Des fichiers pour les
    agents ») depuis `APP_FILES_RETENTION_JOURS` jours, et SANS ATTENDRE ceux dont l'app
    a été supprimée (`app_files.app_id ON DELETE SET NULL` : la ligne reste pour que son
    objet soit retiré) : la ligne passe dans la file des objets à retirer, puis l'objet part.
    Un run déjà lancé a reçu leur texte ; un `read_file` après la purge rend `unknown_file`.

    Joue ensuite un passage sur toute la file, celle de toutes les suppressions
    (`objets_a_retirer.py`), et dit ce qui y reste (`file`). À blanc, compte aussi tout ce qui
    partira de soi-même d'ici un jour, quel que soit le travail qui l'efface (`dans_24_h`)."""
    from . import large_uploads, objets_a_retirer
    from .db import apps as store, images_connues, objets_a_retirer as file_de_retrait
    seuil = file_de_retrait.pas_avant(MARGE_DES_PURGES, a_blanc=dry_run)
    comptes = store.count_files_older_than(APP_FILES_RETENTION_JOURS, seuil)
    if dry_run:
        return {"retention_days": APP_FILES_RETENTION_JOURS, **comptes,
                "depuis": file_de_retrait.depuis(),
                "gros_fichiers_anciens": large_uploads.anciens(a_blanc=True),
                "copies_d_images": images_connues.sans_org(),
                "dans_24_h": large_uploads.dans_24_h(
                    purges=seuil, jours_apps=APP_FILES_RETENTION_JOURS,
                    jours_pieces=COPILOT_RETENTION_JOURS),
                "file": file_de_retrait.compter()}
    rows = store.files_older_than(APP_FILES_RETENTION_JOURS, APP_FILES_PAR_PASSAGE, seuil)
    cles = store.delete_files(r["id"] for r in rows)
    bilan = objets_a_retirer.reprendre(cles)
    reprise = objets_a_retirer.reprendre()
    return {"retention_days": APP_FILES_RETENTION_JOURS, "purged": len(cles),
            "anciens": comptes["anciens"], **bilan.comptes(),
            "depuis": file_de_retrait.depuis(),
            "gros_fichiers_anciens": large_uploads.anciens(),
            "copies_d_images": images_connues.sans_org(),
            "repris": {"retires": reprise.retires, **reprise.comptes()},
            "file": file_de_retrait.compter()}


#: Les fichiers joints à une ligne (`app_row_files`) n'ont AUCUNE rétention : ils vivent
#: avec leur ligne. Une ligne supprimée (ou son tableau) les rend orphelins ; ils
#: attendent ce délai avant de partir, pour qu'une ligne restaurée les retrouve.
APP_ROW_FILES_GRACE_JOURS = 30


def app_row_files(*, dry_run: bool = False) -> dict:
    """Purge les fichiers joints à une ligne de tableau (`docs/apps.md`, « Des fichiers
    sur une ligne ») dont la ligne — ou le tableau — n'existe plus depuis
    `APP_ROW_FILES_GRACE_JOURS` jours : un passage marque les orphelins (`orphaned_at`)
    et démarque ceux dont la ligne est revenue. Un fichier joint dont la ligne existe ne
    part JAMAIS ici. S'y ajoutent les dépôts réservés que rien n'a confirmés
    (`db.apps.RESERVATION`).

    L'objet du stockage part d'abord, toutes ses versions, puis la ligne ; un objet que le
    stockage refuse de retirer garde la sienne, qui porte sa clé : il est compté
    (`refused`), n'arrête pas les autres, et le passage suivant le reprend.

    Retire enfin la trace des retraits de plus de `db.apps.SUPPRESSIONS_MOIS` mois."""
    from . import media_store
    from .db import apps as store
    jours = APP_ROW_FILES_GRACE_JOURS
    if dry_run:
        return {"grace_days": jours, "purgeables": store.count_purgeable_row_files(jours),
                "deletions_purgeables": store.count_expired_row_file_deletions()}
    marques, demarques = store.mark_orphan_row_files()
    retires, refuses, dernier = [], 0, None
    for r in store.purgeable_row_files(jours, APP_FILES_PAR_PASSAGE):
        try:
            media_store.supprimer_toutes_versions(r["s3_key"])
            retires.append(r["id"])
        except media_store.MediaError as e:
            refuses, dernier = refuses + 1, e
    if refuses:
        logger.error("fichiers de ligne : %s objet(s) que le stockage refuse de retirer, "
                     "gardés pour le passage suivant (dernier refus : %s)", refuses, dernier)
    return {"grace_days": jours, "marked": marques, "unmarked": demarques,
            "purged": store.delete_row_files(retires), "refused": refuses,
            "deletions_purged": store.purge_row_file_deletions()}


def app_reads(*, dry_run: bool = False) -> dict:
    """Purge le journal des lectures d'app (`app_reads`, `docs/apps.md` § Journal des
    lectures) au-delà de `db.apps.READS_RETENTION_DAYS` jours. La lecture du journal
    est déjà bornée à cette fenêtre (`oto_apps op=reads`, `days` ≤ 180) : ce travail
    retire ce qu'on ne sert plus. Une ligne par app, tableau, lecteur, accès et jour :
    une passe quotidienne retire un jour."""
    from .db import apps as store
    jours = store.READS_RETENTION_DAYS
    if dry_run:
        return {"retention_days": jours, "purgeables": store.count_purgeable_reads(jours)}
    return {"retention_days": jours, "purged": store.purge_reads(jours)}


def digest_lecteurs(*, dry_run: bool = False) -> dict:
    """Résumé quotidien des lecteurs d'une procédure partagée, un mail par propriétaire.

    Dans `_ALL` ET fermé par `OTO_DIGEST_LECTEURS` : le passage quotidien dit ce qu'il
    enverrait dès le tag, l'envoi attend une décision (cf. `digest_lecteurs.py`)."""
    from . import digest_lecteurs as dl
    return dl.balayer(dry_run=dry_run)


def higgsfield_jobs(*, dry_run: bool = False) -> dict:
    """Le prix des travaux Higgsfield soumis sur la clé plateforme, aboutis et que
    personne n'a relus (`higgsfield_releve.py`)."""
    from . import higgsfield_releve
    return higgsfield_releve.maintenance(dry_run=dry_run)


def journal_jour(*, dry_run: bool = False) -> dict:
    """Les totaux du journal par jour UTC (oto-backend#1147) : la veille, et les jours
    clos manqués depuis le dernier consolidé (`db/journal_jour.maintenance`).

    Dans `_ALL`, EN TÊTE : les écrans de consommation et de monitoring lisent ces
    totaux, et refusent une fenêtre qui couvre un jour clos depuis plus d'un jour sans
    être consolidé. Un échec ici se voit donc le surlendemain, nommé — jamais comme un
    chiffre faux."""
    from .db import journal_jour as jj
    return jj.maintenance(dry_run=dry_run)


def effacements(*, dry_run: bool = False) -> dict:
    """Fait avancer les effacements d'org confirmés dont le délai de grâce est échu
    (`effacement.travail`, `docs/effacement-d-org.md`). À blanc : la liste de ce qui
    avancerait, rien d'écrit."""
    from .effacement import travail
    return travail.passer(dry_run=dry_run)


def role_applicatif(*, dry_run: bool = False) -> dict:
    """La sonde du rôle applicatif (docs/role-applicatif.md) : relit, sous la connexion du
    service, que le rôle déclaré n'est qu'un rôle applicatif et que ses droits sont
    EXACTEMENT ceux de la table (`db/droits_du_role.py`). Lève sur tout écart — un geste de
    l'hébergeur sur les droits d'un rôle REMPLACE ses GRANT ; seule l'étape des migrations
    les rejoue. Lecture seule : `--dry-run` n'y change rien. Régime d'avant la bascule :
    rien à comparer.

    **Un écart alerte l'équipe** (hors `--dry-run`), sur une instance qui déclare le régime
    (`_instance_basculee`) : le courriel d'équipe aux admins de plateforme de l'instance
    (`alertes_equipe`), et le suivi d'erreurs. Ailleurs, un avertissement au journal. Une
    base injoignable n'est pas un écart : son propre message, sans courriel. Puis l'erreur
    remonte, journalisée par `run`, dont la sortie reste 0 hors `--strict`."""
    from . import role_applicatif as regime
    try:
        return regime.sonde()
    except Exception as e:
        if not dry_run:
            _signaler_role_applicatif(e)
        raise


def _instance_basculee() -> bool:
    """L'instance déclare le régime du rôle applicatif : `OTO_MCP_APP_ROLE` posée, ou
    `OTO_MCP_ROLE_APPLICATIF_EXIGE` à oui — ou illisible, une déclaration tout de même."""
    from . import interrupteurs, role_applicatif as regime
    if regime.role_declare() is not None:
        return True
    try:
        return regime.regime_exige()
    except interrupteurs.InterrupteurIllisible:
        return True


#: Les SQLSTATE d'une base qui ne répond pas : connexion (classe 08), arrêt ou démarrage
#: du serveur (57P01 à 57P03). Sans SQLSTATE : l'échec est côté client (pool, réseau).
_INJOIGNABLE_ETATS = ("57P01", "57P02", "57P03")


def _base_injoignable(e: BaseException) -> bool:
    import psycopg
    if not isinstance(e, psycopg.OperationalError):
        return False
    etat = getattr(e, "sqlstate", None)
    return etat is None or etat.startswith("08") or etat in _INJOIGNABLE_ETATS


def _signaler_role_applicatif(e: BaseException) -> None:
    """Ce que la sonde du rôle applicatif dit d'un échec : rien de plus que l'erreur au
    journal sur une instance qui ne déclare pas le régime ; une base injoignable, au
    journal et au suivi d'erreurs ; un écart, l'alerte de l'équipe."""
    if not _instance_basculee():
        logger.warning("maintenance role-applicatif : instance qui ne déclare pas le régime "
                       "du rôle applicatif — aucune alerte (%s)", type(e).__name__)
        return
    if _base_injoignable(e):
        logger.error("maintenance role-applicatif : base injoignable, la sonde n'a rien "
                     "relu (%s)", type(e).__name__)
        _suivi_role_applicatif(f"role-applicatif : base injoignable ({type(e).__name__})")
        return
    _alerter_role_applicatif(f"{type(e).__name__} : {e}")


def _suivi_role_applicatif(message: str) -> None:
    try:
        import sentry_sdk
        sentry_sdk.capture_message(message, level="error")
    except Exception:  # noqa: SILENT — le suivi indisponible n'empêche pas le reste
        pass


def _alerter_role_applicatif(ecart: str) -> None:
    """Le courriel d'équipe et le suivi d'erreurs d'un écart de la sonde du rôle
    applicatif. Personne à qui écrire, ou un envoi refusé : une ligne ERROR. Ne lève pas :
    l'écart lui-même remonte par l'appelant."""
    _suivi_role_applicatif(f"role-applicatif : {ecart}")
    try:
        from . import alertes_equipe, email_templates
        equipe = alertes_equipe.destinataires()
        if not equipe:
            logger.error("maintenance role-applicatif : aucun admin de plateforme actif sur "
                         "l'instance — alerte NON envoyée")
            return
        for adresse in equipe:
            if not email_templates.send_role_applicatif_email(adresse, ecart=ecart):
                logger.error("maintenance role-applicatif : alerte refusée pour une adresse "
                             "de l'équipe")
    except Exception as e:  # noqa: SILENT — dit au journal, l'écart remonte par l'appelant
        logger.error("maintenance role-applicatif : alerte NON envoyée (%s)",
                     type(e).__name__)


_TRAVAUX: dict[str, Callable[..., dict]] = {
    "journal-jour": journal_jour,
    "retention": retention,
    "revisions": revisions,
    "blocks": blocks,
    "key-indexes": key_indexes,
    "cles-en-doublon": cles_en_doublon,
    "journal-tokens": journal_tokens,
    "cles-plateforme-au-format": cles_plateforme_au_format,
    "cles-transcription-finies": cles_transcription_finies,
    "check-boot": check_boot,
    "residu-projete": residu_projete,
    "portee-observation": portee_observation,
    "alertes-credential": alertes_credential,
    "instagram-tokens": instagram_tokens,
    "unipile-fin-de-droit": unipile_fin_de_droit,
    "unipile-orphelins": unipile_orphelins,
    "apollo-phones": apollo_phones,
    "activation": activation,
    "app-row-files": app_row_files,
    "digest-lecteurs": digest_lecteurs,
    "copilot": copilot,
    "app-files": app_files,
    "app-reads": app_reads,
    "emails-planifies": emails_planifies,
    "slack-agent-posts": slack_agent_posts,
    "higgsfield-jobs": higgsfield_jobs,
    "effacements": effacements,
    "lectures-sensibles": lectures_sensibles,
    "transcriptions": transcriptions,
    "transcriptions-audio": transcriptions_audio,
    "role-applicatif": role_applicatif,
}
# Travaux dont l'écriture est un ACTE, pas une routine : à blanc par défaut, et
# c'est `--apply` qui écrit. Ils ne sont dans aucun timer et jamais dans `all`.
_ACTES = ("journal-tokens", "residu-projete", "cles-plateforme-au-format",
          "cles-en-doublon", "cles-transcription-finies")
# ⚠️ `alertes-credential` est dans `_ALL` — donc dans le timer quotidien — ET son
# envoi est fermé par `OTO_ALERTE_CREDENTIAL`. Les deux ensemble sont le dispositif :
# le mécanisme tourne dès le tag (on voit ce qui partirait), l'effet attend une
# décision. Y mettre un travail qui écrit dehors ne se ferait pas autrement.
# ⚠️ `instagram-tokens` DOIT rester dans `_ALL` : c'est le seul déclencheur de
# renouvellement qui ne dépende pas de l'usage, et un jeton Instagram non
# renouvelé n'est pas dégradé — il est perdu (cf. le docstring du travail).
# ⚠️ `unipile-fin-de-droit` aussi : tiré chaque jour, fermé par
# `OTO_UNIPILE_FIN_DE_DROIT` — c'est ce tir quotidien qui compte le délai, pas un
# événement de fin de droit.
# ⚠️ `unipile-orphelins` aussi : fermé par `OTO_UNIPILE_ORPHELINS` et
# `OTO_UNIPILE_CLE_EXCLUSIVE` (les deux sont exigés), et il lève tant que
# la borne `OTO_UNIPILE_ORPHELINS_DEPUIS` n'est pas posée (une clé plateforme existe).
# ⚠️ `activation` aussi : fermé par `OTO_ACTIVATION_ENVOI`, et sans réglage
# (`OTO_ACTIVATION` vide) il ne lit rien.
# Elle lit `org_entitlements`, qu'oto-commerce tient seul (#1097) : aucun travail d'ici
# ne le réaligne avant elle.
# ⚠️ `effacements` aussi, et c'est le timer quotidien qui le tire. Une purge attend
# l'échéance des jetons des comptes supprimés (une heure) : elle se termine au tir du
# lendemain.
# ⚠️ `transcriptions` et `transcriptions-audio` aussi : les travaux d'avant la règle sont
# comptés chaque jour, et attendent `OTO_TRANSCRIPTIONS_ANCIENNES`.
# ⚠️ `emails-planifies` aussi : les emails finis avant la règle attendent
# `OTO_EMAILS_PLANIFIES_ANCIENS`.
# ⚠️ `journal-jour` est EN TÊTE de `_ALL` : la veille doit être consolidée tôt, avant
# qu'un travail plus long (re-projection, index) ne consomme la fenêtre du timer.
_ALL = ("journal-jour", "retention", "revisions", "blocks", "key-indexes", "alertes-credential",
        "instagram-tokens", "unipile-fin-de-droit", "unipile-orphelins", "apollo-phones",
        "activation", "digest-lecteurs", "copilot",
        "app-files", "app-reads", "emails-planifies", "slack-agent-posts", "higgsfield-jobs",
        "effacements",
        "lectures-sensibles", "transcriptions", "transcriptions-audio", "role-applicatif")


def run(noms: list[str], *, dry_run: bool = False, strict: bool = False) -> int:
    """Joue les travaux nommés, chacun chronométré et journalisé. Rend un code de sortie.

    **Fail-open par défaut** : un travail qui casse est journalisé et n'empêche pas les
    suivants, et le code reste 0 — un timer de maintenance qui rougit pour une purge
    ratée réveille quelqu'un pour rien. `--strict` inverse ce choix, pour la CI.
    Exception : un acte appliqué inachevé (`ActeInacheve`) sort en 1 quoi qu'il arrive.
    """
    echecs = inacheves = 0
    for nom in noms:
        fn = _TRAVAUX[nom]
        debut = time.monotonic()
        try:
            out = fn(dry_run=dry_run)
            logger.info("maintenance %s%s : %.0f ms — %s", nom,
                        " (à blanc)" if dry_run else "",
                        (time.monotonic() - debut) * 1000, out)
        except Exception as e:
            echecs += 1
            inacheves += isinstance(e, ActeInacheve)
            logger.error("maintenance %s : ÉCHEC après %.0f ms", nom,
                         (time.monotonic() - debut) * 1000, exc_info=True)
    return 1 if (inacheves or (echecs and strict)) else 0


# En queue du passage : ses suppressions attendent le stockage, et aucun autre travail
# ne l'attend.
_ALL += ("app-row-files",)


# Codes de sortie d'`index-concurrents`. Ce n'est PAS un travail : un travail est
# fail-open (sortie 0 même s'il casse) et ne prend pas d'argument, alors que ce geste
# est joué par un exploitant, ou par la porte d'une cible, qui doit savoir s'il peut
# lancer `migrer upgrade head` ensuite.
INDEX_POSES = 0
INDEX_REFUS = 1        # révision sans index, index INVALIDE (geste humain à faire)
INDEX_ERREUR = 2       # base injoignable, construction en échec


def index_concurrents(argv: list[str]) -> int:
    """`oto-mcp maintenance index-concurrents <révision>` : le geste manuel du §5.1,
    versionné. Construit un par un les index CONCURRENTLY de la révision, vérifie
    chacun, et dit quoi lancer ensuite."""
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance index-concurrents",
        description=("Pose à la main les index CONCURRENTLY d'une révision que sa "
                     "migration refuse de construire (ConstructionManuelleRequise)."))
    p.add_argument("revision", help="identifiant de la révision, ou son numéro (0049)")
    args = p.parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .db import index_concurrent as ic
    from .db._conn import _connect_autocommit
    try:
        ic.index_de_revision(args.revision)     # refus nommé avant toute connexion
        with _connect_autocommit(bornee=False) as conn:
            ic.poser_a_la_main(conn, args.revision, dire=print)
    except (ic.RevisionSansIndex, ic.IndexInvalide) as e:
        print(f"REFUS : {e}", file=sys.stderr)
        return INDEX_REFUS
    except Exception:
        logger.error("index-concurrents %s : ERREUR — rien n'est à tenir pour posé ; "
                     "relancer la commande une fois la cause levée", args.revision,
                     exc_info=True)
        return INDEX_ERREUR
    print("Index posés. Lancer maintenant : oto-mcp migrer upgrade head "
          "(la révision constatera ses index et ne construira rien).")
    return INDEX_POSES


# Codes de sortie d'`orphelins`. Pas un travail non plus : un geste d'exploitant, joué
# une fois depuis le commit, dont le refus (préavis non échu) doit se lire au code.
ORPHELINS_FAIT = 0
ORPHELINS_REFUS = 1     # `--credentials` sans préavis échu : rien n'est lu ni écrit
ORPHELINS_ERREUR = 2    # base injoignable, écriture en échec (les tables déjà faites restent)
ORPHELINS_RESTE = 3     # appliqué, mais la relecture trouve encore un orphelin : relancer


def orphelins(argv: list[str]) -> int:
    """`oto-mcp maintenance orphelins` : retire les références à un connecteur absent du
    catalogue servi (#905, `connectors/orphelins_nettoyage.py`). À blanc par défaut."""
    from datetime import date
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance orphelins",
        description=("Retire les références à un connecteur absent du catalogue servi : "
                     "installations, retraits, activations, kits d'org. À blanc par défaut."))
    p.add_argument("--appliquer", action="store_true",
                   help="écrit ; sans lui, imprime ce qui serait retiré et ne touche à rien")
    p.add_argument("--credentials", action="store_true",
                   help=("traite aussi les credentials orphelins (et archive leurs "
                         "instances) — exige --preavis-echu"))
    p.add_argument("--preavis-echu", type=date.fromisoformat, metavar="AAAA-MM-JJ",
                   help="fin du préavis aux propriétaires des clés, antérieure à aujourd'hui")
    p.add_argument("--connecteur", action="append", metavar="NOM",
                   help=("ne traite que cet orphelin (répétable) ; les autres orphelins "
                         "ne sont ni lus ni touchés"))
    args = p.parse_args(argv)
    if args.preavis_echu is not None and not args.credentials:
        p.error("--preavis-echu ne vaut qu'avec --credentials")
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .connectors import orphelins_nettoyage as on
    try:
        rapport = on.nettoyer(appliquer=args.appliquer, credentials=args.credentials,
                              preavis_echu=args.preavis_echu,
                              seuls=frozenset(args.connecteur) if args.connecteur else None)
    except (on.PreavisNonEchu, on.ConnecteurServi) as e:
        print(f"REFUS : {e}", file=sys.stderr)
        return ORPHELINS_REFUS
    except Exception:
        logger.error("orphelins : ERREUR — les tables déjà traitées le restent ; relancer "
                     "à blanc pour voir ce qui reste", exc_info=True)
        return ORPHELINS_ERREUR
    print("\n".join(on.lignes_du_rapport(rapport)))
    return ORPHELINS_RESTE if on.reste(rapport) else ORPHELINS_FAIT


# Codes de sortie de `jetons-en-meta`, alignés sur ceux d'`orphelins` : un geste
# d'exploitant joué une fois depuis le commit, hors `all` et hors timer.
JETONS_FAIT = 0
JETONS_REFUS = 1       # connecteur hors de la liste fermée : rien n'est lu ni écrit
JETONS_ERREUR = 2      # base injoignable, écriture en échec (rien n'est écrit : une transaction)
JETONS_RESTE = 3       # appliqué, mais la relecture trouve encore une clé : relancer


def jetons_en_meta(argv: list[str]) -> int:
    """`oto-mcp maintenance jetons-en-meta` : retire de `connector_credentials.meta` les
    clés de forme jeton (`connectors/jetons_en_meta.py`). À blanc par défaut."""
    from .connectors import jetons_en_meta as jm
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance jetons-en-meta",
        description=(
            "Retire de connector_credentials.meta les clés de forme jeton ("
            + ", ".join(jm.cles()) + ") des connecteurs " + ", ".join(jm.CONNECTEURS)
            + ". Ne supprime aucune ligne, n'imprime aucune valeur. À blanc par défaut. "
            "Pour google : seulement APRÈS le déploiement du code qui ne range plus le "
            "jeton dans meta, l'ancienne couleur arrêtée (elle l'y réécrirait)."))
    p.add_argument("--appliquer", action="store_true",
                   help="écrit ; sans lui, imprime ce qui serait retiré et ne touche à rien")
    p.add_argument("--connecteur", action="append", metavar="NOM",
                   help=("restreint à ce connecteur (répétable) ; parmi : "
                         + ", ".join(jm.CONNECTEURS) + " — tous par défaut"))
    args = p.parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        rapport = jm.nettoyer(appliquer=args.appliquer,
                              connecteurs=args.connecteur or jm.CONNECTEURS)
    except jm.ConnecteurHorsListe as e:
        print(f"REFUS : {e}", file=sys.stderr)
        return JETONS_REFUS
    except Exception:
        logger.error("jetons-en-meta : ERREUR — rien n'est à tenir pour retiré ; relancer "
                     "à blanc pour voir ce qui reste", exc_info=True)
        return JETONS_ERREUR
    print("\n".join(jm.lignes_du_rapport(rapport)))
    return JETONS_RESTE if jm.reste(rapport) else JETONS_FAIT


# Codes de sortie de `secrets-d-application` — ceux d'`orphelins`. Un geste d'exploitant
# joué depuis le commit (la clé maître est requise : une révision ne peut pas chiffrer).
SECRETS_FAIT = 0
SECRETS_REFUS = 1      # un écart (le coffre porte une autre valeur) ou un secret hors palier
                       # plateforme : rien n'est touché pour ces lignes, à trancher à la main
SECRETS_ERREUR = 2     # clé maître absente, base injoignable, relecture en échec (les lignes
                       # déjà traitées le restent ; la ligne en échec est intacte)
SECRETS_RESTE = 3      # à blanc : il y a à faire ; appliqué : relancer


def secrets_d_application(argv: list[str]) -> int:
    """`oto-mcp maintenance secrets-d-application` : scelle au coffre les secrets
    d'application OAuth de l'instance encore en clair dans `connector_settings`
    (`auth/app_instance_rangement.py`). À blanc par défaut."""
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance secrets-d-application",
        description=("Scelle au coffre les secrets d'application OAuth de l'instance "
                     "encore en clair dans connector_settings, vérifie leur relecture, "
                     "puis efface le clair. À blanc par défaut ; n'imprime jamais une "
                     "valeur."))
    p.add_argument("--appliquer", action="store_true",
                   help="écrit ; sans lui, imprime ce qui serait fait et ne touche à rien")
    p.add_argument("--sans-effacer", action="store_true",
                   help=("scelle et vérifie, mais garde la ligne en clair (1re phase : le "
                         "code servi lit encore connector_settings)"))
    args = p.parse_args(argv)
    if args.sans_effacer and not args.appliquer:
        p.error("--sans-effacer ne vaut qu'avec --appliquer")
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from . import crypto
    from .auth import app_instance_rangement as rangement
    if not crypto.encryption_enabled():
        print("REFUS : OTO_MCP_MASTER_KEY absente — rien ne peut être scellé (lancer la "
              "commande sous le lanceur de l'instance)", file=sys.stderr)
        return SECRETS_ERREUR
    try:
        rapport = rangement.ranger(appliquer=args.appliquer, effacer=not args.sans_effacer)
    except Exception:
        logger.error("secrets-d-application : ERREUR — les lignes déjà traitées le restent, "
                     "la ligne en échec est intacte ; relancer à blanc pour voir ce qui "
                     "reste", exc_info=True)
        return SECRETS_ERREUR
    print("\n".join(rangement.lignes_du_rapport(rapport)))
    if rangement.refus(rapport):
        return SECRETS_REFUS
    return SECRETS_RESTE if rangement.reste(rapport) else SECRETS_FAIT


# Codes de sortie de `jetons-de-lien` — ceux d'`orphelins`. Un geste d'exploitant joué
# depuis le commit (la clé maître est requise : une révision ne peut pas chiffrer).
LIENS_FAIT = 0
LIENS_REFUS = 1       # un écart (l'enveloppe porte un autre jeton) : la ligne n'est pas
                       # touchée, à trancher à la main
LIENS_ERREUR = 2      # clé maître absente, colonnes absentes, base injoignable, relecture
                       # en échec (les lignes déjà traitées le restent ; celle en échec est
                       # intacte)
LIENS_RESTE = 3       # à blanc : il y a à faire ; appliqué : relancer


def jetons_de_lien(argv: list[str]) -> int:
    """`oto-mcp maintenance jetons-de-lien` : scelle les jetons de lien encore rangés en
    clair (`jetons_de_lien_rangement.py`). À blanc par défaut."""
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance jetons-de-lien",
        description=("Scelle les jetons de lien (page publique, procédure partagée) encore "
                     "rangés en clair : enveloppe chiffrée et empreinte, relecture "
                     "vérifiée, puis clair vidé. À blanc par défaut ; n'imprime jamais un "
                     "jeton."))
    p.add_argument("--appliquer", action="store_true",
                   help="écrit ; sans lui, imprime ce qui serait fait et ne touche à rien")
    p.add_argument("--sans-effacer", action="store_true",
                   help="scelle et vérifie, mais garde le clair")
    args = p.parse_args(argv)
    if args.sans_effacer and not args.appliquer:
        p.error("--sans-effacer ne vaut qu'avec --appliquer")
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from . import crypto
    from . import jetons_de_lien_rangement as rangement
    if not crypto.encryption_enabled():
        print("REFUS : OTO_MCP_MASTER_KEY absente — rien ne peut être scellé (lancer la "
              "commande sous le lanceur de l'instance)", file=sys.stderr)
        return LIENS_ERREUR
    try:
        rapport = rangement.ranger(appliquer=args.appliquer, effacer=not args.sans_effacer)
    except rangement.ColonnesAbsentes as e:
        print(f"REFUS : {e}", file=sys.stderr)
        return LIENS_ERREUR
    except Exception:
        logger.error("jetons-de-lien : ERREUR — les lignes déjà traitées le restent, la "
                     "ligne en échec est intacte ; relancer à blanc pour voir ce qui reste",
                     exc_info=True)
        return LIENS_ERREUR
    print("\n".join(rangement.lignes_du_rapport(rapport)))
    if rangement.refus(rapport):
        return LIENS_REFUS
    return LIENS_RESTE if rangement.reste(rapport) else LIENS_FAIT


# Codes de sortie de `rechiffrer-coffre` — ceux de `jetons-de-lien`. Un geste
# d'exploitant joué sous le lanceur de l'instance (il lui faut le trousseau entier).
RECHIFFRER_FAIT = 0
RECHIFFRER_REFUS = 1     # des valeurs illisibles : appliqué, arrêt nommé sur la première
                         # (les lots déjà validés le restent, le lot en cours n'a rien
                         # écrit) ; à blanc et `--verifier`, la liste entière
RECHIFFRER_ERREUR = 2    # aucune clé, déclaration incohérente, base injoignable
RECHIFFRER_RESTE = 3     # à blanc : il y a à rechiffrer ; appliqué : relancer


def rechiffrer_coffre(argv: list[str]) -> int:
    """`oto-mcp maintenance rechiffrer-coffre` : le rechiffrement de fond du coffre sous
    la clé d'écriture (`rechiffrement_coffre.py`). À blanc par défaut."""
    from . import crypto
    from . import rechiffrement_coffre as rc
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance rechiffrer-coffre",
        description=("Passe sous la clé d'écriture du coffre (OTO_MCP_CLE_ECRITURE) toute "
                     "valeur chiffrée qui n'y est pas encore : déchiffrée par le trousseau, "
                     "rechiffrée, vérifiée, puis écrite sous condition, par lots validés un "
                     "à un. À blanc par défaut ; n'imprime que des comptes, et les valeurs "
                     "illisibles par leur table et leur clé primaire."))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true",
                      help="écrit ; sans lui, tout est vérifié et rien n'est écrit")
    mode.add_argument("--verifier", action="store_true",
                      help=("ouvre TOUTES les valeurs, celles déjà sous la clé d'écriture "
                            "comprises, et n'écrit rien"))
    p.add_argument("--lot", type=int, default=rc.LOT_PAR_DEFAUT,
                   help=f"lignes par transaction ({rc.LOT_PAR_DEFAUT} par défaut)")
    args = p.parse_args(argv)
    if args.lot < 1:
        p.error("--lot : un entier positif")
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        rapport = rc.rechiffrer(appliquer=args.apply, verifier=args.verifier, lot=args.lot)
    except crypto.TrousseauRefuse as e:
        print(f"REFUS : {e}", file=sys.stderr)
        return RECHIFFRER_ERREUR
    except rc.ValeurIllisible as e:
        print(f"REFUS : {e} — arrêt ; le lot en cours n'a rien écrit, les lots déjà "
              "validés le restent (relancer à blanc pour les lister toutes)", file=sys.stderr)
        return RECHIFFRER_REFUS
    except Exception as e:
        # Le type seul, sans trace : un message de pilote pourrait citer une valeur de la
        # requête (une enveloppe), et le rapport n'en porte jamais.
        logger.error("rechiffrer-coffre : ERREUR %s — les lots déjà validés le restent ; "
                     "relancer à blanc pour voir ce qui reste", type(e).__name__)
        return RECHIFFRER_ERREUR
    print("\n".join(rc.lignes_du_rapport(rapport)))
    if rapport["illisibles"]:
        return RECHIFFRER_REFUS
    return RECHIFFRER_RESTE if rc.reste(rapport) else RECHIFFRER_FAIT


# ── Les copies du coffre des connecteurs renommés ─────────────────────────────────────
# Un connecteur renommé garde son coffre par une COPIE re-chiffrée (l'AAD porte le nom du
# connecteur : la clé maîtresse est requise, une révision Alembic ne peut pas la faire).
# Le démarrage la joue ; une révision de renommage repointe ensuite ce qui désigne
# l'ancienne instance vers sa copie, et lève si la copie manque. L'ordre du code et de la
# base varie selon l'instance : la nôtre démarre puis migre, une cible migre AVANT de
# démarrer (`deploy/cible/migrations_a_jour.py`). D'où cette commande, que la porte d'une
# cible joue avant la migration, et que le démarrage parcourt aussi : UNE liste.
# Pas un travail : un travail est fail-open, alors que la porte doit savoir si elle peut
# migrer ensuite.
COPIES_FAITES = 0
COPIES_ERREUR = 2      # clé maîtresse absente, base injoignable, copie en échec


def copies_declarees() -> tuple[tuple[str, Callable[[], dict]], ...]:
    """Les copies du coffre des connecteurs renommés, dans l'ordre : `(nom, copie)`.
    Chacune est additive (les lignes de l'ancien nom restent) et idempotente (une ligne
    copiée est marquée) : la rejouer ne refait rien."""
    from .auth import microsoft
    from .connectors import api_operations
    return (("microsoft_copy_from_sharepoint", microsoft.copier_depuis_sharepoint),
            ("api_copy_from_http", api_operations.copier_depuis_http))


def copies_du_coffre(argv: list[str]) -> int:
    """`oto-mcp maintenance copies-du-coffre` : joue les copies du coffre des connecteurs
    renommés (`copies_declarees`), et dit leur bilan. Une ligne indéchiffrable n'est pas
    copiée (comptée `unreadable`) : la révision qui la trouverait désignée lève en le
    nommant."""
    argparse.ArgumentParser(
        prog="oto-mcp maintenance copies-du-coffre",
        description=("Copie le coffre des connecteurs renommés sous leur nouveau nom "
                     "(additif, idempotent). À jouer avant `migrer upgrade head` quand "
                     "la base migre avant que le code neuf ait démarré.")).parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from . import crypto
    if not crypto.encryption_enabled():
        print("REFUS : OTO_MCP_MASTER_KEY absente — rien ne peut être copié (lancer la "
              "commande sous le lanceur de l'instance)", file=sys.stderr)
        return COPIES_ERREUR
    for nom, copier in copies_declarees():
        try:
            bilan = copier()
        except Exception:
            logger.error("copies-du-coffre %s : ERREUR — les copies déjà faites restent "
                         "(idempotentes) ; relancer une fois la cause levée", nom,
                         exc_info=True)
            return COPIES_ERREUR
        print(f"copies-du-coffre {nom} : {bilan}")
    return COPIES_FAITES

# Codes de sortie d'`apps-lecteurs-actifs` — ceux d'`orphelins`. Un geste d'exploitant
# joué depuis le commit, avant que le code qui refuse le clic d'un `viewer` ne serve.
LECTEURS_FAIT = 0
LECTEURS_ERREUR = 2    # base injoignable, `contributor` pas encore admis par la base,
                        # écriture en échec (la transaction est annulée : rien n'est promu)
LECTEURS_RESTE = 3     # à blanc : il y a des partages à promouvoir ; appliqué : relancer


def apps_lecteurs_actifs(argv: list[str]) -> int:
    """`oto-mcp maintenance apps-lecteurs-actifs` : les partages d'app `viewer` par
    lesquels quelqu'un cliquait (`apps_lecteurs_actifs.py`). À blanc par défaut."""
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance apps-lecteurs-actifs",
        description=("Les partages d'app `viewer` (nominatifs, d'équipe, d'org) par "
                     "lesquels quelqu'un a fait un geste dans la fenêtre et ne cliquerait "
                     "plus sans le rôle Use. À blanc par défaut ; n'imprime que des "
                     "identifiants et des comptes."))
    p.add_argument("--appliquer", action="store_true",
                   help="promeut ces partages en `contributor` ; sans lui, n'écrit rien")
    p.add_argument("--jours", type=int, default=None,
                   help="la fenêtre des gestes, en jours (défaut 30)")
    args = p.parse_args(argv)
    from . import apps_lecteurs_actifs as lecteurs
    jours = lecteurs.JOURS_DEFAUT if args.jours is None else args.jours
    if jours < 1:
        p.error("--jours compte au moins un jour")
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        rapport = lecteurs.passer(appliquer=args.appliquer, jours=jours)
    except lecteurs.BaseSansRoleUse as e:
        print(f"REFUS : {e}", file=sys.stderr)
        return LECTEURS_ERREUR
    except Exception:
        logger.error("apps-lecteurs-actifs : ERREUR — la transaction est annulée, rien "
                     "n'est promu ; relancer à blanc", exc_info=True)
        return LECTEURS_ERREUR
    print("\n".join(lecteurs.lignes_du_rapport(rapport)))
    return LECTEURS_RESTE if lecteurs.reste(rapport) else LECTEURS_FAIT


# Codes de sortie d'`apps-standard`. Une lecture d'exploitant, avant d'allumer
# `OTO_APPS_STANDARD_SECURITE_EXIGE` ; l'issue se lit au code.
STANDARD_FAIT = 0
STANDARD_ERREUR = 2   # base injoignable ou lecture en échec
STANDARD_RESTE = 3    # une app exposée est hors standard en ligne : allumer refuserait


def apps_standard(argv: list[str]) -> int:
    """`oto-mcp maintenance apps-standard` : le compte à blanc du standard de sécurité
    des apps (`apps_standard_compte.py`). Lecture seule ; imprime des identifiants
    d'app et des comptes."""
    argparse.ArgumentParser(
        prog="oto-mcp maintenance apps-standard",
        description=("Compte à blanc, en lecture seule, ce que le standard de sécurité "
                     "des apps refuserait une fois OTO_APPS_STANDARD_SECURITE_EXIGE "
                     "allumé : pour chaque app (archivées comprises), son exposition "
                     "(partages Utiliser vivants et en attente, prêt act_as), les "
                     "violations de sa version en ligne avec les périmètres de ses "
                     "partages, puis celles de son brouillon, et les tableaux bornés "
                     "sous plusieurs alias. N'imprime que des identifiants d'app et des "
                     "comptes.")).parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from . import apps_standard_compte as compte
    try:
        lignes = compte.compter()
    except Exception:
        logger.error("apps-standard : ERREUR — lecture en échec", exc_info=True)
        return STANDARD_ERREUR
    print("\n".join(compte.lignes_du_rapport(lignes)))
    return STANDARD_RESTE if compte.reste(lignes) else STANDARD_FAIT


# Codes de sortie d'`images-connues-reprise`. Un geste d'exploitant, joué une fois le lot
# allumé, depuis le commit.
REPRISE_IMAGES_FAITE = 0
REPRISE_IMAGES_ERREUR = 2   # base injoignable, lot éteint, écriture en échec
REPRISE_IMAGES_A_BLANC = 3  # à blanc : il y a des adresses à apprendre


def images_connues_reprise(argv: list[str]) -> int:
    """`oto-mcp maintenance images-connues-reprise` : les images des apps enregistrées
    avant le lot (`db/images_connues.reprendre_les_apps`). À blanc par défaut."""
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance images-connues-reprise",
        description=("Apprend les adresses d'image du HTML et du manifeste (vivants et "
                     "brouillons) des apps non archivées, rattachées à l'org de l'app. À "
                     "blanc par défaut ; n'imprime que des comptes."))
    p.add_argument("--appliquer", action="store_true",
                   help="pose les adresses au registre ; sans lui, n'écrit rien")
    args = p.parse_args(argv)
    from .db import images_connues as reg
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        rapport = reg.reprendre_les_apps(appliquer=args.appliquer)
    except Exception:
        logger.error("images-connues-reprise : ERREUR — ce qui est posé le reste (une "
                     "adresse connue ne bouge pas) ; relancer", exc_info=True)
        return REPRISE_IMAGES_ERREUR
    mode = "appliqué" if args.appliquer else "à blanc"
    print(f"images-connues-reprise : {mode} — {rapport['apps']} app(s) à images, "
          f"{rapport['adresses']} adresse(s), {rapport['sans_org']} app(s) sans org")
    if not args.appliquer and rapport["adresses"]:
        return REPRISE_IMAGES_A_BLANC
    return REPRISE_IMAGES_FAITE


# Codes de sortie d'`agents-sans-office`. Pas un travail : une lecture d'exploitant, jouée
# sur une instance avant comme après la révision, dont l'issue se lit au code.
AGENTS_SANS_OFFICE_FAIT = 0
AGENTS_SANS_OFFICE_ERREUR = 2   # base injoignable ou lecture en échec


def agents_sans_office(argv: list[str]) -> int:
    """`oto-mcp maintenance agents-sans-office` : le compte à blanc des partages d'agents
    posés d'office encore en écriture et des réglages d'org qui portent encore une clé
    d'agent (`db.agents_sans_office`). Lecture seule (`READ ONLY`, `statement_timeout`
    15 s) ; imprime des nombres, jamais un identifiant ni un contenu."""
    from .db import agents_sans_office as aso
    argparse.ArgumentParser(
        prog="oto-mcp maintenance agents-sans-office",
        description=("Compte à blanc, en lecture seule, avant comme après la révision "
                     "20261201_1720_agents_sans_office, qui ne touche aucun partage : les "
                     "partages d'agents posés d'office encore en écriture (marque de la "
                     "révision 0035 ou de l'ancien réglage d'org), leurs agents, leurs "
                     "orgs, ceux dont le forfait est prêté, les réglages d'org qui portent "
                     "encore une clé d'agent, et les partages d'agents à l'org en écriture "
                     "sans marque (posés par le propriétaire, ou par un autre)."
                     )).parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        compte = aso.compter_a_blanc()
    except Exception:
        logger.error("agents-sans-office : ERREUR — lecture en échec", exc_info=True)
        return AGENTS_SANS_OFFICE_ERREUR
    print(" ".join(f"{k}={compte[k]}" for k in aso.CLES_DU_COMPTE))
    return AGENTS_SANS_OFFICE_FAIT


# Codes de sortie d'`empreintes-2fa` — ceux d'`orphelins`. Un geste d'exploitant joué
# une fois depuis le commit, hors `all` et hors timer.
EMPREINTES_FAIT = 0
EMPREINTES_ERREUR = 2  # base injoignable, écriture en échec (les empreintes déjà posées
                       # le restent : la commande est idempotente)
EMPREINTES_RESTE = 3   # à blanc : il y a des empreintes à poser ; dans les deux cas : un
                       # compte dont Logto n'a pas rendu les facteurs (relancer, ou
                       # constater qu'il n'existe plus dans l'annuaire)


def empreintes_2fa(argv: list[str]) -> int:
    """`oto-mcp maintenance empreintes-2fa` : pose l'empreinte de double authentification
    des comptes qui n'en ont pas (`auth/empreintes_2fa_pose.py`), sans jamais fermer de
    session. À blanc par défaut."""
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance empreintes-2fa",
        description=("Pose l'empreinte des facteurs de double authentification des "
                     "comptes de l'annuaire primaire qui n'en ont pas encore, lue par la "
                     "Management API de Logto. Ne ferme aucune session, n'écrase aucune "
                     "empreinte posée. À blanc par défaut ; n'imprime que des nombres."))
    p.add_argument("--appliquer", action="store_true",
                   help="écrit ; sans lui, lit et compte, sans rien écrire")
    args = p.parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .auth import empreintes_2fa_pose as pose
    try:
        rapport = pose.poser_les_absentes(appliquer=args.appliquer)
    except Exception:
        logger.error("empreintes-2fa : ERREUR — les empreintes déjà posées le restent ; "
                     "relancer à blanc pour voir ce qui reste", exc_info=True)
        return EMPREINTES_ERREUR
    print("\n".join(pose.lignes_du_rapport(rapport)))
    return EMPREINTES_RESTE if pose.reste(rapport) else EMPREINTES_FAIT


# Codes de sortie d'`assistant-logto`. Un geste d'exploitant, hors `all` et hors timer.
ASSISTANT_FAIT = 0     # l'application est en place et complète
ASSISTANT_ERREUR = 2   # Logto en échec, ou une application incomplète à retirer à la main
ASSISTANT_RESTE = 3    # à blanc : l'application est à créer


def assistant_logto(argv: list[str]) -> int:
    """`oto-mcp maintenance assistant-logto` : l'application Logto tierce d'un assistant
    (`auth/assistants_logto.py`). À blanc par défaut."""
    from .auth import assistants_logto as al, inscription_dynamique as dcr
    assistants = {a.cle: a for a in dcr.ASSISTANTS}
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance assistant-logto",
        description=("Crée chez Logto l'application tierce d'un assistant, déclare ses "
                     "droits (email, profile), relit le tout et affiche l'identifiant à "
                     "poser. À blanc par défaut ; ne modifie ni ne supprime aucune "
                     "application existante."))
    p.add_argument("assistant", choices=[*assistants, "gemini"],
                   help="l'assistant ; `gemini` : une application par personne")
    p.add_argument("--type", choices=al.TYPES_PUBLICS, default=None,
                   help=f"le type de l'application (défaut {al.TYPES_PUBLICS[0]} ; sans "
                        "objet pour gemini) ; ne se change plus après la création")
    p.add_argument("--retour", help="gemini : l'adresse de retour que Gemini affiche")
    p.add_argument("--secret-vers", type=Path, metavar="FICHIER",
                   help="gemini, avec --appliquer : le fichier NEUF où écrire le secret, "
                        "en 600 ; il n'est jamais affiché")
    p.add_argument("--appliquer", action="store_true",
                   help="crée ; sans lui, lit et dit ce qui serait créé")
    args = p.parse_args(argv)
    try:
        if args.assistant == "gemini":
            if args.type or not args.retour:
                p.error("gemini : --retour requis, --type sans objet")
            if args.appliquer != bool(args.secret_vers):
                p.error("gemini : --secret-vers va avec --appliquer")
            attendue = al.attendue_pour_gemini(args.retour)
            if args.secret_vers:
                al.verifier_destination(args.secret_vers)
        else:
            if args.retour or args.secret_vers:
                p.error("--retour et --secret-vers ne valent que pour gemini")
            attendue = al.attendue_pour(assistants[args.assistant],
                                        args.type or al.TYPES_PUBLICS[0])
    except ValueError as e:
        p.error(str(e))
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        existantes = al.applications()
        for a in al.a_signaler(attendue, existantes):
            print(f"AVERTISSEMENT : application non tierce {a['id']}, {a['name']!r} ; "
                  "laissée telle quelle", file=sys.stderr)
        identifiant = al.en_place(attendue, existantes)
        if identifiant is None and not args.appliquer:
            print(f"à blanc : application tierce {attendue.type} « {attendue.nom} » à "
                  f"créer, droits {', '.join(al.DROITS)}")
            return ASSISTANT_RESTE
        etat = "déjà en place, complète" if identifiant else "créée et relue"
        identifiant = identifiant or al.creer(attendue)
        if args.secret_vers:
            al.ecrire_le_secret(identifiant, args.secret_vers)
    except al.ApplicationIncomplete as e:
        print(f"ERREUR : {e}", file=sys.stderr)
        return ASSISTANT_ERREUR
    except Exception:
        logger.error("assistant-logto : ERREUR — relancer à blanc pour voir ce qui est en "
                     "place", exc_info=True)
        return ASSISTANT_ERREUR
    if attendue.confidentielle:
        print(f"{etat} : client_id {identifiant}")
        if args.secret_vers:
            print(f"secret écrit dans {args.secret_vers}")
    else:
        print(f"{etat} ; à poser : {assistants[args.assistant].variable}={identifiant}")
    return ASSISTANT_FAIT


COFFRE_FERME = 2   # `all` : le trousseau est déclaré et ne s'ouvre pas, aucun travail joué


def _coffre_ferme() -> bool:
    """L'instance déclare un trousseau (`OTO_MCP_TROUSSEAU`) que ce processus n'ouvre pas :
    clé d'API de Key Manager non fournie par l'unité, refusée, ou service injoignable. La
    passe quotidienne ne commence pas : ses travaux échoueraient un à un, et le code
    resterait 0. Sans trousseau déclaré, rien n'est regardé."""
    if not os.environ.get("OTO_MCP_TROUSSEAU", "").strip():
        return False
    from . import crypto
    try:
        crypto.trousseau()
    except crypto.TrousseauRefuse as refus:
        print(f"REFUS : {refus} — aucun travail de maintenance joué", file=sys.stderr)
        return True
    return False


#: Les commandes qui posent ou rejouent du DDL : sous le propriétaire, lancées par un
#: opérateur avec le fichier des migrations, jamais par le service ni par `all` (que le
#: timer joue sous le rôle applicatif). Régime déclaré sans l'URL du propriétaire :
#: refus nommé, avant toute connexion (docs/role-applicatif.md).
SOUS_LE_PROPRIETAIRE = ("check-boot", "index-concurrents")


def _exiger_le_proprietaire(nom: str) -> int | None:
    from . import role_applicatif
    try:
        role_applicatif.prendre_l_url_des_migrations(f"oto-mcp maintenance {nom}")
    except role_applicatif.RegimeIncoherent as refus:
        print(f"refus : {refus}", file=sys.stderr)
        return 2
    return None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in SOUS_LE_PROPRIETAIRE:
        refus = _exiger_le_proprietaire(argv[0])
        if refus is not None:
            return refus
    if argv and argv[0] == "index-concurrents":
        return index_concurrents(argv[1:])
    if argv and argv[0] == "orphelins":
        return orphelins(argv[1:])
    if argv and argv[0] == "jetons-en-meta":
        return jetons_en_meta(argv[1:])
    if argv and argv[0] == "secrets-d-application":
        return secrets_d_application(argv[1:])
    if argv and argv[0] == "jetons-de-lien":
        return jetons_de_lien(argv[1:])
    if argv and argv[0] == "rechiffrer-coffre":
        return rechiffrer_coffre(argv[1:])
    if argv and argv[0] == "copies-du-coffre":
        return copies_du_coffre(argv[1:])
    if argv and argv[0] == "apps-lecteurs-actifs":
        return apps_lecteurs_actifs(argv[1:])
    if argv and argv[0] == "apps-standard":
        return apps_standard(argv[1:])
    if argv and argv[0] == "images-connues-reprise":
        return images_connues_reprise(argv[1:])
    if argv and argv[0] == "agents-sans-office":
        return agents_sans_office(argv[1:])
    if argv and argv[0] == "empreintes-2fa":
        return empreintes_2fa(argv[1:])
    if argv and argv[0] == "assistant-logto":
        return assistant_logto(argv[1:])
    p = argparse.ArgumentParser(
        prog="oto-mcp maintenance",
        description="Les travaux de maintenance du backend (ADR 0065, lot 0).")
    p.add_argument("travail", choices=sorted(_TRAVAUX) + ["all"],
                   help="le travail à jouer, ou `all` pour " + ", ".join(_ALL))
    p.add_argument("--dry-run", action="store_true",
                   help="compte ce qu'il y aurait à faire, n'écrit rien")
    p.add_argument("--apply", action="store_true",
                   help=("écrit, pour les travaux qui sont à blanc par défaut ("
                         + ", ".join(_ACTES) + ")"))
    p.add_argument("--strict", action="store_true",
                   help="code de sortie 1 si un travail échoue (CI)")
    args = p.parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    noms = list(_ALL) if args.travail == "all" else [args.travail]
    # Le sens du défaut s'INVERSE pour un acte : ailleurs `--dry-run` est l'opt-in
    # d'un travail qui écrit, ici `--apply` est l'opt-in d'un travail qui compte.
    a_blanc = (not args.apply) if args.travail in _ACTES else args.dry_run
    if args.apply and args.travail not in _ACTES:
        p.error("--apply ne vaut que pour : " + ", ".join(_ACTES))
    if args.travail == "all" and _coffre_ferme():
        return COFFRE_FERME
    return run(noms, dry_run=a_blanc, strict=args.strict)


if __name__ == "__main__":
    sys.exit(main())
