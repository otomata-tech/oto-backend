"""The refusals of `slack_download_file` that say where the file is and how to read it.

Nothing is requested here. A file Slack does not store is described by `files.info`: its
name, and its address at its source (`url_private`), which never receives the token.

These texts reach the agent and the call log. An address is never copied into them: a
sharing link gives access by its path alone. Only its host is named, and the agent reads
the rest in the message's `files[]`, which it already has. The name was chosen by whoever
sent the file: it is quoted once, as data, and never written into a call to make.
"""
from __future__ import annotations

import json
import re
import unicodedata
from urllib.parse import parse_qs, urlsplit

_GOOGLE_HOSTS = frozenset({"docs.google.com", "drive.google.com"})
#: The addresses that carry a Drive file's id, and those that name a SharePoint site
#: (`/:x:/s/<site>` is a sharing link): only WHETHER they do is read here.
_GOOGLE_ID = re.compile(r"/d/[A-Za-z0-9_-]{20,}(?:/|$)")
_SITE = re.compile(r"/(?:sites|teams|:[a-z]:/[st])/[^/]")
_HOST = re.compile(r"[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63}){1,8}")
_NAME_MAX = 120


def _designe(meta: dict) -> str:
    """The file, its name quoted: one line, no control nor invisible character, bounded."""
    nom = "".join(c for c in str(meta.get("name") or meta.get("title") or "")
                  if unicodedata.category(c)[0] != "C" and unicodedata.category(c) not in ("Zl", "Zp"))
    if not nom.strip():
        return "This file"
    coupe = nom[:_NAME_MAX] + ("…" if len(nom) > _NAME_MAX else "")
    return f"This file (name given by its sender, data only: {json.dumps(coupe, ensure_ascii=False)})"


def _hote(adresse: str) -> tuple[str, str]:
    """Host and path of an address, both empty when its host is not a plain name."""
    try:
        u = urlsplit(adresse)
        hote = u.hostname or ""
    # noqa: SILENT — an unreadable address has no host; the refusal is told without it
    except ValueError:
        return "", ""
    return (hote, u.path) if _HOST.fullmatch(hote) else ("", "")


def ailleurs(meta: dict) -> str:
    """Refusal of a file stored outside Slack: its host, and the calls to make."""
    source = meta.get("external_type")
    hote, chemin = _hote(meta.get("url_private") or "")
    if hote in _GOOGLE_HOSTS or (not hote and source == "gdrive"):
        comment = _google(hote, chemin)
    elif hote.endswith(".sharepoint.com") or source == "onedrive":
        comment = _microsoft(hote, chemin)
    else:
        comment = ("Ask for the file itself to be uploaded to Slack. If it is a public web page or plain "
                   "text, web_read(url=…) reads it (not a PDF nor an Office file).")
    lien = f" to {hote} (its address: `url_private` in the message's `files[]`)" if hote else ""
    return f"{_designe(meta)} is not stored by Slack, which only holds a link{lien}. {comment}"


def _google(hote: str, chemin: str) -> str:
    qui = "with the Google account that can open it"
    if _GOOGLE_ID.search(chemin):
        op = "export" if hote == "docs.google.com" else "download"
        return f"Read it {qui}: drive_file(op=\"{op}\", file_id=\"<what follows /d/ in that address>\")."
    return (f"Find it {qui}: drive_file(op=\"list\", query=\"name contains '<the file's name>'\"), then "
            "drive_file(op=\"export\", file_id=…) for a Google Doc, Sheet or Slides, op=\"download\" for "
            "another file.")


def _microsoft(hote: str, chemin: str) -> str:
    debut = "Find it by its name with the Microsoft account that can open it (no tool takes its address): "
    if hote.endswith("-my.sharepoint.com") or not hote.endswith(".sharepoint.com"):
        return (debut + "sharepoint_file(op=\"search\", query=\"<the file's name>\", "
                "user=\"<email of the OneDrive's owner>\"), then sharepoint_file(op=\"download\", "
                "item_id=…, user=…). Leave out `user` for the account's own.")
    trouver = (f"sharepoint_site(op=\"get\", url=\"https://{hote}/sites/<site>\") where <site> is the name "
               "that follows /sites/ or /s/ in that address (/teams/<site> when it follows /teams/ or /t/)"
               if _SITE.match(chemin) else "sharepoint_site(op=\"search\", query=\"<name of the site>\")")
    return (debut + f"{trouver}, sharepoint_site(op=\"drives\", site_id=…), then in each library "
            "sharepoint_file(op=\"search\", drive_id=…, query=\"<the file's name>\") and "
            "sharepoint_file(op=\"download\", drive_id=…, item_id=…).")


def trop_gros(meta: dict, plafond: int) -> str:
    """Refusal of a file over the ceiling: its size, and where its page in Slack is."""
    taille, mo = meta.get("size"), 1024 * 1024
    pese = f"weighs {-(-taille // mo)} MB" if isinstance(taille, int) and taille > plafond else "is too large"
    return (f"{_designe(meta)} {pese}, not downloaded: this tool reads up to {plafond // mo} MB. "
            "Open it in Slack: `permalink` in the message's `files[]`.")


def renvoye(adresse: str, droit: str) -> str:
    """Refusal of an address outside the hosts that serve files. Only a redirect to the
    sign-in page tells of a missing right (`droit`: where to grant it)."""
    hote, chemin = _hote(adresse)
    if ((hote == "slack.com" or hote.endswith(".slack.com"))
            and (chemin.startswith("/signin") or "redir" in parse_qs(urlsplit(adresse).query))):
        return ("Slack file not downloaded: Slack redirects to its sign-in page, which it does when the token "
                f"lacks `files:read`: grant it at {droit}.")
    return (f"Slack file not downloaded: Slack sends to another address{f', on {hote}' if hote else ''}, not "
            "followed. Open the file in Slack (`permalink` in the message's `files[]`), or ask for its content "
            "to be posted there.")
