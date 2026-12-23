"""Ce qu'un lecteur de l'activité d'un tableau voit d'un geste fait par un autre.

Un tableau se partage entre organisations, et son activité se lit avec lui. Quatre règles,
appliquées à la LECTURE : le journal n'est pas modifié, les lignes déjà écrites suivent.

- **Le message d'un geste en échec** va à l'organisation qui l'a fait, et à son auteur.
  Tout autre lecteur, propriétaire du tableau compris, lit `ECHEC` et le code de
  l'erreur.
- **Un refus qui nomme une autre organisation de l'auteur** (`datastore/hors_org.py`) ne
  va qu'à l'auteur : ses collègues ne sont pas forcément membres de cette organisation.
- **Le run d'un geste** (identifiant, libellé, guide, issue), réussi ou non, va à
  l'organisation du geste et à son auteur, pas au propriétaire du tableau.
- **L'identité de l'auteur** va à son organisation et au propriétaire du tableau. Les
  autres organisations lisent le nom de l'organisation.

L'organisation du lecteur est celle SOUS LAQUELLE il lit (`access.current_org`), jamais
« une de celles dont il est membre ». Un geste sans organisation n'appartient qu'à son
auteur. Sans lecteur nommé (`PERSONNE`), c'est la règle la plus stricte.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

#: Ce que lit d'un geste en échec qui n'est pas de l'organisation qui l'a fait.
ECHEC = "écriture en échec"

#: Les deux phrases qui nomment une autre organisation de l'appelant : la face MCP
#: (`datastore/hors_org.indice_autre_org`) et la face REST (`capabilities/datastore/common.
#: ns_not_found`) les forment avec ces textes, la lecture les y reconnaît.
AUTRE_ORG_MCP = "it exists in another of your organizations: "
AUTRE_ORG_REST = "exists, but in another of your organizations: "


def nomme_une_autre_org(message: Optional[str]) -> bool:
    return any(phrase in str(message or "") for phrase in (AUTRE_ORG_MCP, AUTRE_ORG_REST))


@dataclass(frozen=True)
class Lecteur:
    """Qui lit : son compte, l'organisation sous laquelle il lit, et s'il lit comme
    propriétaire du tableau."""

    sub: Optional[str] = None
    org_id: Optional[int] = None
    proprietaire: bool = False

    def est_l_auteur(self, geste: dict) -> bool:
        return self.sub is not None and geste.get("sub") == self.sub

    def est_de_l_organisation(self, geste: dict) -> bool:
        org_id = geste.get("org_id")
        return self.org_id is not None and org_id is not None and int(org_id) == int(self.org_id)

    def voit_le_message(self, geste: dict) -> bool:
        if self.est_l_auteur(geste):
            return True
        return (self.est_de_l_organisation(geste)
                and not nomme_une_autre_org(geste.get("error")))

    def voit_l_auteur(self, geste: dict) -> bool:
        return (self.proprietaire or self.est_l_auteur(geste)
                or self.est_de_l_organisation(geste))

    def voit_le_run(self, geste: dict) -> bool:
        return self.est_l_auteur(geste) or self.est_de_l_organisation(geste)


#: Aucun lecteur nommé : ni message, ni auteur, ni run.
PERSONNE = Lecteur()


def pour(lecteur: Lecteur, geste: dict, entree: dict[str, Any]) -> dict[str, Any]:
    """`entree` (l'entrée d'activité du `geste`) telle que `lecteur` la voit.

    Un geste en échec d'une autre organisation ne garde que l'heure, l'organisation, le
    geste et le code : ce que l'appel portait (colonnes, états) n'a pas été
    écrit dans le tableau, et peut recopier une valeur refusée. La ligne visée est
    gardée ici ; la surface la retire si elle n'est pas de ce tableau."""
    if not geste.get("ok") and not lecteur.voit_le_message(geste):
        entree.update(error=ECHEC, fields=[], from_status=None, to_status=None)
    if not lecteur.voit_le_run(geste):
        entree.update(run_id=None, run_label=None, guide=None, outcome=None)
    if not lecteur.voit_l_auteur(geste):
        entree.update(sub=None, email=None)
    return entree
