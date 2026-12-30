"""Env-var helper. Keep secrets out of the repo."""
import os
import re
from typing import Optional
from urllib.parse import urlparse


def require_env(name: str) -> str:
    val = os.environ.get(name)
    if not val:
        raise RuntimeError(
            f"Missing env var '{name}'. Set it in the process environment "
            f"(systemd EnvironmentFile in prod, .env in dev)."
        )
    return val


def public_base_url() -> str:
    """**L'adresse publique de CETTE instance**, sans barre finale — la seule source des
    liens qu'on donne à un tiers : redirection OAuth enregistrée au byte près chez un
    fournisseur, rappel de paiement, jeton de téléversement, suffixe d'hôte qui épingle
    une org.

    Elle LÈVE si la variable manque, et c'est tout l'intérêt. Sept endroits écrivaient
    `os.environ.get("OTO_MCP_PUBLIC_URL", "https://mcp.oto.ninja")` — le même littéral,
    recopié de voisin en voisin, le septième exemplaire daté du 15/09/2026. Sans la
    variable, chacun rendait une adresse chez NOUS avec l'assurance d'une adresse juste :
    une instance servie ailleurs aurait envoyé son fournisseur d'identité et son
    prestataire de paiement frapper à notre porte, sans qu'aucune erreur ne le dise.

    Corriger cinq lignes n'aurait rien réglé : le défaut se propage par imitation, donc
    ce qu'il faut supprimer c'est le littéral à recopier. **Lève à l'appel, pas à
    l'import** — seul celui qui fabrique un lien doit échouer ; un script qui importe ce
    module sans construire d'adresse n'a rien à payer.

    La barre finale est retirée ICI : les cinq sites la retiraient chacun de leur côté,
    et un accord sur un détail est un accord qu'on finit par rompre."""
    return require_env("OTO_MCP_PUBLIC_URL").rstrip("/")


def public_host() -> str:
    """Le HOST de `public_base_url()` — ce que cette instance annonce d'elle-même, sans
    schéma ni chemin. Lève comme elle, et pour la même raison : un hôte deviné épingle
    l'org d'un client sur le domaine de quelqu'un d'autre."""
    hote = urlparse(public_base_url()).hostname
    if not hote:
        raise RuntimeError(
            "OTO_MCP_PUBLIC_URL n'a pas d'hôte "
            f"({os.environ.get('OTO_MCP_PUBLIC_URL')!r}) : attendu une URL absolue, "
            "schéma compris (https://mcp.exemple.tld).")
    return hote


def files_base_url() -> Optional[str]:
    """La base sous laquelle CETTE instance sert elle-même les liens de fichiers signés
    (`OTO_MCP_FILES_BASE_URL`, `liens_fichiers.py`), sans barre finale — ou `None` :
    variable absente ou vide, chaque lien reste l'URL présignée du stockage objet.

    Une valeur posée mais inutilisable (sans schéma http(s) ni hôte) LÈVE, au premier
    lien fabriqué : se replier en silence sur l'hôte du stockage rendrait des liens
    qu'un bac à sable filtré ne joint pas, sans que rien ne dise pourquoi."""
    brut = (os.environ.get("OTO_MCP_FILES_BASE_URL") or "").strip()
    if not brut:
        return None
    morceaux = urlparse(brut)
    # Un ORIGINE seule : un chemin (`https://hôte/prefixe`) ferait des liens que la route
    # (`/api/files/…`) ne sert pas sans réécriture au proxy, et que le journal ne
    # masquerait plus (les segments secrets se comptent depuis la racine du chemin).
    if (morceaux.scheme not in ("http", "https") or not morceaux.hostname
            or morceaux.username is not None or morceaux.password is not None
            or morceaux.path.strip("/") or morceaux.params or morceaux.query
            or morceaux.fragment):
        raise RuntimeError(
            f"OTO_MCP_FILES_BASE_URL n'est pas une origine ({brut!r}) : attendu "
            "https://fichiers.exemple.tld, schéma compris, sans identifiants ni chemin.")
    # Un lien porte son accès (le jeton) dans son chemin : en `http`, il passerait en
    # clair sur le réseau. `http` ne se dit que d'un poste de développement.
    if morceaux.scheme == "http" and morceaux.hostname not in _HOTES_LOCAUX:
        raise RuntimeError(
            f"OTO_MCP_FILES_BASE_URL en http hors du poste local ({brut!r}) : un lien "
            "porteur passerait en clair ; attendu https://.")
    return brut.rstrip("/")


_HOTES_LOCAUX = frozenset({"localhost", "127.0.0.1", "::1"})


def project_domain() -> str:
    """Domaine racine des endpoints de PROJET publiés — `<slug>.mcp.<D>` (annuaire, mode
    anonymous) et `<slug>.share.<D>` (partage navigable, mode secret). **PROD = `oto.cx`,
    PREPROD = `oto.ninja`** (cutover ADR 0040) : sans ça le routing par Host et les URLs
    dérivées restaient figés sur la prod (`.oto.cx`), rendant les endpoints de projet
    injoignables en preprod.

    **Obligatoire** (`OTO_PROJECT_DOMAIN`, décision du 15/09/2026) : ce domaine mint des
    URLs distribuées à des tiers (sous-domaines de projet, liens de partage) — un défaut
    muet vers `oto.cx` aurait le même défaut que l'ancien vote par hôte de
    `project_domain_is_production()` (ADR 0070) : une instance servie ailleurs se
    verrait quand même attribuer NOTRE domaine sans le dire. Chaque instance déclare le
    sien, prod comprise."""
    return require_env("OTO_PROJECT_DOMAIN").strip().lower().lstrip(".")


#: Les domaines de projets publiés que cette instance a servis avant `OTO_PROJECT_DOMAIN`,
#: séparés par des virgules. Facultatif.
ENV_ANCIENS_DOMAINES = "OTO_FORMER_PROJECT_DOMAINS"
_DOMAINE = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")


class AnciensDomainesInvalides(RuntimeError):
    """`OTO_FORMER_PROJECT_DOMAINS` porte autre chose que des noms de domaine."""


def anciens_domaines_de_projet() -> tuple[str, ...]:
    """Les anciens domaines des projets publiés, vide par défaut. Ne sert QU'À réduire une
    adresse dans les rapports techniques (`adresses.sans_partage`) : jamais à servir,
    router ou autoriser. Lève `AnciensDomainesInvalides` sur une valeur mal formée."""
    brut = os.environ.get(ENV_ANCIENS_DOMAINES, "")
    if not brut.strip():
        return ()
    domaines = tuple(d.strip().lower().lstrip(".") for d in brut.split(","))
    for rang, domaine in enumerate(domaines, 1):
        if not _DOMAINE.fullmatch(domaine):
            raise AnciensDomainesInvalides(
                f"{ENV_ANCIENS_DOMAINES} : l'élément {rang} n'est pas un nom de domaine. "
                "Attendu : des domaines séparés par des virgules, sans schéma, port ni "
                "caractère générique (ex. exemple.tld,projets.exemple.org).")
    return domaines


def verifier_anciens_domaines() -> None:
    """Au démarrage (`server.main`) : une valeur mal formée refuse de démarrer ICI."""
    anciens_domaines_de_projet()


def project_domain_is_production() -> bool:
    """L'URL d'un projet publié ici est-elle distribuable à un tiers ? Faux hors
    production : le certificat de `*.share.<D>` y est interne, donc un lien envoyé à un
    client sera refusé par son client MCP (feedback #308 — découvert en livrant un vrai
    client).

    **Lit la déclaration, plus le domaine.** Cette fonction comparait `project_domain()`
    à notre domaine de production : elle reposait donc la question « suis-je la
    production ? » une seconde fois, depuis une autre source. Sur une instance servie
    ailleurs, elle étiquetait « environnement de test » chaque URL publiée — alors que
    son certificat est parfaitement réel. Deux vérités sur une même question sont pires
    qu'une seule fausse (ADR 0070).

    Inconnu vaut faux : sans déclaration, on avertit plutôt que de promettre."""
    return origine_du_process() == PROD


# Les deux valeurs d'`OTO_ENV` — et les deux origines possibles d'une écriture sur la
# base que prod et preprod PARTAGENT.
PROD, PREPROD = "prod", "preprod"


def origine_du_process() -> Optional[str]:
    """**Quel environnement ce process sert-il ?** `prod`, `preprod`, ou None s'il ne
    peut pas le savoir (dev, tests) — auquel cas on n'invente rien.

    **Déclaré par `OTO_ENV`, jamais déduit.** Le domaine ne vote plus. Il votait : on
    comparait l'hôte de `OTO_MCP_PUBLIC_URL` à une chaîne écrite dans ce module, et
    toute instance servie ailleurs que chez nous était classée `preprod` **en silence**
    — donc sans prélèvement, sans boucle sortante et avec tout paiement refusé, sans
    qu'aucune erreur ne le dise. C'est le défaut que l'ADR 0070 ferme : une instance
    déclare ce qu'elle est, elle ne le devine pas à l'endroit où elle tourne. Même
    principe que `tenants.hosts`, où l'hôte est lu d'une déclaration, jamais comparé
    à un littéral.

    Une valeur inconnue **lève** au lieu de retomber sur une supposition : `staging`
    n'est pas `preprod`, et personne ne doit décider à la place de celui qui déploie.
    Absente, elle rend None — le cas du poste de développement et des tests, où rien
    n'engage un tiers."""
    declare = (os.environ.get("OTO_ENV") or "").strip().lower()
    if not declare:
        return None
    if declare not in (PROD, PREPROD):
        raise EnvironnementAmbigu(
            f"OTO_ENV vaut {declare!r} : les seules valeurs sont {PROD!r} et {PREPROD!r}. "
            "Corrige la déclaration de cette instance — ce process ne devine pas.")
    return declare


class EnvironnementAmbigu(RuntimeError):
    """Ce process ne sait pas s'il est la production, alors qu'il doit le savoir."""


def est_la_production() -> bool:
    """**Ce process est-il LA production ?** Oui ou non, jamais « probablement » : lève
    `EnvironnementAmbigu` plutôt que de deviner.

    Une question en dépend, et elle engage de l'argent : qui draine vers un TIERS
    (prélèvement, email) le travail en attente dans la base PARTAGÉE
    (`boucles_de_fond`). Deux erreurs possibles, deux coûts. Une préprod prise pour la
    prod prélève et écrit à des clients avec son code et ses clés. Une prod prise pour
    la préprod cesse de prélever sans que rien n'échoue. Aucune des deux ne se rattrape
    par une valeur par défaut.

    Deux déclarations déjà posées, qui doivent CONCORDER :
    - `origine_du_process()`, lue de `OTO_ENV` : ce que l'instance DÉCLARE être ;
    - `OTO_SENTRY_ENV` quand il est posé (`production` en prod, `canari` en préprod,
      relevés le 10/09/2026). Absent, il ne vote pas : son défaut côté Sentry
      (`production`) n'est pas une déclaration.

    Une déclaration absente, ou deux déclarations qui se contredisent, lèvent. Le cas
    visé : une instance qu'on redéploie ailleurs en ne changeant qu'une des deux. La
    prod refuse alors de démarrer (le bleu/vert garde l'ancienne couleur) au lieu de
    cesser de prélever en silence.
    """
    origine = origine_du_process()
    if origine is None:
        raise EnvironnementAmbigu(
            "impossible de dire si ce process est la production : OTO_ENV est absente. "
            f"Pose-la ({PROD!r} ou {PREPROD!r}) sur cette instance, ou éteins les boucles "
            "qui agissent sur un tiers (OTO_SCHEDULER_ENABLED=0, "
            "OTO_TRANSCRIPTION_WORKER_ENABLED=0, "
            "OTO_JEV_JOBS_WORKER_ENABLED=0).")
    sentry = os.environ.get("OTO_SENTRY_ENV", "").strip().lower()
    if sentry and (sentry == "production") != (origine == PROD):
        raise EnvironnementAmbigu(
            f"OTO_ENV déclare {origine!r} mais OTO_SENTRY_ENV vaut {sentry!r} : "
            "les deux déclarations de l'environnement se contredisent. Corrige celle qui "
            "ment, ce process ne choisit pas entre elles.")
    return origine == PROD


class ReplIdentiteDevDangereux(RuntimeError):
    """`OTO_MCP_DEV_SUB` est posée EN MÊME TEMPS qu'un émetteur Logto réel."""


def verifier_repli_identite_dev() -> None:
    """**Refuse de démarrer** si le repli d'identité dev (`OTO_MCP_DEV_SUB`,
    `auth/hooks.py`) est posé EN MÊME TEMPS qu'un émetteur Logto réel
    (`LOGTO_ENDPOINT`).

    `OTO_MCP_DEV_SUB` accorde une identité SANS jeton — documenté, opt-in, sans
    effet tant que la variable n'est pas posée. Mais rien ne l'empêchait
    MÉCANIQUEMENT de coexister avec un environnement servi sous un vrai émetteur :
    un `.env` de dev copié en prod, ou l'inverse, aurait glissé un repli
    d'authentification à côté d'un Logto qui authentifie pour de vrai, sans qu'aucun
    des deux ne le sache (revue de sécurité du 2026-08-29, oto-backend#572, constat
    basse sévérité n°1).

    Chaque variable posée SEULE reste exactement ce qu'elle a toujours été — ce n'est
    que leur croisement qui est refusé."""
    if os.environ.get("OTO_MCP_DEV_SUB") and os.environ.get("LOGTO_ENDPOINT"):
        raise ReplIdentiteDevDangereux(
            "OTO_MCP_DEV_SUB est posée alors que LOGTO_ENDPOINT l'est aussi : le "
            "repli d'identité de dev local (auth/hooks.py) ne doit jamais coexister "
            "avec un émetteur Logto réel. Retire OTO_MCP_DEV_SUB pour démarrer contre "
            "ce Logto. (LOGTO_ENDPOINT reste obligatoire pour démarrer — le stdio "
            "local sans auth a été retiré le 2026-06-13 — donc le retirer NE lève "
            "pas cette garde, `main()` échouera plus loin sur `require_env`.)"
        )


def mcp_audience_alts() -> frozenset[str]:
    """Audiences MCP canoniques SECONDAIRES (coexistence multi-domaine, ex.
    `https://mcp.oto.cx/mcp` en plus de `MCP_AUDIENCE`=`https://mcp.oto.ninja/mcp`).

    Env `MCP_AUDIENCE_ALT` = liste séparée par des virgules (resource indicators
    complets, sans slash final). Vide/absent = frozenset vide → **no-op** (le
    comportement mono-audience de mcp.oto.ninja est byte-à-byte inchangé)."""
    raw = os.environ.get("MCP_AUDIENCE_ALT", "")
    return frozenset(a.strip() for a in raw.split(",") if a.strip())


def mcp_audience_alt_hosts() -> frozenset[str]:
    """Les HOSTS des audiences alt — pour le PRM Host-aware (un client qui tape
    `mcp.oto.cx` doit se voir annoncer `resource=https://mcp.oto.cx/mcp`)."""
    from urllib.parse import urlparse
    hosts = (urlparse(a).hostname for a in mcp_audience_alts())
    return frozenset(h for h in hosts if h)


# La cascade de `dashboard_url()`, dans son ordre : une seule des trois suffit.
DASHBOARD_VARS = ("OTO_APP_URL", "OTO_DASHBOARD_URL", "OTO_DASHBOARD_BASE_URL")


def dashboard_url() -> str:
    """L'adresse du tableau de bord servie AUX UTILISATEURS (liens de tableaux, de
    connexion, pages publiques).

    Source unique. TROIS variables ont longtemps coexisté pour la même chose —
    `OTO_APP_URL`, `OTO_DASHBOARD_URL`, `OTO_DASHBOARD_BASE_URL` — et la production ne
    posait que la première :
    tout ce qui lisait la seconde retombait sur un défaut EN DUR pointant la
    **preprod**. Un client d'un partenaire s'est ainsi vu servir un lien vers un
    environnement qui n'est pas le sien (13/08).

    Décision du 16/09/2026 (#968) : plus de défaut muet vers NOTRE dashboard —
    une instance qui n'a posé AUCUNE des trois refuse de démarrer les boucles qui en
    dépendent, en le nommant, plutôt que d'offrir silencieusement notre produit à sa
    place.
    """
    for var in DASHBOARD_VARS:
        valeur = os.environ.get(var, "").strip().rstrip("/")
        if valeur:
            return valeur
    raise RuntimeError(
        "Aucune de OTO_APP_URL / OTO_DASHBOARD_URL / OTO_DASHBOARD_BASE_URL n'est "
        "posée : l'adresse du tableau de bord doit être déclarée (une seule suffit), "
        "ce process ne devine pas la nôtre à sa place."
    )


def invite_base_url() -> str:
    """Base publique des liens d'invitation d'une org SANS front déclaré
    (`orgs.front_base_url` gagne quand il est posé). Obligatoire (décision du 28/09/2026,
    #968) : le défaut visait NOTRE site, donc toute invitation émise par une autre
    instance envoyait l'invité chez nous. Lève à l'appel, et au démarrage via
    `identite_instance.verifier`."""
    return require_env("OTO_INVITE_BASE_URL").strip().rstrip("/")


#: Durée de vie d'une invitation, en HEURES — un RÉGLAGE D'INSTANCE (`docs/tenants.md` :
#: un besoin propre à une instance se règle par instance), lu à UN endroit pour ses trois
#: porteurs : l'invitation d'org/équipe/plateforme (`org_store.create_invitation`), le
#: partage en attente d'un objet (`partage_en_attente.creer`) et le lien de connexion
#: Logto joint au mail (`auth.annuaire.magic_url`). Le mail dit la durée réelle.
#: Défaut : 168 h (7 jours). En heures pour qu'une durée sous la journée reste possible.
#: L'invité qui laisse échoir la sienne se fait réinviter : une invitation échue sort de
#: la file (`org_store._PENDING`), la suivante n'est donc pas un doublon (refus #622) et
#: porte un jeton NEUF.
ENV_INVITATION_TTL_HOURS = "OTO_MCP_INVITATION_TTL_HOURS"
INVITATION_TTL_HOURS_DEFAUT = 168
#: L'ancien réglage, en jours. Retiré le 22/11/2026 au profit du réglage en heures :
#: encore défini, il REFUSE le démarrage plutôt que d'être ignoré en silence.
ENV_INVITATION_TTL_ANCIEN = "OTO_MCP_INVITE_TTL_DAYS"


class DureeInvitationInvalide(RuntimeError):
    """Réglage de durée d'invitation illisible, ou ancien réglage encore défini."""


def invitation_ttl_hours() -> int:
    """La durée de vie d'une invitation sur CETTE instance, en heures. Lève
    `DureeInvitationInvalide` sur une valeur qui n'est pas un entier ≥ 1, et si l'ancien
    réglage en jours est encore défini — jamais de repli sur le défaut."""
    ancien = os.environ.get(ENV_INVITATION_TTL_ANCIEN)
    if ancien is not None:
        raise DureeInvitationInvalide(
            f"{ENV_INVITATION_TTL_ANCIEN} n'est plus lu : le remplacer par "
            f"{ENV_INVITATION_TTL_HOURS} (en heures, ex. 168 pour 7 jours).")
    brut = os.environ.get(ENV_INVITATION_TTL_HOURS)
    if brut is None or brut.strip() == "":
        return INVITATION_TTL_HOURS_DEFAUT
    try:
        heures = int(brut.strip())
    except ValueError:
        heures = 0
    if heures < 1:
        raise DureeInvitationInvalide(
            f"{ENV_INVITATION_TTL_HOURS}={brut!r} illisible : un entier d'heures, au moins 1.")
    return heures


def verifier_duree_invitation() -> None:
    """Au démarrage (`server.main`) : un réglage illisible refuse de démarrer ICI."""
    invitation_ttl_hours()


def cors_origins() -> list[str]:
    """Les origines navigateur autorisées à appeler `/api/*` — liste séparée par des
    virgules. Obligatoire (décision du 28/09/2026, #968) : la liste en dur qui servait de
    repli mêlait nos domaines, ceux d'un front tiers et des ports de développement ;
    chaque instance — prod, preprod, poste de dev — déclare désormais la sienne dans son
    environnement. Une déclaration qui ne contient aucune origine lève aussi."""
    origines = [o.strip() for o in require_env("OTO_MCP_CORS_ORIGINS").split(",") if o.strip()]
    if not origines:
        raise RuntimeError(
            "OTO_MCP_CORS_ORIGINS est posée mais ne contient aucune origine : déclare "
            "les origines de tes fronts, séparées par des virgules "
            "(https://app.exemple.tld,http://localhost:5173).")
    return origines


def dashboard_url_for(sub: Optional[str]) -> str:
    """L'adresse du tableau de bord servie À CE COMPTE.

    Un compte de tenant tiers reçoit celle de SON produit : lui envoyer la nôtre
    revient à lui proposer un service qu'il n'a pas — constaté chez un client le
    13/08, qui s'est vu offrir un lien vers notre tableau de bord au milieu d'une
    conversation avec l'assistant de son fournisseur.

    Repli sur la nôtre à chaque détente (pas de compte, tenant primaire, pas
    d'adresse déclarée, registre illisible) : ce chemin sert des liens dans des
    réponses d'outils, il ne doit jamais lever.
    """
    if not sub:
        return dashboard_url()
    try:
        from . import tenancy
        registre = tenancy.current()
        slug = registre.tenant_of(sub)
        if not slug or slug == tenancy.primary_slug():
            return dashboard_url()
        propre = next((e.dashboard_url for e in registre.entries()
                       if e.slug == slug and e.dashboard_url), "")
        return propre or dashboard_url()
    # noqa: SILENT — dette déclarée : on sert NOTRE marque au tenant partenaire (#424, verdict C)
    except Exception:  # noqa: BLE001
        return dashboard_url()


def tenant_slug_for(sub: Optional[str]) -> Optional[str]:
    """Le tenant qui HÉBERGE les orgs créées par ce compte : son slug, ou `None`
    pour le tenant primaire (le défaut).

    Alimente `orgs.tenant_id` à la création (`org_store.create_org`). Même source
    que `front_for` juste dessous — le registre d'émetteurs, donc le préfixe du sub,
    donc l'émetteur du jeton : **dérivé, jamais déclaré**, un appelant ne peut pas
    revendiquer un tenant auquel il n'appartient pas.

    ⚠️ **La paire se lit ensemble, et elle diffère d'une condition.** `front_for`
    n'écrit la marque que si le tenant déclare un `dashboard_url` (sans adresse, pas
    de lien sortant à poser — cf. son inertie volontaire). Le RATTACHEMENT, lui, n'a
    besoin d'aucune adresse : une org d'un tenant sans dashboard doit quand même
    déclarer son tenant. D'où deux fonctions et non un tuple élargi : la condition de
    l'une serait un angle mort de l'autre, et c'est précisément l'angle mort qui a
    laissé 65 orgs sur le tenant primaire.

    Ne lève pas, pour la même raison que `front_for` : on est sur le chemin de
    création d'une org, un registre illisible doit dégrader vers le tenant primaire,
    pas refuser la création.
    ⚠️ **Et cette dégradation est MUETTE depuis le 03/09/2026** : le contrôle qui la
    rapportait a été retiré. Elle est sans conséquence pour autant, et c'est la raison
    du retrait — le rattachement déclaré ne DÉCIDE rien. `db.org_tenant_slug` le double
    par deux dérivations (marque du front, sub qualifié d'un membre) qui, elles, se
    lisent du jeton à chaque appel : une org née avec le mauvais rattachement rend
    quand même le bon verdict. Mesuré le 03/09 : 166 orgs sur 166 identiques avec et
    sans lui.
    """
    if not sub:
        return None
    try:
        from . import tenancy
        slug = tenancy.current().tenant_of(sub)
        return None if (not slug or slug == tenancy.primary_slug()) else slug
    # noqa: SILENT — registre illisible : on dégrade vers le tenant primaire au lieu de refuser une création d'org ; l'écart n'est plus rapporté (contrôle retiré le 03/09/2026) et n'a aucune conséquence, les deux dérivations rendent le bon verdict sans lui
    except Exception:  # noqa: BLE001
        return None


def front_for(sub: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Le front qui héberge les orgs créées par CE COMPTE : `(base_url, brand)`.

    Alimente `orgs.front_base_url` / `front_brand` à la création (cf.
    `capabilities/orgs.py::_create_org`). `(None, None)` = oto, le défaut — et le
    seul résultat possible pour un compte de la plateforme.

    **Dérivé, jamais déclaré**, comme la lecture qu'il alimente (b6e1d27) : le
    tenant vient de l'émetteur du jeton, donc un appelant ne peut pas revendiquer
    un front auquel il n'appartient pas. Rien à retirer plus tard du contrat des
    intégrateurs.

    Pourquoi `dashboard_url` comme source : c'est déjà l'adresse du produit du
    tenant, celle que `dashboard_url_for` sert à ses comptes. Une invitation ne
    passe pas par `links` (son chemin `/invitation/<code>` est le même partout),
    donc l'adresse suffit ici là où un lien de tableau exigerait un patron.

    Inertie volontaire, même règle que `dashboard_url_for` : un tenant déclaré
    SANS `dashboard_url` ne pose rien, et l'org retombe sur oto — le comportement
    d'avant. Jamais une adresse devinée.

    Ne lève pas : on est sur le chemin de création d'une org, un registre illisible
    doit dégrader vers oto, pas refuser la création.
    """
    if not sub:
        return (None, None)
    try:
        from . import tenancy
        registre = tenancy.current()
        slug = registre.tenant_of(sub)
        if not slug or slug == tenancy.primary_slug():
            return (None, None)
        base = next((e.dashboard_url for e in registre.entries()
                     if e.slug == slug and e.dashboard_url), "")
        return (base, slug) if base else (None, None)
    # noqa: SILENT — dette déclarée : on sert NOTRE front au tenant partenaire (#424, verdict C)
    except Exception:  # noqa: BLE001
        return (None, None)
