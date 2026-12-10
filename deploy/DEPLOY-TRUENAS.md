# Online radio on TrueNAS 25.10: step by step

Build a Docker image on the PC, load it on the NAS, then install it with YAML.
Result: `http://<nas-ip>:9082`.

The paths below use a pool named `tank` and a share written as `<share>`. Use your own names, addresses
and time zone.

**Check the port first.** 9082 is free on the PC, but the NAS is a different machine. In **System > Shell**:
`sudo ss -ltn | grep ':9082 '` prints nothing when it is free. (DNS list manager uses 9081.) If it is taken,
use another number on the left side of `9082:8000` in the YAML, and in `x-portals`.

First build the image on the PC (Docker Desktop running), in the project folder:

```
docker build --platform linux/amd64 -t online-radio:1.9 .
docker save online-radio:1.9 -o online-radio-1.9.tar
```

## 1. Make the data folder

The folder is `/mnt/tank/apps/online-radio/data`. **Datasets** > select `tank/apps` > **Add Dataset** > name
`online-radio` > Save. Select it > **Add Dataset** > name `data` > Save.

Select `tank/apps/online-radio/data` > **Permissions** > **Edit**. Leave owner and group as `root` and keep only:

| Who | Permission |
|---|---|
| User `apps` | Modify (flags: File Inherit, Directory Inherit) |
| `owner@` | Full Control |
| `group@` | Modify |
| Group `builtin_administrators` | Full Control |

Tick *Apply permissions recursively* > **Save Access Control List**.

This folder holds **My Stations** (`my_stations.json`) and the cached Akashvani list (`stations.json`).
It is outside the image, so updating the app never touches it. Include it in your normal NAS backups.

## 2. Copy the image to the NAS

In Windows Explorer open `\\<nas>\<share>\online-radio` and drag in:

```
online-radio-1.9.tar
deploy\truenas-app.yaml
```

## 3. Load the image

**System > Shell** on the NAS:

```
sha256sum /mnt/tank/<share>/online-radio/online-radio-1.9.tar
sudo docker load -i /mnt/tank/<share>/online-radio/online-radio-1.9.tar
sudo docker images | grep online-radio
```

The first command must print the same value as `certutil -hashfile online-radio-1.9.tar SHA256` on the PC.
The last must show `online-radio   1.9`.

## 4. Install the app

**Apps > Discover Apps > Custom App** (top right) > **Install via YAML**.

- Name: `online-radio`
- Paste the contents of [`truenas-app.yaml`](truenas-app.yaml), adjust the data path, then **Save**.

Wait until the app shows **Running**. The YAML sets a 192 MB memory limit; the app normally uses 40-60 MB.

## 5. Check it works

1. Open `http://<nas-ip>:9082`. West Bengal stations should appear within a few seconds.
2. Play **Akashvani Kolkata Geetanjali**.
3. Open **My Stations**. The three starting stations should be there. Open the page on your phone: same list.
4. `http://<nas-ip>:9082/api/health` shows the station count and `"warning": null`.

## Settings

All are optional environment variables in the YAML (see [`../.env.example`](../.env.example)):

| Variable | Default | Meaning |
|---|---|---|
| `RADIO_SOURCE_URL` | `https://akashvani.gov.in/radio/live.php` | The page the station list is read from. Change it here if the site moves. |
| `RADIO_REFRESH_HOURS` | `6` | Hours between automatic refreshes |
| `RADIO_MIN_RATIO` | `70` | A new list smaller than this percent of the old one is rejected |
| `TLS_CERT`, `TLS_KEY` | empty | HTTPS (below) |

After changing the YAML, **Apps > online-radio > Edit** > Save restarts the app.

## HTTPS (needed to install the app on a phone)

Browsers install a web app (PWA) and run its offline helper only on `https://` addresses (or `localhost`).
Without HTTPS the radio still plays; you just cannot "install" it.

1. Make a certificate that lists the address you open (the NAS name or IP), with its private key. Put both
   files in the data folder, for example `web.crt` and `web.key`. Do not share the key.
2. In the YAML, remove the `#` before `TLS_CERT: web.crt` and `TLS_KEY: web.key`, and change `scheme: http`
   to `scheme: https` under `x-portals`.
3. Open `https://<nas-ip>:9082`. A certificate from your own authority is trusted only on devices where that
   authority is installed (your phone needs it too).

Your phone must also trust the certificate for audio to play without warnings. HTTPS also matters for
**My Stations**: a stream whose address starts with `http://` cannot play on an `https://` page
(browsers block it). Use the `https://` form of the address, or run the radio on plain HTTP.

## Safety

- There is no login. Anyone who can open the page can add or delete My Stations and press Refresh.
  Keep it on your home network. Do **not** forward port 9082 to the internet; away from home use Tailscale.
- The stream proxy only serves hosts that appear in the current Akashvani list. My Stations never go through
  the NAS: your browser plays them straight from their own server.

## Update to a new version

```
docker build --platform linux/amd64 -t online-radio:1.9 .
docker save online-radio:1.9 -o online-radio-1.9.tar
```

Repeat steps 2 and 3 with the new file, then **Apps > online-radio > Edit**, change the image to
`online-radio:1.10` and Save. Your data stays. To go back, put `1.8` in again.

## Backup and restore of My Stations

- In the app: **My Stations > Export** downloads `my-stations.json`. **Import** reads it back, either adding
  to the list or replacing it.
- The file `/mnt/tank/apps/online-radio/data/my_stations.json` is the same data; a NAS snapshot of the dataset
  covers it.

## If something is wrong

| You see | Cause and fix |
|---|---|
| Log says `CANNOT USE THE DATA FOLDER` | User `apps` (568) cannot write to the folder. Redo step 1, with *Apply permissions recursively* ticked. |
| Yellow warning "station page could not be downloaded" | The NAS cannot reach `akashvani.gov.in` (internet or DNS), or the site is down. The last good list stays in use. Click **Refresh now** later. |
| Red warning "could not be read" | The site changed its page layout. The last good list stays in use. The parser needs an update; the saved list keeps working. |
| Warning "new list is much smaller" | The site returned far fewer stations; it was ignored on purpose. |
| Some stations say "stream host ... could not be found" or "not a public address" | A DNS filter (Pi-hole, AdGuard) blocks the stream host, often `radio.wavespb.com`. Allow that domain on the NAS's DNS. |
| A My Station says the address starts with `http://` | The page is on `https://`. Use the `https://` address of the stream. |
| A My Station (HLS) says the server did not allow the browser | That server sends no CORS header, so a browser cannot read it. Only a direct MP3/AAC address will work for it. |
| "Install app" is missing on the phone | The page is not on `https://`. See HTTPS above. |
| Image not found | Step 3 was not done, or the tag differs from `docker images`. |
| Port already in use | Change `9082` in both places in the YAML. |
