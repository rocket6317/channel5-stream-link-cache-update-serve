# Channel 5 on-demand playback metadata

This service serves Channel 5 playback metadata to a Widevine-capable player.
It keeps the legacy playlist and metadata endpoints. A request for metadata
checks the saved session and renews it when needed. The player handles the
Widevine licence exchange and media playback.

The previous scheduled-renewal implementation is preserved at
[the legacy-scheduled tag](https://github.com/rocket6317/channel5-stream-link-cache-update-serve/tree/legacy-scheduled).

## Run locally

```sh
cp .env.example .env
docker compose up -d --build
```

The service binds to localhost by default. Set `CHANNEL5_HOST_BIND` and
`CHANNEL5_PUBLIC_URL` in your local `.env` if the player is another device
on your trusted LAN. Set `CHANNEL5_METADATA_URL` if the playlist should
advertise an existing alias for the metadata endpoint. Keep the endpoint
on a trusted network because the metadata includes short-lived signed URLs.

Load `http://localhost:1996/playlist.m3u` in a compatible local player,
or add the following entry to an existing playlist with your own reachable
metadata URL.

```m3u
#EXTINF:-1 tvg-id="5.uk",Channel 5
#EXTATTRFROMURL:http://localhost:1996/attributes.m3u
http://localhost:1996/attributes.m3u
```

## Renewal and status

- `/attributes.m3u` checks freshness when requested. Renewal uses the
  six-hour age threshold, the one-hour licence expiry threshold, and a
  fresh capture when an upstream manifest returns 404 or 410.
- `/playlist.m3u` serves the saved entry URL. Compose uses it to check that
  the server is ready without triggering renewal.
- `/health` reports whether usable metadata is stored and gives its age
  and expiry. Reading it does not trigger renewal. Until the first successful
  metadata request, it can return HTTP 503 while the server is ready.
- The named volume stores metadata across restarts. Keep it and the local
  `.env` private.

For an existing deployment, preserve the metadata URL and state volume when
switching to this version. Run one version at a time on the same LAN address
and port. The legacy tag remains available if you need to restore scheduled
renewal.

Run the local fixture tests with `python -m unittest discover` after
installing `requirements.txt`.
