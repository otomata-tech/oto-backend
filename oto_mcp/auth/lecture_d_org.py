"""Le jeton qui ne fait que LIRE une organisation : ce qu'il ouvre, et rien d'autre.

Portée `{"orgs": {"<id>": "read"}}` (`token_scopes.ORGS`), un jour au plus, pour
transférer une organisation vers un autre service. Le porteur est l'administrateur qui l'a
créé ; le jeton n'atteint que ce que l'organisation et ses équipes POSSÈDENT.

`LECTURES` est la seule table d'admission : une route qui n'y est pas est fermée, une route
neuve aussi. Elle est lue à deux endroits, parce qu'une route à `op` ne se juge pas sur son
chemin seul :

- `ecart_a_l_entree` (`api.base._authenticate`) : la route, les en-têtes, l'organisation et
  l'équipe du chemin, le rôle RÉEL du porteur — relu en base à chaque requête ;
- `ecart_des_champs` et `ecart_du_contexte` (`capabilities._rest_adapter`) : l'`op`, les
  champs envoyés, et l'organisation où la capacité s'exécuterait.

L'adaptateur des capacités dépose la lecture admise dans le `scope` (`CLE`) avant
d'authentifier : une route servie autrement n'a pas ce second contrôle, donc elle est
refusée.

Les autres crans vivent chez ceux qui les tiennent : l'enfermement (`verrou_org`, nature
`LECTURE`), la propriété stricte (`ownership`), la lecture seule en base
(`db._conn.lecture_seule`), la durée des liens (`media_store`), ce que la réponse tait
(`capabilities/_lecture_d_org_sorties`). Doc : `docs/jeton-lecture-organisation.md`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from . import token_scopes

#: Clé du `scope` ASGI où l'adaptateur dépose la `Lecture` de la route qu'il sert.
CLE = "oto_lecture_d_org"
#: Clé du `scope` ASGI qui dit au journal REST que la requête porte un tel jeton.
CLE_JETON = "oto_jeton_lecture_d_org"
CODE = "token_scope_forbidden"
#: La durée de vie maximale de ce jeton, en jours. Refusée au-delà, jamais rabotée.
TTL_MAX_JOURS = 1

# Les raisons servies dans `details.reason`.
ROUTE, AUTRE_ORG, ROLE_PERDU, EN_TETE = (
    "org_scope_route", "org_scope_other_org", "org_scope_role_lost", "org_scope_header")

#: Les en-têtes de contexte que cette portée ne prend pas : elle lit une org, en son nom.
_EN_TETES_REFUSES = ("x-oto-view-as", "x-oto-view-as-write", "x-oto-run", "x-oto-group")


@dataclass(frozen=True)
class Ecart:
    """Pourquoi la requête est refusée : la raison du contrat, et la phrase."""
    raison: str
    detail: str


@dataclass(frozen=True)
class Acces:
    """Ce qu'une lecture accepte : les champs envoyés, et ceux dont la valeur est exigée."""
    champs: frozenset = frozenset()
    exige: Mapping[str, frozenset] = field(default_factory=dict)


@dataclass(frozen=True)
class Lecture:
    """Une route admise. `acces` par `op` (None : la route n'en a pas) ; `org` et `equipe`
    nomment le paramètre de chemin qui porte leur identifiant."""
    acces: Mapping[Optional[str], Acces]
    org: Optional[str] = None
    equipe: Optional[str] = None


def _acces(*champs: str, **exige: str) -> Acces:
    return Acces(frozenset(champs) | set(exige),
                 {c: frozenset(v.split("|")) for c, v in exige.items()})


def _lit(*champs: str, org: Optional[str] = None, equipe: Optional[str] = None,
         **exige: str) -> Lecture:
    return Lecture({None: _acces(*champs, **exige)}, org=org, equipe=equipe)


def _ops(**acces: Acces) -> Lecture:
    return Lecture(acces)


_PAGE = ("limit", "before_id")

LECTURES: dict[tuple[str, str], Lecture] = {
    # L'organisation, ses équipes, ce que ce jeton laisse.
    ("GET", "/api/orgs/{id}"): _lit(org="id"),
    ("GET", "/api/orgs/{id}/groups"): _lit(org="id"),
    ("GET", "/api/orgs/{id}/transfer-scope"): _lit(org="id"),
    # Projets, pages, fichiers.
    ("POST", "/api/me/projects"): _ops(list=_acces("fields", "include", "archived"),
                                       get=_acces("project_id", "audit")),
    ("GET", "/api/me/projects/{project_id:int}/files"): _lit("limit", "offset"),
    ("GET", "/api/me/projects/{project_id:int}/files/{file_id:int}"): _lit(),
    ("POST", "/api/me/docs"): _ops(
        list=_acces("project_id", "fields", "include_archived", "kind", "limit", "cursor"),
        get=_acces("doc_id")),
    # Tableaux.
    ("GET", "/api/datastores"): _lit(),
    ("GET", "/api/datastores/{datastore}"): _lit(),
    ("GET", "/api/datastores/{datastore}/schema"): _lit(),
    ("GET", "/api/datastores/{datastore}/rows"): _lit(
        "offset", "limit", "order_by", "order_dir", "layers", "empties"),
    # Procédures et guides. `scope` se demande toujours : omis, il peut désigner un autre
    # palier que celui de l'org. L'historique ne lit que l'org, et n'a pas ce champ.
    ("GET", "/api/me/instructions"): _lit(scope="org"),
    ("GET", "/api/me/instructions/{slug}"): _lit("version", scope="org"),
    ("GET", "/api/me/instructions/{slug}/versions"): _lit(),
    ("GET", "/api/me/guides"): _lit(),
    ("GET", "/api/me/guides/{scope}/{slug}"): _lit(scope="org"),
    ("GET", "/api/me/guides/{guide_id}"): _lit(),
    ("GET", "/api/orgs/{id}/guides/{scope}/{slug}"): _lit("delivery", org="id", scope="org"),
    ("GET", "/api/groups/{id}/instructions"): _lit(equipe="id"),
    ("GET", "/api/groups/{id}/instructions/{slug}"): _lit("version", equipe="id"),
    ("GET", "/api/groups/{id}/instructions/{slug}/versions"): _lit(equipe="id"),
    # Automatisations.
    ("POST", "/api/me/runner/triggers"): _ops(list=_acces()),
    ("POST", "/api/me/runner/fleets"): _ops(list=_acces()),
    ("GET", "/api/orgs/{id}/scheduled-emails"): _lit(org="id"),
    ("GET", "/api/orgs/{id}/usage/tools"): _lit(org="id"),
    ("POST", "/api/me/recipes"): _ops(list=_acces(scope="org")),
    ("POST", "/api/me/functions"): _ops(list=_acces(scope="org")),
    ("POST", "/api/me/apps"): _ops(list=_acces("archived")),
    # Partages.
    ("POST", "/api/resources"): _ops(
        list=_acces(resource_type="doc"),
        get=_acces("resource_id", resource_type="project|datastore_namespace|procedure|doc|app")),
    # Commentaires.
    ("GET", "/api/me/docs/{doc_id}/comments"): _lit(*_PAGE),
    ("GET", "/api/me/processes/{guide_id}/comments"): _lit(*_PAGE),
    ("GET", "/api/datastores/{datastore}/comments/counts"): _lit("row_ids"),
    ("GET", "/api/datastores/{datastore}/rows/{row_id}/comments"): _lit(*_PAGE),
}

_MOTIFS = tuple((verbe, re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", gabarit) + "$"))
                for verbe, gabarit in LECTURES)


def ouvre(method: str, path: str) -> bool:
    """Le chemin est-il celui d'une lecture admise ? Premier tri, sur l'URL seule."""
    return any(v == method and m.match(path) for v, m in _MOTIFS)


def administre(org_id: int, sub: str) -> bool:
    """`sub` administre-t-il VRAIMENT cette organisation : son rôle écrit en base, sans
    escalade de plateforme, dans une organisation qui n'est pas archivée."""
    from .. import org_store, roles
    return (org_store.get_org_role(org_id, sub) == roles.ORG_ADMIN
            and not org_store.is_archived_org(org_id))


def ecart_a_l_entree(row: dict, headers: Mapping[str, str], path_params: Mapping[str, Any],
                     lecture: Optional[Lecture], *, dans_la_route: bool) -> Optional[Ecart]:
    """Le jugement de l'entrée, sur la ligne vérifiée du jeton. Lit la base.

    `dans_la_route` : faux pour un middleware qui authentifie AVANT le routage — la route et
    son chemin se jugent alors quand elle authentifie à son tour."""
    org = token_scopes.org_lue(row.get("scopes"))
    if org is None or not row.get("verrou_org") or row.get("verrou_org_id") != org:
        return Ecart(AUTRE_ORG, "Ce jeton ne porte pas l'organisation de sa portée : "
                                "recrée-le.")
    if dans_la_route and lecture is None:
        return Ecart(ROUTE, "Cette route n'est pas ouverte à un jeton de lecture "
                            "d'organisation.")
    refuses = [h for h in _EN_TETES_REFUSES if headers.get(h) is not None]
    if refuses:
        return Ecart(EN_TETE, f"Un jeton de lecture d'organisation refuse l'en-tête "
                              f"{', '.join(refuses)} : retire-le.")
    demandee = (headers.get("x-oto-org") or "").strip()
    if not demandee:
        return Ecart(EN_TETE, f"Un jeton de lecture d'organisation exige l'en-tête "
                              f"X-Oto-Org: {org}.")
    if demandee != str(org):
        return _autre_org(org)
    if dans_la_route:
        assert lecture is not None
        if lecture.org and str(path_params.get(lecture.org)) != str(org):
            return _autre_org(org)
        if lecture.equipe and _org_de_l_equipe(path_params.get(lecture.equipe)) != org:
            return _autre_org(org)
    if not administre(org, row["sub"]):
        return Ecart(ROLE_PERDU, f"Le créateur de ce jeton n'administre plus "
                                 f"l'organisation #{org}, ou elle est archivée.")
    return None


def _autre_org(org: int) -> Ecart:
    return Ecart(AUTRE_ORG, f"Ce jeton ne lit que l'organisation #{org}.")


def _org_de_l_equipe(brut: Any) -> Optional[int]:
    if not str(brut or "").isdigit():
        return None
    from .. import group_store
    equipe = group_store.get_group(int(brut))
    return equipe["org_id"] if equipe else None


def ecart_des_champs(lecture: Lecture, envoyes: set, inp: Any) -> Optional[Ecart]:
    """L'`op` et les champs ENVOYÉS (hors paramètres de chemin) d'une entrée validée."""
    op = getattr(inp, "op", None)
    acces = lecture.acces.get(op)
    if acces is None:
        admis = ", ".join(sorted(str(o) for o in lecture.acces))
        return Ecart(ROUTE, f"op={op} n'est pas une lecture ouverte à ce jeton (admis : "
                            f"{admis}).")
    hors = sorted(envoyes - acces.champs - ({"op"} if op is not None else set()))
    if hors:
        return Ecart(ROUTE, f"Champ(s) fermé(s) à un jeton de lecture d'organisation : "
                            f"{', '.join(hors)}.")
    for champ, valeurs in acces.exige.items():
        if getattr(inp, champ, None) not in valeurs or champ not in inp.model_fields_set:
            return Ecart(ROUTE, f"Ce jeton exige {champ}={' ou '.join(sorted(valeurs))}.")
    return None


def ecart_du_contexte(org_id: Optional[int]) -> Optional[Ecart]:
    """L'organisation où la capacité s'exécuterait doit être celle du jeton."""
    from .. import verrou_org
    org = verrou_org.org_lue()
    return None if org is not None and org_id == org else _autre_org(org or 0)
