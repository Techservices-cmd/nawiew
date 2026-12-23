# Jak pomóc przy Nawiewie

Nawiew powstaje i jest testowany na jednym modelu: Acer Nitro 5 AN515-45 z Ubuntu 26.04. Najbardziej pomagają zgłoszenia z prawdziwego sprzętu i poprawki z testami.

Biorąc udział w projekcie, przestrzegasz [zasad postępowania](CODE_OF_CONDUCT.md).

## Zgłoszenie błędu

Otwórz zgłoszenie w zakładce [Issues](https://github.com/Techservices-cmd/nawiew/issues) i wybierz szablon „Błąd”. Formularz poprosi o wynik tych poleceń:

```bash
cat /sys/class/dmi/id/product_name /sys/class/dmi/id/bios_version
uname -r
nawiew --version
nawiew --json
journalctl -u nawiew -b --no-pager | tail -n 100
```

Jeśli `journalctl` nic nie pokazuje, dopisz na początku `sudo`. Opisz też, co zrobiłeś, czego się spodziewałeś i co się stało zamiast tego.

Zgłoszenie z innego modelu Nitro przyda się jako informacja, ale Nawiew nie planuje obsługi innych modeli. Pomysł na nową funkcję zgłoś szablonem „Propozycja”.

Lukę bezpieczeństwa zgłoś prywatnie, nie w Issues. Jak to zrobić, opisuje [SECURITY.md](SECURITY.md).

## Przygotowanie

Wystarczy Python 3.12 lub nowszy. Testy nie potrzebują laptopa, roota ani GTK:

```bash
git clone https://github.com/Techservices-cmd/nawiew.git
cd nawiew
python3 -m unittest discover -s . -p 'test_*.py'
```

Testy paczek uruchamiają się, gdy w systemie jest `dpkg-deb`. Do okna aplikacji potrzebujesz PyGObject, GTK 4 i libadwaita 1.8 lub nowszej. W Ubuntu instalujesz je poleceniem `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`.

Bez laptopa możesz uruchomić usługę i okno na symulatorze. Polecenia są w README, w sekcji [Dla programistów](README.md#dla-programistów).

## Zasady, których projekt pilnuje

- Żadnych bezpośrednich zapisów do rejestrów EC. Nawiew steruje wentylatorami tylko przez sterownik `acer_wmi` albo moduł `acer_nitro_fan`. Błędny zapis do EC może zepsuć ładowanie baterii.
- Podstawowa instalacja działa przy włączonym Secure Boot bez kluczy MOK. Moduł DKMS zostaje dodatkiem.
- Po awarii usługi wentylatory nie mogą zostać na niskich obrotach. Bezpiecznik włącza Max od 90°C (próg do ustawienia w zakresie 80-95°C).
- Python tylko z biblioteką standardową, w oknie aplikacji dodatkowo PyGObject. Bez pakietów z pip.
- Instalator i paczki nie mogą zostawić systemu w gorszym stanie niż przed instalacją.

Poza zakresem projektu są podświetlenie klawiatury, limity ładowania baterii, profile zasilania (na AN515-45 zwracają błąd), inne modele oraz nazwa, logo i grafika Acera. Szczegóły i uzasadnienia są w [docs/projekt.md](docs/projekt.md).

## Kod

- Każda zmiana zachowania ma test w `tests/`. Testy działają bez sprzętu i bez roota, na symulatorze z `hardware.py`.
- Funkcje mają adnotacje typów. Komentarze w kodzie i nazwy testów są po angielsku.
- Teksty widoczne dla użytkownika (okno, polecenie `nawiew`, komunikaty instalatora, README) są po polsku: bez długich myślników, z cudzysłowami „”, nagłówki zwykłym zdaniem, bez wielkich liter w każdym słowie.
- Nowe polecenie albo opcja trafia też do strony man (`data/*.1.in`, `data/nawiewd.8.in`) i do podpowiedzi dla basha (`data/nawiew.bash-completion`). Pilnuje tego `tests/test_docs.py`.
- Zmiany w `hardware.py`, `controller.py` albo w module jądra sprawdź na AN515-45: przełącz Auto, Max i Custom i zapisz obroty z `nawiew`. Jeśli nie masz tego laptopa, napisz to w pull requeście.

## Pull request

1. Utwórz gałąź od `main`. Jeden pull request to jedna sprawa.
2. Opis commita po polsku. Pierwszy wiersz krótko mówi, co się zmienia, na przykład `README: zrzut ekranu aplikacji`. Dalej napisz, dlaczego.
3. Wypełnij szablon pull requesta (co się zmienia, dlaczego i jak to sprawdzić) i przejdź jego listę kontrolną.
4. GitHub uruchamia testy na Pythonie 3.12 i 3.14. Pull request trafia do `main`, gdy oba przebiegi przejdą.

## Nowa wersja

Numer wersji jest w pięciu miejscach i trzeba go zmienić we wszystkich naraz:

- `src/nawiew/__init__.py`, pole `__version__`;
- `kernel/acer_nitro_fan/dkms.conf`, pole `PACKAGE_VERSION`;
- `kernel/acer_nitro_fan/acer_nitro_fan.c`, makro `MODULE_VERSION`;
- adresy plików z wydania w `README.md`;
- nowy wpis `<release>` na początku listy w `data/io.github.nawiew.Nawiew.metainfo.xml`, z datą wydania.

Testy porównują cztery ostatnie miejsca z `__version__` i nie przejdą, gdy któreś zostanie w tyle.

Każda zmiana w paczce potrzebuje nowego numeru, bo apt nie instaluje ponownie tej samej wersji. Paczki buduje `./packaging/build-deb.sh`, a gotowe pliki trafiają do `dist/`.

## Łatka do jądra

Łatka w `kernel/patches/` idzie do opiekunów jądra Linux, nie do tego repozytorium. Jak ją sprawdzić i wysłać, opisuje README w sekcji [Łatka do jądra](README.md#łatka-do-jądra).

## Licencja

Nawiew jest na licencji GPL-2.0-or-later. Wysyłając zmianę, zgadzasz się, że będzie dostępna na tej samej licencji.
