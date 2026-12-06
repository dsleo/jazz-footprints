"""Find reviewable YouTube recording candidates for Wikifonia standards."""
from __future__ import annotations

import csv
import json
import math
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .corpus import STANDARDS_DATA


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def _title_score(song_title: str, video_title: str) -> float:
    target, candidate = _norm(song_title), _norm(video_title)
    if not target or not candidate:
        return 0.0
    if target in candidate:
        return 1.0
    return SequenceMatcher(None, target, candidate).ratio()


def _search(song: dict[str, Any]) -> list[dict[str, Any]]:
    title = str(song.get("title") or "").strip()
    composer = str(song.get("composer") or "").strip()
    query = " ".join(part for part in (title, composer, "jazz standard") if part)
    try:
        run = subprocess.run(
            ["yt-dlp", "--no-warnings", "--flat-playlist", "--dump-json", f"ytsearch5:{query}"],
            capture_output=True, text=True, timeout=35, check=False,
        )
        items = [json.loads(line) for line in run.stdout.splitlines() if line.startswith("{")]
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return []
    results = []
    for item in items:
        video_id = item.get("id")
        video_title = str(item.get("title") or "")
        if not isinstance(video_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            continue
        score = _title_score(title, video_title)
        lowered = video_title.casefold()
        if any(term in lowered for term in ("karaoke", "backing track", "tutorial", "lesson")):
            score -= .2
        if score < .72:
            continue
        results.append({
            "song_id": song["id"], "standard_title": title, "composer": composer,
            "video_id": video_id, "title": video_title,
            "channel": str(item.get("channel") or item.get("uploader") or ""),
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "duration_seconds": item.get("duration"), "views": item.get("view_count"),
            "title_score": round(max(0.0, score), 3), "query": query,
            "status": "candidate",
        })
    results.sort(key=lambda result: (
        result["title_score"], math.log1p(result.get("views") or 0),
        result.get("duration_seconds") or 0,
    ), reverse=True)
    return results


def discover(offset: int = 0, limit: int | None = None, workers: int = 3) -> dict:
    if not STANDARDS_DATA.exists():
        raise FileNotFoundError(f"Imported standards are missing: {STANDARDS_DATA}; run `jazzmine import-standards` first")
    songs = [json.loads(line) for line in STANDARDS_DATA.read_text(encoding="utf-8").splitlines() if line.strip()]
    selected = songs[max(0, offset):]
    if limit is not None:
        selected = selected[:max(0, limit)]
    workers = max(1, min(int(workers), 8))
    candidates: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_search, song): song for song in selected}
        for future in as_completed(futures):
            try:
                candidates.extend(future.result())
            except Exception as exc:
                song = futures[future]
                candidates.append({"song_id": song["id"], "standard_title": song["title"],
                                   "composer": song.get("composer") or "", "status": "search_error",
                                   "error": f"{type(exc).__name__}: {exc}"})
    candidates.sort(key=lambda item: (item.get("standard_title", "").casefold(), -item.get("title_score", 0), item.get("video_id", "")))
    best: dict[str, dict[str, Any]] = {}
    for result in candidates:
        if result.get("video_id") and result["song_id"] not in best:
            best[result["song_id"]] = result
    json_path = STANDARDS_DATA.with_name("youtube_candidates.json")
    csv_path = STANDARDS_DATA.with_name("youtube_candidates.csv")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=json_path.parent, delete=False) as handle:
        json.dump(best, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        temp_path = Path(handle.name)
    temp_path.replace(json_path)
    fields = ["song_id", "standard_title", "composer", "status", "title_score", "video_id", "title", "channel", "duration_seconds", "views", "url", "query", "error"]
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(candidates)
    return {"standards_searched": len(selected), "candidate_videos": sum(bool(row.get("video_id")) for row in candidates),
            "standards_with_candidates": len(best), "youtube_candidates": str(json_path),
            "review_log": str(csv_path)}
