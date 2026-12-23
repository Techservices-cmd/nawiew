#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Nawiew installer for Ubuntu 26.04 and the Acer Nitro AN515-45.
# Messages are in Polish, like the rest of the project.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly HERE
readonly MODPROBE_CONF=/etc/modprobe.d/nawiew-acer-wmi.conf
# Only for --force on another model: the module binds to AN515-45 by DMI otherwise.
readonly FORCE_MODPROBE_CONF=/etc/modprobe.d/nawiew-acer-nitro-fan.conf
readonly FORCE_MODULES_LOAD=/etc/modules-load.d/nawiew-acer-nitro-fan.conf
readonly DKMS_NAME=acer-nitro-fan
readonly WMI_SET_FUNCTION_GUID=61EF69EA-865C-4BC3-A502-A0DEBA0CB531
# ACER_CAP_* bits from drivers/platform/x86/acer-wmi.c
readonly CAP_MAILLED=$((1 << 0)) CAP_WIRELESS=$((1 << 1)) CAP_BLUETOOTH=$((1 << 2))
readonly CAP_BRIGHTNESS=$((1 << 3)) CAP_THREEG=$((1 << 4)) CAP_SET_FUNCTION_MODE=$((1 << 5))
readonly CAP_HWMON=$((1 << 11)) CAP_PWM=$((1 << 12))

# Tests point this at a fake /sys tree.
SYSFS_ROOT="${SYSFS_ROOT:-}"

opt_dkms=0 opt_force=0 opt_yes=0 opt_fan_test=1 opt_check=0
need_reboot=0
WORK=""

# ---------------------------------------------------------------- output

if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
    B=$'\e[1m' R=$'\e[0m'
else
    B="" R=""
fi

step() { printf '\n%s==> %s%s\n' "$B" "$*" "$R"; }
msg()  { printf '    %s\n' "$*"; }
warn() { printf '%sUwaga:%s %s\n' "$B" "$R" "$*" >&2; }
die()  { printf '%sBłąd:%s %s\n' "$B" "$R" "$*" >&2; exit 1; }

# ask "Pytanie?" -> 0 for yes. Default is yes; --tak or no terminal answers yes.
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
Użycie: sudo ./install.sh [opcje]

Instaluje Nawiew: usługę nawiewd, polecenie nawiew i aplikację okienkową.
Włącza sterowanie wentylatorami w sterowniku acer_wmi z jądra.

Opcje:
  --dkms          zainstaluj też moduł acer_nitro_fan (sprzętowy CoolBoost);
                  przy Secure Boot przeprowadza przez rejestrację klucza MOK
  --sprawdz       tylko pokaż, co instalator wykrył i co by zrobił (bez sudo)
  --tak, -y       odpowiadaj „tak” na wszystkie pytania
  --bez-testu     pomiń test wentylatorów (Max przez 6 sekund)
  --force         instaluj także na innym systemie lub modelu laptopa
  -h, --help      pokaż tę pomoc

Odinstalowanie: sudo ./uninstall.sh
EOF
}

# ---------------------------------------------------------------- detection

read_file() { local v; v="$(cat "$1" 2>/dev/null)" || return 1; printf '%s' "$v"; }

# hwmon_dir NAME [REQUIRED_FILE]: prints the hwmon directory with that name.
hwmon_dir() {
    local hw
    for hw in "$SYSFS_ROOT"/sys/class/hwmon/hwmon*; do
        [[ "$(read_file "$hw/name")" == "$1" ]] || continue
        [[ -z "${2:-}" || -e "$hw/$2" ]] || continue
        printf '%s\n' "$hw"
        return 0
    done
    return 1
}

# Prints the driver that already offers fan control, if any.
fan_driver() {
    if hwmon_dir acer_nitro_fan pwm1_enable >/dev/null; then
        echo acer_nitro_fan
    elif hwmon_dir acer pwm1_enable >/dev/null; then
        echo acer
    else
        return 1
    fi
}

os_supported() {
    local ID="" VERSION_ID=""
    # shellcheck disable=SC1091
    [[ -r /etc/os-release ]] && . /etc/os-release
    [[ "$ID" == ubuntu && "$VERSION_ID" == 26.04 ]]
}

os_name() {
    local PRETTY_NAME="nieznany system"
    # shellcheck disable=SC1091
    [[ -r /etc/os-release ]] && . /etc/os-release
    printf '%s' "$PRETTY_NAME"
}

model_name() {
    printf '%s %s' "$(read_file "$SYSFS_ROOT/sys/class/dmi/id/sys_vendor" || echo ?)" \
        "$(read_file "$SYSFS_ROOT/sys/class/dmi/id/product_name" || echo ?)"
}

model_supported() {
    [[ "$(read_file "$SYSFS_ROOT/sys/class/dmi/id/sys_vendor")" == Acer ]] \
        && [[ "$(read_file "$SYSFS_ROOT/sys/class/dmi/id/product_name")" == *AN515-45* ]]
}

secure_boot_enabled() {
    local out var
    if command -v mokutil >/dev/null; then
        out="$(mokutil --sb-state 2>&1 || true)"
        [[ "$out" == *"SecureBoot enabled"* ]] && return 0
        [[ "$out" == *"SecureBoot disabled"* ]] && return 1
    fi
    # Last byte of the EFI variable: 1 means enabled.
    var="$SYSFS_ROOT/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
    [[ -r "$var" ]] && [[ "$(od -An -tu1 -j4 -N1 "$var" 2>/dev/null | tr -d ' ')" == 1 ]]
}

# Capability mask for acer_wmi: what the driver enables on its own today,
# plus HWMON and PWM. force_caps replaces the whole mask, so the Wi-Fi and
# Bluetooth switches must stay in it.
compute_caps() {
    local caps=0 current name dev
    current="$(read_file "$SYSFS_ROOT/sys/module/acer_wmi/parameters/force_caps" || echo -1)"
    if [[ "$current" =~ ^[0-9]+$ ]] && (( current >= 0 )); then
        caps=$current
    else
        for name in "$SYSFS_ROOT"/sys/class/rfkill/*/name; do
            case "$(read_file "$name")" in
                acer-wireless)  caps=$(( caps | CAP_WIRELESS )) ;;
                acer-bluetooth) caps=$(( caps | CAP_BLUETOOTH )) ;;
                acer-threeg)    caps=$(( caps | CAP_THREEG )) ;;
            esac
        done
        [[ -e "$SYSFS_ROOT/sys/class/leds/acer-wmi::mail" ]] && caps=$(( caps | CAP_MAILLED ))
        [[ -e "$SYSFS_ROOT/sys/class/backlight/acer-wmi" ]] && caps=$(( caps | CAP_BRIGHTNESS ))
        for dev in "$SYSFS_ROOT"/sys/bus/wmi/devices/*; do
            if [[ "${dev##*/}" == "$WMI_SET_FUNCTION_GUID"* ]]; then
                caps=$(( caps | CAP_SET_FUNCTION_MODE ))
                break
            fi
        done
    fi
    echo $(( caps | CAP_HWMON | CAP_PWM ))
}

# Other modprobe files that set acer_wmi options would fight with ours.
foreign_acer_options() {
    grep -Hs '^[[:space:]]*options[[:space:]]\+acer[-_]wmi' /etc/modprobe.d/*.conf 2>/dev/null \
        | grep -v "^$MODPROBE_CONF:" || true
}

find_mok_cert() {
    local conf value cert=""
    for conf in /etc/dkms/framework.conf /etc/dkms/framework.conf.d/*.conf; do
        [[ -r "$conf" ]] || continue
        value="$(sed -n "s/^[[:space:]]*mok_certificate=[\"']\{0,1\}\([^\"']*\)[\"']\{0,1\}[[:space:]]*$/\1/p" "$conf" | tail -n1)"
        [[ -n "$value" ]] && cert="$value"
    done
    for value in "$cert" /var/lib/shim-signed/mok/MOK.der /var/lib/dkms/mok.pub; do
        if [[ -n "$value" && -r "$value" ]]; then
            printf '%s\n' "$value"
            return 0
        fi
    done
    return 1
}

project_version() {
    sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$HERE/src/nawiew/__init__.py"
}

# ---------------------------------------------------------------- --sprawdz

report() {
    local driver caps conflicts
    step "Wykryty system"
    msg "System:      $(os_name)$(os_supported || echo '  (instalator jest przygotowany dla Ubuntu 26.04)')"
    msg "Laptop:      $(model_name)$(model_supported || echo '  (to nie jest AN515-45)')"
    msg "Jądro:       $(uname -r)"
    if secure_boot_enabled; then
        msg "Secure Boot: włączony"
    else
        msg "Secure Boot: wyłączony albo nieznany"
    fi
    if [[ -d "$SYSFS_ROOT/sys/module/acer_wmi" ]]; then
        msg "acer_wmi:    załadowany, force_caps=$(read_file "$SYSFS_ROOT/sys/module/acer_wmi/parameters/force_caps" || echo ?)"
    else
        msg "acer_wmi:    niezaładowany"
    fi

    step "Co zrobi instalator"
    if driver="$(fan_driver)"; then
        msg "Sterownik $driver już udostępnia wentylatory, konfiguracja acer_wmi nie jest potrzebna."
    else
        caps="$(compute_caps)"
        msg "Zapisze $MODPROBE_CONF z: options acer_wmi force_caps=$caps ($(printf '0x%x' "$caps"))"
        msg "Zapyta o przeładowanie acer_wmi i sprawdzi, czy pojawi się hwmon „acer” z pwm1_enable."
    fi
    conflicts="$(foreign_acer_options)"
    [[ -n "$conflicts" ]] && warn "inne pliki ustawiają opcje acer_wmi:"$'\n'"$conflicts"
    msg "Zainstaluje paczkę nawiew $(project_version) i włączy usługę nawiew."
    msg "Z opcją --dkms: zbuduje moduł $DKMS_NAME, a przy Secure Boot pomoże zarejestrować klucz MOK."
}

# ---------------------------------------------------------------- install steps

build_packages() {
    local version
    version="$(project_version)"
    WORK="$(mktemp -d /tmp/nawiew-install.XXXXXX)"
    chmod 0755 "$WORK"          # apt reads local .deb files as the _apt user
    if [[ -f "$HERE/packaging/build-deb.sh" ]]; then
        bash "$HERE/packaging/build-deb.sh" "$WORK" >/dev/null
    else
        cp "$HERE/dist/nawiew_${version}_all.deb" "$HERE/dist/nawiew-dkms_${version}_all.deb" "$WORK/"
    fi
    chmod 0644 "$WORK"/*.deb
    PKG_MAIN="$WORK/nawiew_${version}_all.deb"
    PKG_DKMS="$WORK/nawiew-dkms_${version}_all.deb"
    [[ -r "$PKG_MAIN" && -r "$PKG_DKMS" ]] || die "Nie udało się przygotować paczek .deb."
}

cleanup() {
    [[ -n "$WORK" && -d "$WORK" ]] && rm -rf "$WORK"
    return 0
}

install_main_package() {
    step "Instaluję paczkę nawiew i zależności"
    apt_install "$PKG_MAIN"
}

# apt_run ARGS...: apt-get with no access to the terminal.
# Run under sudo with output piped (sudo ./install.sh | tee log), apt-get once
# stopped for good after dpkg had finished, in state T, while it was handing the
# terminal back. So: its own session without a controlling terminal (setsid),
# stdin from /dev/null, dpkg without a pseudo-terminal, no debconf dialogs.
# Output still goes to the screen. Ctrl+C stops the installer, and apt-get
# finishes its work on its own, which keeps the package database consistent.
apt_run() {
    DEBIAN_FRONTEND=noninteractive setsid --wait \
        apt-get -y -q -o Dpkg::Use-Pty=0 -o APT::Color=0 "$@" </dev/null
}

# apt_install PACKAGE...: retries once after `apt-get update` (stale package lists).
apt_install() {
    apt_run install "$@" && return 0
    msg "Odświeżam listę paczek i próbuję jeszcze raz."
    apt_run update && apt_run install "$@"
}

wait_for_hwmon() {
    local name="$1" seconds="$2" i
    for (( i = 0; i < seconds * 4; i++ )); do
        hwmon_dir "$name" pwm1_enable >/dev/null && return 0
        sleep 0.25
    done
    return 1
}

refresh_initramfs_if_needed() {
    command -v lsinitramfs >/dev/null || return 0
    # grep without -q reads all input, so pipefail never sees SIGPIPE here.
    if lsinitramfs "/boot/initrd.img-$(uname -r)" 2>/dev/null | grep 'acer-wmi\.ko' >/dev/null; then
        msg "acer_wmi jest w initramfs, odświeżam go."
        update-initramfs -u -k "$(uname -r)" >/dev/null </dev/null
    fi
}

reload_acer_wmi() {
    systemctl stop nawiew.service 2>/dev/null || true
    if ! modprobe -r acer_wmi 2>/dev/null; then
        return 1
    fi
    modprobe acer_wmi
}

configure_acer_wmi() {
    local driver caps conflicts
    step "Sterownik acer_wmi"
    if driver="$(fan_driver)"; then
        msg "Wentylatory już obsługuje sterownik $driver. Pomijam ten krok."
        return 0
    fi
    if [[ ! -d /sys/module/acer_wmi ]] && ! modprobe acer_wmi 2>/dev/null; then
        warn "Nie da się załadować acer_wmi. Pozostaje moduł DKMS: sudo ./install.sh --dkms"
        return 1
    fi
    if [[ "$(modinfo -p acer_wmi 2>/dev/null)" != *force_caps:* ]]; then
        warn "acer_wmi w tym jądrze nie ma parametru force_caps."
        return 1
    fi

    conflicts="$(foreign_acer_options)"
    if [[ -n "$conflicts" ]]; then
        warn "inne pliki też ustawiają opcje acer_wmi i mogą nadpisać nasze:"
        printf '%s\n' "$conflicts" >&2
    fi

    caps="$(compute_caps)"
    cat > "$MODPROBE_CONF" <<EOF
# Nawiew: enables fan control (ACER_CAP_HWMON | ACER_CAP_PWM) in acer_wmi.
# force_caps replaces the whole capability mask, so the bits acer_wmi
# detected on its own (Wi-Fi, Bluetooth, ...) are kept here too.
# $(printf '0x%x' "$caps"). Remove this file (or run uninstall.sh) to undo.
options acer_wmi force_caps=$caps
EOF
    chmod 0644 "$MODPROBE_CONF"
    msg "Zapisano $MODPROBE_CONF (force_caps=$caps)."
    refresh_initramfs_if_needed

    if ! ask "Przeładować teraz acer_wmi? Wi-Fi i Bluetooth mogą zniknąć na kilka sekund."; then
        msg "Zmiana zadziała po ponownym uruchomieniu laptopa."
        need_reboot=1
        return 0
    fi
    if ! reload_acer_wmi; then
        msg "acer_wmi jest teraz w użyciu. Zmiana zadziała po ponownym uruchomieniu laptopa."
        need_reboot=1
        return 0
    fi
    if wait_for_hwmon acer 5; then
        msg "Gotowe: acer_wmi udostępnia sterowanie wentylatorami."
        return 0
    fi

    warn "acer_wmi nie włączył sterowania wentylatorami na tym laptopie. Cofam zmianę."
    rm -f "$MODPROBE_CONF"
    reload_acer_wmi || true
    msg "Zostaje moduł DKMS: sudo ./install.sh --dkms"
    return 1
}

handle_mok() {
    local cert out
    step "Secure Boot: rejestracja klucza DKMS w MOK"
    cert="$(find_mok_cert)" || die "Nie znaleziono certyfikatu, którym DKMS podpisał moduł."
    out="$(mokutil --test-key "$cert" 2>&1 || true)"
    if [[ "$out" == *"already enrolled"* ]]; then
        warn "Klucz $cert jest już w MOK, a jądro i tak odrzuca moduł."
        msg "Sprawdź komunikaty jądra: sudo dmesg | grep -i acer_nitro"
        return 1
    fi

    msg "Moduł podpisano kluczem $cert. Jądro przyjmie go dopiero, gdy zatwierdzisz"
    msg "ten klucz w MOK przy uruchamianiu laptopa."
    msg "mokutil poprosi teraz o jednorazowe hasło (dwa razy). Wymyśl proste,"
    msg "bo przy uruchamianiu wpiszesz je na klawiaturze w układzie angielskim."
    # mokutil asks for the password itself. Talk to the terminal directly, so the
    # prompt shows up even when the installer's output goes through a pipe.
    if { : </dev/tty >/dev/tty; } 2>/dev/null; then
        mokutil --import "$cert" </dev/tty >/dev/tty 2>&1 || die "mokutil nie przyjął klucza."
    else
        mokutil --import "$cert" || die "mokutil nie przyjął klucza."
    fi
    need_reboot=1
    cat <<'EOF'

    Co dalej:
     1. Uruchom laptop ponownie: sudo reboot
     2. Pojawi się niebieski ekran „Perform MOK management”. Naciśnij dowolny
        klawisz w ciągu 10 sekund.
     3. Wybierz „Enroll MOK”, potem „Continue” i „Yes”.
     4. Wpisz hasło ustawione przed chwilą, potem wybierz „Reboot”.
     5. Po starcie systemu uruchom jeszcze raz: sudo ./install.sh --dkms

    Jeśli niebieski ekran zniknie, zanim zdążysz, powtórz punkt 5 i restart.
    Do tego czasu wentylatorami steruje acer_wmi albo firmware w trybie Auto.
EOF
}

install_dkms() {
    local version err
    version="$(project_version)"
    step "Moduł $DKMS_NAME (DKMS)"
    apt_install dkms "linux-headers-$(uname -r)" mokutil || return 1
    apt_install "$PKG_DKMS" || return 1
    if ! model_supported; then
        # --force on another model: bind without the DMI match and load at boot.
        echo "options acer_nitro_fan force=1" > "$FORCE_MODPROBE_CONF"
        echo "acer_nitro_fan" > "$FORCE_MODULES_LOAD"
        msg "Inny model: moduł będzie ładowany z parametrem force=1."
    fi

    if [[ "$(dkms status -m "$DKMS_NAME" -v "$version" -k "$(uname -r)" 2>/dev/null)" != *installed* ]]; then
        warn "Budowa modułu nie powiodła się. Dziennik: /var/lib/dkms/$DKMS_NAME/$version/build/make.log"
        return 1
    fi

    if [[ -d /sys/module/acer_nitro_fan ]]; then
        modprobe -r acer_nitro_fan 2>/dev/null || true   # load the fresh build
    fi
    if err="$(modprobe acer_nitro_fan 2>&1)"; then
        if ! wait_for_hwmon acer_nitro_fan 5; then
            warn "Moduł się załadował, ale nie utworzył czujników. Sprawdź: sudo dmesg | grep -i acer_nitro"
            return 1
        fi
        msg "Moduł działa."
        if [[ -f "$MODPROBE_CONF" ]]; then
            rm -f "$MODPROBE_CONF"
            refresh_initramfs_if_needed
            msg "Usunięto $MODPROBE_CONF: wentylatorami steruje teraz tylko $DKMS_NAME."
            msg "acer_wmi przestanie je udostępniać po ponownym uruchomieniu laptopa."
        fi
        return 0
    fi

    if [[ "$err" == *"Key was rejected"* || "$err" == *"Required key not available"* ]] && secure_boot_enabled; then
        handle_mok
        return 0
    fi
    warn "Nie udało się załadować modułu: $err"
    msg "Szczegóły: sudo dmesg | grep -i acer_nitro"
    return 1
}

start_service() {
    local i
    step "Usługa nawiew"
    systemctl daemon-reload
    systemctl enable nawiew.service >/dev/null 2>&1
    systemctl restart nawiew.service
    for (( i = 0; i < 20; i++ )); do
        nawiew --json >/dev/null 2>&1 && break
        sleep 0.5
    done
    nawiew || true
}

# json_get KEY... : reads a value from `nawiew --json`.
json_get() {
    local out
    out="$(nawiew --json 2>/dev/null)" || return 0
    python3 -I -c '
import json, sys
value = json.loads(sys.argv[1])
for key in sys.argv[2:]:
    value = value.get(key) if isinstance(value, dict) else None
print("" if value is None else value)
' "$out" "$@" 2>/dev/null || true
}

fan_rpm() {
    local cpu gpu
    cpu="$(json_get cpu rpm)"; gpu="$(json_get gpu rpm)"
    echo $(( ${cpu:-0} > ${gpu:-0} ? ${cpu:-0} : ${gpu:-0} ))
}

restore_mode() {
    case "$1" in
        max) nawiew max >/dev/null ;;
        custom) nawiew custom "$2" "$3" >/dev/null ;;
        *) nawiew auto >/dev/null ;;
    esac
}

fan_test() {
    local mode cpu gpu before after
    step "Test wentylatorów"
    if [[ -z "$(json_get backend)" ]]; then
        msg "Usługa nie widzi jeszcze sterownika wentylatorów. Test po ponownym uruchomieniu: nawiew max"
        return 0
    fi
    if ! ask "Włączyć wentylatory na maksimum przez 6 sekund, żeby sprawdzić sterowanie?"; then
        return 0
    fi
    mode="$(json_get mode)"; cpu="$(json_get custom cpu)"; gpu="$(json_get custom gpu)"
    trap 'restore_mode "$mode" "$cpu" "$gpu"; exit 130' INT TERM

    before="$(fan_rpm)"
    nawiew max >/dev/null
    sleep 6
    after="$(fan_rpm)"
    restore_mode "$mode" "$cpu" "$gpu"
    trap - INT TERM

    msg "Obroty przed testem: $before obr./min, na maksimum: $after obr./min."
    if (( after >= before + 500 || after >= 4000 )); then
        msg "Sterowanie działa."
    elif (( before >= 4000 )); then
        msg "Wentylatory już kręciły się szybko, test niczego nie rozstrzyga."
    else
        warn "obroty prawie się nie zmieniły. Sprawdź: nawiew watch, potem nawiew max."
    fi
}

offer_group() {
    local user="${SUDO_USER:-}" groups
    [[ -n "$user" && "$user" != root ]] || return 0
    groups=" $(id -nG "$user" 2>/dev/null) "
    [[ "$groups" =~ \ (sudo|admin|wheel|nawiew)\  ]] && return 0
    if ask "Dodać użytkownika $user do grupy nawiew, żeby zmieniał tryby bez sudo?"; then
        usermod -aG nawiew "$user"
        msg "Dodano. Zadziała po ponownym zalogowaniu."
    fi
}

summary() {
    step "Gotowe"
    msg "Aplikacja: „Nawiew” w menu aplikacji albo polecenie nawiew-gui."
    msg "Terminal:  nawiew (stan), nawiew auto | max | custom 60 70 | coolboost on"
    msg "Odinstalowanie: sudo ./uninstall.sh"
    if (( need_reboot )); then
        printf '\n%s    Uruchom laptop ponownie, żeby dokończyć instalację.%s\n' "$B" "$R"
    fi
}

# ---------------------------------------------------------------- main

parse_args() {
    while (( $# )); do
        case "$1" in
            --dkms) opt_dkms=1 ;;
            --sprawdz|--check) opt_check=1 ;;
            --tak|--yes|-y) opt_yes=1 ;;
            --bez-testu|--no-fan-test) opt_fan_test=0 ;;
            --force|--wymus) opt_force=1 ;;
            -h|--help|--pomoc) usage; exit 0 ;;
            *) usage >&2; die "nieznana opcja: $1" ;;
        esac
        shift
    done
}

main() {
    parse_args "$@"
    if (( opt_check )); then
        report
        return 0
    fi
    [[ $EUID -eq 0 ]] || die "Uruchom instalator z sudo: sudo ./install.sh"

    if ! os_supported; then
        (( opt_force )) || die "Instalator jest przygotowany dla Ubuntu 26.04, a tu jest $(os_name). Wymuszenie: --force"
        warn "inny system niż Ubuntu 26.04: $(os_name)."
    fi
    if ! model_supported; then
        (( opt_force )) || die "To nie jest Acer Nitro AN515-45 ($(model_name)). Wymuszenie: --force"
        warn "inny model laptopa: $(model_name). Sterowanie może nie działać."
    fi

    trap cleanup EXIT
    build_packages
    install_main_package
    configure_acer_wmi || true
    if (( opt_dkms )); then
        install_dkms || true
    fi
    start_service
    if (( opt_fan_test )); then
        fan_test
    fi
    offer_group
    summary
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
