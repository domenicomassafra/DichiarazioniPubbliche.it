#!/usr/bin/env bash
# CI-only DP-419 original-media decoder. The autobuild-* releases of BtbN/FFmpeg-Builds are
# pruned after a few days (the pinned one 404'd on 28/11/2026), so the rolling "latest" release
# is used and the archive is verified against the checksums.sha256 published with it.
set -euo pipefail

asset="ffmpeg-n8.1-latest-linux64-lgpl-8.1.tar.xz"
base="https://github.com/BtbN/FFmpeg-Builds/releases/download/latest"
archive="${RUNNER_TEMP}/${asset}"
sums="${RUNNER_TEMP}/ffmpeg-checksums.sha256"
bin_dir="${RUNNER_TEMP}/dp419-ffmpeg"

curl --fail --location --silent --show-error --retry 3 --max-time 120 \
  "${base}/checksums.sha256" --output "${sums}"
curl --fail --location --silent --show-error --retry 3 --max-time 180 \
  "${base}/${asset}" --output "${archive}"
sha256="$(awk -v a="${asset}" '$2 == a { print $1 }' "${sums}")"
test -n "${sha256}"
printf '%s  %s\n' "${sha256}" "${archive}" | sha256sum --check --status
mkdir -p "${bin_dir}"
tar -xJf "${archive}" -C "${bin_dir}" --strip-components=2 \
  --no-anchored ffmpeg ffprobe
chmod +x "${bin_dir}/ffmpeg" "${bin_dir}/ffprobe"
printf '%s\n' "${bin_dir}" >> "${GITHUB_PATH}"
