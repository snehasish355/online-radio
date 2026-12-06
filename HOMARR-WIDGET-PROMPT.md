# Prompt: set up a Homarr widget for online-radio

Paste everything below the line into Claude. Replace `<RADIO_URL>` first with the address of your radio app,
for example `http://<nas-ip>:9082`.

---

Help me add a Homarr widget that shows what my self-hosted radio app is playing.

## The data

`GET <RADIO_URL>/api/now-playing` (app version 1.6 or later). No login, read-only, JSON:

```json
{
  "count": 2,
  "players": [
    {"station": "Red FM", "song": "A Song", "logo": "https://example.com/logo.png", "player": "player-ad19", "state": "playing"},
    {"station": "Akashvani Bangla", "song": "", "logo": "", "player": "player-5caf", "state": "paused"}
  ]
}
```

| Field | Meaning |
|---|---|
| `count` | Number of entries in `players`, paused ones included |
| `station` | Station name, always present |
| `song` | Current song title, often empty (only some stations send one) |
| `logo` | `http` or `https` image address, or empty |
| `player` | Short name of one browser tab; changes when the page is reloaded |
| `state` | `playing`, `muted` (playing with the sound off) or `paused` |

Nothing playing is `{"count": 0, "players": []}`. Entries expire 60 seconds after the page last reported. After a
reload, an old entry can remain for up to 60 seconds.

## What I want the widget to show

- **Every** entry in `players`, not only the first. Several people can listen at once.
- For each: the logo, the station name, the song if there is one, and a clear mark for playing, muted or paused.
- A placeholder icon when `logo` is empty or fails to load, and "Nothing playing" when `count` is 0.
- Automatic updates every 5 to 10 seconds, without reloading the Homarr page.
- It must fit a small tile and a dark theme.

## How to work

1. First ask for my Homarr version and a screenshot or the list of widget options I have. Check how the custom
   widget of **that version** is configured, from its documentation or source. Do not guess option names or
   template syntax.
2. Find out whether that widget fetches the address from the Homarr server or from my browser. The radio app sends
   no CORS headers, so a fetch from the browser on another origin will fail, and an `https` Homarr page cannot
   fetch an `http` address from the browser.
3. If Homarr runs in a container, the address must be reachable from that container. A `.local` name may not
   resolve there; use the IP address instead.
4. Treat `station`, `song` and `logo` as untrusted text from outside: show them as text, never as HTML or code.
5. Give me the exact values to enter, step by step, then tell me how to test it: play three stations in three tabs,
   pause one, mute one, and check that all three appear with the right state.
6. Tell me plainly what you could not verify.

## Limits

- Do not change the radio app, expose it to the internet, or add port forwarding. It is for my home network only.
- Do not ask for or use passwords or API keys: this address needs none.
- If a custom widget cannot do this in my version, say so. The fallback is Homarr's **Navidrome** integration
  pointed at `<RADIO_URL>` with any user name and password. It lists every player and adds "(paused)" or
  "(muted)" after the title, but shows no station logo.
