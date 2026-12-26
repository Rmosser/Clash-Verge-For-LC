#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
check="$ROOT/scripts/lib/ensure_dashboard_base.sh"
image="$(sed -n 's/^FROM //p' "$ROOT/src/mihomo-dashboard-app/fetchproxy-image/Dockerfile")"
fixture="$(mktemp -d)"
trap 'rm -rf -- "$fixture"' EXIT
export PATH="$fixture:$PATH" DOCKER_FIXTURE="$fixture" EXPECT_IMAGE="$image"

cat >"$fixture/docker" <<'FAKE'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$1" >> "$DOCKER_FIXTURE/calls"
case "$1" in
  image)
    [[ "$2" == inspect && "$3" == "$EXPECT_IMAGE" && "$4" == --format ]]
    cat "$DOCKER_FIXTURE/platform"
    ;;
  pull)
    [[ "$2" == --platform && "$3" == linux/amd64 && "$4" == "$EXPECT_IMAGE" ]]
    echo "${PULLED_PLATFORM:-linux/amd64}" >"$DOCKER_FIXTURE/platform"
    ;;
  *) exit 2 ;;
esac
FAKE
chmod +x "$fixture/docker"
bash "$check" "$image"
[[ "$(cat "$fixture/calls")" == $'image\npull\nimage' ]]
: > "$fixture/calls"
bash "$check" "$image"
[[ "$(cat "$fixture/calls")" == image ]]
echo linux/arm64 > "$fixture/platform"
if PULLED_PLATFORM=linux/arm64 bash "$check" "$image" 2>/dev/null; then exit 1; fi
bash "$check" "$image"
[[ "$(cat "$fixture/platform")" == linux/amd64 ]]
: > "$fixture/calls"
if bash "$check" node:24-alpine 2>/dev/null; then exit 1; fi
[[ ! -s "$fixture/calls" ]]
echo "Dashboard base image checks passed."
