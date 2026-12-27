"""Local metadata-only transformations. No file content is sent anywhere."""
from __future__ import annotations

import logging
import math
import struct
import os
import stat
import tempfile
import warnings
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

MAX_INPUT = 100 * 1024 * 1024
MAX_UNZIP = 200 * 1024 * 1024
MAX_XML = 20 * 1024 * 1024
MAX_ENTRIES = 4096
MAX_PDF_NODES = 150_000
ALLOWED = {".jpg", ".jpeg", ".png", ".webp", ".pdf", ".docx"}
IMAGE_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}


class CleanError(Exception):
    """Only fixed, non-sensitive messages are stored in these exceptions."""


def check_source(path: Path) -> int:
    """Return size of an explicitly selected, regular, non-symlink input."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise CleanError("Input is not a regular file (symlinks are refused).")
    if info.st_size > MAX_INPUT:
        raise CleanError("Input exceeds the 100 MiB safety limit.")
    if not info.st_size:
        raise CleanError("Input is empty.")
    return info.st_size


def image_metadata(image):
    """Only counts/presence, not caller-supplied keys or values."""
    exif = image.getexif()
    gps = bool(exif and 34853 in exif)
    textual = getattr(image, "text", {})
    # Pillow's format-specific metadata accessors expose these known containers.
    # We deliberately don't disclose arbitrary field names or values.
    other = set(image.info) - {
        "exif", "icc_profile", "xmp", "XML:com.adobe.xmp",
        "transparency", "duration", "loop", "background",
    }
    photoshop = bool(image.info.get("photoshop"))
    iptc = False
    if image.format == "JPEG":
        try:
            from PIL import IptcImagePlugin
            iptc = bool(IptcImagePlugin.getiptcinfo(image))
        except (ValueError, OSError):
            iptc = True
    return {
        "exif_tags": len(exif),
        "gps_ifd_present": gps,
        "xmp_present": bool(image.info.get("xmp") or image.info.get("XML:com.adobe.xmp")),
        "text_fields": len(textual),
        "iptc_or_photoshop_present": iptc or photoshop,
        "icc_profile_present": bool(image.info.get("icc_profile")),
        "other_format_info_fields": len(other),
    }


def clean_image(src: Path, target: Path, *, strip_icc=False):
    from PIL import Image, ImageOps, JpegImagePlugin, PngImagePlugin

    # Limit memory consumption and refuse potential decompression bombs.
    # The warning is handled as an error, rather than disabling Pillow safeguards.
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(src) as image:
            fmt = IMAGE_FORMATS[src.suffix.lower()]
            if image.format != fmt:
                raise CleanError("Image content does not match its filename extension.")
            if getattr(image, "n_frames", 1) != 1:
                raise CleanError("Animated and multi-frame images are refused.")
            if image.width * image.height > 40_000_000:
                raise CleanError("Image exceeds the 40 megapixel safety limit.")
            image.load()
            before = image_metadata(image)
            icc = image.info.get("icc_profile")
            transparency = image.info.get("transparency")
            # Preserve standard PNG color interpretation chunks (not free-form
            # text) so lossless sample values retain their intended appearance.
            color_chunks = PngImagePlugin.PngInfo()
            if fmt == "PNG":
                gamma = image.info.get("gamma")
                srgb = image.info.get("srgb")
                chroma = image.info.get("chromaticity")
                if isinstance(gamma, (int, float)) and math.isfinite(gamma) and 0 < gamma <= 42949:
                    color_chunks.add(b"gAMA", struct.pack(">I", round(gamma * 100000)))
                if isinstance(srgb, int) and srgb in range(4) and not (icc and not strip_icc):
                    color_chunks.add(b"sRGB", bytes([srgb]))
                if isinstance(chroma, tuple) and len(chroma) == 8 and all(
                    isinstance(x, (int, float)) and math.isfinite(x) and 0 <= x <= 1 for x in chroma
                ):
                    color_chunks.add(b"cHRM", struct.pack(">8I", *(round(x * 100000) for x in chroma)))
            sampling = JpegImagePlugin.get_sampling(image) if fmt == "JPEG" else -1
            # Bake EXIF orientation into the pixels before dropping the tag.
            oriented = ImageOps.exif_transpose(image)
            if fmt in {"PNG", "WEBP"} and oriented.mode == "P":
                oriented = oriented.convert("RGBA" if transparency is not None else "RGB")
                transparency = None
            if fmt == "WEBP" and oriented.mode not in {"RGB", "RGBA"}:
                oriented = oriented.convert("RGBA" if "A" in oriented.getbands() else "RGB")
            clean = oriented.copy()
            clean.info.clear()
            options = {}
            if icc and not strip_icc:
                options["icc_profile"] = icc
            if fmt == "JPEG":
                # A re-encode, not lossless: orientation and metadata removal
                # are delivered in a fresh container at high quality.
                options.update(quality=95, optimize=True)
                if sampling in (0, 1, 2):
                    options["subsampling"] = sampling
            elif fmt == "WEBP":
                options.update(lossless=True, method=6, exact=True)
            elif fmt == "PNG":
                options["pnginfo"] = color_chunks
                if transparency is not None and clean.mode in {"RGB", "L", "I", "I;16"}:
                    options["transparency"] = transparency
            clean.save(target, format=fmt, **options)
            expected_size = clean.size

        with Image.open(target) as result:
            result.load()
            after = image_metadata(result)
            if result.size != expected_size:
                raise CleanError("Image dimensions failed post-write verification.")
            if any(after[key] for key in (
                "exif_tags", "gps_ifd_present", "xmp_present", "text_fields",
                "iptc_or_photoshop_present",
            )):
                raise CleanError("Image metadata failed post-write verification.")
            if strip_icc and after["icc_profile_present"]:
                raise CleanError("ICC profile removal failed post-write verification.")
    notes = ["Visible image content is not redacted; output filenames may identify the source."]
    if icc and not strip_icc:
        notes.append("ICC color profile retained for visual fidelity; use --strip-icc to remove it (colors can change).")
    if fmt == "JPEG":
        notes.append("JPEG was re-encoded at quality 95; small lossy pixel changes are possible.")
    if fmt == "PNG":
        notes.append("PNG is re-encoded losslessly in common modes; palette images may become RGB/RGBA. Standard color interpretation chunks may be preserved.")
    return before, after, notes


PDF_METADATA = {"/Metadata", "/PieceInfo", "/LastModified"}
PDF_REFUSE = {"/Annots", "/AcroForm", "/XFA", "/EmbeddedFiles", "/AF", "/JavaScript",
              "/JS", "/OpenAction", "/AA", "/Perms", "/Collection", "/OCProperties",
              "/RichMediaContent", "/RichMediaSettings", "/Launch"}
PDF_REFUSE_TYPES = {"/Sig", "/EmbeddedFile", "/FileAttachment", "/Filespec", "/OCG", "/OCMD"}


def pdf_scan(root, *, remove=False):
    """Walk the parsed catalog graph, not page content-stream payloads."""
    from pypdf.generic import DictionaryObject, ArrayObject, IndirectObject

    seen = set()
    refs = set()
    stack = [root]
    count = 0
    refused = False
    while stack:
        obj = stack.pop()
        if isinstance(obj, IndirectObject):
            ident = (obj.idnum, obj.generation)
            if ident in refs:
                continue
            refs.add(ident)
            obj = obj.get_object()
        if not isinstance(obj, (DictionaryObject, ArrayObject)):
            continue
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        if len(seen) > MAX_PDF_NODES:
            raise CleanError("PDF object graph exceeds the safety limit.")
        if isinstance(obj, ArrayObject):
            stack.extend(obj)
            continue
        if str(obj.get("/Type", "")) in PDF_REFUSE_TYPES or str(obj.get("/Subtype", "")) in PDF_REFUSE_TYPES:
            refused = True
        for key, value in list(obj.items()):
            name = str(key)
            if name in PDF_METADATA:
                count += 1
                # App-specific metadata isn't rendered content.
                if remove:
                    del obj[key]
                continue
            if name in PDF_REFUSE:
                # Empty annotation arrays are normal in some simple PDFs.
                if name == "/Annots" and not value.get_object():
                    continue
                refused = True
            stack.append(value)
    return {"metadata_entries": count, "unsupported_features_present": refused}


def pdf_metadata(reader):
    out = pdf_scan(reader.trailer["/Root"])
    out.update({
        "document_info_fields": len(reader.metadata or {}),
        "trailer_identifier_present": "/ID" in reader.trailer,
    })
    return out


def clean_pdf(src: Path, target: Path):
    from pypdf import PdfReader, PdfWriter
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    reader = PdfReader(src, strict=True)
    if reader.is_encrypted:
        raise CleanError("Encrypted PDFs are refused.")
    before = pdf_metadata(reader)
    if before["unsupported_features_present"]:
        raise CleanError("PDF has annotations, forms, attachments, signatures, active content or layers; use a dedicated document sanitizer.")
    writer = PdfWriter(clone_from=reader)
    writer.metadata = None
    pdf_scan(writer.root_object, remove=True)
    # pypdf 6 does not expose a public setter for the inherited trailer ID.
    # Clear it before a non-incremental rewrite, and verify the trailer below.
    writer._ID = None
    writer.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
    writer.write(target)

    out = PdfReader(target, strict=True)
    after = pdf_metadata(out)
    if after["metadata_entries"] or after["document_info_fields"] or after["trailer_identifier_present"]:
        raise CleanError("PDF metadata failed post-write verification.")
    if len(out.pages) != len(reader.pages):
        raise CleanError("PDF page count failed post-write verification.")
    return before, after, [
        "PDF page contents, images, hidden OCR text, and visible identities are not redacted.",
        "This is a metadata rewrite, not a forensic or active-content sanitizer.",
    ]


DOC_PROP_CONTENT_TYPES = {
    "application/vnd.openxmlformats-package.core-properties+xml": "docProps/core.xml",
    "application/vnd.openxmlformats-officedocument.extended-properties+xml": "docProps/app.xml",
    "application/vnd.openxmlformats-officedocument.custom-properties+xml": "docProps/custom.xml",
}
DOC_PROP_ROLES = {
    "core-properties": "docProps/core.xml",
    "extended-properties": "docProps/app.xml",
    "custom-properties": "docProps/custom.xml",
}
DOC_PROPS = {
    "docProps/core.xml": "core",
    "docProps/app.xml": "extended",
    "docProps/custom.xml": "custom",
}
W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
STRICT_W_NS = "{http://purl.oclc.org/ooxml/wordprocessingml/main}"
W_REV = {
    "ins", "del", "moveFrom", "moveTo", "moveFromRangeStart", "moveFromRangeEnd",
    "moveToRangeStart", "moveToRangeEnd", "commentRangeStart", "commentRangeEnd",
    "commentReference", "comment", "cellIns", "cellDel", "cellMerge",
    "numberingChange",
}


def xml_parse(data):
    if len(data) > MAX_XML:
        raise CleanError("Document XML part exceeds the safety limit.")
    compact = data.replace(b"\x00", b"").upper()
    if b"<!DOCTYPE" in compact or b"<!ENTITY" in compact:
        raise CleanError("Document XML contains a DTD/entity declaration.")
    return ET.fromstring(data)


def check_zip(zf):
    entries = zf.infolist()
    if len(entries) > MAX_ENTRIES or sum(x.file_size for x in entries) > MAX_UNZIP:
        raise CleanError("DOCX expanded size or entry count exceeds safety limits.")
    seen = set()
    for entry in entries:
        path = PurePosixPath(entry.filename)
        if (entry.filename.startswith("/") or "\\" in entry.filename
                or any(x in {"..", "."} for x in path.parts)
                or ":" in entry.filename):
            raise CleanError("DOCX contains unsafe ZIP entry names.")
        folded = entry.filename.casefold()
        if folded in {p.casefold() for p in DOC_PROPS} and entry.filename not in DOC_PROPS:
            raise CleanError("Noncanonical DOCX metadata part name; refused.")
        if folded in seen:
            raise CleanError("DOCX contains duplicate ZIP entries.")
        if entry.flag_bits & 1 or stat.S_ISLNK(entry.external_attr >> 16):
            raise CleanError("Encrypted ZIP entries and symlinks are refused.")
        seen.add(folded)
    required = {"[content_types].xml", "_rels/.rels", "word/document.xml"}
    if not required.issubset(seen):
        raise CleanError("Container is not a supported Word DOCX package.")
    # A package can declare properties at custom paths. Do not leave such
    # metadata untouched while claiming that canonical properties were scrubbed.
    try:
        types = xml_parse(zf.read("[Content_Types].xml"))
        rels = xml_parse(zf.read("_rels/.rels"))
    except KeyError:
        raise CleanError("Noncanonical DOCX package names; refused.") from None
    for node in types.iter():
        content_type = node.attrib.get("ContentType", "").lower()
        part = node.attrib.get("PartName", "").lstrip("/")
        if content_type in DOC_PROP_CONTENT_TYPES and part != DOC_PROP_CONTENT_TYPES[content_type]:
            raise CleanError("Noncanonical DOCX metadata part declaration; refused.")
        if any(word in content_type for word in ("macroenabled", "vbaproject", "activex", "digital-signature")):
            raise CleanError("DOCX declares macros, ActiveX, or digital signatures; refused.")
    for node in rels.iter():
        kind = node.attrib.get("Type", "").rsplit("/", 1)[-1]
        if kind in DOC_PROP_ROLES and (
            node.attrib.get("Target", "").lstrip("/") != DOC_PROP_ROLES[kind]
            or node.attrib.get("TargetMode", "").lower() == "external"
        ):
            raise CleanError("Noncanonical DOCX metadata relationship; refused.")
    return entries


def docx_scan(zf, entries):
    meta = {"core_fields": 0, "extended_fields": 0, "custom_fields": 0,
            "zip_comment_present": bool(zf.comment),
            "zip_entries_with_nonnormalized_time": 0,
            "zip_entries_with_comment_or_extra": 0}
    flags = {"media": False, "external_links": False, "hidden_text": False}
    for entry in entries:
        name = entry.filename
        lower = name.lower()
        if entry.date_time != (1980, 1, 1, 0, 0, 0):
            meta["zip_entries_with_nonnormalized_time"] += 1
        if entry.comment or entry.extra:
            meta["zip_entries_with_comment_or_extra"] += 1
        if (lower.startswith(("_xmlsignatures/", "customxml/", "word/embeddings/", "word/activex/"))
                or "vbaproject" in lower or "vbadata" in lower
                or lower.startswith(("word/comment", "word/people", "word/person"))
                or "digital-signature" in lower):
            raise CleanError("DOCX contains signatures, macros, embedded objects, custom XML, or comment/person data; refused.")
        if lower.startswith("word/media/"):
            flags["media"] = True
        if name in DOC_PROPS:
            root = xml_parse(zf.read(entry))
            meta[f"{DOC_PROPS[name]}_fields"] = len(root)
        elif lower.endswith((".xml", ".rels")):
            root = xml_parse(zf.read(entry))
            for node in root.iter():
                for ns in (W_NS, STRICT_W_NS):
                    if node.tag.startswith(ns):
                        tag = node.tag[len(ns):]
                        if tag in W_REV or tag.endswith("PrChange") or tag.endswith("GridChange"):
                            raise CleanError("DOCX contains comments or tracked changes; resolve them before cleaning.")
                        if tag in {"vanish", "webHidden", "specVanish"}:
                            flags["hidden_text"] = True
                if node.attrib.get("TargetMode", "").lower() == "external":
                    flags["external_links"] = True
    return meta, flags


def clean_docx(src: Path, target: Path):
    with zipfile.ZipFile(src, "r") as old:
        entries = check_zip(old)
        before, flags = docx_scan(old, entries)
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as new:
            for entry in entries:
                data = old.read(entry)
                if entry.filename in DOC_PROPS:
                    root = xml_parse(data)
                    root.clear()
                    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                # Reset timestamps/comments/extra fields and omit source ZIP metadata.
                info = zipfile.ZipInfo(entry.filename, (1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = ((0o40755 if entry.is_dir() else 0o100644) << 16)
                new.writestr(info, data)
    with zipfile.ZipFile(target, "r") as result:
        entries = check_zip(result)
        after, _ = docx_scan(result, entries)
        if any(after.values()):
            raise CleanError("DOCX properties failed post-write verification.")
    notes = [
        "Document body, visible names and cached field content remain unchanged.",
        "Custom property fields may change when refreshed in Word.",
        "Embedded image metadata, hidden text and other document internals are not automatically sanitized.",
    ]
    if flags["media"]:
        notes.append("Embedded media detected; inspect and sanitize embedded files separately.")
    if flags["external_links"]:
        notes.append("External links detected; URLs are retained. Nothing was fetched.")
    if flags["hidden_text"]:
        notes.append("Hidden-text formatting detected. Inspect the document in Word before sharing.")
    return before, after, notes


def process(source: Path, output_dir: Path, *, strip_icc=False):
    """Create a verified copy using an exclusive, atomic hard link.

    No overwrite is allowed. Work files are private and reside inside the
    explicit output directory. No output is installed if verification fails.
    """
    check_source(source)
    suffix = source.suffix.lower()
    if suffix not in ALLOWED:
        raise CleanError("Unsupported format (JPEG, PNG, WebP, PDF, DOCX only).")
    target = output_dir / f"{source.stem}.clean{source.suffix}"
    if target.exists() or target.is_symlink():
        raise CleanError("Output already exists; no overwrite allowed.")
    fd, temp_name = tempfile.mkstemp(prefix=".shareclean-", suffix=suffix, dir=output_dir)
    os.close(fd)
    temp = Path(temp_name)
    try:
        if suffix in IMAGE_FORMATS:
            before, after, notes = clean_image(source, temp, strip_icc=strip_icc)
        elif suffix == ".pdf":
            before, after, notes = clean_pdf(source, temp)
        else:
            before, after, notes = clean_docx(source, temp)
        output_bytes = temp.stat().st_size
        # An exclusive hard link makes the completed copy visible atomically.
        # It can never replace an existing filename (including broken symlinks).
        try:
            os.link(temp, target)
        except FileExistsError:
            raise CleanError("Output exists; no overwrite allowed.") from None
        except OSError:
            raise CleanError("Output filesystem does not support safe exclusive hard links; choose a local NTFS, APFS or Linux filesystem.") from None
        return {
            "format": suffix.lstrip("."),
            "before": before,
            "after": after,
            "warnings": notes,
            "output_bytes": output_bytes,
        }
    finally:
        temp.unlink(missing_ok=True)
