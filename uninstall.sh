#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Removes Nawiew and puts the fans back under firmware control.

set -euo pipefail

readonly MODPROBE_CONF=/etc/modprobe.d/nawiew-acer-wmi.conf
readonly FORCE_MODPROBE_CONF=/etc/modprobe.d/nawiew-acer-nitro-fan.conf
readonly FORCE_MODULES_LOAD=/etc/modules-load.d/nawiew-acer-nitro-fan.conf

opt_yes=0 opt_keep=0
need_reboot=0

if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
    B=$'\e[1m' R=$'\e[0m'
else
    B="" R=""
fi

step() { printf '\n%s==> %s%s\n' "$B" "$*" "$R"; }
msg()  { printf '    %s\n' "$*"; }
die()  { printf '%sBłąd:%s %s\n' "$B" "$R" "$*" >&2; exit 1; }

ask() {
    local answer
    if (( opt_yes )) || [[ ! -t 0 ]]; then
        return 0
    fi
    read -r -p "    $1 [T/n] " answer || return 1
    case "${answer,,}" in
        ""|t|tak|y|yes) return 0 ;;
        *) return 1 ;;
    esac
}

usage() {
    cat <<'EOF'
Użycie: sudo ./uninstall.sh [opcje]

Zatrzymuje usługę nawiew, przywraca tryb Auto, usuwa paczki nawiew
i nawiew-dkms oraz konfigurację sterownika acer_wmi.

Opcje:
  --zostaw-ustawienia   nie usuwaj zapisanych ustawień (/var/lib/nawiew)
  --tak, -y             odpowiadaj „tak” na wszystkie pytania
  -h, --help            pokaż tę pomoc
EOF
}

# apt-get with no access to the terminal; see apt_run in install.sh for why.
apt_run() {
    DEBIAN_FRONTEND=noninteractive setsid --wait \
        apt-get -y -q -o Dpkg::Use-Pty=0 -o APT::Color=0 "$@" </dev/null
}

installed() {
    [[ "$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null || true)" == "install ok installed" ]]
}

parse_args() {
    while (( $# )); do
        case "$1" in
            --zostaw-ustawienia|--keep-settings) opt_keep=1 ;;
            --tak|--yes|-y) opt_yes=1 ;;
            -h|--help|--pomoc) usage; exit 0 ;;
            *) usage >&2; die "nieznana opcja: $1" ;;
        esac
        shift
    done
}

main() {
    parse_args "$@"
    [[ $EUID -eq 0 ]] || die "Uruchom z sudo: sudo ./uninstall.sh"

    step "Przywracam tryb Auto"
    systemctl stop nawiew.service 2>/dev/null || true
    if [[ -x /usr/lib/nawiew/nawiew-restore ]]; then
        /usr/lib/nawiew/nawiew-restore || true
    fi
    msg "Wentylatorami steruje firmware laptopa."

    if installed nawiew-dkms; then
        step "Usuwam moduł acer_nitro_fan (nawiew-dkms)"
        apt_run purge nawiew-dkms
    fi
    rm -f "$FORCE_MODPROBE_CONF" "$FORCE_MODULES_LOAD"

    if installed nawiew; then
        step "Usuwam paczkę nawiew"
        if (( opt_keep )); then
            apt_run remove nawiew
        else
            apt_run purge nawiew
        fi
    fi

    if [[ -f "$MODPROBE_CONF" ]]; then
        step "Konfiguracja acer_wmi"
        rm -f "$MODPROBE_CONF"
        msg "Usunięto $MODPROBE_CONF."
        if command -v lsinitramfs >/dev/null \
            && lsinitramfs "/boot/initrd.img-$(uname -r)" 2>/dev/null | grep 'acer-wmi\.ko' >/dev/null; then
            update-initramfs -u -k "$(uname -r)" >/dev/null </dev/null
        fi
        if ask "Przeładować teraz acer_wmi? Wi-Fi i Bluetooth mogą zniknąć na kilka sekund."; then
            if modprobe -r acer_wmi 2>/dev/null && modprobe acer_wmi; then
                msg "acer_wmi działa znowu z ustawieniami domyślnymi."
            else
                msg "acer_wmi jest w użyciu. Zmiana zadziała po ponownym uruchomieniu laptopa."
                need_reboot=1
            fi
        else
            need_reboot=1
        fi
    fi

    step "Gotowe"
    msg "Nawiew został usunięty."
    msg "Jeśli instalator rejestrował klucz DKMS w MOK, klucz zostaje: korzystają z niego"
    msg "też inne moduły DKMS. Usunięcie klucza: sudo mokutil --delete <plik certyfikatu>"
    if (( need_reboot )); then
        printf '\n%s    Uruchom laptop ponownie, żeby acer_wmi wrócił do ustawień domyślnych.%s\n' "$B" "$R"
    fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
