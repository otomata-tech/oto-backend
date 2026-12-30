"""Le STANDARD DE SÉCURITÉ d'une app (`docs/apps.md` § Standard de sécurité) : ce que
son manifeste ouvre à qui ne la modifie pas, jugé à chaque écriture.

**Un refus, dès que l'app est exposée — sur une instance qui l'exige**
(`OTO_APPS_STANDARD_SECURITE_EXIGE`, `apps.standard_exige`, éteint par défaut : les
mêmes violations partent alors en tête des `warnings`, le geste passe). Une app que quelqu'un d'autre que ses
éditeurs fait ÉCRIRE — un partage Utiliser vivant, un prêt d'accès (`acts_as`), le
partage par défaut de l'org en Utiliser à sa naissance (Voir n'écrit rien par l'app) — ne s'écrit, ne se partage, ne se prête et
ne change de rôles que si son manifeste respecte le standard (`violations` vide) :
sinon 400 `app_security_standard`, chaque violation nommée (règle, tableau, geste,
rôle) avec la correction exacte. Le refus EST l'alerte à l'agent qui écrit. Une app
d'avant le standard qui ne le respecte pas continue de SERVIR (rien ici ne touche
l'appel, `apps_appel`) ; toute écriture qui la laisse hors du standard est refusée,
celle qui l'y fait entrer passe — la règle juge l'état que l'écriture LAISSE, jamais
un avant / après. Une app que personne d'autre n'atteint (un brouillon privé de son
auteur) n'est pas bloquée : ses violations reviennent en `warnings`, pour qu'elle
n'apprenne pas le standard le jour où on la partage.

Les règles (`violations`), sur le manifeste normalisé (`apps_manifeste.forme`) :

- `writes_without_roles` — le manifeste écrit (`set`, `add`, `remove`, des fichiers joints
  aux lignes d'un tableau `files`, ou un dépôt de fichiers `files`) sans déclarer de
  `roles` : chaque lecteur écrit tout ;
- `default_role_writes` — le rôle par défaut (`apps_roles.resserrer`) écrit un tableau
  sans y avoir de périmètre de lignes (`rows`, `$email` / `$share`) : il doit être en
  lecture seule, ou n'écrire que les lignes du lecteur ;
- `access_table_write` — un tableau qui DONNE des droits (son nom : rôles, permissions,
  accès, droits, habilitations, `user_roles`…) écrit par le rôle par défaut ou par un
  rôle qui n'est pas d'administration, périmètre ou pas (ajouter « moi, admin » dans sa
  propre ligne de rôle est une élévation) ;
- `access_field_write` — un champ qui décide d'un accès (`is_admin`, `permissions`,
  `access_level`…) posable ou ajoutable par ces mêmes rôles. Un nom qui sert aussi de
  DONNÉE (`role`, `roles`, `access`, `scope`, `grants`, `admin` : le poste d'un contact
  dans un CRM, le périmètre d'un projet, les subventions d'un dossier) ne compte que
  sur un tableau de comptes ou de profils (`users`, `profiles`, `accounts`…) : ailleurs
  il ne décide de rien, l'app ne tire aucun droit d'une ligne (ses rôles viennent des
  partages, `apps_roles`) ;
- `scope_field_write` — une colonne qui borne des lignes d'un tableau (le `rows` d'un
  rôle, ou le périmètre qu'`op=set_scope` pose sur un partage vivant : `portees`)
  posable ou ajoutable par un rôle non administrateur qu'elle ne borne pas lui-même :
  il déplacerait des lignes dans le périmètre d'un autre.

Les périmètres se rangent par NUMÉRO de tableau, comme à l'exécution
(`apps_roles.lignes_du_lecteur`) : deux alias d'un même tableau partagent son
périmètre, le standard juge leur union.

Un rôle d'ADMINISTRATION se reconnaît à son NOM (`admin`, `owner`…, comme l'outil
`tools/migrate` du front), jamais s'il est le rôle par défaut.

Restent des **avertissements** (`a_surveiller`), jamais des refus : les tableaux dont le
nom ressemble à des comptes, profils, sessions, jetons, invitations ou clés, et les champs
secrets (`password`, `*_token`…), écrits par un rôle non administrateur — un nom ne dit
pas assez (« sessions » de formation, « accounts » d'un CRM) pour refuser.

Lecture des NOMS (alias, champs), pas du contenu. Les motifs suivent ceux de
`tools/migrate/src/security/sensitive.ts` (front) : l'outil qui génère un manifeste
refuse au moins ce que le serveur refuse.
"""
from __future__ import annotations

import re
from typing import Optional

from .apps_roles import joint, resserrer

CODE = "app_security_standard"
# Au plus ce nombre de violations détaillées dans le message (toutes dans `details`).
MAX_DANS_LE_MESSAGE = 12

# Le nom d'un tableau (son alias dans le manifeste), dernier segment compris.
_SESSION = re.compile(
    r"(^|[_-])(sessions?|nonces?|(refresh_|access_|auth_|reset_|verification_|magic_)?tokens?"
    r"|otps?|one_time_(codes?|passwords?)|magic_links?|auth_codes?|verification_codes?"
    r"|login_attempts?|challenges?)$", re.I)
_SECRET = re.compile(r"(^|[_-])(invitations?|invites?|api[_-]keys?|secrets?|credentials?"
                     r"|passwords?|password[_-]resets?)$", re.I)
# Un tableau qui DONNE des droits. Les mots sans ambiguïté (permissions, ACL,
# habilitations…) comptent avec n'importe quel préfixe ; ceux qui nomment aussi des
# données (`roles` d'un contact, `grants` d'un dossier de financement, `access` ou
# `admins` d'un registre) seulement seuls (`roles`) ou préfixés par un porteur de droits
# (`user_roles`, `team_access`).
_PORTEUR = r"(users?|app|members?|org|team|group|account|admin|staff)"
_DROITS = re.compile(r"(^|[_-])(" + _PORTEUR + r"_)?(permissions?|privileges?|acls?|droits"
                     r"|habilitations|memberships?|entitlements?)$"
                     r"|^(" + _PORTEUR + r"_)?roles?$"
                     r"|^" + _PORTEUR + r"_(grants?|admins?|access|acces|capabilities)$"
                     r"|^(roles?|permissions?)[_-]", re.I)
# Un tableau qui donne des droits SI ses colonnes relient une personne (`_PERSONNE`) : un
# nom qui désigne aussi des données (`contact_roles` = le rôle d'un contact dans un
# dossier, `grants` = des subventions) ne compte que s'il porte une personne.
_DROITS_SI_PERSONNE = re.compile(r"(^|[_-])(roles?|access|acces|admins?|grants?"
                                 r"|capabilities)$"
                                 r"|^(acl_entries|user_groups|group_members)$", re.I)
# Une colonne qui désigne une personne (un compte), non un contact ou une fiche.
_PERSONNE = re.compile(r"^(email|sub|uid|login|owner|username|assignee|users?|members?"
                       r"|(users?|members?|account|person|principal|staff|owner|employee)"
                       r"_(id|email|sub))$", re.I)
# Dans les colonnes connues d'un tableau (`colonnes`) : une colonne qu'un rôle borne par
# l'adresse du lecteur (`rows` … `"$email"`) désigne une personne, quel que soit son nom.
LIEE_A_UNE_PERSONNE = "$email"
_IDENTITE = re.compile(r"^(auth[_-])?(users?|utilisateurs?|profiles?|profils?|user[_-]profiles?"
                       r"|accounts?|user[_-]accounts?|identities|identity)$", re.I)

# Un champ qui décide d'un accès, quel que soit son tableau.
_CHAMP_ACCES = re.compile(r"^(app_role|user_role|user_roles|is_admin|is_staff|is_superuser"
                          r"|is_super_admin|superuser|permissions?|privileges?|access_level"
                          r"|entitlements?)$", re.I)
# Un nom qui est aussi une donnée ordinaire (le `role` d'un contact, le `scope` d'un
# projet, les `grants` d'un dossier de financement) : il ne décide d'un accès que sur un
# tableau de comptes, de profils ou de membres (`_COMPTES`).
_CHAMP_ACCES_SUR_UN_COMPTE = re.compile(r"^(role|roles|role_id|admin|scopes?|access|grants?"
                                        r"|is_manager|permission_level)$", re.I)
_MEMBRES = re.compile(r"^((team|org|group|project|workspace|tenant)_)?(members?|membres?"
                      r"|staff|employees?|equipes?|participants?|collaborateurs?"
                      r"|collaborators?|memberships?)$", re.I)
_CHAMP_SECRET = re.compile(r"^(password|password_hash|encrypted_password|hashed_password"
                           r"|token|nonce|secret|api_key|otp"
                           r"|.+_(token|nonce|secret|api_key|otp|hash))$", re.I)

# Un rôle nommé comme un administrateur : celui qui gère comptes et droits.
_ADMIN = re.compile(r"^(admins?|administrators?|super_?admins?|superusers?|owners?)$", re.I)

_NATURE = {"session": "sessions or tokens", "secret": "invitations, keys or credentials",
           "droits": "roles, permissions or access", "identite": "user accounts or profiles"}

# Les clés d'un tableau qui n'écrivent pas : tout le reste qui est vrai écrit (`set`,
# `add`, `remove`, `files`, et ce qu'un geste à venir déclarerait).
_LECTURE = frozenset({"table", "fields", "label", "title"})


def _mots(nom: str) -> str:
    """Le nom en mots séparés par `_` : `userRoles` → `user_roles`, `isAdmin` →
    `is_admin` (les motifs lisent des noms en snake_case)."""
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", nom or "")


def nature(alias: str, colonnes=()) -> Optional[str]:
    """`session`, `secret`, `droits`, `identite` — ce dont le NOM du tableau a l'air,
    et, pour un nom ambigu (`_DROITS_SI_PERSONNE`), ses `colonnes` connues — ou None."""
    alias = _mots(alias)
    for cle, motif in (("session", _SESSION), ("secret", _SECRET), ("droits", _DROITS),
                       ("identite", _IDENTITE)):
        if motif.search(alias):
            return cle
    if _DROITS_SI_PERSONNE.search(alias) and any(
            c == LIEE_A_UNE_PERSONNE or _PERSONNE.match(_mots(c)) for c in colonnes):
        return "droits"
    return None


def champ_d_acces(champ: str, alias: str, colonnes=()) -> bool:
    """Le champ `champ` du tableau `alias` décide-t-il d'un accès ? Un nom ambigu
    (`role`…) seulement sur un tableau de comptes, de profils ou de membres."""
    champ = _mots(champ)
    return bool(_CHAMP_ACCES.match(champ)
                or (_CHAMP_ACCES_SUR_UN_COMPTE.match(champ)
                    and (nature(alias, colonnes) == "identite"
                         or _MEMBRES.match(_mots(alias)))))


def colonnes(manifest: dict) -> dict[str, set[str]]:
    """Les colonnes CONNUES de chaque alias, réunies par NUMÉRO de tableau (deux alias
    d'un tableau ont les mêmes colonnes) : ses `fields` déclarés, et ce que chaque rôle
    y pose, y ajoute ou y borne (`set`, `add`, `rows`), et `LIEE_A_UNE_PERSONNE` quand un
    rôle en borne une par `$email`. Le manifeste seul, sans le schéma : une colonne
    jamais nommée n'y est pas."""
    m = manifest or {}
    tables = m.get("tables") or {}
    numero = {a: str((t or {}).get("table")) if isinstance(t, dict) else a
              for a, t in tables.items()}
    par_numero: dict[str, set[str]] = {}

    def ajoute(alias, noms):
        if alias in numero and noms:
            par_numero.setdefault(numero[alias], set()).update(
                c for c in noms if isinstance(c, str))

    for alias, t in tables.items():
        t = t if isinstance(t, dict) else {}
        ajoute(alias, t.get("fields") or [])
        ajoute(alias, _ecrits(t))
    for r in (m.get("roles") or {}).values():
        r = r if isinstance(r, dict) else {}
        for alias, t in (r.get("tables") or {}).items():
            if isinstance(t, dict):
                ajoute(alias, t.get("fields") or [])
                ajoute(alias, _ecrits(t))
        for alias, champs in (r.get("rows") or {}).items():
            ajoute(alias, champs or {})
            if isinstance(champs, dict) and LIEE_A_UNE_PERSONNE in champs.values():
                ajoute(alias, [LIEE_A_UNE_PERSONNE])
    return {a: par_numero.get(numero[a], set()) for a in tables}


def admin(role: str, defaut: Optional[str]) -> bool:
    return role != defaut and bool(_ADMIN.match(role))


def gestes(t: dict) -> list[str]:
    """Ce qu'un tableau (vu par un rôle) écrit : `set`, `add`, `remove`, `files`…"""
    t = t or {}
    out = [k for k in ("set", "add") if t.get(k)]
    out += sorted(k for k, v in t.items()
                  if k not in _LECTURE and k not in ("set", "add")
                  and (k != "files" or joint(t)) and v not in
                  (None, False, [], {}, ""))
    return out


def ecrit(manifest: dict) -> bool:
    """Le manifeste écrit quelque part : un tableau, ou un dépôt de fichiers."""
    m = manifest or {}
    return bool(m.get("files")) or any(gestes(t) for t in (m.get("tables") or {}).values())


def _ecrits(t: dict) -> list[str]:
    """Les champs qu'un tableau vu par un rôle pose ou ajoute."""
    return sorted(set((t or {}).get("set") or {}) | set((t or {}).get("add") or []))


def _v(regle: str, table: Optional[str], ops: list[str], role: Optional[str], fix: str,
       field: Optional[str] = None) -> dict:
    out = {"rule": regle, "table": table, "op": ",".join(ops), "role": role, "fix": fix}
    if field:
        out["field"] = field
    return out


def _lecture_seule(role: str, alias: str) -> str:
    return (f'in roles.{role}.tables set "{alias}": {{"set": {{}}, "add": []'
            + '} (and "remove": false if declared, and no "files": true). If roles.' + role + " has no `tables` "
            "key yet, add one listing EVERY table the role keeps (`true` keeps a table as "
            "declared): a `tables` key opens only the tables it names.")


def _perimetre_du_role(role: dict, numero: dict) -> dict[str, set[str]]:
    """Les colonnes qui bornent les lignes d'un rôle, par NUMÉRO de tableau, comme
    l'exécution les applique (`apps_roles.lignes_du_lecteur`) : l'union des `rows` de
    TOUS les alias d'un même tableau, qui le bornent sous chacun de ses alias."""
    out: dict[str, set[str]] = {}
    for alias, champs in ((role or {}).get("rows") or {}).items():
        if alias in numero and champs:
            out.setdefault(numero[alias], set()).update(champs)
    return out


def violations(manifest: dict, portees: Optional[list] = None) -> list[dict]:
    """Ce qui empêche l'app d'être exposée : `[{rule, table, op, role, field?, fix}]`.
    Vide = le standard est respecté. `portees` = les périmètres que `set_scope` pose sur
    les partages vivants (`{numéro: {champ: valeur}}` chacun) : leurs colonnes bornent
    des lignes comme celles des rôles."""
    m = manifest or {}
    tables = m.get("tables") or {}
    roles = m.get("roles") or {}
    out: list[dict] = []
    if not roles:
        for alias in sorted(tables):
            ops = gestes(tables[alias])
            if ops:
                out.append(_v(
                    "writes_without_roles", alias, ops, None,
                    "Declare `roles` with a read-only `default_role` (the `roles_example` "
                    f"of this refusal) where \"{alias}\" is read-only for the default role, "
                    "and give its writes with op=set_role role=member; or scope the default "
                    f'role\'s rows to the viewer: roles.viewer.rows.{alias} = '
                    '{"<email column>": "$email"}.'))
        if m.get("files"):
            out.append(_v("writes_without_roles", None, ["upload"], None,
                          'Declare `roles` and a `default_role` (e.g. "roles": {"viewer": {}}, '
                          '"default_role": "viewer"): a role may keep `files` (each viewer '
                          'uploads their own files), or set "files": false.'))
        return out

    defaut = m.get("default_role")
    # Les colonnes qui bornent des lignes, par NUMÉRO de tableau comme à l'exécution :
    # deux alias d'un même tableau partagent son périmètre, on juge leur union. Celles
    # des rôles (`rows`) et celles des partages (`set_scope`).
    numero = {a: str((t or {}).get("table")) for a, t in tables.items()}
    cols = colonnes(m)
    perimetres: dict[str, set[str]] = {}
    for r in roles.values():
        for alias, champs in ((r or {}).get("rows") or {}).items():
            if alias in numero:
                perimetres.setdefault(numero[alias], set()).update(champs or {})
    for p in portees or ():
        for ns, champs in (p or {}).items():
            perimetres.setdefault(str(ns), set()).update(champs or {})

    for nom in roles:
        if admin(nom, defaut):
            continue
        est_defaut = nom == defaut
        qui = f"default role `{nom}`" if est_defaut else f"role `{nom}`"
        vu = resserrer(m, nom).get("tables") or {}
        propres = _perimetre_du_role(roles[nom], numero)
        for alias in sorted(vu):
            t = vu[alias] or {}
            ops = gestes(t)
            if not ops:
                continue
            ns = str(t.get("table"))
            borne = bool(propres.get(ns))
            if nature(alias, cols.get(alias, ())) == "droits":
                out.append(_v(
                    "access_table_write", alias, ops, nom,
                    f'Table "{alias}" grants access: only an admin role (named admin or '
                    f"owner, not the default role) may write it. Remove its writes from {qui}: "
                    + _lecture_seule(nom, alias)))
                continue
            if est_defaut and not borne:
                out.append(_v(
                    "default_role_writes", alias, ops, nom,
                    f"The default role must be read-only, or write only the viewer's own "
                    f"rows. Either make it read-only on \"{alias}\": "
                    + _lecture_seule(nom, alias)
                    + f' Or scope its rows: roles.{nom}.rows.{alias} = {{"<column holding '
                    'the viewer\'s email>": "$email"} (or "$share" for the value set on '
                    "their share with op=set_scope); that column must not be in its `set`."))
                continue
            for champ in _ecrits(t):
                if champ_d_acces(champ, alias, cols.get(alias, ())):
                    out.append(_v(
                        "access_field_write", alias, ops, nom,
                        f'Field "{champ}" decides access: remove it from roles.{nom}.tables.'
                        f"{alias}.set / .add; only an admin role may write it.", field=champ))
                elif (champ in perimetres.get(ns, set())
                      and champ not in propres.get(ns, set())):
                    # Sa propre colonne de périmètre : l'exécution la refuse sous tout
                    # alias du tableau (403 `row_scope_field`), le manifeste seulement
                    # sous l'alias qui la borne. Celle d'un autre rôle ou d'un partage :
                    # rien d'autre ne la refuse.
                    out.append(_v(
                        "scope_field_write", alias, ops, nom,
                        f'Column "{champ}" scopes rows of table "{alias}" for another role '
                        f"or a share (op=set_scope): {qui} could move rows into someone "
                        f"else's scope. Remove it from roles.{nom}.tables.{alias}.set / "
                        ".add (only an admin role may write it), or make it the column that "
                        f"scopes {qui}'s own rows (roles.{nom}.rows.{alias}).", field=champ))
    return out


def a_surveiller(manifest: dict) -> list[str]:
    """Les avertissements qui ne refusent pas : identité, sessions, secrets écrits par un
    rôle non administrateur (sans rôles : par chaque lecteur). Une ligne par tableau."""
    m = manifest or {}
    roles = m.get("roles") or {}
    defaut = m.get("default_role") if roles else None
    noms = [r for r in roles if not admin(r, defaut)] if roles else [None]
    out: list[str] = []
    for nom in noms:
        qui = (f"Default role `{nom}`" if nom == defaut else f"Role `{nom}`") if nom \
            else "Every viewer (no `roles`)"
        vu = resserrer(m, nom).get("tables") or {}
        cols = colonnes(m)
        for alias in sorted(vu):
            t = vu[alias] or {}
            nat = nature(alias, cols.get(alias, ()))
            if not gestes(t) or nat == "droits":
                continue  # rien d'écrit, ou un refus (`violations`)
            if nat:
                out.append(f"{qui} can write table “{alias}”, which looks like "
                           f"{_NATURE[nat]}: a viewer could change who they are. Keep its "
                           "writes to an admin role, or scope its rows (`rows`).")
                continue
            if _DROITS_SI_PERSONNE.search(_mots(alias)):
                out.append(f"{qui} can write table “{alias}”, whose name looks like roles "
                           "or access, but none of its declared columns names a person: if "
                           "it grants access, declare that column (`fields`) and keep its "
                           "writes to an admin role.")
            secrets = [c for c in _ecrits(t) if _CHAMP_SECRET.match(c)]
            if secrets:
                out.append(f"{qui} can write {', '.join(secrets)} on table “{alias}”: these "
                           "fields look like secrets. Keep them to an admin role.")
    if roles:
        ouvertes = {a for nom in roles for a in resserrer(m, nom).get("recipes") or {}}
        out += [f"No role opens the recipe “{a}”: only the app's editors can run it. It "
                "writes a table no role writes; name it in the `recipes` of a role "
                "(roles.<role>.recipes) to open it."
                for a in sorted(set(m.get("recipes") or {}) - ouvertes)]
    return out


def roles_a_declarer(manifest: dict) -> Optional[str]:
    """Le manifeste sans rôles qui écrit : les `roles` à y ajouter, UNE fois par refus
    (pas dans chaque violation — un manifeste de cent tableaux ferait un refus de cent
    fois cent noms). Chaque tableau y est nommé : une clé `tables` dans un rôle n'ouvre
    que ceux qu'elle nomme."""
    m = manifest or {}
    if m.get("roles") or not ecrit(m):
        return None
    tables = m.get("tables") or {}
    # `remove` s'hérite du manifeste : l'exemple le retire là où il est déclaré, sinon le
    # rôle par défaut qu'il propose écrirait encore. Un rôle qui n'écrit rien lit les
    # fichiers joints sans les changer : rien à retirer.
    vues = ", ".join(f'"{a}": {{"set": {{}}, "add": []'
                     + (', "remove": false' if tables[a].get("remove") else "")
                     + "}" if gestes(tables[a])
                     else f'"{a}": true' for a in sorted(tables))
    return ('"roles": {"viewer": {"label": "Viewer", "tables": {' + vues + '}}, '
            '"member": {"label": "Member"}}, "default_role": "viewer"')


def _ligne(v: dict) -> str:
    ou = f"table “{v['table']}”" if v.get("table") else "files"
    champ = f", field “{v['field']}”" if v.get("field") else ""
    role = f", role `{v['role']}`" if v.get("role") else ", every viewer (no roles)"
    return f"[{v['rule']}] {ou}{champ}, op {v['op']}{role}. Fix: {v['fix']}"


def message(vs: list[dict], exposition: list[str], geste: str,
            roles: Optional[str] = None) -> str:
    """Le texte du refus : seul ce texte atteint un agent en MCP — il porte tout (au
    plus `MAX_DANS_LE_MESSAGE` violations détaillées ; toutes dans `details`)."""
    lignes = [_ligne(v) for v in vs[:MAX_DANS_LE_MESSAGE]]
    reste = len(vs) - len(lignes)
    return (f"APP_SECURITY_STANDARD: {geste} refused. This app {' and '.join(exposition)}, "
            "so its manifest must meet the app security standard (docs/apps.md § App "
            f"security standard), and it has {len(vs)} violation"
            f"{'s' if len(vs) > 1 else ''}:\n- " + "\n- ".join(lignes)
            + (f"\n- … and {reste} more (see `details`)." if reste > 0 else "")
            + (f"\nroles_example (add to the manifest): {roles}" if roles else "")
            + "\nThe app keeps serving as it is. Write the corrected manifest (op=update "
            "with `manifest`, or op=validate to check it first): a write that makes the "
            "app compliant is accepted. Or stop exposing it (unshare its Use shares, "
            "op=act_as enabled=false).")


def apercu(vs: list[dict], exposition: Optional[list[str]] = None,
           exige: bool = True) -> list[str]:
    """Les violations d'un geste qui n'est pas refusé, en UN avertissement (il passe en
    tête, sans pousser dehors ceux du HTML) : une app que personne d'autre n'atteint, ou
    une app exposée (`exposition`) sur une instance qui n'exige pas le standard
    (`apps.standard_exige`, `exige`)."""
    if not vs:
        return []
    noms = sorted({f"{v['rule']} on “{v['table'] or 'files'}”" for v in vs})
    compte = (f"{len(vs)} violation{'s' if len(vs) > 1 else ''} ({', '.join(noms[:5])}"
              f"{', …' if len(noms) > 5 else ''}). op=validate with the manifest lists "
              "each one and its fix (`security_violations`).")
    if exposition:
        return [f"This app {' and '.join(exposition)}, and its manifest does not meet the "
                "app security standard (warned, not refused, on this instance; an instance "
                f"that enforces it refuses this write): {compte}"]
    ou = "would be refused (app security standard)" if exige else (
        "would be refused on an instance that enforces the app security standard")
    return [f"Not exposed yet, but sharing it as Use, lending it (act_as) or any write "
            f"once shared {ou}: {compte}"]
