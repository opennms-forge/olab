#!/bin/sh
# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
#
# The container runs as the caller's UID, which has no entry in /etc/passwd. OpenSSH refuses
# to run without one, so nss_wrapper supplies it from a temp file. HOME is container-local and
# created here; bin/olab passes the host paths as OLAB_HOST_HOME, OLAB_CONFIG and OLAB_STATE_DIR.
set -eu

export HOME="${HOME:-/tmp/olab-home}"
mkdir -p "$HOME"

if ! getent passwd "$(id -u)" >/dev/null 2>&1; then
  # The library sits under an architecture directory, so find it instead of naming it.
  lib=$(find /usr/lib -name libnss_wrapper.so -print -quit)
  [ -n "$lib" ] || { echo "olab-entrypoint: libnss_wrapper.so not found; ssh needs a passwd entry for uid $(id -u)" >&2; exit 1; }
  # The host user name, so ssh and libvirt URIs without user@ log in as on the host.
  name=${OLAB_HOST_USER:-olab}
  dir=$(mktemp -d)
  getent passwd >"$dir/passwd"
  getent group >"$dir/group"
  echo "$name:x:$(id -u):$(id -g):$name:$HOME:/bin/sh" >>"$dir/passwd"
  getent group "$(id -g)" >/dev/null 2>&1 || echo "$name:x:$(id -g):" >>"$dir/group"
  export LD_PRELOAD="$lib" NSS_WRAPPER_PASSWD="$dir/passwd" NSS_WRAPPER_GROUP="$dir/group"
  # Static Go binaries such as the libvirt provider ignore LD_PRELOAD; their user lookup
  # falls back to USER and HOME (#68).
  export USER="$name"
fi

exec "$@"
