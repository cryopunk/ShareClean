# ShareClean

**A local, metadata-only file scrubber. Keep the originals; share cleaned copies.**

ShareClean takes explicitly selected files, rewrites only new copies into a chosen output directory, checks the recognized metadata in those copies, and reports before/after counts or presence flags. It does not access networks, upload files, run document macros or open embedded URLs. It does not modify the source files.

> ShareClean is **not** a redaction tool, a forensic wipe, or a promise of anonymity. Faces, visible names, addresses, text, hidden OCR, image steganography, watermarks, document fields, internal identifiers and metadata within embedded media may remain. Review each result yourself before sharing. Use a purpose-built redaction or document-sanitization workflow for high-risk material.

## Installation

Python 3.11 or newer is required. Install inside a virtual environment from a local checkout of this repository.

Linux/macOS:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

Windows PowerShell (no activation required):

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
```

Dependencies are Pillow for images and pypdf 6.x for PDF files. Installation may download these packages from the package index; **the tool itself operates offline**. For an air-gapped machine, acquire a trusted, compatible wheelhouse in advance and install using `--no-index --find-links /path/to/wheelhouse` (include the build requirements if installing from source).

No admin privileges, daemon, remote API, or AI service is needed.

## Use

```sh
shareclean --output-dir ./cleaned photo.jpg image.png picture.webp report.pdf letter.docx
shareclean --output-dir ./cleaned-without-icc --strip-icc photo.jpg
shareclean --output-dir ./cleaned --json letter.docx > metadata-report.json
```

If the executable is not on your PATH, run `python -m shareclean` (or `.\.venv\Scripts\python.exe -m shareclean` on Windows).

For running directly from a source checkout without installation (dependencies must already be installed):

```sh
PYTHONPATH=src python -m shareclean --output-dir ./cleaned photo.jpg
```

Input `photo.jpg` becomes `cleaned/photo.clean.jpg`. Input `report.pdf` becomes `cleaned/report.clean.pdf`. Paths containing spaces should be quoted. Each input is handled independently; the numbered report follows the input order. Use explicit filenames; there is no directory traversal or recursive processing.

The output directory is required; a missing directory is created, but an existing file, including a broken symbolic link, is never overwritten. Files are verified privately under temporary names within the output directory and installed only by an exclusive hard link. Use a local filesystem that supports hard links (typical NTFS, APFS or Linux filesystems); unsupported volumes, such as many removable FAT/exFAT media, are refused rather than risking a partial copy. Select a different destination if a `.clean` file already exists. Avoid concurrent modifications to source files or the output directory.

Reports intentionally omit source paths, names, free-form metadata keys, and values. They report counts, booleans, warnings and output byte length; input numbers correspond to the CLI argument order. They are not telemetry. Output files retain source-derived filenames; if the filename itself is sensitive, rename the cleaned copy separately. Shell history, input/output timestamps at the filesystem level, access records and other external state are not scrubbed.

Exit status: **0** all requested copies completed; **1** one or more inputs failed; **2** usage/output-directory error.

## What gets cleaned?

| Format | Actions | Preserved, warnings and refusals |
|---|---|---|
| JPEG/JPG | Fresh encoding without EXIF (including GPS/camera/author/date), XMP, IPTC/Photoshop comments and ancillary personal metadata. Applies the original EXIF orientation to pixels. | Quality 95 and original chroma subsampling when known; JPEG is lossy and this is **not** a lossless segment editor. ICC profile retained unless `--strip-icc`. |
| PNG | Re-encodes the pixels, removes EXIF and PNG text/XMP/auxiliary metadata. Applies EXIF orientation. | Pixel/alpha samples preserved in ordinary RGB/RGBA/grayscale modes; palette files may become RGB/RGBA. Standard PNG color interpretation chunks and transparency may remain. Print DPI and some nonpersonal metadata may change. |
| WebP | Re-encodes losslessly; removes EXIF/XMP and auxiliary metadata. Applies EXIF orientation. | Preserves RGB/RGBA image values and alpha; ICC profile retained unless explicitly stripped. |
| PDF | Non-incremental rewrite removing the document information dictionary (including author, creator and timestamps), catalog and reachable object XMP/Metadata, PieceInfo and LastModified entries, original trailer ID, and orphan objects; verifies resulting recognized metadata and page count. | Encrypted PDFs, annotations (including links), forms, signatures, known embedded files, active actions and optional-content layers are refused. Page streams, raster images, text, OCR, and other opaque/application-specific internals are **not** sanitized. |
| DOCX (Word) | Clears canonical core, extended and custom property parts; resets ZIP-entry timestamps to 1980-01-01 and removes ZIP comments and extra fields. Verifies recognized fields are empty. | Preserves document body XML/other package part payloads. Refuses comments/people data, tracked changes, signatures, macros, embedded objects, ActiveX, custom XML, duplicate/unsafe ZIP paths and noncanonical property locations. Hidden formatting, hyperlinks, fields, embedded image metadata and visible identities remain; warnings flag detected media, hidden formatting and external links. Refreshing custom fields in Word can change displayed field values. |

Unsupported formats (such as TIFF, HEIC, SVG, animated PNG/WebP, GIF, encrypted files, DOC, DOCM, XLSX, PPTX, ODT) are refused. Convert a **copy** separately to a supported simple format only if that makes sense for your document; conversion itself may change content.

Image ICC color profiles may include manufacturer/model/profile descriptions and potentially author information. They are deliberately retained by default to preserve color fidelity. Use `--strip-icc` if the profile is not needed and compare rendering; color may change. Technical encoder/container fields are not personal metadata, and the report may show some of them after cleaning.

## How to verify before sharing

1. Check the exit code and before/after report. A successful report means the supported metadata checks passed, not that the file is free of all sensitive information.
2. Open the **cleaned copy**, compare dimensions, orientation, color, layout and page count with the original, and inspect any content or visible identifying details. Use the original if the re-encoding has an unacceptable side effect, but do not share it without an independent privacy review.
3. If you already use ExifTool, an independent local check is:

   ```sh
   exiftool -a -G1 -s cleaned/photo.clean.jpg
   exiftool -a -G1 -s cleaned/report.clean.pdf
   ```

   This tool may print sensitive values from the file. Run locally; don't post raw results publicly. For DOCX, inspect the Word Document Inspector (document properties, comments, revisions, hidden text and embedded content) and avoid relying solely on the ShareClean report.
4. If the copy is to be sent outside your usual trusted audience, verify the filename and the visible content as well.

## Safety model

This tool is for cleaning **your own explicitly selected, trusted local files**. No networking code is included. It never extracts ZIP members to arbitrary paths and bounds DOCX entries and expanded size. Inputs are limited to 100 MiB, images to 40 megapixels, expanded DOCX to 200 MiB / 4096 entries, each XML part to 20 MiB and PDF traversal to 150,000 container objects. Local malformed or malicious documents can still exploit parser bugs or consume memory; use up-to-date dependencies and a restricted, disposable environment for untrusted files. Only recognized metadata containers and documented features are checked. This is not a malware scanner or a substitute for encryption.

A failed transformation removes its temporary file and installs no result. Temporary files left after interrupted processes may remain in the output directory; do not share them. Filesystem recovery or backup copies outside the tool's control are not erased.

## Tests

```sh
python -m pip install .
python -m unittest discover -s tests -v
```

The suite invokes the actual CLI on synthetic disposable fixtures covering JPEG EXIF/GPS and orientation, PNG text/transparency/ICC and display-color information, lossless WebP, PDF Info/XMP/page metadata and IDs, attachment/encryption refusal, DOCX properties, ZIP timestamps, tracked changes, malicious paths, noncanonical declarations, malformed input, no-overwrite behavior, redacted reports and symlinks. There is no private data or network traffic in the tests. GitHub Actions includes Linux and Windows CLI tests.

At initial validation, the entire suite passed on Linux with Python 3.12, Pillow 13.0 and pypdf 6.21.4. Visual inspection of arbitrary real documents, Windows/macOS runtime behavior and exotic file formats have not been manually certified. Test your own workflow with non-sensitive copies first.

## Upstream libraries

- [Pillow documentation](https://pillow.readthedocs.io/)
- [pypdf documentation](https://pypdf.readthedocs.io/)
- [Office Open XML](https://ecma-international.org/publications-and-standards/standards/ecma-376/)
