# Ferme de recettes — l'agent

Le processus du bac à sable des recettes-code (Deno + Pyodide) tourne sur une box dédiée,
pas sur la box de l'API. Le serveur garde le pont, le budget et toutes les gardes des
appels d'outils (`oto_mcp/functions/pont.py`, `oto_mcp/recipes/pont.py`) ; cet agent ne
fait que lancer le processus et transporter ses lignes. **La box n'a aucun secret de
production** : ni base, ni coffre, ni clé de connecteur — seulement le secret partagé
avec le serveur qui l'appelle.

Protocole : `oto_mcp/functions/distant.py`. Côté serveur : `OTO_FUNCTIONS_FERME`
(`hôte:port`), `OTO_FUNCTIONS_FERME_SECRET` et `OTO_FUNCTIONS_FERME_TLS_CA` / `_CERT` /
`_KEY` ; non posée, le bac à sable reste local.

**Le lien est en TLS 1.3 à authentification mutuelle**, jamais en clair : une autorité
dédiée signe le certificat de l'agent (au nom ou à l'IP que le serveur déclare dans
`OTO_FUNCTIONS_FERME`) et le certificat client du serveur. Sans ses fichiers TLS,
l'agent refuse de démarrer ; le serveur aussi.

## Ce que la box porte

- une copie de `ferme_recettes/` et de `oto_mcp/functions/` (bibliothèque standard
  seulement), DU MÊME TAG que le serveur : l'empreinte (`executor.empreinte()`) doit être
  la même des deux côtés, sinon l'agent refuse : le serveur rend 429 `sandbox_busy`
  pendant 10 minutes (un déploiement en cours), puis 503 `sandbox_unavailable` ;
- le répertoire du bac à sable (`deno`, `deno_dir/`, `wheels/`) posé par
  `scripts/installer_bac_a_sable.py`, en lecture seule pour l'utilisateur de l'agent ;
- l'isolement du processus : `OTO_FUNCTIONS_ISOLATION=bwrap`, posé par le gabarit de
  l'unité (l'agent tourne sans privilège, `NoNewPrivileges=yes` ; `systemd` exigerait un
  service privilégié, et l'agent refuse de démarrer en `direct`). Sur une distribution
  qui restreint les espaces de noms utilisateur non privilégiés (Ubuntu ≥ 23.10,
  `kernel.apparmor_restrict_unprivileged_userns=1`), poser un profil AppArmor qui
  n'accorde `userns` qu'à `/usr/bin/bwrap`, par exemple
  `/etc/apparmor.d/bwrap` :

  ```
  abi <abi/4.0>,
  include <tunables/global>
  profile bwrap /usr/bin/bwrap flags=(unconfined) {
    userns,
    include if exists <local/bwrap>
  }
  ```

  puis `apparmor_parser -r /etc/apparmor.d/bwrap`.

## Réglages (environnement de l'unité)

| Variable | Rôle | Défaut |
| --- | --- | --- |
| `FERME_RECETTES_HOTE` | adresse PRIVÉE d'écoute (jamais toutes les interfaces) | — (exigée) |
| `FERME_RECETTES_PORT` | port | 8790 |
| `FERME_RECETTES_SECRET` | secret partagé (≥ 32 caractères), comparé en temps constant | — (exigé) |
| `FERME_RECETTES_TLS_CERT` / `_KEY` | certificat de l'agent et sa clé (PEM) | — (exigés) |
| `FERME_RECETTES_TLS_CA` | autorité des certificats clients admis (PEM) | — (exigée) |
| `FERME_RECETTES_CONNEXIONS` | connexions ouvertes à la fois, au-delà fermées | 32 |
| `FERME_RECETTES_PLACES` | processus simultanés | 2 |
| `FERME_RECETTES_ATTENTE_S` | attente d'une place avant le refus `busy` (bornée aussi par ce que le serveur annonce) | 20 |
| `FERME_RECETTES_DUREE_MAX_S` | durée maximale d'un processus (sa location de place) | 900 |
| `OTO_FUNCTIONS_SANDBOX_DIR` | répertoire du bac à sable | — |
| `OTO_FUNCTIONS_ISOLATION` | `bwrap` (posé par l'unité) ; `systemd` sous un service privilégié ; `direct` refusé | `bwrap` (unité) |

Dimensionner `FERME_RECETTES_PLACES` sur la mémoire : un processus en cours tient
environ 200 Mo mesurés (recette de calcul pur), plafonné à 1 Go par l'isolement.

Unité : `oto-ferme-recettes.service` (gabarit à côté).

## Essai sur la box

Avant toute mise en service, l'agent s'essaie SUR la box qui le portera, avec la commande
`python3 -m ferme_recettes.essai` (`ferme_recettes/essai.py`), lancée depuis l'arbre posé :
le même code que l'agent, donc la même empreinte. Elle joue le rôle du serveur oto. Elle
lance elle-même un agent de cet arbre sur `127.0.0.1` (un port libre), avec une autorité,
des certificats et un secret générés pour l'essai, puis elle passe par le vrai chemin du
serveur (`executor.executer`, puis `distant.jouer_aller`, en TLS mutuel). Elle constate :

0. les prérequis : pas root, `bwrap`, `prlimit` et `openssl` présents, bac à sable complet,
   un agent qui démarre et annonce la même empreinte que le client ;
1. une recette de calcul pur rend le résultat attendu. Son processus `deno`, lu dans
   `/proc` pendant qu'il tourne, a ses propres espaces de noms (user, pid, net, ipc, uts,
   mnt), `NoNewPrivs: 1`, et ne voit que la boucle locale `lo` comme réseau ;
2. l'agent refuse de démarrer en `OTO_FUNCTIONS_ISOLATION=direct` : son code de sortie et
   son message sont lus ;
3. sans TLS, rien ne passe : l'agent refuse de démarrer sans ses fichiers TLS, et un client
   en TCP clair, puis un client TLS sans certificat, n'obtiennent aucune réponse, même avec
   le bon secret ;
4. la ferme pleine (une place, tenue par une recette) refuse la recette suivante en 429
   `sandbox_busy`, avec `Retry-After` ;
5. la limite de mémoire tient : une recette témoin alloue 512 Mo, une recette qui vise
   1 536 Mo est arrêtée avant le plafond de 1 024 Mo.

Elle écrit un compte rendu ligne à ligne. Au premier échec, elle s'arrête, montre la fin du
journal de l'agent et sort en 1 ; tout vert, elle sort en 0. Elle ne lit aucun secret de
production et ne touche ni à l'unité systemd ni à un agent en service. Ses agents et son
répertoire temporaire sont retirés à la fin (`--garder` les garde).

### Poser une Ubuntu 24.04 neuve

Rien n'est supposé déjà posé. Tout se fait en administrateur, sauf l'essai, qui tourne sous
l'utilisateur de l'agent.

1. **Paquets.** `python3` (3.12, bibliothèque standard seulement), `bwrap` (paquet
   `bubblewrap`), `prlimit` (paquet `util-linux`), `openssl` pour les certificats de l'essai,
   `git` pour l'arbre :

   ```
   sudo apt-get update
   sudo apt-get install -y python3 bubblewrap util-linux openssl git ca-certificates apparmor
   ```

2. **Utilisateur**, sans privilège ni shell :

   ```
   sudo useradd --system --user-group --no-create-home --home-dir /nonexistent \
     --shell /usr/sbin/nologin oto-ferme
   ```

3. **L'arbre**, à root et en lecture seule pour `oto-ferme`. Il est du même tag que le
   serveur qui appellera la ferme ; pour un essai avant fusion, c'est la branche à essayer :

   ```
   sudo git clone --depth 1 --branch <tag-ou-branche> \
     https://github.com/otomata-tech/oto-backend.git /opt/oto-ferme-recettes
   ```

4. **Profil AppArmor.** Ubuntu 24.04 interdit les espaces de noms utilisateur non
   privilégiés (`kernel.apparmor_restrict_unprivileged_userns=1`). Le profil ci-dessous ne
   rend `userns` qu'à `/usr/bin/bwrap`. Un seul profil doit viser ce binaire : si
   `sudo aa-status` en montre déjà un, ne pas en poser un second.

   ```
   sudo tee /etc/apparmor.d/bwrap <<'PROFIL'
   abi <abi/4.0>,
   include <tunables/global>
   profile bwrap /usr/bin/bwrap flags=(unconfined) {
     userns,
     include if exists <local/bwrap>
   }
   PROFIL
   sudo apparmor_parser -r /etc/apparmor.d/bwrap
   ```

5. **Le bac à sable**, dans l'arbre, là où l'exécuteur le cherche par défaut
   (`.bac-a-sable`, hors du dépôt). C'est la SEULE étape qui télécharge. L'installeur
   termine par une fonction de contrôle jouée sous `bwrap`. Le répertoire appartient à root
   et reste lisible par tous : `oto-ferme` le lit sans pouvoir l'écrire.

   ```
   cd /opt/oto-ferme-recettes
   sudo env OTO_FUNCTIONS_ISOLATION=bwrap \
     python3 scripts/installer_bac_a_sable.py /opt/oto-ferme-recettes/.bac-a-sable
   ```

6. **Configuration et unité**, pour la mise en service. L'essai n'en a pas besoin et ne les
   touche pas. `agent.env` (en `0640 root:oto-ferme`) porte les réglages du tableau
   ci-dessus et les certificats de l'autorité dédiée ; il se pose à la mise en service.
   L'unité n'est activée qu'après un essai vert.

   ```
   sudo install -d -m 0750 -o root -g oto-ferme /etc/oto-ferme-recettes
   sudo install -m 0644 ferme_recettes/oto-ferme-recettes.service /etc/systemd/system/
   sudo systemctl daemon-reload
   ```

7. **TLS de l'essai** : rien à poser. L'essai génère avec `openssl`, dans un répertoire
   temporaire en `0700`, une autorité, le certificat de l'agent (pour `127.0.0.1`), celui
   du client et un secret. Tout est valable un jour et effacé à la fin.

8. **L'essai**, sous l'utilisateur de l'agent (il refuse de tourner en root) :

   ```
   cd /opt/oto-ferme-recettes
   sudo -u oto-ferme python3 -m ferme_recettes.essai
   ```

   Options : `--bac-a-sable <répertoire>` (sinon `OTO_FUNCTIONS_SANDBOX_DIR`, sinon
   `.bac-a-sable` dans l'arbre) et `--garder`. Le code de sortie fait foi : 0 si les cinq
   constats tiennent, 1 sinon.

### Réseau et pare-feu

**À l'exécution, rien ne sort.** Seule l'entrée sur le port de l'agent
(`FERME_RECETTES_PORT`, 8790 par défaut), sur l'adresse privée, depuis le serveur oto, doit
être ouverte. Le code l'établit ainsi :
- l'agent ne fait qu'écouter et n'ouvre aucune connexion sortante ;
- Deno est lancé avec `--cached-only --no-remote --lock --frozen`, et pour seule permission
  la lecture de Pyodide et des roues (`executor.commande`). Sans `--allow-net`, Deno refuse
  tout réseau au code, y compris par le module `js` ;
- la seule importation, `npm:pyodide@0.26.4` (et sa dépendance `ws`, `deno.lock`), se
  résout dans le cache local. Pyodide se charge depuis un `indexURL` local, et les roues
  depuis des fichiers locaux (`unpackArchive`). Ni `micropip`, ni `loadPackage`, ni URL de
  CDN ;
- `bwrap --unshare-all` donne au processus son propre espace de noms réseau, où seule `lo`
  existe. L'essai le constate (constat 1).

**À l'installation seulement**, en HTTPS (443), avec le DNS, il faut des sorties vers :
- les miroirs Ubuntu (`apt-get`) ;
- `github.com` (`git clone`, archive de Deno) et l'hôte de fichiers vers lequel GitHub
  redirige (`*.githubusercontent.com`) ;
- `registry.npmjs.org` (Pyodide, `ws`) ;
- `files.pythonhosted.org` (les roues de la liste blanche).

Elles se referment une fois le bac à sable posé. L'essai, lui, reste sur `127.0.0.1`.
