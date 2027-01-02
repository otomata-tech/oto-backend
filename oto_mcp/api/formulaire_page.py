"""Les pages d'un formulaire public (`/f/{token}`) — `docs/datastore.md` §Formulaires
publics.

**Aucun gabarit.** La page d'un formulaire est le HTML LIBRE que son auteur a écrit
(mise en page, étapes, conditions, validation, CSS/JS). Ce module ne fait que l'ENTOURER :

- `hote` : un document à nous, sans contenu, qui pose la page de l'auteur dans un cadre
  isolé (`srcdoc`, `sandbox="allow-scripts allow-forms"`, sans `allow-same-origin` :
  origine opaque) et relaie les deux seuls appels du pont, `oto.submit(values)` et
  `oto.load()`, vers l'adresse du formulaire — la seule que sa CSP laisse appeler
  (`connect-src` = cette URL exacte). Le modèle est celui des pages d'app du
  front : un cadre isolé sous un document dont la CSP borne tout ce que la
  page peut charger ou atteindre ; `frame-src 'none'` refuse toute navigation du cadre
  (une page qui voudrait partir avec des données dans l'URL), le `srcdoc` charge quand
  même. Le cadre hérite de cette politique, ET reçoit en tête la sienne (`connect-src
  'none'`, `form-action 'none'`) : la page n'appelle rien elle-même, elle passe par
  l'hôte.
- `message` : la page de refus (lien invalide, fermé, plafond…) — sans script.

Le jeton n'entre jamais dans le cadre : la page de l'auteur ne connaît que `oto`.
"""
from __future__ import annotations

import html
import json
from typing import Optional

#: Les CDN et polices qu'une page d'app peut charger (le front les déclare) :
#: même ouverture bornée — une requête vers eux peut porter des données, vers eux seuls.
CDNS = "https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com"
FONTS_CSS = "https://fonts.googleapis.com"
FONTS = "https://fonts.gstatic.com"

_CADRE = [
    "default-src 'none'",
    f"script-src 'unsafe-inline' 'unsafe-eval' {CDNS}",
    f"style-src 'unsafe-inline' {CDNS} {FONTS_CSS}",
    "img-src data: blob: https:",
    f"font-src data: {CDNS} {FONTS}",
    "webrtc 'block'",
    "worker-src 'none'",
    "child-src 'none'",
    "form-action 'none'",
    "base-uri 'none'",
]


def csp_hote(url_envoi: str) -> str:
    """La politique de l'hôte : celle du cadre, plus l'adresse du formulaire SEULE en
    `connect-src`, aucune navigation de cadre (`frame-src 'none'`), jamais embarqué."""
    return "; ".join([*_CADRE, f"connect-src {url_envoi}", "frame-src 'none'",
                      "frame-ancestors 'none'"])


#: En tête de la page de l'auteur : sa propre politique (rien à appeler), puis le pont.
_CSP_CADRE = "; ".join([*_CADRE, "connect-src 'none'"])

PONT = """(function () {
  ["RTCPeerConnection", "webkitRTCPeerConnection", "RTCDataChannel"].forEach(function (k) {
    try { delete window[k]; window[k] = undefined; } catch (e) {}
  });
  var n = 0, attente = {};
  function appel(methode, args) {
    return new Promise(function (ok, ko) {
      var id = ++n;
      attente[id] = [ok, ko];
      window.parent.postMessage({ otoForm: 1, id: id, method: methode, args: args }, "*");
    });
  }
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent) return;
    var m = e.data;
    if (!m || m.otoForm !== 1 || !attente[m.id]) return;
    var p = attente[m.id];
    delete attente[m.id];
    if (m.ok) { p[0](m.result); return; }
    var r = m.result || {};
    var err = new Error(r.detail || r.error || "error");
    err.code = r.error; err.fields = r.fields || null; err.status = m.status || 0;
    p[1](err);
  });
  window.oto = Object.freeze({
    submit: function (values) { return appel("submit", values || {}); },
    load: function () { return appel("load"); }
  });
})();"""

_HOTE_JS = """(function () {
  var URL_ENVOI = %(url)s, SRCDOC = %(srcdoc)s;
  var cadre = document.getElementById("p"), chargements = 0, occupe = false;
  cadre.onload = function () {
    if (++chargements > 1) { cadre.remove(); document.body.textContent = %(parti)s; }
  };
  function rendre(id, ok, statut, resultat) {
    if (cadre.contentWindow) cadre.contentWindow.postMessage(
      { otoForm: 1, id: id, ok: ok, status: statut, result: resultat }, "*");
  }
  function aller(id, init) {
    init.credentials = "omit"; init.cache = "no-store"; init.redirect = "error";
    fetch(URL_ENVOI, init).then(function (r) {
      return r.json().then(function (j) { rendre(id, r.ok, r.status, j); },
                           function () { rendre(id, false, r.status, { error: "bad_response" }); });
    }, function () { rendre(id, false, 0, { error: "network" }); })
      .then(function () { occupe = false; });
  }
  window.addEventListener("message", function (e) {
    if (e.source !== cadre.contentWindow) return;
    var m = e.data;
    if (!m || m.otoForm !== 1 || typeof m.id !== "number") return;
    if (m.method === "load") {
      aller(m.id, { headers: { Accept: "application/json" } });
    } else if (m.method === "submit") {
      if (occupe) { rendre(m.id, false, 429, { error: "busy" }); return; }
      var corps;
      try { corps = JSON.stringify(m.args); } catch (x) { corps = null; }
      if (!corps || corps.length > %(max)d || corps.charAt(0) !== "{") {
        rendre(m.id, false, 400, { error: "invalid_body" }); return;
      }
      occupe = true;
      aller(m.id, { method: "POST", body: corps,
                    headers: { "Content-Type": "application/json", Accept: "application/json" } });
    } else {
      rendre(m.id, false, 400, { error: "unknown_method" });
    }
  });
  cadre.srcdoc = SRCDOC;
})();"""

_T = {
    "fr": {"closed": "Formulaire fermé", "gone": "Lien invalide", "busy": "Réessayez plus tard",
           "left": "Cette page a tenté de quitter le formulaire.",
           "banner": "Formulaire publié par {org}. N'y saisissez jamais de mot de passe."},
    "en": {"closed": "Form closed", "gone": "Invalid link", "busy": "Try again later",
           "left": "This page tried to leave the form.",
           "banner": "Form published by {org}. Never enter a password here."},
}

_STYLE_MESSAGE = (
    "body{margin:0;background:#f6f6f4;color:#1c1c1a;font-family:system-ui,-apple-system,"
    "Segoe UI,Roboto,sans-serif;line-height:1.5}.w{max-width:560px;margin:0 auto;"
    "padding:48px 18px}h1{font-size:24px;margin:0 0 8px}")


def langue(accept_language: Optional[str]) -> str:
    return "fr" if (accept_language or "fr").strip().lower()[:2] != "en" else "en"


def _js(v) -> str:
    """Une valeur JS sûre DANS un `<script>` : aucun `<` brut (ni `</script>`, ni
    `<!--`), ni séparateur de ligne Unicode."""
    return (json.dumps(v, ensure_ascii=False).replace("<", "\\u003c")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def srcdoc(page: str) -> str:
    """Le document du cadre : SA politique et le pont D'ABORD — rien de l'auteur ne
    s'exécute avant — puis la page telle qu'écrite."""
    return (f'<meta http-equiv="Content-Security-Policy" content="{html.escape(_CSP_CADRE)}">'
            f"<script>{PONT}</script>{page}")


def hote(servie: dict, url_envoi: str, lang: str, corps_max: int) -> str:
    e = html.escape
    js = _HOTE_JS % {"url": _js(url_envoi), "srcdoc": _js(srcdoc(servie["page"])),
                     "parti": _js(_T[lang]["left"]), "max": corps_max}
    return (f"<!DOCTYPE html><html lang={lang}><head><meta charset=utf-8>"
            '<meta name=viewport content="width=device-width, initial-scale=1">'
            f"<meta name=robots content=\"noindex,nofollow\"><title>{e(servie.get('title') or '')}</title>"
            "<style>html,body{margin:0;height:100%}body{display:flex;flex-direction:column}"
            "#b{margin:0;padding:6px 12px;background:#f6f6f4;color:#1c1c1a;"
            "font:13px/1.4 system-ui,sans-serif}iframe{border:0;display:block;"
            "width:100%;flex:1}</style></head><body>"
            # Hors du cadre, donc hors de portée des scripts de l'auteur : qui publie.
            f"<p id=b>{e(_T[lang]['banner'].format(org=servie.get('org_name') or '?'))}</p>"
            '<iframe id=p sandbox="allow-scripts allow-forms" referrerpolicy=no-referrer '
            f'title="{e(servie.get("title") or "Form")}"></iframe>'
            f"<script>{js}</script></body></html>")


def message(lang: str, titre_cle: str, texte: str) -> str:
    e = html.escape
    titre = _T[lang].get(titre_cle, titre_cle)
    return (f"<!DOCTYPE html><html lang={lang}><head><meta charset=utf-8>"
            '<meta name=viewport content="width=device-width, initial-scale=1">'
            f"<meta name=robots content=\"noindex,nofollow\"><title>{e(titre)}</title>"
            f"<style>{_STYLE_MESSAGE}</style></head><body><div class=w><h1>{e(titre)}</h1>"
            f"<p>{e(texte)}</p></div></body></html>")
