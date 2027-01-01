"""Les FORMULAIRES PUBLICS d'un tableau : une personne SANS compte remplit une ligne par
un lien (`docs/datastore.md` §Formulaires publics).

Ce module porte la décision, sans HTTP : la forme d'un formulaire (`definir`, `page`),
ce qu'en voit la page (`vue_publique`) et le jugement d'une réponse (`juger`). La
RÉCEPTION vit dans `reception_formulaire.py`, que la route (`api/formulaires.py`) appelle
hors de la boucle.

## La page est LIBRE, le serveur reste la frontière

Aucun gabarit : la page est le HTML que l'auteur (un agent) écrit — mise en page, étapes,
conditions, validation à lui, CSS/JS, comme une page d'app. Elle tourne dans un cadre
isolé et n'a qu'un pont : `oto.submit(values)` (et `oto.load()` pour relire SA ligne,
si `prefill`). Tout ce qu'elle juge, elle peut le mal juger : ce module rejuge chaque
réponse contre les champs DÉCLARÉS du formulaire et le type de leur colonne.

## Ce que la réception n'ouvre jamais

- **Aucune colonne hors du formulaire.** La ligne écrite est CONSTRUITE ici, champ du
  formulaire par champ du formulaire, plus ses valeurs cachées : une clé reçue qui n'en
  est pas une est refusée (`unknown_field`), jamais transmise. `_id`, une couche
  (`a.comment`) ou une colonne réservée ne peuvent donc pas entrer — ni la promotion
  `_id` d'`append_row`, ni une clé métier choisie par l'inconnu.
- **Aucune identité de personne.** L'écriture se fait sous l'autorité de l'ORG du
  tableau (`make_org_store`, portée DURE sur ce seul tableau), et le journal des
  révisions la signe `service:form:<id>` (source `system`) : ni le compte qui a créé le
  formulaire, ni un compte qu'on aurait scellé dans le lien. Le créateur peut partir,
  le formulaire reste celui de l'org.
- **Aucune fusion.** Ni `upsert`, ni `key` : sur un tableau à clé métier, une valeur
  déjà portée est REFUSÉE (409 neutre, sans rien dire de la ligne qui la porte — le
  lien est public, il ne doit pas servir d'oracle). Un tableau fermé aux lignes neuves
  (`new_rows: "reject"`) n'a pas de lien public : son append MODIFIERAIT une ligne.
- **Aucun oracle par le refus.** Les refus de la réception nomment le CHAMP de la
  réponse, jamais une ligne, un identifiant interne ou la règle d'une autre colonne.

Les bornes : la taille du corps (route), un pot de miel (`HONEYPOT`, accepté en
silence, rien d'écrit), le débit par adresse (seaux en mémoire, ci-dessous, en plus de
la classe `sensible` de `limite_debit`), et le PLAFOND du jour par formulaire, tenu par la
base (`db.formulaires.prendre_une_place`) — lui seul tient à plusieurs processus.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
import uuid
from typing import Any, Optional

from . import declaration as decl
from .couches import split_layer

logger = logging.getLogger(__name__)

#: Les types qu'un formulaire sait demander. `json`, `ref`, `formula` et les composites
#: n'ont pas de saisie publique sûre : refusés à la création, nommés.
TYPES = ("text", "number", "date", "datetime", "bool", "url", "email", "phone", "enum")
MAX_CHAMPS = 40
MAX_CACHES = 20
MAX_VALEUR = 5000           # caractères par champ reçu
MAX_LIBELLE = 200
#: La page d'un formulaire : sa borne À ELLE, sous celle d'une page d'app. La page entière
#: est relue et servie à chaque visite d'un lien sans compte.
MAX_PAGE = 1_000_000
PLAFOND_DEFAUT = 200        # réceptions par jour et par formulaire
PLAFOND_MAX = 2000
#: Le champ piège : invisible pour une personne, rempli par un robot naïf.
HONEYPOT = "website_url_confirm"

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SCHEMA_D_URL = re.compile(r"^[a-z][a-z0-9+-]*:", re.I)


def _stockable(s: str) -> bool:
    """La base sait-elle écrire ce texte ? Ni NUL, ni demi-caractère UTF-16 seul : tous
    deux passent en JSON, et feraient une panne au lieu d'un refus."""
    return not any(c == "\x00" or "\ud800" <= c <= "\udfff" for c in s)


def _est_une_adresse_web(s: str) -> bool:
    """`https://…`, `http://…` ou un domaine nu. Tout autre schéma est refusé : la valeur
    devient un lien dans l'écran de qui lit le tableau."""
    if not s.isprintable() or " " in s:
        return False
    reste = re.sub(r"^https?://", "", s, count=1, flags=re.I)
    if reste == s and _SCHEMA_D_URL.match(s):
        return False
    hote = re.split(r"[/?#]", reste, maxsplit=1)[0]
    return "." in hote.strip(".") and not hote.startswith((".", "$"))


class FormRefus(Exception):
    """Un refus NOMMÉ, rendu tel quel par la route (`statut`, `code`, `message`,
    `champs` = {clé du formulaire: raison})."""

    def __init__(self, statut: int, code: str, message: str,
                 champs: Optional[dict] = None):
        super().__init__(message)
        self.statut, self.code, self.message, self.champs = statut, code, message, champs


# ── Définir ────────────────────────────────────────────────────────────────────────

def _type(col: dict) -> str:
    t = col.get("type") or "text"
    return "enum" if col.get("options") and t == "text" else t


def _texte(v: Any, borne: int, quoi: str) -> Optional[str]:
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError(f"`{quoi}` must be a string.")
    v = v.strip()
    if len(v) > borne:
        raise ValueError(f"`{quoi}` is longer than {borne} characters.")
    return v or None


def _colonne_ecrivable(schema: Optional[dict], key: Any, quoi: str) -> dict:
    if not isinstance(key, str) or not key.strip():
        raise ValueError(f"{quoi}: `key` must name a column.")
    if key.startswith("_") or split_layer(key)[1]:
        raise ValueError(f"{quoi} `{key}`: a reserved key or a layer cannot be filled by a "
                         "form — name a top-level declared column.")
    col = decl.champ_declare(schema, key)
    if col is None:
        raise ValueError(f"{quoi} `{key}` is not a declared column of this table. "
                         "Declare it first (data_patch_schema).")
    if key in decl.readonly_fields(schema):
        raise ValueError(f"{quoi} `{key}` is readonly (or a formula): a form cannot fill it.")
    return col


def page(v: Any) -> str:
    """Le HTML de la page, borné, ou `ValueError`. Un formulaire SANS page n'existe pas :
    il n'y a pas de gabarit de repli."""
    if not isinstance(v, str) or not v.strip():
        raise ValueError("`page` is required: the full HTML of the form page (any layout; "
                         "it calls `oto.submit(values)`).")
    if len(v) > MAX_PAGE:
        raise ValueError(f"`page` is longer than {MAX_PAGE} characters.")
    if "\x00" in v:
        raise ValueError("`page` contains a NUL character.")
    return v


def _borne(f: dict, nom: str, entier: bool = False) -> Optional[float]:
    v = f.get(nom)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"Field `{f.get('key')}`: `{nom}` must be a number.")
    if entier and (int(v) != v or v < 1 or v > MAX_VALEUR):
        raise ValueError(f"Field `{f.get('key')}`: `{nom}` is a whole number between 1 "
                         f"and {MAX_VALEUR}.")
    return int(v) if entier else v


def definir(schema: Optional[dict], fields: Any, hidden: Any = None) -> tuple[list, dict]:
    """`(champs, cachés)` normalisés, ou `ValueError` qui nomme le champ fautif.

    `fields` = les colonnes que la page peut envoyer, `[{key, required?, label?, min?,
    max?, max_length?}]` (ou `["clé", …]`) — la LISTE BLANCHE de la réception ; `hidden`
    = `{clé: valeur}` posé sur chaque ligne reçue, jamais montré."""
    if not isinstance(fields, list) or not fields:
        raise ValueError("`fields` must be a non-empty list of the columns the page sends.")
    if len(fields) > MAX_CHAMPS:
        raise ValueError(f"A form shows at most {MAX_CHAMPS} fields.")
    champs, vus = [], set()
    for f in fields:
        f = {"key": f} if isinstance(f, str) else f
        if not isinstance(f, dict):
            raise ValueError("Each field is a column key or {key, required, min, max, "
                             "max_length}.")
        inconnus = set(f) - {"key", "label", "required", "min", "max", "max_length"}
        if inconnus:
            raise ValueError(f"Unknown field attribute(s): {sorted(inconnus)}.")
        col = _colonne_ecrivable(schema, f.get("key"), "Field")
        key = f["key"]
        if key in vus:
            raise ValueError(f"Field `{key}` is listed twice.")
        vus.add(key)
        t = _type(col)
        if t not in TYPES:
            raise ValueError(f"Field `{key}` is of type `{t}`: a public form only fills "
                             f"{', '.join(TYPES)}.")
        champ = {
            "key": key,
            "label": _texte(f.get("label"), MAX_LIBELLE, "label")
            or _texte(col.get("label") or col.get("title"), MAX_LIBELLE, "label") or key,
            "required": bool(f.get("required")),
        }
        for nom in ("min", "max"):
            b = _borne(f, nom)
            if b is not None:
                if t != "number":
                    raise ValueError(f"Field `{key}`: `{nom}` applies to a number column.")
                champ[nom] = b
        lg = _borne(f, "max_length", entier=True)
        if lg is not None:
            if t not in ("text", "url", "email", "phone"):
                raise ValueError(f"Field `{key}`: `max_length` applies to a text column.")
            champ["max_length"] = lg
        champs.append(champ)
    caches: dict = {}
    if hidden is not None:
        if not isinstance(hidden, dict):
            raise ValueError("`hidden` must be an object {column: value}.")
        if len(hidden) > MAX_CACHES:
            raise ValueError(f"At most {MAX_CACHES} hidden values.")
        for key, v in hidden.items():
            _colonne_ecrivable(schema, key, "Hidden value")
            if key in vus:
                raise ValueError(f"`{key}` is both shown and hidden.")
            if v is not None and not isinstance(v, (str, int, float, bool)):
                raise ValueError(f"Hidden value `{key}` must be a scalar.")
            if isinstance(v, str) and len(v) > MAX_VALEUR:
                raise ValueError(f"Hidden value `{key}` is too long.")
            if isinstance(v, str) and not _stockable(v):
                raise ValueError(f"Hidden value `{key}` has an unsupported character.")
            caches[key] = v
    return champs, caches


def borne_du_plafond(v: Any) -> int:
    if v is None:
        return PLAFOND_DEFAUT
    v = int(v)
    if v < 1 or v > PLAFOND_MAX:
        raise ValueError(f"`daily_cap` is between 1 and {PLAFOND_MAX}.")
    return v


# ── Ce que la page voit ────────────────────────────────────────────────────────────

def vue_publique(form: dict, schema: Optional[dict]) -> list[dict]:
    """Les champs que la page peut envoyer, TYPE et OPTIONS relus au schéma du moment
    (servis à la page par `oto.load()`, et la base du jugement). Un champ dont la
    colonne a disparu n'est plus accepté."""
    out = []
    for c in form.get("fields") or []:
        col = decl.champ_declare(schema, c.get("key"))
        if col is None:
            continue
        v = {"key": c["key"], "label": c.get("label") or c["key"], "type": _type(col),
             "required": bool(c.get("required"))}
        for nom in ("min", "max", "max_length"):
            if c.get(nom) is not None:
                v[nom] = c[nom]
        opts = [str(o) for o in (col.get("options") or [])]
        if opts:
            v["options"] = opts
        out.append(v)
    return out


# ── Juger une réponse ──────────────────────────────────────────────────────────────

def _valeur(v: Any, champ: dict) -> tuple[Any, Optional[str]]:
    """`(valeur normalisée ou None si vide, raison du refus ou None)`."""
    t = champ["type"]
    if v is None:
        return None, None
    if t == "bool":
        if isinstance(v, bool):
            return v, None
        s = str(v).strip().lower()
        if s in ("", "false", "0", "off", "no", "non"):
            return (False if s else None), None
        if s in ("true", "1", "on", "yes", "oui"):
            return True, None
        return None, "not a yes/no value"
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        return None, "not a text value"
    s = str(v).strip()
    if not s:
        return None, None
    if len(s) > MAX_VALEUR:
        return None, f"longer than {MAX_VALEUR} characters"
    if not _stockable(s):
        return None, "contains an unsupported character"
    if t == "number":
        try:
            n = float(s.replace(",", ".").replace(" ", ""))
        except ValueError:
            return None, "not a number"
        if not math.isfinite(n):
            return None, "not a number"
        if champ.get("min") is not None and n < champ["min"]:
            return None, f"less than {champ['min']}"
        if champ.get("max") is not None and n > champ["max"]:
            return None, f"more than {champ['max']}"
        return (int(n) if n.is_integer() else n), None
    if champ.get("max_length") is not None and len(s) > champ["max_length"]:
        return None, f"longer than {champ['max_length']} characters"
    if t == "email" and not _EMAIL.match(s):
        return None, "not an email address"
    if champ.get("options") and s not in champ["options"]:
        return None, "not one of the proposed choices"
    if t == "url" and not _est_une_adresse_web(s):
        return None, "not a web address"
    return s, None


def _nommable(cle: str) -> str:
    """Une clé reçue, citée dans un refus : bornée, et toujours encodable."""
    return cle[:MAX_LIBELLE].encode("utf-8", "replace").decode("utf-8")


def juger(form: dict, schema: Optional[dict], data: Any) -> dict:
    """La LIGNE à écrire, construite ici, ou `FormRefus`. Seuls les champs du
    formulaire et ses valeurs cachées y entrent."""
    if not isinstance(data, dict):
        raise FormRefus(400, "invalid_body", "Send the answers as a JSON object.")
    champs = {c["key"]: c for c in vue_publique(form, schema)}
    inconnus = sorted(k for k in data if k not in champs and k != HONEYPOT)
    if inconnus:
        raise FormRefus(400, "unknown_field", "This form does not have these fields.",
                        {_nommable(k): "unknown field" for k in inconnus[:20]})
    ligne, fautes = {}, {}
    for key, champ in champs.items():
        v, faute = _valeur(data.get(key), champ)
        if faute:
            fautes[key] = faute
        elif v is None:
            if champ["required"]:
                fautes[key] = "required"
        else:
            ligne[key] = v
    if fautes:
        raise FormRefus(400, "invalid_fields", "Some answers need a correction.", fautes)
    if not ligne:
        raise FormRefus(400, "empty_answer", "The form is empty.")
    for key, v in (form.get("hidden") or {}).items():
        if v is not None:
            ligne[key] = v
    return ligne


# ── Débit par adresse (en mémoire, par processus) ──────────────────────────────────

class _Seau:
    """Un seau à jetons par clé, borné en nombre de clés. Complète la classe `sensible`
    de `limite_debit` (qui n'applique qu'en `OTO_DEBIT_MODE=enforce`) : celui-ci refuse
    TOUJOURS."""

    def __init__(self, par_heure: float, rafale: float, max_cles: int = 20_000):
        self.taux, self.rafale, self.max = par_heure / 3600.0, rafale, max_cles
        self.etat: dict = {}
        self.verrou = threading.Lock()

    def prendre(self, cle) -> bool:
        now = time.monotonic()
        with self.verrou:
            jetons, t = self.etat.pop(cle, (self.rafale, now))
            jetons = min(self.rafale, jetons + (now - t) * self.taux)
            ok = jetons >= 1.0
            self.etat[cle] = (jetons - 1.0 if ok else jetons, now)
            while len(self.etat) > self.max:
                del self.etat[next(iter(self.etat))]
            return ok


#: 20 réponses par heure et par adresse (rafale 5), tous formulaires ; 10 par heure
#: par adresse ET formulaire (rafale 3).
_PAR_ADRESSE = _Seau(20, 5)
_PAR_ADRESSE_FORM = _Seau(10, 3)


def debit_ok(ip: Optional[str], form_id: int) -> bool:
    cle = ip or "?"
    return _PAR_ADRESSE.prendre(cle) and _PAR_ADRESSE_FORM.prendre((cle, int(form_id)))


def nouvelle_soumission() -> str:
    return uuid.uuid4().hex
