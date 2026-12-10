## prerequisite — Google Drive authorized on your Google account

Google Slides has no consent of its own: it uses the one you gave the **Google Drive** card (scope `drive`, which the Slides API accepts for reading and editing). an account that authorized Drive serves it at once, nothing more to connect; this card's **connect** opens Drive's consent. an organization or team that disables Google Drive disables Google Slides too.
- several Google accounts: the call names one with `account=<email>` (or `_account=<email>`, the same choice), otherwise the project's, otherwise the default; an account that has not authorized Google Drive is refused, naming the Drive card
- the Google Slides API must be enabled in the platform's Google Cloud project; until then Google refuses every call (403)

## setup — access level: full by default, read to forbid edits

an org admin sets it under this card's own name: `oto_connector_access_level(op='set', scope='org', org_id=…, name='google_slides', level='read'|'full')`. at `read`, only `get_presentation` is served; every edit is refused before anything is sent.

## usage — read a presentation, then edit it in place

- "what does this deck say?" → `google_slides(op="get_presentation", presentation_id=…)`: the title, the `revisionId`, each slide with its `objectId`, the text of its shapes, tables and speaker notes, and the layouts
- "fill the placeholders" → `google_slides_act(op="replace_all_text", …)`, no index needed; `pageObjectIds` limits it to some slides
- "add a line to the title of slide 3" → `google_slides_act(op="insert_text", presentation_id=…, requests=[{"insertText": {"objectId": "<shape id>", "text": "…", "insertionIndex": 0}}])`
- "rewrite this text box" → `google_slides_act(op="delete_text", …)` with `textRange: {"type": "ALL"}`, confirmed, then `insert_text` at index 0: two calls
- "add a slide after the intro", "duplicate slide 4" → `google_slides_act(op="add_slide" | "duplicate_slide", …)`; the reply gives the new `objectId`, read the deck again for the ids of its shapes
- "delete the last two slides" → `google_slides_act(op="delete_object", …)`, confirmed
- the comments of a presentation are Drive's: `google_drive(op="list_comments", file_id=<the presentation id>)` and `google_drive_act(op="reply_comment", …)`

## note — ids, indices and PowerPoint files

- every edit shifts the indices after it in its shape: give several edits from the highest index to the lowest, and read the presentation again before another call; `required_revision_id` refuses the call if the presentation changed since
- an image, a line, a video or a chart comes back with its `objectId` only: its address is never read
- a PowerPoint file (`.pptx`) stored in Drive is not a Google Slides presentation: Google refuses it (`invalid_request`). Convert it first (a new file, a new id)
