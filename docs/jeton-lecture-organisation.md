# Lire une organisation entière par un jeton

Pour transférer une organisation vers un autre service, un outil doit lire tout ce qu'elle
possède. Un jeton d'API ordinaire est la personne : il lit aussi ses autres organisations
et ses objets personnels, et il écrit. La portée `orgs` donne exactement la lecture d'une
organisation.

    {"orgs": {"<id>": "read"}}

Une seule organisation, `read` seulement, aucune autre famille de portée à côté.

## Vie du jeton

- **Création** : `POST /api/me/tokens`, avec `ttl_days` = 1 (exigé, refusé au-delà). Par un
  administrateur de l'organisation, pour lui-même, depuis le tableau de bord
  (`session_tableau_de_bord`). Son rôle est celui écrit en base : l'escalade de plateforme
  ne compte pas. Ni un jeton, ni un émetteur, ni une clé d'org n'en crée.
- **À chaque requête** : le jeton vit, le compte n'est pas en pause, son porteur administre
  encore l'organisation, qui n'est pas archivée.
- **Révocation** : par son porteur (`DELETE /api/me/tokens/{id}`) ou par tout administrateur
  de l'organisation (`GET|DELETE /api/orgs/{id}/read-tokens`), qui voit ce genre de jeton et
  aucun autre jeton d'un membre.
- **Journal** : une ligne à la création et à la révocation (`org.read_token.created`,
  `org.read_token.revoked`), et une par requête, refus compris, avec l'`op`.

Le jeton se présente dans `Authorization`, avec `X-Oto-Org: <id>`. Dans l'adresse, ou avec
`X-Oto-View-As`, `X-Oto-Run` ou `X-Oto-Group`, il est refusé. La face MCP le refuse, comme
tout jeton à portée.

## Refus

`403 token_scope_forbidden`, et la raison dans `details.reason` :

| raison | ce qu'elle dit |
| --- | --- |
| `org_scope_route` | la route, l'`op`, un champ ou une valeur n'est pas ouvert |
| `org_scope_other_org` | une autre organisation est demandée |
| `org_scope_role_lost` | le porteur n'administre plus l'organisation, ou elle est archivée |
| `org_scope_header` | en-tête manquant ou refusé, ou jeton dans l'adresse |

À la création : `400 invalid_scopes`, `400 org_read_token_ttl`, `403 org_admin_required`,
`403 org_read_token_session_required`.

## Ce qui le tient

| cran | où |
| --- | --- |
| les routes, `op` et champs ouverts : une table, tout le reste est fermé | `auth/lecture_d_org.LECTURES` |
| une route réservée à une session (`/api/me/apps`) : le jeton se reconnaît à son début `oto_lecture_`, les autres sont refusés sans être cherchés ; la portée en base décide seule | `api.base._authenticate` |
| l'organisation : un verrou de nature `LECTURE`, strict quels que soient les réglages, et qui n'est pas un travail hébergé | `verrou_org` |
| la propriété : l'organisation et toutes ses équipes, rien d'autre, par liste comme par identifiant | `ownership.a_l_org_lue` |
| aucune écriture : chaque transaction est `READ ONLY` ; la transaction, jamais la session | `db._conn.lecture_seule` |
| les liens de fichier : une heure au plus, jamais au-delà du jeton | `media_store._duree_admise` |
| ce que la réponse tait | `capabilities/_lecture_d_org_sorties` |

**Ouvrir une route de plus** demande une entrée dans `LECTURES` et une dans `SORTIES`. Un
handler admis ne doit rien écrire, même un compteur : l'écriture lèverait. Un fil ouvert à
la main (`threading.Thread`) perd le contexte, donc la lecture seule : passer par
`run_in_threadpool`.

## Ce qu'une réponse ne porte pas

- **Aucun champ neuf** : enveloppes et fiches se rendent par liste de champs gardés, à compléter
  dans `_lecture_d_org_sorties` pour qu'un champ de plus sorte. Le contenu part tel quel :
  corps, lignes, schémas, emplacements d'une procédure, entrée d'un agent.
- **Aucune adresse qui ouvre un accès** : `mcp_slug`, `mcp_url`, `share_url`, `public_url`,
  `hook_url` sont nuls ; `open_by_link` dit qu'une adresse existe et s'ouvre sans compte.
- Ni adresse e-mail, ni secret, ni nom de secret, ni facturation.
- D'un lien de projet vers l'objet d'un autre propriétaire : son genre et son identifiant,
  avec `outside_org: true`.
- D'un partage avec une personne : son droit, et `member`, sans son identifiant.
- Des agents que leur auteur garde pour lui : rien, ils sont comptés.

La liste des fichiers ne signe aucun lien ; la fiche d'un fichier en signe un. Un lien déjà
rendu survit à la révocation du jeton, jusqu'à une heure.

## Ce que le jeton laisse : `GET /api/orgs/{id}/transfer-scope`

Des nombres par genre, sans titre ni nom : objets personnels des membres rangés dans
l'organisation, objets reçus d'un autre propriétaire, nœuds natifs, connexions. Avec le
porteur, la portée et l'échéance du jeton. Dans une organisation de trois membres ou moins,
les objets personnels se disent `any` (il en reste, ou aucun), et `count` est nul.

Essais : `tests/test_lecture_d_org_*.py`, sur le banc `tests/_banc_lecture_d_org.py`.
