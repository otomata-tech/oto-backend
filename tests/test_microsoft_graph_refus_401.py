"""Un 401 de Graph n'est pas toujours un jeton : un compte sans boîte Exchange Online
(annuaire sans Microsoft 365 avec messagerie) répond 401 aussi, et « reconnectez-vous »
y fait tourner la personne en rond (14/12/2026)."""
from oto.tools.common.errors import UpstreamHTTPError

from oto_mcp.tools._microsoft_graph import upstream_message


def _err(status, body):
    return UpstreamHTTPError(status, body, service="microsoft")


def test_401_sans_boite_exchange_ne_dit_pas_de_se_reconnecter():
    msg = upstream_message(_err(401, {"error": {
        "code": "OrganizationFromTenantGuidNotFound",
        "message": "The tenant for tenant guid 'x' does not exist."}}), "Outlook")
    assert "no Exchange Online mailbox" in msg
    assert "OrganizationFromTenantGuidNotFound" in msg
    assert "Reconnecting will not help" in msg


def test_401_d_un_jeton_garde_le_geste_de_reconnexion_et_nomme_le_code():
    msg = upstream_message(_err(401, {"error": {"code": "InvalidAuthenticationToken",
                                                "message": "expired"}}), "Outlook")
    assert "reconnect from your connectors" in msg
    assert "[InvalidAuthenticationToken]" in msg and "expired" in msg


def test_401_sans_corps_suggere_la_boite_absente():
    msg = upstream_message(_err(401, ""), "Outlook Calendar")
    assert "reconnect from your connectors" in msg and "Exchange Online" in msg


def test_401_hors_messagerie_ne_parle_pas_de_boite():
    msg = upstream_message(_err(401, ""), "SharePoint")
    assert "reconnect from your connectors" in msg and "Exchange" not in msg


def test_retour_par_defaut_porte_l_org_en_tete_de_query(monkeypatch):
    from oto_mcp.auth import flow

    monkeypatch.setenv(flow._DEFAULT_RETURN_BASE_ENV, "https://app.example")
    assert flow.connector_return_url("", "outlook", "admin_approved", org=646) == (
        "https://app.example/connectors?orgId=646&connector=outlook&connect=admin_approved")
    assert flow.connector_return_url("", "outlook", "connected") == (
        "https://app.example/connectors?connector=outlook&connect=connected")
