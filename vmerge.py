#!/usr/bin/env python3
"""
vmerge - merge N video files into one, optionally cutting time ranges.

Source files are NEVER modified: every step reads the inputs and writes to a
temporary working directory; the final file is moved into place at the end.

Requires `ffmpeg` and `ffprobe` on PATH, plus PyYAML.

Usage examples
--------------
  # Read the job from ./vmerge.yml (or ./vmerge.yaml) - fails if missing
  vmerge.py

  # Show the plan without running ffmpeg
  vmerge.py --dry-run

  # Ad-hoc job from the command line instead (no YAML is read):
  # --cut/--keep apply to the most recent -i
  vmerge.py -i part1.mp4 --cut 5:30-6:00 -i part2.mp4 -o merged.mp4

Time format
-----------
  SS[.ms] | MM:SS[.ms] | HH:MM:SS[.ms]     e.g. 90, 5:30, 1:05:30.5
  A range is START-END; either side may be empty ("-1:00" = from start,
  "5:30-" = until the end of the video).
  NOTE: a bare number is *seconds*, so "6" means 0:06, not 6:00.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

Range = tuple[float, float]


# --------------------------------------------------------------------------- #
# Time parsing
# --------------------------------------------------------------------------- #
def parse_time(value) -> float:
    """Parse SS / MM:SS / HH:MM:SS (with optional fractions) into seconds.

    Ints/floats are taken as seconds. (PyYAML turns unquoted 5:30 into the
    sexagesimal int 330, which is also seconds, so that works too.)
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value < 0:
            raise ValueError(f"negative time: {value}")
        return float(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"invalid time: {value!r}")
    parts = value.strip().split(":")
    if len(parts) > 3:
        raise ValueError(f"invalid time: {value!r}")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"invalid time: {value!r}") from None
    if any(n < 0 for n in nums):
        raise ValueError(f"negative time: {value!r}")
    seconds = 0.0
    for n in nums:
        seconds = seconds * 60 + n
    return seconds


def fmt_time(seconds: float) -> str:
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}"


def parse_range_str(text: str) -> tuple[float | None, float | None]:
    if "-" not in text:
        raise ValueError(f"range must be START-END, got {text!r}")
    start_s, end_s = text.split("-", 1)
    start = parse_time(start_s) if start_s.strip() else None
    end = parse_time(end_s) if end_s.strip() else None
    return start, end


def parse_range_obj(obj) -> tuple[float | None, float | None]:
    """Accept {start:, end:} mappings, [start, end] lists or 'START-END' strings."""
    if isinstance(obj, str):
        return parse_range_str(obj)
    if isinstance(obj, dict):
        unknown = set(obj) - {"start", "end"}
        if unknown:
            raise ValueError(f"unknown range keys: {sorted(unknown)}")
        start = parse_time(obj["start"]) if obj.get("start") is not None else None
        end = parse_time(obj["end"]) if obj.get("end") is not None else None
        return start, end
    if isinstance(obj, (list, tuple)) and len(obj) == 2:
        start = parse_time(obj[0]) if obj[0] is not None else None
        end = parse_time(obj[1]) if obj[1] is not None else None
        return start, end
    raise ValueError(f"invalid range: {obj!r}")


# --------------------------------------------------------------------------- #
# Job model
# --------------------------------------------------------------------------- #
@dataclass
class VideoSpec:
    path: Path
    cut: list[tuple[float | None, float | None]] = field(default_factory=list)
    keep: list[tuple[float | None, float | None]] = field(default_factory=list)


@dataclass
class Settings:
    width: int | None = None       # default: taken from first video
    height: int | None = None
    fps: float | None = None
    vcodec: str = "libx264"
    crf: int = 18
    preset: str = "medium"
    acodec: str = "aac"
    abitrate: str = "192k"
    reencode: bool = True          # False = stream copy (fast, keyframe-accurate only)


@dataclass
class Job:
    output: Path | None
    videos: list[VideoSpec]
    settings: Settings


CONFIG_NAMES = ("vmerge.yml", "vmerge.yaml")


def find_config(directory: Path) -> Path:
    """Return ./vmerge.yml or ./vmerge.yaml; error if none or both exist."""
    found = [directory / n for n in CONFIG_NAMES if (directory / n).exists()]
    if not found:
        raise ValueError(f"no {' or '.join(CONFIG_NAMES)} found in "
                         f"{directory.resolve()}")
    if len(found) > 1:
        raise ValueError(f"both {' and '.join(CONFIG_NAMES)} exist in "
                         f"{directory.resolve()}; keep only one")
    if not found[0].is_file():
        raise ValueError(f"{found[0]} is not a regular file")
    return found[0]


def load_yaml_job(path: Path) -> Job:
    try:
        import yaml  # type: ignore
    except ImportError:
        sys.exit("error: PyYAML is required (pip install PyYAML "
                 "or dnf install python3-pyyaml)")
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except OSError as exc:
        raise ValueError(f"cannot open {path}: {exc.strerror or exc}") from None
    except yaml.YAMLError as exc:
        raise ValueError(f"cannot parse {path}: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path}: YAML root must be a mapping")

    base = path.parent  # relative paths in YAML are relative to the YAML file
    videos: list[VideoSpec] = []
    for i, item in enumerate(data.get("videos") or []):
        if isinstance(item, str):
            item = {"path": item}
        if not isinstance(item, dict) or "path" not in item:
            raise ValueError(f"videos[{i}]: needs a 'path'")
        p = Path(os.path.expanduser(str(item["path"])))
        if not p.is_absolute():
            p = base / p
        videos.append(VideoSpec(
            path=p,
            cut=[parse_range_obj(r) for r in (item.get("cut") or [])],
            keep=[parse_range_obj(r) for r in (item.get("keep") or [])],
        ))

    s = data.get("settings") or {}
    settings = Settings()
    for key, val in s.items():
        if not hasattr(settings, key):
            raise ValueError(f"unknown setting: {key}")
        setattr(settings, key, val)

    output = data.get("output")
    if output is not None:
        output = Path(os.path.expanduser(str(output)))
        if not output.is_absolute():
            output = base / output
    return Job(output=output, videos=videos, settings=settings)


# --------------------------------------------------------------------------- #
# ffprobe / ffmpeg helpers
# --------------------------------------------------------------------------- #
@dataclass
class ProbeInfo:
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool


def require_tools() -> None:
    missing = [t for t in ("ffmpeg", "ffprobe") if shutil.which(t) is None]
    if missing:
        sys.exit(f"error: missing required tool(s): {', '.join(missing)}")


def probe(path: Path) -> ProbeInfo:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", str(path)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}:\n{res.stderr.strip()}")
    info = json.loads(res.stdout)
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v is None:
        raise RuntimeError(f"{path}: no video stream found")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)

    duration = info.get("format", {}).get("duration") or v.get("duration")
    if duration is None:
        raise RuntimeError(f"{path}: could not determine duration")

    fps = 30.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        rate = v.get(key, "0/0")
        try:
            num, den = (float(x) for x in rate.split("/"))
            if num > 0 and den > 0:
                fps = num / den
                break
        except ValueError:
            pass

    return ProbeInfo(duration=float(duration), width=int(v["width"]),
                     height=int(v["height"]), fps=fps, has_audio=has_audio)


def run_ffmpeg(args: list[str], verbose: bool) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-nostdin",
           "-loglevel", "info" if verbose else "error", *args]
    if verbose:
        print("  $ " + " ".join(_q(a) for a in cmd), file=sys.stderr)
    res = subprocess.run(cmd)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg exited with status {res.returncode}")


def _q(s: str) -> str:
    return s if s and all(c.isalnum() or c in "-_./:=+,@" for c in s) else repr(s)


# --------------------------------------------------------------------------- #
# Segment computation
# --------------------------------------------------------------------------- #
def resolve(r: tuple[float | None, float | None], duration: float) -> Range:
    start = 0.0 if r[0] is None else min(r[0], duration)
    end = duration if r[1] is None else min(r[1], duration)
    return start, end


def subtract(ranges: list[Range], hole: Range) -> list[Range]:
    out: list[Range] = []
    hs, he = hole
    for s, e in ranges:
        if he <= s or hs >= e:      # no overlap
            out.append((s, e))
            continue
        if hs > s:
            out.append((s, hs))
        if he < e:
            out.append((he, e))
    return out


def compute_segments(spec: VideoSpec, duration: float,
                     min_len: float = 0.05) -> list[Range]:
    """Segments to keep, in playback order.

    - `keep` (optional): only these ranges are used, in the order listed.
    - `cut`  (optional): these ranges are removed.
    """
    for r in spec.keep + spec.cut:
        s, e = resolve(r, duration)
        if r[0] is not None and r[1] is not None and r[1] <= r[0]:
            raise ValueError(f"{spec.path.name}: range end must be after start "
                             f"({fmt_time(r[0])} - {fmt_time(r[1])})")
        if r[0] is not None and r[0] >= duration:
            print(f"warning: {spec.path.name}: range starting at {fmt_time(r[0])} "
                  f"is past the end of the video ({fmt_time(duration)})",
                  file=sys.stderr)

    segments = ([resolve(r, duration) for r in spec.keep]
                if spec.keep else [(0.0, duration)])
    for r in spec.cut:
        segments = subtract(segments, resolve(r, duration))
    return [(s, e) for s, e in segments if e - s >= min_len]


# --------------------------------------------------------------------------- #
# Encoding
# --------------------------------------------------------------------------- #
def encode_segment(src: Path, info: ProbeInfo, seg: Range, dst: Path,
                   st: Settings, width: int, height: int, fps: float,
                   verbose: bool) -> None:
    start, end = seg
    dur = end - start
    args = ["-y", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src)]

    if not st.reencode:
        args += ["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                 "-avoid_negative_ts", "make_zero", str(dst)]
        run_ffmpeg(args, verbose)
        return

    if not info.has_audio:
        # add silent audio so every segment has the same stream layout
        args += ["-f", "lavfi", "-t", f"{dur:.3f}",
                 "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    vf = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
          f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
          f"fps={fps:.6g},format=yuv420p")
    args += [
        "-map", "0:v:0", "-map", "0:a:0" if info.has_audio else "1:a:0",
        "-vf", vf,
        "-c:v", st.vcodec, "-crf", str(st.crf), "-preset", st.preset,
        "-c:a", st.acodec, "-b:a", st.abitrate, "-ar", "48000", "-ac", "2",
        "-shortest", "-movflags", "+faststart", str(dst),
    ]
    run_ffmpeg(args, verbose)


def concat(parts: list[Path], dst: Path, workdir: Path, verbose: bool) -> None:
    list_file = workdir / "concat.txt"
    with list_file.open("w", encoding="utf-8") as fh:
        for p in parts:
            escaped = str(p.resolve()).replace("'", "'\\''")
            fh.write(f"file '{escaped}'\n")
    run_ffmpeg(["-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
                "-map", "0", "-c", "copy", "-movflags", "+faststart", str(dst)],
               verbose)


# --------------------------------------------------------------------------- #
# Main flow
# --------------------------------------------------------------------------- #
def run_job(job: Job, overwrite: bool, dry_run: bool, verbose: bool,
            tmpdir: Path | None) -> int:
    if not job.videos:
        sys.exit("error: no input videos given")
    if job.output is None:
        sys.exit("error: no output file given (use -o or 'output:' in YAML)")

    output = job.output.expanduser()
    out_real = output.resolve()

    for v in job.videos:
        if not v.path.is_file():
            sys.exit(f"error: input not found: {v.path}")
        if v.path.resolve() == out_real:
            sys.exit(f"error: output {output} is the same file as an input; "
                     "refusing to overwrite source files")
    if output.exists() and not overwrite and not dry_run:
        sys.exit(f"error: {output} already exists (use --overwrite)")

    require_tools()

    st = job.settings
    probes = [probe(v.path) for v in job.videos]
    width = int(st.width or probes[0].width)
    height = int(st.height or probes[0].height)
    # yuv420p / libx264 require even dimensions
    width -= width % 2
    height -= height % 2
    fps = float(st.fps or probes[0].fps)

    plan: list[tuple[VideoSpec, ProbeInfo, list[Range]]] = []
    total = 0.0
    print(f"Output: {output}")
    if st.reencode:
        print(f"Target: {width}x{height} @ {fps:.3f} fps, {st.vcodec}/crf {st.crf}, "
              f"{st.acodec} {st.abitrate}")
    else:
        print("Mode:   stream copy (cuts snap to keyframes; inputs must share codecs)")
    for v, info in zip(job.videos, probes):
        segs = compute_segments(v, info.duration)
        plan.append((v, info, segs))
        print(f"\n{v.path}  [{fmt_time(info.duration)}, {info.width}x{info.height}"
              f", {info.fps:.3f} fps{'' if info.has_audio else ', no audio'}]")
        if not segs:
            print("  (nothing left after cuts - skipped)")
        for s, e in segs:
            print(f"  keep {fmt_time(s)} -> {fmt_time(e)}  ({e - s:.2f}s)")
            total += e - s
    print(f"\nResulting duration: ~{fmt_time(total)}")

    if total <= 0:
        sys.exit("error: nothing to output after applying cuts")
    if dry_run:
        return 0

    out_parent = output.parent if str(output.parent) else Path(".")
    out_parent.mkdir(parents=True, exist_ok=True)
    work_base = tmpdir or out_parent  # default next to output: avoids small tmpfs /tmp
    with tempfile.TemporaryDirectory(prefix=".vmerge-", dir=work_base) as wd:
        workdir = Path(wd)
        parts: list[Path] = []
        n = sum(len(s) for _, _, s in plan)
        idx = 0
        for v, info, segs in plan:
            for seg in segs:
                idx += 1
                part = workdir / f"part{idx:04d}.mp4"
                print(f"[{idx}/{n}] encoding {v.path.name} "
                      f"{fmt_time(seg[0])} -> {fmt_time(seg[1])}")
                encode_segment(v.path, info, seg, part, st, width, height, fps,
                               verbose)
                parts.append(part)

        print("Concatenating...")
        merged = workdir / ("merged" + (output.suffix or ".mp4"))
        if len(parts) == 1:
            merged = parts[0]
        else:
            concat(parts, merged, workdir, verbose)
        shutil.move(str(merged), str(output))

    print(f"Done: {output}")
    return 0


class InputAction(argparse.Action):
    """-i FILE starts a new video entry."""
    def __call__(self, parser, ns, value, option_string=None):
        vids = getattr(ns, "videos", None) or []
        vids.append(VideoSpec(path=Path(value).expanduser()))
        ns.videos = vids


class RangeAction(argparse.Action):
    """--cut / --keep RANGE attaches to the most recent -i."""
    def __call__(self, parser, ns, value, option_string=None):
        vids = getattr(ns, "videos", None)
        if not vids:
            parser.error(f"{option_string} must come after an -i INPUT")
        try:
            rng = parse_range_str(value)
        except ValueError as exc:
            parser.error(str(exc))
        getattr(vids[-1], self.dest).append(rng)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vmerge",
        description="Merge N videos into one, optionally cutting time ranges. "
                    "Source files are never modified.",
        epilog="Without -i, the job is read from ./vmerge.yml or ./vmerge.yaml "
               "(error if missing). "
               "Times: SS | MM:SS | HH:MM:SS (bare numbers are seconds). "
               "Ranges: START-END, e.g. 5:30-6:00, 5:30- (to end), -0:10 (from start).",
    )
    p.add_argument("-i", "--input", action=InputAction, dest="videos",
                   metavar="FILE",
                   help="input video (repeatable, order preserved); when given, "
                        "vmerge.yml is NOT read")
    p.add_argument("--cut", action=RangeAction, dest="cut", metavar="RANGE",
                   help="remove RANGE from the preceding -i (repeatable)")
    p.add_argument("--keep", action=RangeAction, dest="keep", metavar="RANGE",
                   help="keep only RANGE(s) of the preceding -i (repeatable)")
    p.add_argument("-o", "--output", type=Path, help="output file (overrides YAML)")
    p.add_argument("--overwrite", action="store_true",
                   help="overwrite output if it exists")
    p.add_argument("--dry-run", action="store_true",
                   help="print the plan, do not run ffmpeg encodes")
    p.add_argument("--no-reencode", action="store_true",
                   help="stream copy: very fast, but cuts snap to keyframes and "
                        "all inputs must have identical codecs/resolution")
    p.add_argument("--width", type=int, help="output width (default: first video)")
    p.add_argument("--height", type=int, help="output height (default: first video)")
    p.add_argument("--fps", type=float, help="output fps (default: first video)")
    p.add_argument("--vcodec", help="video encoder (default libx264)")
    p.add_argument("--crf", type=int, help="quality, lower = better (default 18)")
    p.add_argument("--preset", help="encoder preset (default medium)")
    p.add_argument("--tmpdir", type=Path,
                   help="where to put intermediate files (default: next to output)")
    p.add_argument("-v", "--verbose", action="store_true", help="show ffmpeg output")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cli_videos: list[VideoSpec] = args.videos or []

    try:
        if cli_videos:
            job = Job(output=None, videos=cli_videos, settings=Settings())
        else:
            config = find_config(Path("."))
            print(f"Config: {config.resolve()}")
            job = load_yaml_job(config)

        if args.output:
            job.output = args.output
        st = job.settings
        if args.no_reencode:
            st.reencode = False
        for name in ("width", "height", "fps", "vcodec", "crf", "preset"):
            val = getattr(args, name)
            if val is not None:
                setattr(st, name, val)

        return run_job(job, args.overwrite, args.dry_run, args.verbose, args.tmpdir)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
