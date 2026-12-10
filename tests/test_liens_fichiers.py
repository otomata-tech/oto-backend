"""Les liens de fichiers servis sous le domaine de l'instance (`liens_fichiers.py`).

Ce que ces tests décrivent, sur le VRAI `media_store` (seul le client S3 est faux) :
- variable ABSENTE : chaque lien reste l'URL présignée, au même appel du même client,
  octet pour octet (`presign_get`, `upload_private`, `presign_partie`, les origines de la
  page d'upload) ;
- variable POSÉE : le lien est `<base>/api/files/<jeton>` (ou `…/part/<jeton>`), aucune
  présignature n'est faite, et le jeton scelle exactement ce que la présignature aurait
  porté, pour la même durée ;
- le jeton se refuse falsifié, expiré, signé d'un autre secret ou du secret lui-même (la
  sous-clé des liens), d'une autre famille, d'une autre origine, ou de forme inattendue ;
- sa durée est bornée à sept jours ;
- une valeur inutilisable de la variable (`http` hors du poste local compris) lève au
  lien, jamais un repli silencieux.
"""
from __future__ import annotations

import base64
import json
import time

import pytest

from oto_mcp import config, liens_fichiers, media_store, upload_tokens

BASE = "https://fichiers.exemple.tld"
CLE = "project-files/7/0123abcd/rapport.pdf"


class _S3:
    """Faux client S3 : enregistre les présignatures et les dépôts."""

    def __init__(self):
        self.presignes: list[tuple] = []
        self.poses: list[dict] = []

    def generate_presigned_url(self, operation, Params, ExpiresIn):
        self.presignes.append((operation, dict(Params), ExpiresIn))
        return f"https://s3.exemple.test/{Params['Bucket']}/{Params['Key']}?X-Amz-Signature=sig"

    def put_object(self, **kw):
        self.poses.append(kw)


@pytest.fixture
def s3(monkeypatch):
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-banc-assez-long")
    monkeypatch.setenv("OTO_MCP_S3_BUCKET", "media-test")
    monkeypatch.setenv("OTO_MCP_S3_ENDPOINT", "https://s3.exemple.test")
    monkeypatch.delenv("OTO_MCP_FILES_BASE_URL", raising=False)
    faux = _S3()
    monkeypatch.setattr(media_store, "_client", faux)
    return faux


def _jeton(url: str) -> str:
    return url.rsplit("/", 1)[1]


# ── Variable absente : rien ne change ─────────────────────────────────────────────

def test_sans_variable_presign_get_presigne_comme_avant(s3):
    url = media_store.presign_get(CLE, expiry=300, download_as="rapport é.pdf",
                                  content_type="application/octet-stream")
    assert url.startswith("https://s3.exemple.test/")
    assert s3.presignes == [("get_object", {
        "Bucket": "media-test", "Key": CLE,
        "ResponseContentType": "application/octet-stream",
        "ResponseContentDisposition": "attachment; filename*=UTF-8''rapport%20%C3%A9.pdf",
    }, 300)]


def test_sans_variable_upload_private_presigne_comme_avant(s3, monkeypatch):
    monkeypatch.setenv("OTO_MCP_S3_PRESIGN_EXPIRY", "1200")
    url = media_store.upload_private("drive-exports", "sub-1", b"%PDF-1.4 ...", "application/pdf",
                                     "a.pdf")
    assert url.startswith("https://s3.exemple.test/")
    [(operation, params, duree)] = s3.presignes
    assert (operation, duree) == ("get_object", 1200)
    assert params == {"Bucket": "media-test", "Key": s3.poses[0]["Key"]}


def test_sans_variable_une_partie_se_presigne_comme_avant(s3):
    url = media_store.presign_partie("project-files/7/x/v.mp4", "UP-1", 3, 4096, expiry=3600)
    assert url.startswith("https://s3.exemple.test/")
    assert s3.presignes == [("upload_part", {
        "Bucket": "media-test", "Key": "project-files/7/x/v.mp4", "UploadId": "UP-1",
        "PartNumber": 3, "ContentLength": 4096}, 3600)]


def test_sans_variable_les_origines_de_depot_sont_celles_du_stockage(s3):
    assert media_store.origines_de_depot() == ["https://media-test.s3.exemple.test",
                                               "https://s3.exemple.test"]


def test_une_variable_vide_vaut_une_variable_absente(s3, monkeypatch):
    monkeypatch.setenv("OTO_MCP_FILES_BASE_URL", "  ")
    assert not liens_fichiers.actif()
    assert media_store.presign_get(CLE).startswith("https://s3.exemple.test/")


# ── Variable posée : le lien de l'instance ────────────────────────────────────────

@pytest.fixture
def base(s3, monkeypatch):
    monkeypatch.setenv("OTO_MCP_FILES_BASE_URL", BASE + "/")
    return s3


def test_avec_variable_presign_get_rend_un_lien_de_l_instance(base):
    avant = int(time.time())
    url = media_store.presign_get(CLE, expiry=300, download_as="rapport.pdf",
                                  content_type="application/octet-stream")
    assert url.startswith(f"{BASE}/api/files/") and "/part/" not in url
    assert base.presignes == []                     # aucune présignature : rien ne sort
    cible = liens_fichiers.lire(_jeton(url), liens_fichiers.LECTURE)
    assert cible == {"Key": CLE, "ResponseContentType": "application/octet-stream",
                     "ResponseContentDisposition": "attachment; filename*=UTF-8''rapport.pdf"}
    exp = upload_tokens.verify(_jeton(url), typ=liens_fichiers.LECTURE.typ,
                               cle=liens_fichiers._cle())["exp"]
    assert avant + 300 <= exp <= int(time.time()) + 300   # la durée de la présignature


def test_avec_variable_upload_private_rend_un_lien_de_l_instance(base):
    url = media_store.upload_private("drive-exports", "sub-1", b"%PDF-1.4 ...",
                                     "application/pdf", "a.pdf")
    assert url.startswith(f"{BASE}/api/files/")
    assert base.presignes == []
    assert liens_fichiers.lire(_jeton(url), liens_fichiers.LECTURE) == {
        "Key": base.poses[0]["Key"]}


def test_avec_variable_presign_fichier_projet_scelle_type_et_disposition(base):
    url = media_store.presign_fichier_projet(CLE, "application/pdf", "rapport.pdf")
    assert liens_fichiers.lire(_jeton(url), liens_fichiers.LECTURE) == {
        "Key": CLE, "ResponseContentType": "application/pdf"}


def test_avec_variable_une_partie_rend_un_lien_de_l_instance(base):
    url = media_store.presign_partie("project-files/7/x/v.mp4", "UP-1", 3, 4096, expiry=3600)
    assert url.startswith(f"{BASE}/api/files/part/")
    assert base.presignes == []
    assert liens_fichiers.lire(_jeton(url), liens_fichiers.PARTIE) == {
        "Key": "project-files/7/x/v.mp4", "UploadId": "UP-1", "PartNumber": 3,
        "ContentLength": 4096}


def test_avec_variable_la_page_d_upload_n_ouvre_que_l_origine_des_liens(base):
    assert media_store.origines_de_depot() == [BASE]


@pytest.mark.parametrize("valeur", ["fichiers.exemple.tld", "ftp://fichiers.exemple.tld",
                                    "https://", "https://fichiers.exemple.tld/prefixe",
                                    "https://fichiers.exemple.tld/?x=1",
                                    "https://fichiers.exemple.tld/#f",
                                    "http://fichiers.exemple.tld",
                                    "https://u:p@fichiers.exemple.tld"])
def test_une_variable_inutilisable_leve_au_lien(s3, monkeypatch, valeur):
    monkeypatch.setenv("OTO_MCP_FILES_BASE_URL", valeur)
    with pytest.raises(RuntimeError):
        config.files_base_url()
    with pytest.raises(media_store.MediaError) as e:
        media_store.presign_get(CLE)
    assert e.value.code == "presign_failed"
    assert s3.presignes == []                       # aucun repli sur le stockage


@pytest.mark.parametrize("valeur", ["http://localhost:8000", "http://127.0.0.1:8000"])
def test_http_n_est_admis_que_sur_le_poste_local(s3, monkeypatch, valeur):
    monkeypatch.setenv("OTO_MCP_FILES_BASE_URL", valeur)
    assert media_store.presign_get(CLE).startswith(f"{valeur}/api/files/")


# ── Le jeton ──────────────────────────────────────────────────────────────────────

def test_le_jeton_expire(base, monkeypatch):
    url = media_store.presign_get(CLE, expiry=60)
    assert liens_fichiers.lire(_jeton(url), liens_fichiers.LECTURE) is not None
    plus_tard = time.time() + 61
    monkeypatch.setattr(upload_tokens.time, "time", lambda: plus_tard)
    assert liens_fichiers.lire(_jeton(url), liens_fichiers.LECTURE) is None


def test_un_jeton_falsifie_se_refuse(base):
    jeton = _jeton(media_store.presign_get(CLE))
    charge, signature = jeton.split(".")
    donnees = json.loads(base64.urlsafe_b64decode(charge + "=" * (-len(charge) % 4)))
    donnees["target"]["Key"] = "project-files/8/autre/secret.pdf"
    autre = base64.urlsafe_b64encode(json.dumps(donnees).encode()).rstrip(b"=").decode()
    assert liens_fichiers.lire(f"{autre}.{signature}", liens_fichiers.LECTURE) is None
    assert liens_fichiers.lire(jeton[:-2] + ("AA" if jeton[-2:] != "AA" else "BB"),
                               liens_fichiers.LECTURE) is None
    assert liens_fichiers.lire("", liens_fichiers.LECTURE) is None
    assert liens_fichiers.lire("pas-un-jeton", liens_fichiers.LECTURE) is None


def test_un_jeton_d_un_autre_secret_se_refuse(base, monkeypatch):
    jeton = _jeton(media_store.presign_get(CLE))
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "un-autre-secret-de-banc")
    assert liens_fichiers.lire(jeton, liens_fichiers.LECTURE) is None


def test_un_jeton_ne_s_ouvre_que_dans_sa_famille(base):
    lecture = _jeton(media_store.presign_get(CLE))
    partie = _jeton(media_store.presign_partie(CLE, "UP-1", 1, 10, expiry=60))
    assert liens_fichiers.lire(lecture, liens_fichiers.PARTIE) is None
    assert liens_fichiers.lire(partie, liens_fichiers.LECTURE) is None
    # Un jeton d'upload signé (même secret, autre `typ`) n'ouvre aucun fichier.
    upload, _ = upload_tokens.sign("sub-1", None, {"Key": CLE}, typ="upload")
    assert liens_fichiers.lire(upload, liens_fichiers.LECTURE) is None


def _signe(cible: dict, famille=liens_fichiers.LECTURE, **kw) -> str:
    """Un jeton de lien signé à la main, de la sous-clé des liens par défaut."""
    kw.setdefault("cle", liens_fichiers._cle())
    return upload_tokens.sign(None, None, cible, typ=famille.typ, **kw)[0]


def test_un_jeton_de_forme_inattendue_se_refuse(base):
    assert liens_fichiers.lire(_signe({"aud": BASE, "Key": CLE}),
                               liens_fichiers.LECTURE) == {"Key": CLE}   # le témoin
    assert liens_fichiers.lire(_signe({"aud": BASE, "Key": CLE, "Bucket": "autre-seau"}),
                               liens_fichiers.LECTURE) is None
    assert liens_fichiers.lire(_signe({"aud": BASE, "Key": CLE, "UploadId": "U"},
                                      liens_fichiers.PARTIE), liens_fichiers.PARTIE) is None
    assert liens_fichiers.lire(_signe(["pas", "un", "objet"]), liens_fichiers.LECTURE) is None


def test_un_jeton_signe_du_secret_lui_meme_se_refuse(base):
    """La sous-clé sépare les liens des autres jetons du même secret (states OAuth,
    uploads, relais) : un jeton bien formé, de la bonne famille et de la bonne origine,
    mais signé du secret, n'ouvre rien."""
    jeton = _signe({"aud": BASE, "Key": CLE}, cle=None)
    assert liens_fichiers.lire(jeton, liens_fichiers.LECTURE) is None


def test_un_lien_ne_s_ouvre_que_sous_l_origine_qui_l_a_rendu(base, monkeypatch):
    """Deux instances qui partagent le secret n'ouvrent pas les liens l'une de l'autre."""
    jeton = _jeton(media_store.presign_get(CLE))
    monkeypatch.setenv("OTO_MCP_FILES_BASE_URL", "https://fichiers.autre-instance.tld")
    assert liens_fichiers.lire(jeton, liens_fichiers.LECTURE) is None
    assert liens_fichiers.lire(_signe({"Key": CLE}), liens_fichiers.LECTURE) is None


def test_sans_variable_aucun_lien_ne_s_ouvre(base, monkeypatch):
    jeton = _jeton(media_store.presign_get(CLE))
    monkeypatch.delenv("OTO_MCP_FILES_BASE_URL")
    assert liens_fichiers.lire(jeton, liens_fichiers.LECTURE) is None


@pytest.mark.parametrize("duree", [0, -1, liens_fichiers.DUREE_MAX_S + 1])
def test_la_duree_d_un_lien_est_bornee(base, monkeypatch, duree):
    with pytest.raises(ValueError):
        liens_fichiers.lien(liens_fichiers.LECTURE, {"Bucket": "b", "Key": CLE}, expiry=duree)
    monkeypatch.setenv("OTO_MCP_S3_PRESIGN_EXPIRY", str(liens_fichiers.DUREE_MAX_S + 1))
    with pytest.raises(media_store.MediaError) as e:
        media_store.presign_get(CLE)
    assert e.value.code == "presign_failed"
    assert base.presignes == []                     # aucun repli sur le stockage


def test_une_duree_de_sept_jours_passe(base):
    assert liens_fichiers.lien(liens_fichiers.LECTURE, {"Bucket": "b", "Key": CLE},
                               expiry=liens_fichiers.DUREE_MAX_S)


def test_un_lien_ne_scelle_que_les_parametres_de_sa_famille(base):
    with pytest.raises(ValueError):
        liens_fichiers.lien(liens_fichiers.LECTURE,
                            {"Bucket": "b", "Key": CLE, "VersionId": "v1"}, expiry=60)
