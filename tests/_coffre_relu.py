"""Neuf connecteurs qui renouvellent un jeton, chacun derrière un fournisseur simulé, sur la
vraie table du coffre : le banc de `test_renouvellement_ligne_relue.py`."""
from __future__ import annotations

import datetime
import json
import types
from typing import Any, Callable

ORG, SUB = 42, "user-de-test"
ENTITE = ("member", f"{ORG}:{SUB}")


class Mort(Exception):
    """Le fournisseur refuse le jeton."""


class Autre(Exception):
    """Un autre refus : jamais levé ici."""


class Amont:
    """Le fournisseur : note les jetons reçus, refuse les `morts`, rend `RT2` (puis RT3…) pour
    tout autre. `pendant` s'exécute une fois, l'appel en cours ; `toujours`, à chaque appel."""

    def __init__(self) -> None:
        self.recus: list[str] = []
        self.morts: set[str] = set()
        self.pendant: Callable = lambda: None
        self.toujours: Callable = lambda: None

    def demander(self, jeton: str) -> str:
        self.recus.append(jeton)
        geste, self.pendant = self.pendant, lambda: None
        geste()
        self.toujours()
        if jeton in self.morts:
            raise Mort("refus d'essai")
        return f"RT{len(self.recus) + 1}"


class Cas:
    """Un connecteur : sa ligne, ce qui y désigne le compte, et l'appel qui renouvelle."""
    connecteur = ""
    account = ""
    #: `meta` d'un compte ; None quand rien n'y désigne le compte.
    compte: Any = None
    fixe: dict = {}
    #: Le fournisseur refuse-t-il un jeton de renouvellement déjà employé ?
    usage_unique = True

    def __init__(self, amont: Amont, mp: Any):
        self.amont, self.mp = amont, mp
        self.preparer()

    def preparer(self) -> None:
        raise NotImplementedError

    def appeler(self) -> str:
        raise NotImplementedError

    def meta(self, compte: str = "A") -> dict:
        return {**self.fixe, **(type(self).compte(compte) if type(self).compte else {})}

    def secret(self, jeton: str) -> str:
        return jeton

    def jeton(self, secret: str) -> str:
        return secret

    @property
    def cle(self) -> tuple:
        return (*ENTITE, self.connecteur, self.account)

    @property
    def ligne(self) -> tuple:
        return (*ENTITE, self.account)

    def poser(self, jeton: str, compte: str = "A", set_by: str = "u") -> None:
        from oto_mcp import credentials_store as cs
        cs.set_credential(*ENTITE, self.connecteur, self.secret(jeton), set_by=set_by,
                          meta=self.meta(compte), account=self.account)

    def lire(self):
        from oto_mcp import credentials_store as cs
        return cs.get_credential_with_meta(*self.cle)

    def retirer(self) -> None:
        from oto_mcp import credentials_store as cs
        cs.clear_credential(*ENTITE, self.connecteur, account=self.account)

    def _grant(self, jeton: str, *a, **k):
        nouveau = self.amont.demander(jeton)
        return types.SimpleNamespace(access_token=f"AT-{jeton}", refresh_token=nouveau,
                                     expires_in=3600, scope="s")


class InstagramMeta(Cas):
    connecteur = "instagram_meta"
    compte = staticmethod(lambda c: {"user_id": c})

    def preparer(self):
        from oto_mcp.tools import instagram_meta_session as m
        self.m = m

        def rafraichir(jeton, expires_at=None):
            return {"access_token": self.amont.demander(jeton), "expires_in": 3600}
        self.coeur = types.SimpleNamespace(
            refresh_long_lived=rafraichir, InstagramAuthExpired=Mort,
            utcnow=lambda: datetime.datetime.now(datetime.timezone.utc),
            iso=lambda d: d.isoformat(), parse_ts=lambda t: None)
        self.mp.setattr(m, "_coeur", lambda: self.coeur)

    def appeler(self):
        return self.m._renouveler(self.coeur, *ENTITE, "", "RT1", self.meta(), None)


class Hubspot(Cas):
    connecteur = "hubspot"
    fixe = {"auth": "oauth"}
    compte = staticmethod(lambda c: {"hub_id": c})

    def preparer(self):
        from oto_mcp.auth import hubspot as m
        self.m = m
        m._TOKENS.clear()

        def rafraichir(jeton, kind=None):
            try:
                return vars(self._grant(jeton))
            except Mort as e:
                raise m.HubSpotReauthRequired("refus") from e
        self.mp.setattr(m, "refresh", rafraichir)

    def appeler(self):
        return self.m._renew(self.ligne, "RT1")


class _ParCoeur(Cas):
    """Un module `auth/<x>.py` dont le cœur s'importe par `_coeur()`."""
    module = expire = erreur = ""

    def preparer(self):
        import importlib
        m = self.m = importlib.import_module(f"oto_mcp.auth.{self.module}")
        m._JETONS.clear()
        coeur = types.SimpleNamespace(refresh=lambda ci, cs, jeton: self._grant(jeton),
                                      **{self.expire: Mort, self.erreur: Autre})
        self.mp.setattr(m, "_coeur", lambda: coeur)
        self.mp.setattr(m, "app", lambda: ("ci", "cs"))

    def appeler(self):
        return self.m._renouveler(self.ligne, "RT1")


class Jefacture(_ParCoeur):
    connecteur = module = "jefacture"
    expire, erreur = "JefactureGrantExpired", "JefactureAuthError"
    compte = staticmethod(lambda c: {"email": f"{c}@exemple.test"})


class Mento(Cas):
    connecteur = "mento"
    compte = staticmethod(lambda c: {"owner_id": c})

    def preparer(self):
        from oto_mcp.auth import mento as m
        self.m = m
        m._JETONS.clear()

        def rafraichir(ci, cs, jeton, titulaire=None):
            try:
                return vars(self._grant(jeton))
            except Mort as e:
                raise m.MentoReauthRequired("refus") from e
        self.mp.setattr(m, "refresh", rafraichir)
        self.mp.setattr(m, "app", lambda: ("ci", "cs"))

    def appeler(self):
        return self.m._renouveler(self.ligne, "RT1")


class LinkedinAds(_ParCoeur):
    connecteur = module = "linkedin_ads"
    expire, erreur = "LinkedInAdsGrantExpired", "LinkedInAdsAuthError"
    fixe = {"token_shape": "refresh"}
    compte = staticmethod(lambda c: {"member_urn": f"urn:li:person:{c}"})


class Ubersuggest(Cas):
    connecteur = "ubersuggest"
    fixe = {"client_id": "ci"}

    def preparer(self):
        from oto_mcp.auth import ubersuggest as m
        self.m = m
        m._JETONS.clear()
        coeur = types.SimpleNamespace(
            auth=types.SimpleNamespace(refresh=lambda ci, jeton: self._grant(jeton)),
            UbersuggestGrantExpired=Mort)
        self.mp.setattr(m, "_coeur", lambda: coeur)

    def appeler(self):
        return self.m._renouveler(self.ligne, "RT1")


class Salesforce(Cas):
    connecteur = "salesforce"
    compte = staticmethod(lambda c: {"identity_url": f"https://login.salesforce.com/id/{c}"})

    def secret(self, jeton):
        return json.dumps({"client_id": "ci", "client_secret": "cs", "refresh_token": jeton})

    def jeton(self, secret):
        return json.loads(secret)["refresh_token"]

    def preparer(self):
        from oto.tools.salesforce import client as lib
        self.lib = lib
        lib._TOKEN_CACHE.clear()

        def poster(url, data=None, **k):
            try:
                corps = {"access_token": f"AT-{data['refresh_token']}",
                         "refresh_token": self.amont.demander(data["refresh_token"]),
                         "instance_url": "https://x.my.salesforce.com"}
            except Mort:
                corps = {"error": "invalid_grant", "error_description": "refus"}
            return types.SimpleNamespace(status_code=200, headers={}, json=lambda: corps,
                                         is_redirect=False, raise_for_status=lambda: None)
        self.http = types.SimpleNamespace(post=poster)

    def appeler(self):
        """Comme un outil : la ligne résolue, le client, puis le marquage d'un refus."""
        from oto.tools.salesforce import SalesforceAuthError

        from oto_mcp.tools import salesforce_session as m
        rc = types.SimpleNamespace(entity_type=ENTITE[0], entity_id=ENTITE[1], account="",
                                   fields=json.loads(self.secret("RT1")))
        session = m.Session(rc)
        client = session.brancher(self.lib.SalesforceClient(
            client_id="ci", client_secret="cs", refresh_token="RT1",
            on_refresh=session.recu, session=self.http))
        try:
            return client._get_access_token()[0]
        except SalesforceAuthError as e:
            session.marquer(str(e))
            raise


class Microsoft(Cas):
    connecteur, account = "microsoft", "a@exemple.test"
    usage_unique = False
    fixe = {"scopes": "Mail.Read offline_access"}
    compte = staticmethod(lambda c: {"microsoft_id": c})

    def preparer(self):
        from oto_mcp.auth import microsoft as m
        self.m = m
        m._JETONS.clear()

        def rafraichir(ci, cs, jeton, scopes=None, tenant=None):
            g = self._grant(jeton)
            g.scope = None
            return g
        self.mp.setattr(m, "_coeur", lambda: types.SimpleNamespace(
            auth=types.SimpleNamespace(refresh=rafraichir), MicrosoftGrantExpired=Mort))
        self.mp.setattr(m, "app", lambda: {"client_id": "ci", "client_secret": "cs"})
        self.mp.setattr(m, "_jeton_scopes", lambda s: ())
        self.mp.setattr(m, "services_granted", lambda s: {"outlook"} if s else set())

    def appeler(self):
        return self.m._renouveler(self.ligne, self.ligne, "outlook", "RT1", self.meta())


class Api(Cas):
    connecteur, account = "api", "appli"
    fixe = {"api_app": 7}
    compte = staticmethod(lambda c: {"connected_at": f"2026-01-0{'AB'.index(c) + 1}"})

    def secret(self, jeton):
        return json.dumps({"refresh_token": jeton})

    def jeton(self, secret):
        return json.loads(secret)["refresh_token"]

    def preparer(self):
        from oto_mcp.auth import api_oauth as m
        self.m = m
        m._JETONS.clear()
        m._SUITES.clear()
        for nom, valeur in {
                "_app_de_la_ligne": {"id": 7}, "_secret_client": None, "_annoncee": True,
                "_titulaire_du_jeton": None,
                "_coordonnees": {"oauth_client_id": "ci", "resource": None,
                                 "token_url": "https://x.test"}}.items():
            self.mp.setattr(m, nom, lambda *a, v=valeur, **k: v)

        def demander(url, data, **k):
            try:
                return vars(self._grant(data["refresh_token"]))
            except Mort as e:
                raise m.ClientRefuse("refus") from e
        self.mp.setattr(m, "_demande_de_renouvellement", demander)

    def appeler(self):
        return self.m._renouveler(self.ligne, {"refresh_token": "RT1"})


TOUS = (InstagramMeta, Hubspot, Jefacture, Mento, LinkedinAds, Ubersuggest, Salesforce,
        Microsoft, Api)
