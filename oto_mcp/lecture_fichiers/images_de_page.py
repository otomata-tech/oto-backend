"""Les images de page d'un PDF scanné. **Joué dans le processus jetable seulement**
(`fils.py`) : la porte est `file_extract.page_images`."""
from __future__ import annotations

import io
from typing import Optional

#: Les premiers octets d'un fichier JPEG.
_JPEG = b"\xff\xd8\xff"


def _filtres(x) -> list[str]:
    f = x.get("/Filter")
    if f is None:
        return []
    f = f.get_object()
    return [str(v.get_object()) for v in f] if isinstance(f, list) else [str(f)]


def jpeg_des_pages(data: bytes, *, max_pages: int,
                   max_octets: int) -> tuple[Optional[list], Optional[str]]:
    """Les images de page d'un PDF scanné, en JPEG tels que le PDF les porte : `(images,
    None)`, ou `(None, raison)` dès qu'une page ne se rend pas ainsi.

    Pur pypdf, sans Pillow : seul un flux `/Filter /DCTDecode` (sans autre filtre) est
    un fichier JPEG tel quel — on en lit les octets ENCODÉS (`_data`), jamais décodés.
    CCITTFax, JBIG2, JPX ou des pixels bruts (Flate) demanderaient un moteur de rendu
    que le paquet n'embarque pas : le scan reste alors en URL, raison dite."""
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data))
        if getattr(reader, "is_encrypted", False):
            reader.decrypt("")
        n = len(reader.pages)
        if n > max_pages:
            return None, (f"scanned PDF of {n} pages, over the {max_pages} pages "
                          "served as images")
        images, total = [], 0
        for i, page in enumerate(reader.pages, start=1):
            ressources = (page.get("/Resources") or {})
            ressources = ressources.get_object() if ressources else {}
            xobjets = ressources.get("/XObject")
            xobjets = xobjets.get_object() if xobjets is not None else {}
            for ref in xobjets.values():
                x = ref.get_object()
                if x.get("/Subtype") != "/Image":
                    continue
                filtres = _filtres(x)
                if filtres != ["/DCTDecode"]:
                    return None, (f"page {i} image is encoded "
                                  f"{'+'.join(filtres) or 'raw'}, not JPEG: it cannot "
                                  "be rendered without an imaging engine")
                octets = bytes(x._data)
                if not octets.startswith(_JPEG):
                    return None, f"page {i} image is not a readable JPEG stream"
                total += len(octets)
                if total > max_octets:
                    return None, (f"page images over the "
                                  f"{max_octets // 1_000_000} MB served as image "
                                  "content")
                images.append(octets)
    except MemoryError:
        raise
    # noqa: SILENT — PDF illisible : la raison nommée est rendue à l'appelant
    except Exception as e:
        return None, f"page images unreadable ({type(e).__name__})"
    if not images:
        return None, "no page image found in this PDF"
    return images, None
