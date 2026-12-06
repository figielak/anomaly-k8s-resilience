# Usługa detekcji anomalii

Usługa (`service/`) przyjmuje rekordy połączeń sieciowych NSL-KDD, ocenia je modelem i zwraca decyzję:
anomalia czy ruch normalny. Działa w kontenerze w klastrze Kubernetes. Zawiera własny watchdog i endpointy
do celowego wywoływania awarii w eksperymentach.

## Endpointy

| Endpoint | Działanie |
|---|---|
| `POST /predict` | jeden rekord albo lista (do 1000) → `{anomaly, score, threshold, pod}` |
| `POST /batch?file=…` | ocena całego pliku ze zbioru danych przekazanego do kontenera (`/data`) |
| `GET /healthz` | sonda liveness: czy kontener trzeba zrestartować |
| `GET /readyz` | sonda readiness: czy pod ma dostawać ruch |
| `GET /stats` | liczniki żądań, odrzuconych danych, anomalii, stan samotestu i alarmu |
| `POST /debug/*` | wywoływanie awarii, włączane zmienną `DEBUG_FAULTS=1` |

Pole `pod` w odpowiedzi to nazwa poda, który obsłużył żądanie. Pozwala zobaczyć w pomiarach przełączenie
ruchu między replikami.

**Zbiór danych przekazany do kontenera.** Katalog `data/` z komputera jest udostępniony węzłom klastra,
a stamtąd zamontowany w podzie jako `/data` (tylko do odczytu). `/batch` na `KDDTest+.txt` w klastrze ocenia
22 544 rekordy w ok. 0,7 s i daje te same wyniki co skrypt uczący modelu.

## Walidacja danych wejściowych

Każdy rekord jest sprawdzany przed oceną. Walidacja odpowiada na pytanie „czy to w ogóle jest poprawny rekord”,
a model na pytanie „czy jest podejrzany”. Dlatego zakresy wynikają ze znaczenia cech, a nie z danych uczących:

| Cechy | Dozwolone wartości |
|---|---|
| liczniki, bajty, czas | liczby całkowite ≥ 0 |
| flagi (`land`, `logged_in`, …) | 0 lub 1 |
| `count`, `srv_count` | 0–511 |
| `dst_host_count`, `dst_host_srv_count` | 0–255 |
| udziały (`*_rate`) | 0–1, liczby skończone |
| `protocol_type`, `service`, `flag` | wartości znane modelowi |

Odrzucane są także: brak pola, nieznane pole, zły typ (np. tekst zamiast liczby), NaN, nieskończoność,
dane, które nie są JSON-em, pusta lista i ponad 1000 rekordów w żądaniu. Cecha `su_attempted` jest opisywana
w dokumentacji jako binarna, ale w NSL-KDD przyjmuje także wartość 2, więc jest traktowana jak licznik.
Żaden z 22 544 rekordów testowych nie jest odrzucany.

Rekord nietypowy, ale możliwy (np. bardzo duże `src_bytes`), trafia do modelu i zostaje oceniony.
Gdyby walidacja odrzucała wszystko spoza zakresu ruchu normalnego, część ataków zamiast wykrycia dostałaby
tylko błąd danych.

Każde złe wejście daje odpowiedź **HTTP 422** z opisem, które pole jest błędne (bez odsyłania złych danych).

## Watchdog aplikacji

Kubernetes sprawdza, czy proces odpowiada po HTTP. Nie wie, czy działa model ani czy dane są poprawne.
Te dwie rzeczy sprawdza watchdog w aplikacji, a reakcję nadal wykonuje Kubernetes.

**Samotest modelu.** Co 5 s wątek w tle ocenia stały, znany rekord ruchu normalnego. Samotest jest udany,
gdy w ciągu 1 s zwróci ten sam wynik co przy starcie. Watchdog zapamiętuje tylko czas ostatniego udanego samotestu.
Brak sukcesu oznacza awarię bez względu na przyczynę, także wtedy, gdy model zawiesił się i nigdy nie odpowie.

| Sytuacja | `/readyz` | `/healthz` | Reakcja Kubernetesa |
|---|---|---|---|
| ładowanie modelu | 503 | 200 | brak ruchu do poda |
| samotest udany | 200 | 200 | – |
| ostatni samotest nieudany | 503 | 200 | pod przestaje dostawać ruch |
| brak udanego samotestu > 15 s | 503 | 503 | restart kontenera |
| złe dane wejściowe | 200 | 200 | żadna |

**Złe dane.** Watchdog liczy odrzucone żądania w oknie 30 s. Gdy stanowią ponad 20% (przy co najmniej
20 żądaniach), zapisuje w logu `ALARM bad_input_ratio` i ustawia flagę w `/stats`. Usługa **nie jest restartowana
ani zdejmowana z ruchu**: restart nie naprawi źródła danych, a niedostępny system wykrywania włamań nie wykryje
niczego, także wtedy, gdy ktoś celowo podaje mu błędne dane.

Wszystkie czasy i progi są ustawiane zmiennymi środowiskowymi w manifeście (`deploy/base/deployment.yaml`).

## Wywoływanie awarii

| Endpoint | Awaria | Co się dzieje |
|---|---|---|
| `/debug/leak?mb=50` | brak pamięci | usługa zajmuje pamięć; po przekroczeniu limitu jądro zabija proces (`OOMKilled`) |
| `/debug/hang` | pełne zawieszenie | serwer przestaje odpowiadać na wszystko, sonda liveness kończy się timeoutem |
| `/debug/hang-model` | zawieszony model | serwer HTTP odpowiada, ale model nie; wykrywa to tylko samotest |
| `/debug/crash` | awaria procesu | proces kończy się natychmiast z kodem 1 |

Różnica między dwoma zawieszeniami wynika z budowy serwera. Usługa to jeden proces z jedną pętlą obsługi zdarzeń.
Sondy działają na tej pętli, a ocena rekordów w osobnych wątkach. `/debug/hang` blokuje pętlę, więc nie odpowiadają
nawet sondy. `/debug/hang-model` blokuje tylko dostęp do modelu, więc sondy Kubernetesa widzą zdrowy proces.
Z tego samego powodu serwer działa w jednym procesie, a nie w kilku: drugi proces ukryłby zawieszenie pierwszego.
Usługę skaluje się liczbą podów.

## Obraz kontenera

Obraz zawiera kod usługi i model (`model.onnx` z parametrami przetwarzania). Jest wdrażany wyłącznie przez digest,
więc odtworzony pod ma dokładnie ten sam kod i ten sam model. Obraz nie zawiera PyTorcha, tylko ONNX Runtime.

| Parametr | Wartość |
|---|---|
| Rozmiar do pobrania | 104 MB |
| Gotowość od startu procesu (limit 1 CPU) | 1,0–1,2 s |
| Wczytanie modelu | 3–6 ms |
| Pamięć w spoczynku / po `/batch` | ok. 70 / 96 MiB |

## Wpływ limitu CPU na start

Zasoby poda wpływają bezpośrednio na czas odtwarzania, dlatego dobrano je na podstawie pomiaru:

| Limit CPU | Gotowość od startu procesu | Wczytanie modelu | `/batch` (22 544 rekordy) |
|---|---|---|---|
| 0,25 rdzenia | 5,0 s | 81 ms | 2,14 s |
| 1 rdzeń | 1,24 s | ok. 3 ms | 0,65 s |

Przy limicie 0,25 rdzenia kontener dostaje 25 ms czasu procesora na każde 100 ms. Start to głównie praca procesora
(uruchomienie Pythona i wczytanie bibliotek), więc przy niskim limicie rozciąga się czterokrotnie. Dlatego pod ma
zarezerwowane 0,25 rdzenia, ale może używać do 1 rdzenia. Limit pamięci 256 MiB to ok. 2,7 razy więcej niż szczytowe
zużycie.

## Testy

`pytest service/tests` (23 testy) sprawdza między innymi:

- poprawną ocenę rekordu normalnego, ataku i listy rekordów,
- odrzucenie 14 rodzajów błędnych danych kodem 422,
- alarm przy złych danych bez restartu i bez zdejmowania z ruchu,
- wykrycie zawieszonego modelu przez samotest i samoczynny powrót po krótkim zawieszeniu,
- gotowość dopiero po wczytaniu modelu,
- ocenę pliku z katalogu danych i odrzucenie ścieżek spoza niego.
