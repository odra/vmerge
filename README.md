# vmerge

Merge several videos into one, in order, and optionally trim or cut out parts
of each. It runs in a container, so the only thing you need is podman (or
docker). Your original files are never modified.

## Install

```bash
make install
```

This builds the container image and installs the `vmerge` command to
`~/.local/bin`.

## Usage

Create a `vmerge.yml` in the folder with your videos:

```yaml
output: merged.mp4

videos:
  - path: part1.mp4
    keep:               # use only this part
      - start: "0:00"
        end: "6:05"

  - path: part2.mp4
    cut:                # remove this part, keep the rest
      - start: "0:30"
        end: "0:45"

  - path: part3.mp4     # use the whole video
```

Then run, from that folder:

```bash
vmerge --dry-run        # show what will be done
vmerge                  # do it
vmerge --overwrite      # replace an existing output file
```

- `keep` = use **only** these parts. `cut` = **remove** these parts.
- Times are `MM:SS` or `HH:MM:SS`. Put them in quotes. A plain number means
  seconds.
- See `examples/vmerge.yml` for all options.

For a quick one-off job, skip the YAML:

```bash
vmerge -i part1.mp4 --cut 5:30-6:00 -i part2.mp4 -o merged.mp4
```

Run `vmerge --help` for all options.

## License

MIT, see [LICENSE](LICENSE).
