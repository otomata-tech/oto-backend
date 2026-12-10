## prerequisite — Google Drive authorized on your Google account

Google Docs has no consent of its own: it uses the one you gave the **Google Drive** card (scope `drive`, which the Docs API accepts for reading and editing). an account that authorized Drive serves it at once, nothing more to connect; this card's **connect** opens Drive's consent. an organization or team that disables Google Drive disables Google Docs too.
- several Google accounts: the call names one with `account=<email>` (or `_account=<email>`, the same choice), otherwise the project's, otherwise the default; an account that has not authorized Google Drive is refused, naming the Drive card
- the Google Docs API must be enabled in the platform's Google Cloud project; until then Google refuses every call (403)

## setup — access level: full by default, read to forbid edits

an org admin sets it under this card's own name: `oto_connector_access_level(op='set', scope='org', org_id=…, name='google_docs', level='read'|'full')`. at `read`, only `get_document` is served; every edit is refused before anything is sent.

## usage — read a document, then edit it in place

- "what does this doc say?" → `google_docs(op="get_document", document_id=…)`: the title, the `revisionId`, and each paragraph with its `startIndex` and `endIndex`
- "add the next steps at the end" → `google_docs_act(op="insert_text", document_id=…, requests=[{"insertText": {"text": "…", "endOfSegmentLocation": {}}}])`
- "fill the placeholders" → `google_docs_act(op="replace_all_text", …)`, no index needed
- "insert our logo at the top" → `google_docs_act(op="insert_inline_image", …)`, from a public image address
- "delete this paragraph" → `google_docs_act(op="delete_range", …)`, indices read from `get_document`
- the comments of a document are Drive's: `google_drive(op="list_comments", file_id=<the document id>)` and `google_drive_act(op="reply_comment", …)`

## note — indices and Word files

- every edit shifts the indices after it: give several edits from the highest index to the lowest, and read the document again before another call; `required_revision_id` refuses the call if the document changed since
- a Word file (`.docx`) stored in Drive is not a Google Doc: refused as `office_file_not_supported`. Convert it (a new file, a new id), or edit the `.docx` and put it back with `drive_act(op="replace_content")`, which keeps its id
