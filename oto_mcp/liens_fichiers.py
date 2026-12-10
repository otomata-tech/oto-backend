"""Les liens de fichiers signés, servis sous le domaine de L'INSTANCE
(`OTO_MCP_FILES_BASE_URL`) au lieu de l'hôte partagé du stockage objet.

**Le défaut qu'il ferme.** Chaque lien de fichier qu'oto rend — téléchargement ou export
Drive, pièce Gmail ou Outlook, fichier d'app, transit, fichier de projet, partie d'un
gros dépôt — était une URL présignée du stockage objet : l'hôte RÉGIONAL du fournisseur,
partagé par tous ses clients. Un client qui fait tourner son agent dans un bac à sable à
liste de sortie devait donc ouvrir ce domaine-là, et avec lui les seaux de tous les
autres clients du fournisseur. Avec la variable, il n'ouvre que le domaine de l'instance.

**Ce que fait un lien.** `<base>/api/files/<jeton>` (lecture) ou
`<base>/api/files/part/<jeton>` (le `PUT` d'une partie). Le jeton est celui des uploads
signés (`upload_tokens.sign/verify`, HMAC-SHA256 sur `OTO_MCP_OAUTH_STATE_SECRET`), d'une
famille à lui (`typ`) : il SCELLE les paramètres exacts de la présignature qu'il remplace
— la clé, le type et la disposition servis pour une lecture ; la clé, le dépôt, le numéro
et la longueur pour une partie — et expire à la même seconde qu'elle. La route
(`api/fichiers.py`) refait CETTE présignature, pour quelques secondes, et relaie la
requête en flux. Un lien ne donne donc rien de plus que l'URL qu'il remplace : même objet,
même opération, mêmes en-têtes servis, même échéance — et, comme elle, réutilisable
jusqu'à son échéance (une lecture par plages en a besoin).

**Ce qu'il ne fait pas.** Il ne rejuge pas l'identité de qui l'a reçu : l'URL présignée
ne le faisait pas, et `presign_get` ne connaît pas l'appelant. Le payload est signé, pas
chiffré — il montre la clé et le nom de fichier, ce que l'URL présignée montrait déjà
dans son chemin et sa query.

**Ce qui sépare ces liens des autres jetons.** Ils sont signés d'une SOUS-CLÉ dérivée
du secret (`HMAC(secret, "file-link/v1")`), pas du secret qui signe aussi les states OAuth,
les uploads et le relais ; ils scellent l'origine qui les sert (`aud`), vérifiée à la
lecture — deux instances qui partageraient le secret n'ouvrent pas les liens l'une de
l'autre ; et leur durée est bornée à `DUREE_MAX_S` (sept jours, la borne d'une présignature
SigV4 qu'ils remplacent) : au-delà, le lien n'est pas fabriqué (`ValueError`). Aucune
révocation, comme l'URL présignée : changer le secret coupe TOUS les liens en cours.

**Variable absente ou vide** : rien ne change, octet pour octet — `media_store` présigne
comme avant, au même appel du même client. Les URL PUBLIQUES (avatars, logos, documents
partagés) ne sont pas des liens signés : leur hôte se règle déjà par
`OTO_MCP_S3_PUBLIC_BASE_URL`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

from . import config, upload_tokens


# La borne d'une présignature SigV4 (sept jours) : un lien de l'instance ne vit pas plus
# que l'URL qu'il remplace, quel que soit `OTO_MCP_S3_PRESIGN_EXPIRY`.
DUREE_MAX_S = 7 * 24 * 3600
# L'usage de la sous-clé : le changer coupe tous les liens en cours (pas de rotation douce).
_USAGE_DE_LA_CLE = b"file-link/v1"


@dataclass(frozen=True)
class Famille:
    """Une famille de liens : son `typ` de jeton, l'opération du stockage qu'elle
    rejoue, son chemin, et les paramètres de présignature qu'elle scelle (le seau
    exclu : c'est toujours celui de l'instance)."""
    typ: str
    operation: str
    chemin: str
    requis: frozenset
    permis: frozenset


LECTURE = Famille("file_get", "get_object", "/api/files/",
                  frozenset({"Key"}),
                  frozenset({"Key", "ResponseContentType", "ResponseContentDisposition"}))
PARTIE = Famille("file_part", "upload_part", "/api/files/part/",
                 frozenset({"Key", "UploadId", "PartNumber", "ContentLength"}),
                 frozenset({"Key", "UploadId", "PartNumber", "ContentLength"}))


def actif() -> bool:
    """L'instance sert-elle elle-même ses liens de fichiers ? Lève si la variable est
    posée mais inutilisable (`config.files_base_url`)."""
    return config.files_base_url() is not None


def origine() -> str:
    """`schéma://hôte[:port]` de la base des liens — ce qu'un navigateur appelle (la
    page d'upload d'un gros fichier y `PUT` ses parties : CSP `connect-src`)."""
    morceaux = urlsplit(config.files_base_url() or "")
    return f"{morceaux.scheme}://{morceaux.netloc}"


def _cle() -> bytes:
    """La sous-clé des liens de fichiers, dérivée du secret partagé : un jeton d'une
    autre famille (state OAuth, upload, relais) ne se vérifie jamais avec elle, même s'il
    en imitait le `typ`. Secret absent : `UploadError(no_state_secret)`, sans repli."""
    return upload_tokens.sous_cle(_USAGE_DE_LA_CLE)


def lien(famille: Famille, params: dict, *, expiry: int) -> str:
    """Le lien de l'instance qui remplace la présignature `famille.operation` sur
    `params` (les paramètres boto, seau compris), valable `expiry` secondes (au plus
    `DUREE_MAX_S`, sinon `ValueError`)."""
    cible = {k: v for k, v in params.items() if k != "Bucket"}
    if not famille.requis <= cible.keys() <= famille.permis:
        raise ValueError(f"paramètres inattendus pour {famille.typ} : {sorted(cible)}")
    if not 0 < int(expiry) <= DUREE_MAX_S:
        raise ValueError(f"durée d'un lien de fichier hors de ]0, {DUREE_MAX_S}] s : {expiry}")
    jeton, _ = upload_tokens.sign(None, None, {"aud": origine(), **cible}, ttl=int(expiry),
                                  typ=famille.typ, cle=_cle())
    return f"{config.files_base_url()}{famille.chemin}{jeton}"


def lire(jeton: str, famille: Famille) -> Optional[dict]:
    """Les paramètres scellés dans `jeton` (sans le seau ni l'origine), ou `None` :
    signature fausse, autre famille, expiré, servi par une autre origine, forme
    inattendue — ou l'instance ne sert pas de liens (variable absente)."""
    if not actif():
        return None
    payload = upload_tokens.verify(jeton, typ=famille.typ, cle=_cle())
    cible = (payload or {}).get("target")
    if not isinstance(cible, dict):
        return None
    cible = dict(cible)
    if cible.pop("aud", None) != origine():
        return None
    if not famille.requis <= cible.keys() <= famille.permis:
        return None
    return cible
