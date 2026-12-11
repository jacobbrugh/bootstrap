#!/usr/bin/env bash
set -euo pipefail

BOOTSTRAP_FLAKE="${BOOTSTRAP_FLAKE:-github:jacobbrugh/bootstrap}"
# The Nix the end-to-end VMs run (the flake's nixpkgs `nix`); the
# nix-installer-pin check fails while the two differ.
NIX_VERSION="2.31.4"
NIX_INSTALLER="https://releases.nixos.org/nix/nix-${NIX_VERSION}/install"

_log() { printf '\033[0;32m[INFO]\033[0m %s\n' "$*"; }

_source_nix_profile() {
  if [[ -e /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh ]]; then
    # shellcheck disable=SC1091
    . /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh
  elif [[ -e "$HOME/.nix-profile/etc/profile.d/nix.sh" ]]; then
    # shellcheck disable=SC1091
    . "$HOME/.nix-profile/etc/profile.d/nix.sh"
  fi
}

_source_nix_profile

if ! command -v nix &>/dev/null; then
  _log "Nix not found — installing..."
  curl --proto '=https' --tlsv1.2 -sSfL "$NIX_INSTALLER" | sh -s -- --daemon --yes
  _source_nix_profile
fi

_log "Running bootstrap flake: $BOOTSTRAP_FLAKE"
exec nix run \
  --refresh \
  --extra-experimental-features "nix-command flakes" \
  "$BOOTSTRAP_FLAKE" -- "$@" 0<&2
