# Online radio as a container (built for TrueNAS SCALE Apps, works on any Docker host).
#
#   docker build --platform linux/amd64 -t online-radio:1.0 .
#
# The cached station list and My Stations live in /data. Mount a folder there. See deploy/DEPLOY-TRUENAS.md.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    RADIO_DATA=/data \
    RADIO_HOST=0.0.0.0 \
    RADIO_PORT=8000 \
    TZ=Etc/UTC

# uid 568 is the "apps" user of TrueNAS, so a dataset owned by "apps" is writable without extra setup.
RUN useradd --uid 568 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir /data \
 && chown 568:568 /data

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static

USER 568
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=6s --start-period=10s --retries=3 \
  CMD python -m app.server --health || exit 1

CMD ["python", "-m", "app.server"]
