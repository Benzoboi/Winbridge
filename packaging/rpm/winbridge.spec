Name:           winbridge
Version:        0.1.0
Release:        1%{?dist}
Summary:        Run Windows programs on Linux like native apps
License:        LicenseRef-Callaway-Proprietary
URL:            https://example.invalid/winbridge
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  python3-devel
BuildRequires:  pyproject-rpm-macros
BuildRequires:  python3-setuptools
BuildRequires:  python3-wheel
BuildRequires:  desktop-file-utils

Requires:       python3
Requires:       wine
Requires:       winetricks
Requires:       cabextract
Requires:       icoutils
Requires:       unzip
Requires:       tar
Requires:       xdg-utils
Requires:       shared-mime-info
Requires:       desktop-file-utils
%if 0%{?suse_version}
Requires:       python3-gobject
Requires:       typelib-1_0-Gtk-4_0
Requires:       typelib-1_0-Adw-1
Requires:       libnotify-tools
Requires:       polkit
Recommends:     wine-32bit
Recommends:     libvulkan1-32bit
Recommends:     libgnutls30-32bit
Recommends:     alsa-plugins-pulse-32bit
Recommends:     libpulse0-32bit
Recommends:     gstreamer-plugins-good
%else
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Requires:       libnotify
Requires:       polkit
Recommends:     vulkan-loader(x86-32)
Recommends:     mesa-vulkan-drivers(x86-32)
Recommends:     gnutls(x86-32)
Recommends:     alsa-plugins-pulseaudio(x86-32)
Recommends:     pulseaudio-libs(x86-32)
Recommends:     giflib(x86-32)
Recommends:     gstreamer1-plugins-good
%endif
Suggests:       lutris
Suggests:       flatpak

%description
Winbridge drives Wine, Proton-GE (through umu-launcher) and friends so that
.exe, .msi and .bat files open with a double-click. Each program gets its own
Wine prefix, known applications get fixes from a recipe database, and
installed programs appear in the application menu with their own icon.

%prep
%autosetup -n %{name}-%{version}

%generate_buildrequires
%pyproject_buildrequires

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files winbridge
install -Dpm 0644 packaging/share/io.github.winbridge.desktop \
    %{buildroot}%{_datadir}/applications/io.github.winbridge.desktop
install -Dpm 0644 packaging/share/icons/hicolor/scalable/apps/winbridge.svg \
    %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/winbridge.svg

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.winbridge.desktop

%post
echo "Winbridge installed. Open Winbridge from the application menu to finish setup."

%files -f %{pyproject_files}
%{_bindir}/winbridge
%{_datadir}/applications/io.github.winbridge.desktop
%{_datadir}/icons/hicolor/scalable/apps/winbridge.svg

%changelog
* Tue Nov 10 2026 Winbridge developers <noreply@example.invalid> - 0.1.0-1
- Initial packaging
