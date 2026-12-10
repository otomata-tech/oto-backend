"""L'ordre des middlewares MCP est un CONTRAT, pas un détail (2026-08-02).

fastmcp exécute `instance.middleware` dans l'ordre de la liste : premier ajouté =
plus EXTERNE (`_run_middleware` wrap en reversed(), vérifié empiriquement). Les
invariants gardés ici :

- `IdentityScopeMiddleware` LE PLUS EXTERNE DES NÔTRES (fastmcp préfixe le sien, posé
  dans son constructeur — il ne demande aucune identité) — il ouvre la mémoire d'identité du message
  et la garnit hors boucle. Il doit être au-dessus d'`alias`, qui est le premier à
  demander l'identité : plus interne, la portée manquerait celui qui paie en premier.
  Il ne dispute rien à `ToolAlias` — il ne lit ni ne réécrit aucun nom, aucun argument,
  aucun résultat. Et il reste SOUS `ErrorEnvelope` pour l'exception : il n'en lève
  aucune (cf. son docstring), sans quoi un refus partirait sans l'enveloppe.
- `SansSurrogateMiddleware` juste sous elle — le PLUS EXTERNE de ce qui touche au
  RÉSULTAT, donc le dernier à le voir au retour : il remplace un surrogate isolé (que
  l'encodage UTF-8 de la réponse refuse) par U+FFFD dans le canal texte et le canal
  structuré. Plus interne, un middleware au-dessus pourrait encore le porter. Il ne lit
  ni nom ni identité.
- `ToolAliasMiddleware` OUTERMOST de tout ce qui touche au NOM — il rétablit le nom CANONIQUE d'un outil
  avant que quoi que ce soit d'autre ne le lise (gates `_org=`, rédaction par
  namespace, visibilité, journal `tool_calls`), et renomme la liste servie en dernier
  (au RETOUR), donc après le filtrage de visibilité. Plus interne, une partie de la
  chaîne verrait le nom du tenant : le journal se scinderait en deux noms pour un
  seul outil, et un gate par namespace tomberait fail-open sur un namespace inconnu.
- `UnSeulCanalMiddleware` juste sous `ToolAlias` — il retire `structuredContent` des
  outils sans schéma de sortie, et doit donc tourner APRÈS tout ce qui réémet le
  résultat sur les deux canaux (le rendu du vide, la rédaction, l'écho de compte) :
  plus interne, l'un d'eux rétablirait le canal qu'il vient de retirer. Sous `ToolAlias`
  parce que l'ensemble des outils qui gardent leur schéma est nommé au nom CANONIQUE.
- `RappelContexteMiddleware` juste dessous (oto-backend#1041) — il pose la ligne de
  rappel du contexte d'org EN TÊTE du canal texte, donc au-dessus de tout ce qui
  REMPLACE ce canal (le rendu du vide, le corps markdown) : plus interne, la ligne
  serait effacée. Son verdict, `ConstatContexteMiddleware`, est juste sous
  `CallContext` : il lui faut l'org de l'appel, que ce dernier pose et retire.
- `EmptyResultMiddleware` dessous — il sert un résultat VIDE en PHRASE, et doit
  donc tourner APRÈS tout ce qui réémet le payload en JSON dans le canal texte (la
  rédaction, l'écho de compte). Plus interne, la structure qu'il vient de retirer du
  texte y serait rétablie par le middleware suivant (oto#32).
- `MarkdownBodyMiddleware` sous lui — il réémet le canal texte d'une fiche à corps
  markdown en markdown, et doit donc tourner APRÈS l'écho de compte et la rédaction,
  qui réémettent les deux canaux en JSON. Plus interne, le JSON échappé reviendrait.
- `UneFicheParLigneMiddleware` sous lui — il réémet le canal texte d'une grosse liste
  une fiche par ligne (JSON toujours valide), pour la même raison : plus interne,
  l'écho de compte ou la rédaction rétabliraient la ligne unique.
- `CallContextMiddleware` sous lui — sa ContextVar `_CALL_ORG` doit rester posée
  pendant que la rédaction ET le calllog (plus internes… donc ajoutés après) relisent
  `current_org`. Ajouté ailleurs, un appel `_org=` est rédigé/audité sous l'org MAISON
  (bug vécu : il était innermost jusqu'au 2026-08-02).
- `FieldRedactionMiddleware` avant le reste : retouche le résultat final en sortie.
- `ErrorEnvelopeMiddleware` plus externe que calllog + Sentry : eux voient l'erreur
  brute, l'enveloppe scrubbe en dernier.
- `UserDisabledToolsMiddleware` plus externe que `ToolCallLogger` : un refus de gate
  n'est pas journalisé.
- `LectureSensibleMiddleware` (#2029) sous `ToolCallLogger` et le tampon de
  compatibilité : la garde d'un outil marqué lecture sensible et son journal, écrit
  avant de rendre. Plus interne que le journal d'appels (le refus y a sa ligne, et le
  `call_uid` du geste qu'il pose relie les deux journaux) ; plus externe que le délai
  (un appel coupé n'écrit rien) et que Sentry (qui capture sous la marque, sans contenu).
- `DelaiOutilMiddleware` (#1232, lot 4) sous `ToolCallLogger` : le délai d'un
  appel d'outil, borne globale. Plus interne que le journal, qui écrit l'appel coupé
  avec son erreur, et que l'enveloppe, qui la rend (`tool_timeout`) ; plus externe que
  Sentry, à qui une annulation n'apprend rien.
- `SentryToolErrorMiddleware` sous eux : capture le vrai traceback en premier et
  pose `last_event_id` que le calllog (plus externe) stampe sur la ligne tool_calls.
- `AnonymousVisibilityMiddleware` INNERMOST (oto-backend#534) : il n'agit que sur la
  face anonyme, au handshake, et masque APRÈS que tout le reste a servi l'`initialize`
  — la place qu'il avait, seul, sur l'instance anonyme construite à part. Il ne touche
  ni aux appels ni aux résultats : sous Sentry, il ne lui dérobe aucun traceback.
"""
from oto_mcp import server

from _mcp_app import static_mcp as _test_mcp


OURS = [
    "IdentityScopeMiddleware",
    "SansSurrogateMiddleware",
    "ToolAliasMiddleware",
    "UnSeulCanalMiddleware",
    "RappelContexteMiddleware",
    "EmptyResultMiddleware",
    "MarkdownBodyMiddleware",
    "UneFicheParLigneMiddleware",
    "CallContextMiddleware",
    "ConstatContexteMiddleware",
    "FieldRedactionMiddleware",
    "ErrorEnvelopeMiddleware",
    "UserDisabledToolsMiddleware",
    "DynamicInstructionsMiddleware",
    "ToolCallLogger",
    "LectureSensibleMiddleware",
    "DelaiOutilMiddleware",
    "SentryToolErrorMiddleware",
    "AnonymousVisibilityMiddleware",
]


def test_mcp_middleware_order_contract():
    # fastmcp préfixe les siens (ex. DereferenceRefsMiddleware) — on fige l'ordre
    # relatif des NÔTRES, pas la liste brute.
    names = [type(m).__name__ for m in _test_mcp().middleware if type(m).__name__ in OURS]
    assert names == OURS, (
        f"Ordre des middlewares modifié : {names}. Premier ajouté = plus EXTERNE — "
        "relire les invariants du docstring avant de changer quoi que ce soit."
    )
