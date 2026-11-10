#!/bin/sh
# One-shot installer: system prerequisites -> winbridge -> runtimes (winbridge setup).
set -eu
cd "$(dirname "$0")"

. /etc/os-release
case " ${ID:-} ${ID_LIKE:-} " in
  *" arch "*)
    sudo pacman -S --needed --noconfirm python-pipx python-gobject gtk4 libadwaita libnotify ;;
  *" debian "*|*" ubuntu "*)
    sudo apt-get update
    sudo apt-get install -y pipx python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 libnotify-bin ;;
  *" fedora "*|*" rhel "*)
    sudo dnf install -y pipx python3-gobject gtk4 libadwaita libnotify ;;
  *" suse "*|*" opensuse "*)
    sudo zypper -n in python3-pipx python3-gobject typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 libnotify-tools ;;
  *)
    echo "Unsupported distro: install pipx and PyGObject (GTK4, libadwaita) manually, then re-run." >&2
    exit 1 ;;
esac

pipx install --force --system-site-packages .
pipx ensurepath >/dev/null 2>&1 || true
exec "${HOME}/.local/bin/winbridge" setup "$@"
