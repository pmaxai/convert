# Plainconvert: specification

A file converter for the public web. No login, no ads, no trackers. Files are processed on the
server and deleted right away.

## Goals
- Convert images, audio, video and documents, and do common PDF jobs, with useful options.
- Run on a small server (2 cores, 4 GB) from one Docker Compose file, behind an existing reverse proxy.
- Survive being public: hostile files, oversized uploads and abuse must not take it down.

Out of scope for now: JSON/CSV/XLSX conversion, developer text tools, archives, fonts, subtitles,
accounts, translated interface.

## Converters
| Type | Formats | Options |
|---|---|---|
| Image | JPG, PNG, WebP, AVIF, GIF, TIFF, BMP, ICO; HEIC and SVG input only | dimensions, fit/crop, target file size, quality, rotation, background, metadata removal |
| Audio | MP3, M4A, AAC, OGG, Opus, FLAC, WAV; audio track of a video | bitrate, sample rate, channels, trim, loudness |
| Video | MP4, WebM, MKV, MOV, GIF | resolution, frame rate, quality or target size, trim, mute, copy streams |
| Document | PDF, DOCX, ODT, RTF, HTML, Markdown, TXT, EPUB; DOC input; PPTX/PPT/ODP to PDF | page size, margins, font size, table of contents |
| PDF | merge, split, compress, rotate, OCR (English/German), to and from images | page ranges, DPI, compression level |

PDF to DOCX is best effort.

## Architecture
- `web` (Python, FastAPI): API, API docs, static Svelte interface, clean-up of expired files.
- `worker` (Python plus FFmpeg, LibreOffice, Pandoc, Poppler, Tesseract, librsvg): runs jobs. No route
  to the internet, non-root, read-only root file system, memory and process limits.
- `redis`: queue, job state and rate limits, in memory only.

Every converter is declared once in the registry (formats, options, limits). The interface, the
validation and the API reference are generated from it.

A job has one converter, one output format, one set of options and 1 to 20 files. Each file is
converted in its own process, which is killed on timeout, cancellation or excessive output.

## File lifetime
1. An upload is deleted as soon as its conversion ends, whether or not it succeeded.
2. A result is deleted once it has been completely sent. Downloads start automatically.
3. Results nobody collects are deleted after 10 minutes.
4. Folders without a known job, for example after a crash, are deleted by the clean-up.

File names are never logged. IP addresses are only kept as salted hashes, in memory, for rate limits.

## Access
- The website needs no key and is limited per IP address.
- `/api/v1` needs a key defined by the operator in `API_KEYS`. A key only sees its own jobs.

## Defaults (all in `.env`)
200 MB per file, 20 files and 500 MB per job, 2 jobs at once of which 1 heavy (video, office, OCR),
10 minutes per job, video output up to 1080p.

## Interface
Drop files, choose one of the formats that fit them, adjust options, convert. English, usable on a
phone, light and dark. No cookies and no third-party requests.

## Tests
Real files are generated and converted, then the output is inspected. Deletion, limits, access and
hostile uploads are tested through the API. CI builds the containers and runs both there.
