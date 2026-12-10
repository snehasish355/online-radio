# Online radio

> ## ⚠️ Personal use and testing only. Not for public use.
>
> This is a private tool for **one person's own listening on their home network**. It is **not** a public radio
> service and must **not** be put on the public internet or shared with others.
>
> - The streams, station names and logos belong to their owners (All India Radio / Akashvani, Zeno.FM and its
>   station owners, radioindia.in and others). **Nothing here is owned, licensed or distributed by this project**,
>   and it is **not affiliated with or endorsed by** any of them.
> - It does not record, store or rebroadcast any audio. Your own browser plays the streams.
> - You are responsible for checking that you may listen to each stream, especially those you add yourself.
> - Provided "as is", with no warranty and no liability. This is not legal advice.
>
> Read the full [Terms of use](TERMS.md) before using or running it.

A self-hosted radio player for home use. It plays **All India Radio (Akashvani)** and **your own stations**.
Dark glass look, works on phone and desktop, installable as an app (PWA).

- Reads the Akashvani station list and stream links from the official page, so no links are copied by hand.
- West Bengal is selected by default; filter by state and language; search; favourites; last played station.
- **My Stations**: add, edit and delete your own MP3/AAC/HLS streams, with a Test button. They are saved on the
  server, so your phone and PC share one list. Export and import as a backup.
- **Now playing:** for My Stations on `stream.zeno.fm`, the player shows the current song (and on the lock screen).
  The browser reads it straight from Zeno's public metadata feed (`api.zeno.fm`); nothing goes through this server.
  A station that sends no title just shows "Playing".
- Mini player: play/pause, previous/next, mute, volume down/up and slider, LIVE badge, sleep timer, lock-screen
  controls (Media Session).
- Small: Python standard library server plus `requests`; about 40-60 MB of RAM.

## Run it on your PC

```
run.bat                      # Windows: creates .venv on the first run, then serves http://localhost:9082
```

Or by hand:

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
set RADIO_DATA=.localdata & set RADIO_PORT=9082
.venv\Scripts\python -m app.server
```

Or with Docker: `docker compose up -d --build`, then open http://localhost:9082.

Keys: **Space** play/pause, **M** mute, **Up/Down** volume, **Left/Right** previous/next.

## Settings

Environment variables, all optional (see [.env.example](.env.example)):

| Variable | Default | Meaning |
|---|---|---|
| `RADIO_SOURCE_URL` | `https://akashvani.gov.in/radio/live.php` | The page the station list is read from |
| `RADIO_DATA` | `data` (`/data` in the container) | Cached list and My Stations |
| `RADIO_PORT` / `RADIO_HOST` | `8000` / `0.0.0.0` | Where it listens |
| `RADIO_REFRESH_HOURS` | `6` | Hours between automatic refreshes |
| `RADIO_MIN_RATIO` | `70` | A new list smaller than this percent of the old one is rejected |
| `TLS_CERT`, `TLS_KEY` | empty | HTTPS certificate and key (file names in the data folder) |

## How it works

**Akashvani list.** The server downloads the page (certificate checking always on) and reads it as text. It
never runs the page's JavaScript. It joins the visible list (`li.selectchannel` with name, state, language,
logo) to the `channels` script data (stream link) by station ID. Links commented out in the script are ignored.

**Keeping a good list.** The list is cached in `stations.json` in the data folder and refreshed every 6 hours,
or with the refresh button. If the download fails, the page cannot be read, or the new list is much smaller
(under 70% of the old one), the old list stays and the app shows a warning with the time of the last good update.

**When a station will not play.** The app asks the server for one fresh list and retries with the new link. The
server allows one such refresh per 10 minutes in total, and the manual button once per 30 seconds, so a dead
station can never hammer the site.

**Two sources per station.** Most stations have two links for the same programme: one in the Akashvani app's
channel list (`app/apk_channels.csv`, bundled, on `*.bitgravity.com`) and one on the website. The app's link is
tried first. If it does not start, or the player buffers for 8 seconds, the player moves to the website's link,
and back again if that one stalls too (not more often than every 15 seconds). Stations are paired by name and
state; about 250 of 277 pair up, the rest play from the website link only. The file is not updated by the
refresh; replace it (same columns: `id,title,location,state,language,link`) and rebuild to change it.

**Station pictures.** `static/tiles/` holds a picture drawn for this app for each station (they are not the
official AIR logos). They are matched by name; a station without one keeps the website's logo. To change a picture, replace its `.webp` file (512x512) and rebuild.

**Stream proxy.** The Akashvani stream hosts send no CORS headers, so browsers cannot read their playlists
directly. The app therefore relays them at `/hls/<host>/<path>`. It is not an open proxy: https only, GET only,
only hosts that appear in the current list (the website's, and the two hosts of the app list). A listed host may hand a stream off to a CDN: redirects are followed
(3 hops at most, https only) and the target host is remembered for an hour. Every host must resolve to a public
address, and certificates are verified. The addresses the browser sees are these local paths; the real
links never leave the server.

**My Stations.** Stored in `my_stations.json` in the data folder. The three starting stations are added once, on
the first run; they do not come back if you delete them. The Akashvani refresh never touches this file. These
streams are **not** proxied: the browser plays them straight from the address you gave (http or https only).
That is why some fail with a reason shown in the player: an `http://` address on an `https://` page is blocked
by the browser (mixed content), and an HLS stream whose server sends no CORS header cannot be read by a browser.
Plain MP3/AAC addresses do not have the CORS limit.

**Security.** No login: it is meant for your home network. Writes need a custom header, so other websites cannot
trigger them. The page runs under a strict Content Security Policy: no inline code, and station text is only
ever set as text.

## Dashboard: show what is playing (Homarr)

While a station plays, the page reports the station and song to the server every 20 seconds. The server answers a
small, read-only part of the Subsonic API, so a **Navidrome** integration can show it.

In Homarr, add a Navidrome integration with the address `http://<nas-ip>:9082`. Any user name and password will do:
they are ignored and are not written to the log.

| Call | Answer |
|---|---|
| `GET /rest/getNowPlaying.view` | One entry per player: `title` (song, or station if no song), `artist` (station), `album` "Radio", `username` "radio", `playerName` |
| `GET /rest/ping.view`, `getArtists.view`, `getAlbumList2.view` | Status `ok` and version `1.16.1` only |

This is not a music server: there is nothing to browse or play through these calls. The entries live in memory only,
disappear 60 seconds after the last report (at once on stop or error), and at most 20 players are kept.
Anyone who can open the app can read them. Each tab is its own player. Closing a tab removes its entry; after a reload the old one can stay for up to 60 seconds.

### Custom widget with the station logo

To have Claude set it up with you, paste the prompt in [HOMARR-WIDGET-PROMPT.md](HOMARR-WIDGET-PROMPT.md).

A Homarr custom widget can read `http://<nas-ip>:9082/api/now-playing`:

```json
{"count": 1, "players": [{"station": "Red FM", "song": "", "logo": "https://...", "player": "player-ad19", "state": "playing"}]}
```

`state` is `playing`, `muted` (playing with the sound off) or `paused`. A paused player stays listed while its page is
open. In the Subsonic list the title ends with "(muted)" or "(paused)". A widget should loop over all of `players`, one per tab, browser or device.
`song` and `logo` can be empty. `logo` is only ever an `http` or `https` address (up to 2000 characters), and it
points at the station owner's server, so whatever shows it loads it from there. Entries expire after 60 seconds,
the same as above. `player` is a short name; the full player ID is never given out.

## API

| Call | What |
|---|---|
| `GET /api/stations` | Akashvani stations and `meta` (counts, last update, `warning`) |
| `POST /api/refresh` | Refresh now (`?reason=playfail` is used by the player) |
| `GET /api/health` | Status for monitoring; the container health check only tests that the port answers |
| `GET /api/my`, `POST /api/my`, `PUT /api/my/<id>`, `DELETE /api/my/<id>` | My Stations |
| `GET /api/my/export`, `POST /api/my/import[?mode=replace]` | Backup file |
| `POST /api/now-playing` | The page reports `{playerId, station, song, logo, paused, muted}`, or `{playerId, stopped: true}` |
| `GET /api/now-playing` | `{"count": n, "players": [{"station", "song", "logo", "player", "state"}]}` |

POST, PUT and DELETE need the header `X-Radio: 1`.

## Tests

```
.venv\Scripts\python -m unittest discover -s tests -t .
```

Parser tests use `tests/fixtures/sample_live.html`, a small excerpt of the real page, and cover missing or changed
layouts. If you save the whole page as `tests/fixtures/live_full.html` (git-ignored, it is large), one more test
checks it for about 277 stations and 11 in West Bengal.

## Deploy on TrueNAS

See [deploy/DEPLOY-TRUENAS.md](deploy/DEPLOY-TRUENAS.md): build the image, load it, paste
[deploy/truenas-app.yaml](deploy/truenas-app.yaml) (port 9082, memory limit 192 MB, data folder mounted).

## Backup

**My Stations > Export** saves `my-stations.json`; **Import** restores it. The data folder holds the same
data, so a snapshot of that dataset also works.

## Troubleshooting

| You see | Cause and fix |
|---|---|
| Yellow banner "could not be downloaded" | No internet or DNS from the app, or the site is down. The last good list stays. Try **Refresh now** later. |
| Red banner "could not be read" | The site changed its layout. The old list keeps working; the parser needs an update (add the new page to `tests/fixtures` first). |
| Stations say "stream host ... could not be found" or "not a public address" | A DNS filter such as Pi-hole or AdGuard blocks the host (often `radio.wavespb.com`). Allow the domain. |
| A station says "Station not responding" | The stream is down right now. The app already tried one fresh list. Press Retry later. |
| My Station: "address starts with http://" | You opened the app over https. Use the https form of the stream address. |
| My Station (HLS): "did not allow the browser" | The stream server sends no CORS header. Use a direct MP3/AAC address. |
| No volume slider on an iPhone | iOS does not let web pages set volume. Use the phone's volume buttons; mute still works. |
| Cannot install as an app | Needs `https://` (or localhost). See the HTTPS section of the deploy guide. |
| Zeno stations buffer a lot | Not DNS (1.1.1.1 gives the same addresses). Zeno's servers are far from India and can be slow to start (8-15 s) and below real time. Try another time of day, or another network. |
| Port 9082 in use | Set `RADIO_PORT` (local) or change the left side of `9082:8000` (Docker/NAS). |
| Log: `CANNOT USE THE DATA FOLDER` | The user running the app (568 on TrueNAS) cannot write to the data folder. |

## Terms

Personal use and testing only; not for public listening or redistribution. Full text: [TERMS.md](TERMS.md).
Do not expose the app to the internet (no port forwarding or public tunnel). Keep it on your home network.

## Layout

| Path | Contents |
|---|---|
| `app/parser.py` | Reads the Akashvani page (no script execution) |
| `app/service.py` | Cache, refresh rules, throttling, warnings |
| `app/apk.py`, `app/apk_channels.csv` | The app's channel list: the second source of each station |
| `app/mystations.py` | My Stations storage, validation, import/export |
| `app/proxy.py` | Restricted stream relay for Akashvani streams |
| `app/server.py`, `app/config.py` | HTTP server and settings |
| `static/` | Web app, service worker, manifest, icons, `vendor/hls.min.js` (hls.js 1.7.4, Apache-2.0) |
| `app/tiles.py`, `static/tiles/` | Station pictures |
| `tests/` | Offline tests |
| `deploy/`, `Dockerfile`, `docker-compose.yml` | Container and TrueNAS install |
| `tools/make_icons.py` | Draws the PNG icons |
