"""Le worker d'extraction (#298, barreau 3) — la boucle qui vide la file.

Deux propriétés valent tout le reste ici, et aucune ne se lit dans le code :

1. **un fichier ne peut pas bloquer la file** — quoi qu'il arrive à l'un, les autres
   passent, et il ne revient pas indéfiniment ;
2. **la boucle est SÉPARÉE de l'indexation sémantique** — parce que l'extraction ne
   dépend d'aucun service tiers, alors que `run_embed_loop` sort d'emblée sans clé
   Mistral. Les greffer ensemble rendrait l'extraction muette sur un déploiement sans
   clé, sous le symptôme « la recherche ne trouve rien », sans erreur nulle part.

Le SQL de la file est couvert par `test_project_file_texts.py` (vrai PostgreSQL) ; ici
on exerce l'orchestration, par stubs — c'est la LOGIQUE qui est en jeu.
"""
from __future__ import annotations

import pytest

from oto_mcp import file_extract, file_extract_worker as w


class _FauxDb:
    """Un store minimal : la file d'un côté, ce qui a été écrit de l'autre."""

    def __init__(self, fichiers):
        self.file = list(fichiers)
        self.ecrits = []

    def files_pending_extraction(self, limit=20, sauf=()):
        return [f for f in self.file if f["id"] not in sauf][:limit]

    def save_extracted_text(self, file_id, *, status, text="", pages=None, detail=""):
        self.ecrits.append({"file_id": file_id, "status": status,
                            "text": text, "pages": pages, "detail": detail})
        # Comme en vrai : écrire un résultat sort le fichier de la file.
        self.file = [f for f in self.file if int(f["id"]) != int(file_id)]


def _fichier(fid, nom="notes.txt", mime="text/plain"):
    return {"id": fid, "project_id": 1, "s3_key": f"p/{fid}", "filename": nom,
            "mime": mime, "size_bytes": 1000, "created_by": f"u{fid}"}


@pytest.fixture
def store(monkeypatch):
    """Deux fichiers lisibles et une image — le lot mixte du régime nominal.

    ⚠️ Les noms sont COHÉRENTS avec les octets que le stub sert (du texte). Un premier
    jet nommait ces fichiers `.pdf` tout en leur servant du texte brut : le lot rendait
    alors des `failed` parfaitement légitimes, et le test accusait le worker d'un
    défaut qui était le sien."""
    faux = _FauxDb([_fichier(1), _fichier(2, "brief.md", "text/markdown"),
                    _fichier(3, "capture.png", "image/png")])
    monkeypatch.setattr(w, "db", faux)
    return faux


def _octets(monkeypatch, par_cle=None, leve=None):
    """Stub du stockage — le worker l'importe paresseusement, on patche le module."""
    from oto_mcp import media_store

    def _fetch(key, **k):
        if leve is not None:
            raise leve
        return (par_cle or {}).get(key, b"du texte parfaitement lisible et assez long")

    monkeypatch.setattr(media_store, "fetch_object", _fetch)


# ── le tour nominal ──────────────────────────────────────────────────────────

def test_a_batch_empties_the_queue(store, monkeypatch):
    _octets(monkeypatch)
    traites, extraits = w._extract_batch(set())

    assert traites == 3
    assert {e["file_id"] for e in store.ecrits} == {1, 2, 3}
    assert store.file == []


def test_refusals_are_written_too_or_the_file_never_leaves(store, monkeypatch):
    """Le point de conception du barreau 2, exercé par le worker : un refus s'écrit,
    sinon le fichier revient à chaque tour pour un travail qui ne réussira jamais."""
    _octets(monkeypatch, {"p/3": b"\x89PNG\r\n\x1a\n" + b"0" * 100})
    w._extract_batch(set())

    png = next(e for e in store.ecrits if e["file_id"] == 3)
    assert png["status"] == file_extract.UNSUPPORTED
    assert store.file == [], "même refusé, un fichier sort de la file"


def test_un_fichier_sans_place_reste_en_file_sans_compter_d_essai(store, monkeypatch):
    """`busy` : rien n'a été lu, donc rien ne s'écrit — le prochain tour le reprend."""
    _octets(monkeypatch)
    monkeypatch.setattr(w.file_extract, "extract",
                        lambda *a, **_: file_extract.Extraction(file_extract.BUSY))
    assert w._extract_batch(set()) == (0, 0)
    assert store.ecrits == [] and len(store.file) == 3


def test_un_fichier_occupe_ne_retient_pas_les_suivants(monkeypatch):
    """Un lot entier sans place laisse passer le reste de la file, puis revient."""
    n = w._BATCH
    faux = _FauxDb([_fichier(i) for i in range(1, 2 * n + 1)])
    monkeypatch.setattr(w, "db", faux)
    _octets(monkeypatch)
    pris, libre = [], []

    def _extract(data, nom, mime, *, compte):
        pris.append(compte)
        occupe = not libre and int(compte[1:]) <= n
        return file_extract.Extraction(file_extract.BUSY if occupe else file_extract.OK, "x")

    monkeypatch.setattr(w.file_extract, "extract", _extract)
    occupes: set[int] = set()
    assert w._extract_batch(occupes) == (0, 0)
    assert w._extract_batch(occupes) == (n, n), "les suivants passent au tour d'après"
    assert {e["file_id"] for e in faux.ecrits} == set(range(n + 1, 2 * n + 1))
    libre.append(True)
    assert w._extract_batch(occupes) == (n, n), "puis les occupés reviennent"
    assert faux.file == [] and occupes == set()
    assert pris[:n] == [f"u{i}" for i in range(1, n + 1)], "lus au nom de qui les a déposés"


def test_un_fichier_sans_deposant_connu_compte_pour_son_projet(monkeypatch):
    monkeypatch.setattr(w, "db", _FauxDb([{**_fichier(1), "created_by": None}]))
    _octets(monkeypatch)
    vus = []
    monkeypatch.setattr(w.file_extract, "extract", lambda *a, compte: vus.append(
        compte) or file_extract.Extraction(file_extract.EMPTY))
    w._extract_batch(set())
    assert vus == ["projet:1"]


def test_un_fichier_illisible_sort_de_la_file(store, monkeypatch):
    _octets(monkeypatch)
    monkeypatch.setattr(w.file_extract, "extract",
                        lambda *a, **_: file_extract.Extraction(file_extract.UNREADABLE))
    assert w._extract_batch(set()) == (3, 0)
    assert store.file == [] and not file_extract.is_retryable(file_extract.UNREADABLE)


def test_extracted_count_is_not_the_processed_count(store, monkeypatch):
    """« 40 fichiers traités » ne veut pas dire « 40 fichiers devenus cherchables » —
    les deux chiffres sont distincts pour que le journal ne mente pas."""
    _octets(monkeypatch, {"p/3": b"\x89PNG\r\n\x1a\n" + b"0" * 100})
    traites, extraits = w._extract_batch(set())

    assert traites == 3 and extraits == 2


# ── un fichier ne bloque pas la file ─────────────────────────────────────────

def test_a_storage_failure_is_retryable_not_terminal(store, monkeypatch):
    """Une erreur de TÉLÉCHARGEMENT n'est pas un format non supporté : le stockage
    peut revenir. C'est donc `failed`, reprenable — et borné par `attempts` côté
    base, pas par une boucle infinie."""
    _octets(monkeypatch, leve=RuntimeError("stockage indisponible"))
    traites, extraits = w._extract_batch(set())

    assert traites == 3 and extraits == 0
    assert {e["status"] for e in store.ecrits} == {file_extract.FAILED}
    assert file_extract.is_retryable(file_extract.FAILED)


def test_one_exploding_file_does_not_stop_the_others(store, monkeypatch):
    """La ceinture : même si le traitement d'un fichier lève de façon imprévue, les
    suivants passent. Un fichier qui bloque la file la bloque pour tout le monde."""
    _octets(monkeypatch)
    vrai = w._extract_one

    def _explose(f):
        if int(f["id"]) == 1:
            raise RuntimeError("imprévu")
        return vrai(f)

    monkeypatch.setattr(w, "_extract_one", _explose)
    traites, extraits = w._extract_batch(set())

    assert traites == 3, "le lot est compté en entier"
    assert {e["file_id"] for e in store.ecrits} == {1, 2, 3}, "les autres ont été traités"
    # …et celui qui a levé est ÉCRIT, avec sa raison : sans ligne, il reviendrait à
    # chaque tour (vécu le 30/09/2026). Imprévu = `failed`, reprenable et borné.
    un = next(e for e in store.ecrits if e["file_id"] == 1)
    assert un["status"] == file_extract.FAILED
    assert un["detail"] == "RuntimeError: imprévu"


# ── un fichier qui lève de façon déterministe ne revient pas (gels du 30/09/2026) ──
#
# En prod, cinq fichiers dont le texte portait un NUL faisaient lever l'écriture
# (« PostgreSQL text fields cannot contain NUL (0x00) bytes ») : aucune ligne posée,
# donc toujours en tête de file, retéléchargés et réextraits toutes les 30 s — et rien
# derrière eux ne passait jamais. Le faux store ci-dessous tient la VRAIE file (le
# prédicat de `files_pending_extraction`) et refuse une valeur comme psycopg la refuse
# (son vrai dumper de texte), pour que « ne revient pas » se lise sur deux tours.


class _FileReelle:
    """La file telle que PostgreSQL la sert : un fichier y est tant qu'il n'a pas de
    ligne, ou que sa ligne est un `failed` pas encore épuisé."""

    def __init__(self, fichiers, *, leve_a_l_ecriture=None):
        self.fichiers = list(fichiers)
        self.lignes = {}
        self.leve_a_l_ecriture = leve_a_l_ecriture   # f(status) -> Exception | None

    def files_pending_extraction(self, limit=20, sauf=()):
        from oto_mcp.db.projects import MAX_EXTRACT_ATTEMPTS
        return [f for f in self.fichiers
                if f["id"] not in sauf
                and (f["id"] not in self.lignes
                     or (self.lignes[f["id"]]["status"] == file_extract.FAILED
                         and self.lignes[f["id"]]["attempts"] < MAX_EXTRACT_ATTEMPTS))
                ][:limit]

    def save_extracted_text(self, file_id, *, status, text="", pages=None, detail=""):
        from psycopg.types.string import StrDumper
        if self.leve_a_l_ecriture and (e := self.leve_a_l_ecriture(status)):
            raise e
        for valeur in (status, text, detail):
            StrDumper(str).dump(valeur)          # lève comme psycopg : NUL, surrogate
        avant = self.lignes.get(file_id, {"attempts": 0})["attempts"]
        self.lignes[file_id] = {"status": status, "text": text, "detail": detail,
                                "attempts": avant + 1}


def _pdf_a_nul() -> bytes:
    """Un vrai PDF dont le texte extrait porte un NUL (glyphe codé 0 dans `Tj`)."""
    import io
    pypdf = pytest.importorskip("pypdf")
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    wr = pypdf.PdfWriter()
    page = wr.add_blank_page(width=300, height=200)
    police = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                               NameObject("/Subtype"): NameObject("/Type1"),
                               NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject(
        {NameObject("/F1"): wr._add_object(police)})})
    flux = DecodedStreamObject()
    flux.set_data(b"BT /F1 12 Tf 10 100 Td (Compte rendu\\000 de la reunion du lundi) Tj ET")
    page[NameObject("/Contents")] = wr._add_object(flux)
    buf = io.BytesIO()
    wr.write(buf)
    return buf.getvalue()


def _telechargements(monkeypatch, data):
    """Stub du stockage qui COMPTE les téléchargements : un fichier retraité se voit là."""
    from oto_mcp import media_store
    vus = []

    def _fetch(key, **k):
        vus.append(key)
        return data
    monkeypatch.setattr(media_store, "fetch_object", _fetch)
    return vus


def test_un_texte_a_nul_s_ecrit_purge_et_ne_revient_pas(monkeypatch):
    file = _FileReelle([_fichier(74, "cr.pdf", "application/pdf")])
    monkeypatch.setattr(w, "db", file)
    vus = _telechargements(monkeypatch, _pdf_a_nul())

    assert w._extract_batch(set()) == (1, 1)
    ligne = file.lignes[74]
    assert ligne["status"] == file_extract.OK
    assert ligne["text"] == "Compte rendu de la reunion du lundi", "le NUL est purgé, le reste gardé"

    assert w._extract_batch(set()) == (0, 0), "extrait, il ne revient pas au tour suivant"
    assert vus == ["p/74"], "un seul téléchargement sur deux tours"


def test_la_purge_est_faite_par_l_extraction_pour_tout_format():
    out = file_extract.extract(b"une ligne\x00 de texte assez longue", "notes.txt", compte="s")
    assert out.ok and "\x00" not in out.text


def test_une_valeur_refusee_par_la_base_est_terminale_et_ne_revient_pas(monkeypatch):
    """L'erreur exacte de la prod (le NUL, rendu ici sans la purge : toute AUTRE valeur
    que la base refusera à l'identique suit ce chemin) : le fichier est marqué
    `unstorable` avec sa raison, et le tour suivant ne le retélécharge pas."""
    file = _FileReelle([_fichier(75)])
    monkeypatch.setattr(w, "db", file)
    vus = _telechargements(monkeypatch, b"peu importe")
    monkeypatch.setattr(w.file_extract, "extract", lambda *a, **_: file_extract.Extraction(
        file_extract.OK, "un texte\x00 que la base refuse"))

    assert w._extract_batch(set()) == (1, 0)
    ligne = file.lignes[75]
    assert ligne["status"] == file_extract.UNSTORABLE
    assert ligne["detail"] == ("DataError: PostgreSQL text fields cannot contain "
                               "NUL (0x00) bytes")
    assert not file_extract.is_retryable(file_extract.UNSTORABLE)

    assert w._extract_batch(set()) == (0, 0)
    assert vus == ["p/75"], "marqué en échec définitif, il n'est plus repris"


def test_un_texte_non_encodable_est_terminal_aussi(monkeypatch):
    file = _FileReelle([_fichier(76)])
    monkeypatch.setattr(w, "db", file)
    _telechargements(monkeypatch, b"peu importe")
    monkeypatch.setattr(w.file_extract, "extract", lambda *a, **_: file_extract.Extraction(
        file_extract.OK, "un surrogate " + chr(0xD800) + " isolé"))

    w._extract_batch(set())
    assert file.lignes[76]["status"] == file_extract.UNSTORABLE
    assert file.lignes[76]["detail"].startswith("UnicodeEncodeError: ")


def test_une_base_injoignable_n_est_pas_un_echec_definitif(monkeypatch):
    """Une panne qui passera reste reprenable (`failed`, borné par `attempts`) : la
    marquer terminale perdrait le fichier pour un incident d'infrastructure."""
    import psycopg
    premier = []

    def _leve(status):
        if not premier:
            premier.append(status)
            return psycopg.OperationalError("connexion perdue")
        return None

    file = _FileReelle([_fichier(77)], leve_a_l_ecriture=_leve)
    monkeypatch.setattr(w, "db", file)
    _telechargements(monkeypatch, b"du texte parfaitement lisible et assez long")

    assert w._extract_batch(set()) == (1, 0)
    assert file.lignes[77]["status"] == file_extract.FAILED
    assert file.lignes[77]["detail"] == "OperationalError: connexion perdue"
    assert w._extract_batch(set()) == (1, 1), "reprenable : il repasse, et réussit"


def test_un_echec_qui_ne_peut_pas_s_ecrire_laisse_le_fichier_en_file(monkeypatch):
    """Si même l'échec ne s'écrit pas (base tombée), le fichier reste à traiter — et
    les autres du lot passent quand même."""
    import psycopg
    file = _FileReelle([_fichier(78), _fichier(79)],
                       leve_a_l_ecriture=lambda status: None)
    monkeypatch.setattr(w, "db", file)
    _telechargements(monkeypatch, b"du texte parfaitement lisible et assez long")
    vrai = w._extract_one

    def _base_tombee(f):
        if int(f["id"]) == 78:
            file.leve_a_l_ecriture = lambda status: psycopg.OperationalError("base tombée")
            raise psycopg.OperationalError("base tombée")
        file.leve_a_l_ecriture = lambda status: None
        return vrai(f)

    monkeypatch.setattr(w, "_extract_one", _base_tombee)
    assert w._extract_batch(set()) == (2, 1)
    assert 78 not in file.lignes and 79 in file.lignes
    assert [f["id"] for f in file.files_pending_extraction()] == [78]


def test_a_3_mb_file_is_read_under_the_project_file_cap(monkeypatch):
    """La lecture passait `fetch_object` SANS `max_bytes` : elle retombait sur le
    plafond d'une IMAGE (2 Mo), si bien que tout fichier de projet plus gros finissait
    `failed / object_too_large` — alors que le dépôt en accepte 25. Le vrai
    `fetch_object` est exercé ici, seul le client S3 est un faux."""
    import io

    from oto_mcp import media_store

    texte = b"une ligne de texte lisible\n" * (3 * 1024 * 1024 // 27 + 1)
    assert len(texte) > 3 * 1024 * 1024

    class _S3:
        def head_object(self, **kw):
            return {"ContentLength": len(texte)}

        def get_object(self, **kw):
            return {"Body": io.BytesIO(texte)}

    monkeypatch.setattr(media_store, "_get_client", lambda: _S3())
    monkeypatch.setattr(media_store, "_bucket", lambda: "media-test")
    monkeypatch.delenv("OTO_MCP_S3_MAX_IMAGE_BYTES", raising=False)
    monkeypatch.delenv("OTO_MCP_UPLOAD_MAX_BYTES", raising=False)
    faux = _FauxDb([_fichier(1)])
    monkeypatch.setattr(w, "db", faux)

    assert w._extract_one(_fichier(1)) == file_extract.OK, faux.ecrits
    assert faux.ecrits[0]["detail"] != "object_too_large"


def test_an_empty_queue_is_a_cheap_no_op(monkeypatch):
    monkeypatch.setattr(w, "db", _FauxDb([]))
    assert w._extract_batch(set()) == (0, 0)


# ── la boucle est bien séparée de l'indexation sémantique ────────────────────

def test_the_loop_is_registered_independently_of_the_embed_worker(monkeypatch):
    """⚠️ L'invariant qui motive tout ce module. `embed_worker.run_embed_loop` sort
    d'emblée sans `MISTRAL_API_KEY` ; l'extraction, elle, ne dépend d'aucun service
    tiers. Les deux boucles doivent donc être montées séparément — sinon un
    déploiement sans clé perd la recherche de fichiers en silence.

    On le vérifie sur la COMPOSITION (`boucles_de_fond`, où le montage vit depuis le
    10/09/2026) plutôt que sur un texte : chaque boucle y a son entrée et son
    interrupteur, et éteindre l'une ne doit pas éteindre l'autre. Un futur
    « factorisons les deux boucles » doit faire rougir quelque chose."""
    from oto_mcp import boucles_de_fond, embed_worker

    monkeypatch.setenv("OTO_ENV", "prod")
    monkeypatch.delenv("OTO_SENTRY_ENV", raising=False)
    monkeypatch.delenv("OTO_FILE_EXTRACT_WORKER_ENABLED", raising=False)
    monkeypatch.setenv("OTO_EMBED_WORKER_ENABLED", "0")
    composees = boucles_de_fond.composer()
    assert w.run_extract_loop in composees
    assert embed_worker.run_embed_loop not in composees

    monkeypatch.setenv("OTO_EMBED_WORKER_ENABLED", "1")
    monkeypatch.setenv("OTO_FILE_EXTRACT_WORKER_ENABLED", "0")
    composees = boucles_de_fond.composer()
    assert embed_worker.run_embed_loop in composees
    assert w.run_extract_loop not in composees, (
        "la boucle doit avoir SON opt-out, pas partager celui de l'embedding")


def test_the_worker_never_imports_embeddings():
    """Corollaire vérifiable : rien dans ce module ne doit dépendre du sémantique —
    sans quoi le couplage reviendrait par l'import plutôt que par le montage."""
    from pathlib import Path
    src = Path(w.__file__).read_text()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "embeddings" not in code.split('"""')[-1]
