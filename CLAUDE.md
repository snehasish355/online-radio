# Online radio

Self-hosted radio player (Akashvani + My Stations) for the user's TrueNAS. See [README.md](README.md).

## Commands

On Windows use `.venv\Scripts\python.exe`.

```
python -m unittest discover -s tests -t .
run.bat                                  # http://localhost:9082, data in .localdata
python tools/make_icons.py               # redraw the PNG icons
```

## Rules

- Never run, eval or execute script text from the Akashvani page. Parse it as text only (`app/parser.py`).
- Never turn off certificate verification. The health check only does a TCP connect, so it needs none.
- The stream proxy serves only hosts in the current Akashvani list and the two bitgravity hosts of `app/apk_channels.csv` (the app's list, tried first; the website's link is the fallback). My Stations never use it.
- Page code must work under the CSP: no inline scripts or styles; set station text with `textContent`.
- Add or update a test with each behaviour change. Keep the sample in `tests/fixtures/sample_live.html` small;
  the full page copy `live_full.html` is git-ignored.
- Never commit `.env`, saved data (`data/`, `.localdata/`, `my_stations.json`, `stations.json`), keys, or image `.tar` files.
- Commit and push only when asked. Deploy to the NAS only when asked.
- Do not change `D:\Workspace\Gitclone\dns-list-manager`, and never read its `.env`.
- Python 3.9+ compatible code; `requests` is the only dependency.

## Releasing

`docker build --platform linux/amd64 -t online-radio:<n> .`, `docker save`, load on the NAS, change the image tag
in the app's YAML. Static files are inside the image, so page changes also need a new version.
