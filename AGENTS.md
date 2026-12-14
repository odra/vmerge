# vmerge

CLI tool that merges N video files into one, in order, optionally keeping or
removing time ranges from each. Thin Python wrapper around `ffmpeg`/`ffprobe`,
run inside a Fedora 45 container.

## Files

| File | Purpose |
|---|---|
| `vmerge.py` | The CLI (single file, stdlib + PyYAML). Installed as `/usr/local/bin/vmerge` in the image. |
| `Containerfile` | `quay.io/fedora/fedora:45` + RPM Fusion `ffmpeg` (needs libx264) + `python3-pyyaml`. Entrypoint is `vmerge`. |
| `vmerge.sh` | Host wrapper: builds the image if missing, runs it as the current user with `$PWD` mounted at the same path, forwards all args. |
| `Makefile` | `make build` (image), `make install` (wrapper → `~/.local/bin/vmerge`, with `SRC_DIR` pinned to this checkout), `clean`. |
| `example.yaml` | Annotated job file. |
| `requirements.txt` | Python dep + system dep install notes. |

## Hard rules

- **Source videos must never be modified.** Inputs are only read. All work
  goes into a `TemporaryDirectory` (next to the output by default), and the
  final file is moved into place. The script refuses if the output path equals
  any input, and refuses to replace an existing output without `--overwrite`.
  Keep these guarantees in any change.
- The dev environment has **no Python and no ffmpeg**. Code cannot be executed
  here; deliverables are source files. Runtime testing happens in the user's
  Fedora 45 container. Say so explicitly instead of claiming something was
  tested. `bash -n` is available for shell scripts.

## Semantics (common source of confusion)

- `cut:` = **remove** these ranges, keep the rest.
- `keep:` = use **only** these ranges, in the listed order. `cut` is then
  applied on top of `keep`.
- No `cut`/`keep` = whole video.
- A user once wrote `cut: 0:00-6:05` meaning "trim to 0:00-6:05" and got only
  the last 4 seconds of the clip. When helping write YAML, double-check the
  intent and suggest `--dry-run`.

## Config file discovery

- Without `-i`, vmerge **always** reads `./vmerge.yml` or `./vmerge.yaml` from
  the current working directory. There is no positional config argument.
- It fails with an error if neither file exists, if **both** exist (ambiguous),
  if the file can't be opened, or if it isn't valid YAML.
- With `-i` (ad-hoc CLI job), no YAML is read at all.
- `example.yaml` is documentation only. It is not picked up automatically.

## Time format

`SS`, `MM:SS`, `HH:MM:SS`, fractions allowed. A bare number is **seconds**
(`6` = 0:06). Ranges are `START-END`; either side may be empty (`5:30-` = to
the end). In YAML, ranges can be `{start, end}`, `[start, end]` or a
`"START-END"` string. Times should be quoted. Unquoted `5:30` is parsed by
PyYAML as the base-60 int 330, which happens to be the correct number of seconds.
Relative paths in YAML resolve against the YAML file's directory.

## Pipeline (`run_job`)

1. `ffprobe` each input (duration, size, fps, audio present?).
2. `compute_segments` → list of `(start, end)` kept ranges per video.
3. Print plan (always; `--dry-run` stops here).
4. Encode each segment to `partNNNN.mp4`: input-side `-ss`/`-t` (frame
   accurate), scale+pad to target WxH (default: first video, forced even),
   fixed fps, yuv420p, libx264/aac 48 kHz stereo. Inputs without audio get
   `anullsrc` silence so all parts share a stream layout.
5. Concat demuxer with `-c copy` → move to output.

`--no-reencode` / `settings.reencode: false` stream-copies instead: fast, but
cuts snap to keyframes and inputs must share codecs/resolution.

## Container / wrapper notes

- Fedora's `ffmpeg-free` lacks libx264; the Containerfile uses RPM Fusion and
  the build fails fast if `libx264` is missing.
- `vmerge.sh` uses `--security-opt label=disable` instead of `:Z` so it never
  relabels the user's directories (e.g. `$HOME`). It uses
  `--userns=keep-id --user uid:gid` on rootless podman so outputs are owned
  by the user. Only `$PWD` is visible inside the container.
- After editing `vmerge.py`, rebuild: `make build` (or `VMERGE_BUILD=1 vmerge --help`).
  After editing `vmerge.sh`, re-run `make install`: the installed copy is not a symlink.

## Usage

```bash
./vmerge.sh -i part1.mp4 --cut 5:30-6:00 -i part2.mp4 -o merged.mp4
./vmerge.sh --dry-run        # uses ./vmerge.yml or ./vmerge.yaml
./vmerge.sh --overwrite
```
