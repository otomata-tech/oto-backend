"""Les SECRETS parmi les variables inventoriées — ce qui ne s'écrit jamais dans un `.env`.

oto-backend#967. L'inventaire (`env_inventory.py`) dit ce qu'une instance LIT ; ce module
dit lesquelles de ces lectures sont des secrets, pour deux lecteurs qui ne doivent pas
diverger : le lanceur générique (`deploy/lanceur_secrets.py`), qui les tire du
gestionnaire de secrets de l'instance au démarrage, et la déclaration d'une instance
tierce (`deploy/cible/declaration.py`), qui refuse d'en voir un dans son `.env`.

Pur (aucune dépendance hors bibliothèque standard, via l'inventaire) : il est importé sur
la machine cible par le Python du système, avant qu'aucun venv n'existe.
"""
from __future__ import annotations

from oto_mcp import env_inventory as inv

# Une variable est un secret quand sa valeur OUVRE quelque chose : une base, un bucket,
# le coffre, un compte chez un tiers. Le lanceur générique (`deploy/lanceur_secrets.py`)
# tire ces valeurs du gestionnaire de secrets de l'instance au démarrage, et refuse d'en
# trouver une déjà dans l'environnement : le `.env` d'une instance ne porte que le
# non-secret. La liste est ICI, à côté de l'inventaire dont elle ne nomme que des
# entrées (`tests/test_env_secrets_967.py`), pour qu'il n'en existe pas une
# seconde dans un script de déploiement qui divergerait au premier secret ajouté.
#
# - REQUISE ∩ SECRETS : tirés à chaque démarrage, un manquant refuse le démarrage ;
# - REGLAGE ∩ SECRETS : facultatifs — une instance DÉCLARE ceux qu'elle porte, et un
#   secret déclaré mais introuvable refuse aussi (jamais d'absence muette).
SECRETS: frozenset[str] = frozenset({
    "DATABASE_URL",
    "OTO_MCP_S3_ACCESS_KEY",
    "OTO_MCP_S3_SECRET_KEY",
    "OTO_MCP_MASTER_KEY",
    "OTO_MCP_TROUSSEAU",
    "OTO_MCP_OAUTH_STATE_SECRET",
    "OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS",
    "GOOGLE_WORKSPACE_CLIENT_SECRET",
    "FOD_API_TOKEN",
    "OTO_FERME_TOKEN",
    "LOGODEV_TOKEN",
    "BLS_API_KEY",
    "BROWSERBASE_API_KEY",
    "MISTRAL_API_KEY",
    "OTO_ANTHROPIC_ADMIN_KEY",
    "OTO_SCRUB_MODEL_KEY",
    "OTO_MAILER_SEND_BEARER",
    "OTO_TEM_SECRET_KEY",
    "OTO_LOGTO_WEBHOOK_SIGNING_KEY",
    "OTO_SENTRY_DSN",
    "OTO_EXPORT_CLE_CIBLE",
    "OTO_MCP_MIGRATION_DATABASE_URL",
})

# Familles dynamiques dont chaque membre est un secret (la moitié `_SECRET` d'un
# credential de management d'annuaire, `OTO_MCP_LOGTO_M2M_SECRET` pour le primaire).
FAMILLES_SECRETES: frozenset[str] = frozenset({"credential_management_annuaire_secret"})

# Secrets CONDITIONNELS : un réglage facultatif qui, posé, rend son secret indispensable.
# Le lanceur tire le secret dès que sa variable déclencheuse est posée (non vide), sans
# déclaration ; il ne se déclare donc jamais dans `OTO_SECRETS_OPTIONNELS`. Une instance
# qui a sa ferme garde ainsi son jeton tel quel ; une instance sans ferme n'en tire aucun.
REQUIS_SI: dict[str, str] = {"OTO_FERME_TOKEN": "OTO_FERME_URL"}

# Le mode du coffre (docs/connector-vault.md §Les modes de clé). Sans déclaration, la clé
# plate est requise, tirée à chaque démarrage, comme toujours : plate, ou transition vers
# Key Manager (avec `OTO_MCP_TROUSSEAU` déclaré en facultatif). Le mode « Key Manager
# seul » ne s'obtient QUE par la déclaration explicite `OTO_MCP_COFFRE_MODE=key_manager`
# (variable non secrète, dans le `.env`) : c'est elle seule qui rend légitime l'absence
# de la clé plate — le lanceur ne la tire plus, et le serveur refuse qu'elle soit là
# (`crypto.declaration`, qui lit la même variable).
MODE_COFFRE = "OTO_MCP_COFFRE_MODE"
MODE_KEY_MANAGER = "key_manager"
CLE_PLATE = "OTO_MCP_MASTER_KEY"
TROUSSEAU = "OTO_MCP_TROUSSEAU"

# Secrets REQUIS dont une déclaration explicite, et elle seule, dispense : secret →
# (variable, valeur). Hors de cette déclaration, ils sont requis comme les autres.
REQUIS_SAUF_SI: dict[str, tuple[str, str]] = {CLE_PLATE: (MODE_COFFRE, MODE_KEY_MANAGER)}

# Secrets qui n'entrent JAMAIS dans l'environnement du serveur : la clé de la cible d'un
# export ne vit que le temps d'une commande (`oto-mcp perimetre export`).
HORS_SERVEUR: frozenset[str] = frozenset({"OTO_EXPORT_CLE_CIBLE",
                                          "OTO_MCP_MIGRATION_DATABASE_URL"})

# Secrets qui arrivent par le fichier d'environnement des migrations (root 600,
# docs/role-applicatif.md), jamais du gestionnaire de secrets : le lanceur les laisse
# passer pour une commande, et les refuse au serveur (qui les refuse aussi lui-même).
DU_FICHIER_DES_MIGRATIONS: frozenset[str] = frozenset({"OTO_MCP_MIGRATION_DATABASE_URL"})


def est_secret(nom: str) -> bool:
    """`nom` est-il un secret — nommément, ou comme membre d'une famille secrète ?"""
    if nom in SECRETS:
        return True
    return any(f.nom in FAMILLES_SECRETES and nom.endswith(f.suffixe)
               and nom.startswith(f.prefixe)
               and len(nom) > len(f.prefixe) + len(f.suffixe)
               for f in inv.FAMILLES_DYNAMIQUES)


def dispense(nom: str, env) -> bool:
    """`env` déclare-t-il ce qui dispense du secret requis `nom` (`REQUIS_SAUF_SI`) ?"""
    regle = REQUIS_SAUF_SI.get(nom)
    return regle is not None and (env.get(regle[0]) or "").strip() == regle[1]


def secrets_requis(env=None) -> tuple[str, ...]:
    """Les secrets sans lesquels une instance ne démarre pas, dans l'ordre de
    l'inventaire — ce que le lanceur tire toujours. `env` donné : sans ceux dont il
    déclare la dispense (`REQUIS_SAUF_SI`)."""
    return tuple(v.nom for v in inv.NOMS_FIXES
                 if v.classe is inv.Classe.REQUISE and v.nom in SECRETS
                 and not (env is not None and dispense(v.nom, env)))


def refus_du_mode_coffre(env, declares) -> str | None:
    """Le refus, nommé, d'une déclaration du mode du coffre incohérente : `env` porte
    les variables non secrètes de l'instance, `declares` ses secrets facultatifs
    déclarés. None si elle est cohérente (le reste se juge au démarrage du serveur,
    `crypto.declaration`)."""
    mode = (env.get(MODE_COFFRE) or "").strip()
    if mode not in ("", MODE_KEY_MANAGER):
        return (f"{MODE_COFFRE}={mode!r} : seule valeur admise « {MODE_KEY_MANAGER} » "
                f"(absente : la clé plate {CLE_PLATE} est requise)")
    if mode == MODE_KEY_MANAGER and TROUSSEAU not in declares:
        return (f"{MODE_COFFRE}={MODE_KEY_MANAGER} sans {TROUSSEAU} déclaré parmi les "
                "secrets facultatifs : sous Key Manager seul, le trousseau est la seule clé "
                "du coffre")
    if mode == MODE_KEY_MANAGER and CLE_PLATE in declares:
        return (f"{CLE_PLATE} déclarée alors que {MODE_COFFRE}={MODE_KEY_MANAGER} : sous "
                "Key Manager seul, la clé plate est retirée")
    return None


def secrets_conditionnels(env) -> tuple[str, ...]:
    """Les secrets CONDITIONNELS que cet environnement rend indispensables : ceux dont la
    variable déclencheuse est posée (non vide), dans l'ordre de `REQUIS_SI`."""
    return tuple(secret for secret, declencheur in REQUIS_SI.items()
                 if env.get(declencheur))
