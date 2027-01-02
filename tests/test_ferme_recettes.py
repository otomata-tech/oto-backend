"""La ferme de recettes : l'agent (`ferme_recettes/agent.py`) et le mode distant du
serveur (`functions/distant.py`), bout à bout, SANS Deno — un faux `deno` parle le
protocole des harnais (tâche en première ligne, lignes préfixées du nonce)."""
from __future__ import annotations

import asyncio
import datetime
import ipaddress
import json
import logging
import os
import pathlib
import ssl
import stat
import sys
import textwrap
import time

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

# La racine du dépôt n'est pas dans `sys.path` en CI (pytest lancé par son binaire) :
# sans cette ligne, `ferme_recettes` ne s'importe que si un test passé avant, dans la
# même part, l'y a mise — le fichier lancé seul échouait à la collecte.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from ferme_recettes import agent as agent_mod  # noqa: E402
from oto_mcp.functions import distant, executor, places, pont  # noqa: E402

SECRET = "s" * 40

# Le faux `deno` : le dernier argument est le script lancé (`sandbox.ts` = aller simple,
# `sandbox_pont.ts` = pont). Ce que fait le « code » se lit dans `job.input.fake`.
FAUX_DENO = textwrap.dedent(f"""\
    #!{sys.executable}
    import json, sys, time
    pont = sys.argv[-1].endswith("sandbox_pont.ts")
    tache = json.loads(sys.stdin.readline())
    nonce, job = tache["nonce"], tache["job"]
    fake = (job.get("input") or {{}}).get("fake", "echo")
    def dire(obj):
        sys.stdout.write(nonce + json.dumps(obj) + "\\n"); sys.stdout.flush()
    if fake == "sleep":
        time.sleep(30)
    if not pont:
        sys.stdin.read()
        dire({{"ok": True, "sortie": {{"ok": True, "result": {{"wheels": tache["wheels"]}}}}}})
        sys.exit(0)
    resultat = None
    if fake == "call":
        dire({{"type": "call", "id": 1, "tool": "outil_test", "args": {{"a": 1}}}})
        resultat = json.loads(sys.stdin.readline())
    dire({{"type": "done", "ok": True, "sortie": {{"ok": True, "result": resultat}},
           "journal": "fini"}})
    """)


def _cle():
    return ec.generate_private_key(ec.SECP256R1())


def _certificat(nom, cle, emetteur=None, cle_emetteur=None, *, ca=False, ip=None):
    maintenant = datetime.datetime.now(datetime.timezone.utc)
    sujet = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nom)])
    b = (x509.CertificateBuilder().subject_name(sujet)
         .issuer_name(emetteur.subject if emetteur else sujet)
         .public_key(cle.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(maintenant - datetime.timedelta(minutes=1))
         .not_valid_after(maintenant + datetime.timedelta(hours=1))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if ip:
        b = b.add_extension(x509.SubjectAlternativeName(
            [x509.IPAddress(ipaddress.ip_address(ip))]), critical=False)
    if not ca:
        b = b.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
            (cle_emetteur or cle).public_key()), critical=False)
    else:
        b = b.add_extension(x509.SubjectKeyIdentifier.from_public_key(cle.public_key()),
                            critical=False).add_extension(
            x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                          content_commitment=False, key_encipherment=False,
                          data_encipherment=False, key_agreement=False,
                          encipher_only=False, decipher_only=False), critical=True)
    return b.sign(cle_emetteur or cle, hashes.SHA256())


def _ecrire(dossier, nom, cert, cle):
    (dossier / f"{nom}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (dossier / f"{nom}.key").write_bytes(cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    return str(dossier / f"{nom}.pem"), str(dossier / f"{nom}.key")


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    """Une autorité, le certificat de la ferme (127.0.0.1), celui du serveur, et un
    intrus signé par une AUTRE autorité."""
    d = tmp_path_factory.mktemp("pki")
    cle_ca = _cle()
    ca = _certificat("ca-ferme", cle_ca, ca=True)
    _ecrire(d, "ca", ca, cle_ca)
    cle_f, cle_s = _cle(), _cle()
    ferme = _ecrire(d, "ferme", _certificat("ferme", cle_f, ca, cle_ca, ip="127.0.0.1"), cle_f)
    serveur = _ecrire(d, "serveur", _certificat("serveur", cle_s, ca, cle_ca), cle_s)
    cle_x, cle_i = _cle(), _cle()
    autre_ca = _certificat("autre-ca", cle_x, ca=True)
    intrus = _ecrire(d, "intrus", _certificat("intrus", cle_i, autre_ca, cle_x,
                                              ip="127.0.0.1"), cle_i)
    return {"ca": str(d / "ca.pem"), "ferme": ferme, "serveur": serveur, "intrus": intrus}


def _tls_serveur(monkeypatch, pki, cote="serveur"):
    """Les réglages TLS du SERVEUR oto (son certificat client, l'autorité de la ferme)."""
    monkeypatch.setenv(distant.ENV_TLS_CA, pki["ca"])
    monkeypatch.setenv(distant.ENV_TLS_CERT, pki[cote][0])
    monkeypatch.setenv(distant.ENV_TLS_KEY, pki[cote][1])
    distant.contexte_tls.cache_clear()


@pytest.fixture(autouse=True)
def caches_neufs(monkeypatch):
    for env in (distant.ENV_ATTENTE,):
        monkeypatch.delenv(env, raising=False)
    distant.contexte_tls.cache_clear()
    distant.attente_ferme_s.cache_clear()
    monkeypatch.setattr(distant, "_empreinte_differente_depuis", None)
    yield
    distant.contexte_tls.cache_clear()
    distant.attente_ferme_s.cache_clear()


@pytest.fixture
def bac(tmp_path, monkeypatch, pki):
    racine = tmp_path / "bac"
    (racine / "wheels").mkdir(parents=True)
    pyo = racine / executor._PYODIDE_REL
    pyo.mkdir(parents=True)
    (pyo / "pyodide.mjs").write_text("")
    deno = racine / "deno"
    deno.write_text(FAUX_DENO)
    deno.chmod(deno.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("OTO_FUNCTIONS_SANDBOX_DIR", str(racine))
    monkeypatch.setenv("OTO_FUNCTIONS_ISOLATION", "direct")
    monkeypatch.setenv("OTO_FUNCTIONS_ATTENTE_MAX_S", "0")
    places.plafond.cache_clear()
    places.attente_max_s.cache_clear()
    _tls_serveur(monkeypatch, pki)
    return racine


async def _demarrer(monkeypatch, *, places_n=2, attente_s=0.3, duree_max_s=60.0,
                    secret=SECRET, pki_=None, connexions=32, cote_ferme="ferme"):
    pki_ = pki_ or _PKI
    reglages = agent_mod.Reglages(hote="127.0.0.1", port=0, secret=secret,
                                  places=places_n, attente_s=attente_s,
                                  duree_max_s=duree_max_s, tls_cert=pki_[cote_ferme][0],
                                  tls_key=pki_[cote_ferme][1], tls_ca=pki_["ca"],
                                  connexions=connexions)
    agent = agent_mod.Agent(reglages)
    serveur = await asyncio.start_server(agent.servir, "127.0.0.1", 0,
                                         limit=agent_mod.MAX_ENTETE,
                                         ssl=reglages.contexte_tls())
    port = serveur.sockets[0].getsockname()[1]
    monkeypatch.setenv("OTO_FUNCTIONS_FERME", f"127.0.0.1:{port}")
    monkeypatch.setenv("OTO_FUNCTIONS_FERME_SECRET", SECRET)
    return agent, serveur


_PKI: dict = {}


@pytest.fixture(autouse=True)
def _pki_partagee(pki):
    _PKI.update(pki)


async def _appeler(outil, arguments):
    return {"ok": True, "result": {"vu": outil, "arguments": arguments}}


def test_mode_local_par_defaut(monkeypatch):
    monkeypatch.delenv("OTO_FUNCTIONS_FERME", raising=False)
    assert distant.actif() is False


def test_pont_bout_a_bout_par_la_ferme(bac, monkeypatch):
    async def scenario():
        agent, serveur = await _demarrer(monkeypatch)
        async with serveur:
            rendu = await pont.executer_avec_pont(
                sources={"r.py": "x"}, entrypoint="r:run", appeler=_appeler, sub="u1",
                entree={"fake": "call"})
        return rendu, agent
    rendu, agent = asyncio.run(scenario())
    assert rendu["ok"] is True
    # L'appel d'outil est remonté au SERVEUR (son `appeler`), pas servi par la ferme.
    assert rendu["result"]["result"] == {"vu": "outil_test", "arguments": {"a": 1}}
    assert rendu["calls"] == 1
    assert agent.en_cours == 0


def test_aller_simple_par_la_ferme(bac, monkeypatch):
    async def demarrer():
        return await _demarrer(monkeypatch)

    boucle = asyncio.new_event_loop()
    agent, serveur = boucle.run_until_complete(demarrer())
    import threading
    fil = threading.Thread(target=boucle.run_forever, daemon=True)
    fil.start()
    try:
        rendu = executor.executer(sources={"f.py": "x"}, entrypoint="f:run",
                                  requirements=[], mode="run", sub="u1", entree={})
    finally:
        boucle.call_soon_threadsafe(boucle.stop)
        fil.join(5)
    assert rendu["ok"] is True
    # Les chemins des roues sont ceux de la BOX (aucune demandée ici).
    assert rendu["result"] == {"wheels": []}


def test_secret_refuse(bac, monkeypatch):
    async def scenario():
        _, serveur = await _demarrer(monkeypatch)
        monkeypatch.setenv("OTO_FUNCTIONS_FERME_SECRET", "x" * 40)
        async with serveur:
            # Une configuration, pas une saturation : 503, pas 429 (revue #2020, point 2).
            with pytest.raises(distant.FermeIndisponible, match="sandbox_unavailable"):
                await distant.ouvrir(script="pont", requirements=[], duree_max_s=5,
                                     empreinte=executor.empreinte(), limite=1024)
    asyncio.run(scenario())


def test_empreinte_differente_refusee_et_rejouable(bac, monkeypatch):
    async def scenario():
        _, serveur = await _demarrer(monkeypatch)
        async with serveur:
            with pytest.raises(places.BacASableOccupe) as e:
                await distant.ouvrir(script="pont", requirements=[], duree_max_s=5,
                                     empreinte="autre", limite=1024)
        return e.value
    refus = asyncio.run(scenario())
    assert refus.retry_after == distant.ATTENTE_EMPREINTE_S
    assert "another sandbox version" in str(refus)


def test_une_empreinte_durablement_differente_rend_503(bac, monkeypatch):
    """Au-delà de `TOLERANCE_EMPREINTE_S`, ce n'est plus un déploiement : 503."""
    monkeypatch.setattr(distant, "_empreinte_differente_depuis",
                        time.monotonic() - distant.TOLERANCE_EMPREINTE_S - 1)

    async def scenario():
        _, serveur = await _demarrer(monkeypatch)
        async with serveur:
            with pytest.raises(distant.FermeIndisponible):
                await distant.ouvrir(script="pont", requirements=[], duree_max_s=5,
                                     empreinte="autre", limite=1024)
            # Un succès remet la tolérance à zéro.
            ouverture = await distant.ouvrir(script="pont", requirements=[],
                                             duree_max_s=5,
                                             empreinte=executor.empreinte(), limite=1024)
            ouverture.proc.kill()
            await ouverture.proc.wait()
    asyncio.run(scenario())
    assert distant._empreinte_differente_depuis is None


def test_dependance_hors_liste_blanche_refusee(bac, monkeypatch):
    async def scenario():
        _, serveur = await _demarrer(monkeypatch)
        async with serveur:
            with pytest.raises(ValueError):
                await pont.executer_avec_pont(sources={"r.py": "x"}, entrypoint="r:run",
                                              appeler=_appeler, sub="u1",
                                              requirements=("inconnue",))
    asyncio.run(scenario())


def test_ferme_pleine_rend_busy_avec_retry_after(bac, monkeypatch):
    async def scenario():
        agent, serveur = await _demarrer(monkeypatch, places_n=1, attente_s=0.2)
        async with serveur:
            premiere = await distant.ouvrir(script="pont", requirements=[],
                                            duree_max_s=30,
                                            empreinte=executor.empreinte(), limite=1024)
            premiere.proc.stdin.write(json.dumps(
                {"nonce": "n", "job": {"input": {"fake": "sleep"}}, "wheels": []}).encode()
                + b"\n")
            await premiere.proc.stdin.drain()
            debut = time.monotonic()
            with pytest.raises(places.BacASableOccupe) as e:
                await distant.ouvrir(script="pont", requirements=[], duree_max_s=5,
                                     empreinte=executor.empreinte(), limite=1024)
            attendu = time.monotonic() - debut
            premiere.proc.kill()
            await premiere.proc.wait()
            for _ in range(50):
                if agent.en_cours == 0:
                    break
                await asyncio.sleep(0.1)
            return e.value, attendu, agent
    refus, attendu, agent = asyncio.run(scenario())
    assert refus.retry_after >= 1
    assert attendu >= 0.15            # la demande a attendu son tour avant le refus
    assert agent.en_cours == 0        # la coupure a tué le processus et rendu la place


def test_place_liberee_va_au_premier_en_attente():
    async def scenario():
        p = agent_mod.Places(1)
        premier = await p.prendre(10, 1)
        ordre = []

        async def demande(nom):
            jeton = await p.prendre(10, 2)
            ordre.append(nom)
            p.rendre(jeton)

        a = asyncio.ensure_future(demande("a"))
        await asyncio.sleep(0.05)
        b = asyncio.ensure_future(demande("b"))
        await asyncio.sleep(0.05)
        p.rendre(premier)
        await asyncio.gather(a, b)
        return ordre
    assert asyncio.run(scenario()) == ["a", "b"]


def test_depart_en_attente_ne_garde_aucune_place():
    async def scenario():
        p = agent_mod.Places(1)
        premier = await p.prendre(10, 1)
        attente = asyncio.ensure_future(p.prendre(10, 5))
        await asyncio.sleep(0.05)
        attente.cancel()
        with pytest.raises(asyncio.CancelledError):
            await attente
        p.rendre(premier)
        return p
    p = asyncio.run(scenario())
    assert p.echeances == {} and not p.attente


def test_duree_depassee_tue_le_processus(bac, monkeypatch):
    async def scenario():
        agent, serveur = await _demarrer(monkeypatch, duree_max_s=1.0)
        monkeypatch.setattr(agent_mod, "MARGE_S", 0.5)
        async with serveur:
            ouverture = await distant.ouvrir(script="pont", requirements=[],
                                             duree_max_s=30,
                                             empreinte=executor.empreinte(), limite=1024)
            ouverture.proc.stdin.write(json.dumps(
                {"nonce": "n", "job": {"input": {"fake": "sleep"}}, "wheels": []}).encode()
                + b"\n")
            await ouverture.proc.stdin.drain()
            debut = time.monotonic()
            code = await asyncio.wait_for(ouverture.proc.wait(), 10)
            return code, time.monotonic() - debut, agent
    code, duree, agent = asyncio.run(scenario())
    assert code != 0
    assert duree < 5                 # tué à SA durée (1 s + marge), pas aux 30 s du code
    assert agent.en_cours == 0


def test_ferme_injoignable_rend_503(monkeypatch, pki):
    monkeypatch.setenv("OTO_FUNCTIONS_FERME", "127.0.0.1:1")
    monkeypatch.setenv("OTO_FUNCTIONS_FERME_SECRET", SECRET)
    _tls_serveur(monkeypatch, pki)

    async def scenario():
        with pytest.raises(distant.FermeIndisponible, match="unreachable"):
            await distant.ouvrir(script="pont", requirements=[], duree_max_s=5,
                                 empreinte="x", limite=1024)
    asyncio.run(scenario())


def test_le_pont_sert_une_ferme_indisponible_en_bac_absent(bac, monkeypatch):
    """La capacité la sert 503 `sandbox_unavailable` (`BacASableAbsent`), pas 429."""
    monkeypatch.setenv("OTO_FUNCTIONS_FERME", "127.0.0.1:1")

    async def scenario():
        with pytest.raises(executor.BacASableAbsent):
            await pont.executer_avec_pont(sources={"r.py": "x"}, entrypoint="r:run",
                                          appeler=_appeler, sub="u1")
    asyncio.run(scenario())
    assert places.en_cours() == 0


# ── TLS mutuel (revue #2020, point 1) ──────────────────────────────────────────


def test_une_ferme_au_certificat_d_une_autre_autorite_est_refusee(bac, monkeypatch):
    async def scenario():
        _, serveur = await _demarrer(monkeypatch, cote_ferme="intrus")
        async with serveur:
            with pytest.raises(distant.FermeIndisponible, match="TLS"):
                await distant.ouvrir(script="pont", requirements=[], duree_max_s=5,
                                     empreinte=executor.empreinte(), limite=1024)
    asyncio.run(scenario())


def test_un_client_sans_certificat_de_l_autorite_n_obtient_rien(bac, monkeypatch, pki):
    """Le secret ne suffit pas : un client au certificat d'une autre autorité est coupé
    à la poignée de main, avant d'avoir pu présenter quoi que ce soit."""
    _tls_serveur(monkeypatch, pki, cote="intrus")

    async def scenario():
        agent, serveur = await _demarrer(monkeypatch)
        async with serveur:
            with pytest.raises(distant.FermeIndisponible):
                await distant.ouvrir(script="pont", requirements=[], duree_max_s=5,
                                     empreinte=executor.empreinte(), limite=1024)
        return agent
    assert asyncio.run(scenario()).en_cours == 0


def test_en_clair_l_agent_ne_repond_pas(bac, monkeypatch):
    async def scenario():
        agent, serveur = await _demarrer(monkeypatch)
        port = serveur.sockets[0].getsockname()[1]
        async with serveur:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write((json.dumps({"secret": SECRET}) + "\n").encode())
            await writer.drain()
            reponse = await asyncio.wait_for(reader.read(), 5)
            writer.close()
        return reponse
    assert b"ok" not in asyncio.run(scenario())


# ── Démarrage : une ferme mal déclarée refuse de démarrer (revue #2020, point 3) ──


@pytest.mark.parametrize("reglage", ["adresse", "secret", "tls", "attente"])
def test_une_ferme_mal_declaree_refuse_de_demarrer(monkeypatch, pki, reglage):
    monkeypatch.setenv("OTO_FUNCTIONS_FERME", "10.0.0.5:8790")
    monkeypatch.setenv("OTO_FUNCTIONS_FERME_SECRET", SECRET)
    _tls_serveur(monkeypatch, pki)
    places.verifier_configuration()          # bien déclarée : rien à redire
    if reglage == "adresse":
        monkeypatch.setenv("OTO_FUNCTIONS_FERME", "10.0.0.5")
    elif reglage == "secret":
        monkeypatch.setenv("OTO_FUNCTIONS_FERME_SECRET", "court")
    elif reglage == "tls":
        monkeypatch.delenv(distant.ENV_TLS_CA)
        distant.contexte_tls.cache_clear()
    else:
        monkeypatch.setenv(distant.ENV_ATTENTE, "-1")
        distant.attente_ferme_s.cache_clear()
    with pytest.raises(places.ReglageInvalide):
        places.verifier_configuration()


def test_sans_ferme_rien_n_est_exige(monkeypatch):
    monkeypatch.delenv("OTO_FUNCTIONS_FERME", raising=False)
    places.verifier_configuration()
    assert distant.attente_ouverture_s() == 0


# ── Les bornes comptent l'attente de la ferme (revue #2020, point 4) ─────────────


def test_les_bornes_comptent_l_ouverture_sur_la_ferme(monkeypatch, pki):
    from oto_mcp.capabilities import recipes as cap_recettes
    corps = {"limits": {"max_seconds": 10}}
    budget = pont.Budget(delai_s=10)
    monkeypatch.delenv("OTO_FUNCTIONS_FERME", raising=False)
    sans = (cap_recettes._borne_s(corps), pont.duree_max_s(budget))
    monkeypatch.setenv("OTO_FUNCTIONS_FERME", "10.0.0.5:8790")
    monkeypatch.setenv(distant.ENV_ATTENTE, "20")
    distant.attente_ferme_s.cache_clear()
    avec = (cap_recettes._borne_s(corps), pont.duree_max_s(budget))
    attendu = 20 + 2 * distant.CONNEXION_S
    assert avec[0] - sans[0] == attendu and avec[1] - sans[1] == attendu


def test_l_agent_n_attend_pas_plus_que_le_serveur(bac, monkeypatch):
    """L'en-tête dit `attente_max_s` : l'agent refuse `busy` à cette borne-là."""
    monkeypatch.setenv(distant.ENV_ATTENTE, "0.2")
    distant.attente_ferme_s.cache_clear()

    async def scenario():
        agent, serveur = await _demarrer(monkeypatch, places_n=1, attente_s=30)
        async with serveur:
            premiere = await distant.ouvrir(script="pont", requirements=[],
                                            duree_max_s=30,
                                            empreinte=executor.empreinte(), limite=1024)
            debut = time.monotonic()
            with pytest.raises(places.BacASableOccupe, match="full"):
                await distant.ouvrir(script="pont", requirements=[], duree_max_s=5,
                                     empreinte=executor.empreinte(), limite=1024)
            attendu = time.monotonic() - debut
            premiere.proc.kill()
            await premiere.proc.wait()
            return attendu
    assert asyncio.run(scenario()) < 3


# ── Annulation, contre-pression, en-tête, connexions (revue #2020, points 5 et 6) ──


def test_une_annulation_pendant_l_ouverture_ferme_la_connexion(bac, monkeypatch):
    async def scenario():
        agent, serveur = await _demarrer(monkeypatch, places_n=1, attente_s=30)
        monkeypatch.setenv(distant.ENV_ATTENTE, "30")
        distant.attente_ferme_s.cache_clear()
        async with serveur:
            premiere = await distant.ouvrir(script="pont", requirements=[],
                                            duree_max_s=30,
                                            empreinte=executor.empreinte(), limite=1024)
            attente = asyncio.ensure_future(distant.ouvrir(
                script="pont", requirements=[], duree_max_s=5,
                empreinte=executor.empreinte(), limite=1024))
            for _ in range(100):
                if agent.places.attente:
                    break
                await asyncio.sleep(0.02)
            assert agent.places.attente, "la seconde demande n'attend pas chez l'agent"
            attente.cancel()
            with pytest.raises(asyncio.CancelledError):
                await attente
            # La connexion fermée, l'agent sort sa demande de la file.
            for _ in range(100):
                if not agent.places.attente and agent.connexions == 1:
                    break
                await asyncio.sleep(0.02)
            assert not agent.places.attente and agent.connexions == 1
            premiere.proc.kill()
            await premiere.proc.wait()
    asyncio.run(scenario())


def test_la_lecture_de_la_ferme_suit_son_lecteur():
    """Une sortie que personne ne lit ne s'accumule pas en mémoire : la lecture de la
    connexion s'arrête au-delà de 2 × la limite du lecteur (`_Vanne`)."""
    limite = 64 * 1024
    bloc = b"z" * 32 * 1024

    async def scenario():
        async def inonder(reader, writer):
            try:
                for _ in range(400):                  # 12,5 Mo, si on lisait tout
                    writer.write(distant.TRAME.pack(b"o", len(bloc)) + bloc)
                    await writer.drain()
            except (ConnectionError, OSError):
                pass

        serveur = await asyncio.start_server(inonder, "127.0.0.1", 0)
        port = serveur.sockets[0].getsockname()[1]
        async with serveur:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            proc = distant.ProcessusDistant(reader, writer, limite)
            await asyncio.sleep(0.5)
            tenu = len(proc.stdout._buffer)
            assert not proc._vannes[0].ouverte.is_set()
            lu = await proc.stdout.read(10 * limite)   # le lecteur avance : ça repart
            await asyncio.sleep(0.1)
            proc.kill()
            await proc.wait()
            return tenu, len(lu)
    tenu, lu = asyncio.run(scenario())
    assert tenu <= 2 * limite + len(bloc)
    assert lu > 0


def test_une_trame_trop_longue_coupe_la_connexion():
    """Une ferme (compromise) qui annonce une trame plus longue que ce que l'agent envoie
    ne fait rien lire de plus : la connexion est coupée, le processus tenu pour mort."""
    async def scenario():
        async def mentir(reader, writer):
            writer.write(distant.TRAME.pack(b"o", distant.TRAME_MAX + 1))
            await writer.drain()
            await asyncio.sleep(1)
            writer.close()

        serveur = await asyncio.start_server(mentir, "127.0.0.1", 0)
        port = serveur.sockets[0].getsockname()[1]
        async with serveur:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            proc = distant.ProcessusDistant(reader, writer, 64 * 1024)
            code = await asyncio.wait_for(proc.wait(), 0.5)
            return code, writer.is_closing(), await proc.stdout.read()
    code, coupee, lu = asyncio.run(scenario())
    assert code == -1 and coupee and lu == b""
    assert agent_mod._BLOC == distant.TRAME_MAX


def test_l_agent_refuse_de_demarrer_en_mode_direct(monkeypatch, pki):
    monkeypatch.setenv("FERME_RECETTES_SECRET", SECRET)
    monkeypatch.setenv("FERME_RECETTES_HOTE", "10.0.0.5")
    monkeypatch.setenv("FERME_RECETTES_TLS_CERT", pki["ferme"][0])
    monkeypatch.setenv("FERME_RECETTES_TLS_KEY", pki["ferme"][1])
    monkeypatch.setenv("FERME_RECETTES_TLS_CA", pki["ca"])
    monkeypatch.setenv("OTO_FUNCTIONS_ISOLATION", "direct")
    with pytest.raises(SystemExit, match="direct"):
        agent_mod.Reglages.depuis_env()
    monkeypatch.setenv("OTO_FUNCTIONS_ISOLATION", "bwrap")
    assert agent_mod.Reglages.depuis_env().hote == "10.0.0.5"


def test_un_en_tete_trop_long_est_refuse_avant_le_secret(bac, monkeypatch, pki):
    async def scenario():
        agent, serveur = await _demarrer(monkeypatch)
        port = serveur.sockets[0].getsockname()[1]
        async with serveur:
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", port, ssl=distant.contexte_tls(), server_hostname="127.0.0.1")
            writer.write(b"{" + b" " * (agent_mod.MAX_ENTETE * 2) + b"}\n")
            await writer.drain()
            reponse = await asyncio.wait_for(reader.read(), 5)
            writer.close()
            return reponse, agent
    reponse, agent = asyncio.run(scenario())
    assert reponse == b"" and agent.connexions == 0


def test_l_agent_borne_ses_connexions(bac, monkeypatch):
    async def scenario():
        agent, serveur = await _demarrer(monkeypatch, connexions=1, places_n=1)
        async with serveur:
            premiere = await distant.ouvrir(script="pont", requirements=[],
                                            duree_max_s=30,
                                            empreinte=executor.empreinte(), limite=1024)
            with pytest.raises(distant.FermeIndisponible):
                await distant.ouvrir(script="pont", requirements=[], duree_max_s=5,
                                     empreinte=executor.empreinte(), limite=1024)
            premiere.proc.kill()
            await premiere.proc.wait()
    asyncio.run(scenario())


def test_l_empreinte_couvre_le_protocole_de_la_ferme(monkeypatch):
    lus = []
    vrai = type(executor._ICI).read_bytes

    def lire(chemin):
        lus.append(chemin.name)
        return vrai(chemin)

    monkeypatch.setattr(type(executor._ICI), "read_bytes", lire)
    executor.empreinte()
    assert {"distant.py", "agent.py"} <= set(lus)


def test_l_agent_refuse_de_demarrer_sans_secret_ni_adresse_ni_tls(monkeypatch, pki):
    monkeypatch.delenv("FERME_RECETTES_SECRET", raising=False)
    with pytest.raises(SystemExit):
        agent_mod.Reglages.depuis_env()
    monkeypatch.setenv("FERME_RECETTES_SECRET", SECRET)
    monkeypatch.delenv("FERME_RECETTES_HOTE", raising=False)
    with pytest.raises(SystemExit):
        agent_mod.Reglages.depuis_env()
    monkeypatch.setenv("FERME_RECETTES_HOTE", "10.0.0.5")
    for nom in ("FERME_RECETTES_TLS_CERT", "FERME_RECETTES_TLS_KEY", "FERME_RECETTES_TLS_CA"):
        monkeypatch.delenv(nom, raising=False)
    with pytest.raises(SystemExit, match="TLS"):
        agent_mod.Reglages.depuis_env()
    monkeypatch.setenv("FERME_RECETTES_TLS_CERT", pki["ferme"][0])
    monkeypatch.setenv("FERME_RECETTES_TLS_KEY", pki["ferme"][1])
    monkeypatch.setenv("FERME_RECETTES_TLS_CA", pki["ca"])
    monkeypatch.setenv("OTO_FUNCTIONS_ISOLATION", "bwrap")   # `direct` refusé à part
    assert agent_mod.Reglages.depuis_env().tls_ca == pki["ca"]


# ── la mesure de l'attente d'une place CHEZ la ferme (pont, 22/12/2026) ────────

def _mesures_ferme(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.getMessage().startswith("sandbox_place_wait") and "where=farm" in r.getMessage()]


def test_une_ouverture_sans_attente_n_ecrit_rien(bac, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=places.logger.name)

    async def scenario():
        _, serveur = await _demarrer(monkeypatch)
        async with serveur:
            return await pont.executer_avec_pont(
                sources={"r.py": "x"}, entrypoint="r:run", appeler=_appeler, sub="u1",
                entree={"fake": "call"}, org_id=9001)
    assert asyncio.run(scenario())["ok"] is True
    assert _mesures_ferme(caplog) == []


def test_la_ferme_pleine_ecrit_un_refus_mesure(bac, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=places.logger.name)

    async def scenario():
        agent, serveur = await _demarrer(monkeypatch, places_n=1, attente_s=0.2)
        async with serveur:
            premiere = await distant.ouvrir(script="pont", requirements=[],
                                            duree_max_s=30,
                                            empreinte=executor.empreinte(), limite=1024)
            premiere.proc.stdin.write(json.dumps(
                {"nonce": "n", "job": {"input": {"fake": "sleep"}}, "wheels": []}).encode()
                + b"\n")
            await premiere.proc.stdin.drain()
            with pytest.raises(places.BacASableOccupe):
                await pont.executer_avec_pont(
                    sources={"r.py": "x"}, entrypoint="r:run", appeler=_appeler,
                    sub="u2", entree={"fake": "call"}, org_id=9001)
            premiere.proc.kill()
            await premiere.proc.wait()
            for _ in range(50):
                if agent.en_cours == 0:
                    break
                await asyncio.sleep(0.1)
    asyncio.run(scenario())
    [ligne] = _mesures_ferme(caplog)
    assert "scope=server outcome=busy org=9001" in ligne and "u2" not in ligne
