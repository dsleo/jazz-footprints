from __future__ import annotations

import csv
import json
import re
import tempfile
import unicodedata
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from music21 import chord, converter, harmony, meter, note, stream, tempo
from rapidfuzz import fuzz, process

DEFAULT_STANDARDS_URL = (
    "https://raw.githubusercontent.com/mikeoliphant/JazzStandards/main/JazzStandards.json"
)
DEFAULT_WIKIMT_X_URL = (
    "https://huggingface.co/datasets/sander-wood/wikimt-x/resolve/main/wikimt-x-public.jsonl"
)
LOG_FIELDS = [
    "source_file", "wikifonia_title", "matched_title", "composer", "score",
    "runner_up_title", "runner_up_score", "status", "ambiguous", "reason",
]


@dataclass
class Candidate:
    path: Path
    title: str
    composer: str
    score: int
    runner_up_title: str
    runner_up_score: int
    canonical: dict[str, Any] | None
    status: str
    reason: str = ""
    song: dict[str, Any] | None = None


def normalize_title(value: str) -> str:
    """Normalize titles consistently while retaining meaningful title words."""
    value = re.sub(r"\([^)]*\)", " ", value)
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = value.lower().replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value).strip()
    value = re.sub(r"^(?:the|a|an)\s+", "", value)
    return re.sub(r"\s+", " ", value)


def slugify(value: str) -> str:
    return normalize_title(value).replace(" ", "_") or "untitled"


def load_standards(path: Path | None, url: str = DEFAULT_STANDARDS_URL) -> list[dict[str, Any]]:
    if path:
        raw = json.loads(path.read_text(encoding="utf-8"))
    else:
        request = urllib.request.Request(url, headers={"User-Agent": "jazz-standards-pipeline/0.1"})
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = json.load(response)
    if not isinstance(raw, list):
        raise ValueError("JazzStandards JSON must contain a list of records")
    records = []
    seen: set[str] = set()
    for row in raw:
        if not isinstance(row, dict) or not row.get("Title"):
            continue
        key = normalize_title(str(row["Title"]))
        if not key or key in seen:
            continue
        seen.add(key)
        records.append({
            "title": str(row["Title"]).strip(),
            "composer": str(row.get("Composer") or "").strip(),
            "normalized": key,
        })
    if not records:
        raise ValueError("No titled JazzStandards records found")
    return records


def discover_mxl(source: Path) -> tuple[list[Path], tempfile.TemporaryDirectory[str] | None]:
    """Accept an extracted directory or a local zip archive, including nested dirs."""
    source = source.expanduser().resolve()
    temporary = None
    if source.is_file() and zipfile.is_zipfile(source):
        temporary = tempfile.TemporaryDirectory(prefix="wikifonia-")
        root = Path(temporary.name)
        with zipfile.ZipFile(source) as archive:
            for item in archive.infolist():
                target = (root / item.filename).resolve()
                if target != root and root not in target.parents:
                    raise ValueError(f"Unsafe path in zip archive: {item.filename}")
            archive.extractall(root)
        source = root
    elif not source.is_dir():
        raise FileNotFoundError(f"Wikifonia path is neither a directory nor a zip: {source}")
    files = (path for path in source.rglob("*") if path.is_file() and path.suffix.casefold() == ".mxl")
    return sorted(files, key=lambda p: str(p).casefold()), temporary


def download_archive(url: str) -> tuple[Path, tempfile.TemporaryDirectory[str]]:
    temporary = tempfile.TemporaryDirectory(prefix="wikifonia-download-")
    archive_path = Path(temporary.name) / "Wikifonia.zip"
    request = urllib.request.Request(url, headers={"User-Agent": "jazz-standards-pipeline/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response, archive_path.open("wb") as handle:
            while chunk := response.read(1024 * 1024):
                handle.write(chunk)
    except Exception:
        temporary.cleanup()
        raise
    if not zipfile.is_zipfile(archive_path):
        temporary.cleanup()
        raise ValueError(f"Downloaded Wikifonia URL did not return a zip archive: {url}")
    return archive_path, temporary


def match_files(paths: Iterable[Path], standards: list[dict[str, Any]]) -> list[Candidate]:
    choices = {row["normalized"]: row for row in standards}
    keys = list(choices)
    candidates: list[Candidate] = []
    for path in paths:
        title = path.stem.rsplit(" - ", 1)[-1]
        result = process.extract(normalize_title(title), keys, scorer=fuzz.ratio, limit=2)
        best_key, best_score = (result[0][0], round(result[0][1])) if result else ("", 0)
        runner_key, runner_score = (result[1][0], round(result[1][1])) if len(result) > 1 else ("", 0)
        composer = ""
        # Some archives use opaque filenames. For those, use embedded MusicXML
        # metadata as a second title source before deciding they are unmatched.
        if best_score < 90:
            try:
                embedded = converter.parse(str(path)).metadata
                embedded_title = str(getattr(embedded, "title", None) or "").strip()
                composer = str(getattr(embedded, "composer", None) or "").strip()
                if embedded_title:
                    title = embedded_title
                    metadata_result = process.extract(normalize_title(title), keys, scorer=fuzz.ratio, limit=2)
                    if metadata_result and metadata_result[0][1] > best_score:
                        best_key, best_score = metadata_result[0][0], round(metadata_result[0][1])
                        runner_key, runner_score = (
                            (metadata_result[1][0], round(metadata_result[1][1]))
                            if len(metadata_result) > 1 else ("", 0)
                        )
            except Exception:
                pass
        canonical = choices.get(best_key) if best_score >= 90 else None
        ambiguous = 80 <= best_score < 90 or (best_score >= 90 and runner_score >= 80 and best_score - runner_score < 3)
        candidates.append(Candidate(
            path=path, title=title, composer=composer, score=best_score,
            runner_up_title=choices[runner_key]["title"] if runner_key else "",
            runner_up_score=runner_score, canonical=canonical,
            status="candidate" if canonical else ("ambiguous" if ambiguous else "unmatched"),
            reason="near-match requires review" if ambiguous else "",
        ))
    return candidates


def _expand(score: stream.Score) -> tuple[stream.Score, bool]:
    try:
        expanded = score.expandRepeats()
        return expanded if isinstance(expanded, stream.Score) else score, True
    except Exception:
        return score, False


def _music_stream(score: stream.Score) -> stream.Score:
    try:
        stripped = score.stripTies(inPlace=False)
        return stripped if isinstance(stripped, stream.Score) else score
    except Exception:
        return score


def _parts(score: stream.Score) -> list[stream.Stream]:
    return list(score.parts) or [score]


def _melody_part(score: stream.Score) -> stream.Stream:
    """Choose the part with the strongest monophonic melody evidence."""
    ranked: list[tuple[float, stream.Stream]] = []
    for part in _parts(score):
        events = [e for e in part.recurse() if isinstance(e, (note.Note, chord.Chord)) and not e.duration.isGrace]
        notes = sum(isinstance(e, note.Note) for e in events)
        chords = sum(isinstance(e, chord.Chord) for e in events)
        pitched = sum(len(e.pitches) for e in events)
        # Reward a long single-note line, penalize chordal accompaniment.
        score_value = notes * 2.0 + pitched * 0.15 - chords * 1.5
        if events:
            ranked.append((score_value, part))
    return max(ranked, key=lambda x: x[0])[1] if ranked else _parts(score)[0]


def _pitch_name(pitch: Any) -> str:
    return pitch.nameWithOctave


def _key_name(score: stream.Score) -> str | None:
    try:
        key = score.analyze("key")
        return f"{key.tonic.name} {key.mode}"
    except Exception:
        found = score.recurse().getElementsByClass("KeySignature").first()
        if found is None:
            return None
        try:
            key = found.asKey()
            return f"{key.tonic.name} {key.mode}"
        except Exception:
            return None


def _measure_map(part: stream.Stream) -> tuple[list[tuple[float, float]], float]:
    measures = sorted(part.getElementsByClass(stream.Measure), key=lambda m: m.offset)
    spans: list[tuple[float, float]] = []
    for measure_obj in measures:
        start = float(measure_obj.offset)
        end = start + float(measure_obj.duration.quarterLength)
        spans.append((start, end))
    total = max((end for _, end in spans), default=float(part.duration.quarterLength))
    return spans, total


def _time_signature(score: stream.Score) -> str | None:
    ts = score.recurse().getElementsByClass(meter.TimeSignature).first()
    return ts.ratioString if ts else None


def _tempo(score: stream.Score) -> int:
    marks = list(score.recurse().getElementsByClass(tempo.MetronomeMark))
    for mark in marks:
        if mark.number:
            return round(mark.number)
    return 120


def _extract_parsed(parsed: stream.Score, canonical: dict[str, Any], source_file: str) -> dict[str, Any]:
    parsed, expanded = _expand(parsed)
    parsed = _music_stream(parsed)
    melody = _melody_part(parsed)
    spans, total_beats = _measure_map(melody)
    notes: list[dict[str, Any]] = []
    note_events: list[tuple[float, float, Any]] = []
    for event in melody.recurse():
        if isinstance(event, note.Note):
            note_events.append((float(event.getOffsetInHierarchy(melody)), float(event.duration.quarterLength), event.pitch))
        elif isinstance(event, chord.Chord):
            highest = max(event.pitches, key=lambda p: p.midi)
            note_events.append((float(event.getOffsetInHierarchy(melody)), float(event.duration.quarterLength), highest))
    note_events.sort(key=lambda item: (item[0], -item[2].midi))
    # Collapse simultaneous events and clip overlaps so the result is monophonic.
    mono_events: list[tuple[float, float, Any]] = []
    cursor_end = float("-inf")
    index = 0
    while index < len(note_events):
        onset = note_events[index][0]
        simultaneous = []
        while index < len(note_events) and note_events[index][0] == onset:
            simultaneous.append(note_events[index])
            index += 1
        _, duration, pitch = max(simultaneous, key=lambda item: item[2].midi)
        if mono_events and onset < cursor_end:
            prior_onset, _, prior_pitch = mono_events[-1]
            mono_events[-1] = (prior_onset, max(0.0, onset - prior_onset), prior_pitch)
        mono_events.append((onset, duration, pitch))
        cursor_end = max(onset + duration, onset)
    note_events = [event for event in mono_events if event[1] > 0]
    if not note_events:
        raise ValueError("No pitched melody events found")
    meter_obj = parsed.recurse().getElementsByClass(meter.TimeSignature).first()
    expected_measure = float(meter_obj.barDuration.quarterLength) if meter_obj else 4.0
    pickup_beats = 0.0
    if spans and spans[0][1] - spans[0][0] < expected_measure:
        pickup_beats = max(0.0, spans[0][1] - spans[0][0])
    for onset, duration, pitch in note_events:
        measure_index = next((i for i, (start, end) in enumerate(spans) if start <= onset < end), 0)
        measure_start = spans[measure_index][0] if spans else 0.0
        notes.append({
            "midi": int(pitch.midi),
            "pitch": _pitch_name(pitch),
            "onset_beats": round(onset, 6),
            "duration_beats": round(duration, 6),
            "measure": measure_index,
            "beat": round(onset - measure_start + 1.0, 6),
            "velocity": 80,
        })
    harmony_events = []
    for event in parsed.recurse().getElementsByClass(harmony.ChordSymbol):
        try:
            onset = float(event.getOffsetInHierarchy(parsed))
            harmony_events.append((onset, str(event.figure).strip()))
        except Exception:
            continue
    harmony_events.sort(key=lambda item: item[0])
    chords = []
    for i, (onset, symbol) in enumerate(harmony_events):
        next_onset = harmony_events[i + 1][0] if i + 1 < len(harmony_events) else total_beats
        measure_index = next((j for j, (start, end) in enumerate(spans) if start <= onset < end), 0)
        chords.append({
            "symbol": symbol,
            "onset_beats": round(onset, 6),
            "duration_beats": round(max(0.0, next_onset - onset), 6),
            "measure": measure_index,
        })
    metadata = parsed.metadata
    song_title = canonical["title"]
    return {
        "id": slugify(song_title),
        "title": song_title,
        "composer": canonical["composer"] or str(getattr(metadata, "composer", None) or "").strip(),
        "source_file": source_file,
        "repeats_expanded": expanded,
        "key_signature": _key_name(parsed),
        "time_signature": _time_signature(parsed),
        "default_tempo_bpm": _tempo(parsed),
        "pickup_beats": round(pickup_beats, 6),
        "total_beats": round(max(0.0, total_beats), 6),
        "notes": notes,
        "chords": chords,
    }


def extract_song(path: Path, canonical: dict[str, Any]) -> dict[str, Any]:
    return _extract_parsed(converter.parse(str(path)), canonical, path.name)


def extract_abc_song(abc: str, canonical: dict[str, Any], source_file: str) -> dict[str, Any]:
    return _extract_parsed(converter.parseData(abc, format="abc"), canonical, source_file)


def _completeness(song: dict[str, Any]) -> tuple[int, int, int, float]:
    measure_count = max((n["measure"] for n in song["notes"]), default=-1) + 1
    coherent = int(measure_count >= 8 and len(song["notes"]) >= measure_count)
    return (int(bool(song["chords"])), coherent, measure_count, song["total_beats"])


def write_outputs(candidates: list[Candidate], output: Path) -> int:
    output = output.expanduser().resolve()
    songs_dir = output / "songs"
    songs_dir.mkdir(parents=True, exist_ok=True)
    for old_file in songs_dir.glob("*.json"):
        old_file.unlink()
    selected = sorted((c for c in candidates if c.status == "matched" and c.song), key=lambda c: c.song["id"])
    with (output / "dataset.jsonl").open("w", encoding="utf-8") as jsonl:
        for candidate in selected:
            assert candidate.song is not None
            (songs_dir / f"{candidate.song['id']}.json").write_text(
                json.dumps(candidate.song, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            jsonl.write(json.dumps(candidate.song, ensure_ascii=False, separators=(",", ":")) + "\n")
    with (output / "matching_log.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
        writer.writeheader()
        for c in candidates:
            writer.writerow({
                "source_file": str(c.path.name),
                "wikifonia_title": c.title,
                "matched_title": c.canonical["title"] if c.canonical else "",
                "composer": c.canonical["composer"] if c.canonical else c.composer,
                "score": c.score,
                "runner_up_title": c.runner_up_title,
                "runner_up_score": c.runner_up_score,
                "status": c.status,
                "ambiguous": "yes" if c.status == "ambiguous" or (c.score >= 90 and c.runner_up_score >= 80 and c.score - c.runner_up_score < 3) else "no",
                "reason": c.reason,
            })
    return len(selected)


def run_wikimt_x(
    output: Path,
    standards_path: Path | None = None,
    standards_url: str = DEFAULT_STANDARDS_URL,
    wikimt_path: Path | None = None,
    wikimt_url: str = DEFAULT_WIKIMT_X_URL,
) -> tuple[int, int, int]:
    """Use the optional ABC-format WikiMT-X jazz subset when MXL is unavailable."""
    standards = load_standards(standards_path, standards_url)
    if wikimt_path:
        rows = [json.loads(line) for line in wikimt_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    else:
        request = urllib.request.Request(wikimt_url, headers={"User-Agent": "jazz-standards-pipeline/0.1"})
        with urllib.request.urlopen(request, timeout=60) as response:
            rows = [json.loads(line) for line in response.read().decode("utf-8").splitlines() if line.strip()]
    choices = {row["normalized"]: row for row in standards}
    keys = list(choices)
    candidates: list[Candidate] = []
    videos: dict[str, dict[str, Any]] = {}
    for row in rows:
        if str(row.get("genre", "")).casefold() != "jazz":
            continue
        title = str(row.get("title") or "").strip()
        result = process.extract(normalize_title(title), keys, scorer=fuzz.ratio, limit=2)
        best_key, best_score = (result[0][0], round(result[0][1])) if result else ("", 0)
        runner_key, runner_score = (result[1][0], round(result[1][1])) if len(result) > 1 else ("", 0)
        canonical = choices.get(best_key) if best_score >= 90 else None
        ambiguous = 80 <= best_score < 90 or (best_score >= 90 and runner_score >= 80 and best_score - runner_score < 3)
        song_id = str(row.get("youtube_id") or slugify(title))
        candidate = Candidate(
            path=Path(f"{song_id}.abc"), title=title,
            composer="; ".join(row.get("artists") or []), score=best_score,
            runner_up_title=choices[runner_key]["title"] if runner_key else "",
            runner_up_score=runner_score, canonical=canonical,
            status="candidate" if canonical else ("ambiguous" if ambiguous else "unmatched"),
            reason="WikiMT-X Jazz subset" if canonical else ("near-match requires review" if ambiguous else ""),
        )
        if canonical:
            try:
                candidate.song = extract_abc_song(
                    str(row.get("leadsheet") or ""), canonical, f"wikimt-x:{song_id}"
                )
                candidate.composer = candidate.song["composer"] or candidate.composer
                video_id = str(row.get("youtube_id") or "")
                if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
                    videos[candidate.song["id"]] = {
                        "video_id": video_id, "title": title, "channel": "WikiMT-X · YouTube candidate",
                        "status": "candidate", "source": "WikiMT-X",
                    }
            except Exception as exc:
                candidate.status = "parse_error"
                candidate.reason = f"{type(exc).__name__}: {exc}"
        candidates.append(candidate)
    grouped: dict[str, list[Candidate]] = {}
    for candidate in candidates:
        if candidate.canonical and candidate.song:
            grouped.setdefault(candidate.canonical["normalized"], []).append(candidate)
    for group in grouped.values():
        winner = max(group, key=lambda item: (_completeness(item.song or {}), item.score, item.path.name.casefold()))
        winner.status = "matched"
        winner.reason = "selected from WikiMT-X Jazz subset"
        for item in group:
            if item is not winner:
                item.status = "duplicate"
                item.reason = f"superseded by {winner.path.name}"
                if item.song:
                    videos.pop(item.song["id"], None)
    matched = write_outputs(candidates, output)
    output = output.expanduser().resolve()
    (output / "youtube_candidates.json").write_text(json.dumps(videos, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (output / "youtube_candidates.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["song_id", "standard_title", "composer", "video_id", "title", "channel", "status", "source"])
        writer.writeheader()
        for song_id, video in sorted(videos.items()):
            song = next((candidate.song for candidate in candidates if candidate.song and candidate.song["id"] == song_id), {})
            writer.writerow({"song_id": song_id, "standard_title": song.get("title", ""),
                             "composer": song.get("composer", ""), **video})
    return matched, len(candidates), sum(str(row.get("genre", "")).casefold() == "jazz" for row in rows)


def run_pipeline(
    wikifonia: Path,
    output: Path,
    standards_path: Path | None = None,
    standards_url: str = DEFAULT_STANDARDS_URL,
    wikifonia_url: str | None = None,
) -> tuple[int, int]:
    standards = load_standards(standards_path, standards_url)
    download_temporary = None
    if wikifonia_url:
        wikifonia, download_temporary = download_archive(wikifonia_url)
    files, temporary = discover_mxl(wikifonia)
    if not files:
        if temporary:
            temporary.cleanup()
        if download_temporary:
            download_temporary.cleanup()
        raise FileNotFoundError(f"No .mxl files found under {wikifonia}")
    try:
        candidates = match_files(files, standards)
        by_title: dict[str, list[Candidate]] = {}
        for candidate in candidates:
            if candidate.canonical:
                by_title.setdefault(candidate.canonical["normalized"], []).append(candidate)
        for group in by_title.values():
            for candidate in group:
                try:
                    candidate.song = extract_song(candidate.path, candidate.canonical or {})
                    candidate.composer = candidate.song["composer"]
                except Exception as exc:
                    candidate.status = "parse_error"
                    candidate.reason = f"{type(exc).__name__}: {exc}"
            valid = [item for item in group if item.song]
            if not valid:
                continue
            winner = max(valid, key=lambda item: (_completeness(item.song or {}), item.score, item.path.name.casefold()))
            winner.status = "matched"
            winner.reason = "selected as most complete version"
            for item in valid:
                if item is not winner:
                    item.status = "duplicate"
                    item.reason = f"superseded by {winner.path.name}"
        return write_outputs(candidates, output), len(candidates)
    finally:
        if temporary:
            temporary.cleanup()
        if download_temporary:
            download_temporary.cleanup()
