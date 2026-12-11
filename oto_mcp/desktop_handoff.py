"""Connexion d'un client de bureau PAR LE NAVIGATEUR — le noyau du passage de relais.

Le client de bureau ne montre plus les pages de connexion dans sa fenêtre : il ouvre le
navigateur sur le front (`/desktop/connect`), la personne s'y connecte (ou l'est déjà),
approuve, et le navigateur la renvoie vers l'écouteur local du client
(`http://127.0.0.1:<port>/callback?code=…&state=…`). Le client échange alors ce `code`
contre un **one-time token** de l'annuaire (le même que celui des liens d'invitation,
`auth/annuaire.mint_one_time_token`), qu'il consomme par la connexion ordinaire : une
vraie session naît dans SA fenêtre, rien n'est simulé, aucun mot de passe n'y est tapé.

Deux routes, deux faces de ce module :

- `POST /api/desktop/handoff` (capacité `desktop.handoff`, session interactive) :
  `emettre_code` — un code lié à `sub`, `state`, `code_challenge`, `redirect_uri` ;
- `POST /api/desktop/exchange` (route sans auth, `api/desktop.py`) : `echanger` — le
  code + le `code_verifier` (PKCE S256) rendent le one-time token, minté À CET INSTANT
  pour l'email primaire du `sub` du code, lu côté serveur (jamais dans la requête).

**Le code est un jeton SIGNÉ, pas une ligne en base** : `<b64url(payload)>.<b64url(sig)>`,
HMAC-SHA256 sous une clé propre à cet usage (`upload_tokens.sous_cle`), payload
`{typ, jti, sub, sh, cc, ru, exp}` (`sh` = SHA-256 du `state`, `cc` = le challenge,
`ru` = l'adresse de retour). Signé, pas chiffré : qui tient le code lit le `sub` — le
code ne voyage que du navigateur de la personne vers son propre poste, et vit 60 s.
L'usage unique tient par l'anti-rejeu commun des jetons signés (`upload_tokens_used`,
`db.consume_state_jti`, préfixe `state:desktop_handoff:`) : PARTAGÉ entre processus, et
**consommé AVANT** les vérifications qui peuvent échouer — une seule tentative par code.
Aucune table, aucune migration.

**Un seul refus pour tout problème de code** (`invalid_grant`) : inconnu, rejoué, échu,
`state`/`redirect_uri`/vérificateur faux — aucune réponse ne sert d'oracle. Le journal du
serveur, lui, dit quelle vérification a échoué. Jamais journalisés : le code, le
vérificateur, le one-time token.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

#: Famille du jeton (`typ`) et usage de la clé dérivée : un code de ce module ne s'ouvre
#: jamais avec le secret lui-même, ni avec la clé d'une autre famille.
TYP = "desktop_handoff"
_USAGE_CLE = b"desktop_handoff"
#: Audience de l'anti-rejeu (`db.consume_state_jti`).
_AUDIENCE_REJEU = "desktop_handoff"

_TTL_CODE_DEFAUT = 60
_TTL_OTT_DEFAUT = 120

# ── Formes acceptées (le contrat du client de bureau) ─────────────────────────
# `fullmatch`, jamais `match` + `$` : `$` accepte un saut de ligne final.
_STATE = re.compile(r"[A-Za-z0-9_-]{32,128}")
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")              # b64url(SHA-256), sans `=`
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")          # RFC 7636 §4.1
_REDIRECT = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{3,4})/callback")
_CODE = re.compile(r"[A-Za-z0-9_-]{16,2048}\.[A-Za-z0-9_-]{16,128}")
_PORT_MIN, _PORT_MAX = 1024, 65535


def ttl_code() -> int:
    """Durée de vie d'un code (s), `OTO_DESKTOP_HANDOFF_TTL_S`, 60 par défaut."""
    return _entier_positif("OTO_DESKTOP_HANDOFF_TTL_S", _TTL_CODE_DEFAUT)


def ttl_ott() -> int:
    """Durée de vie du one-time token minté à l'échange (s), `OTO_DESKTOP_OTT_TTL_S`,
    120 par défaut."""
    return _entier_positif("OTO_DESKTOP_OTT_TTL_S", _TTL_OTT_DEFAUT)


def clients_autorises() -> frozenset[str]:
    """Les applications OAuth CLIENTES (`azp` / `client_id` du JWT) dont une session peut
    approuver la connexion d'un client de bureau : `OTO_DESKTOP_HANDOFF_CLIENT_IDS`, ids
    d'application Logto séparés par des virgules — le SPA du tableau de bord de
    l'instance, et lui seul. VIDE par défaut, et vide = TOUT refuser : un client MCP
    inscrit par DCR, ou un jeton volé à une autre application, rapporterait sinon une
    session complète qui survit à la révocation de son grant. Relu à chaque appel."""
    brut = os.environ.get("OTO_DESKTOP_HANDOFF_CLIENT_IDS") or ""
    return frozenset(c.strip() for c in brut.split(",") if c.strip())


def client_autorise(client_id) -> bool:
    """`client_id` (celui de la session, `None` s'il n'en porte pas) est-il sur la liste
    positive ? Une liste vide, un client absent ou non textuel : refusé."""
    return isinstance(client_id, str) and client_id in clients_autorises()


def _entier_positif(nom: str, defaut: int) -> int:
    brut = (os.environ.get(nom) or "").strip()
    if not brut:
        return defaut
    try:
        valeur = int(brut)
    except ValueError:
        raise ValueError(f"{nom}={brut!r} : un nombre entier de secondes est attendu.")
    if valeur <= 0:
        raise ValueError(f"{nom}={brut!r} : une durée strictement positive est attendue.")
    return valeur


def _texte(valeur, motif: re.Pattern) -> bool:
    return isinstance(valeur, str) and motif.fullmatch(valeur) is not None


def redirect_uri_valide(valeur) -> bool:
    """Exactement `http://127.0.0.1:<port>/callback`, port 1024–65535 — ni autre hôte,
    ni `localhost`, ni chemin, requête ou fragment."""
    if not isinstance(valeur, str):
        return False
    m = _REDIRECT.fullmatch(valeur)
    return m is not None and _PORT_MIN <= int(m.group(1)) <= _PORT_MAX


def demande_valide(state, code_challenge, code_challenge_method, redirect_uri) -> bool:
    """La forme d'une demande de code (`POST /api/desktop/handoff`)."""
    return (_texte(state, _STATE) and _texte(code_challenge, _CHALLENGE)
            and code_challenge_method == "S256" and redirect_uri_valide(redirect_uri))


def echange_valide(code, code_verifier, state, redirect_uri) -> bool:
    """La forme d'un échange (`POST /api/desktop/exchange`). Un code de la BONNE forme
    mais inconnu reste un `invalid_grant`, jugé plus loin."""
    return (_texte(code, _CODE) and _texte(code_verifier, _VERIFIER)
            and _texte(state, _STATE) and redirect_uri_valide(redirect_uri))


# ── Le code ───────────────────────────────────────────────────────────────────

def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _empreinte(texte: str) -> str:
    return _b64url(hashlib.sha256(texte.encode()).digest())


def _cle() -> bytes:
    from . import upload_tokens
    return upload_tokens.sous_cle(_USAGE_CLE)


def emettre_code(sub: str, *, state: str, code_challenge: str, redirect_uri: str,
                 maintenant: Optional[float] = None) -> tuple[str, int]:
    """Signe un code lié à `sub`, `state`, `code_challenge`, `redirect_uri`. Rend
    `(code, durée_de_vie)`. La forme de la demande est jugée par l'appelant."""
    ttl = ttl_code()
    payload = json.dumps(
        {"typ": TYP, "jti": secrets.token_urlsafe(16), "sub": sub,
         "sh": _empreinte(state), "cc": code_challenge, "ru": redirect_uri,
         "exp": int(maintenant if maintenant is not None else time.time()) + ttl},
        separators=(",", ":"), sort_keys=True).encode()
    sig = hmac.new(_cle(), payload, hashlib.sha256).digest()
    return f"{_b64url(payload)}.{_b64url(sig)}", ttl


def _ouvrir(code: str) -> Optional[dict]:
    """Le payload d'un code signé par NOUS et de la bonne famille, sinon None. Ne juge
    ni l'échéance ni l'usage : l'échéance se juge APRÈS la consommation."""
    try:
        p_b64, sig_b64 = code.split(".", 1)
        payload, sig = _b64url_decode(p_b64), _b64url_decode(sig_b64)
    # noqa: SILENT — fail-closed : un code illisible est un code inconnu (`invalid_grant`)
    except Exception:
        return None
    if not hmac.compare_digest(sig, hmac.new(_cle(), payload, hashlib.sha256).digest()):
        return None
    try:
        data = json.loads(payload)
    # noqa: SILENT — fail-closed : signé mais illisible = inconnu (`invalid_grant`)
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("typ") != TYP:
        return None
    if not all(isinstance(data.get(k), str) for k in ("jti", "sub", "sh", "cc", "ru")):
        return None
    if not isinstance(data.get("exp"), int):
        return None
    return data


@dataclass(frozen=True)
class Verdict:
    """L'issue du jugement d'un code. `motif` reste au journal du serveur : le client
    ne reçoit jamais que `invalid_grant`."""
    sub: Optional[str]
    motif: Optional[str]          # None = accepté

    @property
    def accepte(self) -> bool:
        return self.motif is None


def juger_code(code: str, *, code_verifier: str, state: str, redirect_uri: str,
               consommer, maintenant: Optional[float] = None) -> Verdict:
    """Juge un code, dans cet ordre : signé par nous → CONSOMMÉ (atomique, partagé ;
    rejeu ⇒ refus) → non échu → `state`, `redirect_uri` et vérificateur égaux à ceux
    liés au code. Les trois dernières comparaisons sont TOUTES faites, en temps
    constant, avant de décider. `consommer(jti) -> bool` : True la première fois."""
    data = _ouvrir(code)
    if data is None:
        return Verdict(None, "unknown")
    sub = data["sub"]
    if not consommer(data["jti"]):
        return Verdict(sub, "reused")
    if data["exp"] < int(maintenant if maintenant is not None else time.time()):
        return Verdict(sub, "expired")
    ok_state = hmac.compare_digest(data["sh"].encode(), _empreinte(state).encode())
    ok_retour = hmac.compare_digest(data["ru"].encode(), redirect_uri.encode())
    ok_pkce = hmac.compare_digest(data["cc"].encode(), _empreinte(code_verifier).encode())
    if not ok_state:
        return Verdict(sub, "state_mismatch")
    if not ok_retour:
        return Verdict(sub, "redirect_uri_mismatch")
    if not ok_pkce:
        return Verdict(sub, "verifier_mismatch")
    return Verdict(sub, None)


# ── Débit ─────────────────────────────────────────────────────────────────────
# Seaux à jetons EN MÉMOIRE, par processus — même régime que les seaux des surfaces
# anonymes (`subdomain_project._check_bucket`), mais à leurs propres débits : celui-là
# est réglé pour une session MCP (120/min), pas pour un geste humain de connexion. La
# garde de débit applicative (`limite_debit`) borne déjà le trafic par processus ; ces
# seaux-ci bornent le GESTE.

@dataclass(frozen=True)
class Debit:
    capacite: float          # rafale
    fenetre_s: float         # temps pour regagner `capacite` jetons


#: Par compte : 10 codes par 10 min. Par adresse : 30 par 10 min (une adresse partagée
#: — un bureau derrière un NAT — sert plusieurs personnes).
DEBIT_CODE_COMPTE = Debit(10, 600)
DEBIT_CODE_ADRESSE = Debit(30, 600)
#: Échanges, par adresse : 30 par 10 min. L'échange est sans auth ; chaque code ne sert
#: qu'une fois, ce seau borne l'essai en masse de codes forgés.
DEBIT_ECHANGE_ADRESSE = Debit(30, 600)

_SEAUX: dict[tuple, tuple[float, float]] = {}
_SEAUX_MAX = 50_000
_VERROU = threading.Lock()


def prendre_jeton(espace: str, cle: str, debit: Debit,
                  maintenant: Optional[float] = None) -> Optional[int]:
    """Prend un jeton du seau `(espace, cle)`. Rend None si accepté, sinon le nombre de
    secondes avant le prochain jeton (`Retry-After`)."""
    now = time.monotonic() if maintenant is None else maintenant
    par_s = debit.capacite / debit.fenetre_s
    with _VERROU:
        jetons, dernier = _SEAUX.get((espace, cle), (debit.capacite, now))
        jetons = min(debit.capacite, jetons + (now - dernier) * par_s)
        if jetons < 1.0:
            _SEAUX[(espace, cle)] = (jetons, now)
            return max(1, int((1.0 - jetons) / par_s + 0.999))
        _SEAUX[(espace, cle)] = (jetons - 1.0, now)
        while len(_SEAUX) > _SEAUX_MAX:
            del _SEAUX[next(iter(_SEAUX))]
        return None


def vider_seaux() -> None:
    """Remet les seaux à neuf (bancs)."""
    with _VERROU:
        _SEAUX.clear()


# ── Annuaire ──────────────────────────────────────────────────────────────────

class OttIndisponible(Exception):
    """Aucun one-time token ne peut être minté pour CE compte (compte d'un tenant tiers,
    pas d'email primaire) — un état du compte, pas une panne."""


class AnnuaireInjoignable(Exception):
    """L'annuaire n'a pas répondu : la panne, pas le compte."""


def email_du_compte(sub: str) -> str:
    """L'email primaire du compte, lu dans NOTRE annuaire. Même garde que le lien
    magique des invitations (`capabilities/orgs/invites._nominal_url`) : un one-time
    token n'authentifie que contre notre annuaire — un compte d'un tenant tiers (son
    propre émetteur) n'en reçoit pas. Lève `OttIndisponible` ou `AnnuaireInjoignable`."""
    from . import tenancy
    from .auth import annuaire
    try:
        tenancy.require_primary_tenant(sub, "connexion d'un client de bureau")
    except tenancy.ForeignTenantDirectory:
        raise OttIndisponible("foreign_tenant")
    try:
        email = annuaire.logto_user_primary_email(sub, strict=True)
    except annuaire.AnnuaireIndisponible as e:
        raise AnnuaireInjoignable(str(e)) from e
    if not email:
        raise OttIndisponible("no_primary_email")
    return email


def journaliser(geste: str, issue: str, *, sub: Optional[str], ip: Optional[str],
                user_agent: Optional[str]) -> None:
    """Une ligne par geste : qui, d'où, avec quoi, quelle issue. Jamais le code, le
    vérificateur ni le one-time token. `%r` : un user-agent ne casse pas la ligne."""
    logger.info("desktop %s : issue=%s sub=%s ip=%s ua=%r", geste, issue, sub or "-",
                ip or "-", (user_agent or "")[:200])
