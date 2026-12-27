"""Command-line front end. Reports never include filenames or metadata values."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .core import CleanError, process


def parser():
    p = argparse.ArgumentParser(description="Create local metadata-cleaned copies; originals are never overwritten.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--output-dir", type=Path, required=True, help="directory for new .clean copies")
    p.add_argument("--strip-icc", action="store_true", help="omit color profiles from images; may change colors")
    p.add_argument("--json", action="store_true", help="print a JSON report with counts/presence only")
    p.add_argument("files", type=Path, nargs="+", help="explicit local input files (no recursion)")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.output_dir.is_symlink():
            raise CleanError("Output directory must not be a symlink.")
        args.output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        out = args.output_dir.resolve(strict=True)
        if not out.is_dir():
            raise CleanError("Output location is not a directory.")
    except (CleanError, OSError):
        print("ShareClean: unable to use the requested output directory.", file=sys.stderr)
        return 2

    results = []
    for number, file in enumerate(args.files, 1):
        item = {"input_number": number, "status": "error"}
        try:
            report = process(file, out, strip_icc=args.strip_icc)
            item.update(report, status="ok")
        except CleanError as exc:
            item["error"] = str(exc)
        except Exception as exc:
            # Input filenames, private metadata, and arbitrary parser messages
            # are not printed. Error class is sufficient to identify the family.
            item["error"] = f"Processing failed ({type(exc).__name__}); no completed copy was written."
        results.append(item)
    if args.json:
        print(json.dumps({"version": __version__, "results": results}, indent=2))
    else:
        for item in results:
            print(f"Input #{item['input_number']}: {item['status'].upper()}")
            if item["status"] == "error":
                print("  " + item["error"])
                continue
            for label in ("before", "after"):
                print(f"  {label.title()}:")
                for key, value in item[label].items():
                    print(f"    {key}: {value}")
            for note in item["warnings"]:
                print("  Note: " + note)
        print("Reports omit paths and metadata values. Output names use the source stem plus .clean.")
    return int(any(item["status"] != "ok" for item in results))
