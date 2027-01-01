"""L'horloge du pont (`pont.HORLOGE`, 19/12/2026) : une recette-code lit l'heure d'un
fuseau (Europe/Paris par défaut) sans `tzdata` dans le bac à sable — servie par le
serveur, sans outil derrière, donc jamais citée comme un outil à donner à un agent."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from oto_mcp.recipes import outils_cites, pont


def test_l_hiver_et_l_ete_de_paris():
    hiver = pont.horloge({"at": "2026-01-15T12:00:00Z"})["result"]
    assert hiver["tz"] == "Europe/Paris" and hiver["time"] == "13:00:00"
    assert hiver["utc_offset"] == "+01:00" and hiver["dst"] is False
    ete = pont.horloge({"at": "2026-07-15T12:00:00Z"})["result"]
    assert ete["time"] == "14:00:00" and ete["utc_offset"] == "+02:00" and ete["dst"]


def test_le_changement_d_heure_et_le_jour_local():
    # 31/12 23:30 UTC = 01/01 00:30 à Paris : la DATE locale change.
    r = pont.horloge({"at": "2026-12-31T23:30:00+00:00"})["result"]
    assert r["date"] == "2027-01-01" and r["weekday"] == 5 and r["weekday_name"] == "friday"
    # Dernier dimanche de mars 2026 : 01:00 UTC = 03:00 heure d'été.
    assert pont.horloge({"at": "2026-03-29T01:00:00Z"})["result"]["time"] == "03:00:00"


def test_maintenant_epoch_et_autre_fuseau():
    fixe = datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)
    r = pont.horloge({}, maintenant=fixe)["result"]
    assert r["iso"] == "2026-12-19T19:00:00+01:00" and r["hour"] == 19
    ny = pont.horloge({"tz": "America/New_York", "at": fixe.timestamp()})["result"]
    assert ny["time"] == "13:00:00" and ny["utc_offset"] == "-05:00"
    # Sans décalage, `at` est lu en UTC.
    assert pont.horloge({"at": "2026-12-19T18:00:00"})["result"]["hour"] == 19


@pytest.mark.parametrize("arguments", [
    {"tz": "Europe/Atlantide"}, {"at": "hier"}, {"at": True}, {"zone": "UTC"},
])
def test_un_argument_illisible_est_un_refus_nomme(arguments):
    r = pont.horloge(arguments)
    assert r["ok"] is False and r["code"] == "invalid_call"


def test_le_pont_d_une_recette_sert_l_horloge_sans_outil():
    # Aucun serveur MCP : l'horloge ne résout aucun outil, n'en appelle aucun.
    appeler = pont.appeleur_de_recette(None, "sub-horloge", datastore=None, ecrire=False)
    r = asyncio.run(appeler("time_now", {"at": "2026-01-15T12:00:00Z"}))
    assert r["ok"] and r["result"]["time"] == "13:00:00"


def test_l_horloge_n_est_pas_un_outil_cite():
    corps = {"kind": "code", "entrypoint": "r:run", "sources": {"r.py": (
        "async def run(oto, params):\n"
        "    t = await oto.call('time_now', {})\n"
        "    await oto.call('fr_search', {'q': t['date']})\n")}}
    assert outils_cites.outils_cites(corps) == ["fr_search"]
    assert outils_cites.outils_inconditionnels(corps) == ["fr_search"]


@pytest.mark.parametrize("arguments", [
    {"at": "0001-01-01T00:00:00+14:00"}, {"at": "9999-12-31T23:59:59Z"},
    {"tz": "Pacific/Kiritimati", "at": "9999-12-31T20:00:00Z"}, {"at": 1e20},
    {"tz": "Europe"}, {"tz": "a" * 5000},
])
def test_une_date_ou_un_fuseau_aux_bornes_est_un_refus_nomme(arguments):
    r = pont.horloge(arguments)
    assert r["ok"] is False and r["code"] == "invalid_call"
