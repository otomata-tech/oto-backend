## prerequisite — Google Drive authorized on your Google account

the comments use the consent you gave the **Google Drive** card (scope `drive`): an account that authorized Drive serves them at once, nothing more to connect; this card's **connect** opens Drive's consent. an organization or team that disables Google Drive disables them too.
- several Google accounts: the call names one with `account=<email>` (or `_account=<email>`, the same choice), otherwise the project's, otherwise the default; an account that has not authorized Google Drive is refused, naming the Drive card

## setup — access level: full by default, read to forbid replies

an org admin sets it under this card's own name: `oto_connector_access_level(op='set', scope='org', org_id=…, name='google_drive', level='read'|'full')`. at `read`, comments are read and every reply is refused before anything is sent.

## usage — read the comments of a file and answer them

- "what are the open remarks on this doc?" → `google_drive(op="list_comments", file_id=…)`: each comment with its author's name, its anchor (the text it was made on), whether it is resolved, and its replies
- "answer this comment and close it" → `google_drive_act(op="reply_comment", file_id=…, comment_id=…, content="…", action="resolve")`: Google notifies the author of the comment, and the reply is visible to everyone who can see the file
- the files themselves (list, read, move, share, replace a content) are `drive_file`, `drive_access` and `drive_act`
