#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Builds dist/nawiew_<wersja>_all.deb and dist/nawiew-dkms_<wersja>_all.deb.
# Needs only dpkg-deb, sed and gzip, all present on every Ubuntu system.
# Does not need root: file ownership in the packages is set to root:root.
# Writes nothing into the source tree: install.sh runs it as root, and a
# root-owned file there would stop the user from deleting the folder.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-$ROOT/dist}"
# Read as text: importing the module would write a root-owned __pycache__ into src/.
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/src/nawiew/__init__.py")"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

die() { printf 'build-deb: %s\n' "$*" >&2; exit 1; }

[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "nie udało się odczytać wersji z src/nawiew/__init__.py"

dkms_version="$(sed -n 's/^PACKAGE_VERSION="\(.*\)"$/\1/p' "$ROOT/kernel/acer_nitro_fan/dkms.conf")"
[[ "$dkms_version" == "$VERSION" ]] \
    || die "wersja w dkms.conf ($dkms_version) różni się od wersji programu ($VERSION)"

# Writes DEBIAN/ from packaging/<name>/DEBIAN, filling @VERSION@ and @SIZE@.
write_debian_dir() {
    local name="$1" pkg="$2" size script
    size="$(du -sk --exclude=DEBIAN "$pkg" | cut -f1)"
    install -d -m 0755 "$pkg/DEBIAN"
    sed -e "s/@VERSION@/$VERSION/g" -e "s/@SIZE@/$size/g" \
        "$ROOT/packaging/$name/DEBIAN/control.in" > "$pkg/DEBIAN/control"
    chmod 0644 "$pkg/DEBIAN/control"
    for script in preinst postinst prerm postrm; do
        [[ -f "$ROOT/packaging/$name/DEBIAN/$script" ]] || continue
        sed -e "s/@VERSION@/$VERSION/g" "$ROOT/packaging/$name/DEBIAN/$script" > "$pkg/DEBIAN/$script"
        chmod 0755 "$pkg/DEBIAN/$script"
    done
}

# Installed launcher: runs one module from the private copy in /usr/lib/nawiew.
write_launcher() {
    local target="$1" module="$2"
    cat > "$target" <<EOF
#!/usr/bin/python3 -I
import sys

sys.path.insert(0, "/usr/lib/nawiew")

from $module import main  # noqa: E402

sys.exit(main())
EOF
    chmod 0755 "$target"
}

write_copyright() {
    cat > "$1" <<'EOF'
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: nawiew
Comment: Nieoficjalne narzędzie, niezwiązane z firmą Acer.

Files: *
Copyright: 2026 Projekt Nawiew
License: GPL-2.0-or-later
 This program is free software; you can redistribute it and/or modify
 it under the terms of the GNU General Public License as published by
 the Free Software Foundation; either version 2 of the License, or
 (at your option) any later version.
 .
 On Debian and Ubuntu systems the full text of the GNU General Public
 License version 2 is in /usr/share/common-licenses/GPL-2.
EOF
    chmod 0644 "$1"
}

# Man page from data/<name>.in with the version filled in, gzipped as Debian expects.
write_manpage() {
    local source="$1" target="$2"
    sed -e "s/@VERSION@/$VERSION/g" "$source" | gzip -9n > "$target"
    chmod 0644 "$target"
}

normalise_modes() {
    find "$1" -type d -exec chmod 0755 {} +
    find "$1" -type f ! -perm -u+x -exec chmod 0644 {} +
    find "$1" -type f -perm -u+x -exec chmod 0755 {} +
}

build_nawiew() {
    local pkg="$WORK/nawiew"
    install -d "$pkg/usr/lib/nawiew" "$pkg/usr/bin" "$pkg/usr/sbin" \
        "$pkg/usr/lib/systemd/system" "$pkg/usr/share/applications" "$pkg/usr/share/metainfo" \
        "$pkg/usr/share/icons/hicolor/scalable/apps" "$pkg/usr/share/doc/nawiew" \
        "$pkg/usr/share/nawiew/patches" "$pkg/usr/share/bash-completion/completions" \
        "$pkg/usr/share/man/man1" "$pkg/usr/share/man/man8"

    tar -C "$ROOT/src" --exclude=__pycache__ --exclude='*.pyc' -cf - nawiew \
        | tar -C "$pkg/usr/lib/nawiew" -xf -
    install -m 0755 "$ROOT/data/nawiew-restore" "$pkg/usr/lib/nawiew/nawiew-restore"

    write_launcher "$pkg/usr/sbin/nawiewd" nawiew.daemon
    write_launcher "$pkg/usr/bin/nawiew" nawiew.cli
    write_launcher "$pkg/usr/bin/nawiew-gui" nawiew.gui.app

    install -m 0644 "$ROOT/data/nawiew.service" "$pkg/usr/lib/systemd/system/"
    install -m 0644 "$ROOT/data/io.github.nawiew.Nawiew.desktop" "$pkg/usr/share/applications/"
    install -m 0644 "$ROOT/data/io.github.nawiew.Nawiew.metainfo.xml" "$pkg/usr/share/metainfo/"
    install -m 0644 "$ROOT/data/icons/hicolor/scalable/apps/io.github.nawiew.Nawiew.svg" \
        "$pkg/usr/share/icons/hicolor/scalable/apps/"
    install -m 0644 "$ROOT"/kernel/patches/*.patch "$pkg/usr/share/nawiew/patches/"
    install -m 0644 "$ROOT/data/nawiew.bash-completion" \
        "$pkg/usr/share/bash-completion/completions/nawiew"
    write_manpage "$ROOT/data/nawiew.1.in" "$pkg/usr/share/man/man1/nawiew.1.gz"
    write_manpage "$ROOT/data/nawiew-gui.1.in" "$pkg/usr/share/man/man1/nawiew-gui.1.gz"
    write_manpage "$ROOT/data/nawiewd.8.in" "$pkg/usr/share/man/man8/nawiewd.8.gz"
    [[ -f "$ROOT/README.md" ]] && install -m 0644 "$ROOT/README.md" "$pkg/usr/share/doc/nawiew/"
    write_copyright "$pkg/usr/share/doc/nawiew/copyright"

    normalise_modes "$pkg"
    write_debian_dir nawiew "$pkg"
    dpkg-deb --root-owner-group -Zxz --build "$pkg" "$OUT/nawiew_${VERSION}_all.deb" >/dev/null
}

build_dkms() {
    local pkg="$WORK/nawiew-dkms" src
    src="$pkg/usr/src/acer-nitro-fan-$VERSION"
    install -d "$src" "$pkg/usr/share/doc/nawiew-dkms"
    install -m 0644 "$ROOT/kernel/acer_nitro_fan/acer_nitro_fan.c" \
        "$ROOT/kernel/acer_nitro_fan/Makefile" "$ROOT/kernel/acer_nitro_fan/dkms.conf" "$src/"
    write_copyright "$pkg/usr/share/doc/nawiew-dkms/copyright"

    normalise_modes "$pkg"
    write_debian_dir nawiew-dkms "$pkg"
    dpkg-deb --root-owner-group -Zxz --build "$pkg" "$OUT/nawiew-dkms_${VERSION}_all.deb" >/dev/null
}

mkdir -p "$OUT"
build_nawiew
build_dkms
printf '%s\n' "$OUT/nawiew_${VERSION}_all.deb" "$OUT/nawiew-dkms_${VERSION}_all.deb"
