# Plainconvert

A file converter for the web without ads, accounts or trackers. Files are processed on your own server and
deleted right after the conversion.

| | From | To | Options |
|---|---|---|---|
| **Images** | JPG, PNG, WebP, AVIF, HEIC, GIF, TIFF, BMP, ICO, SVG | JPG, PNG, WebP, AVIF, GIF, TIFF, BMP, ICO, PDF | dimensions, crop, **maximum file size**, quality, rotation, metadata |
| **Audio** | MP3, M4A, AAC, OGG, Opus, FLAC, WAV, WMA, AIFF, AMR, any video | MP3, M4A, AAC, OGG, Opus, FLAC, WAV | bitrate, sample rate, channels, trim, loudness |
| **Video** | MP4, MOV, MKV, WebM, AVI, WMV, FLV, MPG, TS, 3GP, GIF | MP4, WebM, MKV, MOV, GIF | resolution, frame rate, quality or **maximum file size**, trim, mute |
| **Documents** | DOCX, DOC, ODT, RTF, HTML, Markdown, TXT, EPUB, PPTX, PPT, ODP | PDF, DOCX, ODT, RTF, HTML, Markdown, TXT, EPUB (slides: PDF) | page size, margins, font size, table of contents |
| **PDF** | PDF, scans | DOCX, TXT, HTML, images; merge, split, compress, rotate, OCR | page ranges, resolution, compression |

Up to 20 files can be converted together and come back as one ZIP.

## Run it

You need Docker with `docker-compose` 1.27 or newer (v1), about 4 GB of disk space for the images, and 2 cores and 4 GB of memory.

```sh
git clone https://github.com/pmaxai/convert.git && cd convert
cp .env.example .env     # optional: API keys and limits
docker-compose up -d --build
```

The service now listens on `127.0.0.1:8080`. To update:

```sh
git pull
docker-compose build --pull --no-cache
docker-compose down && docker-compose up -d
```

`down` comes first because v1 can fail with `KeyError: 'ContainerConfig'` when it replaces running containers.
Nothing is lost, since no data is kept.

If you see `client version 1.35 is too old`, your Docker is newer than v1 expects. Add this line to `.env`:
`COMPOSE_API_VERSION=auto`.

### Behind your reverse proxy

The proxy has to allow uploads of 500 MB, pass on the client's address (it is needed for the limits per
visitor) and should not buffer. For nginx:

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 501m;
    proxy_request_buffering off;
    proxy_buffering off;
    proxy_read_timeout 300s;
}
```

For Caddy, `reverse_proxy 127.0.0.1:8080` is enough.

- With buffering on, the proxy may keep temporary copies of files, and results are deleted here before they
  have reached the visitor.
- If the proxy runs in a container, let it join the network `plainconvert_public` and forward to `web:8000`.
- Services such as Cloudflare have upload limits of their own, often 100 MB.
- Do not publish the port directly: without a proxy, visitors could invent the address used for the limits.

## API

Set `API_KEYS=name:secret` in `.env` (`openssl rand -hex 24` makes a good secret) and restart. The full reference
is at `/api/docs`.

```sh
KEY='X-API-Key: your-secret'
ID=$(curl -s -H "$KEY" -F converter=image -F output=webp \
     -F 'options={"compression": "target", "target_kb": 200}' \
     -F files=@photo.jpg https://example.com/api/v1/jobs | jq -r .id)
curl -s -H "$KEY" https://example.com/api/v1/jobs/$ID                      # wait for "status": "done"
curl -OJ -H "$KEY" https://example.com/api/v1/jobs/$ID/download            # deletes the result
```

The website itself needs no key. Its own endpoints refuse requests from other websites, but a script can
imitate the website. It then falls under the limits per address.

## What happens to files

- An upload is deleted as soon as its conversion ends, successful or not.
- A result is deleted once it has been sent completely, or 10 minutes after the conversion if nobody downloads it.
- File names and addresses are never logged. Addresses are kept in memory as salted hashes for the limits.
- Deleting removes the files but does not overwrite the disk. Use an encrypted disk if that matters to you.

## Security

Uploaded files are untrusted. The worker that opens them has no internet access, runs as an unprivileged user
on a read-only system with limited memory, and gives each file its own process and time limit. FFmpeg only
accepts real media formats, no playlists. References from documents to other files are removed. Images and
archives are checked for absurd sizes before they are unpacked.

The programs that read files do have security holes from time to time. Rebuild with fresh packages regularly:

```sh
docker-compose build --pull --no-cache && docker-compose down && docker-compose up -d
```

Jobs are separate processes but share one container. A file that takes over the worker could read other files
that are being converted at that moment.

## Settings

All settings are described in [.env.example](.env.example). On a larger server, raise `WORKER_SLOTS`,
`HEAVY_SLOTS` and `WORKER_MEMORY` together. Allow about 1.2 GB for each slot. If memory runs out, only the affected conversion fails.

`/healthz` answers 200 when the web server and worker are both running.

## Development

```sh
# Everything, with the same tools as in production
docker build -f backend/Dockerfile --target test -t plainconvert-test . && docker run --rm --init plainconvert-test
scripts/smoke-test.sh            # against a running Compose setup

# Interface with live reload, expects the API on port 8000
cd frontend && npm install && npm run dev
```

To add a converter, declare it in `backend/plainconvert/registry.py` and write its function in
`backend/plainconvert/converters/`. The interface, validation and API reference pick it up from there.

See [docs/SPEC.md](docs/SPEC.md) for the design and [DECISIONS.md](DECISIONS.md) for choices made on the way.

## License

[MIT](LICENSE). The container images include other programs under their own licenses, among them FFmpeg (GPL),
Pandoc (GPL), Poppler (GPL) and LibreOffice (MPL).
