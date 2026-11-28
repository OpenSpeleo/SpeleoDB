#!/usr/bin/env bash
set -euo pipefail

# Use Ubuntu's authenticated packages instead of the external static-build host.
if [[ "$(uname -s)" != Linux || "$(uname -m)" != x86_64 ]]; then
    echo '::error::This action requires an Ubuntu x86_64 runner.' >&2
    exit 1
fi

: "${GITHUB_OUTPUT:?GITHUB_OUTPUT must be set by GitHub Actions}"

sudo apt-get -o Acquire::Retries=5 \
    -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 \
    update --error-on=any
sudo apt-get -o Acquire::Retries=5 \
    -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 \
    install --yes --no-install-recommends ffmpeg
install_directory=/usr/bin

# Fail setup before publishing outputs if either installed executable cannot run.
ffmpeg_version_output=$("$install_directory/ffmpeg" -version)
"$install_directory/ffprobe" -version
printf '%s\n' "$ffmpeg_version_output"
read -r tool label version _ <<< "$ffmpeg_version_output"
if [[ "$tool" != ffmpeg || "$label" != version || -z "$version" ]]; then
    echo '::error::Unexpected FFmpeg version output.' >&2
    exit 1
fi
# /usr/bin is already on PATH. Prepending it would shadow setup-uv's Python venv.
printf 'ffmpeg-version=%s\nffmpeg-path=%s\n' \
    "$version" "$install_directory" >> "$GITHUB_OUTPUT"
