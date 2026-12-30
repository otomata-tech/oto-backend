"""Gros fichiers de projet (vidéos de plusieurs Go) : dépôt multipart DIRECT au stockage.

Le lien d'upload signé (`upload_tokens`, #105) lit le corps dans le backend, borné à
25 Mo : au-delà, un fichier passerait des minutes dans un handler, et tiendrait la
mémoire d'un serveur mono-boucle. Ici, les octets ne passent JAMAIS par le backend :

1. **Ouverture** (`oto_upload_url target=project_file large=true`) : le backend ouvre un
   dépôt multipart sur une clé qu'il choisit (`project-files/<projet>/<aléa>/<nom>`) et
   SCELLE la clé et l'`UploadId` dans un jeton signé (`typ=upload_large`). Le client ne
   fournit ni l'une ni l'autre : il ne peut viser que ce dépôt-là.
   L'EXTENSION du nom rangé est jugée ici, avant d'ouvrir quoi que ce soit
   (`media_store.extension_de_gros_fichier` : la table des fichiers de projet, réduite
   aux médias — image, audio, vidéo, PDF) ; le type déclaré n'entre pas en compte. Le
   plafond de l'org aussi : dépôts ouverts, octets de gros fichiers non échus.
2. **Parties** (`GET …/part/<n>?size=<octets>`) : une URL PUT présignée par partie, à
   la demande, bornée en DURÉE (une heure) et en TAILLE (`Content-Length` signé :
   `PART_SIZE` au plus, et jamais au-delà du plafond compté depuis le début de la
   partie). Le client y envoie ces octets bruts, la dernière partie est plus courte.
   Rien ne se compte côté backend : le stockage tient l'état.
3. **Clôture** (`POST …/complete`) : le backend LISTE lui-même les parties reçues (le
   client ne renvoie aucun ETag), vérifie qu'elles se suivent depuis 1, que toutes sauf
   la dernière font `PART_SIZE`, que le total tient sous le plafond (le sien et celui de
   l'org), clôt, relit le
   début du fichier (le contrôle d'octets que la table lie à l'extension, CASA 5.2.1)
   et range la ligne `project_files`. Le jeton est CONSOMMÉ ici (usage unique), pas à
   la première partie. Après la consommation, tout échec RETIRE l'objet, toutes
   versions comprises : rien de clos ne reste sans ligne, ni dans l'historique du seau.
4. **Abandon** (`DELETE …`) : le dépôt est abandonné, ses parties libérées. Un dépôt
   jamais clos est abandonné par la boucle `fichiers_echus` dès que plus aucun lien ne
   peut le clore (`abandonner_depots_echus` : vie du jeton + une URL de partie + 1 h).

5. **Échéance** : un gros fichier est un TRANSIT (le montrer, le relayer vers YouTube ou
   une autre plateforme), pas une archive. Il est rangé avec une échéance
   (`project_files.expires_at`, `keep_days()` : 14 jours par défaut), dite à chaque
   surface — la réponse d'`oto_upload_url`, la page d'upload, l'accusé, les listes de
   fichiers. Passée, `fichiers_echus` retire l'objet (toutes ses versions) et la ligne.
   Un gros fichier ne s'ouvre jamais au web (`me.project_file.set_public` : 409).

À chaque étape, l'identité scellée repasse par la garde (`garde_identite`) et l'écriture
du projet est REJUGÉE (`upload_tokens.check_target_access`) : un jeton de 24 h ne survit
pas à un accès retiré.

Limites Scaleway : 1 000 parties, 5 Mo à 5 Go chacune. `PART_SIZE` fixe (100 Mio par
défaut) : la page d'upload d'un humain ne connaît la taille qu'une fois le fichier
choisi, donc la taille n'est pas déclarée à l'ouverture — le plafond se juge à la
clôture, et à chaque partie demandée (`n × PART_SIZE`).
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import logging
import os
import secrets
from typing import Optional
from urllib.parse import quote

from . import media_store, upload_tokens

logger = logging.getLogger(__name__)

#: Le retard d'une purge jouée chaque heure (`objets_a_retirer.pas_avant`).
MARGE_DES_ECHUS = timedelta(hours=6)

TYP = "upload_large"
#: Le plafond du dépôt scaleway en parties.
MAX_PARTS = 1000
_MIB = 1024 * 1024


def part_size() -> int:
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_PART_BYTES")
    taille = int(raw) if raw else 100 * _MIB
    # En Mio entiers : le découpage côté client (`dd bs=1M`) compte en Mio.
    return max(5, min(taille // _MIB, 5 * 1024)) * _MIB


def max_bytes() -> int:
    """Le plafond d'un gros fichier : 10 Gio par défaut — une heure de vidéo 1080p tient
    en 2 à 4 Go, une heure de 4K autour de 10 ; au-delà, c'est un usage d'archive, pas de
    transit. Jamais au-delà de ce que 1 000 parties de `part_size()` peuvent porter."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_MAX_BYTES")
    plafond = int(raw) if raw else 10 * 1024 * _MIB
    return min(plafond, MAX_PARTS * part_size())


def ttl() -> int:
    """Durée de vie du lien : 24 h par défaut (un fichier de 10 Go sur une ligne lente),
    jamais au-delà — la table d'usage unique oublie un jeton consommé après un jour."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_TTL_S")
    return max(600, min(int(raw) if raw else 86400, 86400))


def keep_days() -> int:
    """Combien de jours un gros fichier reste dans le projet après son dépôt : 14 par
    défaut. Passé ce délai, `fichiers_echus` le retire (objet et ligne) — un gros fichier
    est un TRANSIT (montrer, relayer vers une plateforme), pas une archive."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_KEEP_DAYS")
    return max(1, min(int(raw) if raw else 14, 365))


def retention_notice(lang: str = "en") -> str:
    """La phrase dite à l'utilisateur partout où le gros fichier se dépose."""
    j = keep_days()
    if lang == "fr":
        return (f"Les gros fichiers sont gardés {j} jours après le dépôt, puis supprimés "
                "automatiquement. Télécharge-le ou envoie-le ailleurs avant.")
    return (f"Large files are kept for {j} days after the upload, then deleted "
            "automatically. Download it or send it on before then.")


#: Une URL de partie vit une heure : une partie de 100 Mio passe largement.
PART_URL_TTL = 3600
#: Le début relu à la clôture pour juger le type : 64 Kio (une signature, un en-tête).
_DEBUT_LU = 64 * 1024


# ── Le plafond d'une ORG ───────────────────────────────────────────────────────────
# Un gros fichier coûte au stockage et à la sortie : une org ne tient à la fois que
# `max_open_per_org()` dépôts ouverts et `max_active_bytes_per_org()` octets de gros
# fichiers non échus. Jugé à l'ouverture (dépôts ouverts, octets déjà actifs) et à la
# clôture (octets actifs + ce fichier). L'org est celle où VIT le projet
# (`apps_manifeste.org_du_projet`) ; un projet sans org est son propre périmètre.

def max_open_per_org() -> int:
    """Dépôts par parties ouverts à la fois par org : 3 par défaut — un humain dépose un
    fichier à la fois, un agent en relaie quelques-uns ; davantage, c'est une boucle."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN")
    return max(1, min(int(raw) if raw else 3, 100))


def max_active_bytes_per_org() -> int:
    """Octets de gros fichiers non échus par org : 20 Gio par défaut — deux fichiers au
    plafond, ou une dizaine de vidéos d'une heure, gardés `keep_days()` jours."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES")
    return max(_MIB, int(raw) if raw else 20 * 1024 * _MIB)


def _org_du_projet(pid: int, connus: dict) -> Optional[int]:
    if pid not in connus:
        from .capabilities.apps_manifeste import org_du_projet
        connus[pid] = org_du_projet(pid)
    return connus[pid]


def _cle_de_verrou(org: Optional[int], pid: int) -> str:
    return f"org:{org}" if org is not None else f"project:{pid}"


def _juger_droit(org: Optional[int]) -> None:
    """Le droit déclaré `large_project_files` de l'org où vit le projet — FERMÉ par
    défaut, ouvert org par org (décision du 02/12/2026). Un projet sans org ne l'a
    jamais. Lève `UploadError(403, "large_files_not_enabled")`."""
    from . import access, entitlements_catalogue as catalogue
    if org is None or not access.org_has(org, catalogue.LARGE_PROJECT_FILES):
        raise upload_tokens.UploadError(
            403, "large_files_not_enabled",
            "Large uploads aren't enabled for this project's organization: send the file "
            "through the regular upload (25 MB), or ask the platform to enable them.")


def _vie_d_un_depot() -> int:
    """Combien de secondes un dépôt ouvert peut encore être clos : la vie d'un jeton,
    plus celle d'une URL de partie, plus une heure de marge. La MÊME borne pour compter
    les dépôts ouverts d'une org et pour abandonner ceux que plus aucun lien ne clôt."""
    return ttl() + PART_URL_TTL + 3600


@contextmanager
def _verrou(org: Optional[int], pid: int):
    """Le verrou de l'org, pris dans la transaction d'écriture (`db.verrou_gros_fichiers`)
    — rien que des lectures et des écritures en base dessous. Occupé au-delà de l'attente
    bornée : 429 `large_upload_busy`."""
    from . import db
    try:
        with db.verrou_gros_fichiers(_cle_de_verrou(org, pid)):
            yield
    except db.VerrouOccupe:
        raise upload_tokens.UploadError(
            429, "large_upload_busy",
            "Another large upload of this organization is being opened or completed: "
            "retry in a few seconds.") from None


def _refuser_trop_de_depots() -> None:
    raise upload_tokens.UploadError(
        429, "too_many_large_uploads",
        f"This organization already has {max_open_per_org()} large uploads open: "
        "complete or abort one (or let its link expire), then try again.")


def _octets_actifs(org: int, connus: dict) -> int:
    from . import db
    return sum(int(f["size_bytes"] or 0) for f in db.project_files_large_active(org)
               if _org_du_projet(int(f["project_id"]), connus) == org)


def _juger_octets(org: int, connus: dict, *, ajout: Optional[int],
                  repris: bool = True) -> None:
    """Les octets de gros fichiers non échus de l'org sous `max_active_bytes_per_org()` :
    à l'ouverture (`ajout=None`), il reste de la place ; à la clôture (`ajout` = la
    taille du fichier), ce fichier y tient. Lève 413 `large_files_quota_exceeded`, qui ne
    dit que le plafond. `repris` : le même lien reprend-il quand la place se libère ?"""
    actifs, plafond = _octets_actifs(org, connus), max_active_bytes_per_org()
    if (actifs >= plafond) if ajout is None else (actifs + ajout > plafond):
        suite = (" — the same link completes this upload." if ajout is not None and repris
                 else " — this upload was discarded." if ajout is not None else ".")
        raise upload_tokens.UploadError(
            413, "large_files_quota_exceeded",
            f"This organization's large files have reached their ceiling of {plafond} "
            f"bytes: delete some (or wait until they expire), then try again{suite}")


def ouvrir(sub: str, org_id: Optional[int], target: dict) -> tuple[str, int, dict]:
    """Ouvre le dépôt multipart d'un fichier de projet et rend `(jeton, exp, cible)`.
    Suppose l'autz déjà jugée (`check_target_access`).

    Sous le verrou de l'org, dans la transaction d'écriture : le droit, les octets, le
    nombre de dépôts ouverts (lu en base, `large_upload_slots`) et la ligne du nouveau
    dépôt — ensemble. Le dépôt ne s'ouvre au stockage qu'APRÈS, hors verrou ; s'il
    échoue, sa ligne est retirée."""
    from . import db
    pid = int(target["project_id"])
    filename = target.get("filename") or "file"
    connus: dict = {}
    org = _org_du_projet(pid, connus)
    _juger_droit(org)
    # CASA 5.2.1 : l'extension du nom RANGÉ, hors des gros fichiers admis, 415
    # `file_type` AVANT d'ouvrir quoi que ce soit ; le début du fichier la confirme à la
    # clôture. Le type déclaré (`content_type`) n'entre pas dans la décision.
    ext = media_store.extension_de_gros_fichier(filename)
    mime = media_store.PROJECT_FILE_EXTENSIONS[ext].type
    key = (f"project-files/{quote(str(pid), safe='')}/{secrets.token_hex(16)}/"
           f"{media_store.nom_sur(filename)}")
    with _verrou(org, pid):
        _juger_droit(org)
        _juger_octets(org, connus, ajout=None)
        if (db.gros_depots_ouverts(_cle_de_verrou(org, pid), _vie_d_un_depot())
                >= max_open_per_org()):
            _refuser_trop_de_depots()
        db.reserver_gros_depot(pid, _cle_de_verrou(org, pid), key)
    try:
        upload_id = media_store.ouvrir_multipart(
            key, media_store.servi_fichier_projet(mime), filename)
    except Exception:
        db.liberer_gros_depot(key)
        raise
    scelle = {**target, "kind": "project_file_large", "key": key, "upload_id": upload_id,
              "ext": ext, "served_type": mime, "part_size": part_size(),
              "max_bytes": max_bytes()}
    jeton, exp = upload_tokens.sign(sub, org_id, scelle, ttl=ttl(), typ=TYP)
    return jeton, exp, scelle


def verifier(jeton: str) -> Optional[dict]:
    return upload_tokens.verify(jeton, typ=TYP)


def juger(payload: dict) -> None:
    """Rejuge l'identité et l'écriture du projet — à CHAQUE étape. Lève `UploadError`."""
    from . import garde_identite
    sub, target = payload["sub"], payload["target"]
    if (coupe := garde_identite.refus(sub)):
        raise upload_tokens.UploadError(403, *coupe)
    upload_tokens.check_target_access(sub, {**target, "kind": "project_file"})


def url_de_partie(payload: dict, numero: int, taille: Optional[int]) -> str:
    """L'URL présignée de la partie `numero`, pour un corps d'EXACTEMENT `taille` octets
    (signée : le stockage refuse toute autre longueur). `taille` va de 1 à `part_size`,
    et la partie finit sous le plafond : la somme de ce qu'un jeton peut déposer est donc
    bornée par `max_bytes`, quoi que fasse le client."""
    target = payload["target"]
    taille_partie, plafond = int(target["part_size"]), int(target["max_bytes"])
    if not 1 <= numero <= MAX_PARTS:
        raise upload_tokens.UploadError(400, "bad_part_number",
                                        f"Part numbers go from 1 to {MAX_PARTS}.")
    if taille is None or not 1 <= taille <= taille_partie:
        raise upload_tokens.UploadError(
            400, "bad_part_size",
            f"`size` (the exact byte length of part {numero}) is required: from 1 to "
            f"{taille_partie} — every part but the last is exactly {taille_partie} bytes.")
    if (numero - 1) * taille_partie + taille > plafond:
        raise upload_tokens.UploadError(
            413, "content_too_large",
            f"Part {numero} would end beyond the {plafond} bytes ceiling.")
    juger(payload)
    try:
        return media_store.presign_partie(target["key"], target["upload_id"], numero,
                                          taille, expiry=PART_URL_TTL)
    except media_store.MediaError as e:
        raise upload_tokens.UploadError(e.status, e.code, str(e))


def _juger_parties(parties: list[dict], taille_partie: int, plafond: int) -> int:
    """Le total des parties reçues, ou un refus nommé : 1..n sans trou, toutes de
    `taille_partie` sauf la dernière, sous le plafond."""
    if not parties:
        raise upload_tokens.UploadError(400, "empty_body", "No part was received.")
    manquantes = sorted(set(range(1, parties[-1]["n"] + 1)) - {p["n"] for p in parties})
    if manquantes:
        raise upload_tokens.UploadError(
            400, "missing_parts", f"Parts missing: {manquantes[:20]} — send them, then "
                                  "complete again.")
    for p in parties[:-1]:
        if p["size"] != taille_partie:
            raise upload_tokens.UploadError(
                400, "bad_part_size",
                f"Part {p['n']} is {p['size']} bytes: every part but the last is exactly "
                f"{taille_partie} bytes. Send it again, then complete.")
    total = sum(p["size"] for p in parties)
    if total > plafond:
        raise upload_tokens.UploadError(413, "content_too_large",
                                        f"{total} bytes, ceiling {plafond}.")
    return total


def terminer(payload: dict) -> dict:
    """Clôt le dépôt et range le fichier dans le projet. Rend l'accusé LÉGER du lien
    signé (oto#86) : le nom et la taille, jamais un identifiant interne.

    Trois temps. (1) Hors verrou, le droit et le plafond de l'org se jugent d'abord :
    refusé, rien n'est clos. (2) Hors verrou, le dépôt est clos au stockage et son début
    contrôlé. (3) Sous le verrou de l'org, dans la transaction d'écriture, le droit et le
    plafond se rejugent, le jeton est consommé et la ligne écrite — ensemble ou pas du
    tout. Aucun appel au stockage ne se fait sous le verrou."""
    from . import db, redaction
    juger(payload)
    sub, target = payload["sub"], payload["target"]
    key, upload_id = target["key"], target["upload_id"]
    pid = int(target["project_id"])
    connus: dict = {}
    org = _org_du_projet(pid, connus)
    try:
        _juger_droit(org)
    except upload_tokens.UploadError:
        # Le droit a été retiré pendant le dépôt : le dépôt s'arrête là.
        _abandonner_le_depot(payload)
        raise
    nb_parties = None
    try:
        parties = media_store.parties_recues(key, upload_id)
    except media_store.MediaError as e:
        if e.code != "upload_not_found":
            raise upload_tokens.UploadError(e.status, e.code, str(e))
        # Le dépôt n'existe plus : déjà clos (une clôture précédente s'est arrêtée APRÈS
        # la fermeture — reprise ici), ou abandonné (rien à ranger). L'objet le dit.
        try:
            total = media_store.taille_objet(key)
        except media_store.MediaError:
            raise upload_tokens.UploadError(409, "token_already_used") from None
        # Reprise comprise, le plafond se juge avec ce fichier.
        _juger_octets(org, connus, ajout=total)
    else:
        total = _juger_parties(parties, int(target["part_size"]), int(target["max_bytes"]))
        nb_parties = len(parties)
        # Le plafond de l'org, avec ce fichier : refusé sans fermer ni consommer — le
        # même lien clôt quand de la place s'est libérée.
        _juger_octets(org, connus, ajout=total)
        try:
            media_store.clore_multipart(key, upload_id, parties)
        except media_store.MediaError as e:
            raise upload_tokens.UploadError(e.status, e.code, str(e))
    try:
        servi = _juger_le_debut(target)
    except upload_tokens.UploadError as e:
        # Seul un refus de TYPE arrête le dépôt, et seulement par la clôture qui
        # consomme le jeton. Une lecture du stockage en échec ne touche à rien : le
        # même lien reprend.
        if (e.status, e.code) == (415, "file_type") and db.consume_upload_token(
                payload["jti"]):
            _jeter(key, pid)
        raise
    filename = target.get("filename") or "file"
    echeance = datetime.now(timezone.utc) + timedelta(days=keep_days())
    refus, etape = None, "verrou"
    try:
        with _verrou(org, pid):
            try:
                _juger_droit(org)
                _juger_octets(org, connus, ajout=total, repris=False)
            except upload_tokens.UploadError as e:
                refus = e
            else:
                # Usage unique : deux clôtures concurrentes ne rangent qu'une ligne. Un
                # refus ici annule la transaction ; l'objet est à la clôture gagnante.
                etape = "jeton"
                if not db.consume_upload_token(payload["jti"]):
                    raise upload_tokens.UploadError(409, "token_already_used")
                etape = "ligne"
                row = db.add_project_file(pid, key, filename, mime=servi,
                                          size_bytes=total, title=target.get("title"),
                                          description=target.get("description"),
                                          created_by=sub, expires_at=echeance)
                etape = "validation"
                db.liberer_gros_depot(key)
    except upload_tokens.UploadError:
        raise
    except Exception:
        # La LIGNE refusée (`add_project_file`), la transaction est annulée : l'objet ne
        # reste pas. Toute autre étape — la base injoignable avant, ou la validation dont
        # l'issue est incertaine — ne retire rien : le même lien reprend, et la boucle ne
        # retire qu'un objet qu'aucune ligne ne référence.
        if etape == "ligne":
            _retirer(key)
        raise
    if refus is not None:
        # Le droit ou la place a manqué entre le premier jugement et l'écriture : ce
        # dépôt n'est pas rangé, et son objet ne reste pas.
        if db.consume_upload_token(payload["jti"]):
            _jeter(key, pid)
        raise refus
    db.log_project_activity(pid, sub, "project.file_add", target.get("title") or filename)
    return {"ok": True, "kind": "project_file",
            **redaction.champs_autorises(row, "filename"), "bytes": total,
            "expires_at": echeance.replace(microsecond=0).isoformat(),
            "notice": retention_notice(),
            **({"parts": nb_parties} if nb_parties is not None else {})}


def supprimer_fichier_projet(fichier: dict) -> bool:
    """Supprime un fichier de projet — LA voie de toutes les suppressions (l'outil, la
    route, l'échéance). Il quitte le projet et sa clé entre dans la file des objets à retirer,
    d'une transaction ; puis l'objet est remis en privé et effacé (`objets_a_retirer`). Rend
    False si le stockage a refusé : le fichier ne se voit plus, sa clé attend dans la file, la
    boucle réessaie (`suppression_en_attente` le dit à la personne)."""
    from . import db, objets_a_retirer
    parti = db.delete_project_file(int(fichier["id"]))
    return parti is None or objets_a_retirer.reprendre([parti["s3_key"]]).tout


def suppression_en_attente(fichier: dict) -> str:
    """Ce que lit la personne quand `supprimer_fichier_projet(fichier)` a rendu False."""
    from . import db
    reste = db.objets_a_retirer.etat(fichier["s3_key"]) or {}
    public = reste.get("encore_public")
    acces = (" Until then it can STILL BE READ without signing in."
             if public else
             " Whether it can still be read at its former public address could not be checked."
             if public is None and fichier.get("public") else
             " It is private: its former public address no longer works."
             if fichier.get("public") else "")
    return ("The file is no longer in the project, but the storage refused to delete it: it is "
            "NOT deleted yet. The deletion is retried automatically, there is nothing to redo."
            + acces + " If this keeps happening, tell the administrator of this instance.")


def _abandonner_le_depot(payload: dict) -> bool:
    """Arrête un dépôt pour de bon, par celui qui consomme le jeton : ses parties
    abandonnées, son objet déjà clos (une reprise) retiré, sa place libérée. Rend False si le
    jeton était déjà consommé (rien n'est touché)."""
    from . import db
    target = payload["target"]
    if not db.consume_upload_token(payload["jti"]):
        return False
    media_store.abandonner_multipart(target["key"], target["upload_id"])
    _jeter(target["key"], int(target["project_id"]))
    return True


def _jeter(key: str, project_id: int) -> None:
    """Retire un objet refusé, puis libère sa place. Refusé par le stockage, l'objet entre
    d'abord dans la file des objets à retirer : la place portait la seule trace de sa clé."""
    from . import db
    if not _retirer(key):
        db.objets_a_retirer.noter([key], toutes_versions=True, project_id=project_id)
    db.liberer_gros_depot(key)


def _retirer(key: str) -> bool:
    """Retire un objet clos qui ne sera jamais rangé, TOUTES versions comprises (la
    version que la clôture vient de créer d'abord) : un contenu refusé ne reste pas dans
    l'historique du seau. Un échec du stockage est journalisé et rend False ; la réponse
    reste le refus d'origine."""
    try:
        media_store.supprimer_toutes_versions(key)
        return True
    except media_store.MediaError as e:
        logger.warning("large_uploads: objet refusé non retiré : %s", e.code)
        return False


def _juger_le_debut(target: dict) -> str:
    """CASA 5.2.1 : le début du fichier clos passe le contrôle d'octets que la table lie
    à son extension (une signature de format) — sinon 415 `file_type`.
    Rend le type rangé."""
    ext = target["ext"]
    try:
        debut = media_store.lire_debut(target["key"], _DEBUT_LU)
    except media_store.MediaError as e:
        raise upload_tokens.UploadError(e.status, e.code, str(e))
    if not media_store.debut_atteste(ext, debut):
        raise upload_tokens.UploadError(
            415, "file_type",
            f"The content of this file isn't a {ext} file (judged on its bytes): it was "
            "not added to the project. Name it after what it is.")
    return target["served_type"]


def abandonner(payload: dict) -> dict:
    target = payload["target"]
    juger(payload)
    if not _abandonner_le_depot(payload):
        raise upload_tokens.UploadError(409, "token_already_used")
    return {"ok": True, "kind": "project_file", "aborted": True}


def abandonner_depots_echus() -> int:
    """Abandonne les dépôts par parties que plus aucun lien ne peut clore : ouverts
    depuis plus que la vie d'un jeton, plus celle d'une URL de partie, plus une heure de
    marge — retire leurs lignes de dépôts ouverts, et l'objet déjà clos qu'aucun fichier
    de projet ne référence (une clôture arrêtée entre la fermeture et la ligne). Ceux qui
    étaient échus avant que la base ait la file attendent (`objets_a_retirer.pas_avant`).
    Joué par la boucle `fichiers_echus` ; rend combien de dépôts du stockage."""
    from . import db
    seuil = db.objets_a_retirer.pas_avant(MARGE_DES_ECHUS)
    echues = db.gros_depots_echus(_vie_d_un_depot(), seuil)
    ranges = db.cles_de_fichiers_projet(echues)
    for key in echues:
        # Rangé, la place seule part ; sinon l'objet aussi, ou sa clé entre dans la file.
        if key in ranges:
            db.liberer_gros_depot(key)
        else:
            _jeter(key, int(key.split("/")[1]))
    return media_store.abandonner_depots_anciens("project-files/", _vie_d_un_depot(), seuil)


def anciens(*, a_blanc: bool = False) -> dict[str, int]:
    """Ce qui attend `OTO_EFFACEMENTS_ANCIENS` : fichiers échus, dépôts jamais clos."""
    from . import db
    return db.gros_fichiers_anciens(
        _vie_d_un_depot(), db.objets_a_retirer.pas_avant(MARGE_DES_ECHUS, a_blanc=a_blanc))


def dans_24_h(*, purges, jours_apps: int, jours_pieces: int) -> dict[str, int]:
    """`db.objets_a_retirer.dans_24_h`, avec les échéances des gros fichiers."""
    from . import db
    return db.objets_a_retirer.dans_24_h(
        echus=db.objets_a_retirer.pas_avant(MARGE_DES_ECHUS, a_blanc=True), purges=purges,
        vie_depot_s=_vie_d_un_depot(), jours_apps=jours_apps, jours_pieces=jours_pieces)


def libelle(target: dict, lang: str = "en") -> str:
    """Libellé de la page d'upload (servie sans authentification) : le nom seul."""
    gio = max_bytes() / (1024 * _MIB)
    j = keep_days()
    if lang == "fr":
        return (f"fichier « {target.get('filename')} » (jusqu’à {gio:.0f} Go, gardé "
                f"{j} jours)")
    return f"file “{target.get('filename')}” (up to {gio:.0f} GB, kept {j} days)"
