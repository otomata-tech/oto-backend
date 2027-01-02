"""Les gabarits transactionnels de `email.py` — extraits d'ici pour deux
raisons (oto-backend#700). Six à l'extraction ; les deux e-mails de proposition sont
retirés depuis le 14/09/2026 (oto#191). Le préavis de fin de droit `unipile`
(oto-backend#806) s'y ajoute, sans réexport dans `email` : son seul appelant est
`unipile_fin_de_droit.py`.

**Place.** `email.py` frôlait déjà 500 lignes ; ajouter une deuxième langue par
gabarit l'aurait fait déborder. Le TRANSPORT (`_send`, l'anti-injection d'en-tête,
les envois BYO Resend/Scaleway TEM) reste dans `email.py` ; le TEXTE des 4
gabarits vit ici.

**Le TEXTE, pas le DESSIN.** Les couleurs, le gabarit de page et le bouton vivent
dans `email_brand.py` : un gabarit d'ici assemble des `<p>` et les confie à
`_charte.page(...)`, qui les habille à la marque du DESTINATAIRE. Écrire une balise
de mise en forme ici serait rouvrir la faute que ce découpage ferme — le mot suivait
le tenant depuis 7d10a798, la couleur non.

⚠️ **`import email as _email`, jamais `from .email import _send`.** On appelle
`_email._send(...)`, `_email._esc(...)`, `_email._bouton(...)`
etc. — TOUJOURS qualifiés par le module, jamais des noms importés à plat.
`from .email import _send` capturerait la RÉFÉRENCE au moment de l'import, une
copie figée que `monkeypatch.setattr(email, "_send", ...)` (ou l'assignation
directe `mailer._send = ...` que fait `test_signal_reporter_notice.py`) ne
toucherait jamais — le test patcherait `email._send`, ce module continuerait
d'appeler l'ancien. Un import de MODULE reste une référence partagée : patcher
un attribut sur `email` est vu par `email_templates` immédiatement. C'est aussi
ce qui rend l'import circulaire inoffensif dans les deux sens — à condition que
`email.py` s'y tienne aussi : il importe CE module (`from . import email_templates`)
et lit À L'APPEL, par son `__getattr__`, les gabarits qu'il réexpose
(`email.send_invite_email` etc., ce que les tests monkeypatchent :
`monkeypatch.setattr(email, "send_invite_email", ...)`, `R.email.send_...`). Son
ancien `from .email_templates import send_invite_email, ...` cassait l'entrée par
ce module-ci (la maintenance, `alertes-credential`) : `email` y cherchait un nom
que ce module, à moitié chargé, n'avait pas encore défini.

**Locale, un seul paramètre.** Chaque gabarit prend `locale: str | None = None`.
`'en'` sert la version anglaise ; toute autre valeur (dont `None`, le cas
`users.locale IS NULL`) sert le FR — à l'octet près, comportement inchangé pour
un compte sans préférence. La validation de l'énum (`'en'|'fr'` strict) vit dans
la capacité `me.locale.set` (Input pydantic) : pas de normalisation de casse
ici, une comparaison directe suffit.

⚠️ **Aucune f-string imbriquée ne porte de backslash dans sa partie `{...}`** :
la box tourne en Python 3.10, où c'est une SyntaxError — un venv local plus
récent la compile sans broncher (cf. `send_signal_digest_email`, hérité tel
quel de `email.py`)."""
from __future__ import annotations

from . import config
from . import email as _email
from . import email_brand as _charte


def _envoyer(m: _charte.Marque, to: str, subject: str, html: str) -> bool:
    """L'envoi d'un gabarit, sous l'expéditeur DÉCLARÉ de sa marque (`tenants.brand.
    expediteur`, vide ⟹ `OTO_MAIL_FROM`) — un seul endroit, pour qu'aucun gabarit
    n'oublie l'expéditeur du tenant. `html` part en POSITION, comme `_send` le
    déclare : un banc qui remplace `_send` par `lambda *a, **kw` le lit en `a[2]`."""
    return _email._send(to, subject, html, from_email=m.expediteur or None)


def _qui_invite(inviter: str | None, inviter_name: str | None) -> str:
    """L'hôte tel qu'il s'imprime : « Nom (adresse) », le nom seul, l'adresse seule.
    Un nom qui n'est qu'une adresse (Logto recopie parfois l'email) ne compte pas."""
    nom = " ".join((inviter_name or "").split())
    if not nom or "@" in nom:
        return inviter or ""
    return f"{nom} ({inviter})" if inviter and inviter.lower() != nom.lower() else nom


def _duree(locale: str | None, heures: int) -> str:
    """La durée en clair : en jours quand elle en est un nombre entier, sinon en heures."""
    en = locale == "en"
    if heures % 24 == 0:
        n = heures // 24
        return f"{n} {'day' if en else 'jour'}{'s' if n > 1 else ''}"
    return f"{heures} {'hour' if en else 'heure'}{'s' if heures > 1 else ''}"


def _echeance_du_lien(locale: str | None) -> str:
    """La phrase qui DIT l'échéance d'un lien d'invitation, telle que l'instance la règle
    (`config.invitation_ttl_hours`). Sans elle, l'invité qui ouvre le mail trop tard tombe
    sur « invitation expirée » sans avoir été prévenu."""
    duree = _duree(locale, config.invitation_ttl_hours())
    if locale == "en":
        return f"this link is valid for {duree}. after that, ask for a new invitation."
    return f"ce lien est valable {duree}. passé ce délai, demandez une nouvelle invitation."


def send_invite_email(to: str, target_name: str | None, invite_url: str,
                      inviter: str | None = None, *, brand: str | None = None,
                      locale: str | None = None,
                      inviter_name: str | None = None) -> bool:
    """Email d'invitation à rejoindre `brand`. True si envoyé, False sinon.

    `target_name` = ce qu'on rejoint (nom d'org OU d'équipe) ; None = invitation
    plateforme (onboarding pur → « rejoindre {brand} »). `brand` = le produit sous
    lequel l'org vit (`orgs.front_brand` ; None = la marque que l'instance déclare, `email_brand.marque_instance`) — il porte désormais le TEXTE
    **et** le dessin (`email_brand.marque`) **et** l'expéditeur, s'il en déclare un
    (`_envoyer`). `locale` = préférence du DESTINATAIRE (`users.locale`), à défaut la
    langue déclarée de la marque ; voix funnel dans les deux langues :
    vouvoiement/« you » + minuscules.

    `inviter` = l'adresse de l'hôte, `inviter_name` = son nom (`users.name`). Une
    invitation qui ne dit que « adresse inconnue vous invite » + un bouton a la forme
    d'un hameçonnage, pour un humain comme pour un filtre (invitations rangées en spam,
    06/11/2026) : l'hôte se nomme, une phrase dit ce qu'est le produit, une autre dit
    quoi faire d'une invitation inattendue."""
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    qui = _qui_invite(inviter, inviter_name)
    nom = _email._esc(m.nom)
    echeance = _echeance_du_lien(locale)
    if locale == "en":
        lead = (f"<strong>{_email._esc(qui)}</strong> invites you" if qui
                else "you're invited")
        where = (f"<strong>{_email._esc(target_name)}</strong> on {nom}"
                 if target_name else nom)
        subject = (f"invitation to join {target_name} on {m.nom}" if target_name
                   else f"invitation to join {m.nom}")
        apercu = (f"{qui} invites you to join {target_name or m.nom}" if qui
                  else (f"{target_name} is waiting for you on {m.nom}" if target_name
                        else f"your account on {m.nom} is one click away"))
        contexte = (f"{nom} is the workspace where "
                    + (f"the {_email._esc(target_name)} team shares its"
                       if target_name else "teams share their")
                    + " data, processes and AI agents.")
        inattendu = ("not expecting this invitation? you can ignore this email, "
                     "nothing happens without your click.")
        contenu = (f'<p style="{_charte.PARA}">{lead} to join {where}.</p>'
                   f'<p style="{_charte.PARA}">{contexte}</p>'
                   + _email._bouton(invite_url, "join", brand)
                   + f'<p style="{_charte.PARA}">{echeance}</p>'
                   + f'<p style="{_charte.PARA}">{inattendu}</p>')
    else:
        lead = (f"<strong>{_email._esc(qui)}</strong> vous invite" if qui
                else "vous êtes invité·e")
        # `m.nom` échappé pour le corps HTML, brut pour le sujet (qui n'est pas du
        # HTML — même traitement que `target_name` ; `_send` neutralise les CRLF).
        where = (f"<strong>{_email._esc(target_name)}</strong> sur {nom}"
                 if target_name else nom)
        subject = (f"invitation à rejoindre {target_name} sur {m.nom}" if target_name
                   else f"invitation à rejoindre {m.nom}")
        apercu = (f"{qui} vous invite à rejoindre {target_name or m.nom}" if qui
                  else (f"{target_name} vous attend sur {m.nom}" if target_name
                        else f"votre compte {m.nom} est à un clic"))
        contexte = (f"{nom} est l'espace de travail où l'équipe "
                    f"{_email._esc(target_name)} partage ses données, ses processus et "
                    "ses agents IA." if target_name else
                    f"{nom} est l'espace de travail où les équipes partagent leurs "
                    "données, leurs processus et leurs agents IA.")
        inattendu = ("vous n'attendiez pas cette invitation ? ignorez cet email, "
                     "rien ne se passe sans votre clic.")
        contenu = (f'<p style="{_charte.PARA}">{lead} à rejoindre {where}.</p>'
                   f'<p style="{_charte.PARA}">{contexte}</p>'
                   + _email._bouton(invite_url, "rejoindre", brand)
                   + f'<p style="{_charte.PARA}">{echeance}</p>'
                   + f'<p style="{_charte.PARA}">{inattendu}</p>')
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=apercu,
        mention=_charte.mention_transactionnelle(m, locale), locale=locale))


def send_resource_shared_email(to: str, *, type_label: str, name: str | None,
                               permission: str, app_url: str,
                               sharer: str | None = None, brand: str | None = None,
                               locale: str | None = None,
                               lien_d_invitation: bool = False) -> bool:
    """Email à un utilisateur avec qui on vient de PARTAGER une ressource (projet,
    datastore, guide). Best-effort (False si non envoyé) — un échec ne casse
    jamais le partage. `type_label` DOIT déjà être dans la langue de `locale` —
    ce gabarit ne traduit pas un mot qu'on lui donne. Voix funnel dans les deux
    langues : vouvoiement/« you » + minuscules. `lien_d_invitation` = le bouton
    porte le lien d'un partage EN ATTENTE (adresse sans compte) : il expire comme
    toute invitation, et le mail le dit."""
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    if locale == "en":
        droit = "read access" if permission == "read" else "write access"
        titre = f"{type_label} “{name}”" if name else f"a {type_label}"
        who = f"{_email._esc(sharer)} shared" if sharer else "someone shared"
        subject = (f"{name} — {type_label} shared with you on {m.nom}" if name
                   else f"a {type_label} shared with you on {m.nom}")
        apercu = f"{sharer} gave you {droit}" if sharer else f"you were given {droit}"
        contenu = (f'<p style="{_charte.PARA}">{who} {_email._esc(titre)} with you '
                   f'({droit}) on {_email._esc(m.nom)}.</p>'
                   + _email._bouton(app_url, f"open in {m.nom}", brand))
    else:
        droit = "en lecture" if permission == "read" else "en écriture"
        titre = f"{type_label} « {name} »" if name else f"un {type_label}"
        who = f"{_email._esc(sharer)} a partagé" if sharer else "on a partagé"
        subject = (f"{name} — {type_label} partagé avec vous sur {m.nom}" if name
                   else f"un {type_label} partagé avec vous sur {m.nom}")
        apercu = (f"{sharer} vous a donné l'accès {droit}" if sharer
                  else f"vous avez reçu l'accès {droit}")
        contenu = (f'<p style="{_charte.PARA}">{who} avec vous {_email._esc(titre)} '
                   f'({droit}) sur {_email._esc(m.nom)}.</p>'
                   + _email._bouton(app_url, f"ouvrir dans {m.nom}", brand))
    if lien_d_invitation:
        contenu += (f'<p style="{_charte.PARA}">'
                    f'{_echeance_du_lien(locale)}</p>')
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=apercu,
        mention=_charte.mention_transactionnelle(m, locale), locale=locale))


def _agent_a_allumer(retenus: int, secret: bool, locale: str | None, *,
                     garde: bool, sharer: str | None) -> str:
    """Les paragraphes propres à un agent reçu : il est éteint, il agira avec les comptes
    de son nouveau propriétaire, et lui seul l'allume, sur sa page. `retenus` : ce qui
    partira à l'allumage, et comment l'écarter avant. `secret` : l'agent se déclenche par
    un webhook dont le secret se renouvelle. `garde` : l'ancien propriétaire (`sharer`)
    en reste éditeur."""
    if locale == "en":
        textes = ["it is switched off: nothing runs until you switch it on, from its page. "
                  "it will then act with your connected accounts."]
        if garde:
            textes.append(f"{sharer or 'its previous owner'} can still edit and run this "
                          "agent, which acts with your accounts; remove their access if you "
                          "do not want that.")
        textes.append("review its instructions before switching it on.")
        if retenus:
            pluriel = retenus > 1
            textes.append(
                f"{retenus} received event{'s' if pluriel else ''} "
                f"{'are' if pluriel else 'is'} on hold and will run when you switch it on, "
                "with the settings the agent had when it received "
                f"{'them' if pluriel else 'it'}. to discard "
                f"{'them' if pluriel else 'it'}, clear its queue before switching it on "
                "(clear_queue).")
        if secret:
            textes.append("it is started by a webhook: we suggest renewing its secret "
                          "(rotate_secret), then giving the new one to the sender.")
    else:
        textes = ["il est éteint : rien ne tourne tant que vous ne l'avez pas allumé, depuis "
                  "sa page. il agira alors avec vos comptes connectés."]
        if garde:
            textes.append(f"{sharer or 'son ancien propriétaire'} peut encore modifier et "
                          "lancer cet agent, qui agit avec vos comptes ; retirez-lui l'accès "
                          "si vous ne le voulez pas.")
        textes.append("relisez sa consigne avant de l'allumer.")
        if retenus:
            pluriel = retenus > 1
            textes.append(
                f"{retenus} événement{'s' if pluriel else ''} reçu{'s' if pluriel else ''} "
                f"{'sont' if pluriel else 'est'} en attente et "
                f"{'partiront' if pluriel else 'partira'} à l'allumage, avec les réglages "
                f"qu'avait l'agent {'à leur' if pluriel else 'à sa'} réception. pour "
                f"{'les' if pluriel else 'le'} retirer, videz sa file "
                "avant de l'allumer (clear_queue).")
        if secret:
            textes.append("il se déclenche par un webhook : nous vous conseillons de "
                          "renouveler son secret (rotate_secret), puis de donner le nouveau "
                          "à la source.")
    return "".join(f'<p style="{_charte.PARA}">{_email._esc(t)}</p>' for t in textes)


def send_resource_transferred_email(to: str, *, type_label: str, name: str | None,
                                    app_url: str, sharer: str | None = None,
                                    brand: str | None = None,
                                    locale: str | None = None,
                                    a_allumer: bool = False, retenus: int = 0,
                                    secret: bool = False, garde: bool = False) -> bool:
    """Email à un utilisateur à qui on vient de TRANSFÉRER la propriété d'une
    ressource (ADR 0030). Best-effort. `type_label` déjà dans la langue de
    `locale`, cf. `send_resource_shared_email`. Voix funnel dans les deux
    langues : vouvoiement/« you » + minuscules.

    `a_allumer` = un agent, qui arrive ÉTEINT (`runner_don_prevenu`) : l'email dit que
    rien ne tourne avant que son nouveau propriétaire l'allume, `retenus` combien
    d'événements reçus partiront alors, `secret` qu'un webhook a un secret à renouveler, et
    `garde` que l'ancien propriétaire peut encore le modifier et le lancer."""
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    if locale == "en":
        titre = f"{type_label} “{name}”" if name else f"a {type_label}"
        who = f"{_email._esc(sharer)} transferred" if sharer else "someone transferred"
        subject = (f"{name} — {type_label} transferred to you on {m.nom}" if name
                   else f"a {type_label} transferred to you on {m.nom}")
        apercu = f"you are now the owner of {name or type_label}"
        contenu = (f'<p style="{_charte.PARA}">{who} ownership of '
                   f'<strong>{_email._esc(titre)}</strong> on {_email._esc(m.nom)} to '
                   f'you — you are now the owner.</p>'
                   + (_agent_a_allumer(retenus, secret, locale, garde=garde, sharer=sharer)
                      if a_allumer else "")
                   + _email._bouton(app_url, f"open in {m.nom}", brand))
    else:
        titre = f"{type_label} « {name} »" if name else f"un {type_label}"
        who = f"{_email._esc(sharer)} vous a transféré" if sharer else "on vous a transféré"
        subject = (f"{name} — {type_label} transféré à vous sur {m.nom}" if name
                   else f"un {type_label} transféré à vous sur {m.nom}")
        apercu = f"vous êtes désormais propriétaire de {name or type_label}"
        contenu = (f'<p style="{_charte.PARA}">{who} la propriété de '
                   f'<strong>{_email._esc(titre)}</strong> sur {_email._esc(m.nom)} — '
                   f'vous en êtes désormais propriétaire.</p>'
                   + (_agent_a_allumer(retenus, secret, locale, garde=garde, sharer=sharer)
                      if a_allumer else "")
                   + _email._bouton(app_url, f"ouvrir dans {m.nom}", brand))
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=apercu,
        mention=_charte.mention_transactionnelle(m, locale), locale=locale))


def send_app_edited_email(to: str, *, name: str | None, editor: str | None,
                          app_url: str, brand: str | None = None,
                          locale: str | None = None) -> bool:
    """Email à l'AUTEUR d'une app qu'une autre personne vient de modifier sans en devenir
    l'auteur (`capabilities/apps_auteur_prevenu.py`). Best-effort. Voix funnel dans les
    deux langues : vouvoiement/« you » + minuscules."""
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    if locale == "en":
        titre = f"the app “{name}”" if name else "an app"
        who = _email._esc(editor) if editor else "someone"
        subject = (f"{name} — app changed by someone else on {m.nom}" if name
                   else f"an app changed by someone else on {m.nom}")
        apercu = f"{editor or 'someone'} changed an app you are the author of"
        contenu = (f'<p style="{_charte.PARA}">{who} changed '
                   f'<strong>{_email._esc(titre)}</strong> on {_email._esc(m.nom)}. '
                   f'you are still its author: it still reads with your access.</p>'
                   + _email._bouton(app_url, f"open in {m.nom}", brand))
    else:
        titre = f"l’app « {name} »" if name else "une app"
        who = _email._esc(editor) if editor else "quelqu'un"
        subject = (f"{name} — app modifiée par une autre personne sur {m.nom}" if name
                   else f"une app modifiée par une autre personne sur {m.nom}")
        apercu = f"{editor or 'quelqu’un'} a modifié une app dont vous êtes l’auteur"
        contenu = (f'<p style="{_charte.PARA}">{who} a modifié '
                   f'<strong>{_email._esc(titre)}</strong> sur {_email._esc(m.nom)}. '
                   f'vous en restez l’auteur : elle lit toujours avec vos accès.</p>'
                   + _email._bouton(app_url, f"ouvrir dans {m.nom}", brand))
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=apercu,
        mention=_charte.mention_transactionnelle(m, locale), locale=locale))


def send_app_share_on_hold_email(to: str, *, name: str | None, invitee: str | None,
                                 app_url: str, reopens: bool = False,
                                 brand: str | None = None,
                                 locale: str | None = None) -> bool:
    """Email à l'ÉMETTEUR d'un partage d'une app que l'instance garde en attente
    (`partage_en_attente.retenu` : standard de sécurité exigé, app hors standard) :
    l'invité a ouvert le lien, rien ne lui est encore donné. `reopens` = ce qui le retient
    est le périmètre de lignes d'un partage échu que l'acceptation reprendrait. Best-effort.
    Voix funnel dans les deux langues : vouvoiement/« you » + minuscules."""
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    if locale == "en":
        titre = f"the app “{name}”" if name else "an app"
        qui = _email._esc(invitee) if invitee else "the person you invited"
        subject = (f"{name} — share on hold on {m.nom}" if name
                   else f"an app share on hold on {m.nom}")
        apercu = "a share of your app is on hold"
        motif = (f'they already held a share of this app, now expired. It would be '
                 f'reopened with its row scope, and with that scope the app does not yet '
                 f'meet the app security rules of {_email._esc(m.nom)}.' if reopens else
                 f'the app does not yet meet the app security rules of '
                 f'{_email._esc(m.nom)}.')
        contenu = (f'<p style="{_charte.PARA}">{qui} opened the link to '
                   f'<strong>{_email._esc(titre)}</strong> you shared on '
                   f'{_email._esc(m.nom)}. The share stays on hold: {motif}</p>'
                   f'<p style="{_charte.PARA}">Once the app is fixed, access is given '
                   f'the next time the link is opened.</p>'
                   + _email._bouton(app_url, f"open the app in {m.nom}", brand))
    else:
        titre = f"l’app « {name} »" if name else "une app"
        qui = _email._esc(invitee) if invitee else "la personne invitée"
        subject = (f"{name} — partage en attente sur {m.nom}" if name
                   else f"un partage d’app en attente sur {m.nom}")
        apercu = "un partage de votre app est en attente"
        motif = (f'cette personne tenait déjà un partage de cette app, arrivé à échéance. '
                 f'Il serait repris avec son périmètre de lignes, et avec ce périmètre '
                 f'l’app ne respecte pas encore les règles de sécurité des apps de '
                 f'{_email._esc(m.nom)}.' if reopens else
                 f'l’app ne respecte pas encore les règles de sécurité des apps de '
                 f'{_email._esc(m.nom)}.')
        contenu = (f'<p style="{_charte.PARA}">{qui} a ouvert le lien vers '
                   f'<strong>{_email._esc(titre)}</strong> que vous avez partagée sur '
                   f'{_email._esc(m.nom)}. Ce partage reste en attente : {motif}</p>'
                   f'<p style="{_charte.PARA}">Une fois l’app corrigée, l’accès est donné '
                   f'à la prochaine ouverture du lien.</p>'
                   + _email._bouton(app_url, f"ouvrir l’app dans {m.nom}", brand))
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=apercu,
        mention=_charte.mention_transactionnelle(m, locale), locale=locale))


# Ce qu'un état d'arbitrage DIT à celui qui a signalé — pas le mot interne, dans
# les deux langues. « declined » se traduit « non retenu »/« not pursued » et
# jamais « refusé »/« rejected » : le rapporteur a rendu service en signalant,
# et le mot qui blesse est celui qu'on retient.
_VERDICT = {
    "resolved": ("traité", "✓"),
    "declined": ("non retenu", "—"),
}
_VERDICT_EN = {
    "resolved": ("done", "✓"),
    "declined": ("not pursued", "—"),
}


def send_signal_digest_email(to: str, *, items: list, brand: str | None = None,
                             locale: str | None = None,
                             unsubscribe_url: str | None = None) -> bool:
    """UN email pour TOUS les retours arbitrés d'une personne (#451). Best-effort.

    `unsubscribe_url` (oto#150) = le lien SIGNÉ du destinataire
    (`outreach_optout.lien_digest(sub)`), fourni par l'appelant — ce gabarit ne
    signe rien lui-même, comme aucun des trois autres. `None` = pas de lien (rendu
    identique à avant ce lot) ; sinon il rejoint le pied, À CÔTÉ de la mention
    « répondez pour rouvrir un retour » — les deux cohabitent, ce ne sont pas la
    même action.

    **Groupé par construction, et c'est la raison d'être de ce gabarit.** Mesuré le
    27/08 : 3 personnes portaient 168 des 204 signaux en attente, dont deux externes à
    51 et 53. Un envoi par signal aurait donc expédié cinquante mails d'affilée à un
    partenaire le jour où l'on vide la pile. Arbitrer un signal ⟹ un mail d'une ligne ;
    en arbitrer cinquante ⟹ un mail de cinquante lignes. Un seul chemin, les deux
    régimes — et ça vaut pour les deux langues : seul le TEXTE de chrome (sujet,
    intro, pied, verdicts) change avec `locale`, le regroupement est partagé.

    ⚠️ **On dit « vos agents »/« your agents », jamais « vous »/« you » seul.** Ces
    retours sont émis par des agents en session, sous le compte de cette personne —
    qui n'a le plus souvent jamais su qu'ils existaient. Lui écrire « votre
    signalement » serait lui attribuer des mots qu'elle n'a pas écrits.

    `items` = dicts `{status, target, created_at, body, resolution}` — prose libre
    écrite par un agent, jamais traduite (ni FR ni EN)."""
    if not items:
        return False
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    en = locale == "en"
    n = len(items)
    if en:
        subject = (f"{n} update{'s' if n > 1 else ''} from your agents on {m.nom}: "
                   f"what happened")
    else:
        subject = (f"{n} retour{'s' if n > 1 else ''} de vos agents sur {m.nom} : "
                   f"ce qu'il en est")
    # ⚠️ Aucune f-string imbriquée portant un backslash ici : la box tourne en
    # **Python 3.10**, où « f-string expression part cannot include a backslash » est
    # une SyntaxError — alors qu'un venv local en 3.12+ la compile sans broncher. Le
    # boot preprod est mort dessus le 27/08, et ni les tests ni la CI ne l'ont vu :
    # les deux tournent sur un Python plus récent que le serveur. D'où des morceaux
    # assemblés en clair plutôt qu'une expression trop maligne.
    #
    # **On REGROUPE les arbitrages identiques.** 26 signalements du même défaut par la
    # même personne, c'est UN fait répété, pas 26 nouvelles : les lister un par un avec
    # la même phrase 26 fois transforme le retour en mur illisible — donc en spam, donc
    # en canal qu'on n'ouvre plus. La répétition d'un signal EST une information (elle
    # dit l'insistance), et elle se rend par un COMPTE et une période, pas par 26
    # paragraphes.
    groupes = []
    index = {}
    for it in items:
        cle = (str(it.get("status")), str(it.get("target")), str(it.get("resolution")))
        if cle not in index:
            index[cle] = {"it": it, "n": 0, "dates": []}
            groupes.append(index[cle])
        index[cle]["n"] += 1
        quand = str(it.get("created_at") or "")[:10]
        if quand:
            index[cle]["dates"].append(quand)

    verdicts = _VERDICT_EN if en else _VERDICT
    defaut = ("done", "·") if en else ("traité", "·")
    lignes = []
    for g in groupes:
        it, combien, dates = g["it"], g["n"], sorted(g["dates"])
        verdict, puce = verdicts.get(str(it.get("status")), defaut)
        cible = _email._esc(str(it.get("target") or "")) or ("(no target)" if en else "(sans cible)")
        # Le corps est de la PROSE LIBRE écrite par un agent : on en donne assez pour
        # que la personne reconnaisse de quoi on parle, jamais tout — c'est un rappel,
        # pas une archive.
        brut = str(it.get("body") or "").strip().replace("\n", " ")
        extrait = _email._esc(brut[:180])
        note = _email._esc(str(it.get("resolution") or "").strip())

        if combien > 1:
            periode = _email._esc(dates[0])
            if dates and dates[-1] != dates[0]:
                jonction = " to " if en else " au "
                periode = _email._esc(dates[0]) + jonction + _email._esc(dates[-1])
            gabarit_compte = " · %d reports, %s" if en else " · %d signalements, %s"
            compte = gabarit_compte % (combien, periode)
        else:
            compte = " (%s)" % _email._esc(dates[0]) if dates else ""

        faible = _charte.discret(m)
        date_html = f'<span style="{faible}">{compte}</span>' if compte else ""
        guillemet = "“%s…”" if en else "« %s… »"
        extrait_html = (f'<br><span style="{faible}">{guillemet % extrait}</span>'
                        if extrait else "")
        note_html = f"<br>{note}" if note else ""
        # Un FILET par entrée, pas une marge : cinquante arbitrages d'affilée (le
        # régime que ce gabarit existe pour tenir) forment sinon un pavé où l'œil ne
        # trouve plus où commence la ligne suivante.
        lignes.append(
            f'<div style="padding:14px 0;border-top:1px solid {m.filet}">'
            f'<strong>{puce} {_email._esc(verdict)}</strong> — '
            f'{cible}{date_html}{extrait_html}{note_html}</div>')

    # Ce qu'on annonce en tête est le nombre de RETOURS reçus, pas le nombre de
    # paragraphes : la personne compte ce qu'elle a envoyé, pas ce qu'on a su ranger.
    if en:
        intro = (f"your agents flagged {n} item{'s' if n > 1 else ''} on "
                 f"{_email._esc(m.nom)}. here's what happened.")
        apercu = f"{n} report{'s' if n > 1 else ''} arbitrated"
        pied = ("these updates are sent automatically by your agents when a tool "
                "misbehaves or a capability is missing. reply to this email if one "
                "of them deserves another look.")
    else:
        intro = (f'vos agents ont remonté {n} retour{"s" if n > 1 else ""} sur '
                 f'{_email._esc(m.nom)}. voici ce qu\'il en est advenu.')
        apercu = f'{n} signalement{"s" if n > 1 else ""} arbitré{"s" if n > 1 else ""}'
        pied = ("ces retours sont émis automatiquement par vos agents quand un outil se "
                "comporte mal ou qu\'une capacité leur manque. répondez à ce mail si "
                "l\'un d\'eux mérite d\'être rouvert.")
    contenu = f'<p style="{_charte.PARA}">{intro}</p>' + "".join(lignes)
    # `pied` DIT pourquoi ce mail arrive : c'est la mention de pied du gabarit, pas
    # un paragraphe de plus à la fin du corps. Le lien de désinscription (oto#150),
    # lui, passe par `desinscription` — son propre paramètre de `page()`, jamais
    # dans `mention` (échappée : un lien qui y transiterait s'afficherait en clair).
    desinscription = (
        (unsubscribe_url, "stop these summaries" if en else "ne plus recevoir ces résumés")
        if unsubscribe_url else None)
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=apercu, mention=pied, locale=locale,
        desinscription=desinscription))


def send_process_readers_digest_email(to: str, *, processes: list, brand: str | None = None,
                                     locale: str | None = None,
                                     unsubscribe_url: str | None = None) -> bool:
    """UN email par propriétaire et par jour : qui a lu ses procédures partagées par
    lien depuis le dernier résumé (`digest_lecteurs.py`). Best-effort.

    `processes` = `[{title, url, readers: [{name, company, copied}]}]` — une entrée par
    procédure, `url` = son onglet Readers (None ⟹ pas de bouton). On n'écrit ni
    l'adresse email du lecteur ni rien de ce qu'il a fait d'autre : le nom, l'entreprise
    déduite de son domaine, et s'il a copié la procédure. Le reste vit dans l'onglet.

    `unsubscribe_url` = le lien SIGNÉ (`outreach_optout.lien_lecteurs`), troisième
    canal de désinscription, qui ne coupe ni les relances ni le digest de signaux."""
    processes = [p for p in processes if p.get("readers")]
    if not processes:
        return False
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    en = locale == "en"
    n = sum(len(p["readers"]) for p in processes)
    if len(processes) == 1:
        titre = str(processes[0].get("title") or "")
        subject = (f"{n} new reader{'s' if n > 1 else ''} on \u201c{titre}\u201d" if en
                   else f"{n} nouveau{'x' if n > 1 else ''} lecteur{'s' if n > 1 else ''} "
                        f"sur « {titre} »")
    else:
        subject = (f"{n} new readers on your shared processes" if en
                   else f"{n} nouveaux lecteurs sur vos procédures partagées")
    blocs = []
    for p in processes:
        lignes = []
        for r in p["readers"]:
            nom = _email._esc(str(r.get("name") or ("Someone" if en else "Quelqu'un")))
            societe = _email._esc(str(r.get("company") or ""))
            cote = f", {societe}" if societe else ""
            copie = (" · copied it" if en else " · l'a copiée") if r.get("copied") else ""
            lignes.append(f'<li style="margin:0 0 6px"><strong>{nom}</strong>{cote}{copie}</li>')
        blocs.append(
            f'<div style="padding:14px 0;border-top:1px solid {m.filet}">'
            f'<p style="{_charte.PARA}"><strong>{_email._esc(str(p.get("title") or ""))}</strong></p>'
            f'<ul style="margin:0 0 12px;padding-left:18px">{"".join(lignes)}</ul>'
            + _charte.bouton(m, p.get("url"), "See all readers" if en else "Voir tous les lecteurs")
            + '</div>')
    if en:
        intro = (f"{n} {'people' if n > 1 else 'person'} read a process you shared "
                 "by link since the last summary.")
        pied = ("you get this because \u201csee who reads it\u201d is on for these "
                "processes. turn it off in Share, or unsubscribe below.")
    else:
        intro = (f"{n} personne{'s' if n > 1 else ''} {'ont' if n > 1 else 'a'} lu une "
                 "procédure que vous avez partagée par lien depuis le dernier résumé.")
        pied = ("vous recevez ce mail parce que « voir qui lit » est activé sur ces "
                "procédures. coupez-le dans Partager, ou désinscrivez-vous ci-dessous.")
    contenu = f'<p style="{_charte.PARA}">{_email._esc(intro)}</p>' + "".join(blocs)
    desinscription = (
        (unsubscribe_url, "stop these summaries" if en else "ne plus recevoir ces résumés")
        if unsubscribe_url else None)
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=intro, mention=pied, locale=locale,
        desinscription=desinscription))


_MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
         "septembre", "octobre", "novembre", "décembre")


def send_unipile_fin_de_droit_email(to: str, *, org_name: str | None, canaux: list,
                                    supprime_le, app_url: str | None,
                                    brand: str | None = None,
                                    locale: str | None = None) -> bool:
    """Préavis au propriétaire de comptes de messagerie hébergés sur la clé de la
    plateforme, quand son org n'a plus le droit `unipile` (oto-backend#806).
    Best-effort (False si non envoyé : l'appelant ne marque alors pas le préavis).

    Trois choses, et rien d'autre : ce qui s'est arrêté, la date de suppression, et
    les deux façons de la reporter. `canaux` = les noms de réseau (« LINKEDIN »…),
    `supprime_le` = la date de suppression (datetime)."""
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    reseaux = ", ".join(sorted({str(c).capitalize() for c in canaux if c})) or "—"
    org = org_name or ("your organisation" if locale == "en" else "votre organisation")
    if locale == "en":
        quand = supprime_le.strftime("%B %d, %Y")
        subject = f"your hosted messaging accounts will be deleted on {quand}"
        apercu = f"hosted messaging is no longer active for {org}"
        contenu = (
            f'<p style="{_charte.PARA}">Hosted messaging is no longer active for '
            f'<strong>{_email._esc(org)}</strong>. Your accounts connected through '
            f'{_email._esc(m.nom)} ({_email._esc(reseaux)}) will be deleted on '
            f'<strong>{_email._esc(quand)}</strong>.</p>'
            f'<p style="{_charte.PARA}">To keep them, subscribe your organisation, or '
            f'connect your own Unipile key.</p>'
            + _email._bouton(app_url, f"open {m.nom}", brand))
    else:
        quand = f"{supprime_le.day} {_MOIS[supprime_le.month - 1]} {supprime_le.year}"
        subject = f"vos comptes de messagerie hébergés seront supprimés le {quand}"
        apercu = f"la messagerie hébergée n'est plus active pour {org}"
        contenu = (
            f'<p style="{_charte.PARA}">La messagerie hébergée n\'est plus active pour '
            f'<strong>{_email._esc(org)}</strong>. Vos comptes connectés par '
            f'{_email._esc(m.nom)} ({_email._esc(reseaux)}) seront supprimés le '
            f'<strong>{_email._esc(quand)}</strong>.</p>'
            f'<p style="{_charte.PARA}">Pour les garder, abonnez votre organisation, ou '
            f'branchez votre propre clé Unipile.</p>'
            + _email._bouton(app_url, f"ouvrir {m.nom}", brand))
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=apercu,
        mention=_charte.mention_transactionnelle(m, locale), locale=locale))


def _desinscription_alertes(sub: str | None, en: bool, org_id: int | None):
    """Le lien « ne plus recevoir ces alertes » (`alerte_agents_bloques.desinscription`,
    sur l'hôte du tenant qui porte l'org), import paresseux : `alerte_agents_bloques`
    importe ce module."""
    from .alerte_agents_bloques import desinscription
    return desinscription(sub, en, org_id)


def send_credential_alert_email(to: str, *, retrait: dict | None, cles_ko: list,
                                brand: str | None = None,
                                locale: str | None = None,
                                org_id: int | None = None,
                                sub: str | None = None,
                                entete: str | None = None) -> bool:
    """L'alerte hors bande d'une org (oto#59) : une clé retirée, refusée ou à sec sous
    ses agents programmés. UN message par org, écrit pour un humain qui ne connaît pas
    le vocabulaire de la plateforme.

    **Ce qu'il dit, par clé (15/11/2026)** : le connecteur par son NOM de produit
    (`providers.REGISTRY`, jamais le slug), ce qui lui arrive, les agents qui en
    dépendent — chacun NOMMÉ, et lien vers sa page quand l'instance la déclare —, et ce
    que le fournisseur a répondu. Puis UN geste : un bouton vers Connecteurs (`org_id`
    et `sub` du destinataire ; sans eux, ou sans patron déclaré, pas de bouton). Un
    destinataire qui lit « une clé est refusée » sans savoir laquelle, ni quels agents,
    ouvre l'application pour le deviner.

    `brand` = `orgs.front_brand` de l'org (None = l'instance) : son nom, son expéditeur
    et sa langue. `locale` = la préférence de l'admin destinataire (`users.locale`), à
    défaut la langue de la marque. `entete` : la ligne du courriel d'ÉQUIPE
    (`alertes_equipe.entete`), en tête du corps et de l'objet ; absente chez un client."""
    from . import links

    m = _charte.marque(brand)
    locale = locale or m.langue or None
    t = _ALERTE_CLE["en" if locale == "en" else "fr"]
    esc = _email._esc
    org = int(org_id) if org_id is not None else None
    sections = []
    if retrait:
        par_cnx = retrait.get("agents") or {}
        for cnx in retrait.get("connectors") or []:
            nom = libelle_connecteur(cnx)
            sections.append(_section_cle(
                m, t, t["retiree"].format(c=nom), t["geste_retiree"].format(c=nom),
                par_cnx.get(cnx) or [], int(retrait.get("agents_max") or 0), None,
                org, sub))
    for c in cles_ko or []:
        # À sec, le geste est CHEZ le fournisseur (recharger), pas chez nous : le
        # bouton Connecteurs ne sert alors qu'à brancher une autre clé.
        etat = "a_sec" if c.get("verdict") == _sans_credit() else "refusee"
        nom = libelle_connecteur(c.get("connector"))
        sections.append(_section_cle(
            m, t, t[etat].format(c=nom), t["geste_" + etat].format(c=nom),
            c.get("agents") or [], len(c.get("agents") or []), c.get("raison"), org, sub))
    titre = t["titre_un"] if len(sections) == 1 else t["titre_n"]
    lien = links.link_for("connectors", sub=sub, org=org) if org is not None else None
    corps = (f'<h1 style="margin:0 0 4px;font-size:20px;line-height:1.3;font-weight:600;'
             f'letter-spacing:-0.01em;color:{m.encre}">{esc(titre)}</h1>'
             + "".join(sections)
             + f'<p style="margin:24px 0 0">{esc(t["fin"])}</p>'
             + (_charte.bouton(m, lien, t["ouvrir"]) if lien else ""))
    if locale == "en":
        subject = ("A key was removed under your scheduled agents" if retrait and not cles_ko
                   else "A key is failing under your scheduled agents")
    else:
        subject = ("Une clé retirée sous vos agents programmés" if retrait and not cles_ko
                   else "Une clé en panne sous vos agents programmés")
    if entete:
        corps = f'<p style="{_charte.PARA}"><strong>{esc(entete)}</strong></p>' + corps
        subject = f"[équipe] {subject}"
    return _envoyer(m, to, subject, _charte.page(
        m, corps, preheader=t["fin"],
        mention=_charte.mention_transactionnelle(m, locale), locale=locale,
        desinscription=_desinscription_alertes(None if entete else sub, locale == "en",
                                              org_id)))


#: Les mots de l'alerte de clé, par langue (`send_credential_alert_email`).
_ALERTE_CLE = {
    "fr": {"titre_un": "Une clé est à remplacer", "titre_n": "Des clés sont à remplacer",
           "retiree": "Clé {c} retirée", "refusee": "Clé {c} refusée par le fournisseur",
           "a_sec": "Compte {c} sans crédit",
           "geste_retiree": "Reposez une clé dans Connecteurs.",
           "geste_refusee": "Créez une nouvelle clé chez {c} et collez-la dans Connecteurs.",
           "geste_a_sec": "Rechargez votre compte {c} chez {c}, ou branchez une autre clé "
                          "dans Connecteurs.",
           "utilisee": "Utilisée par", "erreur": "Erreur",
           "n_agents": "{n} agent(s) programmé(s) actif(s) l'utilisent",
           "fin": "D'ici là, ces agents échouent à chaque passage.",
           "ouvrir": "Ouvrir Connecteurs"},
    "en": {"titre_un": "A key needs replacing", "titre_n": "Keys need replacing",
           "retiree": "{c} key removed", "refusee": "{c} key refused by the provider",
           "a_sec": "{c} account out of credit",
           "geste_retiree": "Add a key again in Connectors.",
           "geste_refusee": "Create a new key with {c} and paste it in Connectors.",
           "geste_a_sec": "Top up your {c} account with {c}, or connect another key in "
                          "Connectors.",
           "utilisee": "Used by", "erreur": "Error",
           "n_agents": "{n} active scheduled agent(s) use it",
           "fin": "These agents fail on every run until then.",
           "ouvrir": "Open Connectors"},
}


def _sans_credit() -> str:
    from .credentials_store import NO_QUOTA_VERDICT
    return NO_QUOTA_VERDICT


def libelle_connecteur(nom) -> str:
    """Le NOM de produit d'un connecteur (`providers.REGISTRY`), sinon son slug mis en
    forme — jamais le slug brut en minuscules, que le destinataire n'a jamais vu."""
    from . import providers
    slug = str(nom or "").strip()
    con = providers.REGISTRY.get(slug)
    label = getattr(con, "label", None) if con is not None else None
    return label or slug.replace("_", " ").strip().capitalize() or "?"


def _section_cle(m, t: dict, titre: str, geste: str, agents: list, nb: int, raison, org,
                 sub) -> str:
    """Une clé : son état en gras, ce qu'il faut faire (une ligne, propre à l'état : reposer,
    recréer, ou recharger chez le fournisseur), puis « utilisée par » (les agents nommés, chacun lien
    vers sa page quand l'instance la déclare ; à défaut leur nombre) et l'erreur du
    fournisseur. Tout est échappé : libellés d'agents et raison viennent de tiers."""
    from . import links
    esc, attr = _email._esc, _email._esc_attr
    noms = []
    for a in agents:
        nom = f"<strong>{esc(a.get('label') or '#' + str(a.get('id')))}</strong>"
        url = (links.link_for("agent", sub=sub, org=org, id=int(a["id"]))
               if org is not None and a.get("id") is not None else None)
        noms.append(f'<a href="{attr(url)}" style="color:{m.encre}">{nom}</a>'
                    if url else nom)
    lignes = [(t["utilisee"], "<br>".join(noms) if noms
               else esc(t["n_agents"].format(n=nb)) if nb else None),
              (t["erreur"], (f'<span style="font-family:SFMono-Regular,Menlo,Consolas,'
                             f'monospace;font-size:13px;color:{m.discret}">{esc(raison)}</span>')
               if raison else None)]
    tr = "".join(
        f'<tr><td style="padding:3px 16px 3px 0;color:{m.discret};white-space:nowrap;'
        f'vertical-align:top">{esc(k)}</td><td style="padding:3px 0;vertical-align:top">'
        f'{v}</td></tr>' for k, v in lignes if v)
    return (f'<div style="margin-top:20px;padding-top:20px;border-top:1px solid {m.filet}">'
            f'<p style="margin:0;font-weight:600">{esc(titre)}</p>'
            f'<p style="margin:2px 0 0">{esc(geste)}</p>'
            + (f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
               f'style="margin:10px 0 0;font-size:14px;line-height:1.45">{tr}</table>'
               if tr else "")
            + '</div>')

# ── l'effacement d'une org (`docs/effacement-d-org.md`) ─────────────────────
# Le mail de confirmation dit ce qui va disparaître, quand, et comment l'arrêter : un
# lien qui détruit tout ne doit jamais ressembler à un lien qu'on clique par réflexe.

def _puces(items: list[str]) -> str:
    return ('<ul style="margin:0 0 16px;padding-left:18px">'
            + "".join(f'<li style="margin:0 0 6px">{i}</li>' for i in items) + "</ul>")


def send_org_erasure_confirm_email(to: str, *, org_name: str, confirm_url: str,
                                   delai_jours: int, par_operateur: bool,
                                   brand: str | None = None, locale: str | None = None) -> bool:
    """Le destinataire est le TITULAIRE (créateur admin, sinon l'admin le plus ancien),
    pas forcément celui qui a demandé : le mail dit qu'une demande existe, jamais « vous
    avez demandé ». Le bouton ouvre une page où l'on se connecte, relit et tape le nom :
    il ne supprime rien au clic, d'où « vérifier et confirmer ». Seuls partent les comptes
    des membres sans autre org (`effacement.perimetre`) : celui du titulaire est donc
    annoncé sous condition. L'annulation passe par les réglages de l'org (`op=cancel`,
    un admin), pendant le délai qui court depuis la confirmation. Voix funnel dans les
    deux langues : vouvoiement/« you » + minuscules."""
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    org = _email._esc(org_name)
    nom = _email._esc(m.nom)
    if locale == "en":
        subject = f"confirm the permanent deletion of {org_name}"
        preheader = "nothing is deleted until you confirm."
        demande = (f"we received a request to permanently delete the organization "
                   f"<strong>{org}</strong> and its data from {nom}."
                   if par_operateur else
                   f"an administrator of <strong>{org}</strong> asked to permanently "
                   f"delete the organization and its data from {nom}.")
        contenu = (
            f'<p style="{_charte.PARA}">{demande}</p>'
            f'<p style="{_charte.PARA}">to go ahead, sign in with this email address, '
            "review what will be deleted, then confirm.</p>"
            + _email._bouton(confirm_url, "review and confirm", brand)
            + f'<p style="{_charte.PARA}"><strong>what happens next</strong></p>'
            + _puces([
                "as soon as you confirm, the organization is suspended: its members can no "
                "longer access it.",
                f"{delai_jours} days later it is permanently deleted: projects, tables, "
                "processes, agents, connected accounts, files and history, plus the login "
                "accounts of members who belong to no other organization, yours too if it "
                "belongs to no other organization. This cannot be undone.",
                "invoices already issued are kept for the period required by law.",
            ])
            + f'<p style="{_charte.PARA}">changed your mind? an administrator can cancel '
            "the deletion from the organization settings, within "
            f"{delai_jours} days of your confirmation.</p>"
            f'<p style="{_charte.PARA}">not expecting this? ignore this email: nothing '
            "is deleted without your confirmation, and the link expires in 72 hours.</p>")
    else:
        subject = f"confirmez la suppression définitive de {org_name}"
        preheader = "rien n'est supprimé tant que vous n'avez pas confirmé."
        demande = (f"nous avons reçu une demande de suppression définitive de "
                   f"l'organisation <strong>{org}</strong> et de ses données sur {nom}."
                   if par_operateur else
                   f"un administrateur de <strong>{org}</strong> a demandé la suppression "
                   f"définitive de l'organisation et de ses données sur {nom}.")
        contenu = (
            f'<p style="{_charte.PARA}">{demande}</p>'
            f'<p style="{_charte.PARA}">pour la lancer, connectez-vous avec cette adresse, '
            "vérifiez ce qui sera supprimé, puis confirmez.</p>"
            + _email._bouton(confirm_url, "vérifier et confirmer", brand)
            + f'<p style="{_charte.PARA}"><strong>ce qui se passe ensuite</strong></p>'
            + _puces([
                "dès votre confirmation, l'organisation est suspendue : ses membres n'y ont "
                "plus accès.",
                f"{delai_jours} jours plus tard, elle est supprimée définitivement : "
                "projets, tableaux, processus, agents, comptes connectés, fichiers et "
                "historique, ainsi que les comptes des membres sans autre organisation, y "
                "compris le vôtre s'il n'appartient à aucune autre organisation. C'est "
                "irréversible.",
                "les factures déjà émises sont conservées le temps imposé par la loi.",
            ])
            + f'<p style="{_charte.PARA}">vous changez d\'avis ? un administrateur peut '
            "annuler l'effacement depuis les réglages de l'organisation, dans les "
            f"{delai_jours} jours qui suivent votre confirmation.</p>"
            f'<p style="{_charte.PARA}">vous n\'attendiez pas ce mail ? ignorez-le : '
            "rien n'est supprimé sans votre confirmation, et le lien expire dans "
            "72 heures.</p>")
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=preheader,
        mention=_charte.mention_transactionnelle(m, locale), locale=locale))


def send_org_erasure_done_email(to: str, *, org_name: str | None, brand: str | None = None,
                                locale: str | None = None) -> bool:
    m = _charte.marque(brand)
    locale = locale or m.langue or None
    org = _email._esc(org_name or "")
    if locale == "en":
        subject = f"{org_name or 'your organization'} has been deleted"
        contenu = (f'<p style="{_charte.PARA}">the organization <strong>{org}</strong> and its '
                   f"data have been permanently deleted from {_email._esc(m.nom)}. Invoices "
                   "already issued are kept for the period required by law.</p>"
                   f'<p style="{_charte.PARA_FIN}">this is the last email you will receive '
                   "about it.</p>")
    else:
        subject = f"{org_name or 'votre organisation'} a été supprimée"
        contenu = (f'<p style="{_charte.PARA}">l\'organisation <strong>{org}</strong> et ses '
                   f"données ont été définitivement supprimées de {_email._esc(m.nom)}. Les "
                   "factures déjà émises sont conservées le temps que la loi impose.</p>"
                   f'<p style="{_charte.PARA_FIN}">c\'est le dernier mail que vous recevrez à '
                   "son sujet.</p>")
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=subject,
        mention=_charte.mention_transactionnelle(m, locale), locale=locale))


def send_desktop_signin_email(to: str, *, quand: str, ip: str | None,
                              user_agent: str | None, locale: str | None = None) -> bool:
    """L'avis d'une connexion du client de bureau par le navigateur
    (`api/desktop.py`, à l'échange réussi du code) : quand, d'où, quelle app,
    et le geste à faire si ce n'est pas la personne. `ip` / `user_agent` : ceux de la
    requête d'ÉCHANGE, donc du poste et de l'app qui se sont connectés (pas du navigateur
    qui a approuvé). Ni code, ni jeton."""
    m = _charte.marque(None)
    locale = locale or m.langue or None
    ou = _email._esc(ip or "?")
    avec = _email._esc(" ".join((user_agent or "?").split())[:200])
    q = _email._esc(quand)
    if locale == "en":
        subject = f"{m.nom} desktop signed in on a new computer"
        contenu = (f'<p style="{_charte.PARA}">the {_email._esc(m.nom)} desktop app was just '
                   "signed in to your account through your web browser.</p>"
                   f'<p style="{_charte.PARA}">when: {q}<br>from the address: {ou}<br>'
                   f"app: {avec}</p>"
                   f'<p style="{_charte.PARA}">if this was not you, change your password '
                   "now and sign out of all your sessions from your account settings.</p>")
    else:
        subject = f"{m.nom} desktop connecté sur un nouvel ordinateur"
        contenu = (f'<p style="{_charte.PARA}">l\'app de bureau {_email._esc(m.nom)} vient '
                   "d'être connectée à votre compte depuis votre navigateur.</p>"
                   f'<p style="{_charte.PARA}">quand : {q}<br>depuis l\'adresse : {ou}<br>'
                   f"app : {avec}</p>"
                   f'<p style="{_charte.PARA}">si ce n\'est pas vous, changez votre mot de '
                   "passe tout de suite et fermez toutes vos sessions depuis les réglages "
                   "de votre compte.</p>")
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=subject,
        mention=_charte.mention_transactionnelle(m, locale), locale=locale))


def _milliers(n: int) -> str:
    return f"{int(n):,}".replace(",", "\u202f")


def send_embed_plafond_email(to: str, *, consommes: int, plafond: int) -> bool:
    """L'alerte d'équipe du worker d'indexation (`embed_worker`) : le plafond journalier
    de tokens d'embedding de l'instance est atteint, l'indexation sémantique est arrêtée
    jusqu'à minuit UTC. Un message par admin de plateforme, une fois par jour."""
    m = _charte.marque(None)
    subject = "[équipe] Indexation sémantique arrêtée : plafond journalier atteint"
    contenu = (
        f'<p style="{_charte.PARA}">Le worker d\'indexation sémantique a consommé '
        f'<strong>{_milliers(consommes)}</strong> tokens d\'embedding aujourd\'hui (UTC), pour un '
        f'plafond de <strong>{_milliers(plafond)}</strong> '
        f'(<code>OTO_EMBED_PLAFOND_TOKENS_JOUR</code>).</p>'
        f'<p style="{_charte.PARA}">Il ne fait plus aucun appel jusqu\'à minuit UTC. Les '
        f'pages modifiées restent à indexer et le seront ensuite. Si ce volume n\'est pas '
        f'attendu, couper le worker (<code>OTO_EMBED_WORKER_ENABLED=0</code>) et lire '
        f'<code>embed_sources</code> et <code>embed_consommation</code>.</p>'
    ).replace(",", " ")
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader="indexation sémantique arrêtée pour la journée",
        mention=_charte.mention_transactionnelle(m, None), locale="fr"))


def send_role_applicatif_email(to: str, *, ecart: str) -> bool:
    """L'alerte d'équipe du minuteur de maintenance : la sonde du rôle applicatif
    (`maintenance role-applicatif`, docs/role-applicatif.md) a relevé un écart. Un
    message par admin de plateforme, à chaque passage du minuteur tant que l'écart dure."""
    m = _charte.marque(None)
    subject = "[équipe] Rôle applicatif : la sonde a relevé un écart"
    contenu = (
        f'<p style="{_charte.PARA}">La sonde du rôle applicatif '
        f'(<code>oto-mcp maintenance role-applicatif</code>) a relevé un écart :</p>'
        f'<p style="{_charte.PARA}"><code>{_email._esc(ecart)}</code></p>'
        f'<p style="{_charte.PARA}">Relancer la sonde avec <code>--strict</code> après '
        f'correction ; un écart de droits se rattrape en rejouant l\'étape des migrations '
        f'(<code>oto-mcp base preparer</code>).</p>')
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader="écart relevé par la sonde du rôle applicatif",
        mention=_charte.mention_transactionnelle(m, None), locale="fr"))


def send_effacement_arrete_email(to: str, *, id_effacement: int, org_id: int, essais: int,
                                 erreur: str, base_purgee: bool) -> bool:
    """L'alerte d'équipe du minuteur de maintenance : un effacement d'org est arrêté
    (`effacement.alerte`, docs/effacement-d-org.md). `erreur` : son type, jamais son texte."""
    m = _charte.marque(None)
    subject = f"[équipe] Effacement {int(id_effacement)} arrêté après {int(essais)} échecs"
    fait = ("La base est déjà purgée : il reste les archives du journal." if base_purgee else
            "La base n'est pas purgée ; des gestes hors base ont pu être faits, le reçu les dit.")
    contenu = (
        f'<p style="{_charte.PARA}">L\'effacement <strong>{int(id_effacement)}</strong> (org '
        f'{int(org_id)}) a échoué {int(essais)} fois : plus aucun passage ne le reprend. '
        f'Dernière erreur : <code>{_email._esc(erreur)}</code>.</p>'
        f'<p style="{_charte.PARA}">{fait}</p>'
        f'<p style="{_charte.PARA}">Lire <code>last_error</code> et <code>receipt</code> dans '
        f'<code>org_erasures</code>, corriger la cause, puis remettre la demande en file '
        f'(<code>docs/effacement-d-org.md</code>).</p>')
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader="un effacement attend un opérateur",
        mention=_charte.mention_transactionnelle(m, None), locale="fr"))


#: Le changement de double authentification, lu par une personne (événement Logto, ou
#: la remise à zéro par un opérateur, `alerte_facteurs_admin.REMISE_A_ZERO`).
_CHANGEMENTS_FACTEURS = {
    "User.Data.Updated": ("un facteur ajouté, retiré ou régénéré depuis les réglages du compte",
                          "a factor added, removed or regenerated from the account settings"),
    "PostSignIn": ("un facteur enrôlé pendant une connexion",
                   "a factor enrolled during a sign-in"),
    "PostRegister": ("un facteur enrôlé à l'inscription", "a factor enrolled at sign-up"),
    "reset_mfa": ("tous les facteurs remis à zéro par un administrateur de la plateforme",
                  "all factors reset by a platform administrator"),
}


def send_admin_facteurs_email(to: str, *, compte: str, role: str, changement: str,
                              quand: str, titulaire: bool,
                              locale: str | None = None) -> bool:
    """L'alerte d'un changement de double authentification sur un compte d'administration
    de la plateforme (`auth.alerte_facteurs_admin`). Au TITULAIRE (`titulaire`) : « si ce
    n'est pas vous » ; aux autres admins : le geste à faire si le titulaire ne le
    reconnaît pas. Quel compte, quel changement, quand — ni facteur, ni secret."""
    m = _charte.marque(None)
    # La langue du titulaire ; le courriel d'équipe est en français, comme les autres.
    en = titulaire and locale == "en"
    fr_txt, en_txt = _CHANGEMENTS_FACTEURS.get(changement, (changement, changement))
    quoi = _email._esc(en_txt if en else fr_txt)
    qui = _email._esc(compte)
    date = _email._esc(quand)
    if titulaire and en:
        subject = "two-step verification changed on your administrator account"
        contenu = (
            f'<p style="{_charte.PARA}">the two-step verification of your platform '
            f"administrator account <strong>{qui}</strong> ({_email._esc(role)}) changed: "
            f"{quoi}, on {date} (UTC). All your sessions and API tokens were closed.</p>"
            f'<p style="{_charte.PARA}">if this was not you, reply to this message or warn '
            "another platform administrator right away: someone else may have access to "
            "your account.</p>")
    elif titulaire:
        subject = "double authentification changée sur votre compte administrateur"
        contenu = (
            f'<p style="{_charte.PARA}">la double authentification de votre compte '
            f"administrateur de la plateforme <strong>{qui}</strong> ({_email._esc(role)}) "
            f"a changé : {quoi}, le {date} (UTC). Toutes vos sessions et vos jetons d'API "
            "ont été fermés.</p>"
            f'<p style="{_charte.PARA}">si ce n\'est pas vous, répondez à ce message ou '
            "prévenez sans attendre un autre administrateur de la plateforme : quelqu'un "
            "d'autre a peut-être accès à votre compte.</p>")
    else:
        subject = f"[équipe] double authentification changée : {compte}"
        contenu = (
            f'<p style="{_charte.PARA}">la double authentification du compte administrateur '
            f"<strong>{qui}</strong> ({_email._esc(role)}) a changé : {quoi}, le {date} "
            "(UTC). Le titulaire a reçu le même avis.</p>"
            f'<p style="{_charte.PARA}">s\'il ne reconnaît pas ce geste : retirer son rôle '
            "(<code>oto_admin_user op=set_role</code>), puis remettre ses facteurs à zéro "
            "avec lui.</p>")
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=subject,
        mention=_charte.mention_transactionnelle(m, "en" if en else None),
        locale="en" if en else "fr"))


def send_admin_adresse_email(to: str, *, ancienne: str, nouvelle: str, role: str,
                             quand: str, titulaire: bool,
                             locale: str | None = None) -> bool:
    """L'alerte d'une adresse remplacée sur un compte d'administration de la plateforme
    (`auth.alerte_adresse_admin`). À l'ANCIENNE adresse (`titulaire`) : « si ce n'est pas
    vous », sans la nouvelle ; aux autres admins : les deux adresses et le geste à faire."""
    m = _charte.marque(None)
    en = titulaire and locale == "en"
    avant, apres = _email._esc(ancienne), _email._esc(nouvelle)
    date, rang = _email._esc(quand), _email._esc(role)
    if titulaire and en:
        subject = "e-mail address changed on your administrator account"
        contenu = (
            f'<p style="{_charte.PARA}">the e-mail address of your platform administrator '
            f"account ({rang}) is no longer <strong>{avant}</strong>: it was replaced on "
            f"{date} (UTC). Messages about this account now go to the new address.</p>"
            f'<p style="{_charte.PARA}">if this was not you, reply to this message or warn '
            "another platform administrator right away.</p>")
    elif titulaire:
        subject = "adresse changée sur votre compte administrateur"
        contenu = (
            f'<p style="{_charte.PARA}">l\'adresse de votre compte administrateur de la '
            f"plateforme ({rang}) n'est plus <strong>{avant}</strong> : elle a été remplacée "
            f"le {date} (UTC). Les messages de ce compte partent désormais à la nouvelle "
            "adresse.</p>"
            f'<p style="{_charte.PARA}">si ce n\'est pas vous, répondez à ce message ou '
            "prévenez sans attendre un autre administrateur de la plateforme.</p>")
    else:
        subject = f"[équipe] adresse changée : {ancienne}"
        contenu = (
            f'<p style="{_charte.PARA}">l\'adresse du compte administrateur '
            f"<strong>{avant}</strong> ({rang}) a été remplacée par <strong>{apres}</strong>, "
            f"le {date} (UTC). L'ancienne adresse a reçu un avis.</p>"
            f'<p style="{_charte.PARA}">si le titulaire ne reconnaît pas ce geste : retirer '
            "son rôle (<code>oto_admin_user op=set_role</code>), puis rétablir son adresse "
            "avec lui.</p>")
    return _envoyer(m, to, subject, _charte.page(
        m, contenu, preheader=subject,
        mention=_charte.mention_transactionnelle(m, "en" if en else None),
        locale="en" if en else "fr"))
