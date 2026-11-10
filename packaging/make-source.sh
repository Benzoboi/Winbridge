#!/bin/sh
# Create winbridge-<version>.tar.gz (top dir winbridge-<version>/) from this checkout.
# Usage: packaging/make-source.sh [OUTDIR]   (default OUTDIR: packaging/dist)
# Uses `git archive` in a git checkout, otherwise tar with an exclude list.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
out=${1:-"$root/packaging/dist"}
mkdir -p "$out"
out=$(cd "$out" && pwd)

version=$(sed -n 's/^version *= *"\(.*\)"/\1/p' "$root/pyproject.toml" | head -n 1)
[ -n "$version" ] || { echo "cannot read version from pyproject.toml" >&2; exit 1; }
name="winbridge-$version"
tarball="$out/$name.tar.gz"

cd "$root"
if command -v git >/dev/null 2>&1 && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  git archive --format=tar --prefix="$name/" HEAD | gzip -n > "$tarball"
  echo "note: git archive packs HEAD; commit your changes first" >&2
else
  tar --sort=name --owner=0 --group=0 --numeric-owner \
      --exclude=./.git --exclude=./build --exclude=./dist --exclude=./packaging/dist \
      --exclude=./graphify-out --exclude='*.egg-info' --exclude=__pycache__ \
      --exclude='*.pyc' --exclude='winbridge-*.tar.gz' --exclude='*.src.tar.gz' --exclude=./packaging/arch/src \
      --exclude=./packaging/arch/pkg --exclude='*.pkg.tar.*' \
      --transform "s,^\.,$name," -cf - . | gzip -n > "$tarball"
fi
echo "$tarball"
