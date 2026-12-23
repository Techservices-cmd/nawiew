# Nawiew: plan realizacji

> Wykonanie: natywnie w tej sesji (superpowers:executing-plans). Kroki w formacie `- [ ]`.

**Cel:** sterownik i aplikacja do wentylatorów Acer Nitro AN515-45 (Auto, Max, Custom, CoolBoost) z instalatorem dla Ubuntu 26.04.

**Architektura:** demon `nawiewd` (root) steruje wentylatorami przez hwmon (`acer_wmi` z `force_caps` albo własny moduł `acer_nitro_fan`), GUI GTK4 i CLI łączą się z nim gniazdem Unix.

**Technologie:** C (moduł jądra, DKMS), Python 3.14 tylko ze stdlib + PyGObject (GTK 4.22, libadwaita 1.9), systemd, dpkg-deb, bash.

**Projekt:** `docs/projekt.md`

## Ograniczenia globalne

- Ubuntu 26.04, jądro 7.0.0-48-generic, Python 3.14, bez pakietów z pip.
- Secure Boot włączony: ścieżka podstawowa nie może wymagać MOK.
- Zero zapisów do rejestrów EC.
- `pwm_enable`: 0 max, 1 custom, 2 auto (tak jak mainline).
- Krzywa CoolBoost: 40°C 30%, 50°C 40%, 60°C 55%, 70°C 75%, 78°C 90%, 85°C 100%.
- Bezpiecznik domyślnie 90°C, zakres 80-95°C, powrót poniżej progu minus 10°C.
- Teksty dla użytkownika po polsku, bez długich myślników, polskie cudzysłowy.
- Nazwa „Nawiew”, ID `io.github.nawiew.Nawiew`, licencja GPL-2.0-or-later.

## Na co uważać w przeglądzie

1. Usługa pada lub jest zatrzymana w trybie Custom: wentylatory muszą wrócić do Auto (`ExecStopPost`, obsługa SIGTERM). Test: `test_shutdown_restores_auto`.
2. Po wybudzeniu firmware wraca do Auto: demon ma przywrócić tryb w kolejnym cyklu. Test: `test_self_heal_after_firmware_reset`.
3. Brak odczytu temperatury (czujnik znika, `-EIO`): po 5 cyklach Auto i komunikat błędu, bez wyjątku w pętli. Test: `test_sensor_failure_falls_back_to_auto`.
4. Złośliwe lub błędne żądania (nie-JSON, za długie, wartości spoza zakresu, użytkownik spoza grup): odrzucenie z komunikatem, bez zmiany stanu. Testy: `test_rejects_invalid_requests`, `test_rejects_unauthorized_peer`.
5. Uszkodzony plik stanu: start z ustawieniami domyślnymi. Test: `test_corrupted_state_uses_defaults`.

---

### Zadanie 1: moduł jądra `acer_nitro_fan` i łatka upstream

**Pliki:** `kernel/acer_nitro_fan/{acer_nitro_fan.c,Makefile,dkms.conf}`, `kernel/patches/0001-platform-x86-acer-wmi-Enable-fan-control-for-Nitro-AN515-45.patch`

**Interfejs (produkuje):** hwmon `name=acer_nitro_fan`: `temp1-3_input` (m°C), `fan1-2_input` (obr./min), `pwm1-2` (0-255), `pwm1-2_enable` (0/1/2), `coolboost` (0/1, tylko gdy GetFunction 0x207 zwraca status 0).

- [ ] Napisać moduł według tabeli WMI z projektu (wejście u32 dla Get, u64 dla Set, status w bajcie 0), mutex, DMI + parametr `force`, PM: suspend/shutdown/remove = auto, resume = poprzedni tryb.
- [ ] `make -C /lib/modules/$(uname -r)/build M=$PWD W=1 modules` bez ostrzeżeń.
- [ ] `checkpatch.pl --no-tree -f acer_nitro_fan.c` bez błędów.
- [ ] Łatka: nowy `quirk_acer_nitro_an515_45` (`.hwmon = true, .pwm = true`) i wpis DMI po „Acer Nitro AN515-58”; `git apply --check` na fragmencie kontekstu.

### Zadanie 2: rdzeń Pythona (stan, krzywa, sprzęt, kontroler)

**Pliki:** `src/nawiew/{__init__,state,curve,hardware,controller}.py`, `tests/test_{state,curve,hardware,controller}.py`

**Interfejs (produkuje):**
- `hardware.FanMode(IntEnum)`: `MAX=0, CUSTOM=1, AUTO=2`
- `hardware.Readings` (dataclass): `cpu_temp, gpu_temp, sys_temp: float|None`, `cpu_rpm, gpu_rpm: int|None`, `cpu_mode, gpu_mode: FanMode|None`, `cpu_duty, gpu_duty: int|None`, `coolboost: bool|None`
- `hardware.Backend`: `name: str`, `has_hw_coolboost: bool`, `read() -> Readings`, `set_mode(fan: str, mode: FanMode)`, `set_duty(fan: str, percent: int)`, `set_coolboost(on: bool)`; `fan` to `"cpu"` albo `"gpu"`
- `hardware.HwmonBackend(path: Path, name: str)`, `hardware.MockBackend()`, `hardware.find_backend(sysfs_root: Path = Path("/sys")) -> Backend | None`
- `curve.COOLBOOST_CURVE`, `curve.interpolate(curve, temp) -> float`, `curve.AdaptiveFan(...).step(temp: float, dt: float) -> int`
- `state.Settings` (dataclass: `mode="auto", cpu=50, gpu=50, coolboost=False, failsafe_temp=90, coolboost_engine="auto"`), `state.load_settings(path) -> Settings`, `state.save_settings(path, settings)`
- `controller.Controller(backend, settings, state_path=None, clock=time.monotonic)`: `tick() -> dict`, `set_mode(str)`, `set_custom(cpu, gpu)`, `set_coolboost(bool)`, `update_settings(**kw)`, `shutdown()`, `status() -> dict`

- [ ] Testy: interpolacja punktów krzywej i poza zakresem; ograniczenia narastania i histereza; backend hwmon na sztucznym drzewie (odczyt, zapis, wybór `acer_nitro_fan` przed `acer`, `acer` bez `pwm1_enable` odrzucony, zapasowy k10temp); kontroler: każdy tryb ustawia właściwe `pwm_enable`, CoolBoost sprzętowy vs programowy, bezpiecznik z histerezą, `test_self_heal_after_firmware_reset`, `test_sensor_failure_falls_back_to_auto`, `test_shutdown_restores_auto`, `test_corrupted_state_uses_defaults`.
- [ ] Implementacja, `python3 -m unittest discover -s tests` zielone.

### Zadanie 3: demon i protokół

**Pliki:** `src/nawiew/{protocol,daemon,sdnotify}.py`, `tests/test_daemon.py`

**Interfejs:** `python3 -m nawiew.daemon --socket PATH --state PATH --backend auto|mock --sysfs-root PATH`; protokół z projektu; `protocol.validate_request(dict) -> dict` (rzuca `ProtocolError`).

- [ ] Testy na prawdziwym gnieździe w katalogu tymczasowym z `MockBackend`: status, subscribe (2 ramki), set_mode/set_custom/set_coolboost/set_settings, `test_rejects_invalid_requests`, `test_rejects_unauthorized_peer` (wstrzyknięty sprawdzacz uprawnień).
- [ ] Implementacja: asyncio, SO_PEERCRED, limit 4 KiB, SIGTERM -> `shutdown()`, sd_notify READY/WATCHDOG.

### Zadanie 4: klient i CLI

**Pliki:** `src/nawiew/{client,cli}.py`, `bin/{nawiewd,nawiew,nawiew-gui}`, `tests/test_cli.py`

**Interfejs:** `client.Client(socket_path).request(dict) -> dict`, `.subscribe() -> Iterator[dict]`; `cli.main(argv) -> int` (0 sukces, 1 błąd usługi, 2 błąd użycia).

- [ ] Testy CLI przeciw demonowi z mockiem: `status`, `max`, `custom 60 70`, `coolboost on`, `--json`, zły argument -> kod 2.
- [ ] Implementacja z polskimi komunikatami.

### Zadanie 5: GUI

**Pliki:** `src/nawiew/gui/{__init__,app,connection,gauge}.py`, `src/nawiew/gui/style.css`

- [ ] Wczytać skille frontend-design, apple-design, strony-po-ludzku i ustalić kierunek wizualny.
- [ ] `connection.DaemonConnection` (Gio, asynchronicznie, ponowne łączenie z narastającym odstępem), `gauge.Gauge` (Gtk.DrawingArea z opisem dla czytników ekranu), okno z kaflami, wyborem trybu, suwakami, CoolBoost i banerami.
- [ ] Test ręczny przez Broadway: demon z mockiem + `GDK_BACKEND=broadway`, zrzuty ekranu, klawiatura, wąskie okno.

### Zadanie 6: pakiety i instalator

**Pliki:** `data/{nawiew.service,nawiew-restore,io.github.nawiew.Nawiew.desktop,io.github.nawiew.Nawiew.svg}`, `packaging/build-deb.sh`, `packaging/nawiew/DEBIAN/*`, `packaging/nawiew-dkms/DEBIAN/*`, `install.sh`, `uninstall.sh`

- [ ] Plik usługi z projektu, skrypt przywracający Auto (działa bez Pythona, czyste sysfs).
- [ ] `build-deb.sh` -> `dist/nawiew_1.0.0_all.deb`, `dist/nawiew-dkms_1.0.0_all.deb`; `dpkg-deb -I/-c` poprawne.
- [ ] `install.sh`/`uninstall.sh` z kontrolami z projektu; `bash -n` i shellcheck (jeśli jest).

### Zadanie 7: testy końcowe i dokumentacja

**Pliki:** `README.md`

- [ ] Cały zestaw testów, kompilacja modułu, budowa paczek.
- [ ] README po polsku (instalacja, użycie, odinstalowanie, rozwiązywanie problemów), sprawdzone skryptem pisz-po-ludzku i checkerem myślników.
- [ ] Instalacja na sprzęcie przez użytkownika, potem weryfikacja przez CLI.
