#!/bin/bash
# Download Unknown Clipper's server tools on a Debian/Ubuntu server: ClamAV 1.5.5 + Cloudflare WARP.
# The server also does this by itself on the first start (studio/ensure_tools.py); run this by hand to
# watch it happen, or on a server where the automatic download is switched off.
#   sudo bash install-tools.sh
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

SUDO=""
[ "$(id -u)" -eq 0 ] || SUDO="sudo"

$SUDO apt-get update
# ClamAV 1.5.5 first (the version Ubuntu 24.04 ships); the distro's ClamAV where 1.5.5 is not offered.
$SUDO apt-get install -y clamav=1.5.5* clamav-freshclam=1.5.5* clamdscan=1.5.5* \
  || $SUDO apt-get install -y clamav freshclam clamdscan
# No ClamAV daemon stays running: uploads use the standalone clamscan for that one file, then it closes.
$SUDO systemctl disable --now clamav-daemon clamav-daemon.socket || true
$SUDO systemctl disable --now clamav-freshclam || true
if [ ! -f /var/lib/clamav/main.cvd ] && [ ! -f /var/lib/clamav/main.cld ]; then
  $SUDO freshclam --stdout || true
fi

if ! command -v warp-cli >/dev/null 2>&1; then
  CODENAME=$(. /etc/os-release && echo "${VERSION_CODENAME:-}")
  curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg \
    | $SUDO gpg --batch --yes --dearmor -o /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
  echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ $CODENAME main" \
    | $SUDO tee /etc/apt/sources.list.d/cloudflare-warp.list
  $SUDO apt-get update
  $SUDO apt-get install -y cloudflare-warp
fi

echo "ClamAV: $(clamdscan --version 2>/dev/null | head -1 || echo missing)"
echo "WARP:   $(warp-cli --version 2>/dev/null | head -1 || echo missing)"
echo "Server tools ready."
