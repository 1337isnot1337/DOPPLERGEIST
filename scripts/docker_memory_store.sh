#!/usr/bin/env bash
# Keep Docker's store in memory for one CI job, starting from saved layers if
# the given archive exists. If Docker cannot use the archive, start empty.
set -euo pipefail
saved=${1:-}

mount_empty_store() {
  sudo systemctl stop docker.socket docker
  if mountpoint --quiet /var/lib/docker; then sudo umount /var/lib/docker; fi
  sudo mount -t tmpfs -o size=12g,mode=710 tmpfs /var/lib/docker
}

load_saved_layers() {
  zstd --decompress --stdout "$saved" \
    | sudo tar --extract --xattrs --xattrs-include='*' --numeric-owner --directory /var/lib/docker \
    && sudo systemctl start docker \
    && docker info > /dev/null
}

mount_empty_store
if [ -f "$saved" ] && ! load_saved_layers; then
  echo "::warning::Docker could not use the saved layers; building all of them"
  mount_empty_store
fi
sudo systemctl start docker
docker info --format 'Docker {{.ServerVersion}} store in memory, {{.Driver}}'
