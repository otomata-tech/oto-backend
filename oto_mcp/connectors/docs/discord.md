## prerequisite — your own discord bot

Discord has no shared oto bot: your organization creates its own, once, in about five minutes. You need to be allowed to add a bot to your server (the **Manage Server** permission).

1. go to the [Discord developer portal](https://discord.com/developers/applications) → **New Application**, name it (for example "Reports")
2. open **Bot** → **Reset Token** → copy the **bot token** and paste it into oto. It is shown once; resetting it again revokes the old one (the connector then answers 401)
3. open **OAuth2** → **URL Generator**: tick the scope **bot**, then the permissions **View Channels** and **Send Messages**; open the generated URL and add the bot to your server
4. in a private channel, also give the bot's role access to the channel (channel settings → Permissions)

- the token acts as the bot only: it posts where the bot's roles allow it, and cannot be narrowed further
- the "test connection" button reads the bot's identity: no side effect
- the **Message Content** intent is not needed: the bot never reads messages

## usage — find a channel, post to it

`discord` reads (the bot, its servers, their channels), `discord_act` posts; each call names its function in `op`.

- "which servers is the bot in" → `discord(op="list_servers")`: each server's `id` is its `guild_id`
- "find the channel #reports" → `discord(op="list_channels", guild_id=…)`: post to a text channel (`type` 0) or an announcement channel (`type` 5) by its `id`
- "post today's summary in #reports" → `discord_act(op="post_message", channel_id=…, content="…")`
- "answer under that message" → `discord_act(op="post_message", channel_id=…, content="…", reply_to=<message id>)`; a thread is a channel: post to it by its own id

## note — what a post does

- ⚠️ **a message is seen at once** by every member who can read the channel
- **mentions never ping**: `@everyone`, `@here`, roles and people show as text, no notification goes out
- a message is **2,000 characters** at most: split a longer text into several posts
- 403 means the bot cannot see the channel or may not post in it: a server admin fixes the bot's role on that channel
- not served: reading messages, reactions, editing or deleting a message, embeds and files, direct messages to a person, webhooks
