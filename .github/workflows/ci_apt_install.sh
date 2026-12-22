#!/usr/bin/env bash
# CI only: `ci_apt_install.sh [apt-get options] package...` on a GitHub Ubuntu runner.
#
# Runners read Azure's Ubuntu mirror first. Some days it serves 20 kB/s: no error, so apt never
# moves on, and the job dies at its time limit. So only the download is timed; when it is too slow,
# Ubuntu's own mirror takes over and the packages already fetched are kept. The install itself is
# never cut short, which could leave dpkg half configured.
set -euo pipefail
mirrors=${APT_MIRRORS:-/etc/apt/apt-mirrors.txt} # tests point this at a copy

download() { # seconds, then what to install
  local limit=$1
  shift
  sudo timeout --kill-after=10 "$limit" apt-get update &&
    sudo timeout --kill-after=10 "$limit" apt-get install -y --download-only "$@"
}

if ! download 120 "$@"; then
  echo "::warning::apt failed or was too slow; trying Ubuntu's own mirror"
  # Only when another mirror is listed; arm64 images have no such list and simply try again.
  if [ -f "$mirrors" ] && grep -vq 'azure\.archive\.ubuntu\.com' "$mirrors"; then
    sudo sed -i '/azure\.archive\.ubuntu\.com/d' "$mirrors"
  fi
  download 300 "$@"
fi
sudo apt-get install -y "$@"
