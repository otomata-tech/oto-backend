"""Un refus de Graph n'est pas toujours un jeton : un compte sans boîte Exchange Online
répond 401 ou 404 selon le code, et un simple « reconnectez-vous » y fait tourner la
personne en rond."""
import pytest
from oto.tools.common.errors import UpstreamHTTPError

from oto_mcp.tools._microsoft_graph import upstream_message


def _err(status, body):
    return UpstreamHTTPError(status, body, service="microsoft")


@pytest.mark.parametrize("status,code", [
    (401, "OrganizationFromTenantGuidNotFound"),
    (404, "MailboxNotEnabledForRESTAPI"),
    (404, "MailboxNotSupportedForRESTAPI"),
])
def test_sans_boite_exchange_se_trie_par_code_quel_que_soit_le_statut(status, code):
    msg = upstream_message(_err(status, {"error": {"code": code, "message": "x"}}), "Outlook")
    assert "no Exchange Online mailbox" in msg and code in msg
    assert f"HTTP {status}" in msg


def test_401_d_un_jeton_garde_le_geste_de_reconnexion_et_nomme_le_code():
    msg = upstream_message(_err(401, {"error": {"code": "InvalidAuthenticationToken",
                                                "message": "expired"}}), "Outlook")
    assert "reconnect from your connectors" in msg
    assert "[InvalidAuthenticationToken]" in msg and "expired" in msg
    assert "mailbox" not in msg


def test_401_sans_corps_suggere_la_boite_absente():
    msg = upstream_message(_err(401, ""), "Outlook Calendar")
    assert "reconnect from your connectors" in msg and "Exchange Online" in msg


def test_401_hors_messagerie_ne_parle_pas_de_boite():
    msg = upstream_message(_err(401, ""), "SharePoint")
    assert "reconnect from your connectors" in msg and "Exchange" not in msg


def _retour(monkeypatch, motifs=None, **kw):
    from oto_mcp.auth import flow

    monkeypatch.setenv(flow._DEFAULT_RETURN_BASE_ENV, "https://app.example")
    if motifs is None:
        monkeypatch.delenv("OTO_DASHBOARD_LINK_PATHS", raising=False)
    else:
        monkeypatch.setenv("OTO_DASHBOARD_LINK_PATHS", motifs)
    return flow.connector_return_url("", "outlook", "connected", **kw)


_SUITE = "connector=outlook&connect=connected"


def test_retour_par_defaut_porte_l_org_dans_le_chemin(monkeypatch):
    assert _retour(monkeypatch, org=12) == f"https://app.example/o/12/connectors?{_SUITE}"
    assert _retour(monkeypatch) == f"https://app.example/connectors?{_SUITE}"


def test_retour_d_un_visiteur_inconnu_garde_l_org_en_query(monkeypatch):
    assert _retour(monkeypatch, org=12, org_in_path=False) == (
        f"https://app.example/connectors?orgId=12&{_SUITE}")


def test_retour_suit_le_motif_de_l_instance(monkeypatch):
    motifs = '{"connectors": "/org/{org}/connectors"}'
    assert _retour(monkeypatch, motifs, org=12) == (
        f"https://app.example/org/12/connectors?{_SUITE}")
    assert _retour(monkeypatch, motifs) == f"https://app.example/connectors?{_SUITE}"
    # A declared dashboard without an org route: nothing is prefixed.
    assert _retour(monkeypatch, '{"table": "/t/{id}"}', org=12) == (
        f"https://app.example/connectors?orgId=12&{_SUITE}")
