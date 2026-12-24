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
toujours ; elle ne voyage simplement pas avec le travail, puisque rien ne sait la
router.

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
    #: Le prix MAXIMUM accepté chez un hébergeur, $ par million de jetons (entrée, sortie) :
    #: la seule règle de routage propre au modèle (`routage`). Il se pose au-dessus du tarif
    #: standard des hébergeurs admis, et sous leurs paliers prioritaires.
    #: OBLIGATOIRE pour une famille routée (`_exiger_une_route`) ; None pour toute autre.
    prix_max: Optional[tuple[float, float]] = None


#: ⚠️ L'ORDRE est la préférence : le modèle proposé par défaut est le premier
#: modèle SERVI de cette liste (cf. `catalogue`). Aucun n'est marqué en dur.
MODELES: tuple[Modele, ...] = (
    # La génération 5.5 EN TÊTE (11/11/2026) : chaque modèle précède son prédécesseur,
    # parce que le défaut proposé est le premier servi ET que `repli_api` prend le premier
    # modèle `anthropic` qui porte le tier (`sub:haiku` -> `claude-haiku-5-5`).
    # Haiku 5.5 accepte `output_config.effort` (`low` à `max`, défaut `medium` —
    # documentation Anthropic) : pas de `none`, contrairement à Haiku 4.5.
    Modele("claude-sonnet-5-5", "Claude Sonnet 5.5", "anthropic"),
    Modele("claude-opus-5-5", "Claude Opus 5.5", "anthropic"),
    Modele("claude-haiku-5-5", "Claude Haiku 5.5", "anthropic"),
    # ⚠️ Les modèles d'avant RESTENT, servis et routés : la base peut encore les nommer
    # tant que la révision `20261116_2220_modeles_claude_55` n'est pas jouée (après le tag
    # qui porte ce catalogue — prod et préprod partagent la base), les travaux déjà
    # enfilés et les reprises de runs démarrés dessus (`modele_du_run`) tournent sur eux,
    # et leurs tours se règlent sous leurs lignes de barème.
    Modele("claude-sonnet-5", "Claude Sonnet 5", "anthropic"),
    Modele("claude-opus-5", "Claude Opus 5", "anthropic"),
    # ⚠️ `none` : Haiku 4.5 refuse `output_config.effort` (400, mesuré le 14/09/2026), que
    # le worker Anthropic envoie sinon à chaque tour. Avec `none`, il n'en envoie aucun.
    Modele("claude-haiku-4-5", "Claude Haiku 4.5", "anthropic", effort="none"),
    # La voie Conversations des workers de production (cf. oto-runner).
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
    # ⚠️ Aucun modèle ne nomme d'hébergeur : OpenRouter choisit, à chaque appel, parmi ceux
    # que les RÈGLES admettent (`routage`, plus bas). Le prix maximum est la seule qui se
    # déclare ici.
    # Le raisonnement partage le plafond de complétion avec la réponse : chacun déclare
    # le sien (`max_output_tokens`), comme les modèles Mistral qui raisonnent.
    #
    # DeepSeek V4.1 Flash (1017) : le modèle du banc « procédures réelles » — suit les
    # procédures, s'arrête sur une donnée manquante, ~×0,2 le coût de Claude. Contexte 1M.
    Modele("deepseek/deepseek-v4.1-flash-1017", "DeepSeek V4.1 Flash", "openrouter",
           effort="medium", max_output_tokens=16000,
           # Serré à dessein : sans ordre, OpenRouter répartit entre TOUS les admis. Au
           # 24/12/2026 il en reste cinq, de 0,051/0,25 à 0,15/0,60 ; ceux à 0,30/1,20
           # coûteraient trois fois plus que DeepInfra (0,098/0,294).
           prix_max=(0.16, 0.65)),
    # DeepSeek V4 Pro (0813), la version finale. Au 24/12/2026, quatre hébergeurs remplissent
    # les règles : DeepInfra (1,30/2,60), CoreWeave, Nebius et Parasail (≤ 1,32/3,96).
    Modele("deepseek/deepseek-v4-pro-0813", "DeepSeek V4 Pro", "openrouter",
           effort="medium", max_output_tokens=16000,
           prix_max=(1.40, 4.10)),
    # ⚠️ La version d'avant (0423) RESTE, servie et routée : la base la nomme tant que la
    # révision `20261224_1230_deepseek_pro_0813` n'est pas jouée (après le tag qui porte
    # ce catalogue), et les travaux enfilés comme les reprises de runs tournent sur elle.
    Modele("deepseek/deepseek-v4-pro", "DeepSeek V4 Pro (0423)", "openrouter",
           effort="medium", max_output_tokens=16000,
           # ⚠️ Au 24/12/2026, un SEUL hébergeur remplit les règles : DeepInfra (1,30/2,60).
           # Relace le sert en fp4, Azure sans déclarer sa quantification.
           prix_max=(1.80, 3.80)),
    # GLM-5.3 (z-ai/glm-5.3) RETIRÉ le 12/11/2026 : sur un run long (60 tours), il conclut
    # par du texte après une écriture au lieu d'enchaîner (20 tours sur 60), ce qui
    # termine le travail dans la boucle. À ne remettre qu'après un run long qui enchaîne.
    Modele("minimax/minimax-m3", "MiniMax M3", "openrouter",
           effort="medium", max_output_tokens=16000,
           prix_max=(0.35, 1.30)),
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
    # partager un id. `claude-sonnet-5-5` est la voie « clé de l'org » ;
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


#: OÙ TOURNE un modèle (12/11/2026) : ce que l'écran dit au client — le pays des
#: serveurs qui reçoivent chaque tour (la consigne, les lignes lues, les résultats
#: d'outils). Une RÉGION par hôte : `us`, `eu`, `cn`. Source :
#: `GET https://openrouter.ai/api/v1/providers` (`headquarters`, `datacenters`), lue le
#: 12/11/2026 pour Anthropic (US) et Mistral (FR), le 22/12/2026 pour DeepInfra (US) et
#: Parasail (US), le 24/12/2026 pour les autres hébergeurs routés (`headquarters` : seul
#: Nebius est aux Pays-Bas). ⚠️ DeepInfra, Parasail, Crusoe, Inference.net, Makora, Nebius et
#: Mistral ne déclarent pas de `datacenters` : leur région est celle de leur SIÈGE.
#: ⚠️ Un hébergeur admis (`HEBERGEURS`) absent d'ici fait échouer le chargement : un modèle
#: ne se sert jamais sans dire où il tourne.
HOTES: dict[str, tuple[str, str]] = {
    "anthropic": ("Anthropic", "us"),
    "mistral": ("Mistral AI", "eu"),
    "deepinfra": ("DeepInfra", "us"),
    "parasail": ("Parasail", "us"),
    "coreweave": ("CoreWeave", "us"),
    "crusoe": ("Crusoe", "us"),
    "inference-net": ("Inference.net", "us"),
    "krea": ("Krea", "us"),
    "makora": ("Makora", "us"),
    "nebius": ("Nebius", "eu"),
    "tenstorrent": ("Tenstorrent", "us"),
    "venice": ("Venice", "us"),
    #: Le GPU que l'instance fait tourner elle-même, dans sa région européenne.
    "self_hosted": ("Self-hosted", "eu"),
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
#: OpenRouter, Inc. — New York (openrouter.ai/terms, lu le 12/11/2026).
ROUTEURS: dict[str, tuple[str, str]] = {"openrouter": ("OpenRouter", "us")}


#: Les hébergeurs qu'OpenRouter peut choisir, pour TOUS les modèles ouverts : aux
#: États-Unis ou en Europe, et dont la page `https://openrouter.ai/provider/<hôte>` porte
#: `retainsPrompts: false` et `safetyRetention: false`. Une politique DÉCLARÉE : OpenRouter
#: publie pour eux `verifiedZdr: false`, il ne l'a pas vérifiée. Ce n'est pas un ordre, ni
#: la liste de ceux qui servent un modèle donné. Elle existe parce qu'OpenRouter ne filtre
#: ni par pays, ni toujours la conservation « de sécurité » (`zdr: true` peut l'admettre).
#: `python -m scripts.hotes_openrouter` relit chaque jour ces politiques et nomme les
#: hébergeurs qui rempliraient les autres règles sans être admis ici.
HEBERGEURS: tuple[str, ...] = (
    "deepinfra", "parasail", "coreweave", "crusoe", "inference-net", "krea", "makora",
    "mistral", "nebius", "tenstorrent", "venice")
#: fp8 au minimum : ni fp4, ni une quantification que l'hébergeur ne déclare pas.
QUANTIFICATIONS: tuple[str, ...] = ("fp8", "fp16", "bf16", "fp32")


def _exiger_une_route(modeles: tuple[Modele, ...]) -> None:
    """Refuse au CHARGEMENT un modèle routé sans prix maximum, ou un hébergeur admis dont
    la région n'est pas dite."""
    for m in modeles:
        if m.family in ROUTEURS and not m.prix_max:
            raise ValueError(f"modèle `{m.id}` (famille `{m.family}`) sans `prix_max` : "
                             "le routeur choisirait un hébergeur à n'importe quel prix")
    if inconnus := [h for h in HEBERGEURS if h not in HOTES]:
        raise ValueError(f"hébergeurs admis sans région dans `HOTES` : {inconnus}")


_exiger_une_route(MODELES)


def routage(model: Optional[str]) -> Optional[dict]:
    """Les règles de routage OpenRouter d'un modèle, AUJOURD'HUI, à la forme de l'objet
    `provider` d'OpenRouter ; None pour un modèle inconnu ou servi par son fournisseur.

    Aucun ordre : parmi les hébergeurs admis, OpenRouter répartit selon le prix réel, les
    429 et les pannes, et passe au suivant quand l'un refuse."""
    m = _PAR_ID.get(model or "")
    if not m or m.family not in ROUTEURS:
        return None
    entree, sortie = m.prix_max
    return {"only": list(HEBERGEURS), "quantizations": list(QUANTIFICATIONS),
            "max_price": {"prompt": entree, "completion": sortie}, "zdr": True}


#: L'hôte d'une famille servie par le seul fournisseur du modèle.
_HOTE_DE_LA_FAMILLE = {"anthropic": "anthropic", "claude_subscription": "anthropic",
                       "mistral": "mistral", "self_hosted": "self_hosted"}
#: Du plus au moins sensible : la région d'un modèle est la PIRE de ses hôtes.
_ORDRE_DES_REGIONS = ("cn", "us", "eu")


def hebergement(model: Optional[str]) -> Optional[dict]:
    """Où tourne `model` : `{region, hosts: [{name, region, role}], maker: {name,
    country}, router: {name, region} | None, routed}`, None pour un modèle inconnu.

    `region` est la PIRE région de ses hôtes, routeur compris — `cn` dès qu'UN hôte admis
    est en Chine. Un modèle routé rend `routed: True` : ses hôtes sont ceux que le routeur
    PEUT choisir, sans ordre (tous `backup`), et tous ne servent pas ce modèle. Sinon un
    seul hôte, `only`."""
    m = _PAR_ID.get(model or "")
    if not m:
        return None
    route = m.family in ROUTEURS
    slugs = HEBERGEURS if route else (_HOTE_DE_LA_FAMILLE[m.family],)
    hosts = [{"name": HOTES[s][0], "region": HOTES[s][1],
              "role": "backup" if route else "only"} for s in slugs]
    routeur = ROUTEURS.get(m.family)
    regions = {h["region"] for h in hosts} | ({routeur[1]} if routeur else set())
    cle = m.family if m.family in FABRICANTS else m.id.split("/", 1)[0]
    fabricant = FABRICANTS[cle]
    return {"region": next(r for r in _ORDRE_DES_REGIONS if r in regions),
            "hosts": hosts, "routed": route,
            "maker": {"name": fabricant[0], "country": fabricant[1]},
            "router": ({"name": routeur[0], "region": routeur[1]} if routeur else None)}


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
    """Les hébergeurs admis en slugs fp8 (`deepinfra/fp8`), pour un worker d'AVANT les
    règles : il les envoie en `order` + `only`. Il garde ainsi les mêmes hébergeurs et la
    quantification, pas le prix maximum. Un worker qui lit `routing` les ignore.
    À retirer quand plus aucun worker d'avant ne tourne. Vide hors famille routée."""
    return [f"{h}/fp8" for h in HEBERGEURS] if routage(model) else []


def charge(model: Optional[str], effort: Optional[str] = None) -> dict:
    """Ce qu'un travail emporte de son modèle : `{model, model_family}`, plus
    `effort` et `max_output_tokens` (14/09/2026) SI le modèle catalogué les déclare —
    mistral-medium-2604 tourne en effort HAUT sous 16 000 jetons de complétion,
    claude-haiku-4-5 sans effort — et, pour un modèle routé, `routing` (`routage`) et
    `providers` (`hotes`). Une clé que le modèle ne déclare pas ne part pas.

    ⚠️ Un modèle que le catalogue ne connaît pas ne part PAS : sans famille, il
    atteindrait un worker quelconque qui tenterait de l'appeler chez un
    fournisseur qui ne le sert peut-être pas. Ne rien envoyer rend le travail au
    comportement d'avant — le worker tourne sur son propre modèle."""
    m = _PAR_ID.get(model or "")
    if not m:
        return {}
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
    if regles := routage(model):
        charge["routing"] = regles
        charge["providers"] = hotes(model)
    return charge


def repli_api(model: Optional[str]) -> Optional[str]:
    """Le modèle `anthropic` de même TIER qu'un modèle d'ABONNEMENT — l'autre
    façon de payer le même travail (OTO-130, repli plafond, 27/09/2026).

    Dérivé du même préfixe que la famille (`sub:sonnet` -> tier `sonnet` ->
    `claude-sonnet-5-5`, le premier du tier dans l'ordre de `MODELES`) — jamais une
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


def familles_de_repli(vers_famille: Optional[str]) -> frozenset[str]:
    """Les familles d'ABONNEMENT dont au moins un modèle a un équivalent tier
    dans `vers_famille` (`repli_api`) — dérivée, jamais recopiée : un tier
    ajouté d'un côté sans l'autre sort de lui-même de cet ensemble."""
    if not vers_famille:
        return frozenset()
    return frozenset(
        m.family for m in MODELES
        if m.family in FAMILLES_PERSONNELLES
        and famille(repli_api(m.id)) == vers_famille)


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
             "hosting": hebergement(m.id)}
            for m in MODELES
            if m.family not in FAMILLES_PRIVEES or m.family in servies]
