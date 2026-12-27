import hashlib
import json
import os
import subprocess
import sys
import tempfile
import struct
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image, ImageCms, PngImagePlugin
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, DecodedStreamObject

ROOT = Path(__file__).resolve().parents[1]
SECRET = "fixture-private-marker-1234"

CONTENT_TYPES = b"""<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>
<Override PartName="/docProps/custom.xml" ContentType="application/vnd.openxmlformats-officedocument.custom-properties+xml"/>
</Types>"""
REL = b"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>
<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties" Target="docProps/custom.xml"/>
</Relationships>"""


class ShareCleanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.out = self.d / "out"

    def run_cli(self, *items, extra=(), expected=0):
        result = subprocess.run(
            [sys.executable, "-m", "shareclean", "--json", "--output-dir", str(self.out), *extra, *map(str, items)],
            env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertNotIn(str(self.d), result.stdout + result.stderr)
        return json.loads(result.stdout)["results"]

    def image_fixture(self, suffix):
        src = self.d / f"{SECRET}{suffix}"
        i = Image.new("RGB", (4, 7), "red")
        # Make orientation observable using asymmetric pixels.
        i.putpixel((0, 0), (10, 90, 190))
        exif = Image.Exif()
        exif[274] = 6
        exif[315] = SECRET
        exif[306] = "2001:01:01 00:00:00"
        exif[34853] = {1: "N", 2: (1.0, 2.0, 3.0), 3: "E", 4: (4.0, 5.0, 6.0)}
        i.save(src, exif=exif)
        return src

    def test_jpeg_exif_gps_orientation_original(self):
        src = self.image_fixture(".jpg")
        digest = hashlib.sha256(src.read_bytes()).hexdigest()
        report = self.run_cli(src)[0]
        self.assertTrue(report["before"]["gps_ifd_present"])
        self.assertEqual(report["after"]["exif_tags"], 0)
        target = self.out / f"{src.stem}.clean.jpg"
        with Image.open(target) as image:
            self.assertEqual(image.size, (7, 4))
            self.assertEqual(len(image.getexif()), 0)
        self.assertEqual(digest, hashlib.sha256(src.read_bytes()).hexdigest())
        self.assertNotIn(SECRET.encode(), target.read_bytes())

    def test_png_text_alpha_and_icc(self):
        src = self.d / "test.png"
        original = Image.new("RGBA", (7, 5), (10, 20, 30, 41))
        data = PngImagePlugin.PngInfo()
        data.add_text("author", SECRET)
        data.add_itxt("XML:com.adobe.xmp", SECRET)
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        original.save(src, pnginfo=data, icc_profile=profile)
        report = self.run_cli(src)[0]
        self.assertEqual(report["before"]["text_fields"], 2)
        self.assertEqual(report["after"]["text_fields"], 0)
        self.assertTrue(report["after"]["icc_profile_present"])
        with Image.open(self.out / "test.clean.png") as result:
            self.assertEqual(result.tobytes(), original.tobytes())
        self.assertNotIn(SECRET.encode(), (self.out / "test.clean.png").read_bytes())
        self.out = self.d / "noicc"
        report = self.run_cli(src, extra=("--strip-icc",))[0]
        self.assertFalse(report["after"]["icc_profile_present"])

    def test_png_standard_color_chunk_preserved(self):
        src = self.d / "gamma.png"
        colors = PngImagePlugin.PngInfo()
        colors.add(b"gAMA", struct.pack(">I", 45455))
        Image.new("RGB", (4, 3), (12, 30, 80)).save(src, pnginfo=colors)
        self.run_cli(src)
        with Image.open(self.out / "gamma.clean.png") as cleaned:
            self.assertAlmostEqual(cleaned.info["gamma"], 0.45455, places=5)

    def test_png_palette_transparency_is_preserved(self):
        src = self.d / "palette.png"
        image = Image.new("P", (4, 3))
        image.putpalette([20, 30, 40, 100, 110, 120] + [0] * 762)
        image.putpixel((2, 1), 1)
        image.save(src, transparency=bytes([0, 255]))
        self.run_cli(src)
        with Image.open(src) as old, Image.open(self.out / "palette.clean.png") as new:
            self.assertEqual(old.convert("RGBA").tobytes(), new.convert("RGBA").tobytes())

    def test_webp_lossless_album_metadata(self):
        src = self.d / "test.webp"
        image = Image.new("RGBA", (7, 5), (10, 20, 30, 41))
        exif = Image.Exif()
        exif[315] = SECRET
        image.save(src, lossless=True, exif=exif, xmp=SECRET.encode())
        report = self.run_cli(src)[0]
        self.assertTrue(report["before"]["exif_tags"])
        self.assertTrue(report["before"]["xmp_present"])
        self.assertFalse(report["after"]["xmp_present"])
        with Image.open(self.out / "test.clean.webp") as result:
            self.assertEqual(result.tobytes(), image.tobytes())

    def test_animated_refused(self):
        src = self.d / "animated.png"
        image = Image.new("RGB", (7, 5), "red")
        image.save(src, save_all=True, append_images=[Image.new("RGB", (7, 5), "blue")], duration=100)
        r = self.run_cli(src, expected=1)[0]
        self.assertIn("Animated", r["error"])
        self.assertEqual(list(self.out.iterdir()), [])

    def write_pdf(self, *, annotations=False, encrypted=False):
        src = self.d / "private.pdf"
        writer = PdfWriter()
        page = writer.add_blank_page(100, 200)
        writer.add_metadata({"/Author": SECRET, "/CreationDate": "D:20010101000000", "/Title": SECRET})
        writer.xmp_metadata = ("<xmp>" + SECRET + "</xmp>").encode()
        page_meta = DecodedStreamObject()
        page_meta.set_data(SECRET.encode())
        page[NameObject("/Metadata")] = writer._add_object(page_meta)
        writer.generate_file_identifiers()
        if annotations:
            writer.add_attachment("private.txt", SECRET.encode())
        if encrypted:
            writer.encrypt("password")
        writer.write(src)
        return src

    def test_pdf_info_xmp_page_metadata_and_identifier(self):
        src = self.write_pdf()
        old = src.read_bytes()
        report = self.run_cli(src)[0]
        self.assertGreaterEqual(report["before"]["metadata_entries"], 2)
        self.assertTrue(report["before"]["trailer_identifier_present"])
        self.assertFalse(report["after"]["document_info_fields"])
        self.assertFalse(report["after"]["metadata_entries"])
        self.assertFalse(report["after"]["trailer_identifier_present"])
        target = self.out / "private.clean.pdf"
        self.assertNotIn(SECRET.encode(), target.read_bytes())
        self.assertEqual(src.read_bytes(), old)
        result = PdfReader(target)
        self.assertEqual(len(result.pages), 1)
        self.assertEqual(float(result.pages[0].mediabox.width), 100)
        self.assertIsNone(result.metadata)

    def test_pdf_attachment_and_encryption_refused(self):
        src = self.write_pdf(annotations=True)
        self.assertIn("attachments", self.run_cli(src, expected=1)[0]["error"])
        src = self.write_pdf(encrypted=True)
        self.assertIn("Encrypted", self.run_cli(src, expected=1)[0]["error"])
        self.assertEqual(list(self.out.iterdir()), [])

    def write_docx(self, body="<w:p><w:r><w:t>Hello world</w:t></w:r></w:p>", extra=()):
        src = self.d / "source.docx"
        document = f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>'.encode()
        with zipfile.ZipFile(src, "w") as z:
            z.comment = SECRET.encode()
            z.writestr("[Content_Types].xml", CONTENT_TYPES)
            z.writestr("_rels/.rels", REL)
            z.writestr("word/document.xml", document)
            z.writestr("docProps/core.xml", f'<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>{SECRET}</dc:creator><cp:lastModifiedBy>{SECRET}</cp:lastModifiedBy></cp:coreProperties>')
            z.writestr("docProps/app.xml", f'<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Company>{SECRET}</Company></Properties>')
            z.writestr("docProps/custom.xml", f'<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"><property name="private">{SECRET}</property></Properties>')
            for name, data in extra:
                z.writestr(name, data)
        return src, document

    def test_docx_properties_zip_metadata_and_preserve_body(self):
        src, document = self.write_docx()
        old = src.read_bytes()
        r = self.run_cli(src)[0]
        self.assertEqual(r["before"]["core_fields"], 2)
        self.assertTrue(r["before"]["zip_comment_present"])
        self.assertFalse(any(r["after"].values()))
        self.assertEqual(src.read_bytes(), old)
        target = self.out / "source.clean.docx"
        with zipfile.ZipFile(target) as z:
            self.assertEqual(z.read("word/document.xml"), document)
            for name in ("core", "app", "custom"):
                self.assertEqual(len(ET.fromstring(z.read(f"docProps/{name}.xml"))), 0)
            self.assertTrue(all(not e.extra and not e.comment for e in z.infolist()))
            self.assertTrue(all(e.date_time == (1980, 1, 1, 0, 0, 0) for e in z.infolist()))

    def test_docx_comments_tracking_traversal_and_dtd_refused(self):
        src, _ = self.write_docx('<w:p><w:ins w:author="someone"><w:r><w:t>changed</w:t></w:r></w:ins></w:p>')
        self.assertIn("tracked changes", self.run_cli(src, expected=1)[0]["error"])
        src, _ = self.write_docx(extra=[("word/comments.xml", b"<comments/>")])
        self.assertIn("comment/person", self.run_cli(src, expected=1)[0]["error"])
        src, _ = self.write_docx(extra=[("../oops", b"bad")])
        self.assertIn("unsafe ZIP", self.run_cli(src, expected=1)[0]["error"])
        src, _ = self.write_docx(extra=[("word/settings.xml", b'<!DOCTYPE x [<!ENTITY a "bad">]><x>&a;</x>')])
        self.assertIn("DTD", self.run_cli(src, expected=1)[0]["error"])
        self.assertEqual(list(self.out.iterdir()), [])

    def test_docx_noncanonical_metadata_path_refused(self):
        src, _ = self.write_docx()
        replaced = self.d / "alternate.docx"
        with zipfile.ZipFile(src) as old, zipfile.ZipFile(replaced, "w") as new:
            for item in old.infolist():
                raw = old.read(item)
                name = item.filename
                if name in ("[Content_Types].xml", "_rels/.rels"):
                    raw = raw.replace(b"docProps/core.xml", b"custom-location/author.xml")
                if name == "docProps/core.xml":
                    name = "custom-location/author.xml"
                new.writestr(name, raw)
        report = self.run_cli(replaced, expected=1)[0]
        self.assertIn("Noncanonical DOCX metadata", report["error"])
        self.assertEqual(list(self.out.iterdir()), [])

    def test_collision_bad_input_and_report_redaction(self):
        src = self.image_fixture(".jpg")
        self.run_cli(src)
        target = self.out / f"{src.stem}.clean.jpg"
        old = target.read_bytes()
        bad = self.d / f"{SECRET}.png"
        bad.write_bytes(b"not a png")
        unknown = self.d / "source.gif"
        unknown.write_bytes(b"test")
        results = self.run_cli(src, bad, unknown, expected=1)
        self.assertIn("already exists", results[0]["error"])
        self.assertEqual(old, target.read_bytes())
        self.assertEqual([x["status"] for x in results], ["error"] * 3)
        self.assertEqual(list(self.out.iterdir()), [target])

    def test_symlink_input_and_output_refused(self):
        src = self.image_fixture(".jpg")
        symlink = self.d / "link.jpg"
        try:
            symlink.symlink_to(src)
        except OSError:
            self.skipTest("symlinks unsupported")
        self.assertIn("regular file", self.run_cli(symlink, expected=1)[0]["error"])
        collision = self.out / f"{src.stem}.clean.jpg"
        collision.symlink_to(self.d / "does-not-exist")
        self.assertIn("already exists", self.run_cli(src, expected=1)[0]["error"])
        self.assertTrue(collision.is_symlink())


if __name__ == "__main__":
    unittest.main()
