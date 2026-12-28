# Decisions

Choices made while building, where the specification left room or practice disagreed with it.

- **Pillow instead of libvips for images.** libvips uses less memory, but its ready-made Python package cannot
  read HEIC from iPhones. Images are limited to 50 megapixels instead, which still
  covers the 48 megapixels of current phones.
- **No Ghostscript or OCRmyPDF.** Compression and OCR are written directly on pikepdf and Tesseract. That keeps
  AGPL code out of a public service and only touches what has to change: compressing re-encodes photos, OCR
  adds an invisible text layer and leaves the scan alone. The price is that PDFs whose size does not come from
  images hardly shrink.
- **PDF to DOCX uses LibreOffice.** The better-known alternative depends on AGPL code. Because positioned text is
  awkward to edit, there is also a "flowing text" mode.
- **Pandoc is not trusted with file references.** With `--sandbox --embed-resources`, version 3.1.3 still put a
  local file into the result. Documents therefore go through its syntax tree, and only pictures contained in
  the document itself are put back.
- **Raw HTML inside Markdown is dropped**, except line breaks, as a consequence of the above.
- **Every image is converted to sRGB**, so that colours stay right when the colour profile is removed.
- **Metadata is removed from images by default**, because photos often contain the location. Audio tags are kept.
- **"Maximum file size" uses 1 MB = 1,000,000 bytes**, so results also fit limits counted the other way.
- **"1080p" means the short side.** Portrait videos are treated like landscape ones.
- **Target sizes that cannot be reached fail with an explanation** instead of returning a larger file.
- **One failed file does not fail a batch.** The others are delivered and the failure is listed.
- **A download that breaks off can be repeated** for 10 minutes. The server can only see that it has sent
  everything, not that the browser saved it.
- **Closing the page cancels a conversion** that is waiting or running, to free the queue.
- **Redis has no password.** It is only reachable from the web and worker containers.
- **The Compose file is written for docker-compose v1** in format 2.4, at the operator's request. CI runs it with
  1.29.2, the last v1 release.
