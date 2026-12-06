from __future__ import annotations

import argparse
from pathlib import Path

from .pipeline import DEFAULT_STANDARDS_URL, run_pipeline, run_wikimt_x


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jazz-standards",
        description="Match lead sheets to JazzStandards and export MIDI-ready JSON.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--wikifonia-dir", type=Path,
        help="Directory of .mxl files, or a local Wikifonia.zip archive.",
    )
    source.add_argument(
        "--wikifonia-url",
        help="URL of Wikifonia.zip; the archive is streamed to a temporary directory.",
    )
    source.add_argument(
        "--wikimt-x", action="store_true",
        help="Use the supplementary WikiMT-X dataset, filtered to genre Jazz.",
    )
    parser.add_argument(
        "--output-dir", type=Path, default=Path("data/jazz-standards"),
        help="Output directory (default: data/jazz-standards).",
    )
    parser.add_argument(
        "--standards-json", type=Path,
        help="Use a local JazzStandards.json instead of fetching the canonical GitHub file.",
    )
    parser.add_argument("--wikimt-x-jsonl", type=Path, help="Use a local WikiMT-X JSONL file with --wikimt-x.")
    parser.add_argument(
        "--standards-url", default=DEFAULT_STANDARDS_URL,
        help=argparse.SUPPRESS,
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.wikimt_x:
        matched, scanned, jazz_rows = run_wikimt_x(
            output=args.output_dir, standards_path=args.standards_json,
            standards_url=args.standards_url, wikimt_path=args.wikimt_x_jsonl,
        )
        print(f"Scanned {jazz_rows} WikiMT-X Jazz rows from {scanned} records; exported {matched} matched standards to {args.output_dir}.")
        print(f"Review matches and YouTube candidates in {args.output_dir}.")
        return
    matched, scanned = run_pipeline(
        wikifonia=args.wikifonia_dir or Path("."),
        output=args.output_dir,
        standards_path=args.standards_json,
        standards_url=args.standards_url,
        wikifonia_url=args.wikifonia_url,
    )
    print(f"Scanned {scanned} MusicXML files; exported {matched} matched standards to {args.output_dir}.")
    print(f"Review ambiguous and duplicate rows in {args.output_dir / 'matching_log.csv'}.")


if __name__ == "__main__":
    main()
