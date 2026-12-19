# Magazyn migawek (serwer FTP)

## Do czego służy

Migawka modelu (opis w [03-model.md](03-model.md)) musi trafić z kontenera, w którym model się nauczył (A),
do kontenera, który ma go przejąć (B). Kontenery nie mają wspólnego dysku i mogą działać na różnych węzłach,
dlatego migawka przechodzi przez osobny serwer: **model-store**. Kontener A publikuje na nim migawkę po uczeniu,
a kontener B pobiera ją, gdy ma zastąpić A.

Serwer działa w protokole **FTP** [RFC959]. Dzięki temu modelem można zarządzać (podejrzeć, pobrać, podmienić
wersję) bez środowiska, w którym go uczono: wystarczy dowolny klient FTP.

## Budowa

| Element | Konfiguracja |
|---|---|
| Serwer | pyftpdlib 2.2.0 [pyftpdlib] we własnym obrazie (`model-store/`), użytkownik bez uprawnień administratora |
| Wdrożenie | Deployment z 1 repliką, `deploy/model-store/` |
| Dane | wolumen trwały (PersistentVolumeClaim) 100 MiB, katalog `/snapshots` |
| Adres w klastrze | `ftp://model-store:21/snapshots` (Service) |
| Porty danych (tryb pasywny) | 30000–30009 |
| Węzeł | control-plane |

Układ katalogów na serwerze:

```
/snapshots/ae-v1/      model.pt, preprocess.json, threshold.json, canary.json, meta.json, SHA256SUMS
/snapshots/ae-v2/      ...
/snapshots/LATEST      plik tekstowy z nazwą najnowszej wersji, np. "ae-v1"
```

**Dlaczego węzeł control-plane:** wolumen w klastrze kind jest katalogiem na dysku węzła, na którym działa serwer.
Gdyby serwer stał na workerze, awaria tego węzła (jeden ze scenariuszy badania) zabrałaby jednocześnie usługę
i magazyn migawek, z którego usługa ma się odtworzyć.

## Dwa konta

| Konto | Kto używa | Uprawnienia |
|---|---|---|
| `publisher` | kontener A (po uczeniu) | odczyt i zapis |
| `reader` | kontener B (przejęcie) | tylko odczyt |

Kontener, który tylko pobiera model, nie może go zepsuć ani podmienić. Hasła są przekazywane do kontenerów
jako Secret Kubernetesa.

## Publikacja bez stanów pośrednich

Kontener B może pobierać migawkę w tej samej chwili, w której A publikuje nową. Żeby nigdy nie pobrał migawki
zapisanej do połowy, publikacja przebiega w trzech krokach:

1. pliki są wysyłane do katalogu tymczasowego `/snapshots/.tmp-ae-vN/`,
2. katalog zmienia nazwę na `/snapshots/ae-vN/` (jedna operacja na serwerze),
3. nowy plik `LATEST` jest wysyłany pod nazwą tymczasową i dopiero potem podmienia stary (zmiana nazwy).

Zmiana nazwy jest operacją niepodzielną: czytelnik widzi albo stary stan, albo nowy. Raz opublikowanej wersji
nie można nadpisać, więc wersja `ae-v1` zawsze oznacza te same bajty.

Przed publikacją klient sprawdza sumy SHA-256 migawki, a po pobraniu sprawdza je ponownie. Uszkodzona migawka
nie zostanie ani wysłana, ani przyjęta.

## Tryb pasywny FTP w Kubernetesie

FTP używa dwóch połączeń: sterującego (polecenia, port 21) i osobnego połączenia na dane. W trybie pasywnym
serwer podaje klientowi adres i port, na który klient ma się połączyć po dane.

W Kubernetesie klient łączy się z serwerem przez Service, czyli przez stały adres wirtualny (ClusterIP), który
przekierowuje ruch do poda. Serwer w odpowiedzi podaje jednak **adres IP swojego poda**. Biblioteka `ftplib`
domyślnie ignoruje ten adres i próbuje połączyć się po dane z adresem Service, na którym porty danych nie są
wystawione. Klient jest więc skonfigurowany tak, żeby ufał adresowi podanemu przez serwer. Adresy podów są
osiągalne w całej sieci klastra, więc połączenie danych idzie bezpośrednio do poda serwera.

## Pomiar

Test `experiments/e2e_ftp.sh` uruchamia dwa pody na dwóch różnych workerach: pod na pierwszym publikuje migawkę
`ae-v1` (146 KB), pod na drugim pobiera `LATEST` i porównuje sumy kontrolne.

| Operacja | Czas |
|---|---|
| publikacja migawki | 36,8 ms |
| pobranie migawki: razem | 14,1 ms |
| – nawiązanie połączenia i logowanie | 6,7 ms |
| – odczyt `LATEST` | 1,0 ms |
| – pobranie 6 plików | 5,8 ms |
| – sprawdzenie sum SHA-256 | 0,6 ms |

Test sprawdza też, że:

- ponowna publikacja tej samej wersji jest odrzucana,
- konto `reader` nie może zapisać nowej wersji,
- sumy kontrolne po pobraniu są identyczne z oryginałem,
- migawki zostają na serwerze po ponownym uruchomieniu jego poda (wolumen trwały).

Przesłanie migawki trwa kilkanaście milisekund, czyli dużo krócej niż uruchomienie kontenera (sekundy).

## Ograniczenia

- **FTP nie szyfruje danych ani haseł.** Serwer jest dostępny tylko wewnątrz klastra laboratoryjnego, a hasła
  zapisano w repozytorium. W rzeczywistym wdrożeniu należałoby użyć SFTP albo magazynu obiektowego (S3, MinIO)
  z szyfrowaniem i osobnym magazynem sekretów.
- **Jeden serwer to pojedynczy punkt awarii.** Gdy serwer nie działa, nowy kontener nie pobierze migawki.
  Ten przypadek jest jednym ze scenariuszy awarii w badaniu.
- **Czasy z klastra na jednym komputerze są zaniżone** względem sieci rzeczywistej. Porównanie strategii
  odtwarzania pozostaje uczciwe, bo wszystkie działają w tych samych warunkach.
