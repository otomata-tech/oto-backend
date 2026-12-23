"""La lecture de l'adresse, alignée sur la connexion (`egress.destination`).

L'hôte que juge un contrôle est celui que la connexion joint, ou l'adresse est refusée.
Aucun réseau : la résolution est une table, et l'ouverture de la socket s'arrête là.
"""
from __future__ import annotations

import pytest
import requests

from oto_mcp import egress, egress_transport, file_source as fs
from oto_mcp.connectors import api_session

PUBLIQUE = "93.184.216.34"
INTERNE = "10.0.0.7"

#: Lues d'une seule façon : l'adresse, puis l'hôte et le port de la connexion.
LISIBLES = [
    ("https://a.example/x", ("a.example", 443)),
    ("http://a.example/x", ("a.example", 80)),
    ("HTTPS://A.Example/x", ("a.example", 443)),
    ("  https://a.example/x\n", ("a.example", 443)),
    ("https://a.example:8443/x", ("a.example", 8443)),
    ("https://a.example:/x", ("a.example", 443)),
    ("https://a.example./", ("a.example.", 443)),
    ("https://a%2Eexample/", ("a.example", 443)),
    ("https://ex%61mple.org/", ("example.org", 443)),
    ("https://exämple.org/", ("xn--exmple-cua.org", 443)),
    ("https://faß.example/", ("xn--fa-hia.example", 443)),
    ("https://a.example/x@y", ("a.example", 443)),
    ("https://a.example?q=x@y", ("a.example", 443)),
    ("https://a.example#x@y", ("a.example", 443)),
    ("https://a.example/x\\y", ("a.example", 443)),
    ("https://127.1/", ("127.1", 443)),
    ("http://[::1]:8080/", ("::1", 8080)),
]

#: Refusées avant toute résolution : l'adresse, puis un mot du motif.
REFUSEES = [
    ("https://a.example\\b.example/", "barre oblique inverse"),
    ("https://a.example\\@b.example/", "barre oblique inverse"),
    ("https://a.example:443\\@b.example/", "barre oblique inverse"),
    ("https://a.example@b.example/", "identifiants"),
    ("https://u:p@a.example/", "identifiants"),
    ("https://@a.example/", "identifiants"),
    ("https://a.example;@b.example/", "identifiants"),
    ("https://a.exa\tmple/", "caractère de contrôle"),
    ("https://a.example\n.b.example/", "caractère de contrôle"),
    ("https://a.example/x\ry", "caractère de contrôle"),
    ("\x00https://a.example/", "caractère de contrôle"),
    ("https://a.example\x7f/", "caractère de contrôle"),
    ("https://a b.example/", "illisible"),
    ("https://a。example/", "illisible"),
    ("https://a.example:99999/", "illisible"),
    ("https://a.example:x/", "illisible"),
    ("https://[::1/", "illisible"),
    ("https:///a.example/", "sans hôte"),
    ("https:\\\\a.example/", "sans hôte"),
    ("ftp://a.example/", "http(s)"),
    ("", "http(s)"),
]


@pytest.fixture
def vus(monkeypatch):
    """Les `(hôte, port)` résolus, tous publics ; aucune socket ne s'ouvre."""
    lus = []
    monkeypatch.setattr(egress, "resolved_addresses",
                        lambda hote, port: lus.append((hote, port)) or {PUBLIQUE})

    def ouvrir(*a, **k):
        raise OSError("pas de réseau")
    monkeypatch.setattr(egress_transport, "_ouvrir", ouvrir)
    return lus


def _controler(url):
    egress.check_url(url, connector="api", field="base_url", titulaire=egress.AUCUN)


@pytest.mark.parametrize("url,attendu", LISIBLES)
def test_le_controle_et_la_connexion_lisent_le_meme_hote(vus, url, attendu):
    _controler(url)
    with egress_transport.session(connector="api", titulaire=egress.AUCUN) as s:
        with pytest.raises(requests.ConnectionError):
            s.get(url, timeout=1)
    assert vus == [attendu, attendu]


@pytest.mark.parametrize("url,motif", REFUSEES)
def test_une_adresse_qui_se_lit_de_deux_facons_est_refusee(vus, url, motif):
    with pytest.raises(egress.EgressRefused) as e:
        _controler(url)
    assert motif in str(e.value) and "`base_url`" in str(e.value)
    assert vus == []


def test_le_refus_ne_cite_pas_l_adresse(vus):
    with pytest.raises(egress.EgressRefused) as e:
        _controler("https://compte:secret-de-test@a.example/")
    assert "secret-de-test" not in str(e.value) and "a.example" not in str(e.value)


def test_l_instance_est_reconnue_sous_l_hote_de_la_connexion(vus, monkeypatch):
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://oto.example")
    with pytest.raises(egress.EgressRefused) as e:
        _controler("https://oto%2Eexample/")
    assert "oto lui-même" in str(e.value)
    assert vus == []


# ── la source `url` d'un fichier ─────────────────────────────────────────────

@pytest.mark.parametrize("url,attendu", [x for x in LISIBLES if x[0] == x[0].strip()])
def test_la_source_url_juge_l_hote_de_la_connexion(vus, url, attendu):
    fs._check_url(url)
    assert [hote for hote, _port in vus] == [attendu[0]]


@pytest.mark.parametrize("url,motif", [x for x in REFUSEES if x[0].startswith("https://")])
def test_la_source_url_refuse_les_memes_adresses(vus, url, motif):
    with pytest.raises(fs.FileSourceError) as e:
        fs.resolve({"kind": "url", "url": url})
    assert motif in str(e.value)
    assert vus == []


# ── le mode session d'`api` : l'exception nommée suit l'hôte de la carte ─────

@pytest.fixture
def garde(monkeypatch):
    """La garde d'une carte dont l'hôte est interne, sous exception de son org."""
    monkeypatch.setenv(egress.ALLOW_VAR, f"pont={INTERNE}:443@org:7")
    monkeypatch.setattr(egress, "resolved_addresses", lambda hote, port: {INTERNE})
    return lambda base: api_session.guard(base, titulaire=("org", "7"))


@pytest.mark.parametrize("base,saut", [
    ("https://carte.example", "https://carte.example/login"),
    ("https://Carte.example", "https://carte%2Eexample/login"),
    ("https://cärte.example", "https://xn--crte-loa.example/login"),
])
def test_un_saut_sur_l_hote_de_la_carte_garde_son_exception(garde, base, saut):
    garde(base)(saut)


@pytest.mark.parametrize("saut", [
    "https://autre.example/login",
    "https://autre.example\\@carte.example/login",
    "https://carte.example@autre.example/login",
    "https://carte.exa\tmple/login",
])
def test_un_saut_ailleurs_n_a_aucune_exception(garde, saut):
    with pytest.raises(egress.EgressRefused):
        garde("https://carte.example")(saut)


def test_une_carte_illisible_n_ouvre_pas_de_garde(garde):
    with pytest.raises(egress.EgressRefused):
        garde("https://carte.example@autre.example")
