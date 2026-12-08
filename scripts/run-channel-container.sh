#!/bin/sh
# Build the channel image and replace the container, the way lectio-sync runs.
#
# The token comes from scripts/channel-token.sh, so `[channel] token` in
# cli.local.toml stays the one place it is written, and it reaches the service
# in FOO_AI_CHANNEL_TOKEN, which keeps it out of `ps`. The configuration
# directory is mounted at /data, and the container runs as you, so the queue
# and its transcript stay yours.
#
#   scripts/run-channel-container.sh
#   CHANNEL_SLOTS=2 scripts/run-channel-container.sh
#   CHANNEL_PUBLISH=100.81.36.38 scripts/run-channel-container.sh
#
# CHANNEL_SLOTS defaults to 10, CHANNEL_PORT to 8832, CHANNEL_PUBLISH to 0.0.0.0,
# CHANNEL_CONFIG_DIR to $HOME/.config/foo-ai, CHANNEL_IMAGE and
# CHANNEL_CONTAINER to foo-ai-channel. A CHANNEL_PUBLISH that is not 0.0.0.0
# binds the host port on that address alone, so a tunnel has to name the same
# address; see docs/channel.md.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

image=${CHANNEL_IMAGE:-foo-ai-channel}
name=${CHANNEL_CONTAINER:-foo-ai-channel}
port=${CHANNEL_PORT:-8832}
slots=${CHANNEL_SLOTS:-10}
publish=${CHANNEL_PUBLISH:-0.0.0.0}
config_dir=${CHANNEL_CONFIG_DIR:-"$HOME/.config/foo-ai"}

token=$("$root/scripts/channel-token.sh")
mkdir -p "$config_dir"

docker build -q -t "$image" -f services/channel/Dockerfile . >/dev/null
docker rm -f "$name" >/dev/null 2>&1 || true
docker run -d --restart unless-stopped \
    --name "$name" \
    -p "$publish:$port:$port" \
    -v "$config_dir:/data" \
    -e FOO_AI_CONFIG_DIR=/data \
    -e FOO_AI_CHANNEL_TOKEN="$token" \
    --user "$(id -u):$(id -g)" \
    "$image" \
    python -m foo_ai.channel --host 0.0.0.0 --port "$port" --slots "$slots" >/dev/null
sleep 1
docker logs "$name" 2>&1 | head -2
echo "foo-ai-channel: $name on $publish:$port with $slots names, queue in $config_dir"
