#!/usr/bin/env python3
"""
Keep an Apple Photos album in sync with a set of rules that a smart album
can't express.

Family photos:
    (any of `people`)
    AND (no named people other than `people` and `also_allowed`)
    AND (taken in the last `years` years)
    AND (in Photos' curated set for its event)
    AND (Photos' overall aesthetic score >= `family_min_overall_score`)

Outdoor photos, if `outdoor_enabled`: from the same years and curated set,
labelled "outdoor" by Photos, with no faces, none of `outdoor_exclude_labels`,
and an overall aesthetic score >= `outdoor_min_overall_score`.

Then repeats are cut down: one photo per quick sequence
(`same_moment_seconds`) and at most `max_per_event` per Photos event.

Finally, favourites from the same years are always added, and photos with the
keyword `exclude_keyword` are always left out.

Settings are read from config.toml next to this script (or --config PATH).
See config.example.toml for every setting.

The curated set and events are read straight from Photos' database, as
osxphotos doesn't provide them. Apple doesn't document those columns, so the
script stops with an error if a macOS update removes them.

Usage:
    update_family_album.py            # sync the album
    update_family_album.py --dry-run  # show what would change, touch nothing
    update_family_album.py --doctor   # check settings, names and permissions
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import os
import sys
import tomllib
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().with_name("config.toml")
BATCH_SIZE = 200  # photos per AppleScript call when adding


@dataclasses.dataclass(frozen=True)
class Config:
    """Settings from config.toml. Fields without a default are required."""

    album_name: str
    people: list[str]
    also_allowed: list[str] = dataclasses.field(default_factory=list)
    years: int = 4
    include_videos: bool = False

    curated_set_only: bool = True
    family_min_overall_score: float = 0.6

    outdoor_enabled: bool = True
    outdoor_min_overall_score: float = 0.6
    outdoor_exclude_labels: list[str] = dataclasses.field(
        default_factory=lambda: ["food", "dish", "meal", "people", "document", "text"]
    )
    outdoor_vehicle_labels: list[str] = dataclasses.field(
        default_factory=lambda: [
            "vehicle", "car", "machine", "watercraft", "boat", "ship",
            "motorcycle", "bicycle", "truck", "bus", "train", "aircraft",
        ]
    )
    outdoor_scenery_labels: list[str] = dataclasses.field(
        default_factory=lambda: [
            "landscape", "horizon", "hill", "mountain", "mountain range", "cliff",
            "sea", "ocean", "shore", "beach", "coast", "lake", "river", "waterfall",
            "forest", "desert", "wilderness", "skyline", "sunset", "sunrise",
        ]
    )

    same_moment_seconds: int = 10
    max_per_event: int = 5

    always_include_favourites: bool = True
    exclude_keyword: str = "not-in-album"


# Field type (as written in the annotation) -> accepted TOML value types
_TYPES = {"str": (str,), "int": (int,), "float": (int, float), "bool": (bool,), "list[str]": (list,)}
_SCORES = ("family_min_overall_score", "outdoor_min_overall_score")
_NOT_NEGATIVE = ("same_moment_seconds", "max_per_event")


def load_config(path: Path) -> Config:
    """Read and check config.toml. Stops with a message on any problem."""
    if not path.exists():
        example = path.with_name("config.example.toml")
        fail(f"No settings file at {path}. Copy {example.name} to {path.name} "
             "and fill in your People names.")
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        fail(f"{path} isn't valid TOML: {e}")

    fields = {f.name: f for f in dataclasses.fields(Config)}
    problems = [f"Unknown setting '{k}'." for k in data if k not in fields]
    for name, f in fields.items():
        required = f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
        if name not in data:
            if required:
                problems.append(f"Missing required setting '{name}'.")
            continue
        value = data[name]
        # bool is a kind of int in Python, so reject it explicitly for numbers
        wrong_type = not isinstance(value, _TYPES[f.type]) or (
            isinstance(value, bool) and f.type != "bool"
        )
        if f.type == "list[str]" and not wrong_type:
            wrong_type = not all(isinstance(v, str) for v in value)
        if wrong_type:
            problems.append(f"'{name}' should be {f.type}, not {value!r}.")
        elif name in _SCORES and not 0 <= value <= 1:
            problems.append(f"'{name}' should be between 0 and 1, not {value}.")
        elif name in _NOT_NEGATIVE and value < 0:
            problems.append(f"'{name}' can't be negative.")
        elif name == "years" and value < 1:
            problems.append("'years' should be at least 1.")
        elif name in ("people", "album_name") and not value:
            problems.append(f"'{name}' can't be empty.")
    if problems:
        fail(f"Problems in {path}:\n    " + "\n    ".join(problems))
    return Config(**data)


def log(msg: str) -> None:
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {msg}", flush=True)


def fail(msg: str, code: int = 6) -> None:
    log(f"ERROR: {msg}")
    sys.exit(code)


def years_ago(n: int) -> dt.datetime:
    now = dt.datetime.now()
    try:
        return now.replace(year=now.year - n)
    except ValueError:  # 29 Feb -> 28 Feb
        return now.replace(year=now.year - n, day=28)


def permission_hint() -> str:
    exe = os.path.realpath(sys.executable)
    return (
        "Could not read the Photos library. In System Settings > Privacy & "
        "Security > Full Disk Access, allow the app that started this script: "
        "your terminal app (Terminal, iTerm2) when run by hand, or this Python "
        f"binary when run by launchd:\n    {exe}"
    )


def open_db():
    import osxphotos

    try:
        return osxphotos.PhotosDB()
    except (PermissionError, OSError) as e:
        log(f"ERROR: {e}")
        log(permission_hint())
        sys.exit(2)


def resolve_people(wanted: list[str], available: list[str]) -> list[str]:
    """Map configured names to exact People names in the library.

    A first name such as "Sam" also matches "Sam Smith" if that's the only
    person it could mean.
    """
    resolved, problems = [], []
    for w in wanted:
        wl = w.casefold()
        exact = [p for p in available if p.casefold() == wl]
        if exact:
            resolved.append(exact[0])
            continue
        prefix = [p for p in available if p.casefold().startswith(wl + " ")]
        if len(prefix) == 1:
            resolved.append(prefix[0])
        elif not prefix:
            problems.append(f"No person named '{w}' in Photos.")
        else:
            problems.append(f"'{w}' is ambiguous: {', '.join(sorted(prefix))}.")
    if problems:
        for p in problems:
            log(f"ERROR: {p}")
        log("People in this library: " + ", ".join(sorted(available)))
        sys.exit(3)
    return resolved


UNNAMED = "_UNKNOWN_"  # osxphotos' name for a face with no person set
CURATED_COLUMN = "ZHIGHLIGHTBEINGSUMMARYASSETS"  # set if in the event's curated set
EVENT_COLUMN = "ZHIGHLIGHTBEINGASSETS"  # id of the event the photo belongs to


def read_events(db) -> tuple[set[str], dict[str, int]]:
    """Photos in their event's curated set, and each photo's event id.

    Read straight from the Photos database, as osxphotos doesn't provide these.
    """
    import sqlite3

    con = sqlite3.connect(f"file:{db.db_path}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        table = "ZASSET" if "ZASSET" in tables else "ZGENERICASSET"
        columns = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        missing = [c for c in (CURATED_COLUMN, EVENT_COLUMN) if c not in columns]
        if missing:
            fail(f"{', '.join(missing)} missing from {table} in the Photos "
                 "database, so events can't be read. A macOS update has probably "
                 "changed it. Set curated_set_only = false and max_per_event = 0 "
                 "in config.toml to run without them.", code=4)
        curated, event_of = set(), {}
        for uuid, in_summary, event in con.execute(
            f"SELECT ZUUID, {CURATED_COLUMN}, {EVENT_COLUMN} FROM {table}"
        ):
            if in_summary is not None:
                curated.add(uuid)
            if event is not None:
                event_of[uuid] = event
        return curated, event_of
    finally:
        con.close()


def can_go_in_album(p) -> bool:
    if p.hidden or p.shared:
        return False
    if getattr(p, "syndicated", False) and not getattr(p, "saved_to_library", False):
        return False
    return True


def family_uuids(cfg, db, people, also_allowed, since, curated) -> dict[str, float]:
    """Matching family photos, with the score used to pick the best."""
    permitted = set(people) | set(also_allowed) | {UNNAMED}
    photos = db.photos(persons=people, from_date=since, movies=cfg.include_videos)
    keep: dict[str, float] = {}
    with_others = not_curated = low_overall = 0
    for p in photos:
        if not can_go_in_album(p):
            continue
        if not set(p.persons) <= permitted:
            with_others += 1
            continue
        if curated is not None and p.uuid not in curated:
            not_curated += 1
            continue
        if p.score.overall < cfg.family_min_overall_score:
            low_overall += 1
            continue
        keep[p.uuid] = p.score.overall
    log(f"{len(keep)} photos of {', '.join(people)} since {since:%d %b %Y}.")
    log(f"Left out {with_others} that also show people not on either list, "
        f"{not_curated} not in Photos' curated set, "
        f"{low_overall} with overall score below {cfg.family_min_overall_score}.")
    return keep


def outdoor_uuids(cfg, db, since, curated) -> dict[str, float]:
    """Matching outdoor photos, with the score used to pick the best."""
    exclude = set(cfg.outdoor_exclude_labels)
    vehicle = set(cfg.outdoor_vehicle_labels)
    scenery = set(cfg.outdoor_scenery_labels)
    keep: dict[str, float] = {}
    checked = labelled = 0
    for p in db.photos(from_date=since, movies=cfg.include_videos):
        if not can_go_in_album(p) or p.persons or p.screenshot:
            continue
        if curated is not None and p.uuid not in curated:
            continue
        checked += 1
        labels = set(p.labels_normalized)
        if labels:
            labelled += 1
        if "outdoor" not in labels or labels & exclude:
            continue
        # A vehicle photo stays only if it's also scenery (a boat on a lake)
        if labels & vehicle and not labels & scenery:
            continue
        if p.score.overall >= cfg.outdoor_min_overall_score:
            keep[p.uuid] = p.score.overall
    if checked and not labelled:
        # Labels come from Photos' search index. Without them every outdoor
        # photo would be removed from the album, so stop instead.
        fail(f"none of {checked} photos without people have Photos labels. "
             "Photos may still be indexing, or a macOS update has changed the "
             "search index. Set outdoor_enabled = false in config.toml to run "
             "without it.", code=5)
    log(f"{len(keep)} outdoor photos without people since {since:%d %b %Y} "
        f"(overall score >= {cfg.outdoor_min_overall_score}).")
    return keep


def thin_out(cfg, db, scores: dict[str, float], event_of: dict[str, int]) -> set[str]:
    """Keep the best photo from each quick sequence, then cap each event."""
    gap = cfg.same_moment_seconds
    photos = sorted((db.get_photo(u) for u in scores), key=lambda p: p.date)
    sequences: list[list] = []
    for p in photos:
        if sequences and gap and (p.date - sequences[-1][-1].date).total_seconds() <= gap:
            sequences[-1].append(p)
        else:
            sequences.append([p])
    best = [max(seq, key=lambda p: scores[p.uuid]).uuid for seq in sequences]

    by_event: dict = {}
    for u in best:
        # A photo with no event id is treated as an event of its own
        by_event.setdefault(event_of.get(u, u), []).append(u)
    keep = set()
    for uuids in by_event.values():
        uuids.sort(key=lambda u: scores[u], reverse=True)
        keep.update(uuids[: cfg.max_per_event] if cfg.max_per_event else uuids)
    log(f"Kept {len(keep)} of {len(scores)}: {len(scores) - len(best)} were repeats "
        f"within {gap}s, {len(best) - len(keep)} were over "
        f"{cfg.max_per_event} per event.")
    return keep


def target_uuids(cfg, db, people: list[str], also_allowed: list[str]) -> set[str]:
    since = years_ago(cfg.years)
    curated, event_of = read_events(db)
    if not cfg.curated_set_only:
        curated = None
    scores = family_uuids(cfg, db, people, also_allowed, since, curated)
    if cfg.outdoor_enabled:
        scores |= outdoor_uuids(cfg, db, since, curated)
    keep = thin_out(cfg, db, scores, event_of)

    if cfg.always_include_favourites:
        favourites = {
            p.uuid
            for p in db.photos(from_date=since, movies=cfg.include_videos)
            if p.favorite and can_go_in_album(p)
        }
        log(f"{len(favourites - keep)} favourites added that the other rules "
            f"left out ({len(favourites)} favourites in total).")
        keep |= favourites

    if cfg.exclude_keyword:
        excluded = {p.uuid for p in db.photos(keywords=[cfg.exclude_keyword])} & keep
        if excluded:
            log(f"Left out {len(excluded)} with the keyword '{cfg.exclude_keyword}'.")
        keep -= excluded
    return keep


def current_uuids(db, album_uuid: str) -> set[str]:
    for a in db.album_info:
        if a.uuid == album_uuid:
            return {p.uuid for p in a.photos}
    return set()  # album is newer than the db snapshot, so it's empty


def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def sync(cfg: Config, dry_run: bool) -> None:
    import photoscript

    db = open_db()
    people = resolve_people(cfg.people, db.persons)
    also_allowed = resolve_people(cfg.also_allowed, db.persons)
    want = target_uuids(cfg, db, people, also_allowed)

    lib = photoscript.PhotosLibrary()
    album = lib.album(cfg.album_name, top_level=True) or lib.album(cfg.album_name)
    if album is None:
        log(f"Album '{cfg.album_name}' doesn't exist yet; creating it.")
        if dry_run:
            log(f"[dry run] would create album and add {len(want)} photos.")
            return
        album = lib.create_album(cfg.album_name)
        have: set[str] = set()
    else:
        have = current_uuids(db, album.uuid)

    to_add = sorted(want - have)
    to_remove = sorted(have - want)
    log(f"Album has {len(have)}; adding {len(to_add)}, removing {len(to_remove)}.")

    if dry_run or (not to_add and not to_remove):
        return

    if to_remove:
        # Photos' AppleScript can't remove from an album, so photoscript
        # rebuilds the album (same name, same folder) without these photos.
        album = album.remove([photoscript.Photo(u) for u in to_remove])
        log(f"Removed {len(to_remove)} photos that no longer match.")

    added = 0
    for batch in chunks(to_add, BATCH_SIZE):
        photos = []
        for u in batch:
            try:
                photos.append(photoscript.Photo(u))
            except ValueError:
                pass  # deleted since the db was read
        if photos:
            album.add(photos)
            added += len(photos)
    if added:
        log(f"Added {added} photos.")
    log("Done.")


def doctor(cfg: Config, config_path: Path) -> None:
    log(f"Python: {os.path.realpath(sys.executable)}")
    log(f"Settings: {config_path}")
    db = open_db()
    log(f"Library: {db.library_path}")
    log("People: " + ", ".join(sorted(db.persons)))
    log("Matched: " + ", ".join(resolve_people(cfg.people, db.persons)))
    log("Also allowed: " + ", ".join(resolve_people(cfg.also_allowed, db.persons)))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    ap.add_argument("--dry-run", action="store_true", help="report changes only")
    ap.add_argument("--doctor", action="store_true", help="check settings, names and access")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG,
                    help=f"settings file (default: {DEFAULT_CONFIG.name} next to this script)")
    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.doctor:
        doctor(cfg, args.config)
    else:
        sync(cfg, args.dry_run)


if __name__ == "__main__":
    main()
