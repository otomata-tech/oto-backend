## prerequisite — an ElevenLabs API key

create a key in ElevenLabs (Developers → API Keys → *Create key*) and paste it into oto. Reference: [ElevenLabs authentication](https://elevenlabs.io/docs/api-reference/authentication).
- a key can be **restricted** when it is created: the generations need *Text to Speech*, *Music* and *Sound Effects*; the reads need *User* read (the credits), *Voices* read and *Models* read. A missing permission is named in the refusal
- a key can carry its own **credit limit** in ElevenLabs: a good way to give a teammate or an agent a budget
- your own key first: every generation then spends **your** ElevenLabs credits; each organization or person sets its own key
- the **shared key**, when oto grants it to your org, covers speech (`create_speech`) only, unless the instance opens more (its `platform.ops` setting, e.g. `elevenlabs_act:create_speech,elevenlabs_act:create_transcript`); transcription, music, sound effects and voice design otherwise need your own key. Each spoken call counts the ElevenLabs credits it spent (half a credit per character on the flash and turbo models, one otherwise). The voice and model reads are free on it; the balance (`get_subscription`) is not served on it — it is the instance's
- granting the shared key (`oto_admin_key_grant op=grant`) **requires** a `daily_quota` > 0, counted in **ElevenLabs credits** per day (absent or 0, which would be unlimited, is refused with `grant_quota_required`); the gestures that carry no quota (platform access, option gift) are refused for this connector

## usage — a voice, a track, a sound

- "how many credits are left?" → `elevenlabs(op="get_subscription")`: `character_count` used against `character_limit`, and when it resets
- "which voices can I use?" → `elevenlabs(op="list_voices", search="warm")`; one voice's details → `op="get_voice", voice_id=…`
- "read this line" → `elevenlabs_act(op="create_speech", voice_id=…, text="…")`; add `timestamps=true` for each word's start and end (captions, cutting a video on a word)
- "what is said in this recording" → `elevenlabs_act(op="create_transcript", source={…}, audio_seconds=…)`; billed per second of audio (~330 credits a minute); on the shared key, when the instance serves it, `audio_seconds` is required and a call takes at most 300 seconds and 1 MB of audio
- a script read line by line sounds continuous when each call passes the neighbouring lines as `previous_text` and `next_text`
- "a 45-second track" → `elevenlabs_act(op="create_music", prompt="…", music_length_ms=45000)`, or a `composition_plan` that sets each section's length and styles, including what must NOT happen (`negative_global_styles`)
- "a soft click" → `elevenlabs_act(op="create_sound", text="…", duration_seconds=1)`
- "find a narrator's voice" → `elevenlabs_act(op="create_voice_design", voice_description="…", text="…")`: three previews to listen to

## note — what can mislead

- ⚠️ the audio is a **download link that expires** (`expires_in`, one hour by default; the file is deleted after a day): download it right away, never store the link
- every `elevenlabs_act` call spends credits and is **never retried** automatically: a replay bills twice
- at most **2 generations at a time** per organization, and a few on the whole server (`generation_busy`, refused before anything is spent): run them one after the other, and retry in a moment
- on the **shared key**, an audio too large to be served once generated answers `error: audio_too_large` with the `credits` counted on the quota: ElevenLabs billed it — do not retry it unchanged
- on the **shared key**, `text` is at most **5,000 characters** per call (`text_too_long`, refused before anything is spent): cut a longer script into lines, read one call each, or use your own key, which lifts this limit
- on the **shared key**, a transcription's length is **declared** (`audio_seconds`, refused when absent: `audio_seconds_required`), not measured: the quota is checked against it, and the call bills at least where the last word ends. What bounds an understated length is the size: at most **1 MB** of audio per call (`audio_too_large`, refused before anything is spent) — a few minutes of compressed speech at worst. Your own key lifts both rules
- an empty account answers like a refused key on ElevenLabs' side (401); the connector tells the two apart and says which
- `seed` makes a take reproducible as far as the model allows, not exactly
- a voice design preview is **not** a voice of the account: saving it takes a voice slot, in ElevenLabs
- some output formats (`mp3_44100_192`, `pcm_44100`) and some voices are paid plans only (403)
