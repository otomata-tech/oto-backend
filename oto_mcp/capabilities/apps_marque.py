"""Une app hors de la marque de son org, dite à qui l'ÉCRIT.

La marque d'une org pour ses apps vit dans son guide `brand` (portée org, à la demande) :
des lignes `accent: #rrggbb`, `hero:`, `font:`, et un logo en bloc ```svg. L'écran qui
ouvre l'app l'en habille ; une page qui ne porte ni la couleur de la marque ni ses
variables, il ne peut pas l'habiller. L'écran n'en dit rien à personne : seul l'agent qui
écrit l'app l'apprend, ici, à l'écriture (`apps._avertir`).

**Les règles de lecture du guide sont celles de l'écran** (`_marque`) : un écart ferait
avertir d'une page qu'il sait habiller. Sur le HTML ENTIER, styles compris (`apps_html` ne
lit, lui, que les scripts).

**Un avertissement, jamais un refus** : une app d'avant s'écrit toujours. Un guide
illisible ne dit rien et n'empêche aucune écriture.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

SLUG = "brand"
VARIABLES = "var(--brand-"

_HEX = re.compile(r"#[0-9a-f]{6}", re.I)
_LOGO = re.compile(r"```svg\n(<svg[\s\S]{0,30000}?</svg>)\n```")
_MAX_LOGO = 30_000
# Une balise telle que le nettoyeur de logo de l'écran la lit. Une valeur sans guillemets
# n'en commence pas par un : sinon chaque attribut se lirait de deux façons, et une balise
# jamais fermée se relirait 2^40 fois.
_BALISE = re.compile(
    r"<([a-zA-Z][\w:-]{0,30})"
    r"(?:\s{1,20}[\w:-]{1,40}(?:\s{0,4}=\s{0,4}"
    r"(?:\"[^\"]{0,4000}\"|'[^']{0,4000}'|[^\s>\"'][^\s>]{0,199}))?){0,40}\s{0,20}/?>")
_FORMES = frozenset({"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"})

_MESSAGE = (
    "This page is off brand: the app's organization has a brand, and the HTML carries neither "
    "its main colour nor its variables, so it won't look like the organization's other apps. "
    "Unless a different look was asked for, read that organization's guide `brand` "
    "(oto_guide op=read slug=brand scope=org), "
    "paste its style block after the page's own styles and draw from its variables "
    "(var(--brand-color), var(--brand-2), var(--brand-deep), var(--brand-font), "
    "var(--brand-mono)), with the logo, if the guide has one, inside "
    "<div class=\"mark\" id=\"brand-mark\"></div>.")


def _logo(corps: str) -> bool:
    """Le guide porte-t-il un logo dessinable (un `<svg>` et au moins une forme) ?"""
    m = _LOGO.search(corps)
    if m is None or len(m.group(1)) > _MAX_LOGO:
        return False
    balises = {b.group(1).lower() for b in _BALISE.finditer(m.group(1))}
    return "svg" in balises and bool(balises & _FORMES)


def _marque(corps: str) -> tuple[bool, Optional[str]]:
    """`(une marque est posée, sa couleur en minuscules ou None)` d'après le guide. Une
    marque peut n'avoir qu'une police, un en-tête ou un logo ; « — » vaut absent."""
    lignes = re.sub("\r\n?|[\u2028\u2029]", "\n", corps)

    def valeur(cle: str) -> Optional[str]:
        m = re.search(rf"^{cle}:[ \t]{{0,8}}(.{{0,200}})$", lignes, re.M)
        v = m.group(1).strip() if m else ""
        return v if v and v != "—" else None

    def couleur(cle: str) -> Optional[str]:
        v = valeur(cle)
        return v.lower() if v and _HEX.fullmatch(v) else None

    accent = couleur("accent")
    return bool(accent or couleur("hero") or valeur("font") or _logo(corps)), accent


def hors_marque(html: str, corps: str) -> bool:
    """`html` ne porte ni la couleur ni les variables de la marque que `corps` pose."""
    if VARIABLES in html:
        return False
    posee, accent = _marque(corps)
    return posee and not (accent and accent in html.lower())


def _guide(org_id: int) -> str:
    """Le corps du guide `brand` de CETTE org, vide s'il n'existe pas."""
    from .. import guide_store
    g = guide_store.read_guide_scoped(SLUG, scope="org", org_id=org_id)
    return (g or {}).get("body_md") or ""


def avertissements(org_id: Optional[int], html: Optional[str]) -> list[str]:
    """L'avertissement « hors marque », ou rien. `org_id` = l'org où vit l'APP."""
    if org_id is None or not html or VARIABLES in html:
        return []
    try:
        dehors = hors_marque(html, _guide(int(org_id)))
    except Exception:
        logger.warning("guide de marque illisible : app écrite sans ce jugement",
                       exc_info=True)
        return []
    return [_MESSAGE] if dehors else []
