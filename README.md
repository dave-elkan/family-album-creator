# family-album-creator

Keeps an Apple Photos album in sync with rules that a smart album can't
express, then runs weekly on a Mac using launchd.

A photo goes in the album if it was taken in the last few years and either:

- **Family:** it shows at least one of your chosen people, every other named
  person in it is on an allowed list, Photos picked it for the event's curated
  summary, and its aesthetic score is high enough; or
- **Outdoor:** it has no faces, Photos labels it "outdoor" (and not food,
  documents and so on), and its aesthetic score is high enough.

Bursts and retakes are cut to the best photo, and each Photos event keeps at
most a few. Favourites are always included, and photos with the keyword
`not-in-album` are always left out, so you can adjust the album from Photos on
your phone.

It uses [osxphotos](https://github.com/RhetTbull/osxphotos) to read the
library and photoscript (installed with osxphotos) to change the album.

## Setup

Needs macOS, the Photos app and [uv](https://docs.astral.sh/uv/)
(`brew install uv`).

```sh
cp config.example.toml config.toml   # then edit config.toml
uv venv --python 3.12 .venv
VIRTUAL_ENV=.venv uv pip install osxphotos
```

`config.example.toml` explains every setting. `config.toml` holds your People
names and is not committed.

### Permissions

The script reads the Photos library directly, which macOS only allows with
Full Disk Access. When you run it from a terminal, the terminal app needs it:
System Settings > Privacy & Security > Full Disk Access, then restart the
terminal. The first real run also asks whether the terminal may control Photos.

## Running it by hand

```sh
.venv/bin/python update_family_album.py --doctor    # check settings, names and access
.venv/bin/python update_family_album.py --dry-run   # show what would change
.venv/bin/python update_family_album.py             # create or update the album
```

`--doctor` lists every People name in your library, which helps when filling
in `config.toml`.

## Running it weekly

```sh
./install.sh
```

This copies the script and `config.toml` to `~/.local/share/family-album`,
makes a separate Python environment there, and adds a launchd job that runs
every Sunday at 07:00 (or on wake, if the Mac was asleep). Re-run it after
changing the script or `config.toml`.

launchd runs Python directly, so that Python binary needs its own Full Disk
Access; the installer prints its path. Then start the first run by hand while
you're at the Mac, so you can allow it to control Photos:

```sh
launchctl kickstart gui/$UID/niji.family-album
tail -f ~/Library/Logs/family-album.log
```

## Things to know

- **Removing photos recreates the album.** Photos' AppleScript can't remove
  photos from an album, so when photos need removing the album is rebuilt with
  the same name, in the same folder.
- **Some data comes from undocumented parts of the Photos database.** The
  curated set and events aren't available through osxphotos, so they're read
  from Photos' database directly. If a macOS update changes it, the script
  stops with an error instead of emptying the album, and says which setting to
  turn off.
- **Photos' choices change over time.** Photos keeps re-analysing the library,
  so its curated sets and scores can change, and a weekly run may add or
  remove some older photos.
- **Shared album photos aren't included.** They aren't part of your library
  and Photos doesn't give them faces, labels or scores.
