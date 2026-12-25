# Nawiew

[![Testy na gałęzi main](https://github.com/Techservices-cmd/nawiew/actions/workflows/testy.yml/badge.svg?branch=main)](https://github.com/Techservices-cmd/nawiew/actions/workflows/testy.yml?query=branch%3Amain)

Sterowanie wentylatorami laptopa Acer Nitro 5 AN515-45 w Ubuntu 26.04. Trzy tryby (Auto, Max, Custom) i CoolBoost, czyli to samo, co w zakładce wentylatorów aplikacji NitroSense pod Windows.

Nawiew to nieoficjalne narzędzie, niezwiązane z firmą Acer.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/zrzut-ciemny.png">
  <img src="docs/zrzut-jasny.png" width="720" alt="Okno Nawiewu w trybie Auto: tarcze z temperaturą CPU i GPU, obroty obu wentylatorów, przełącznik trybów Auto, Max i Custom oraz przełącznik CoolBoost.">
</picture>

Zrzut z AN515-45 z prawdziwymi odczytami. Wygląd okna dopasowuje się do jasnego albo ciemnego motywu systemu.

## Co dostajesz

- Usługa `nawiewd` (systemd). Co sekundę czyta temperatury i ustawia wentylatory. Działa jako root, bo tylko root może pisać do sterownika.
- Aplikacja „Nawiew” (GTK4 i libadwaita). Dwie tarcze z temperaturą CPU i GPU, obroty, przełącznik trybów, suwaki i CoolBoost.
- Polecenie `nawiew`: to samo z terminala, także w formacie JSON.
- Tryb gry: gdy działa gra albo wymagający program, wentylatory chłodzą mocniej, żeby procesor i karta graficzna nie zwalniały od temperatury.
- Sterownik: domyślnie `acer_wmi` z jądra Ubuntu, w którym instalator włącza obsługę wentylatorów. Opcjonalnie własny moduł `acer_nitro_fan` (DKMS) i łatka do jądra, która dopisuje AN515-45 do listy obsługiwanych modeli.

## Instalacja

### Pobranie

Gotowe wydania są na stronie [Releases](https://github.com/Techservices-cmd/nawiew/releases/latest). Do instalacji z instalatorem pobierz archiwum z kodem i rozpakuj je:

```bash
wget -O nawiew-1.0.8.tar.gz https://github.com/Techservices-cmd/nawiew/archive/refs/tags/v1.0.8.tar.gz
tar xzf nawiew-1.0.8.tar.gz && cd nawiew-1.0.8
```

To samo archiwum znajdziesz na stronie wydania jako „Source code (tar.gz)”. Polecenia dotyczą wydania 1.0.8. Jeśli pobierasz nowsze, podmień w nich numer wersji.

### Instalator

Najpierw sprawdź, co instalator wykrył. To polecenie niczego nie zmienia i nie wymaga sudo:

```bash
./install.sh --sprawdz
```

Potem zainstaluj:

```bash
sudo ./install.sh
```

Instalator po kolei:

1. Sprawdza, czy to Ubuntu 26.04 i laptop AN515-45. Na innym systemie lub modelu przerywa (wymuszenie: `--force`).
2. Buduje paczkę `nawiew_1.0.8_all.deb` i instaluje ją razem z zależnościami.
3. Zapisuje `/etc/modprobe.d/nawiew-acer-wmi.conf`. Plik włącza w `acer_wmi` czujniki i sterowanie wentylatorami, a zostawia przełączniki Wi-Fi i Bluetooth, które sterownik wykrył sam. Na AN515-45 wychodzi `force_caps=6182` (0x1826).
4. Pyta, czy przeładować `acer_wmi` od razu. Wi-Fi i Bluetooth znikają wtedy na kilka sekund. Jeśli odmówisz, zmiana zadziała po restarcie.
5. Sprawdza, czy sterownik udostępnił wentylatory. Jeśli nie, usuwa plik z punktu 3 i proponuje moduł DKMS.
6. Uruchamia usługę i proponuje test: Max przez 6 sekund, porównanie obrotów, powrót do poprzedniego trybu.

Opcje: `--tak` odpowiada „tak” na wszystkie pytania, `--bez-testu` pomija test wentylatorów.

### Sama paczka .deb

Bez instalatora możesz pobrać z wydania samą paczkę i zainstalować ją przez apt:

```bash
wget https://github.com/Techservices-cmd/nawiew/releases/download/v1.0.8/nawiew_1.0.8_all.deb
sudo apt install ./nawiew_1.0.8_all.deb
```

Paczka instaluje usługę, aplikację i polecenie `nawiew`, ale nie zmienia ustawień `acer_wmi`. Bez tego usługa nie znajdzie sterownika, a wentylatorami dalej steruje firmware. Na AN515-45 włączysz sterowanie tak:

```bash
echo "options acer_wmi force_caps=6182" | sudo tee /etc/modprobe.d/nawiew-acer-wmi.conf
```

Potem uruchom laptop ponownie. Wartość 6182 pasuje do AN515-45. Na innym modelu użyj instalatora, bo on ją wylicza. Polecenie `sudo apt purge nawiew` usuwa paczkę razem z tym plikiem.

Sumy kontrolne SHA-256 obu paczek są w opisie wydania. Sprawdzisz je poleceniem `sha256sum nawiew*.deb`.

### Moduł DKMS

```bash
sudo ./install.sh --dkms
```

Moduł `acer_nitro_fan` jest potrzebny w dwóch sytuacjach: gdy `acer_wmi` z jądra nie zadziała albo gdy chcesz sprzętowego CoolBoost. Sprzętowy CoolBoost potwierdzono na AN515-44. Jeśli firmware AN515-45 go nie obsługuje, moduł ukrywa tę funkcję, a Nawiew liczy CoolBoost sam.

Przy włączonym Secure Boot jądro załaduje moduł dopiero wtedy, gdy zatwierdzisz klucz, którym DKMS go podpisał. Instalator przeprowadzi Cię przez to:

1. `mokutil` poprosi o jednorazowe hasło. Wymyśl proste, bo przy starcie laptopa wpiszesz je na klawiaturze w układzie angielskim.
2. Uruchom laptop ponownie. Pojawi się niebieski ekran „Perform MOK management”. Naciśnij dowolny klawisz w ciągu 10 sekund.
3. Wybierz „Enroll MOK”, potem „Continue” i „Yes”, wpisz hasło i wybierz „Reboot”.
4. Po starcie systemu uruchom jeszcze raz `sudo ./install.sh --dkms`. Instalator załaduje moduł i usunie konfigurację `acer_wmi`, żeby wentylatorami sterował jeden sterownik.

Do czasu zatwierdzenia klucza wentylatorami steruje `acer_wmi` albo firmware w trybie Auto.

Bez instalatora pobierz z wydania paczkę `nawiew-dkms` i zainstaluj ją razem z nagłówkami jądra:

```bash
wget https://github.com/Techservices-cmd/nawiew/releases/download/v1.0.8/nawiew-dkms_1.0.8_all.deb
sudo apt install dkms linux-headers-$(uname -r) ./nawiew-dkms_1.0.8_all.deb
```

Przy włączonym Secure Boot zarejestruj klucz sam poleceniem `sudo mokutil --import /var/lib/shim-signed/mok/MOK.der` (jeśli tego pliku nie ma, podaj `/var/lib/dkms/mok.pub`), a potem wykonaj kroki 2 i 3 z listy wyżej.

## Tryby

| Tryb | Co robi |
|---|---|
| Auto | Obroty dobiera firmware laptopa, jak po wyjęciu z pudełka. |
| Max | Oba wentylatory na 100%. |
| Custom | Stała moc każdego wentylatora, od 0 do 100% co 5%. |
| CoolBoost | Działa w trybie Auto. Podnosi obroty wcześniej niż firmware, gdy temperatura rośnie. |

CoolBoost ma dwa silniki. Sprzętowy włącza funkcję firmware (tylko z modułem DKMS i tylko jeśli firmware ją ma). Programowy liczy obroty w usłudze według krzywej:

| Temperatura | 40°C | 50°C | 60°C | 70°C | 78°C | 85°C |
|---|---|---|---|---|---|---|
| Moc wentylatora | 30% | 40% | 55% | 75% | 90% | 100% |

Usługa patrzy 3 sekundy do przodu: do bieżącej temperatury dodaje tempo wzrostu (najwyżej 8°C). Moc rośnie do 15 punktów na sekundę, a spada o 3 punkty na sekundę i dopiero po ochłodzeniu o 3°C, żeby wentylatory nie pulsowały. Wentylator CPU bierze pod uwagę także GPU (temperaturę GPU minus 5°C), a wentylator GPU odwrotnie, bo oba chłodzą wspólny radiator.

Silnik wybierzesz w ustawieniach aplikacji albo poleceniem `nawiew ustawienia --silnik auto|hardware|software`.

Bezpiecznik działa w każdym trybie, także w Custom. Gdy CPU albo GPU przekroczy próg (domyślnie 90°C, do wyboru 80-95°C), oba wentylatory idą na maksimum i zostają tam, aż temperatura spadnie o 10°C.

Usługa pilnuje też, czy wentylatory się kręcą. Gdy sama ustawia obroty (Max, Custom, programowy CoolBoost), a wentylator z mocą co najmniej 40% przez 20 sekund pokazuje 0 obr./min, okno, `nawiew status` i dziennik usługi ostrzegają, że wentylator stoi. Zwykle blokuje go kurz, kabel albo coś pod laptopem. W trybie Auto obrotami rządzi firmware, które może zatrzymać chłodny wentylator, więc tam usługa tego nie sprawdza.

## Tryb gry

Gorący procesor i karta graficzna obniżają taktowanie, a gra traci wtedy klatki i płynność. Tryb gry chłodzi mocniej, zanim do tego dojdzie. Gdy usługa wykryje grę albo wymagający program, w trybie Auto włącza na ten czas CoolBoost (albo, do wyboru, tryb Max). Po zakończeniu gry trzyma mocniejsze chłodzenie jeszcze minutę, bo laptop stygnie, a potem wraca do zwykłej pracy. W trybach Max i Custom tryb gry nie zmienia obrotów. Bezpiecznik działa niezależnie od niego.

Co włącza tryb gry:

- gra Steam, każdy program Windows uruchomiony przez Wine albo Proton (także z Lutris, Heroic i Bottles) oraz wszystko, co działa w gamescope;
- program z Twojej listy, na przykład Blender, OBS albo DaVinci Resolve: `nawiew gra --dodaj blender`;
- duże obciążenie, które trwa: średnio co najmniej 60% wszystkich wątków procesora przez 30 sekund, na przykład kompilacja albo renderowanie. Kończy się, gdy średnia spadnie poniżej 40%.

Co 5 sekund usługa przegląda w tym celu listę procesów zwykłych użytkowników w `/proc`: nazwy programów, wiersze poleceń i zużyty czas procesora, czyli to, co widzi każdy użytkownik. Przegląd trwa około 12 ms. Z tej listy zapamiętuje tylko nazwę wykrytego programu: w dzienniku usługi (na przykład `Game mode on: Cyberpunk2077 (game)`) i na liście sesji opisanej niżej. Niczego nigdzie nie wysyła.

```bash
nawiew gra                              # co jest wykrywane i co działa teraz
nawiew gra --dodaj blender --dodaj obs  # programy traktowane jak gra
nawiew gra --usun obs
nawiew gra --chlodzenie max             # na czas gry oba wentylatory na 100%
nawiew gra --dla "Stardew Valley" auto  # ta gra bez mocniejszego chłodzenia
nawiew gra --wykrywanie games           # tylko gry i programy z listy, bez obciążenia
nawiew gra --sesje                      # ostatnie sesje: kiedy, jak długo i jak gorąco
nawiew gra --wykrywanie off             # tryb gry wyłączony
```

Wybrana gra albo program może mieć własne chłodzenie, inne niż reszta: `nawiew gra --dla NAZWA max` (albo `coolboost`, albo `auto`, czyli bez mocniejszego chłodzenia). Przydaje się, gdy lekka gra nie potrzebuje szumu CoolBoost, a wymagająca ma dostać 100% obrotów. Nazwa to ta, którą pokazuje tryb gry, na przykład `Cyberpunk2077`; wielkość liter i końcówka `.exe` nie mają znaczenia. `nawiew gra --dla NAZWA default` przywraca ustawienie ogólne. Lista mieści 32 gry i programy.

Na czas trybu gry usługa przełącza też profil zasilania na Wydajność, w każdym trybie wentylatorów. Robi to przez `powerprofilesctl launch` (power-profiles-daemon), więc po grze profil wraca sam, także gdy usługa się zatrzyma albo ulegnie awarii. Gdy Wydajność jest już włączona, usługa niczego nie zmienia. Wyłącza to `nawiew gra --profil off`.

W aplikacji tryb gry ma własną grupę w ustawieniach (Ctrl+,): co go włącza, co robi z wentylatorami, profil Wydajność i lista programów, z polem do dodawania i przyciskiem kosza przy każdej nazwie. Rozwijany wiersz „Chłodzenie dla wybranych gier” ma przy każdej grze wybór CoolBoost, Max albo Auto, a pod listą podpowiada grę, która działa teraz, i ostatnio grane, więc nazwy nie trzeba przepisywać. Gdy tryb gry trwa, pod przełącznikiem trybów pojawia się zdanie, na przykład „Tryb gry: Cyberpunk2077. Wentylatory z CoolBoost, profil zasilania Wydajność.”, a po grze odliczanie do końca.

Usługa pamięta 10 ostatnich sesji trybu gry dłuższych niż 2 minuty: nazwę programu, początek, czas gry, najwyższą temperaturę CPU i GPU oraz to, czy włączył się bezpiecznik. Minuta chłodzenia po grze liczy się do temperatur, ale nie do czasu gry. Gdy laptop zaśnie w trakcie gry, sesja kończy się w chwili uśpienia, a gra, która po obudzeniu dalej działa, zaczyna nową. Listę pokazuje `nawiew gra --sesje`, a w aplikacji okno historii (Ctrl+H) pod wykresami. Plik `/var/lib/nawiew/sessions.json` czyta tylko root. Listę czyści `nawiew gra --wyczysc-sesje` albo przycisk „Wyczyść” w oknie historii.

Tryb gry nie zastępuje GameMode (`gamemoderun %command%` w Steam), który dostraja procesor i priorytety gry. Oba działają razem.

## Aplikacja

Uruchom „Nawiew” z menu aplikacji albo poleceniem `nawiew-gui`. Bez zainstalowanej usługi możesz obejrzeć okno na symulatorze:

```bash
./bin/nawiew-gui --demo
```

| Skrót | Działanie |
|---|---|
| Ctrl+1, Ctrl+2, Ctrl+3 | tryb Auto, Max, Custom |
| Ctrl+B | włącz lub wyłącz CoolBoost |
| Ctrl+H | historia temperatur i obrotów |
| Ctrl+, | ustawienia (próg bezpiecznika, silnik CoolBoost, tryb gry, działanie w tle) |
| Ctrl+? | lista skrótów |
| Ctrl+W | zamknij okno (w trybie w tle: schowaj) |
| Ctrl+Q | zakończ |

Okno dopasowuje się do wąskiego ekranu, ma etykiety dla czytników ekranu i wyłącza animacje, gdy system ma je wyłączone.

Menu ikony Nawiewu (prawy przycisk myszy na ikonie w doku albo na liście aplikacji) ma szybkie akcje: „Historia temperatur”, „Tryb Auto”, „Tryb Max” i „Tryb Custom”. Każda pokazuje okno i robi swoje. Jeśli Nawiew już działa, także w tle, akcja trafia do otwartego okna. Te same akcje uruchamiają polecenia `nawiew-gui --historia` i `nawiew-gui --tryb max` (albo `auto`, `custom`), które da się przypisać do własnego skrótu klawiszowego w ustawieniach GNOME.

Przycisk z zegarem albo Ctrl+H otwiera historię: wykres temperatur CPU i GPU oraz osobny wykres obrotów z ostatnich 30 minut, ze średnimi z 5 sekund. Na wykresie temperatur przerywana linia pokazuje próg bezpiecznika, a czerwone pasy na obu wykresach okresy, w których bezpiecznik trzymał wentylatory na maksimum. Pod wykresem temperatur jest zdanie, ile razy się włączył, na jak długo i kiedy ostatnio. Szary pasek nad wykresami pokazuje, kiedy działał tryb gry, a zdanie pod wykresem obrotów mówi, ile razy się włączył i na jak długo. Po najechaniu kursorem oba wykresy pokazują wartości z tej samej chwili. To samo da się zrobić klawiaturą: po kliknięciu wykresu albo przejściu do niego Tabem strzałki przesuwają kursor o 5 sekund, Shift ze strzałką o minutę, Home i End skaczą na początek i koniec, a Esc chowa kursor. Czytnik ekranu odczytuje wtedy wartości z wybranej chwili. Przycisk kopiowania w nagłówku zapisuje dane do schowka jako CSV z polskim przecinkiem dziesiętnym, gotowe do wklejenia w arkusz. Dwie ostatnie kolumny mówią, czy w danej chwili działał bezpiecznik i czy działał tryb gry. Historię zbiera usługa, więc obejmuje też czas, gdy okno było zamknięte. Usługa zapisuje ją przy zatrzymaniu i wczytuje przy starcie, więc po aktualizacji paczki, restarcie usługi albo szybkim restarcie komputera wykres zaczyna się od danych sprzed przerwy. Przerwa w danych (na przykład uśpienie laptopa albo czas, gdy usługa nie działała) zostaje na wykresie pustym miejscem. Z terminala tę samą historię pokazuje `nawiew historia`.

Przełącznik w nagłówku okna historii zmienia zakres z 30 minut na 24 godziny. Wtedy każdy punkt to najwyższa wartość z jednej minuty, więc krótki skok temperatury w czasie gry nie ginie w średniej, a podsumowanie podaje tylko wartości najwyższe. Shift ze strzałką przesuwa kursor o godzinę. Historię z całej doby usługa zapisuje co 15 minut i przy zatrzymaniu, więc po restarcie zostaje, a awaria albo odcięcie zasilania zabiera najwyżej ostatni kwadrans. Z terminala pokazuje ją `nawiew historia --doba`.

Gdy włączy się bezpiecznik, a okno jest zminimalizowane albo w tle, Nawiew pokazuje powiadomienie systemowe z temperaturami. Powiadomienie znika, gdy wentylatory wrócą do zwykłej pracy. Tak samo działa powiadomienie o wentylatorze, który stoi, choć powinien się kręcić. Kliknięcie go przywraca okno. Bezpiecznik działa w usłudze także wtedy, gdy okno jest zamknięte, ale powiadomienie pokazuje tylko działająca aplikacja.

Żeby powiadomienia przychodziły zawsze, włącz w ustawieniach „Działanie w tle”. Nawiew startuje wtedy po zalogowaniu bez okna (`nawiew-gui --w-tle`), a zamknięcie okna tylko je chowa. Całkiem zamyka go „Zakończ” w menu albo Ctrl+Q. Działający w tle Nawiew zajmuje około 70 MB pamięci. Ustawienie to plik `~/.config/autostart/io.github.nawiew.Nawiew.desktop`. Wyłączenie przełącznika go usuwa, a po odinstalowaniu paczki system go pomija.

W menu, w „O aplikacji Nawiew”, jest przycisk „Zgłoś błąd” i strona „Rozwiązywanie problemów”. Ta druga zbiera do skopiowania dane, o które pyta zgłoszenie błędu: wersję, model, BIOS, jądro, sterowniki i stan usługi. To samo razem z dziennikiem usługi wypisuje w terminalu `nawiew diagnostyka`.

## Polecenie `nawiew`

```bash
nawiew                      # temperatury, obroty, tryb
nawiew max
nawiew custom 60 70         # CPU 60%, GPU 70%
nawiew custom 50            # oba po 50%
nawiew auto
nawiew coolboost on
nawiew ustawienia --bezpiecznik 85
nawiew gra                  # tryb gry: co wykrywa i co działa teraz
nawiew watch                # podgląd na żywo, Ctrl+C kończy
nawiew historia             # ostatnie 30 minut: teraz, najwyżej, średnio, bezpiecznik, tryb gry
nawiew historia --csv > historia.csv
nawiew historia --doba      # ostatnie 24 godziny, najwyższe wartości z każdej minuty
nawiew diagnostyka          # raport do zgłoszenia błędu
nawiew --json               # stan dla skryptów
```

Stan może odczytać każdy użytkownik. Zmieniać tryby mogą root i członkowie grup `sudo`, `admin`, `wheel` albo `nawiew`. Instalator proponuje dodanie do grupy `nawiew`, jeśli Twoje konto nie jest w żadnej z nich.

Wszystkie polecenia i opcje opisuje `man nawiew`, a okno i usługę `man nawiew-gui` i `man nawiewd`. W bashu Tab podpowiada polecenia, opcje i wartości, na przykład `on` i `off` po `nawiew coolboost`. Podpowiedzi działają w nowym terminalu po instalacji paczki.

## Co się dzieje przy awarii

- Po zatrzymaniu usługi, także po awarii, systemd uruchamia `nawiew-restore`. Skrypt w czystym `sh` przełącza wentylatory na Auto i wyłącza CoolBoost.
- Usługa co sekundę zgłasza się do systemd. Jeśli zawiesi się na 15 sekund, systemd ją restartuje (a wcześniej uruchamia `nawiew-restore`).
- Jeśli czujniki nie odpowiadają przez 5 cykli, usługa oddaje wentylatory firmware.
- Usługa co sekundę porównuje stan sterownika z wybranym trybem. Jeśli firmware po wybudzeniu z uśpienia wróci do Auto, tryb wraca w ciągu sekundy.
- Moduł DKMS przy wyładowaniu, wyłączaniu i usypianiu sam przełącza wentylatory na Auto.

## Odinstalowanie

```bash
sudo ./uninstall.sh
```

Skrypt przywraca Auto, zatrzymuje usługę, usuwa paczki `nawiew` i `nawiew-dkms`, plik `/etc/modprobe.d/nawiew-acer-wmi.conf` i zapisane ustawienia. Z opcją `--zostaw-ustawienia` ustawienia zostają w `/var/lib/nawiew`.

Klucz DKMS zostaje w MOK, bo mogą go używać inne moduły DKMS, na przykład sterownik NVIDIA. Usunięcie: `sudo mokutil --delete <plik certyfikatu>`.

## Gdy coś nie działa

Do zgłoszenia błędu dołącz wynik polecenia:

```bash
nawiew diagnostyka
```

Raport zawiera wersję Nawiewu, model, BIOS, jądro, stan sterowników (czujniki hwmon, `acer_wmi` z `force_caps`, moduł DKMS, plik w `/etc/modprobe.d`, Secure Boot), stan usługi i ostatnie wpisy jej dziennika. Nie zawiera nazwy komputera ani numerów seryjnych. Jeśli w części „Dziennik usługi” jest prośba o `sudo`, uruchom `sudo nawiew diagnostyka`. Polecenie działa także wtedy, gdy usługa nie odpowiada.

### Aplikacja pokazuje „Usługa nawiew nie działa”

Sprawdź stan i dziennik usługi:

```bash
systemctl status nawiew
journalctl -u nawiew -b
```

### Komunikat „Nie znaleziono sterownika wentylatorów”

Sprawdź, czy któryś sterownik udostępnia wentylatory:

```bash
grep -H . /sys/class/hwmon/hwmon*/name
cat /sys/module/acer_wmi/parameters/force_caps
```

Wśród nazw powinno być `acer` albo `acer_nitro_fan`, a `force_caps` powinno mieć wartość z pliku `/etc/modprobe.d/nawiew-acer-wmi.conf`. Jeśli jest `-1`, sterownik nie przeładował się: uruchom laptop ponownie.

### Wi-Fi nie wróciło po przeładowaniu acer_wmi

Wpisz `rfkill list`. Jeśli karta jest zablokowana programowo, odblokuj ją poleceniem `rfkill unblock wifi` albo uruchom laptop ponownie. Daj znać w zgłoszeniu: oznacza to, że maska `force_caps` pominęła jakiś przełącznik.

### Błąd „Key was rejected by service” przy ładowaniu modułu DKMS

Klucz nie jest jeszcze zatwierdzony w MOK. Zobacz punkt „Moduł DKMS”.

### Tryb Max nie zmienia obrotów

Uruchom `nawiew watch` w drugim terminalu i przełącz na `nawiew max`. Jeśli obroty nie rosną w ciągu kilku sekund, firmware ignoruje polecenia przez tę ścieżkę. Spróbuj modułu DKMS.

## Łatka do jądra

Plik `kernel/patches/0001-platform-x86-acer-wmi-Enable-fan-control-for-Nitro-AN515-45.patch` dopisuje AN515-45 do `acer_wmi` (czujniki i sterowanie wentylatorami, bez profili zasilania, bo te zwracają na tym modelu błąd). Gdy łatka trafi do jądra, plik z `force_caps` nie będzie potrzebny. Instalator to wykryje i pominie ten krok.

Wyślij ją dopiero po sprawdzeniu na laptopie, że Auto, Max i Custom działają z `force_caps`:

1. W łatce wpisz swoje imię, nazwisko i adres e-mail w polach `From:` i `Signed-off-by:`.
2. Nałóż ją na aktualne drzewo `platform-drivers-x86` i sprawdź: `./scripts/checkpatch.pl --strict 0001-*.patch`.
3. Listę adresatów pokaże `./scripts/get_maintainer.pl 0001-*.patch`. Lista dyskusyjna to `platform-driver-x86@vger.kernel.org`.
4. Wyślij przez `git send-email`. W opisie podaj wersję BIOS i wynik testu trybów.

## Dla programistów

```bash
python3 -m unittest discover -s . -p 'test_*.py'    # testy, bez sprzętu i bez roota
./bin/nawiew-gui --demo                             # okno na symulatorze
./packaging/build-deb.sh                            # paczki .deb w dist/
make -C kernel/acer_nitro_fan                       # moduł dla bieżącego jądra
```

Usługa na symulatorze, bez roota:

```bash
./bin/nawiewd --backend mock --socket /tmp/nawiew.sock --state /tmp/nawiew.json &
./bin/nawiew --socket /tmp/nawiew.sock
```

Układ katalogów:

```
src/nawiew/           usługa, CLI i aplikacja (Python, tylko biblioteka standardowa + PyGObject)
  hardware.py         odczyt i zapis hwmon, symulator
  curve.py            krzywa CoolBoost i jej wygładzanie
  controller.py       tryby, bezpiecznik, samonaprawa
  daemon.py           pętla sterowania, gniazdo, autoryzacja
  gui/                okno GTK4
kernel/acer_nitro_fan moduł DKMS
kernel/patches/       łatka do acer_wmi
data/                 usługa systemd, nawiew-restore, skrót, ikona, opis AppStream,
                      strony man i podpowiedzi dla basha
packaging/            budowa paczek .deb
docs/                 projekt i plan realizacji
tests/                testy
```

Dokładny opis interfejsu WMI, architektury i decyzji jest w `docs/projekt.md`. Jak zgłosić błąd albo wysłać poprawkę, opisuje [CONTRIBUTING.md](CONTRIBUTING.md).

## Źródła

- Sterownik `acer-wmi` w jądrze Linux (`drivers/platform/x86/acer-wmi.c`) i poprawki Armina Wolfa ze sterowaniem wentylatorami (lista LKML `platform-driver-x86`): metody WMI, tryby wentylatorów, parametr `force_caps`.
- [Linuwu-Sense, zgłoszenie #139](https://github.com/0x7375646F/Linuwu-Sense/pull/139): test na AN515-45, błąd profili zasilania na tym modelu.
- [napejoon/nitrosense-linux](https://github.com/napejoon/nitrosense-linux): wywołanie WMI dla CoolBoost (AN515-44).
- [MeetSolanki530/NitroSense-Linux-AN515-45](https://github.com/MeetSolanki530/NitroSense-Linux-AN515-45) i [Totsamuychel/acer-nitro-control](https://github.com/Totsamuychel/acer-nitro-control): narzędzia społeczności dla serii Nitro.

## Licencja

GPL-2.0-or-later. Moduł jądra musi być na licencji GPL, więc cały projekt ma tę samą. Pełny tekst licencji jest w pliku [LICENSE](LICENSE).
