# Jazz standards lead sheet pipeline

This `uv` environment adds the Wikifonia MusicXML and fuzzy-matching dependencies to the existing `jazzmine` workflow. It matches lead sheets against the canonical title/composer list in [JazzStandards](https://github.com/mikeoliphant/JazzStandards), then exports one normalized JSON file per standard, a JSON Lines dataset, and a reviewable CSV match log. The shared comparison corpus loads the JSON Lines file as another collection when building its index. The source archive is not bundled or committed.

## Prepare the source files

The [wikimusictext dataset page](https://huggingface.co/datasets/sander-wood/wikimusictext) points to the Wikifonia archive at `https://www.synthzone.com/files/Wikifonia/Wikifonia.zip`. You can let the CLI fetch that archive into a temporary directory, download it yourself, or use an already extracted archive. The CLI accepts a URL, a local zip, or a directory containing `.mxl` files recursively.

## Run

From the repository root:

```sh
uv sync --project standards_pipeline
uv run --project standards_pipeline jazz-standards \
  --wikifonia-url https://www.synthzone.com/files/Wikifonia/Wikifonia.zip \
  --output-dir data/jazz-standards
```

Or run it through the main project command, which is the recommended route before building the comparison index:

```sh
uv run --project standards_pipeline python -m jazzmine import-standards \
  --wikifonia-url https://www.synthzone.com/files/Wikifonia/Wikifonia.zip
python3 -m jazzmine.joint_store
python3 -m jazzmine.static_export
```

If the download is unavailable, use the local fallback:

```sh
uv run --project standards_pipeline jazz-standards \
  --wikifonia-dir /path/to/Wikifonia-or-Wikifonia.zip \
  --output-dir data/jazz-standards
```

For a checked-in or otherwise pinned copy of the canonical list, pass `--standards-json /path/to/JazzStandards.json`. Otherwise, the current JSON is fetched from the JazzStandards GitHub repository at run time.

If the full MXL archive is unavailable, WikiMT-X provides a supplementary ABC-format source. Its 1,000-row public file is filtered to `genre == "Jazz"` before the same title match; use `--wikimt-x` or pass a local copy with `--wikimt-x --wikimt-x-jsonl /path/to/wikimt-x-public.jsonl`. WikiMT-X is licensed CC-BY-NC-4.0, so check that license before redistribution. Its YouTube IDs are attached as candidate recordings without score-aligned timestamps.

The output directory contains:

```text
data/jazz-standards/
├── dataset.jsonl
├── matching_log.csv
└── songs/<standard_id>.json
```

The CSV includes matched, ambiguous (best fuzzy score 80–89, or a close competing title), unmatched, duplicate, and parse-error entries. For a title with several valid lead sheets, the selected version prioritizes chord symbols, a coherent note/measure count, the number of measures, and then total duration.

## Data conventions

- Note times and chord times are quarter lengths (beats) from the start of the score, so export tempo can change without rewriting events. Rests are omitted while their time is preserved by later onsets.
- Ties are stripped after repeat expansion. If expansion fails, the linear score is retained and `repeats_expanded` is `false`.
- A melody part is selected by its single-note density; chord events accidentally present in that part are reduced to their highest pitch. Simultaneous events are reduced to one highest pitch and overlapping notes are clipped to preserve monophony.
- Measures are zero-based. `beat` is a one-based quarter-length position within the measure.
- `pickup_beats` is the written duration of the first measure when it is shorter than a full bar. `total_beats` spans the full score duration.
- Harmonic symbols come from MusicXML `ChordSymbol` events. Missing metadata stays `null` for key/time signatures and uses 120 BPM when no tempo is marked.

## MIDI conversion

The JSON already stores MIDI pitches and quarter-length durations. For example, with `mido`, convert beats to ticks using the chosen tempo and `ticks_per_beat`; write each note's note-on at `onset_beats` and note-off at `onset_beats + duration_beats`. No seconds conversion or pitch parsing is needed.

## Scope and limitations

Repeat expansion follows music21's MusicXML interpretation; unsupported or malformed repeat/navigation structures fall back to the linear score. Fuzzy matching is title-based and deliberately sends near matches to the CSV for review. MusicXML part labels vary, so the automatic melody choice should be audited on the generated sample before treating the full corpus as ground truth. The pipeline does not redistribute the Wikifonia archive; check source rights and terms before publishing derived files.
