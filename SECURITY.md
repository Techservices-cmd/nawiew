# Bezpieczeństwo

## Jak zgłosić lukę

Lukę zgłoś prywatnie przez formularz [Report a vulnerability](https://github.com/Techservices-cmd/nawiew/security/advisories/new) w zakładce „Security” repozytorium. Zgłoszenie widzi tylko opiekun projektu. Potrzebujesz do tego konta na GitHubie.

Nie opisuj luki w publicznym zgłoszeniu ani w komentarzu. Usługa `nawiewd` działa jako root, więc opublikowany opis naraża wszystkich użytkowników, zanim pojawi się poprawka.

W zgłoszeniu podaj wersję Nawiewu (`nawiew --version`), kroki, które pokazują problem, i co według Ciebie może zrobić atakujący. Dalsza rozmowa i poprawka toczą się w tym samym prywatnym zgłoszeniu. Gdy poprawka trafi do wydania, opis luki zostanie opublikowany w zakładce „Security”.

## Które wersje dostają poprawki

Tylko najnowsze wydanie z zakładki [Releases](https://github.com/Techservices-cmd/nawiew/releases). Poprawka bezpieczeństwa wychodzi jako nowa wersja.

## Co się liczy jako luka

Najważniejsze są miejsca, w których Nawiew działa z uprawnieniami roota albo przyjmuje polecenia od innych użytkowników:

- usługa `nawiewd` i jej gniazdo `/run/nawiew/nawiew.sock`: stan może czytać każdy, a zmieniać ustawienia tylko root i członkowie grup `sudo`, `admin`, `wheel` albo `nawiew`;
- zapis ustawień w `/var/lib/nawiew`;
- skrypty `install.sh`, `uninstall.sh` i skrypty paczek `.deb`;
- moduł jądra `acer_nitro_fan`.

Lukami są na przykład: zmiana trybu wentylatorów przez użytkownika spoza tych grup, wykonanie kodu jako root, zapis do pliku poza katalogami Nawiewu albo obejście bezpiecznika termicznego bez uprawnień.

Zwykłe błędy, w tym złe obroty albo niedziałający tryb, zgłaszaj szablonem „Błąd” w zakładce Issues.
