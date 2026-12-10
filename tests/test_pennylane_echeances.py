"""`pennylane_invoice` passe les échéances et leurs moyens de paiement.

Sans `installments`, Pennylane crée une échéance unique sans moyen de paiement : le PDF
n'a pas de bouton « payer ». Le client d'oto-core (Pennylane 2.3.0) les accepte à la
création (une LISTE) et à la modification (un OBJET `{create, update, delete}`) ; l'outil
les transmet tels quels, et un refus de Pennylane remonte, jamais un repli.
"""
import asyncio
import inspect
from unittest.mock import MagicMock

import pytest
from oto_mcp.mcp_errors import McpError

_ECHEANCES = [{"deadline": "2026-11-05", "amount": "1440.00",
               "payment_methods": ["credit_card", "e_transfer"]}]
_LIGNES = [{"label": "Workshop", "quantity": 1, "unit": "day",
            "raw_currency_unit_price": "1200.00", "vat_rate": "FR_200"}]


def _tool(name: str):
    from fastmcp import FastMCP
    from oto_mcp.tools import pennylane as P

    m = FastMCP("t")
    P.register(m)
    return asyncio.run(m.get_tool(name))


@pytest.fixture
def client(monkeypatch):
    import oto.tools.pennylane as pkg

    inst = MagicMock()
    monkeypatch.setattr(pkg, "PennylaneClient", lambda **kw: inst)
    monkeypatch.setattr("oto_mcp.access.resolve_api_key", lambda *a, **k: ("k", False))
    return inst


def _creer(**extra):
    return _tool("pennylane_invoice").fn(
        op="create", customer_id=3001, date="2026-10-06", deadline="2026-11-05",
        lines=_LIGNES, **extra)


def test_le_client_de_la_lib_accepte_les_echeances():
    """L'épingle d'oto-core porte bien le paramètre que l'outil transmet."""
    from oto.tools.pennylane import PennylaneClient

    assert "installments" in inspect.signature(PennylaneClient.create_customer_invoice).parameters


def test_create_transmet_les_echeances(client):
    _creer(installments=_ECHEANCES)
    kwargs = client.create_customer_invoice.call_args.kwargs
    assert kwargs["installments"] == _ECHEANCES
    assert kwargs["draft"] is True


def test_create_sans_echeances_ne_les_invente_pas(client):
    _creer()
    assert "installments" not in client.create_customer_invoice.call_args.kwargs


def test_create_refuse_un_objet(client):
    with pytest.raises(McpError, match="installments is a LIST"):
        _creer(installments={"create": _ECHEANCES})
    client.create_customer_invoice.assert_not_called()


def test_update_transmet_l_objet_d_echeances(client):
    maj = {"update": [{"id": 61, "payment_methods": ["credit_card", "e_transfer"]}]}
    _tool("pennylane_invoice").fn(op="update", invoice_id=5001, installments=maj,
                                  fields={"label": "x"})
    client.update_invoice.assert_called_once_with(5001, label="x", installments=maj)


def test_update_refuse_une_liste(client):
    with pytest.raises(McpError, match="installments is an OBJECT"):
        _tool("pennylane_invoice").fn(op="update", invoice_id=5001, installments=_ECHEANCES)
    client.update_invoice.assert_not_called()


def test_update_refuse_les_echeances_en_double(client):
    with pytest.raises(McpError, match="installments given twice"):
        _tool("pennylane_invoice").fn(op="update", invoice_id=5001,
                                      installments={"delete": [{"id": 1}]},
                                      fields={"installments": {"delete": [{"id": 2}]}})
    client.update_invoice.assert_not_called()


@pytest.mark.parametrize("op", ["credit_note", "finalize", "get"])
def test_les_autres_ops_refusent_les_echeances(client, op):
    with pytest.raises(McpError, match=f"op='{op}' does not take installments"):
        _tool("pennylane_invoice").fn(op=op, invoice_id=5001, customer_id=3001,
                                      date="2026-10-06", deadline="2026-11-05",
                                      lines=_LIGNES, installments=_ECHEANCES)
    client.create_credit_note.assert_not_called()
    client.finalize_invoice.assert_not_called()


def test_un_refus_de_pennylane_remonte(client):
    """Une somme d'échéances fausse : Pennylane refuse, l'outil le dit."""
    from oto.tools.common.errors import UpstreamHTTPError

    client.create_customer_invoice.side_effect = UpstreamHTTPError(
        422, "installments amounts must equal the total", service="pennylane")
    with pytest.raises(McpError, match="installments amounts must equal the total"):
        _creer(installments=[{"deadline": "2026-11-05", "amount": "1.00"}])


def test_la_description_servie_montre_le_bouton_payer():
    t = _tool("pennylane_invoice")
    assert "installments" in t.parameters["properties"]
    assert '"payment_methods": ["credit_card", "e_transfer"]' in t.description
