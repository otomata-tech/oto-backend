"""Les comptes orphelins de la clé plateforme unipile : le travail `unipile-orphelins` (#2211).

Un compte créé sur la clé plateforme et jamais rattaché n'a aucune ligne
`unipile_accounts` : rien ne le supprimait, il se payait indéfiniment. Le travail le
supprime une fois passé le délai où une liaison reste possible, jamais avant la borne de
mise en service, et seulement drapeau ouvert. Ni base ni HTTP réel : l'instance unipile
et les lignes sont simulées.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from oto_mcp import maintenance as M
from oto_mcp.capabilities import unipile_seats as us

BORNE = "2026-12-01"


class FauxUnipile:
    """L'instance de la clé plateforme : ce qu'elle liste, ce qu'on y supprime."""
    dsn = "api.unipile.test"

    def __init__(self, comptes: list[dict]):
        self.comptes = comptes
        self.supprimes: list[str] = []

    def list_accounts(self):
        return list(self.comptes)

    def delete_account(self, account_id):
        self.supprimes.append(account_id)


def _compte(aid: str, cree_il_y_a: timedelta | None = None, *,
            cree_le: datetime | None = None) -> dict:
    quand = cree_le or (datetime.now(timezone.utc) - cree_il_y_a)
    return {"id": aid, "provider": "LINKEDIN",
            "created_at": quand.isoformat().replace("+00:00", "Z")}


def _ligne(aid: str, *, disconnected_at=None) -> dict:
    return {"account_id": aid, "provider": "LINKEDIN", "sub": "u-titulaire",
            "org_id": 7, "disconnected_at": disconnected_at, "platform_seat": True}


@pytest.fixture()
def banc(monkeypatch):
    """Drapeau ouvert, clé exclusive, borne posée ; chaque test dit ce que l'instance liste et rattache."""
    monkeypatch.setenv("OTO_UNIPILE_ORPHELINS", "1")
    monkeypatch.setenv("OTO_UNIPILE_CLE_EXCLUSIVE", "1")
    monkeypatch.setenv("OTO_UNIPILE_ORPHELINS_DEPUIS", BORNE)

    def poser(comptes: list[dict], lignes: list[dict] | None = None) -> FauxUnipile:
        instance = FauxUnipile(comptes)
        monkeypatch.setattr(us, "_platform_client", lambda: instance)
        monkeypatch.setattr(us.db, "unipile_account_owners",
                            lambda include_disconnected=False: list(lignes or []))
        # Un orphelin n'a aucun binding : rien à délier, donc aucune écriture en base.
        monkeypatch.setattr(us.db, "clear_unipile_account", lambda *a, **kw: pytest.fail(
            "un orphelin n'a aucun binding à délier"))
        return instance
    return poser


def test_l_orphelin_recent_est_epargne(banc):
    """Moins d'1 h (plus la marge) : une demande de liaison vivante peut encore le prendre."""
    instance = banc([_compte("acc_recent", timedelta(minutes=30)),
                     _compte("acc_dans_la_marge", timedelta(hours=1, minutes=2))])
    out = M.unipile_orphelins()
    assert instance.supprimes == [] and out["supprimes"] == []
    assert out["recents"] == 2 and out["orphelins"] == 2


def test_l_orphelin_ancien_est_supprime(banc, caplog):
    instance = banc([_compte("acc_vieux", timedelta(hours=3))])
    with caplog.at_level("INFO", logger="oto_mcp.maintenance"):
        out = M.unipile_orphelins()
    assert instance.supprimes == ["acc_vieux"]
    assert out["supprimes"] == ["acc_vieux"] and out["a_blanc"] is False
    assert out["echecs"] == 0
    assert any("acc_vieux SUPPRIMÉ" in r.getMessage() for r in caplog.records)


def test_l_orphelin_ancien_est_seulement_journalise_a_blanc(banc, caplog):
    instance = banc([_compte("acc_vieux", timedelta(hours=3))])
    with caplog.at_level("INFO", logger="oto_mcp.maintenance"):
        out = M.unipile_orphelins(dry_run=True)
    assert instance.supprimes == []
    assert out["a_blanc"] is True and out["supprimes"] == ["acc_vieux"]
    assert any("supprimerait acc_vieux" in r.getMessage() for r in caplog.records)


def test_un_compte_rattache_n_est_jamais_touche(banc):
    """En service ou déconnecté côté oto : une ligne le nomme, ce n'est pas un orphelin."""
    instance = banc(
        [_compte("acc_en_service", timedelta(days=30)),
         _compte("acc_deconnecte", timedelta(days=30))],
        [_ligne("acc_en_service"),
         _ligne("acc_deconnecte", disconnected_at="2026-12-05 10:00:00")])
    out = M.unipile_orphelins()
    assert instance.supprimes == [] and out["supprimes"] == []
    assert out["orphelins"] == 0


def test_un_compte_anterieur_a_la_borne_n_est_jamais_touche(banc):
    borne = datetime.fromisoformat(BORNE).replace(tzinfo=timezone.utc)
    instance = banc([_compte("acc_ancien", cree_le=borne - timedelta(seconds=1)),
                     _compte("acc_apres", cree_le=borne + timedelta(hours=1))])
    out = M.unipile_orphelins()
    assert instance.supprimes == ["acc_apres"]
    assert out["anterieurs_a_la_borne"] == 1


def test_une_date_illisible_epargne_le_compte(banc):
    instance = banc([{"id": "acc_sans_date", "provider": "LINKEDIN"},
                     {"id": "acc_illisible", "provider": "LINKEDIN", "created_at": "hier"}])
    out = M.unipile_orphelins()
    assert instance.supprimes == [] and out["date_illisible"] == 2


def test_drapeau_ferme_le_travail_ne_supprime_rien(banc, monkeypatch):
    instance = banc([_compte("acc_vieux", timedelta(hours=3))])
    monkeypatch.delenv("OTO_UNIPILE_ORPHELINS")
    out = M.unipile_orphelins()
    assert instance.supprimes == []
    assert out["actif"] is False and out["a_blanc"] is True
    assert "OTO_UNIPILE_ORPHELINS" in out["note"]


@pytest.mark.parametrize("valeur", [None, "", "0"])
def test_une_cle_partagee_ne_supprime_rien(banc, monkeypatch, valeur):
    """Le compte d'un autre produit sur la même clé n'a aucune ligne ici : drapeau ouvert
    ou non, il n'est jamais supprimé tant que la clé n'est pas déclarée exclusive."""
    instance = banc([_compte("acc_autre_produit", timedelta(hours=3))])
    if valeur is None:
        monkeypatch.delenv("OTO_UNIPILE_CLE_EXCLUSIVE")
    else:
        monkeypatch.setenv("OTO_UNIPILE_CLE_EXCLUSIVE", valeur)
    out = M.unipile_orphelins()
    assert instance.supprimes == []
    assert (out["actif"], out["cle_exclusive"], out["a_blanc"]) == (True, False, True)
    assert "OTO_UNIPILE_CLE_EXCLUSIVE" in out["note"]


@pytest.mark.parametrize("valeur", [None, "", "  ", "pas-une-date"])
def test_une_borne_absente_ou_illisible_leve(banc, monkeypatch, valeur):
    instance = banc([_compte("acc_vieux", timedelta(hours=3))])
    if valeur is None:
        monkeypatch.delenv("OTO_UNIPILE_ORPHELINS_DEPUIS")
    else:
        monkeypatch.setenv("OTO_UNIPILE_ORPHELINS_DEPUIS", valeur)
    with pytest.raises(ValueError, match="OTO_UNIPILE_ORPHELINS_DEPUIS"):
        M.unipile_orphelins()
    assert instance.supprimes == []


def test_une_suppression_ratee_n_arrete_pas_les_autres(banc):
    instance = banc([_compte("acc_refuse", timedelta(hours=3)),
                     _compte("acc_ok", timedelta(hours=3))])

    def supprimer(account_id):
        if account_id == "acc_refuse":
            raise RuntimeError("unipile indisponible")
        instance.supprimes.append(account_id)
    instance.delete_account = supprimer
    out = M.unipile_orphelins()
    assert out["supprimes"] == ["acc_ok"] and out["echecs"] == 1


def test_sans_cle_plateforme_rien_a_faire(monkeypatch):
    monkeypatch.setattr(us, "_platform_client", lambda: None)
    monkeypatch.delenv("OTO_UNIPILE_ORPHELINS_DEPUIS", raising=False)
    assert M.unipile_orphelins()["configured"] is False


def test_le_travail_est_dans_le_timer_quotidien():
    assert M._TRAVAUX["unipile-orphelins"] is M.unipile_orphelins
    assert "unipile-orphelins" in M._ALL
    assert "unipile-orphelins" not in M._ACTES
