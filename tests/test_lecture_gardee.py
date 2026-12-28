"""Une adresse rendue par un fournisseur se lit par le client sortant gardé.

`egress_transport.telecharger` tient les règles ; les fichiers de Slack et les résultats
de Phantombuster s'en servent. Aucun accès réseau : les réponses sont posées sur
l'adaptateur gardé, ou la connexion s'arrête à la garde.
"""
from __future__ import annotations

import asyncio
import io
import re

import pytest
import requests
from fastmcp import FastMCP
from urllib3.util import connection as urllib3_connexion

from oto_mcp import egress, egress_transport
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import phantombuster, slack

HOTES = frozenset({"files.slack.com"})
FICHIER = "https://files.slack.com/files-pri/T1-F1/download/note.txt"


class _Reseau:
    """Les réponses par URL, et ce qui est parti : `(url, Authorization)`."""

    def __init__(self):
        self.reponses, self.parties = {}, []

    def pose(self, url, corps=b"", statut=200, **entetes):
        self.reponses[url] = (statut, corps, entetes)

    def send(self, adaptateur, demande, **kw):
        self.parties.append((demande.url, demande.headers.get("Authorization")))
        statut, corps, entetes = self.reponses[demande.url]
        r = requests.Response()
        r.status_code, r.url, r.request = statut, demande.url, demande
        r.headers.update({k.replace("_", "-"): v for k, v in entetes.items()})
        r.encoding = requests.utils.get_encoding_from_headers(r.headers)
        r.raw = corps if hasattr(corps, "read") else io.BytesIO(corps)
        return r


@pytest.fixture
def reseau(monkeypatch):
    faux = _Reseau()
    monkeypatch.setattr(egress_transport.AdaptateurEpingle, "send",
                        lambda self, demande, **kw: faux.send(self, demande, **kw))
    return faux


@pytest.fixture
def adresse_interne(monkeypatch):
    """Tout nom résout sur une adresse interne ; ouvrir une socket est un échec. Une
    exception nommée de la plateforme couvre l'adresse : elle ne sert pas ici."""
    monkeypatch.setenv(egress.ALLOW_VAR, "pont=10.0.0.7:443")
    monkeypatch.setattr(egress, "resolved_addresses", lambda hote, port: {"10.0.0.7"})
    monkeypatch.setattr(urllib3_connexion, "create_connection",
                        lambda *a, **k: pytest.fail(f"une socket a été ouverte : {a!r}"))


def _lire(url, plafond=1024, **kw):
    return egress_transport.telecharger(url, connector="x", field="lien",
                                        plafond=plafond, **kw)


# ── la règle ─────────────────────────────────────────────────────────────────

def test_le_corps_est_rendu_et_le_jeton_part_vers_l_hote_admis(reseau):
    reseau.pose(FICHIER, b"bonjour")
    corps, _ = _lire(FICHIER, jeton="j", hotes=HOTES)
    assert corps == b"bonjour" and reseau.parties == [(FICHIER, "Bearer j")]


@pytest.mark.parametrize("url", [
    "http://files.slack.com/f",
    "https://files.slack.com.exemple.test/f",
    "https://exemple.test/files.slack.com",
    "https://autre.files.slack.com/f",
    "https://files.slack.com@exemple.test/f",
    "https://exemple.test\\@files.slack.com/f",
    "https://files.slack.com:8443/f",
    "https://slack.com/f",
])
def test_une_adresse_hors_de_la_liste_exacte_ne_part_pas(reseau, url):
    with pytest.raises(egress_transport.LectureRefusee):
        _lire(url, jeton="j", hotes=HOTES)
    assert reseau.parties == []


@pytest.mark.parametrize("cible", ["https://exemple.test/f", "http://files.slack.com/f",
                                   "//exemple.test/f"])
def test_une_redirection_hors_de_la_liste_n_est_pas_suivie(reseau, cible):
    reseau.pose(FICHIER, statut=302, Location=cible)
    with pytest.raises(egress_transport.LectureRefusee):
        _lire(FICHIER, jeton="j", hotes=HOTES)
    assert [u for u, _ in reseau.parties] == [FICHIER]


def test_une_redirection_vers_le_meme_hote_est_suivie(reseau):
    reseau.pose(FICHIER, statut=302, Location="/files-pri/autre")
    reseau.pose("https://files.slack.com/files-pri/autre", b"ok")
    assert _lire(FICHIER, jeton="j", hotes=HOTES)[0] == b"ok"


def test_les_redirections_sont_bornees(reseau):
    reseau.pose(FICHIER, statut=302, Location=FICHIER)
    with pytest.raises(egress_transport.LectureRefusee, match="redirects"):
        _lire(FICHIER)
    assert len(reseau.parties) == egress_transport.MAX_SAUTS + 1


def test_un_jeton_exige_sa_liste_d_hotes(reseau):
    with pytest.raises(TypeError):
        _lire(FICHIER, jeton="j")
    assert reseau.parties == []


def test_la_lecture_s_arrete_au_plafond(reseau):
    class _SansFin(io.RawIOBase):
        lus = 0

        def read(self, n=-1):
            self.lus += n
            assert self.lus < 10 * 1024 * 1024, "la lecture continue au-delà du plafond"
            return b"x" * n

    reseau.pose(FICHIER, _SansFin())
    with pytest.raises(egress_transport.LectureRefusee, match="over 1 MB"):
        _lire(FICHIER, plafond=1024 * 1024)


def test_une_adresse_interne_est_refusee_exception_nommee_comprise(adresse_interne):
    with pytest.raises(egress.EgressRefused, match="réseau privé"):
        _lire("https://interne.exemple.test/f")


# ── Slack ────────────────────────────────────────────────────────────────────

def _outil(module, nom):
    m = FastMCP("t")
    module.register(m)
    return asyncio.run(m.get_tool(nom)).fn


@pytest.fixture
def slack_fichier(monkeypatch):
    """`(telecharge, meta, appels)` : l'outil, ce que `files.info` rend, ses appels."""
    from oto.tools.slack.client import SlackClient

    class _RC:
        fields = {"bot_token": "xoxb-1", "user_token": None}
        key, is_platform = None, False

    meta, appels = {}, []

    def _request(self, methode, point, **kw):
        appels.append(point)
        return {"ok": True, "file": meta}

    monkeypatch.setattr(slack.access, "resolve_credential", lambda *a, **k: _RC())
    monkeypatch.setattr(slack, "_partage", lambda rc: False)
    monkeypatch.setattr(slack.access, "current_user_sub_or_raise", lambda: "sub-1")
    monkeypatch.setattr(SlackClient, "_request", _request)
    return _outil(slack, "slack_download_file"), meta, appels


@pytest.mark.parametrize("champ", ["url_private_download", "url_private"])
def test_slack_un_fichier_heberge_est_rendu(reseau, slack_fichier, champ):
    telecharge, meta, _ = slack_fichier
    meta.update({champ: FICHIER, "name": "note.txt", "mimetype": "text/plain"})
    reseau.pose(FICHIER, b"bonjour")
    out = telecharge(file_id="F1")
    assert (out["filename"], out["content"]) == ("note.txt", "bonjour")
    assert reseau.parties == [(FICHIER, "Bearer xoxb-1")]


@pytest.mark.parametrize("marque", [{"is_external": True, "external_type": "gdrive"},
                                    {"mode": "external"}])
def test_slack_un_fichier_externe_est_refuse_sans_requete(reseau, slack_fichier, marque):
    telecharge, meta, _ = slack_fichier
    meta.update({"url_private": FICHIER, **marque})
    with pytest.raises(McpError, match="not stored by Slack"):
        telecharge(file_id="F1")
    assert reseau.parties == []


@pytest.mark.parametrize("cible, dit, tait", [
    ("https://acme.slack.com/?redir=%2Ffiles-pri%2FT1-F1", "`files:read`", "redir=|acme"),
    ("https://slack.com/signin?x=SIGNATURE", "`files:read`", "SIGNATURE"),
    ("https://slack-files.com/files-pri-safe/x?c=SIGNATURE",
     "on slack-files.com, not followed. Open the file in Slack (`permalink`", "files:read|SIGNATURE|acme"),
    ("https://files-origin.slack.com/x?s=SIGNATURE", "on files-origin.slack.com, not followed", "files:read|SIGNATURE"),
    ("https://slack.com.exemple.test/signin?redir=x", "on slack.com.exemple.test, not followed", "files:read|redir"),
])
def test_slack_une_redirection_n_est_pas_suivie_et_se_dit(reseau, slack_fichier, cible, dit, tait):
    """Un droit manquant ne se dit que vers la page de connexion ; sinon, l'hôte seul."""
    telecharge, meta, _ = slack_fichier
    meta.update({"url_private": FICHIER, "permalink": "https://acme.slack.com/files/U1/F1/a"})
    reseau.pose(FICHIER, statut=302, Location=cible)
    with pytest.raises(McpError) as refus:
        telecharge(file_id="F1")
    assert dit in str(refus.value) and not re.search(tait, str(refus.value))
    assert [adresse for adresse, _ in reseau.parties] == [FICHIER]


@pytest.mark.parametrize("taille, parties", [(100 * 1024 * 1024 + 1, []), (None, [(FICHIER, "Bearer xoxb-1")])])
def test_slack_un_fichier_trop_gros_dit_ou_il_est(monkeypatch, reseau, slack_fichier, taille, parties):
    """Refusé sur la taille que Slack annonce, sans requête ; sinon pendant la lecture."""
    telecharge, meta, _ = slack_fichier
    meta.update({"url_private": FICHIER, "name": "film.mp4", "permalink": "https://acme.slack.com/files/U1/F1/film.mp4"})
    if taille:
        meta["size"] = taille
    else:
        monkeypatch.setattr(slack, "_FICHIER_MAX_OCTETS", 2)
    reseau.pose(FICHIER, b"trop")
    with pytest.raises(McpError, match='"film.mp4".*`permalink`') as refus:
        telecharge(file_id="F1")
    assert "acme" not in str(refus.value)
    assert reseau.parties == parties


def test_slack_les_espaces_autour_de_l_identifiant_tombent(monkeypatch, reseau, slack_fichier):
    from oto.tools.slack.client import SlackClient
    telecharge, meta, _ = slack_fichier
    meta.update({"url_private": FICHIER, "mimetype": "text/plain", "size": 100 * 1024 * 1024})
    demandes = []
    monkeypatch.setattr(SlackClient, "file_info", lambda self, i: demandes.append(i) or {"file": meta})
    reseau.pose(FICHIER, b"x")
    assert telecharge(file_id=" F1\n")["content"] == "x"
    assert demandes == ["F1"]


@pytest.mark.parametrize("champ", ["url_private_download", "url_private"])
def test_slack_l_adresse_est_verifiee_quel_que_soit_son_champ(reseau, slack_fichier, champ):
    telecharge, meta, _ = slack_fichier
    meta[champ] = "https://exemple.test/f"
    with pytest.raises(McpError, match="on exemple.test, not followed"):
        telecharge(file_id="F1")
    assert reseau.parties == []


def test_slack_sans_adresse_le_refus_le_dit(reseau, slack_fichier):
    with pytest.raises(McpError, match="no download address"):
        slack_fichier[0](file_id="F1")


def test_slack_passe_par_la_garde_d_adresse(adresse_interne, slack_fichier):
    telecharge, meta, _ = slack_fichier
    meta["url_private"] = FICHIER
    with pytest.raises(McpError, match="réseau privé"):
        telecharge(file_id="F1")


def test_slack_verifie_le_compte_avant_tout_appel(monkeypatch, reseau, slack_fichier):
    telecharge, _, appels = slack_fichier

    def sans_compte():
        raise PermissionError("aucun compte")

    monkeypatch.setattr(slack.access, "current_user_sub_or_raise", sans_compte)
    with pytest.raises(PermissionError):
        telecharge(file_id="F1")
    assert appels == [] and reseau.parties == []


# ── Phantombuster ────────────────────────────────────────────────────────────

OUTILS = [("phantombuster_container_results", "resultUrl", "results", None),
          ("phantombuster_container_output", "outputUrl", "output", "")]


@pytest.fixture
def container(monkeypatch):
    from oto.tools.phantombuster.client import PhantombusterClient
    corps: dict = {}
    monkeypatch.setattr(phantombuster.access, "resolve_api_key", lambda c: ("k", False))
    monkeypatch.setattr(PhantombusterClient, "get_container", lambda self, i: corps)
    return corps


@pytest.mark.parametrize("outil,champ,cle,_vide", OUTILS)
def test_phantombuster_lit_le_lien_rendu(reseau, container, outil, champ, cle, _vide):
    container[champ] = "https://stockage.exemple.test/r"
    reseau.pose(container[champ], '["é"]'.encode())
    attendu = ["é"] if cle == "results" else '["é"]'
    assert _outil(phantombuster, outil)(container_id="1") == {cle: attendu}
    assert reseau.parties == [(container[champ], None)]


@pytest.mark.parametrize("outil,_champ,cle,vide", OUTILS)
def test_phantombuster_sans_lien_rend_vide(reseau, container, outil, _champ, cle, vide):
    assert _outil(phantombuster, outil)(container_id="1") == {cle: vide}


@pytest.mark.parametrize("outil,champ,_cle,_vide", OUTILS)
def test_phantombuster_passe_par_la_garde_d_adresse(adresse_interne, container, outil,
                                                    champ, _cle, _vide):
    container[champ] = "https://interne.exemple.test/r"
    with pytest.raises(McpError, match="réseau privé"):
        _outil(phantombuster, outil)(container_id="1")
