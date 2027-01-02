"""`apps_marque` — une page hors de la marque de l'org de l'app.

Est dans la marque une page qui porte la couleur `accent` (casse ignorée) ou
`var(--brand-` dans le HTML entier.
"""
import pytest

from oto_mcp import guide_store
from oto_mcp.capabilities import apps_marque as Q

GUIDE = """# Brand for apps

website: https://example.com
accent: #Ab12Cd
secondary: —
font: —
"""
LOGO = '```svg\n<svg viewBox="0 0 9 9"><path d="M0 0h9"/></svg>\n```'


@pytest.mark.parametrize("html, dehors", [
    ("<style>a{color:#333}</style>", True),
    ("<style>a{color:#AB12CD}</style>", False),
    ("<style>a{color:#ab12cd}</style>", False),
    ("<style>a{color:var(--brand-color)}</style>", False),
    ("<style>:root{--brand-color:#333}</style>", True),
    ("<style>a{color:VAR(--BRAND-color)}</style>", True),
])
def test_hors_marque(html, dehors):
    assert Q.hors_marque(html, GUIDE) is dehors


@pytest.mark.parametrize("guide, posee", [
    ("", False),
    ("accent: —\nfont: —\nhero: —", False),
    ("accent: red", False),
    ("secondary: #112233\nmono-font: Mono\nwebsite: https://example.com", False),
    ("Write `accent: #112233` in it.", False),
    ("accent: #112233", True),
    ("accent: #112233\r\nfont: —\r\n", True),
    ("hero: #112233", True),
    ("font: Inter", True),
    (LOGO, True),
    (LOGO.replace("path", "script"), False),
    ("```svg\n<svg><path " + 'a="b" ' * 60 + "</svg>\n```", False),
])
def test_ce_qui_pose_une_marque(guide, posee):
    assert Q.hors_marque("<p>x</p>", guide) is posee


def test_l_org_de_l_app_et_la_portee_org(monkeypatch):
    vus = []

    def lire(slug, **k):
        vus.append((slug, k))
        return {"body_md": GUIDE}
    monkeypatch.setattr(guide_store, "read_guide_scoped", lire)
    (w,) = Q.avertissements(42, "<p>x</p>")
    assert vus == [("brand", {"scope": "org", "org_id": 42})]
    for attendu in ("--brand-color", "--brand-2", "--brand-deep", "--brand-font",
                    "--brand-mono", "brand-mark", "slug=brand scope=org"):
        assert attendu in w
    assert "#ab12cd" not in w.lower()


def test_sans_guide_sans_html_sans_org(monkeypatch):
    monkeypatch.setattr(guide_store, "read_guide_scoped", lambda *a, **k: None)
    assert Q.avertissements(42, "<p>x</p>") == []
    monkeypatch.setattr(guide_store, "read_guide_scoped", lambda *a, **k: {"body_md": GUIDE})
    assert Q.avertissements(42, "") == Q.avertissements(42, None) == []
    assert Q.avertissements(None, "<p>x</p>") == []


def test_guide_illisible(monkeypatch):
    def casse(*a, **k):
        raise RuntimeError("base en panne")
    monkeypatch.setattr(guide_store, "read_guide_scoped", casse)
    assert Q.avertissements(42, "<p>x</p>") == []
