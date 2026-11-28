#!/usr/bin/env bash
# Run the release checklist against a GravityLAN image in a Docker lab (Linux, macOS, WSL).
#
#   rc-test/run.sh 0.8.1-rc.1                       # sleeperxr/gravitylan:0.8.1-rc.1 against the release before it
#   rc-test/run.sh 0.8.1-rc.1 --interactive         # then ask for the manual checks
#   rc-test/run.sh local                            # build the checkout and test that
#   rc-test/run.sh 0.8.1-rc.1 --real-data /path/to/COPY/of/data
#
# Any other option goes to the runner: --old-image IMAGE, --no-browser, --keep, --rebuild.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(dirname "$here")"
[ $# -ge 1 ] || { sed -n '2,10p' "$0"; exit 2; }
version="$1"; shift

if [ "$version" = "local" ]; then
    image="gravitylan:rc-local"
    docker build -t "$image" "$repo"
elif [[ "$version" == */* || "$version" == *:* ]]; then
    image="$version"
else
    image="sleeperxr/gravitylan:${version#v}"
fi

extra=()
args=()
tty="-T"
while [ $# -gt 0 ]; do
    case "$1" in
        --real-data)
            src="$(cd "$2" && pwd)"; shift 2
            extra+=(-v "$src:/realdata:ro"); args+=(--real-data /realdata) ;;
        --interactive) tty=""; args+=("$1"); shift ;;
        *) args+=("$1"); shift ;;
    esac
done

mkdir -p "$here/out"
if command -v git >/dev/null; then
    git -C "$repo" fetch --quiet --tags 2>/dev/null || true
    git -C "$repo" show-ref --tags -d > "$here/out/tags.txt" 2>/dev/null || true
fi
docker compose -p glrc-runner -f "$here/runner.yml" build -q runner
exec docker compose -p glrc-runner -f "$here/runner.yml" run --rm $tty "${extra[@]}" runner --image "$image" "${args[@]}"
