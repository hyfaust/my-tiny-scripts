#!/usr/bin/env python3
"""Split an audio file into per-track files according to a CUE sheet (no re-encode).

Reads a CUE sheet (TRACK/INDEX boundaries) and splits the referenced audio
file into one file per track. The audio is never re-encoded: by default the
source container is reused with ffmpeg stream copy (-c copy), so codec,
sample rate and channels stay identical to the source; only the bytes are
trimmed. Use --ext to output to a different container (e.g. --ext flac);
when the container changes the audio is losslessly re-encapsulated, not
transcoded.

CUE time convention (verified against the EAC log TOC for this project):
    INDEX n mm:ss:ff  ->  total = mm*60 + ss + ff/100 seconds
where ff is hundredths of a second (e.g. INDEX 04:10:46 == 4:10.46 s).

Output naming:
    Uses the track TITLE from the CUE (Windows-unsafe characters are
    replaced by "_"), falling back to "Track NN". The output extension
    defaults to the source file's extension.

Metadata:
    CUE metadata is written into the output file:
        Album level:   TITLE, PERFORMER, REM DATE, REM GENRE, REM COMMENT
        Track level:   TITLE, PERFORMER, REM COMPOSER
    Plus track number (NN/Total). Note: the WAV container (RIFF INFO) has
    limited support for non-ASCII metadata (e.g. Japanese); FLAC shows all
    tags correctly in Windows Explorer.

Usage examples:
    python split_cue.py                      # split unique .cue in cwd, same container as source
    python split_cue.py --cue album.cue --out ./split
    python split_cue.py --out split_flac --ext flac   # output to FLAC with full metadata

Requirements:
    ffmpeg and ffprobe on PATH (or in known install locations).
"""

import argparse
import os
import re
import shutil
import subprocess
import sys

BAD_CHARS = '<>:"/\\|?*'
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def die(msg):
    sys.stderr.write("error: %s\n" % msg)
    sys.exit(1)


def find_unique_cue(cwd=None):
    cwd = cwd or os.getcwd()
    cues = [f for f in os.listdir(cwd) if f.lower().endswith(".cue")]
    if len(cues) == 0:
        die("no .cue file found in %s" % cwd)
    if len(cues) > 1:
        die("multiple .cue files found: %s" % ", ".join(sorted(cues)))
    return os.path.join(cwd, cues[0])


def cue_time_to_seconds(tok):
    """mm:ss:ff -> seconds, ff = hundredths of a second."""
    mm, ss, ff = tok.split(":")
    return int(mm) * 60 + int(ss) + int(ff) / 100.0


def sanitize(name):
    return "".join(c if c not in BAD_CHARS else "_" for c in name).strip()


def _parse_quoted(prefix, line):
    m = re.match(r'%s\s+"([^"]*)"$' % prefix, line, re.IGNORECASE)
    return m.group(1) if m else None


def parse_cue(path):
    album_meta = {}
    tracks = []
    cur = None
    source_path = None
    fmt = None
    total_tracks = 0

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            upper = line.upper()

            if upper.startswith("REM "):
                rem = line[4:].strip()
                m = re.match(r'(\w+)\s+"([^"]*)"$', rem, re.IGNORECASE)
                if m:
                    key = m.group(1).lower()
                    val = m.group(2)
                else:
                    m2 = re.match(r'(\w+)\s+(.*)', rem, re.IGNORECASE)
                    if not m2:
                        continue
                    key = m2.group(1).lower()
                    val = m2.group(2).strip()
                target = album_meta if cur is None else cur
                target.setdefault(key, val)
                continue

            if upper.startswith("FILE "):
                rest = line[5:].strip()
                m = re.match(r'"([^"]+)"\s+(\S+)', rest)
                if not m:
                    die("cannot parse FILE line: %r" % line)
                source_path = m.group(1)
                fmt = m.group(2)
                cur = None
                continue

            if upper.startswith("TRACK "):
                parts = line.split()
                num = int(parts[1])
                cur = {"number": num, "title": None, "performer": None,
                       "composer": None, "index": None}
                tracks.append(cur)
                continue

            if cur is None:
                # Album-level fields (before first TRACK)
                if upper.startswith("TITLE "):
                    v = _parse_quoted("TITLE", line)
                    if v:
                        album_meta.setdefault("title", v)
                elif upper.startswith("PERFORMER "):
                    v = _parse_quoted("PERFORMER", line)
                    if v:
                        album_meta.setdefault("performer", v)
                continue

            # Track-level fields
            if upper.startswith("TITLE "):
                v = _parse_quoted("TITLE", line)
                if v:
                    cur["title"] = v
            elif upper.startswith("PERFORMER "):
                v = _parse_quoted("PERFORMER", line)
                if v:
                    cur["performer"] = v
            elif upper.startswith("INDEX ") and cur.get("index") is None:
                parts = line.split()
                if len(parts) >= 3 and parts[1] == "01":
                    cur["index"] = cue_time_to_seconds(parts[2])

    if source_path is None:
        die("no FILE entry found in CUE")
    total_tracks = len(tracks)
    for tr in tracks:
        tr["total"] = total_tracks
    source_path = os.path.join(os.path.dirname(path), source_path)
    return source_path, fmt, album_meta, tracks


def probe_duration(src):
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", src],
        capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def build_metadata(tr, album_meta):
    md = []

    def add(key, val):
        if val:
            md.extend(["-metadata", "%s=%s" % (key, val)])

    add("title", tr.get("title"))
    add("artist", tr.get("performer"))
    add("composer", tr.get("composer") or album_meta.get("composer"))
    add("album", album_meta.get("title"))
    add("album_artist", album_meta.get("performer"))
    add("date", album_meta.get("date"))
    add("genre", album_meta.get("genre"))
    add("comment", album_meta.get("comment"))

    num = tr.get("number")
    total = tr.get("total")
    if num is not None:
        add("track", "%d/%d" % (num, total) if total else str(num))
    return md


def split_track(src, out, start, length, metadata, copy):
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
           "-y", "-ss", str(start), "-i", src, "-t", str(length)]
    if copy:
        cmd += ["-c", "copy"]
    cmd += ["-map", "0:a:0?"] + metadata + [out]
    subprocess.run(cmd, check=True)


def main():
    ap = argparse.ArgumentParser(
    description="Split an audio file into per-track files from a CUE sheet (no re-encode).",
    epilog="Examples:\n"
           "  python %(prog)s                              # split unique .cue in cwd, same container as source\n"
           "  python %(prog)s --cue album.cue --out ./split\n"
           "  python %(prog)s --out split_flac --ext flac      # output to FLAC with full metadata",
    formatter_class=argparse.RawDescriptionHelpFormatter,
)
    ap.add_argument("--cue", metavar="PATH",
                    help="path to CUE file. Default: the unique .cue file in the current working directory.")
    ap.add_argument("--out", metavar="DIR", default=".",
                    help="output directory for the split track files (default: current directory).")
    ap.add_argument("--ext", metavar="EXT",
                    help="output container extension, e.g. flac, wav, m4a. Default: same extension as "
                         "the source audio file. Use --ext flac for full metadata display in Windows Explorer.")
    args = ap.parse_args()

    cue_path = args.cue or find_unique_cue()
    outdir = args.out
    os.makedirs(outdir, exist_ok=True)

    global FFMPEG, FFPROBE
    if FFMPEG is None:
        die("ffmpeg not found (PATH)")
    if FFPROBE is None:
        die("ffprobe not found (PATH)")

    src, fmt, album_meta, tracks = parse_cue(cue_path)
    if not os.path.isfile(src):
        die("source file not found: %s" % src)

    total = probe_duration(src)
    print("source : %s" % src)
    print("duration: %.3f s" % total)
    if album_meta:
        print("album  : %s" % album_meta)

    if args.ext:
        ext = args.ext if args.ext.startswith(".") else "." + args.ext
    else:
        ext = os.path.splitext(src)[1] or ".wav"
    same_container = (ext.lower() == os.path.splitext(src)[1].lower())
    print("output : %s (stream copy=%s)" % (ext, same_container))
    done = 0
    for i, tr in enumerate(tracks):
        start = tr.get("index")
        if start is None:
            print("skip track %d: no INDEX" % tr["number"])
            continue
        if i + 1 < len(tracks) and tracks[i + 1].get("index") is not None:
            end = tracks[i + 1]["index"]
        else:
            end = total
        length = end - start
        if length <= 0:
            print("skip track %d: non-positive length" % tr["number"])
            continue
        title = tr.get("title")
        name = sanitize(title) if title else "Track %02d" % tr["number"]
        out = os.path.join(outdir, name + ext)
        metadata = build_metadata(tr, album_meta)
        print("track %02d %-24s %7.3f -> %7.3f  (len %.3f) -> %s" % (
            tr["number"], title or "(no title)", start, end, length, out))
        split_track(src, out, start, length, metadata, same_container)
        done += 1

    print("split %d track(s) into %s" % (done, outdir))


if __name__ == "__main__":
    main()
