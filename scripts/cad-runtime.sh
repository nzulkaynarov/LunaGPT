#!/usr/bin/env bash
# Put the pinned FreeCAD and Blender releases where the CAD worker mounts them, and make the projects
# folder. Both programs are downloaded once, checked against the checksums below and unpacked; a second
# run changes nothing. Bumping a version means changing its URL and checksum here, in one commit.
#
#   scripts/cad-runtime.sh            install into /data/luna-cad/runtime, projects in /data/cad-projects
#   CAD_RUNTIME_DIR=... CAD_PROJECTS_DIR=... scripts/cad-runtime.sh
set -euo pipefail

RUNTIME=${CAD_RUNTIME_DIR:-/data/luna-cad/runtime}
PROJECTS=${CAD_PROJECTS_DIR:-/data/cad-projects}

FREECAD_VERSION=26.3
FREECAD_URL=https://github.com/FreeCAD/FreeCAD/releases/download/26.3/FreeCAD_26.3-Linux-x86_64.AppImage
FREECAD_SHA256=e2028091b1e4168ce75f62f49e9a6694932f7865911a712efed1368ee96c39b2
BLENDER_VERSION=5.3.0
BLENDER_URL=https://download.blender.org/release/Blender5.3/blender-5.3.0-linux-x64.tar.xz
BLENDER_SHA256=dacb8264197a3f7fda6001285a5a506fc97ee943881261c2c3bd63c882f22e05

fetch() { # url sha256 file
  if [ ! -f "$3" ] || ! echo "$2  $3" | sha256sum -c --status; then
    curl -fL --retry 3 -sS -o "$3" "$1"
  fi
  echo "$2  $3" | sha256sum -c --status || { echo "error: checksum of $3 does not match" >&2; exit 1; }
}

mkdir -p "$RUNTIME/dl"
if [ "$(cat "$RUNTIME/freecad/.version" 2>/dev/null)" != "$FREECAD_VERSION" ]; then
  fetch "$FREECAD_URL" "$FREECAD_SHA256" "$RUNTIME/dl/freecad.AppImage"
  chmod +x "$RUNTIME/dl/freecad.AppImage"
  rm -rf "$RUNTIME/freecad" "$RUNTIME/dl/squashfs-root"
  (cd "$RUNTIME/dl" && ./freecad.AppImage --appimage-extract >/dev/null && mv squashfs-root "$RUNTIME/freecad")
  echo "$FREECAD_VERSION" >"$RUNTIME/freecad/.version"
  echo "FreeCAD $FREECAD_VERSION installed"
fi
if [ "$(cat "$RUNTIME/blender/.version" 2>/dev/null)" != "$BLENDER_VERSION" ]; then
  fetch "$BLENDER_URL" "$BLENDER_SHA256" "$RUNTIME/dl/blender.tar.xz"
  rm -rf "$RUNTIME/blender" && mkdir "$RUNTIME/blender"
  tar -xJf "$RUNTIME/dl/blender.tar.xz" -C "$RUNTIME/blender" --strip-components=1
  echo "$BLENDER_VERSION" >"$RUNTIME/blender/.version"
  echo "Blender $BLENDER_VERSION installed"
fi
rm -rf "$RUNTIME/dl"
mkdir -p "$RUNTIME/brand"  # scripts/cad-logo.py puts Luna's picture here for the printed pages

# Luna, the worker and the owner's desktop all write here, as one group: new folders inherit it.
mkdir -p "$PROJECTS"
chmod 2775 "$PROJECTS"
echo "CAD runtime: $RUNTIME (FreeCAD $FREECAD_VERSION, Blender $BLENDER_VERSION); projects: $PROJECTS"
