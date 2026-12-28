"""
Command-line interface for InkBridge.

Designed for both humans and AI agents (Antigravity, Codex, DeepSeekharness,
OpenCode, Claude Code) with deterministic exit codes and `--json` output.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path
from typing import List, Optional

from . import __version__, convert, inspect_file, verify_file
from .formats import FORMAT_EXTENSIONS, detect_format, normalize_format


def _parse_pages(spec: Optional[str]) -> Optional[List[int]]:
    if not spec:
        return None
    out: List[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            a, b = int(lo), int(hi)
            out.extend(range(min(a, b), max(a, b) + 1))
        else:
            out.append(int(part))
    return sorted(set(out))


def _print_result(data: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if "items" in data:
        # Batch report
        print(
            f"[inkbridge batch] {data['succeeded']}/{data['total']} succeeded "
            f"({data['failed']} failed) -> {data['output_dir']}"
        )
        for item in data["items"]:
            if item.get("ok"):
                st = item.get("stats", {})
                print(
                    f"  OK  {Path(item['input_path']).name} -> {Path(item['output_path']).name} "
                    f"(pages={st.get('pages')}, strokes={st.get('strokes')}, "
                    f"images={st.get('images')}, pdf_bg={st.get('pdf_bg_pages')}, "
                    f"{st.get('size_mb')} MB)"
                )
            else:
                print(f"  ERR {item.get('input_path')}: {item.get('error')}")
        return
    if "stats" in data:
        st = data["stats"]
        print(
            f"[inkbridge] {data['source_format']} -> {data['target_format']} OK ({data['elapsed_s']}s)\n"
            f"  Input : {data['input_path']}\n"
            f"  Output: {data['output_path']} ({st.get('size_mb')} MB)\n"
            f"  Stats : pages={st.get('pages')}, strokes={st.get('strokes')}, "
            f"images={st.get('images')}, pdf_bg={st.get('pdf_bg_pages')}"
        )
        if data.get("warnings"):
            print("  Warnings:")
            for w in data["warnings"]:
                print(f"    - {w}")
        return
    if "pages" in data and "path" in data:
        print(
            f"[inkbridge inspect] {data['path']}\n"
            f"  Format   : {data['format']}\n"
            f"  Title    : {data['title']}\n"
            f"  Pages    : {data['pages']} (pdf_bg={data['pdf_bg_pages']}, bg_img={data['bg_image_pages']})\n"
            f"  Content  : strokes={data['strokes']} ({data['points']} pts), "
            f"images={data['images']}, pdfs={data['pdf_attachments']}\n"
            f"  File size: {data['size_mb']} MB"
        )
        if data.get("warnings"):
            print("  Warnings:")
            for w in data["warnings"]:
                print(f"    - {w}")
        return
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_convert(args: argparse.Namespace) -> int:
    pages = _parse_pages(args.pages)
    res = convert(
        args.input,
        args.to,
        args.output,
        source_format=args.from_format,
        title=args.title,
        pages=pages,
        stroke_mode=args.stroke_mode,
        image_mode=args.image_mode,
        include_images=not args.no_images,
        verify=not args.no_verify,
        starnote_options=dict(
            shell_path=args.starnote_shell,
            page_mode=args.starnote_page_mode,
            pressure=args.starnote_pressure,
        ) if args.starnote_shell or args.starnote_page_mode != "source"
          or args.starnote_pressure != "native" else None,
    )
    _print_result(res, args.json)
    return 0


def _parse_harmony_page_ink(value: str) -> tuple:
    """Parse one PAGE:SPACING:WIDTH override."""
    try:
        page, spacing, width = value.split(":")
        return int(page), (float(spacing), float(width))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected PAGE:SPACING:WIDTH") from exc


def _cmd_export_harmony(args: argparse.Namespace) -> int:
    """Export HarmonyOS Notein using its separate SQLite format."""
    from .formats import read_document
    from .formats.notein_harmony import extract_hinote_textboxes, write_harmony_notein

    source = Path(args.input)
    document = read_document(source, page_filter=_parse_pages(args.pages),
                             include_images=not args.no_images)
    textboxes = extract_hinote_textboxes(source) if detect_format(source) == "hinote" else None
    page_ink = dict(args.page_ink)
    if len(page_ink) != len(args.page_ink):
        raise ValueError("Specify at most one ink override per source page")
    result = write_harmony_notein(
        document, Path(args.output), min_dist=args.min_dist, ballpoint_width=args.width,
        include_images=not args.no_images, textboxes_by_page=textboxes, page_ink=page_ink,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_batch(args: argparse.Namespace) -> int:
    in_dir = Path(args.input_dir).expanduser().resolve()
    if not in_dir.is_dir():
        raise FileNotFoundError(f"Input directory not found: {in_dir}")
    out_dir = Path(args.output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    dst_fmt = normalize_format(args.to)
    ext = FORMAT_EXTENSIONS[dst_fmt]

    patterns = ("*.hinote", "*.hinote.bin", "*.goodnotes", "*.in", "*.note")
    files: List[Path] = []
    it = in_dir.rglob("*") if args.recursive else in_dir.iterdir()
    for p in sorted(it):
        if not p.is_file():
            continue
        low = p.name.lower()
        if any(low.endswith(pat[1:]) for pat in patterns):
            files.append(p)

    starnote_opts = (
        dict(
            shell_path=args.starnote_shell,
            page_mode=args.starnote_page_mode,
            pressure=args.starnote_pressure,
        )
        if args.starnote_shell
        or args.starnote_page_mode != "source"
        or args.starnote_pressure != "native"
        else None
    )

    items = []
    succeeded = 0
    failed = 0
    for f in files:
        try:
            src_fmt = detect_format(f)
            if src_fmt == dst_fmt and not args.allow_same_format:
                continue
            rel = f.relative_to(in_dir)
            stem = rel.name
            for suf in (".hinote.bin", ".hinote", ".goodnotes", ".note", ".in"):
                if stem.lower().endswith(suf):
                    stem = stem[: -len(suf)]
                    break
            target_out = out_dir / rel.with_name(f"{stem}{ext}")
            target_out.parent.mkdir(parents=True, exist_ok=True)
            res = convert(
                f,
                dst_fmt,
                target_out,
                stroke_mode=args.stroke_mode,
                image_mode=args.image_mode,
                include_images=not args.no_images,
                verify=not args.no_verify,
                starnote_options=starnote_opts,
            )
            items.append(res)
            succeeded += 1
        except Exception as exc:
            items.append({"ok": False, "input_path": str(f), "error": str(exc)})
            failed += 1

    report = {
        "ok": failed == 0,
        "target_format": dst_fmt,
        "input_dir": str(in_dir),
        "output_dir": str(out_dir),
        "total": len(items),
        "succeeded": succeeded,
        "failed": failed,
        "items": items,
    }
    _print_result(report, args.json)
    return 0 if failed == 0 else 2


def _cmd_inspect(args: argparse.Namespace) -> int:
    res = inspect_file(args.input, fmt=args.format)
    _print_result(res, args.json)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    res = verify_file(args.input, fmt=args.format)
    _print_result(res, args.json)
    return 0 if res.get("ok") else 1


def _cmd_gui(_args: argparse.Namespace) -> int:
    from .gui import main as gui_main

    return gui_main()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="inkbridge",
        description=(
            "InkBridge — 12-way editable handwriting notebook converter:\n"
            "Huawei Notes (.hinote) <-> GoodNotes 6 (.goodnotes) <-> Notein (.in) <-> StarNote (.note)"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("-V", "--version", action="version", version=f"inkbridge {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    # convert
    c = sub.add_parser("convert", help="Convert a single notebook file")
    c.add_argument("input", help="Input file (.hinote, .hinote.bin, .goodnotes, .in, .note)")
    c.add_argument(
        "--to",
        required=True,
        help="Target format: hinote | goodnotes | notein | starnote "
             "(aliases: gn, in, huawei, note, boox)",
    )
    c.add_argument("-o", "--output", help="Output file path (defaults next to input)")
    c.add_argument("--from", dest="from_format", help="Override auto-detected source format")
    c.add_argument("--title", help="Override document title")
    c.add_argument("--pages", help="1-based page filter, e.g. '1,3-5'")
    c.add_argument(
        "--stroke-mode",
        choices=("vector", "ballpoint"),
        default="vector",
        help="GoodNotes stroke rendering mode (default: vector with pressure)",
    )
    c.add_argument(
        "--image-mode",
        choices=("native", "pdf"),
        default="native",
        help="GoodNotes image mode: native editable objects (default) or PDF background",
    )
    c.add_argument("--no-images", action="store_true", help="Skip floating images")
    c.add_argument("--no-verify", action="store_true", help="Skip post-write verification")
    c.add_argument("--starnote-shell", help=(
        "StarNote metadata shell .note (defaults to the bundled 5.4 KB shell)"))
    c.add_argument("--starnote-page-mode", choices=("source", "a4-fit"), default="source",
                   help="StarNote canvas: keep source aspect (default) or fit to A4")
    c.add_argument("--starnote-pressure", choices=("native", "truth", "experimental"), default="native",
                   help="StarNote pressure encoding: 'native' packs real >bbH pressure (default)")
    c.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    c.set_defaults(func=_cmd_convert)

    harmony = sub.add_parser("export-harmony", help="Export an editable HarmonyOS Notein .notein")
    harmony.add_argument("input", help="An InkBridge-supported input notebook")
    harmony.add_argument("-o", "--output", required=True, help="Output .notein file")
    harmony.add_argument("--pages", help="1-based page filter, e.g. '1,3-5'")
    harmony.add_argument("--no-images", action="store_true", help="Skip floating images")
    harmony.add_argument("--min-dist", type=float, default=4.0, help="Minimum sample spacing (default: 4)")
    harmony.add_argument("--width", type=float, default=1.45, help="Ballpoint width (default: 1.45)")
    harmony.add_argument("--page-ink", action="append", type=_parse_harmony_page_ink, default=[],
                         metavar="PAGE:SPACING:WIDTH", help="Override ink settings on a source page (repeatable)")
    harmony.set_defaults(func=_cmd_export_harmony)

    # batch
    b = sub.add_parser("batch", help="Batch-convert a directory of notebooks")
    b.add_argument("input_dir", help="Input directory")
    b.add_argument(
        "--to",
        required=True,
        help="Target format: hinote | goodnotes | notein | starnote "
             "(aliases: gn, in, huawei, note, boox)",
    )
    b.add_argument("-o", "--output-dir", required=True, help="Output directory")
    b.add_argument("-r", "--recursive", action="store_true", help="Recurse into subdirectories")
    b.add_argument(
        "--allow-same-format",
        action="store_true",
        help="Also re-encode files already in the target format",
    )
    b.add_argument("--stroke-mode", choices=("vector", "ballpoint"), default="vector")
    b.add_argument("--image-mode", choices=("native", "pdf"), default="native")
    b.add_argument("--no-images", action="store_true")
    b.add_argument("--no-verify", action="store_true")
    b.add_argument("--starnote-shell", help=(
        "StarNote metadata shell .note (defaults to the bundled 5.4 KB shell)"))
    b.add_argument("--starnote-page-mode", choices=("source", "a4-fit"), default="source",
                   help="StarNote canvas: keep source aspect (default) or fit to A4")
    b.add_argument("--starnote-pressure", choices=("native", "truth", "experimental"), default="native",
                   help="StarNote pressure encoding: 'native' packs real >bbH pressure (default)")
    b.add_argument("--json", action="store_true")
    b.set_defaults(func=_cmd_batch)

    # inspect
    i = sub.add_parser("inspect", help="Inspect pages, strokes, images, and PDFs in a notebook")
    i.add_argument("input", help="Notebook file path")
    i.add_argument("--format", help="Override auto-detected format")
    i.add_argument("--json", action="store_true")
    i.set_defaults(func=_cmd_inspect)

    # verify
    v = sub.add_parser("verify", help="Verify structural integrity of a notebook file")
    v.add_argument("input", help="Notebook file path")
    v.add_argument("--format", help="Override auto-detected format")
    v.add_argument("--json", action="store_true")
    v.set_defaults(func=_cmd_verify)

    # gui
    g = sub.add_parser("gui", help="Launch the desktop graphical interface")
    g.set_defaults(func=_cmd_gui)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    try:
        return int(args.func(args))
    except Exception as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"[inkbridge error] {exc}", file=sys.stderr)
            if "--debug" in (argv or sys.argv):
                traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
