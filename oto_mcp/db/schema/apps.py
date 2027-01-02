"""DDL du domaine « apps » — fragment du schéma assemblé par `db/_schema.py`.

Ce module ne porte QUE du DDL, en chaînes SQL, et n'est jamais exécuté seul.

**Une app est un écran bâti par un utilisateur sur la plateforme** (`oto_apps`,
`docs/apps.md`) : un manifeste (les tableaux, champs, agents qu'elle touche), du HTML, une
vignette. Elle appartient à un PROJET et en hérite l'accès, comme une page — mais ce
n'est PAS une page de mémoire : elle n'entre ni dans l'arbre des pages, ni dans la
base de connaissance (`oto_search` la trouve par son titre seulement). Ses révisions sont à part
(`app_revisions`), comme celles des pages.
"""
from __future__ import annotations

APPS = """
-- Une app : un écran rangé dans un projet, dont il hérite l'accès.
CREATE TABLE IF NOT EXISTS apps (
    id BIGSERIAL PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    -- Ce que l'app peut toucher : tableaux et champs lus, écritures permises, agents
    -- lus ou lancés, dépôt de fichiers. Validé au serveur à chaque écriture.
    manifest JSONB NOT NULL DEFAULT '{}'::jsonb,
    html TEXT NOT NULL DEFAULT '',
    -- Image publiée sur le stockage média, ou couleur + emoji, et les réglages du
    -- dessin qui l'a produite. NULL = la tuile par défaut.
    thumbnail JSONB,
    created_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Le dernier auteur : celui dont les droits bornent l'app (auteur ∩ lecteur).
    updated_by TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    archived_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS apps_project_idx ON apps (project_id) WHERE archived_at IS NULL;

-- Chaque état ANTÉRIEUR d'une app, écrit avant chaque mise à jour : de quoi restaurer.
CREATE TABLE IF NOT EXISTS app_revisions (
    id BIGSERIAL PRIMARY KEY,
    app_id BIGINT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    manifest JSONB NOT NULL,
    html TEXT NOT NULL,
    thumbnail JSONB,
    edited_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS app_revisions_app_idx ON app_revisions (app_id, id DESC);
"""

CONSENTEMENTS = """
-- Le consentement d'un LECTEUR à UN geste précis d'une app (écrire une valeur, ajouter
-- une ligne, lancer un agent), émis par le cadre parent hors de l'iframe, à usage
-- unique. Une fois brûlé, la ligne reste : c'est le journal des gestes d'app (qui,
-- quelle app, quoi, quand, sous quel geste d'écriture, quel travail lancé).
CREATE TABLE IF NOT EXISTS app_consents (
    id BIGSERIAL PRIMARY KEY,
    -- Empreinte SHA-256 du jeton : le jeton lui-même n'est jamais stocké.
    token_hash TEXT NOT NULL UNIQUE,
    app_id BIGINT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    sub TEXT NOT NULL,
    action TEXT NOT NULL,
    -- Empreinte des arguments du geste, calculée au serveur à l'émission ET à l'usage.
    fingerprint TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    -- Le geste d'écriture (`datastore_row_revisions.geste_id`) et le travail lancé.
    geste_id TEXT,
    job_id BIGINT
);
CREATE INDEX IF NOT EXISTS app_consents_app_idx ON app_consents (app_id, id DESC);
CREATE INDEX IF NOT EXISTS app_consents_sub_idx ON app_consents (sub);
"""

PROPRIETE = """
-- Une app a son PROPRIÉTAIRE, comme un tableau : une personne, une équipe ou une org
-- (`ownership`, kind `app`), et ses partages (`resource_grants`, resource_type `app`).
-- `context_org_id` : l'org où une app PERSO a été créée — là où vivent ses tableaux et
-- ses agents, là où elle se liste. `project_id` n'est plus lu : il ne donne plus
-- d'accès ; un projet RANGE une app (`app_projects`), sans rien ouvrir.
ALTER TABLE apps ADD COLUMN IF NOT EXISTS owner_type TEXT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS owner_id TEXT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS context_org_id BIGINT REFERENCES orgs(id) ON DELETE SET NULL;
ALTER TABLE apps ALTER COLUMN project_id DROP NOT NULL;
CREATE INDEX IF NOT EXISTS apps_owner_idx ON apps (owner_type, owner_id);
-- `owner_id` EN TÊTE : la fusion de comptes repointe la colonne d'un bloc
-- (`db/users._SUB_COLUMNS`, `owner_id = ANY(…)`), l'index ci-dessus ne lui sert pas.
CREATE INDEX IF NOT EXISTS apps_owner_id_idx ON apps (owner_id);
CREATE INDEX IF NOT EXISTS apps_context_org_idx ON apps (context_org_id);

-- Les projets où une app est RANGÉE (0..n) : elle s'affiche sur leur page. Ranger ne
-- donne aucun accès — ni à l'app, ni au projet.
CREATE TABLE IF NOT EXISTS app_projects (
    app_id BIGINT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    filed_by TEXT,
    filed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (app_id, project_id)
);
CREATE INDEX IF NOT EXISTS app_projects_project_idx ON app_projects (project_id);
-- Colonne-compte repointée d'un bloc par la fusion de comptes : indexée.
CREATE INDEX IF NOT EXISTS app_projects_filed_by_idx ON app_projects (filed_by);
"""

FICHIERS = """
-- Les fichiers qu'un LECTEUR dépose dans une app (un PDF, un tableur, un document
-- Word) pour qu'un agent les traite. Liés à l'app ET à qui les a déposés : seul lui — et
-- les runs qu'il lance, qui tournent en son nom — les lit. Les octets sont sur le
-- stockage média (`app-files/`), jamais en base.
CREATE TABLE IF NOT EXISTS app_files (
    id BIGSERIAL PRIMARY KEY,
    -- `SET NULL`, pas `CASCADE` : une app supprimée laisse ses lignes SANS app, que la
    -- purge de maintenance retire (l'objet du stockage d'abord) — jamais un objet
    -- orphelin que plus aucune ligne ne désigne. Une ligne sans app n'est lue par
    -- personne : toutes les lectures portent `app_id = …`.
    app_id BIGINT REFERENCES apps(id) ON DELETE SET NULL,
    sub TEXT NOT NULL,
    s3_key TEXT NOT NULL,
    name TEXT NOT NULL,
    media_type TEXT NOT NULL,
    size BIGINT NOT NULL,
    -- Le texte extrait AU DÉPÔT (`file_extract`, borné) et son statut (`ok`, `empty`
    -- pour un scan sans texte, `unsupported` pour une image…) : un run le reçoit sans
    -- relire l'objet, et l'app peut dire tout de suite qu'un scan n'a pas de texte.
    text TEXT,
    text_status TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS app_files_app_sub_idx ON app_files (app_id, sub, id DESC);
CREATE INDEX IF NOT EXISTS app_files_sub_idx ON app_files (sub);
"""

FICHIERS_ORIGINE = """
-- D'où vient un fichier d'app : `upload` = déposé par le lecteur dans l'app ; `agent` =
-- rendu par un agent qu'il a lancé (`oto_apps op=put_file`), pour qu'il le récupère dans
-- l'app. Colonne AJOUTÉE (révision `20261030_1400_app_files_origin`) : le fragment
-- `FICHIERS` a déjà été joué là où elle manque.
ALTER TABLE app_files ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'upload';
"""

VERSIONS = """
-- Brouillon et versions publiées d'une app (`docs/apps.md` § Brouillon et publication).
-- `drafts_enabled` : les modifications du manifeste et du HTML vont au BROUILLON, que
-- seuls ses éditeurs ouvrent ; `oto_apps op=publish` le rend vivant pour tous. Faux par
-- défaut : une app d'avant reste publiée à chaque écriture, comme avant.
ALTER TABLE apps ADD COLUMN IF NOT EXISTS drafts_enabled BOOLEAN NOT NULL DEFAULT FALSE;
-- L'état vivant est-il une version PUBLIÉE (`op=publish`, `op=restore`), et sa note.
ALTER TABLE apps ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS version_note TEXT;
-- Le brouillon, sur la ligne de l'app : publier verrouille une seule ligne. NULL = aucun.
-- Le titre et la vignette n'en ont pas : ce sont la carte, écrite en direct.
ALTER TABLE apps ADD COLUMN IF NOT EXISTS draft_manifest JSONB;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS draft_html TEXT;
-- L'auteur du brouillon : celui dont les droits bornent son aperçu (auteur ∩ lecteur).
ALTER TABLE apps ADD COLUMN IF NOT EXISTS draft_by TEXT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS draft_at TIMESTAMPTZ;
-- Une révision garde si l'état remplacé était une version publiée, et sa note : les
-- versions publiées échappent à la purge des `MAX_REVISIONS` (bornées à part).
ALTER TABLE app_revisions ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ;
ALTER TABLE app_revisions ADD COLUMN IF NOT EXISTS note TEXT;
-- Quand l'état gardé a été ÉCRIT (son `updated_at`) — `created_at` dit quand il a été
-- remplacé. NULL pour les révisions d'avant cette colonne.
ALTER TABLE app_revisions ADD COLUMN IF NOT EXISTS saved_at TIMESTAMPTZ;
"""

PRET = """
-- Une app qui MONTRE ce qu'elle déclare avec les droits d'une personne NOMMÉE
-- (`docs/apps.md` § Une app qui prête l'accès de quelqu'un) : à qui l'app est partagée
-- lit ses tableaux sans les avoir reçus lui-même. NULL = l'app ne prête rien (la règle
-- auteur ∩ lecteur, comme avant). Posé par `oto_apps op=act_as`, par la personne
-- elle-même : on ne prête que ses propres droits.
ALTER TABLE apps ADD COLUMN IF NOT EXISTS acts_as TEXT;
-- L'empreinte (sha256) du manifeste que cette personne a approuvé en prêtant ; NULL dès
-- qu'une autre personne écrit l'app : le prêt est suspendu jusqu'à un nouveau prêt.
ALTER TABLE apps ADD COLUMN IF NOT EXISTS acts_as_manifest TEXT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS acts_as_at TIMESTAMPTZ;
-- Le prêt a été COUPÉ exprès (`op=act_as enabled=false`, même si personne ne prêtait) :
-- partager l'app prête ses données, mais jamais une app où ce drapeau est vrai. Seul un
-- `enabled=true` le lève. NULL = jamais touché. Colonne AJOUTÉE (révision
-- `20270102_1400_app_share_lends`).
ALTER TABLE apps ADD COLUMN IF NOT EXISTS acts_as_off BOOLEAN;
-- Ce PARTAGE de l'app a été fait SANS ses données : ce que l'app prête n'est pas servi à
-- qui ne la tient que par lui (`capabilities/apps_pret.py`). NULL ou faux = servi. Et le
-- même choix sur un partage en attente, qu'il porte jusqu'à l'inscription. Colonnes
-- AJOUTÉES (révision `20270102_1400_app_share_lends`), nullables.
ALTER TABLE resource_grants ADD COLUMN IF NOT EXISTS app_sans_pret BOOLEAN;
ALTER TABLE org_invitations ADD COLUMN IF NOT EXISTS resource_sans_pret BOOLEAN;
-- Le réglage de l'ORG de l'app : ses apps peuvent-elles prêter. NULL = le défaut de
-- l'instance (`OTO_APPS_ACT_AS_DEFAULT`, éteint s'il n'est pas déclaré) ; TRUE / FALSE =
-- le choix d'un admin de l'org (`oto_org_settings domain=apps_act_as`).
ALTER TABLE orgs ADD COLUMN IF NOT EXISTS apps_act_as BOOLEAN;
"""

ROLES = """
-- Le rôle d'APP d'un partage (`docs/apps.md` § Rôles d'une app) : la clé d'un des rôles
-- que le manifeste déclare (`manifest.roles`), posée par qui gouverne l'app
-- (`oto_apps op=set_role`). Il RESSERRE ce que le manifeste ouvre à ce lecteur
-- (tableaux, champs, valeurs, ajouts, agents, fichiers) — jamais plus. NULL = le rôle
-- par défaut du manifeste (`default_role`). Sur le partage même : il part avec lui
-- (retrait ; un partage échu le garde, et le retrouve s'il est repris), suit la fusion
-- de comptes et l'export comme lui. Colonne AJOUTÉE
-- (révision `20261209_0852_app_roles`) : le fragment `grants.GRANTS` a déjà été joué.
ALTER TABLE resource_grants ADD COLUMN IF NOT EXISTS app_role TEXT;
-- L'IDENTITÉ d'un partage (`docs/apps.md` § Accès par l'app) : un numéro jamais repris,
-- tiré à sa pose (`db.grant_resource`). Changer son rôle ou son échéance tant qu'il est
-- vivant le garde ; le reposer après son échéance, ou après un retrait, en tire un
-- neuf. Ce qui ne vaut que sous CE partage (`app_table_access.share_id`) ne revit donc
-- jamais sous un autre. NULL = un partage d'avant la colonne, numéroté à sa prochaine
-- pose ou au premier accès par l'app ouvert sous lui. Nullable sans défaut : catalogue
-- seul (un `DEFAULT nextval` réécrirait la table).
CREATE SEQUENCE IF NOT EXISTS resource_grants_share_id_seq;
ALTER TABLE resource_grants ADD COLUMN IF NOT EXISTS share_id BIGINT;
-- Le PÉRIMÈTRE DE LIGNES d'un partage d'app (`docs/apps.md` § Périmètre de lignes) :
-- `{"<numéro du tableau>": {"<champ>": <valeur>}}`, posé par qui gouverne l'app ET
-- peut partager chaque tableau nommé (`oto_apps op=set_scope`). Dans l'appel de l'app,
-- ce lecteur ne voit, n'écrit et n'ajoute que les lignes dont chaque champ porte sa
-- valeur ; c'est aussi la valeur que lit un rôle qui déclare `rows: {…: "$share"}`.
-- NULL = aucun périmètre posé. Rangé par NUMÉRO de tableau, jamais par le nom que lui
-- donne le manifeste : un renommage ne l'éteint pas. Part avec le partage, suit la
-- fusion de comptes comme lui (UPDATE de `principal_id`).
ALTER TABLE resource_grants ADD COLUMN IF NOT EXISTS app_scope JSONB;
"""

ACCES_PAR_L_APP = """
-- Un tableau ouvert à quelqu'un À TRAVERS UNE APP SEULEMENT (`docs/apps.md` § Accès par
-- l'app) : il le lit — et l'écrit, `permission = 'write'`, par les seuls gestes de
-- l'app — dans l'appel de CETTE app, borné par son manifeste et son rôle d'app. Nulle
-- part ailleurs : aucune lecture de `resource_grants` ne voit cette table, ni les
-- outils `data_*`, ni la face REST des tableaux, ni l'écran Tableaux. Posé par qui
-- gouverne l'app ET le tableau (`oto_apps op=grant_through_app`). Ne vaut que tant que
-- le même principal tient, VIVANT, le partage de l'app sous lequel il a été ouvert
-- (`share_id` = `resource_grants.share_id`) : il part avec lui, et ne revient pas avec
-- un partage reposé (après retrait, échéance, transfert…) — il se rouvre.
CREATE TABLE IF NOT EXISTS app_table_access (
    app_id BIGINT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    ns_id BIGINT NOT NULL REFERENCES user_datastores(id) ON DELETE CASCADE,
    principal_type TEXT NOT NULL CHECK (principal_type IN ('user', 'group', 'org')),
    principal_id TEXT NOT NULL,
    permission TEXT NOT NULL CHECK (permission IN ('read', 'write')),
    share_id BIGINT NOT NULL,
    granted_by TEXT,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (app_id, ns_id, principal_type, principal_id)
);
-- La fusion de comptes repointe `principal_id` et `granted_by` d'un bloc : indexés, sinon
-- un balayage complet de la table (garde `tests/test_repointer_residus_alias.py`).
CREATE INDEX IF NOT EXISTS app_table_access_principal_idx ON app_table_access (principal_id);
CREATE INDEX IF NOT EXISTS app_table_access_granted_by_idx ON app_table_access (granted_by);
"""

LECTURES = """
-- Le JOURNAL DES LECTURES d'app (`docs/apps.md` § Journal des lectures) : qui a lu quel
-- tableau par quelle app, quel jour — des COMPTEURS, pas une ligne par lecture (une app
-- ouvre son écran par huit à quinze lectures et se rafraîchit). Écrit APRÈS la lecture,
-- hors de son emprunt au pool (`capabilities/apps_appel._call_journalise`). Lu par qui
-- gouverne l'app ou le tableau (`oto_apps op=reads`). Purgé au-delà de 180 jours par
-- `oto-mcp maintenance app-reads`.
-- `access` : par où le lecteur atteignait le tableau — `own` (son propre partage),
-- `app` (À TRAVERS l'app seulement, `app_table_access`), `lent` (par l'accès que l'app
-- PRÊTE, `apps.acts_as` ; noté `own` avant la révision `20270102_1400_app_share_lends`,
-- qui élargit ce CHECK), `run` (un agent lancé depuis l'app, par l'accès de l'app :
-- `row_reads` y compte les ouvertures du tableau, `rows_served` reste 0, le run lisant
-- par les outils de tableau).
-- `day` : le jour UTC.
CREATE TABLE IF NOT EXISTS app_reads (
    app_id BIGINT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    day DATE NOT NULL,
    ns_id BIGINT NOT NULL REFERENCES user_datastores(id) ON DELETE CASCADE,
    sub TEXT NOT NULL,
    access TEXT NOT NULL CHECK (access IN ('own', 'app', 'run', 'lent')),
    row_reads INTEGER NOT NULL DEFAULT 0,
    aggregate_reads INTEGER NOT NULL DEFAULT 0,
    rows_served BIGINT NOT NULL DEFAULT 0,
    first_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (app_id, day, ns_id, sub, access)
);
-- Le gérant d'un tableau lit par lui ; la purge, par le jour.
CREATE INDEX IF NOT EXISTS app_reads_ns_idx ON app_reads (ns_id, day);
CREATE INDEX IF NOT EXISTS app_reads_day_idx ON app_reads (day);
-- La fusion de comptes repointe `sub` d'un bloc.
CREATE INDEX IF NOT EXISTS app_reads_sub_idx ON app_reads (sub);
"""

EDITEUR = """
-- QUI a écrit l'état vivant et le brouillon, à côté de leur AUTEUR (`updated_by`,
-- `draft_by`), celui dont les droits bornent l'app. Un éditeur qui n'atteint pas tous
-- les tableaux de l'app la modifie sans en devenir l'auteur, tant qu'il ne change ni
-- ses tableaux ni ses agents (`docs/apps.md` § Modifier une app sans ses tableaux) :
-- les deux diffèrent alors. NULL = l'auteur (états d'avant ces colonnes).
ALTER TABLE apps ADD COLUMN IF NOT EXISTS edited_by TEXT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS draft_edited_by TEXT;
-- Chaque version gardée garde aussi son AUTEUR, à côté de qui l'a écrite (`edited_by`).
-- NULL = révision d'avant cette colonne.
ALTER TABLE app_revisions ADD COLUMN IF NOT EXISTS author TEXT;
"""

ECRIVAINS = """
-- Qui a écrit le MANIFESTE en ligne, et de qui vient TOUT son HTML (`db/app_ecrivains.py`,
-- `docs/apps.md` § Partager prête les données). NULL = pas su. Un nom ne vaut que si
-- `writers_at` = `updated_at` (`draft_writers_at` = `draft_at`) : un code qui ne connaît
-- pas ces colonnes écrit l'app sans les toucher, et le nom cesse alors de se lire.
ALTER TABLE apps ADD COLUMN IF NOT EXISTS manifest_by TEXT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS html_by TEXT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS writers_at TIMESTAMPTZ;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS draft_manifest_by TEXT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS draft_html_by TEXT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS draft_writers_at TIMESTAMPTZ;
-- Ceux de l'état gardé : une restauration les reprend. NULL = révision d'avant.
ALTER TABLE app_revisions ADD COLUMN IF NOT EXISTS manifest_by TEXT;
ALTER TABLE app_revisions ADD COLUMN IF NOT EXISTS html_by TEXT;
"""

IMAGES_CONNUES = """
-- Les images CONNUES (`oto_mcp/images_connues.py`) : chaque adresse d'image apprise
-- AVANT qu'une app ne soit ouverte (HTML enregistré d'une app, ligne écrite côté
-- serveur), et sa copie dans le stockage média, sous `app-images/<empreinte>`. Le
-- cadre d'une app ne charge que ces copies : une adresse composée à la lecture n'a pas
-- de ligne ici, donc pas de copie, et ne quitte jamais la plateforme.
CREATE TABLE IF NOT EXISTS images_connues (
    -- SHA-256 hexadécimal de l'adresse EXACTE : la clé que le front calcule aussi.
    empreinte TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    -- Ce qui l'a apprise : `app` (HTML ou manifeste enregistré) ou `ligne`.
    origine TEXT NOT NULL CHECK (origine IN ('app', 'ligne')),
    -- `a_copier` → `copiee` | `refusee` (terminal).
    etat TEXT NOT NULL DEFAULT 'a_copier' CHECK (etat IN ('a_copier', 'copiee', 'refusee')),
    essais INT NOT NULL DEFAULT 0,
    detail TEXT,
    octets INT,
    type_image TEXT,
    appris_le TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    prochain_essai TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reservee_jusqu_a TIMESTAMPTZ,
    copiee_le TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS images_connues_a_copier_idx
    ON images_connues (prochain_essai) WHERE etat = 'a_copier';
-- Les orgs qui ont appris chaque adresse (l'org de l'app, l'org du tableau) : son
-- effacement retire ses rattachements, et une adresse qui n'en a plus est retirée, sa
-- copie avec (`db/images_connues.balayer`). Le plafond par org se compte ici.
CREATE TABLE IF NOT EXISTS images_connues_orgs (
    empreinte TEXT NOT NULL REFERENCES images_connues(empreinte) ON DELETE CASCADE,
    org_id BIGINT NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    appris_le TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (empreinte, org_id)
);
CREATE INDEX IF NOT EXISTS images_connues_orgs_org_idx ON images_connues_orgs (org_id);
"""

ARBRES = """
-- Une app en PLUSIEURS FICHIERS (`docs/apps.md` § Une app en plusieurs fichiers) : un
-- ARBRE ordonné de fichiers texte, que le serveur assemble bout à bout en un HTML. Le
-- HTML assemblé reste dans `apps.html` / `apps.draft_html` (ce que l'app sert, ce que
-- chaque crochet lit) ; l'arbre dit de quels fichiers il est fait.
-- Un CONTENU de fichier, adressé par son sha256, une fois par app : deux versions qui
-- gardent le même fichier ne le stockent qu'une fois — l'historique ne paie que ce qui
-- change. Ramassé sous le verrou de l'app quand plus aucun arbre ne le cite.
-- `app_id` SANS clé étrangère (ici et dans `app_trees`) : lien logique, comme le
-- classement de l'export le déclare (`Via("apps", fk=False)`) — une app ne se supprime
-- que par une purge de périmètre, qui retire ces lignes avant elle ; et une révision
-- descendue sous la naissance des apps n'a pas à connaître ces tables.
CREATE TABLE IF NOT EXISTS app_blobs (
    app_id BIGINT NOT NULL,
    sha256 TEXT NOT NULL,
    content TEXT NOT NULL,
    -- Octets UTF-8 : ce que le budget des révisions compte.
    size INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (app_id, sha256)
);
-- Un ARBRE : les chemins, dans l'ordre d'assemblage, et l'empreinte de chaque contenu.
-- Immuable, adressé par son empreinte (unique par app) ; ramassé comme un contenu.
CREATE TABLE IF NOT EXISTS app_trees (
    id BIGSERIAL PRIMARY KEY,
    app_id BIGINT NOT NULL,
    sha256 TEXT NOT NULL,
    paths TEXT[] NOT NULL,
    blobs TEXT[] NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (app_id, sha256)
);
-- L'arbre de l'état vivant, du brouillon, d'une révision. NULL = une app d'un seul
-- fichier (l'état de toutes les apps d'avant) : rien ne change pour elle. Sans clé
-- étrangère : l'arbre et l'app se citent l'un l'autre, le ramassage tient le lien.
ALTER TABLE apps ADD COLUMN IF NOT EXISTS tree_id BIGINT;
ALTER TABLE apps ADD COLUMN IF NOT EXISTS draft_tree_id BIGINT;
ALTER TABLE app_revisions ADD COLUMN IF NOT EXISTS tree_id BIGINT;
"""

FICHIERS_DE_LIGNE = """
-- Les fichiers JOINTS à une ligne d'un tableau (`docs/apps.md` § Des fichiers sur une
-- ligne) : la GED d'un dossier, ses pièces, ses documents produits. Ils appartiennent à la
-- LIGNE (`ns_id`, `row_id`), pas à qui les a déposés ni à l'app par laquelle ils sont
-- arrivés : toute app qui déclare ce tableau avec `files: true` les montre à qui voit
-- la ligne (mêmes droits, même rôle, même périmètre de lignes qu'une lecture). Aucune
-- rétention : ils restent tant que la ligne existe.
CREATE TABLE IF NOT EXISTS app_row_files (
    id BIGSERIAL PRIMARY KEY,
    -- `SET NULL`, pas `CASCADE` : un tableau supprimé laisse ses lignes de fichiers, que
    -- la purge de maintenance retire (l'objet du stockage d'abord) — jamais un objet
    -- orphelin. Une ligne sans tableau n'est lue par personne.
    ns_id BIGINT REFERENCES user_datastores(id) ON DELETE SET NULL,
    row_id TEXT NOT NULL,
    -- L'org où vit le tableau : à qui est la ligne une fois le tableau supprimé. Elle suit
    -- un changement de propriétaire et se fige à la suppression
    -- (`db/datastore_ns._les_fichiers_suivent`). NULL : une personne sans aucune org.
    org_id BIGINT,
    -- L'app par laquelle il est arrivé : une provenance, pas un propriétaire — l'app
    -- supprimée, le fichier reste à sa ligne.
    app_id BIGINT REFERENCES apps(id) ON DELETE SET NULL,
    -- Qui l'a déposé. Son compte effacé, la colonne se vide : le fichier reste à sa ligne,
    -- sans rien qui désigne la personne.
    uploaded_by TEXT REFERENCES users(sub) ON DELETE SET NULL,
    s3_key TEXT NOT NULL,
    name TEXT NOT NULL,
    media_type TEXT NOT NULL,
    size BIGINT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'upload',
    -- Posé par la purge quand la ligne (ou son tableau) n'existe plus, retiré si elle
    -- revient (restauration) : l'objet ne part qu'après un délai de grâce.
    orphaned_at TIMESTAMPTZ,
    -- Posée à la réservation d'un dépôt (la ligne naît AVANT l'objet), vidée quand l'objet
    -- est écrit : tant qu'elle est là, le fichier n'est servi à personne, et la purge le
    -- retire une fois l'heure passée (dépôt coupé en route).
    erase_after TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS app_row_files_row_idx ON app_row_files (ns_id, row_id, id DESC);
CREATE INDEX IF NOT EXISTS app_row_files_app_idx ON app_row_files (app_id);
CREATE INDEX IF NOT EXISTS app_row_files_uploaded_by_idx ON app_row_files (uploaded_by);
-- Qui a retiré un fichier joint (`delete_file`), lu par les seuls administrateurs de l'org :
-- ni son nom ni son contenu. Gardée `db.apps.SUPPRESSIONS_MOIS` mois. Un compte effacé
-- laisse la ligne sans rien qui le désigne ; quitter l'org n'y change rien.
CREATE TABLE IF NOT EXISTS app_row_file_deletions (
    id BIGSERIAL PRIMARY KEY,
    -- L'org où vivait le tableau au retrait : la trace ne suit pas un tableau cédé.
    org_id BIGINT NOT NULL,
    file_id BIGINT NOT NULL,
    ns_id BIGINT NOT NULL,
    row_id TEXT NOT NULL,
    uploaded_by TEXT REFERENCES users(sub) ON DELETE SET NULL,
    deleted_by TEXT REFERENCES users(sub) ON DELETE SET NULL,
    deleted_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS app_row_file_deletions_org_idx ON app_row_file_deletions (org_id, id DESC);
CREATE INDEX IF NOT EXISTS app_row_file_deletions_at_idx ON app_row_file_deletions (deleted_at);
CREATE INDEX IF NOT EXISTS app_row_file_deletions_up_idx ON app_row_file_deletions (uploaded_by);
CREATE INDEX IF NOT EXISTS app_row_file_deletions_by_idx ON app_row_file_deletions (deleted_by);
"""
