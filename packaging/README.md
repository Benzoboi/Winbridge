# Packaging

All recipes build from one source tarball made by `make-source.sh`. It reads the version from
`pyproject.toml` (keep `PKGBUILD`, `debian/changelog` and `rpm/winbridge.spec` in sync) and
writes `winbridge-<version>.tar.gz`. It uses `git archive` in a git checkout (commit first),
otherwise `tar` with an exclude list.

Installed files: the `winbridge` entry point, the `winbridge` Python package with
`recipes/*.toml`, `/usr/share/applications/io.github.winbridge.desktop` and
`/usr/share/icons/hicolor/scalable/apps/winbridge.svg`.

## Arch (built and checked)

Needs `python-build python-installer python-setuptools python-wheel` and the `[multilib]`
repository enabled (Wine and the `lib32-*` dependencies live there).

```sh
packaging/make-source.sh packaging/arch
cd packaging/arch
makepkg -si                       # build, install, pull dependencies via pacman
# build only, outside the repo:
#   SRCDEST=/tmp/src BUILDDIR=/tmp/build PKGDEST=/tmp/pkgs makepkg -f
# without makedepends/deps installed (testing): makepkg -f --nodeps --nocheck
```

Run `make-source.sh /tmp/src` instead if you set `SRCDEST=/tmp/src`.

## Debian / Ubuntu (not built or tested)

```sh
sudo apt install build-essential debhelper dh-python pybuild-plugin-pyproject \
    python3-all python3-setuptools python3-wheel
packaging/make-source.sh /tmp/wb && cd /tmp/wb
tar xf winbridge-*.tar.gz && cd winbridge-*/
cp -r packaging/debian debian
dpkg-buildpackage -us -uc -b
sudo apt install ../winbridge_*_all.deb      # apt resolves Depends
```

32-bit Wine libraries are `Recommends` and need i386 enabled:
`sudo dpkg --add-architecture i386 && sudo apt update`, then install again or
`sudo apt install wine32:i386`. `postinst` prints this hint when i386 is missing.

## Fedora / openSUSE (not built or tested)

```sh
sudo dnf install rpm-build python3-devel pyproject-rpm-macros python3-setuptools \
    python3-wheel desktop-file-utils          # openSUSE: zypper in rpm-build python-rpm-macros ...
mkdir -p ~/rpmbuild/SOURCES
packaging/make-source.sh ~/rpmbuild/SOURCES
rpmbuild -ba packaging/rpm/winbridge.spec
sudo dnf install ~/rpmbuild/RPMS/noarch/winbridge-*.rpm
```

On Fedora, Wine and the 32-bit libraries come from the main repositories (RPM Fusion is not
needed for Wine). The spec has an openSUSE branch (`%if 0%{?suse_version}`) with different
package names.

## Other

No `LICENSE` file exists in the repository yet; the Arch (`custom`) and RPM license fields
are placeholders. Replace them and the placeholder maintainer/URL data before publishing.
