#!/usr/bin/env bash
# Install FFmpeg, the package and its dependencies on a CI runner, at the same time.
#
# pip still builds, installs and checks the package. uv only fetches the dependencies
# first, which takes pip about 20 seconds and uv about 2.
set -euo pipefail

saved="$RUNNER_TEMP/ffmpeg"  # The workflow keeps this folder with actions/cache.

install_ffmpeg() {
  if "$saved/bin/ffmpeg" -version && "$saved/bin/ffprobe" -version; then
    echo "$saved/bin" >> "$GITHUB_PATH"
    return
  fi
  ldconfig -p | awk '/=>/ {print $NF}' | sort -u > "$RUNNER_TEMP/libraries"
  sudo apt-get update
  sudo apt-get install -y ffmpeg
  # Save Ubuntu's two programs and the libraries that came with them.
  mkdir -p "$saved/bin" "$saved/lib"
  for program in ffmpeg ffprobe; do
    cp "/usr/bin/$program" "$saved/lib"
    printf '#!/bin/sh\nLD_LIBRARY_PATH="%s" exec "%s/%s" "$@"\n' "$saved/lib" "$saved/lib" "$program" \
      > "$saved/bin/$program"
    chmod +x "$saved/bin/$program"
  done
  ldd /usr/bin/ffmpeg /usr/bin/ffprobe | awk '$2 == "=>" {print $3}' | sort -u |
    comm -23 - "$RUNNER_TEMP/libraries" | xargs cp -Lt "$saved/lib"
}

build_wheel() {
  printf '[build_ext]\nparallel = 4\n' > "$RUNNER_TEMP/build.cfg"
  DIST_EXTRA_CONFIG="$RUNNER_TEMP/build.cfg" python -m pip wheel --no-deps --wheel-dir "$RUNNER_TEMP/wheel" .
}

install_ffmpeg > "$RUNNER_TEMP/ffmpeg.log" 2>&1 & ffmpeg=$!
build_wheel > "$RUNNER_TEMP/wheel.log" 2>&1 & wheel=$!

mkdir "$RUNNER_TEMP/uv"
curl -fsSL --retry 3 -o "$RUNNER_TEMP/uv.tar.gz" \
  https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-unknown-linux-gnu.tar.gz
echo "5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9  $RUNNER_TEMP/uv.tar.gz" | sha256sum --check
tar -xzf "$RUNNER_TEMP/uv.tar.gz" --strip-components=1 -C "$RUNNER_TEMP/uv"
echo "$RUNNER_TEMP/uv" >> "$GITHUB_PATH"
"$RUNNER_TEMP/uv/uv" pip install --system --requirements pyproject.toml --extra test "$@"

wait "$wheel" || { cat "$RUNNER_TEMP/wheel.log"; exit 1; }
python -m pip install "$(echo "$RUNNER_TEMP"/wheel/dopplergeist-*.whl)[test]"
python -m pip check
wait "$ffmpeg" || { cat "$RUNNER_TEMP/ffmpeg.log"; exit 1; }
PATH="$saved/bin:$PATH" ffmpeg -version | head -1
