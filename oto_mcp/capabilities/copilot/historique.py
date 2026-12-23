"""What must hold in the replayed history before it goes back to the provider.

Two repairs, both made ONCE, in place, when the person sends a new message — never in the
middle of a tool loop:

**Thinking after an edit** (`retirer_reflexion`). A thinking block is bound to what came
before it (`system`, `tools`, every earlier message): on the 5.6 models, sending one back
after an earlier message changed is a 400. When `compactage` rewrites old results, all the
thinking leaves with them; text and calls stay. The edits this module does not see (the
page's tools, an attachment turned into a line, a result not kept, a toolbox changed by a
deployment) are covered by `modele.LIAISON`.

**A server tool left waiting** (`regler_recherches_en_attente`). When the model calls the
tool search TOGETHER with one of our tools, the search runs only once our results are
back, alone in their message. If the person writes instead (a card left open, a stop),
their words close the turn: the search would never get its result, and the API would
refuse the conversation from then on. Its call is removed. A call answered in a LATER
message (the normal course) is left as it is.
"""
from __future__ import annotations

REFLEXION = ("thinking", "redacted_thinking")


def _sans(messages: list, a_retirer) -> int:
    """Removes, in place, the assistant blocks `a_retirer` names. An assistant message
    left with no block goes too: the API refuses an empty one (two messages of the person
    in a row are fine). Returns the number of blocks removed."""
    n, gardes = 0, []
    for m in messages:
        contenu = m.get("content") if isinstance(m, dict) else None
        if not isinstance(contenu, list) or m.get("role") != "assistant":
            gardes.append(m)
            continue
        reste = [b for b in contenu if not (isinstance(b, dict) and a_retirer(b))]
        n += len(contenu) - len(reste)
        if len(reste) == len(contenu) and contenu:
            gardes.append(m)
        elif reste:
            gardes.append({**m, "content": reste})
    messages[:] = gardes
    return n


def retirer_reflexion(messages: list) -> int:
    """Removes every thinking block, the last exchange's included: they all follow the
    edited message, or are not worth keeping apart (the API accepts none, not a gap)."""
    return _sans(messages, lambda b: b.get("type") in REFLEXION)


def regler_recherches_en_attente(messages: list) -> int:
    """Removes the server tool calls that no result answers, anywhere in the history, and
    the assistant messages that are empty (a refusal without a word). Returns the number
    of calls removed."""
    repondus = {b.get("tool_use_id") for m in messages if isinstance(m, dict)
                and isinstance(m.get("content"), list) for b in m["content"]
                if isinstance(b, dict) and b.get("tool_use_id")}
    return _sans(messages, lambda b: b.get("type") == "server_tool_use"
                 and b.get("id") not in repondus)
