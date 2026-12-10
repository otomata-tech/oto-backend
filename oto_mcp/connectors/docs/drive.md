## prerequisite — authorize Google Drive on your Google account

from this card, click **connect**: Google asks you to authorize **Google Drive only** (scope `drive`) on the account you choose. the Google account itself (address, token) is carried by the **Google Account** connector — one account can authorize several services, one service at a time, without reauthorizing the others.
- several Google accounts: each tool acts on the one the call names with `_account=<email>` (the tools' `account=<email>` is the same choice — two different addresses are refused), otherwise the one the project pins, otherwise the default; an unknown address is refused, never replaced by another, and the response names the account that served (`_account`); `google_accounts` tells which ones have authorized Google Drive
- an account that has not authorized Google Drive is refused by the tools, naming this card — come back here to authorize it

## usage — list, read, organize, share

`drive_file(op=list|get|download|move|delete…)`, `drive_access` and `drive_act` — under the chosen account. The **Google Docs** card (edit a Doc in place), the **Google Slides** card (edit a presentation in place) and the **Google Drive comments** card (read and answer the comments of a file) use this same authorization: nothing more to connect.
- "list the files modified this week in the `clients` folder"
- "read this `.xlsx` from my Drive, `quotes` tab" — a spreadsheet comes back as CSV per sheet, bounded; `sheet` picks the tab, `max_rows` the bound
- "put the .xlsx this service produces into my `suivi` folder as a Google Sheet" — `drive_file(op=upload, source={"kind": "api", "path": "/export.xlsx"}, parent_folder_id=…, convert=true)`: oto fetches the file itself, the formatting is kept
- "share this folder read-only with jane@…"
- "export this Google Sheet as `.xlsx` to send it" — `drive_file(op=export, format=xlsx)` keeps every tab and returns a signed URL to the file ; `csv` exports the first tab only, inline
- "take our Slides deck as a template and build a new one in the same design" — `drive_file(op=export, format=pptx)` returns a signed URL to the deck as a `.pptx` (`docx` does the same for a Doc) ; the new file goes back with `op=upload, convert=true`
- "I edited this .docx, put it back in place without changing its link" — `drive_act(op=replace_content, file_id=…, source={"kind": "project_file", …})`: a new version of the same file, same id, name and sharing, and the replaced version is kept with no time limit ; it first describes the file it would replace, its owners and who it is shared with (`dry_run=true` by default), `dry_run=false` replaces ; a Google Doc or Sheet is refused (edit it with the Docs or Sheets tools)
