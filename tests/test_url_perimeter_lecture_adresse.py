"""Le périmètre compare l'URL telle qu'elle sera demandée : l'hôte comme la connexion le
lit, le chemin une fois résolu. Aucun réseau."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
import requests
from requests.adapters import HTTPAdapter

from oto_mcp import egress, file_source as fs, url_perimeter as up
from oto_mcp.mcp_errors import McpError

PER = up.Perimeter(project_id=12, project_name="Campagne",
                   prefixes=(up.parse_prefix("exemple.com/in/"),))


@pytest.mark.parametrize("url", [
    "https://exemple.com/in/jane",
    "https://%65xemple.com/in/jane",
    "https://www%2Eexemple.com/in/jane",
    "https://exemple.com./in/jane",
    "https://EXEMPLE.com/IN/Jane",
    "https://compte@exemple.com/in/jane",
    "https://exemple.com:443/in/jane",
    "https://exemple.com:8443/in/jane",
    "https://exemple.com/./in/jane",
    "https://exemple.com/x/../in/jane",
    "https://exemple.com/x/%2E%2e/in/jane",
    "https://exemple.com/../in/jane",
    "https://exemple.com/x//../../in/jane",
    "https://exemple.com//in/jane",
    "exemple.com/x/../in/jane",
    "https://exemple.com/in;a/x", "https://exemple.com/in;/x", "https://exemple.com/in%3Ba/x",
    "https://exemple.com/x/..;/in/x", "https://exemple.com/x/..;a=1/in/x",
    "https://exemple.com/x/%2e%2e%3B/in/x", "https://exemple.com/;a/in/x",
    "https://exemple.com/x/.;/..;/in;b;c/x",
    "https://exemple.com/in%3Fa/x", "https://exemple.com/in%23a/x",
    "https://exemple.com/x/..%3Fa/in/x", "https://exemple.com/x/..%23a/in/x",
    "https://exemple.com/in%253Fa/x", "https://exemple.com/in%3F",
    "https://exemple.com/in/x%3F/../../public", "https://exemple.com/in/x%2523/../../public",
    "https://exemple.com/%2569n/x", "https://exemple.com/%252569n/x",
    "https://exemple.com/x/%252e%252e/in/x", "https://exemple.com/in%253Ba/x",
    "https://exemple.com/%25252525" + "69n/x",
    "https://exemple.com/in%2Fx", "https://exemple.com/x%2F..%2Fin/x",
    "https://exemple.com/x%252F..%252Fin/x", "https://exemple.com/x\\..\\in\\x",
    "https://exemple.com/x%5C..%5Cin/x", "https://exemple.com/x//../in/jane",
    "https://exemple.com//x//../../in/jane",
    "https://exemple.com/in/x/..;/..;/public", "https://exemple.com/in/%252e%252e/public",
    "https://exemple.com/in/x%2F..%2F..%2Fpublic", "https://exemple.com/in//../public",
])
def test_une_url_du_perimetre_est_reconnue(url):
    assert PER.match(url) is PER.prefixes[0]
    with pytest.raises(McpError, match="relève du motif"):
        up.refuse_if_excluded(url, PER)
    assert up.filter_results({"r": [{"url": url}]}, PER)["r"] == []


@pytest.mark.parametrize("url", [
    "https://crête.example/in/jane", "https://CRÊTE.example/in/jane",
    "https://xn--crte-hpa.example/in/jane", "https://XN--CRTE-HPA.example./x/../in/jane"])
def test_un_hote_accentue_et_sa_forme_xn_sont_le_meme(url):
    per = up.Perimeter(1, "Campagne", (up.parse_prefix("xn--crte-hpa.example/in/"),))
    assert per.match(url) is per.prefixes[0]


@pytest.mark.parametrize("url", [
    "https://exemple.com/in/../entreprise/x",
    "https://exemple.com/inbox",
    "https://exemple.com/?suite=/in/",
    "https://autre.example/@exemple.com/in/jane",
    "https://exemple.com.autre.example/in/jane",
    "exemple.com/entreprise", "https://exemple.com", "https://exemple.com/",
    "https://exemple.com/article;jsessionid=12AB?x=1", "https://exemple.com/a;in/x",
    "https://exemple.com/entreprise;v=1/in/x", "https://exemple.com/x%3By",
    "https://exemple.com/100%25-coton", "https://exemple.com/promo-50%",
    "https://exemple.com/promo-50%/in", "https://exemple.com/a%2525b",
    "https://exemple.com/caf%C3%A9/men%C3%BC", "https://exemple.com/café/menü",
    "https://exemple.com/%E9t%E9", "https://exemple.com/a%20b+c", "https://exemple.com/ín/x",
    "https://exemple.com/wiki/AC%2FDC", "https://exemple.com/x/in%2Fy",
    "https://exemple.com/recherche%3Fq=/in/",
    "https://exemple.com/faq/pourquoi%3F", "https://exemple.com/c%23/in/x",
    "https://exemple.com/quoi%3F/in/x", "https://exemple.com/a%3Fb%23c;d",
    "https://exemple.com/%3Fa%23b", "https://exemple.com/a//in/x",
    "https://exemple.com/x/../entreprise;a/..;/y",
])
def test_une_url_hors_du_perimetre_passe(url):
    assert PER.match(url) is None
    up.refuse_if_excluded(url, PER)
    up.refuse_if_any_excluded([url], PER)


@pytest.mark.parametrize("url", [
    "https://exemple.com\\in\\jane", "https://exem\tple.com/i\nn/jane",
    "https://ｅxemple.com/in/jane", "https://exemple.com:x/in/jane", "https://[::1/in/",
    "https://autre.example\\@exemple.com/in/jane", "https://exemple.com@autre.example/x",
    "https://cr%C3%AAte.example/in/jane"])
def test_une_url_illisible_est_refusee_sous_un_perimetre(url):
    for refuser in (lambda per: up.refuse_if_excluded(url, per),
                    lambda per: up.refuse_if_any_excluded(["https://ok.example/", url], per)):
        with pytest.raises(McpError, match="ne se lit pas d'une seule façon"):
            refuser(PER)
        refuser(None)          # sans périmètre, rien ne change


@pytest.mark.parametrize("url", ["https://[::1/in/", "https:///in/x", "", None])
def test_un_resultat_a_l_url_illisible_reste(url):
    assert PER.match(url) is None
    recu = up.filter_results({"results": [{"url": url}]}, PER)
    assert recu["results"] == [{"url": url}]


@pytest.mark.parametrize("url", [
    "https://exemple.com/x/../in/jane", "https://exemple.com/x/%2e%2e/in/jane",
    "https://exemple.com/%69n/jane", "https://%65xemple.com/./in/jane"])
def test_la_lecture_suit_ce_que_requests_envoie(url):
    envoyee = requests.Request("GET", url).prepare().url
    assert "/in/jane" in envoyee and PER.match(url) is PER.match(envoyee) is not None


def _encode(texte, fois):
    for _ in range(fois):
        texte = texte.replace("%", "%25")
    return texte


@pytest.mark.parametrize("hote", ["exemple.com", "autre.example"])
def test_un_chemin_encode_trop_de_fois_est_refuse_sous_un_perimetre(hote):
    admis = f"https://{hote}/" + _encode("%79/x", up.MAX_DECODAGES - 1)
    trop = f"https://{hote}/" + _encode("%79/x", up.MAX_DECODAGES)
    up.refuse_if_excluded(admis, PER)
    up.refuse_if_any_excluded([admis], PER)
    for refuser in (lambda per: up.refuse_if_excluded(trop, per),
                    lambda per: up.refuse_if_any_excluded([admis, trop], per)):
        with pytest.raises(McpError, match="encodé trop de fois.*forme simple"):
            refuser(PER)
        refuser(None)          # sans périmètre, rien ne change


@pytest.mark.parametrize("chemin, issue", [
    ("%" + "25" * 100_000, "encodé trop de fois"), ("%25" * 60_000, None),
    ("a%2F" * 50_000, None), ("a;b/" * 50_000 + "../" * 50_000 + "in/x", "relève du motif")],
    ids=["encodé-sans-fin", "pourcents", "séparateurs", "paramètres"])
def test_une_adresse_tres_longue_se_compare_sans_attendre(monkeypatch, chemin, issue):
    passes, lire = [], up.unquote
    monkeypatch.setattr(up, "unquote", lambda s: passes.append(len(s)) or lire(s))
    per = up.Perimeter(1, "Campagne", PER.prefixes + tuple(
        up.parse_prefix(f"exemple.com/p{i}/") for i in range(up.MAX_PREFIXES - 1)))
    passes.clear()
    url, debut = f"https://exemple.com/{chemin}", time.process_time()
    if issue:
        with pytest.raises(McpError, match=issue):
            up.refuse_if_excluded(url, per)
    else:
        up.refuse_if_excluded(url, per)
    assert time.process_time() - debut < 2
    # Deux comparaisons au plus, dix décodages au plus chacune, quel que soit le nombre de motifs.
    assert sum(passes) <= 2 * 10 * len(url)


def test_un_resultat_incomparable_est_ecarte_sur_un_hote_exclu():
    trop = _encode("%79/x", up.MAX_DECODAGES)
    recu = up.filter_results({"r": [{"url": f"https://exemple.com/{trop}"},
                                    {"url": f"https://autre.example/{trop}"}]}, PER)
    assert [x["url"] for x in recu["r"]] == [f"https://autre.example/{trop}"]
    assert recu["excluded_by_perimeter"]["prefixes"] == {"exemple.com/in/": 1}


def test_un_motif_qui_porte_un_point_virgule_exclut_toujours():
    per = up.Perimeter(1, "Campagne", (up.parse_prefix("exemple.com/in;a/"),))
    for chemin in ("in;a/x", "in%3Ba/x", "in%253Ba/x"):
        assert per.match(f"https://exemple.com/{chemin}")
    assert not per.match("https://exemple.com/in/x")


@pytest.mark.parametrize("url", ["https://depart.example/a;b/..;/100%25/%2541",
                                 "https://depart.example/x%2Fy;z"])
def test_l_url_part_telle_qu_elle_est_donnee(monkeypatch, url):
    envois = []

    def envoyer(self, demande, **k):
        envois.append(demande.url)
        raise requests.ConnectionError("stop")
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    monkeypatch.setattr(egress, "resolved_addresses", lambda h, p: {"93.184.216.34"})
    monkeypatch.setattr(fs, "_assert_public_host", lambda h: None)
    monkeypatch.setattr(up, "perimeter_of_call", lambda: PER)
    with pytest.raises((fs.FileSourceError, requests.ConnectionError)):
        fs.resolve({"kind": "url", "url": url})
    assert envois == [url]


@pytest.mark.parametrize("suite", ["https://exemple.com/in/jane", "https://exemple.com/in;a/x",
                                   "https://%65xemple.com/x/../in/jane"])
def test_un_fichier_par_url_ne_suit_pas_une_redirection_vers_le_perimetre(monkeypatch, suite):
    envois = []

    def envoyer(self, demande, **k):
        envois.append(demande.url)
        r = requests.Response()
        r.status_code, r.url, r.request = 302, demande.url, demande
        r.headers["Location"] = suite
        r.raw = SimpleNamespace(close=lambda: None, release_conn=lambda: None,
                                _original_response=None)
        r._content = b""
        return r
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    monkeypatch.setattr(egress, "resolved_addresses", lambda h, p: {"93.184.216.34"})
    monkeypatch.setattr(fs, "_assert_public_host", lambda h: None)
    monkeypatch.setattr(up, "perimeter_of_call", lambda: PER)
    with pytest.raises(McpError):
        fs.resolve({"kind": "url", "url": "https://depart.example/f"}, follow_redirects=True)
    assert envois == ["https://depart.example/f"]
