"""La transformation d'une ligne source en ligne CIBLE — une seule fonction, deux usages.

L'export l'applique pour calculer l'AAD sous laquelle il rechiffre un secret (l'AAD
d'un credential de compte ou de membre contient le sub, qui change) ; l'import
l'applique pour écrire la ligne. Deux copies divergeraient en silence : le secret se
rechiffrerait sous une identité que l'import n'écrit pas, et deviendrait illisible.

Ce qu'elle change, et rien d'autre :
- **les comptes** perdent le préfixe `<slug>:` que leur donnait un tenant tiers
  (`Perimetre.comptes_cible`) : toute VALEUR exactement égale à un sub du périmètre,
  ou à sa forme membre `<org>:<sub>`, à toute profondeur d'un JSON ;
- **le tenant** devient la ligne 1 de la cible : sa ligne prend l'id 1, toute clé
  étrangère vers `tenants(id)` vaut 1, et sa désactivation éventuelle ne le suit pas,
  ni les suspensions qu'elle a posées sur ses orgs (`orgs.suspended_tenant_id`) ;
- **les colonnes dérivées** (`DERIVEES`) partent VIDES : le vecteur de classement
  `search_vec` de chaque source classée (#318) et le texte des valeurs servies
  (`datastore_rows.valeurs_texte`/`valeurs_vec`), et la clé métier matérialisée
  (`datastore_rows.bkey`, recalculée par l'import). Ils recopient le contenu — subs et
  URL compris — en un seul vecteur ou texte, que les deux règles ci-dessus ne savent pas
  réécrire. La cible les recalcule sur le contenu réécrit ; d'ici là, une ligne se
  trouve et se classe par le calcul (`COALESCE`, ancien prédicat), aucune n'est perdue ;
- **les URL de notre stockage public** (décision du 28/09/2026) : dans toute valeur
  texte, colonne ou contenu (page, JSON), `<base source>/` devient `<base cible>/` ; les
  objets, eux, gardent leur clé (`objets`). Seul l'import connaît la base cible, que la
  cible déclare. L'export s'en passe sans rien changer à ce qu'il calcule, puisqu'aucun
  champ d'AAD (`rechiffrement.AAD`) n'est une URL.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..db import cle_metier, lectures_sensibles, search, valeurs_servies
from .decouverte import Schema

#: Les colonnes DÉRIVÉES du contenu d'une ligne, par table : une copie de ses valeurs,
#: subs et URL compris, que la règle des comptes (valeur ÉGALE à un sub) et celle des
#: URL ne savent pas réécrire dans un vecteur ou un texte d'un seul tenant. Elles partent
#: VIDES ; la cible les recalcule (à la lecture faute de valeur, puis par sa boucle ou
#: son rattrapage) sur le contenu déjà réécrit.
DERIVEES: dict[str, tuple[str, ...]] = {t: (search.RANK_VECTOR_COLUMN,)
                                        for t in search.RANKED_SOURCES}
DERIVEES[valeurs_servies.TABLE] = (*DERIVEES.get(valeurs_servies.TABLE, ()),
                                   *valeurs_servies.COLONNES)
# La clé métier matérialisée (`db/cle_metier.py`) : le texte de la valeur de la clé, que
# la règle des comptes réécrit dans `data` mais pas dans cette copie. Vide à l'arrivée,
# l'import la recalcule sur le contenu réécrit, dans sa transaction
# (`importation.importer`, `cle_metier.SQL_RECALCUL`) : jamais une ligne à clé sans elle.
DERIVEES[cle_metier.TABLE] = (*DERIVEES.get(cle_metier.TABLE, ()), cle_metier.COLONNE)
# La transaction qui a écrit une lecture sensible (`db/lectures_sensibles`, le curseur sans
# perte de sa route de service) : un identifiant de transaction n'a de sens que dans le
# cluster qui l'a émis — rapporté tel quel, il pourrait être au-delà de l'horizon de la
# cible et cacher la ligne. Vide, la ligne est servie d'emblée, à l'origine du curseur.
DERIVEES[lectures_sensibles.TABLE] = (lectures_sensibles.COLONNE_XACT,)


@dataclass(frozen=True)
class Transformation:
    comptes: dict[str, str]                    # sub source → sub cible, identités retirées
    vers_tenant: dict[str, tuple[str, ...]]    # table → colonnes de clé vers `tenants(id)`
    bases: tuple[str, str] | None = None       # (base publique source, base cible)

    @classmethod
    def depuis(cls, schema: Schema, comptes: dict[str, str],
               bases: tuple[str, str] | None = None) -> "Transformation":
        return cls({s: c for s, c in comptes.items() if s != c},
                   {k.table: k.colonnes for k in schema.cles
                    if k.cible == "tenants" and k.colonnes_cible == ("id",)},
                   None if bases is None or bases[0] == bases[1] else bases)

    def _valeur(self, v):
        if isinstance(v, str):
            if v in self.comptes:
                return self.comptes[v]
            tete, sep, reste = v.partition(":")
            if sep and tete.isdigit() and reste in self.comptes:
                return f"{tete}:{self.comptes[reste]}"
            if self.bases and f"{self.bases[0]}/" in v:
                return v.replace(f"{self.bases[0]}/", f"{self.bases[1]}/")
            return v
        if isinstance(v, list):
            return [self._valeur(x) for x in v]
        if isinstance(v, dict):
            return {k: self._valeur(x) for k, x in v.items()}
        return v

    def appliquer(self, table: str, ligne: dict) -> dict:
        cible = self._valeur(ligne) if (self.comptes or self.bases) else dict(ligne)
        for c in self.vers_tenant.get(table, ()):
            if cible[c] is not None:
                cible[c] = 1
        for c in DERIVEES.get(table, ()):
            if c in cible:
                cible[c] = None
        if table == "tenants":
            cible["id"] = 1
            # Une instance ne naît pas désactivée (#1165) : un tenant désactivé ICI au
            # moment de son départ vers sa propre instance y devient le primaire, que
            # rien ne désactive ni ne réactive.
            for c in ("disabled_at", "disabled_by", "disabled_reason"):
                if c in cible:
                    cible[c] = None
        if table == "orgs" and cible.get("suspended_tenant_id") is not None:
            # …ni les suspensions que cette désactivation a posées sur ses orgs : elles
            # n'ont plus de tenant à réactiver pour les lever. Une suspension posée sur
            # l'org elle-même (`suspended_tenant_id` NULL) la suit, elle.
            for c in ("suspended_at", "suspended_by", "suspended_reason",
                      "suspended_tenant_id"):
                cible[c] = None
        return cible
