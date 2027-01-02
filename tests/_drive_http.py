"""Un `DriveClient` dont le service Google est le vrai, sur un transport qui sert UN fichier
et note chaque octet rendu."""
from __future__ import annotations

import json
import re
from typing import Optional

import httplib2
from googleapiclient.discovery import build

LIEN = "https://drive.google.com/file/d/f1/view"


class Transport:
    def __init__(self, contenu: bytes, annonce: Optional[int], mime: str) -> None:
        self.contenu, self.annonce, self.mime = contenu, annonce, mime
        self.octets_servis = 0

    def request(self, uri, method="GET", body=None, headers=None, **_):
        if "alt=media" not in uri:
            meta = {"id": "f1", "name": "film.bin", "mimeType": self.mime, "webViewLink": LIEN}
            if self.annonce is not None:
                meta["size"] = str(self.annonce)
            return httplib2.Response({"status": 200}), json.dumps(meta).encode()
        if self.mime.startswith("application/vnd.google-apps"):
            erreur = {"error": {"code": 403, "message": "Only files with binary content can "
                                                        "be downloaded. Use Export."}}
            return httplib2.Response({"status": 403, "content-type": "application/json"}), \
                json.dumps(erreur).encode()
        debut, fin = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", headers["range"]).groups())
        total = len(self.contenu)
        if debut >= total:
            return httplib2.Response({"status": 416, "content-range": f"bytes */{total}"}), b""
        bout = self.contenu[debut:fin + 1]
        self.octets_servis += len(bout)
        return httplib2.Response({
            "status": 206, "content-range": f"bytes {debut}-{debut + len(bout) - 1}/{total}",
        }), bout

    def close(self) -> None:
        pass


def client_drive(contenu: bytes, *, annonce: Optional[int] = -1,
                 mime: str = "application/octet-stream"):
    """`(client, transport)`. `annonce` : la taille que Drive donne ; -1, la vraie ; None,
    aucune."""
    from oto.tools.google.drive.lib.drive_client import DriveClient
    t = Transport(contenu, len(contenu) if annonce == -1 else annonce, mime)
    client = object.__new__(DriveClient)
    client.service = build("drive", "v3", http=t)
    return client, t
