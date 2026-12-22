# La clé de signature des jetons — ce qu'elle signe, et comment la faire tourner

`OTO_MCP_OAUTH_STATE_SECRET` est la clé HMAC de l'instance. Une seule clé, pour plusieurs
familles de jetons et pour les empreintes du journal. Les séparer par usage est une étape
suivante ; cette page décrit l'état présent et la rotation qu'il permet.

Code : `oto_mcp/cle_de_signature.py` (l'ancienne clé), `oto_mcp/outreach_optout.py` (le
seul module qui la consulte). Banc : `tests/test_rotation_cle_de_signature.py`.

## Ce qu'elle signe

Recensé dans le code (lecteurs directs : `auth/flow.py`, `upload_tokens.py`,
`outreach_optout.py`, `journal_secrets.py` ; tout le reste passe par eux) :

| famille (`typ` ou usage) | où | durée de vie | après rotation, jeton de l'ancienne clé |
| --- | --- | --- | --- |
| state OAuth (`aud` par fournisseur) | `auth/flow.sign_state` / `read_state` | 10 min | **refusé** |
| code OAuth scellé (credential remis au callback) | `auth/flow.seal_code` (sous-clé `oto-oauth-code-seal`) | celle du state | **refusé** |
| upload signé (`upload`) | `upload_tokens.sign` / `verify` | 15 min | **refusé** |
| gros dépôt par parties (`upload_large`) | `large_uploads` | 24 h au plus | **refusé** |
| relais Pennylane cabinet (`relay`, `relay_batch`) | `tools/pennylane_firm_relais` | 15 min | **refusé** |
| lien de CV (`wttj_resume`) | `tools/wttj_resume` | 30 jours | **refusé** |
| lien de fichier (`file_get`, `file_part`) | `liens_fichiers` (sous-clé `file-link/v1`) | 7 jours au plus | **refusé** |
| code du bureau (`desktop_handoff`) | `desktop_handoff` (sous-clé du même nom) | 60 s | **refusé** |
| désinscription des relances (`optout`) | `outreach_optout` | aucune | **accepté** si l'ancienne clé est posée |
| désinscription du digest de signaux (`digest_optout`) | `outreach_optout` | aucune | **accepté** si l'ancienne clé est posée |
| désinscription du résumé des lecteurs (`readers_digest_optout`) | `outreach_optout` | aucune | **accepté** si l'ancienne clé est posée |
| désinscription des alertes d'agents (`agent_alert_optout`) | `outreach_optout` | aucune | **refusé** (message de service, cf. plus bas) |

`auth/pkce.make_state` / `verify_state` reçoivent leur clé en argument ; aucun appelant ne
leur passe celle-ci aujourd'hui.

**Une famille ajoutée plus tard est refusée à l'ancienne clé** tant qu'une décision écrite
ici ne dit pas le contraire, et elle entre dans le banc.

## L'ancienne clé : `OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS`

Facultative, secrète (tirée par le lanceur comme tout secret facultatif). Elle porte la
valeur d'AVANT la rotation.

- **Vérification seule** : rien n'est jamais signé avec elle. Un lien frappé pendant ou
  après la rotation l'est sous la clé courante.
- **Trois liens de désinscription seulement** : `optout` (relances), `digest_optout`
  (digest de signaux) et `readers_digest_optout` (résumé des lecteurs), essayés d'abord
  sous la clé courante, puis sous l'ancienne (`outreach_optout._TYPS_SOUS_CLE_PRECEDENTE`).
  Ces trois envois ne sont pas indispensables et leurs liens n'expirent pas : un lien de
  désinscription qui casse fait d'un refus une corvée, il doit continuer de marcher.
  Le cloisonnement des `typ` reste entier : un lien de relance ne vaut jamais digest.
- **Pas les alertes d'agents** (`agent_alert_optout`) : ce sont des messages de service
  (agent bloqué, clé en panne). Un désabonnement forgé avec l'ancienne clé les couperait
  sans bruit, et la personne raterait ses alertes — pire qu'un vieux lien de
  désinscription qui ne marche plus. Après une rotation, l'ancien lien d'une alerte rend
  « lien invalide », et la page dit comment couper ces alertes autrement : répondre à
  l'une d'elles. L'alerte suivante porte un lien valide. Le tableau de bord de la plateforme
  a un écran de réglage (page « préférences », route `PUT /api/me/agent-alert-emails`), pas
  forcément le front d'un tenant ; un jeton refusé ne désignant aucun compte, la page de
  refus n'annonce pas d'écran.
- **Absente ou vide** : rien ne change.
- **Égale à la clé courante, faite d'espaces, ou de moins de 32 caractères** : le démarrage
  refuse (`cle_de_signature.verifier_reglages`, dans `server.main`), et la vérification
  qui la consulterait lève (`ClePrecedenteInvalide`). Jamais un repli silencieux.
- **Une seule génération** : une seconde rotation remplace l'ancienne clé ; les liens signés
  deux clés plus tôt tombent.

## Effets d'une rotation

- **Ce qui tombe tout de suite** : les connexions OAuth en cours (l'utilisateur relance la
  connexion), les liens d'upload, de gros dépôt et de relais non encore utilisés (on en
  frappe un nouveau), les liens de fichiers servis par l'instance (jusqu'à 7 jours : l'outil
  qui les a rendus en rend de nouveaux), les liens de CV (jusqu'à 30 jours), un code du
  bureau en vol.
- **Ce qui tombe pour de bon** : les liens de désinscription des alertes d'agents déjà
  envoyés. La page de refus dit de répondre à une alerte (ci-dessus).
- **Ce qui tient** : les liens de désinscription des relances, du digest de signaux et du
  résumé des lecteurs déjà envoyés, tant que l'ancienne clé est posée. Retirée, ils
  tombent : la page dit « lien invalide ».
- **Les empreintes du journal changent** (`journal_secrets`, clé courante seule) :
  - `mask()` — le `#` + 12 hex qui remplace un jeton dans le journal d'appels
    (`tool_calls.args` des routes à paramètre secret et des arguments de capacité
    déclarés secrets), dans les adresses masquées des erreurs et des arguments
    (`masquer_urls`, `masquer_adresse`), dans le journal d'accès et dans Sentry. Un même
    jeton n'a plus le même masque avant et après : la corrélation « même jeton, rejoué »
    s'arrête à la rotation, et une recherche par masque (`scripts/rotation_jetons_journal.py`,
    `_consultations_depuis`) ne retrouve plus les lignes d'avant ;
  - `fingerprint()` — les quatre caractères affichés `•••• 3f7a` à la lecture d'un
    credential (`me_credentials`, applications OAuth de l'instance). Ils changent tous
    alors qu'aucune clé posée n'a changé ; la date de pose servie à côté fait foi.
- **Ce qui ne change pas** : le coffre (`OTO_MCP_MASTER_KEY`, autre clé), les jetons `oto_`,
  les liens publics de documents et les invitations (rangés en base, pas signés par cette
  clé).
- **Ce que l'ancienne clé garde** :
  - forger, pour un compte dont on connaît l'identifiant, un lien qui le désinscrit des
    relances, du digest de signaux ou du résumé des lecteurs. Le refus `optout` est
    celui de la relance ET des e-mails d'activation d'un tenant (`outreach_optouts`, lu
    par `db/activation.py`) : il coupe les deux ;
  - vérifier les empreintes du journal calculées avant la rotation (`mask`,
    `fingerprint`) : elles restent celles de l'ancienne clé.

  Elle n'ouvre ni les alertes d'agents ni aucun autre jeton, aucune lecture, aucune
  écriture d'org.

## Procédure

### Préalables

- **Les deux couleurs portent cette version** (la variable `_PREVIOUS` existe à partir de
  la version qui introduit cette page). Un tag d'avant ne connaît pas la variable : son
  lanceur refuse de démarrer (ci-dessous, Retour arrière). On ne tourne la clé qu'une fois
  les deux couleurs du rôle montées sur une version qui la porte.
- **Un écran de réglage des alertes d'agents**, pour que la personne dont l'ancien lien
  d'alerte est refusé puisse les couper elle-même. Le tableau de bord de la plateforme l'a
  (page « préférences ») ; pour un produit qui ne l'a pas, la page de refus renvoie à une
  réponse par e-mail.

### Préproduction et production

Elles partagent la base, et rien n'établit qu'elles portent chacune leur propre clé.
Avant tout, **comparer les deux valeurs sans les afficher**, par code retour, avec la
fonction `lire` de docs/instance-cible.md (étape 6 du passage au lanceur). Chaque lecture
est d'abord vérifiée NON VIDE : une lecture en échec rendrait du vide, et `cmp` dirait
« clés distinctes » à tort.

```
comparer_cles() {
  for r in /prod /preprod; do
    [ -n "$(lire OTO_MCP_OAUTH_STATE_SECRET "$r")" ] \
      || { echo "lecture vide ou en échec sous $r : arrêt, rien n'est comparé"; return 1; }
  done
  cmp -s <(lire OTO_MCP_OAUTH_STATE_SECRET /prod) <(lire OTO_MCP_OAUTH_STATE_SECRET /preprod) \
    && echo "même clé" || echo "clés distinctes"
}
comparer_cles
```

Un arrêt : corriger l'accès au gestionnaire de secrets, puis recommencer ; ne rien
conclure. « même clé » : tourner les deux rôles, avec la même nouvelle valeur et la même
ancienne, l'un juste après l'autre. « clés distinctes » : chaque rôle se tourne pour
lui-même.

### Étapes, par rôle

1. **Générer la nouvelle clé** dans un fichier 0600, jamais en argument visible :
   `python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > <fichier>`.
2. **Poser l'ancienne clé** dans le gestionnaire de secrets de l'instance, sous le nom
   `OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS`, à la valeur ACTUELLE de
   `OTO_MCP_OAUTH_STATE_SECRET`. Non déclarée, elle n'est pas encore tirée : rien ne change.
3. **Poser la nouvelle valeur** de `OTO_MCP_OAUTH_STATE_SECRET` (nouvelle version du secret),
   puis supprimer le fichier de l'étape 1. Le processus qui tourne garde l'ancienne valeur
   en mémoire jusqu'au redémarrage.
4. **Déclarer** `OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS` dans `OTO_SECRETS_OPTIONNELS` du rôle
   (`docs/instance-cible.md` §Le lanceur), **et redémarrer aussitôt**. Cet ordre est le
   seul sûr : déclarer avant d'avoir posé la nouvelle clé laisserait, le temps d'un
   redémarrage imprévu, deux valeurs égales — refus de démarrer.
5. **Le démarrage refuse** si les deux valeurs sont égales (étape 3 oubliée) ou si
   l'ancienne est faite d'espaces ou de moins de 32 caractères : corriger le secret,
   redémarrer.
6. **Vérifier** :
   - un lien de désinscription de relance d'un courriel d'avant la rotation
     (`/o/u/<jeton>`) rend la question, pas « lien invalide » ;
   - un lien de désinscription d'alerte d'agent d'avant la rotation (`/o/a/<jeton>`) rend
     « lien invalide » avec la consigne de répondre à une alerte : le refus attendu ;
   - une connexion OAuth neuve aboutit ; un lien d'upload neuf s'ouvre.

Pendant la bascule bleu/vert, la couleur sortante signe encore avec l'ancienne clé : un flux
OAuth commencé sur elle et terminé sur l'entrante échoue, et se relance.

### Retour arrière

- **Revenir à un tag d'avant cette version** : son lanceur refuse un nom absent de son
  inventaire (`deploy/lanceur_secrets.py`, `a_tirer` : « n'est pas un secret de
  l'inventaire »). **Retirer d'abord** `OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS` de
  `OTO_SECRETS_OPTIONNELS`, puis monter le tag. Les liens de désinscription signés avec
  l'ancienne clé ne sont alors plus acceptés.
- **Remettre l'ancienne valeur comme clé courante** : la poser seule laisserait
  `_PREVIOUS` égale à la courante — refus de démarrer. Retirer la déclaration de
  `_PREVIOUS` (ou lui donner une autre valeur) dans le même geste, puis redémarrer.

## Quand retirer l'ancienne clé

Les liens de désinscription n'expirent pas : un courriel relu
des mois plus tard doit encore désinscrire. **On ne retire pas l'ancienne clé tant que des
courriels signés avec elle peuvent être relus.** En pratique : on la garde jusqu'à la
rotation suivante, qui la remplace, et on n'enchaîne pas deux rotations à moins de douze
mois d'écart. La séparation des clés par usage, étape suivante, donnera aux liens de
désinscription une clé à eux, que les rotations des autres familles ne toucheront plus.
