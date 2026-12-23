# Nawiew: projekt (wariant C)

Data: 2026-12-20. Status: zatwierdzony przez użytkownika (wariant C).

## Po co

Odpowiednik NitroSense z Windows dla Acer Nitro 5 AN515-45 na Ubuntu 26.04.1 LTS.
Użytkownik chce sterować wentylatorami w trzech trybach (Auto, Max, Custom) i mieć
CoolBoost, który dobiera obroty w locie. Do tego sterownik i instalator.

## Cele

- Tryby: Auto (firmware steruje), Max (oba wentylatory na 100%), Custom (osobne
  suwaki CPU i GPU, 0-100%).
- CoolBoost w trybie Auto. Dwa silniki: sprzętowy (metoda WMI APGeAction, tylko
  z modułem DKMS) i programowy (demon dobiera obroty co sekundę według ostrzejszej
  krzywej z przewidywaniem trendu temperatury).
- Działa przy włączonym Secure Boot bez kluczy MOK (ścieżka podstawowa).
- Ustawienia przeżywają restart i uśpienie.
- Bezpiecznik termiczny: od 90°C (próg konfigurowalny 80-95°C) wentylatory na Max,
  powrót poniżej progu minus 10°C.
- Instalator: paczka .deb + `install.sh` / `uninstall.sh` dla Ubuntu 26.04.

## Nie-cele

- Podświetlenie klawiatury RGB, limity baterii, profile zasilania (platform_profile
  na AN515-45 zwraca -EIO według testera Linuwu-Sense).
- Inne modele niż AN515-45 (możliwe z flagą `--force`, bez gwarancji).
- Kopiowanie nazwy, logo i grafiki Acera.

## Anty-cele (porażka, nawet jeśli „działa”)

- Wentylatory zostają na niskich obrotach po awarii usługi.
- Bezpośrednie zapisy do rejestrów EC (Secure Boot je blokuje, a błędny rejestr
  może zepsuć ładowanie baterii).
- Instalator zostawia system w stanie gorszym niż przed instalacją.

## Fakty o sprzęcie (zweryfikowane)

- Laptop: Acer Nitro AN515-45, BIOS V1.14, płyta Scala_CAS, Ubuntu 26.04.1, jądro
  7.0.0-48-generic, Secure Boot włączony, lockdown `integrity`, brak kluczy MOK.
- Obecne GUID-y WMI: gaming `7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56` (WMBH),
  APGeAction `61EF69EA-865C-4BC3-A502-A0DEBA0CB531` (WMAA), zdarzenia `676AA15E-...`.
- `acer_wmi` w jądrze 7.0 ma sterowanie wentylatorami (hwmon `pwm1/2`,
  `pwm1/2_enable`, metody 14-17), aktywne tylko dla modeli z listy. AN515-45
  na liście nie ma.
- `force_caps` nadpisuje całą maskę. Dziś na tym laptopie aktywne są WIRELESS (bit 1),
  BLUETOOTH (bit 2), SET_FUNCTION_MODE (bit 5) = 0x26. Docelowo 0x26 | HWMON (bit 11)
  | PWM (bit 12) = 0x1826.

## Interfejs WMI (mainline acer-wmi + napejoon)

| Metoda | GUID | ID | Wejście | Wynik |
|---|---|---|---|---|
| GetGamingSysInfo | gaming | 5 | u32: `0x0001 \| sensor<<8` | bajt 0 status, bity 8-23 wartość |
| (wspierane czujniki) | gaming | 5 | u32: `0x0000` | bity 24-39 maska, bit `id-1` |
| SetGamingFanBehavior | gaming | 14 | u64: bitmapa wentylatorów (CPU bit 0, GPU bit 3), tryb CPU bity 16-17, GPU 22-23 | bajt 0 status |
| GetGamingFanBehavior | gaming | 15 | u32: bitmapa | tryb CPU bity 8-9, GPU 14-15 |
| SetGamingFanSpeed | gaming | 16 | u64: id (CPU 1, GPU 4) bity 0-7, procent bity 8-15 | bajt 0 status |
| GetGamingFanSpeed | gaming | 17 | u32: id | procent bity 8-15 |
| SetFunction (CoolBoost) | APGeAction | 1 | u64: `0x07 \| on<<16` | bajt 0 status |
| GetFunction (CoolBoost) | APGeAction | 2 | u32: `0x207` | bajt 0 status, bajt 1 == 1 włączony |

Tryby: 1 auto, 2 max (turbo), 3 custom. Czujniki: 1 temp. CPU, 2 obroty CPU,
3 temp. systemu, 6 obroty GPU, 10 temp. GPU.

CoolBoost sprzętowy potwierdzono na AN515-44, na AN515-45 nie. Moduł sprawdza
odczyt przy starcie i ukrywa atrybut, jeśli firmware nie odpowiada poprawnie.

## Wybrane podejście: C

Rozważone:

- A. Wbudowany `acer_wmi` włączony przez `force_caps` + CoolBoost programowy. Zero
  kluczy MOK, przeżywa aktualizacje jądra. Brak sprzętowego CoolBoost.
- B. Własny moduł DKMS. Pełna kontrola i sprzętowy CoolBoost, ale rejestracja MOK
  i kod w jądrze, którego nie da się uruchomić bez udziału użytkownika.
- C (wybrane przez użytkownika). A jako podstawa, B jako opcja (`install.sh --dkms`),
  plus łatka upstream dodająca AN515-45 do `acer_wmi`.

## Architektura

```
GTK4/libadwaita GUI ─┐
                     ├─ JSON po gnieździe Unix /run/nawiew/nawiew.sock ─ nawiewd (root, systemd)
nawiew (CLI) ────────┘                                                     │
                                                    backend hwmon: acer_nitro_fan (DKMS) albo acer (acer_wmi)
```

### Sterowniki jądra

1. Ścieżka podstawowa: `/etc/modprobe.d/nawiew-acer-wmi.conf` z
   `options acer_wmi force_caps=<maska>`. Maskę liczy instalator z obecnego stanu
   (rfkill, diody) i dodaje HWMON | PWM. Weryfikacja: po przeładowaniu `acer_wmi`
   musi istnieć hwmon `acer` z `pwm1_enable`. Jeśli nie, instalator cofa plik.
2. Moduł `acer_nitro_fan` (DKMS, GPL-2.0):
   - wiąże się przez DMI (Acer + „Nitro AN515-45”), parametr `force` dla innych;
   - hwmon `acer_nitro_fan`: temp1-3, fan1-2, pwm1-2, pwm1-2_enable (0 max,
     1 custom, 2 auto, jak w mainline);
   - atrybut `coolboost` (0/1) w katalogu hwmon, widoczny tylko gdy odczyt działa;
   - przy wyładowaniu, wyłączeniu i uśpieniu przywraca auto; po wybudzeniu
     przywraca ostatni tryb;
   - mutex wokół wywołań WMI, pełna walidacja wejścia.
   Gdy moduł jest zainstalowany, instalator usuwa `force_caps`, żeby nie było dwóch
   sterowników tych samych wentylatorów.
3. Łatka `0001-platform-x86-acer-wmi-Enable-fan-control-for-Nitro-AN515-45.patch`
   (quirk `.hwmon = true, .pwm = true`, bez platform_profile). Do wysłania po
   potwierdzeniu na sprzęcie.

### Demon `nawiewd` (Python 3, tylko biblioteka standardowa)

- asyncio: pętla sterowania co 1 s + serwer gniazda.
- Backend wybierany automatycznie: `acer_nitro_fan` > `acer` (z pwm) > brak (błąd
  w statusie). Backend testowy `mock` z symulacją temperatur (do testów i podglądu).
- Logika trybów: auto = `pwm_enable=2`; max = `0`; custom = `1` + `pwm`; CoolBoost
  sprzętowy = auto + `coolboost=1`; CoolBoost programowy = custom + krzywa.
- Krzywa CoolBoost (temperatura efektywna = T + 3 s × dT/dt, ograniczona do +8°C):
  40°C 30%, 50°C 40%, 60°C 55%, 70°C 75%, 78°C 90%, 85°C 100%. Wentylator CPU liczy
  z max(T_CPU, T_GPU - 5), GPU odwrotnie. Wzrost do 15 pkt/s, spadek 3 pkt/s,
  histereza 3°C w dół.
- Samonaprawa: co cykl porównuje `pwm_enable` i `pwm` ze stanem docelowym i poprawia
  różnice (to obsługuje też wybudzenie, po którym firmware wraca do auto).
- Awaria czujników przez 5 cykli: przełącza firmware na auto i zgłasza błąd.
- Stan w `/var/lib/nawiew/state.json` (zapis atomowy).
- Gniazdo 0666, autoryzacja przez SO_PEERCRED: odczyt statusu dla każdego, zmiany
  dla root, grup `sudo` i `nawiew`. Limit 4 KiB na wiadomość, ścisła walidacja.
- systemd: `Type=notify`, `WatchdogSec=15`, `Restart=on-failure`,
  `ExecStopPost=nawiew-restore` (przywraca auto nawet po awarii), utwardzenie
  (`ProtectSystem=strict`, `ProtectHome`, `NoNewPrivileges`,
  `RestrictAddressFamilies=AF_UNIX`, `ReadWritePaths=/var/lib/nawiew`).
- Przy zatrzymaniu: auto + CoolBoost off.

### Protokół

Linie JSON. Żądania: `status`, `subscribe` (status co sekundę), `set_mode`
(`auto|max|custom`), `set_custom` (`cpu`, `gpu`: 0-100), `set_coolboost` (`on`),
`set_settings` (`failsafe_temp`, `coolboost_engine`: `auto|hardware|software`).
Odpowiedź: `{"ok": true, ...}` albo `{"ok": false, "error": "..."}`.

### CLI `nawiew`

`nawiew` (status), `nawiew auto|max`, `nawiew custom CPU GPU`,
`nawiew coolboost on|off`, `nawiew watch`, `--json`. Komunikaty po polsku.

### GUI `nawiew-gui` (GTK4 + libadwaita, Python)

- Dwa kafle CPU i GPU: temperatura (łuk), obroty, procent mocy.
- Wybór trybu: Auto / Max / Custom. Suwaki w Custom. CoolBoost jako przełącznik,
  aktywny w Auto.
- Banery: bezpiecznik aktywny, usługa niedostępna (z poleceniem naprawy), brak
  uprawnień.
- Dostępność: etykiety dla czytników ekranu, pełna obsługa klawiatury, ograniczony
  ruch zgodnie z ustawieniami systemu, wysoki kontrast.
- Szczegóły wyglądu ustalane na etapie UI według skilli Apple Design i Frontend Design.

### Instalator

- `packaging/build-deb.sh` buduje `nawiew_<wersja>_all.deb` i `nawiew-dkms_<wersja>_all.deb`.
- `install.sh` (sudo): sprawdza Ubuntu 26.04, model, jądro z obsługą pwm w
  `acer_wmi`; instaluje zależności i paczkę; pisze konfigurację `force_caps`,
  pyta o przeładowanie `acer_wmi`; weryfikuje hwmon; opcjonalny test wentylatorów
  (Max 5 s, porównanie obrotów, powrót do Auto); uruchamia usługę.
  `--dkms`: moduł DKMS i obsługa MOK (klucz DKMS, `mokutil --import`, instrukcja
  restartu).
- `uninstall.sh`: przywraca Auto, zatrzymuje usługę, usuwa paczki i konfigurację,
  przeładowuje `acer_wmi`.

## Testy

- Jednostkowe (unittest): backend na sztucznym drzewie sysfs, logika trybów,
  krzywa, bezpiecznik, samonaprawa, zapis stanu, protokół i autoryzacja, CLI.
- Moduł: kompilacja na 7.0.0-48 z `W=1`, `checkpatch.pl`.
- Paczki: budowa, `dpkg-deb -c/-I`, shellcheck skryptów (jeśli dostępny).
- GUI: backend `mock`, podgląd przez GTK Broadway w przeglądarce, klawiatura,
  zmiana rozmiaru okna.
- Sprzęt: po uruchomieniu instalatora przez użytkownika, testy przez CLI.

## Decyzje pozostawione wykonawcy (moje)

- Nazwa „Nawiew”, identyfikator `io.github.nawiew.Nawiew`.
- Licencja GPL-2.0-or-later dla całości (moduł jądra wymaga GPL).
- Suwaki Custom 0-100% z krokiem 5%, bezpiecznik chroni przed przegrzaniem.
