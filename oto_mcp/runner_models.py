"""Le catalogue des modèles qu'un agent hébergé peut déclarer — et leur FAMILLE.

Un agent (déclencheur, flotte) nomme un modèle ; le travail qu'il produit emporte
ce modèle ET sa famille. La famille est ce qui ROUTE : un worker ne réserve que
les travaux d'une famille qu'il sait servir, c'est-à-dire du dépôt de clé qu'il
nomme au claim (`provider`, cf. `runner_jobs._cle_de_modele`). Les deux mots
coïncident à dessein — la famille EST le nom du dépôt.

⚠️ **Un travail SANS famille, un worker de plateforme l'arrête à la réservation**
(`runner_jobs._SANS_MODELE`), et un déclencheur sans modèle n'en enfile plus — sa
livraison est refusée sur `motif_sans_famille` (21/10/2026).

⚠️ **Le catalogue refuse à l'ÉCRITURE, jamais à la lecture.** Une valeur inconnue
déjà en base (une flotte déclarée avec un modèle libre avant ce lot) se lit
toujours, mais aucun travail ne part sur elle : l'agent est arrêté sur un motif qui
nomme le modèle (`motif_sans_famille`), jamais servi par un autre.

Pur : aucune dépendance (hors la bibliothèque standard), pour que la base comme les
capacités puissent le lire.
"""
from __future__ import annotations

import logging
from typing import NamedTuple, Optional

log = logging.getLogger(__name__)


class Modele(NamedTuple):
    id: str
    label: str
    family: str
    #: L'effort de réflexion PAR DÉFAUT du modèle catalogué (14/09/2026). Un agent ou un
    #: passage peut en déclarer un autre parmi `efforts_admis` (29/11/2026, `charge`).
    #: `None` = le fournisseur applique son défaut, comme avant ce champ.
    effort: Optional[str] = None
    #: Le plafond de COMPLÉTION d'un tour — propriété du modèle comme l'effort, parce que
    #: le raisonnement partage ce plafond avec la réponse (14/09/2026). Mesuré au
    #: banc : mistral-medium-2604 en `high` monte à 6 964 jetons de
    #: complétion par tour (p90 3 968). `None` = le worker garde le sien.
    #: ⚠️ Un modèle qui RAISONNE (un effort autre que `none`) en déclare un : le worker
    #: lève sans lui (oto-runner `agent_llm_openai.plafond_de_sortie`).
    max_output_tokens: Optional[int] = None
    #: Les hôtes OpenRouter AUTORISÉS pour ce modèle, dans l'ordre de préférence
    #: (`provider.order` + `provider.only`, slugs d'endpoint OpenRouter : `deepinfra/fp8`).
    #: Propriété du modèle comme l'effort : un même id est servi par des dizaines d'hôtes,
    #: à des prix qui vont du simple au décuple et en quantifications différentes (fp4).
    #: Les épingler rend le tour PRÉVISIBLE — même qualité, et un prix borné par le plus
    #: cher de la liste (le tour est journalisé à SON coût réel, `tours_au_cout`). Vide =
    #: le fournisseur route où il veut (toute autre famille).
    providers: tuple[str, ...] = ()


#: ⚠️ L'ORDRE est la préférence : le modèle proposé par défaut est le premier
#: modèle SERVI de cette liste (cf. `catalogue`). Aucun n'est marqué en dur.
MODELES: tuple[Modele, ...] = (
    # Le modèle COURANT de chaque tier EN TÊTE (5.6 depuis le 22/12/2026 ; Haiku 5.5 est le
    # Haiku courant) : chaque modèle précède son prédécesseur, parce que le défaut proposé
    # est le premier servi ET que `repli_api` prend le premier modèle `anthropic` qui porte
    # le tier (`sub:opus` -> `claude-opus-5-6`).
    # Haiku 5.5 accepte `output_config.effort` (`low` à `max`, défaut `medium` —
    # documentation Anthropic) : pas de `none`, contrairement à Haiku 4.5.
    Modele("claude-sonnet-5-6", "Claude Sonnet 5.6", "anthropic"),
    Modele("claude-opus-5-6", "Claude Opus 5.6", "anthropic"),
    Modele("claude-haiku-5-5", "Claude Haiku 5.5", "anthropic"),
    # ⚠️ Les modèles d'avant RESTENT, servis et routés : la base peut encore les nommer
    # tant que les agents en place n'ont pas changé de modèle (une révision à part, jouée
    # après le tag qui porte ce catalogue), les travaux déjà
    # enfilés et les reprises de runs démarrés dessus (`modele_du_run`) tournent sur eux,
    # et leurs tours se règlent sous leurs lignes de barème.
    Modele("claude-sonnet-5-5", "Claude Sonnet 5.5", "anthropic"),
    Modele("claude-opus-5-5", "Claude Opus 5.5", "anthropic"),
    Modele("claude-sonnet-5", "Claude Sonnet 5", "anthropic"),
    Modele("claude-opus-5", "Claude Opus 5", "anthropic"),
    # ⚠️ `none` : Haiku 4.5 refuse `output_config.effort` (400, mesuré le 14/09/2026), que
    # le worker Anthropic envoie sinon à chaque tour. Avec `none`, il n'en envoie aucun.
    Modele("claude-haiku-4-5", "Claude Haiku 4.5", "anthropic", effort="none"),
    # La voie Conversations des workers de production (cf. oto-runner).
    # ⚠️ Seuls des modèles Mistral en service général, nommés par leur VERSION (l'id finit
    # par quatre chiffres) : jamais un alias `-latest`, qui change de modèle sans préavis,
    # jamais un modèle Labs (`labs-…`) ni en préversion. Tenu par
    # `tests/test_modeles_mistral_stables.py`, qui juge aussi la transcription et les
    # embeddings.
    Modele("mistral-large-2512", "Mistral Large", "mistral", max_output_tokens=8192),
    Modele("mistral-medium-2604", "Mistral Medium", "mistral", effort="high",
           max_output_tokens=16000),
    # Demandé par l'opérateur des campagnes le 14/09/2026, pour la passe F après que Medium
    # a été écarté pour son coût : au banc, en effort haut, 37/42 sur la priorité contre
    # 32/42 pour Large, pour environ la moitié du coût de Large, et 3 769 jetons de sortie
    # par tour au plus. Même plafond que Medium : le raisonnement le partage avec la réponse.
    Modele("mistral-small-2603", "Mistral Small", "mistral", effort="high",
           max_output_tokens=16000),
    # ⚠️ Les modèles OUVERTS servis par OpenRouter (famille `openrouter`, dépôt de clé du
    # même nom) : la voie bon marché des agents hébergés, en Chat Completions sur
    # `https://openrouter.ai/api/v1`. Placés APRÈS les familles d'avant : le défaut se dérive
    # du premier modèle servi, et un worker OpenRouter qui démarre ne le déplace pas.
    # Hôtes épinglés en fp8, jamais fp4 ni alias `~`, et de prix VOISINS (écart ≤ 11 %
    # sur la liste du 12/11/2026) : un tour sur la clé partagée est journalisé au coût
    # qu'OpenRouter a rendu (`tours_au_cout`), aucune ligne de barème ne suit cette
    # liste ; la garder serrée garde le coût d'un run prévisible. Le DERNIER hôte d'une
    # liste est un secours de capacité, moins cher que les autres sur l'entrée et la
    # sortie : `order` ne l'atteint que si les précédents refusent (429, panne).
    # ⚠️ Un hôte peut cesser de servir un modèle sans prévenir :
    # `python -m scripts.hotes_openrouter` dit lesquels ont disparu, et les prix.
    # Le raisonnement partage le plafond de complétion avec la réponse : chacun déclare
    # le sien (`max_output_tokens`), comme les modèles Mistral qui raisonnent.
    #
    # DeepSeek V4.1 Flash (1017) : le modèle du banc « procédures réelles » — suit les
    # procédures, s'arrête sur une donnée manquante, ~×0,2 le coût de Claude. Contexte 1M.
    Modele("deepseek/deepseek-v4.1-flash-1017", "DeepSeek V4.1 Flash", "openrouter",
           effort="medium", max_output_tokens=16000,
           providers=("stepfun/fp8", "streamlake/fp8", "deepinfra/fp8")),
    Modele("deepseek/deepseek-v4-pro", "DeepSeek V4 Pro", "openrouter",
           effort="medium", max_output_tokens=16000,
           # Relevé du 22/12/2026, $/M (entrée/sortie/cache lu) : 0,853/1,707/0,071 et
           # 0,837/1,673/0,069. GMI Cloud ne le sert plus, et aucun autre hôte fp8 ne tient
           # l'écart : SiliconFlow est à +15 % sur le cache lu, l'essentiel de l'entrée d'un
           # run long ; DeepInfra à +55 % sur l'entrée.
           providers=("streamlake/fp8", "baidu/fp8")),
    # GLM-5.3 (z-ai/glm-5.3) RETIRÉ le 12/11/2026 : sur un run long (60 tours), il conclut
    # par du texte après une écriture au lieu d'enchaîner (20 tours sur 60), ce qui
    # termine le travail dans la boucle. À ne remettre qu'après un run long qui enchaîne.
    Modele("minimax/minimax-m3", "MiniMax M3", "openrouter",
           effort="medium", max_output_tokens=16000,
           # Relevé du 22/12/2026, $/M : 0,30/1,20/0,060 et 0,28/1,10/0,056. StreamLake et
           # GMI Cloud ne le servent plus ; ces deux-là sont les seuls hôtes fp8 au tarif
           # standard.
           providers=("parasail/fp8", "deepinfra/fp8")),
    # ⚠️ Un modèle OUVERT servi par le GPU de L'INSTANCE (famille `self_hosted`) : un
    # serveur compatible Chat Completions (llama.cpp, vLLM) que l'opérateur fait tourner
    # lui-même. Aucun dépôt de clé, aucun connecteur : la réservation le remet sur la clé
    # d'environnement du worker (celle du serveur GPU), sans mesure ni refacturation —
    # l'instance paie sa machine à l'heure, pas au jeton. Famille PRIVÉE
    # (`FAMILLES_PRIVEES`) : absente du catalogue des orgs qu'aucun worker de la famille
    # ne sert, et son worker nomme toujours les orgs qu'il sert (`org_ids`).
    # Le serveur sert le modèle sous CET id : le runner l'envoie tel quel en `model`
    # (llama.cpp en mono-modèle l'ignore, vLLM le refuse s'il diffère de
    # `--served-model-name`).
    # `effort="none"` : sans lui, le serveur applique le défaut du modèle (niveau 0,9), qui
    # raisonne longuement — au banc, ~750 jetons de réflexion par réponse courte, pris sur
    # le plafond de complétion qu'ils partagent avec la réponse. Le runner envoie
    # `reasoning_effort` tel quel à un hôte qui n'est pas un routeur, `none` compris :
    # vérifié au rendu du gabarit de llama.cpp seulement, pas sur vLLM.
    Modele("thinkingmachines/inkling-2-mini:self-hosted", "Inkling 2 Mini (self-hosted)",
           "self_hosted", effort="none", max_output_tokens=8192),
    # ⚠️ L'ABONNEMENT de la personne (OTO-130), pas une clé : ces travaux tournent
    # dans SON sandbox, sur le programme Claude Code officiel où elle s'est
    # connectée elle-même. La famille est donc un dépôt qu'AUCUNE org ne dépose et
    # que la plateforme ne paie pas — `FAMILLES_PERSONNELLES` ci-dessous dit à la
    # garde d'argent de ne pas aller chercher une clé qui n'existe pas.
    #
    # ⚠️ Des ids PRÉFIXÉS, et non les ids nus du catalogue Anthropic : la famille se
    # DÉDUIT du modèle (`famille`), donc deux voies d'exécution ne peuvent pas
    # partager un id. `claude-sonnet-5-6` est la voie « clé de l'org » ;
    # `sub:sonnet` est la voie « abonnement ». Le runner retire le préfixe et passe
    # l'alias au programme, qui sert ce que le forfait de la personne autorise.
    Modele("sub:sonnet", "Claude Sonnet (abonnement)", "claude_subscription"),
    Modele("sub:opus", "Claude Opus (abonnement)", "claude_subscription"),
    Modele("sub:haiku", "Claude Haiku (abonnement)", "claude_subscription"),
)

_PAR_ID = {m.id: m for m in MODELES}

#: Les familles connues — c'est-à-dire les seuls dépôts dont la présence se note.
FAMILLES = frozenset(m.family for m in MODELES)


#: Les familles PRIVÉES : listées au catalogue d'une org seulement quand un worker de la
#: famille la sert. Un worker GPU de l'instance se limite à quelques orgs
#: (`OTO_RUNNER_ORGS`) pour un essai ; sans ce filtre, toutes les autres verraient un
#: modèle « non servi » qu'elles ne pourront jamais choisir.
FAMILLES_PRIVEES = frozenset({"self_hosted"})
#: Les ids que tout refus peut NOMMER (`invalid_model`, `model_required`, `unknown_model`) :
#: le catalogue hors familles privées. Un refus est servi à toutes les orgs ; y lister un
#: modèle privé l'annoncerait là où il ne sera jamais servi.
IDS_PUBLICS = tuple(m.id for m in MODELES if m.family not in FAMILLES_PRIVEES)


#: Les familles servies par l'abonnement PERSONNEL de quelqu'un. La convention de
#: nom (`*_subscription`) est la seule source : la base (`db/runner_jobs`) et la garde
#: (`capabilities/_abonnement`) la relisent d'ici, jamais d'une liste recopiée.
FAMILLES_PERSONNELLES = frozenset(f for f in FAMILLES if f.endswith("_subscription"))
#: Les modèles qui tournent sur l'abonnement d'une personne — ce que l'écriture d'une
#: retouche confronte au modèle STOCKÉ, sans relire le déclencheur (`update_trigger`).
MODELES_PERSONNELS = tuple(m.id for m in MODELES if m.family in FAMILLES_PERSONNELLES)

#: La famille des modèles Claude payés à l'usage (clé de l'org ou de la plateforme) : ce que
#: ferme une org qui réserve Claude aux comptes de ses membres (`orgs.claude_plans_only`).
FAMILLE_CLAUDE_PAYANT = "anthropic"


def claude_payants() -> tuple[str, ...]:
    """Les ids Claude payés à l'usage, lus au catalogue À L'APPEL : un modèle ajouté plus
    tard en est sans qu'aucune org ait à le dire."""
    return tuple(m.id for m in MODELES if m.family == FAMILLE_CLAUDE_PAYANT)

#: Le nom de chaque famille d'ABONNEMENT personnel tel que son titulaire le lit
#: (Connecteurs, courriels), par langue. Une famille personnelle sans nom ici fait
#: rougir `tests/test_alerte_agents_bloques.py` : jamais un nom deviné à l'envoi.
LIBELLES_ABONNEMENT: dict[str, dict[str, str]] = {
    "claude_subscription": {"fr": "abonnement Claude", "en": "Claude plan"},
}


def libelle_abonnement(famille: str, *, en: bool) -> str:
    """Le nom d'une famille d'abonnement personnel (`LIBELLES_ABONNEMENT`) ; une famille
    inconnue lève (`KeyError`)."""
    return LIBELLES_ABONNEMENT[famille]["en" if en else "fr"]


#: OÙ TOURNE un modèle, hôte par hôte : `(nom, région, statut, phrase)`.
#: La RÉGION (`us`, `eu`, `cn`) est ce que `hosting` sert et ce que le filtre `allow_cn`
#: juge ; `None` quand aucune n'est prouvée — `hosting` vaut alors `null`. Le STATUT et la
#: PHRASE disent ce qu'on sait du lieu (`processing_location`) : `declared`, l'hôte le
#: déclare ; `not_guaranteed`, aucun engagement de lieu (Anthropic sans `inference_geo`,
#: Mistral à son adresse globale : leur documentation, lue le 28/12/2026) ;
#: `installation_dependent`, le serveur que l'instance fait tourner.
#: ⚠️ Un hôte épinglé (`Modele.providers`) absent d'ici fait échouer un banc : un modèle
#: ne se sert jamais sans dire ce qu'on sait de son lieu.
_SANS_ENGAGEMENT = "the provider does not commit to a processing location."
#: Les hôtes atteints par OpenRouter. Sources lues le 12/11/2026 :
#: `GET https://openrouter.ai/api/v1/providers` (`headquarters`, `datacenters`) pour
#: Baidu (CN), StreamLake (CN), DeepInfra (US) et Parasail (US). StepFun n'y a pas de
#: siège : ses conditions (platform.stepfun.ai, « userservice ») relèvent du droit de
#: Hong Kong — sa région reste `cn` pour le filtre, son lieu n'est pas garanti.
_DECLAREE = "Region declared by the host, as recorded on 2026-11-12."
HOTES: dict[str, tuple[str, Optional[str], str, str]] = {
    "anthropic": ("Anthropic", None, "not_guaranteed",
                  f"Anthropic, an American company; {_SANS_ENGAGEMENT}"),
    "mistral": ("Mistral AI", None, "not_guaranteed",
                f"Mistral AI, a French company; {_SANS_ENGAGEMENT}"),
    "stepfun": ("StepFun", "cn", "not_guaranteed",
                "Terms governed by Hong Kong law; processing location not guaranteed."),
    "streamlake": ("StreamLake", "cn", "declared", _DECLAREE),
    "baidu": ("Baidu", "cn", "declared", _DECLAREE),
    "deepinfra": ("DeepInfra", "us", "declared", _DECLAREE),
    "parasail": ("Parasail", "us", "declared", _DECLAREE),
    "self_hosted": ("Self-hosted", None, "installation_dependent",
                    "Depends on the installation."),
}
#: Qui a CONSTRUIT le modèle, et son pays (ISO) — distinct d'où il tourne : un modèle
#: chinois peut tourner aux États-Unis. Clé : la famille, ou le préfixe de l'id
#: OpenRouter (`deepseek/…`).
FABRICANTS: dict[str, tuple[str, str]] = {
    "anthropic": ("Anthropic", "US"),
    "claude_subscription": ("Anthropic", "US"),
    "mistral": ("Mistral AI", "FR"),
    "deepseek": ("DeepSeek", "CN"),
    "minimax": ("MiniMax", "CN"),
    "thinkingmachines": ("Thinking Machines Lab", "US"),
}
#: Le routeur entre l'agent et l'hôte, quand il y en a un : il voit aussi chaque tour.
#: `(nom, région, phrase)`. OpenRouter, Inc. — New York (openrouter.ai/terms, lu le
#: 12/11/2026).
ROUTEURS: dict[str, tuple[str, str, str]] = {"openrouter": (
    "OpenRouter", "us", "Requests first go through OpenRouter, an American company.")}
#: L'hôte d'une famille servie par le seul fournisseur du modèle.
_HOTE_DE_LA_FAMILLE = {"anthropic": "anthropic", "claude_subscription": "anthropic",
                       "mistral": "mistral", "self_hosted": "self_hosted"}
#: Du plus au moins sensible : la région d'un modèle est la PIRE de ses hôtes.
_ORDRE_DES_REGIONS = ("cn", "us", "eu")
#: Du moins au plus assuré : le statut d'un modèle est le MOINS assuré de ses hôtes.
_ORDRE_DES_STATUTS = ("not_guaranteed", "installation_dependent", "declared")
#: Ce que le filtre `allow_cn` écarte, ce qu'il ne certifie pas, et où lire le lieu — le
#: même texte partout où il est servi.
OU_LIRE_LE_LIEU = (
    "Where each model runs is in `runner.models[].processing_location` (`status`, `note`, "
    "`maker`): read it when `hosting` is null, which means no location is proven, not "
    "that nothing is known.")
FILTRE_CN = (
    "Excludes models whose host declares that it processes data in China. For models "
    'marked "not guaranteed" or "depends on the installation", oto cannot certify the '
    "location.")


def _chaine(m: "Modele") -> tuple[list[str], Optional[tuple[str, str, str]]]:
    """Les hôtes d'un modèle dans l'ordre où ils sont essayés, et son routeur."""
    slugs = ([p.split("/", 1)[0] for p in m.providers] if m.providers
             else [_HOTE_DE_LA_FAMILLE[m.family]])
    return slugs, ROUTEURS.get(m.family)


def _fabricant(m: "Modele") -> dict:
    cle = m.family if m.family in FABRICANTS else m.id.split("/", 1)[0]
    nom, pays = FABRICANTS[cle]
    return {"name": nom, "country": pays}


def en_chine(model: Optional[str]) -> bool:
    """Ce que juge le filtre `allow_cn` : UN hôte ou le routeur du modèle a la région `cn`,
    même en secours. Faux pour un modèle inconnu. Lève `KeyError` sur un hôte inconnu."""
    m = _PAR_ID.get(model or "")
    if not m:
        return False
    slugs, routeur = _chaine(m)
    return any(HOTES[s][1] == "cn" for s in slugs) or bool(routeur and routeur[1] == "cn")


def hebergement(model: Optional[str]) -> Optional[dict]:
    """La région de `model` : `{region, hosts: [{name, region, role}], maker: {name,
    country}, router: {name, region} | None}`. None pour un modèle inconnu, et pour un
    modèle dont un hôte n'a pas de région prouvée.

    `region` est la PIRE région de ses hôtes, routeur compris — `cn` dès qu'UN hôte de la
    liste est en Chine, même en secours. `role` : `only` (un seul hôte), sinon `first`,
    `backup`, et `last_backup` pour le dernier — l'ordre de `provider.order`.
    Lève `KeyError` sur un hôte que `HOTES` ne connaît pas."""
    m = _PAR_ID.get(model or "")
    if not m:
        return None
    slugs, routeur = _chaine(m)
    if any(HOTES[s][1] is None for s in slugs):
        return None
    roles = (["only"] if len(slugs) == 1
             else ["first"] + ["backup"] * (len(slugs) - 2) + ["last_backup"])
    hosts = [{"name": HOTES[s][0], "region": HOTES[s][1], "role": r}
             for s, r in zip(slugs, roles)]
    regions = {h["region"] for h in hosts} | ({routeur[1]} if routeur else set())
    return {"region": next(r for r in _ORDRE_DES_REGIONS if r in regions),
            "hosts": hosts, "maker": _fabricant(m),
            "router": ({"name": routeur[0], "region": routeur[1]} if routeur else None)}


def hotes_en_chine(model: Optional[str]) -> list[str]:
    """Les noms des hôtes de `model` en Chine, secours compris ; vide s'il n'en a aucun."""
    return [h["name"] for h in (hebergement(model) or {"hosts": []})["hosts"]
            if h["region"] == "cn"]


def lieu_de_traitement(model: Optional[str]) -> Optional[dict]:
    """Ce qu'on sait du lieu où tourne `model` : `{status, note, maker}`, pour TOUT modèle
    du catalogue ; None pour un modèle inconnu. Derrière un routeur, la phrase le dit
    d'abord, puis celle de chaque hôte (les hôtes à même phrase sont nommés ensemble)."""
    m = _PAR_ID.get(model or "")
    if not m:
        return None
    slugs, routeur = _chaine(m)
    statuts = {HOTES[s][2] for s in slugs}
    if routeur:
        par_phrase: dict[str, list[str]] = {}
        for s in slugs:
            par_phrase.setdefault(HOTES[s][3], []).append(HOTES[s][0])
        note = " ".join([routeur[2], *(f"{', '.join(noms)}: {phrase}"
                                       for phrase, noms in par_phrase.items())])
    else:
        note = HOTES[slugs[0]][3]
    return {"status": next(s for s in _ORDRE_DES_STATUTS if s in statuts),
            "note": note, "maker": _fabricant(m)}


#: La famille d'un travail SANS modèle qui joue une recette publiée (agent-recette,
#: `capabilities/_declencheur_recette`). Aucun modèle du catalogue ne la porte : seul un
#: worker qui réserve avec `provider="recette"` la sert (`db.claim_next_job`, clause de
#: famille), et aucune clé de modèle ne lui est remise (`runner_jobs._avec_cle`).
FAMILLE_RECETTE = "recette"


def famille(model: Optional[str]) -> Optional[str]:
    """La famille d'un modèle du catalogue, ou None (absent, ou inconnu)."""
    m = _PAR_ID.get(model or "")
    return m.family if m else None


#: Le motif d'une livraison REFUSÉE parce que l'agent ne déclare aucun modèle
#: (21/10/2026) : un travail sans famille, un worker de plateforme l'arrête à la
#: réservation (`runner_jobs._SANS_MODELE`), donc le déclencheur ne l'enfile plus.
MOTIF_SANS_MODELE = "cet agent ne déclare aucun modèle : il ne sera pas exécuté"


def motif_sans_famille(model: Optional[str]) -> Optional[str]:
    """Pourquoi un travail de ce modèle ne partirait PAS, ou None s'il a une famille.

    Le tick et le webhook refusent la livraison sur ce motif au lieu d'enfiler un
    travail sans famille. Un modèle déclaré mais absent du catalogue (retiré depuis)
    est nommé tel quel : le dire « sans modèle » enverrait chercher le mauvais geste."""
    if famille(model):
        return None
    if not model:
        return MOTIF_SANS_MODELE
    return (f"cet agent déclare un modèle inconnu du catalogue (`{model}`) : "
            "il ne sera pas exécuté")


#: Le code qui ouvre le motif d'arrêt d'une campagne au modèle sorti du catalogue.
CODE_MODELE_INCONNU = "unknown_model"


class ModeleInconnu(ValueError):
    """Un travail allait partir sur un modèle que le catalogue ne connaît pas. Son message
    est le motif que lit la personne (`motif_sans_famille`)."""


#: Les efforts qu'un AGENT peut demander (`effort` sur un déclencheur ou une flotte),
#: par famille, puis par modèle quand il s'écarte de sa famille. Vide = le modèle n'en
#: accepte aucun réglé par l'agent : il garde celui du catalogue. Sources : la
#: documentation de chaque fournisseur (Anthropic `output_config.effort` low à max ;
#: OpenRouter `reasoning.effort` none à max) et les bancs notés au catalogue (Haiku 4.5
#: refuse tout effort ; Mistral Medium/Small : high|none).
_EFFORTS_FAMILLE: dict[str, tuple[str, ...]] = {
    "anthropic": ("low", "medium", "high", "xhigh", "max"),
    "openrouter": ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
}
_EFFORTS_MODELE: dict[str, tuple[str, ...]] = {
    "claude-haiku-4-5": (),
    "mistral-medium-2604": ("none", "high"),
    "mistral-small-2603": ("none", "high"),
}

def efforts_admis(model: Optional[str]) -> tuple[str, ...]:
    """Les efforts qu'un agent peut déclarer pour ce modèle (vide = aucun)."""
    m = _PAR_ID.get(model or "")
    if not m:
        return ()
    if m.id in _EFFORTS_MODELE:
        return _EFFORTS_MODELE[m.id]
    return _EFFORTS_FAMILLE.get(m.family, ())


#: Tous les efforts qu'un modèle du catalogue admet — ce qu'une retouche qui ne nomme pas
#: le modèle peut juger sans relire l'agent (le travail écarte ensuite un effort que SON
#: modèle n'admet pas, cf. `charge`).
EFFORTS = tuple(dict.fromkeys(e for t in (*_EFFORTS_FAMILLE.values(), *_EFFORTS_MODELE.values())
                              for e in t))


def valider_effort(effort: Optional[str], model: Optional[str] = None) -> Optional[str]:
    """L'effort à ÉCRIRE sur un agent ou un passage : None (absent) et `""` (retirer : le
    catalogue reprend) passent ; sinon il doit être admis par `model` quand on le connaît,
    par un modèle du catalogue sinon. Lève `ValueError` en nommant les valeurs admises."""
    if effort is None or effort == "":
        return effort
    admis = efforts_admis(model) if model else EFFORTS
    if effort not in admis:
        if model and not admis:
            raise ValueError(f"le modèle `{model}` n'accepte pas d'effort réglé par l'agent : "
                             "il garde celui du catalogue (retire `effort`).")
        raise ValueError(f"effort `{effort}` non admis" + (f" pour `{model}`" if model else "")
                         + f" : {', '.join(admis)} — ou `\"\"` pour revenir à celui du catalogue.")
    return effort


def hotes(model: Optional[str]) -> list[str]:
    """Les hôtes OpenRouter épinglés AUJOURD'HUI pour ce modèle, dans l'ordre de
    préférence ; vide pour un modèle inconnu, ou servi par son seul fournisseur."""
    m = _PAR_ID.get(model or "")
    return list(m.providers) if m else []


def charge(model: Optional[str], effort: Optional[str] = None) -> dict:
    """Ce qu'un travail emporte de son modèle : `{model, model_family}`, plus
    `effort` et `max_output_tokens` (14/09/2026) SI le modèle catalogué les déclare —
    mistral-medium-2604 tourne en effort HAUT sous 16 000 jetons de complétion,
    claude-haiku-4-5 sans effort — et `providers`, les hôtes OpenRouter épinglés. Une clé
    que le modèle ne déclare pas ne part pas.

    `{}` sans modèle : la réservation arrête ce travail (`runner_jobs._SANS_MODELE`).

    ⚠️ Un modèle que le catalogue ne connaît pas LÈVE `ModeleInconnu`. Rendre `{}` ferait
    passer l'agent pour un agent sans modèle, ou le ferait tourner sur celui du worker.
    Chaque appelant l'écarte AVANT, avec son refus lisible ; ceci tient la règle si l'un
    d'eux l'oubliait."""
    if not model:
        return {}
    m = _PAR_ID.get(model)
    if not m:
        raise ModeleInconnu(motif_sans_famille(model))
    charge = {"model": model, "model_family": m.family}
    if m.effort:
        charge["effort"] = m.effort
    if m.max_output_tokens:
        charge["max_output_tokens"] = m.max_output_tokens
    # L'effort DÉCLARÉ PAR L'AGENT l'emporte sur celui du catalogue — s'il est admis pour
    # CE modèle. L'écriture le juge déjà contre le modèle de l'agent ; un effort devenu
    # inadmissible ici (le catalogue a changé depuis) ne part pas, et le journal le dit :
    # le travail garde celui du catalogue plutôt que de se faire refuser chez le
    # fournisseur.
    if effort:
        if effort in efforts_admis(model):
            charge["effort"] = effort
        else:
            log.warning("effort déclaré %r écarté : le modèle %s ne l'admet pas, le travail "
                        "garde l'effort du catalogue (%r)", effort, model, m.effort)
    if m.providers:
        charge["providers"] = hotes(model)
    return charge


def repli_api(model: Optional[str]) -> Optional[str]:
    """Le modèle `anthropic` de même TIER qu'un modèle d'ABONNEMENT — l'autre
    façon de payer le même travail (OTO-130, repli plafond, 27/09/2026).

    Dérivé du même préfixe que la famille (`sub:sonnet` -> tier `sonnet` ->
    `claude-sonnet-5-6`, le premier du tier dans l'ordre de `MODELES`) — jamais une
    table à part qui divergerait du catalogue le jour où un tier est ajouté d'un côté
    et pas de l'autre. `None` si `model`
    n'est pas un abonnement, ou si aucun modèle `anthropic` ne porte ce tier."""
    m = _PAR_ID.get(model or "")
    if not m or m.family not in FAMILLES_PERSONNELLES:
        return None
    tier = (model or "").split(":", 1)[-1]
    if not tier:
        return None
    return next((c.id for c in MODELES if c.family == "anthropic" and tier in c.id),
                None)


#: La famille où un abonnement se replie sans choix de l'org : le même modèle au même
#: palier chez Anthropic (`repli_api`).
FAMILLE_DE_REPLI_PAR_DEFAUT = "anthropic"

#: La famille où une org peut CHOISIR la cible de chaque modèle d'abonnement (22/12/2026,
#: `docs/repli-cle-plateforme.md` §Vers quel modèle).
FAMILLE_DE_REPLI_AU_CHOIX = "openrouter"

#: Les cibles qu'une org peut choisir, dans l'ordre du catalogue.
MODELES_DE_REPLI_AU_CHOIX = tuple(
    m.id for m in MODELES
    if m.family == FAMILLE_DE_REPLI_AU_CHOIX and m.id in IDS_PUBLICS)

#: L'équivalent PROPOSÉ de chaque modèle d'abonnement, que l'écran suggère. ⚠️ Jamais
#: appliqué de lui-même : sans choix écrit par l'org, le repli va au même palier. Un modèle
#: d'abonnement ajouté sans proposition, ou une proposition retirée du catalogue, fait
#: rougir `tests/test_repli_modeles.py`.
REPLI_PROPOSE = {
    "sub:opus": "deepseek/deepseek-v4-pro",
    # Le modèle du banc « procédures réelles » (voir sa ligne au catalogue).
    "sub:sonnet": "deepseek/deepseek-v4.1-flash-1017",
    "sub:haiku": "deepseek/deepseek-v4.1-flash-1017",
}


def repli_au_meme_palier() -> dict[str, str]:
    """`{modèle d'abonnement: modèle Anthropic du même palier}` (`repli_api`)."""
    return {m: cible for m in MODELES_PERSONNELS if (cible := repli_api(m))}


def arrivees_de_repli(vers_famille: Optional[str]) -> tuple[str, ...]:
    """Les modèles de `vers_famille` où un abonnement peut se replier : ceux du même palier
    chez Anthropic, ceux qu'une org peut choisir ailleurs. Une cible hors de ces listes —
    retirée du catalogue après le choix — n'arrive nulle part : le travail attend."""
    if vers_famille == FAMILLE_DE_REPLI_PAR_DEFAUT:
        # Le modèle d'avant l'Opus courant reste une arrivée : une org sur sa propre clé
        # s'y replie tant qu'aucun admin n'a choisi le neuf (`modeles_eteints.sans_choix`).
        return tuple(dict.fromkeys((*repli_au_meme_palier().values(), "claude-opus-5-5")))
    if vers_famille == FAMILLE_DE_REPLI_AU_CHOIX:
        return MODELES_DE_REPLI_AU_CHOIX
    return ()


def familles_de_repli(vers_famille: Optional[str]) -> frozenset[str]:
    """Les familles d'ABONNEMENT dont au moins un modèle peut se replier dans
    `vers_famille` — dérivée, jamais recopiée : au même palier chez Anthropic, toutes
    là où l'org choisit sa cible."""
    if vers_famille == FAMILLE_DE_REPLI_PAR_DEFAUT:
        return frozenset(famille(m) for m in repli_au_meme_palier())
    return frozenset(famille(m) for m in MODELES_PERSONNELS
                     if arrivees_de_repli(vers_famille))


#: Les modèles qu'une org écarte en refusant la Chine (`orgs.allow_cn_models`) : la règle
#: de `capabilities._modele.region_bloquee`, pour les lectures SQL du repli.
MODELES_EN_CHINE = tuple(m.id for m in MODELES if en_chine(m.id))


def catalogue(familles_servies, familles_sans_cle=()) -> list[dict]:
    """Le catalogue tel qu'un écran le propose : chaque modèle, s'il est SERVI —
    une famille dont un worker a sondé la file dans la fenêtre de présence — et
    celui à proposer par DÉFAUT.

    ⚠️ **Le défaut se DÉRIVE de ce qui est servi, il ne se déclare pas** : c'est le
    premier modèle servi dans l'ordre de `MODELES`. Une marque posée en dur
    (`claude-sonnet-5` jusqu'au 12/09/2026) proposait un modèle que les workers de
    production, qui ne servent que `mistral`, ne servaient pas : un agent qui la
    suivait se faisait refuser `model_not_served`.

    ⚠️ **Aucun défaut quand aucune famille n'est servie** — jamais de repli sur le
    premier du catalogue, qui proposerait un modèle refusé. L'absence se lit avec
    `families: []`, et le geste est alors de ne nommer aucun modèle : le worker
    tourne sur le sien. Le défaut ne s'écrit nulle part : un agent posé sans modèle
    reste NULL, et un modèle choisi n'est jamais changé.

    ⚠️ **Le défaut écarte les familles que l'org ne peut pas payer** (14/09/2026) :
    `familles_sans_cle` = celles dont la clé est EXIGÉE et que l'org n'a pas déposée
    (`capabilities/_cle_exigee.manquantes`). Un modèle de ces familles reste `served`
    — un worker le sert, et l'org peut déposer sa clé puis le choisir — mais il n'est
    jamais PROPOSÉ. Le premier worker Anthropic « clés clients seules » avait fait de
    `claude-sonnet-5` le défaut de toutes les orgs, dont aucune n'avait de clé : un agent
    qui le suivait se faisait refuser `model_key_required`. Si toutes les familles
    servies sont écartées, aucun défaut — jamais un repli sur un modèle refusé."""
    servies = set(familles_servies or ())
    # ⚠️ Un ABONNEMENT n'est JAMAIS le défaut (OTO-130, revue du 21/09/2026). Il ne
    # sert que la personne qui s'y est connectée : proposé à toute une org, il
    # ferait refuser `subscription_not_connected` à quiconque suit la proposition —
    # la faute exacte du défaut en dur corrigée le 12/09, par une autre porte. Le
    # cas n'a rien de théorique : il suffit que le pool d'abonnement soit le SEUL
    # vivant (une preprod, un incident sur les autres pools). Il reste `served` :
    # qui est connecté le choisit, personne ne se le voit proposer.
    proposables = servies - set(familles_sans_cle or ()) - FAMILLES_PERSONNELLES
    defaut = next((m.id for m in MODELES if m.family in proposables), None)
    return [{"id": m.id, "label": m.label, "family": m.family,
             "default": m.id == defaut, "served": m.family in servies,
             "hosting": hebergement(m.id),
             "processing_location": lieu_de_traitement(m.id)}
            for m in MODELES
            if m.family not in FAMILLES_PRIVEES or m.family in servies]
