#!/usr/bin/env bash
# Run the vmerge container on the current directory.
#
#   ./vmerge.sh -i part1.mp4 --cut 5:30-6:00 -i part2.mp4 -o merged.mp4
#   ./vmerge.sh --dry-run          # reads ./vmerge.yml or ./vmerge.yaml
#
# Environment overrides:
#   VMERGE_IMAGE   image name           (default: localhost/vmerge:latest)
#   VMERGE_ENGINE  container engine     (default: podman, falls back to docker)
#   VMERGE_BUILD=1 force (re)build of the image before running
set -euo pipefail

# Directory holding the Containerfile (used only to auto-build the image).
# `make install` rewrites this line to point at the source checkout.
SRC_DIR="${VMERGE_SRC_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
IMAGE="${VMERGE_IMAGE:-localhost/vmerge:latest}"

if [[ -n "${VMERGE_ENGINE:-}" ]]; then
    ENGINE="$VMERGE_ENGINE"
elif command -v podman >/dev/null 2>&1; then
    ENGINE=podman
elif command -v docker >/dev/null 2>&1; then
    ENGINE=docker
else
    echo "error: neither podman nor docker found" >&2
    exit 1
fi

# Build the image on first use (or when VMERGE_BUILD=1).
if [[ "${VMERGE_BUILD:-0}" == 1 ]] || ! "$ENGINE" image inspect "$IMAGE" >/dev/null 2>&1; then
    if [[ ! -f "$SRC_DIR/Containerfile" ]]; then
        echo "error: image $IMAGE not found and no Containerfile in $SRC_DIR" >&2
        echo "       run 'make build' in the vmerge source dir, or set VMERGE_SRC_DIR" >&2
        exit 1
    fi
    echo ">> building $IMAGE from $SRC_DIR/Containerfile" >&2
    "$ENGINE" build -t "$IMAGE" -f "$SRC_DIR/Containerfile" "$SRC_DIR" >&2
fi

WORKDIR="$(pwd -P)"
uid="$(id -u)"
gid="$(id -g)"

run_opts=(
    --rm
    # Mount cwd at the SAME path inside the container, so both relative and
    # absolute paths (under cwd) given on the command line / in YAML work.
    -v "$WORKDIR:$WORKDIR"
    -w "$WORKDIR"
    # Don't relabel the user's directory with :Z; just skip SELinux confinement
    # for this throwaway container instead.
    --security-opt label=disable
    --user "$uid:$gid"
)

# Rootless podman: map host uid/gid 1:1 so output files are owned by you.
if [[ "$ENGINE" == podman && "$uid" != 0 ]]; then
    run_opts+=(--userns=keep-id)
fi

# Interactive TTY when available, so Ctrl-C reaches ffmpeg cleanly.
if [[ -t 0 && -t 1 ]]; then
    run_opts+=(-it)
fi

exec "$ENGINE" run "${run_opts[@]}" "$IMAGE" "$@"
