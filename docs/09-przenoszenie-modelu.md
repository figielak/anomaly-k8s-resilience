# Przeniesienie wyuczonego modelu do drugiego kontenera

Ten dokument opisuje krok po kroku, jak wyuczony model przechodzi z kontenera A do kontenera B, ile trwa każdy krok,
co musi się zgadzać między A i B i co może się po drodze zepsuć. Porównuje też przeniesienie samego modelu z innymi
sposobami odtworzenia usługi i podaje, ile pamięci kosztuje gotowość w każdej strategii. Przykładem jest strategia warm: B działa przed
awarią, ma gotowe środowisko (Python, PyTorch, kod usługi), ale nie ma modelu. Model dostaje dopiero po awarii A,
bez ponownego uczenia.

Ta sama procedura wczytania działa w cold (nowy A wczytuje migawkę przy starcie) i w hot (druga kopia wczytuje ją
przed awarią). Różni się tylko moment jej uruchomienia ([06-strategie.md](06-strategie.md)).

## Co jest przenoszone

Przenoszona jest tylko migawka modelu, ok. 146 KB w sześciu plikach ([03-model.md](03-model.md)): wagi sieci
(`model.pt`), parametry przygotowania danych, próg decyzji, rekordy kontrolne z oczekiwanymi wynikami, metadane
i sumy SHA-256. Kod sieci, biblioteki i interpreter są już w B, bo pochodzą z tego samego obrazu kontenera co A.
Dzięki temu przeniesienie to kilka plików przez FTP, a nie cały kontener.

## Cztery poziomy przenoszenia

Usługę po awarii można odtworzyć, przenosząc różnie dużo. Porównano cztery poziomy, od największego do najmniejszego
fragmentu, który musi powstać od nowa:

| Poziom | Co jest przenoszone | Rozmiar | Czas odtworzenia | Co musi się zgadzać | Kroki własne | Kod własny |
|---|---|---|---|---|---|---|
| (a) cały kontener z obrazu, model w obrazie | obraz: środowisko i model | 414 MB (skompresowany), 1 410 MB po rozpakowaniu | 7,6 s (pierwsza wersja projektu, atrapa, obraz już na węźle) | nic poza architekturą węzła | 0 – robi to Kubernetes | 97 linii manifestów |
| (b) uczenie od zera | nic – nowy kontener uczy model z danych | dane: 389 MB (część treningowa) | 13,7 s, z czego dane i uczenie 7,9 s | te same dane, podział i parametry uczenia | 2 (uczenie, publikacja) | trening już istniał |
| (c) **sam model (migawka)** | wagi, przygotowanie danych, próg, rekordy kontrolne, metadane | **146 KB**, z czego wagi 32 KB | wczytanie 0,14 s; przestój warm 1,0 s, cold 4,75 s | 10 warunków (tabela niżej) | 9 kroków przeniesienia + 4 kroki publikacji | ok. 1 080 linii Pythona + ok. 345 linii manifestów |
| (d) zrzut pamięci procesu (CRIU) | cała pamięć procesu: interpreter, PyTorch, model, otwarte pliki i gniazda | ok. 169 MiB (`RssAnon`) na proces | nie mierzono (zrzutu nie wdrożono) | jądro, wersja CRIU, identyczne pliki obrazu, zestaw instrukcji procesora, przestrzenie PID i sieci | zrzut, przesłanie, odtworzenie poza Kubernetes | zewnętrzne narzędzie i konfiguracja węzłów |

Źródła liczb: `results/raw/SIZES_r01.json` (pamięć, obraz, migawka, kod),
[07-pomiary.md](07-pomiary.md) (czasy z serii usunięcia poda), [01-srodowisko.md](01-srodowisko.md) (pierwsza
wersja projektu).

Wnioski:

- **Migawka jest ok. 1 200 razy mniejsza od zrzutu procesu** (146 KB wobec ok. 169 MiB). Prawie cały zrzut procesu
  to stan interpretera i PyTorch. Kontener B i tak ma te same biblioteki z obrazu, więc przenoszenie ich nic nie daje.
  Same wagi modelu (32 KB) to ok. 0,01% pamięci procesu.
- **Migawka nie wymaga ponownego uczenia i nie zależy od danych.** B nie potrzebuje zbioru danych, a czas wczytania
  (0,14 s) nie zależy od jego rozmiaru. Ponowne uczenie trwa na tym fragmencie danych 7,9 s, a przy większym zbiorze
  trwałoby proporcjonalnie dłużej.
- **Ceną migawki jest kod i warunki zgodności.** Obraz (a) i ponowne uczenie (b) nie wymagają sprawdzania zgodności,
  bo środowisko i model powstają razem. Migawka wymaga 10 sprawdzeń, bo model i środowisko powstają osobno. CRIU
  wymaga zgodności na poziomie jądra i sprzętu, a tego aplikacja sama nie sprawdzi.
- **Model w obrazie (a)** odtwarza się bez żadnego kodu, ale każda nowa wersja modelu wymaga zbudowania i rozesłania
  nowego obrazu o rozmiarze setek MB. Dlatego w obecnej wersji wagi są poza obrazem.

### Dlaczego zrzut procesu to ok. 169 MiB, a nie 258 MiB

Pamięć procesu usługi z modelem (`/proc/1/status`, pod A w strategii warm):

| Pole | Wartość | Co zawiera | Czy wchodzi do zrzutu CRIU |
|---|---|---|---|
| `VmRSS` | 258 MiB | cała pamięć procesu w RAM | – |
| `RssAnon` | 169 MiB | sterta, tensory, stan interpretera i PyTorch | tak |
| `RssFile` | 89 MiB | biblioteki i moduły Pythona wczytane z plików obrazu | nie – odtwarzane z obrazu, który musi być identyczny |

CRIU zapisuje pamięć, której nie da się odczytać z plików, i odtwarza proces z tymi samymi identyfikatorami, plikami
i połączeniami sieciowymi ([criu.org](https://criu.org/)). Kubernetes potrafi wykonać zrzut kontenera (*container checkpoint*), ale jest
on przeznaczony do analizy. Kubernetes nie ma mechanizmu odtworzenia go jako poda ([Forensic container checkpointing in Kubernetes](https://kubernetes.io/blog/2022/12/05/forensic-container-checkpointing-alpha/)). Do tego
PyTorch wybiera kod obliczeń pod konkretny procesor, więc proces odtworzony na węźle z innym zestawem instrukcji
mógłby przestać działać. Z tych powodów zrzutu procesu nie wdrożono, a poziom (d) opisano tylko szacunkiem.

## Koszt gotowości

Pamięć procesu usługi i zużycie według Kubernetes (`kubectl top`), bez ruchu, ok. 70 s po osiągnięciu stanu:

| Stan | `VmRSS` | `RssAnon` | `kubectl top` | CPU |
|---|---|---|---|---|
| B bez modelu (warm, czeka) | 243 MiB | 163 MiB | 167 MiB | 4 m |
| B po wczytaniu modelu | 258 MiB | 170 MiB | 175 MiB | 5 m |
| A z modelem (warm) | 258 MiB | 169 MiB | 175 MiB | 5 m |
| każda z dwóch kopii (hot) | 258 MiB | 169 MiB | 174 MiB | 5–6 m |

| Strategia | Co działa przed awarią | Pamięć razem (`VmRSS`) |
|---|---|---|
| cold | A | 258 MiB |
| ponowne uczenie (`make train`) | A po uczeniu | 427 MiB (w trakcie uczenia do 1 290 MiB) |
| warm | A + pusty B | 501 MiB |
| hot | A + B z modelem | 516 MiB |

**Pusty kontener B kosztuje prawie tyle co pełny.** Model dokłada do procesu tylko ok. 15 MiB. Większość pamięci
to interpreter i zaimportowany PyTorch, a pusty B musi je mieć, żeby przenieść model bez startu środowiska. Warm
zużywa więc ok. 97% pamięci hot, a daje przestój 1,0 s zamiast 0 s. Przy tak małym modelu warm nie oszczędza
pamięci względem hot. Oszczędność rosłaby z rozmiarem modelu: przy modelu zajmującym setki MB pusty B byłby wyraźnie
mniejszy od pełnej kopii. Przy bezczynności każdy kontener zużywa ok. 5 milirdzeni procesora (5 m).

`kubectl top` pokazuje mniej niż `VmRSS`, mniej więcej tyle co `RssAnon`. Strony bibliotek z obrazu są wspólne dla
kontenerów na węźle i Kubernetes nie zawsze dolicza je do danego kontenera.

Odtwarzanie przez ponowne uczenie, mimo jednej kopii, nie jest najtańsze: A po uczeniu zajmuje 427 MiB, a w trakcie uczenia chwilowo
do 1 290 MiB. Dlatego A, który uczy, ma limit 2 GiB zamiast 512 MiB ([04-usluga.md](04-usluga.md)).

## Procedura

### Strona A: utworzenie i publikacja migawki

Raz, po uczeniu (`make train`):

1. A uczy model na ruchu normalnym z 80% danych i zapisuje migawkę lokalnie (6 plików, sumy SHA-256).
2. A wysyła pliki na serwer FTP do katalogu tymczasowego `/snapshots/.tmp-ae-vN/`.
3. A zmienia nazwę katalogu na `/snapshots/ae-vN/`.
4. A zapisuje nazwę nowej wersji do pliku tymczasowego i zmienia jego nazwę na `LATEST`.

Kroki 3 i 4 to zmiany nazwy, które serwer wykonuje w całości albo wcale. Dlatego B nigdy nie zobaczy migawki
zapisanej do połowy ([05-magazyn-migawek.md](05-magazyn-migawek.md)). Publikacja trwa ok. 37 ms.

### Strona B: przeniesienie po awarii A

Czasy to mediany z 11 powtórzeń usunięcia poda A w strategii warm, liczone od chwili awarii. Mediana każdego
wiersza jest liczona osobno, więc różnice między wierszami są przybliżone.

| Krok | Kto | Zdarzenie | Czas od awarii |
|---|---|---|---|
| 1. zauważenie, że A zniknął | failover-controller | `failover_detected` | 0,09 s |
| 2. sprawdzenie, czy B już nie ma modelu; polecenie `POST /admin/load-model` | failover-controller | `failover_triggered` | 0,18 s |
| 3. przyjęcie polecenia | B | `load_requested` | 0,20 s |
| 4. połączenie z FTP, odczyt `LATEST`, pobranie 6 plików | B | `download_done` | 0,235 s |
| 5. sprawdzenie sum SHA-256 | B | `verify_sha_done` | 0,235 s (< 1 ms) |
| 6. sprawdzenie zgodności ze środowiskiem | B | `verify_version_done` | 0,24 s (ok. 3 ms) |
| 7. wczytanie wag do sieci | B | `weights_loaded` | 0,25 s (ok. 7 ms) |
| 8. przeliczenie rekordów kontrolnych i porównanie z wynikami A | B | `canary_ok` | 0,40 s (ok. 0,16 s) |
| 9. podmiana modelu w usłudze; `/readyz` zaczyna zwracać 200 | B | `model_swapped` | 0,40 s |
| 10. sonda readiness zauważa gotowość B (co 1 s) | kubelet | pod B `Ready` | 0,95 s |
| 11. B trafia na listę adresów Service (EndpointSlice) | Kubernetes | B w Service | 0,97 s |
| 12. kube-proxy przepisuje reguły ruchu; pierwsza udana odpowiedź | kube-proxy | pierwsze OK probera | ok. 1,2 s |

Kroki 1–9 to przeniesienie modelu: ok. 0,3 s, z czego połowę zajmuje przeliczenie rekordów kontrolnych, czyli
pierwsze obliczenie PyTorch w procesie. Kroki 10–12 to Kubernetes kierujący ruch do nowej kopii: ok. 0,6–0,8 s,
głównie czekanie na sondę readiness. W 3 z 11 powtórzeń kube-proxy wpuścił B dopiero przy kolejnej synchronizacji
i przestój wyniósł 2,2 s ([07-pomiary.md](07-pomiary.md)).

Równolegle Kubernetes tworzy nowy pod A. Nie bierze on udziału w przeniesieniu. Po starcie wczytuje migawkę jak
w cold i dołącza do ruchu obok B.

### Diagram sekwencji

```mermaid
sequenceDiagram
    autonumber
    participant A as Kontener A
    participant FTP as Serwer FTP (model-store)
    participant K8s as Kubernetes (API, kubelet)
    participant C as failover-controller
    participant B as Kontener B (bez modelu)
    participant S as Service "ad"

    Note over A,FTP: raz, po uczeniu
    A->>FTP: pliki → .tmp-ae-vN/
    A->>FTP: zmiana nazwy → ae-vN/
    A->>FTP: LATEST ← ae-vN
    Note over A,S: A obsługuje ruch, B czeka bez modelu

    K8s--xA: awaria A (t = 0)
    K8s->>C: pod A usuwany (watch), 0,09 s
    C->>B: GET /readyz (503: brak modelu)
    C->>B: POST /admin/load-model, 0,18 s
    B->>FTP: LATEST, pobranie 6 plików
    FTP-->>B: migawka ae-vN, 0,235 s
    B->>B: SHA-256, zgodność wersji, wagi, rekordy kontrolne
    B-->>C: 200, model gotowy, 0,40 s
    K8s->>B: sonda readiness (co 1 s)
    B-->>K8s: 200, 0,95 s
    K8s->>S: B w EndpointSlice, 0,97 s
    S->>B: ruch (po synchronizacji kube-proxy), ok. 1,2 s
```

## Co musi się zgadzać między A i B

B przyjmuje migawkę tylko wtedy, gdy wszystkie warunki są spełnione, w tej kolejności. Pierwszy niespełniony warunek
kończy sprawdzanie i migawka zostaje odrzucona z podanym powodem.

| # | Warunek | Powód odrzucenia |
|---|---|---|
| 1 | każdy z 5 plików ma sumę zgodną z `SHA256SUMS` | `sha` |
| 2 | wersja formatu migawki jest znana środowisku | `version` |
| 3 | wersja PyTorch (główna i poboczna, np. 2.x) jest taka sama jak w środowisku B | `version` |
| 4 | architektura sieci jest znana kodowi w obrazie | `version` |
| 5 | rozmiar wejścia i wyjścia sieci = liczba cech (39) | `version` |
| 6 | wersja formatu parametrów przygotowania danych jest znana | `version` |
| 7 | kolejność cech w rekordach kontrolnych = kolejność w parametrach | `version` |
| 8 | lista cech = lista, którą usługa sprawdza na wejściu | `version` |
| 9 | wagi wczytują się do sieci bez brakujących i nadmiarowych tensorów | `weights` |
| 10 | rekordy kontrolne dają te same wyniki co w A (różnica ≤ 10⁻⁶ + 10⁻⁵ · \|wynik A\|) i te same decyzje | `canary` |

Nieczytelny plik JSON daje powód `format`.

Warunki 1–9 sprawdzają, czy migawka pasuje do środowiska. Warunek 10 sprawdza, czy model po przeniesieniu liczy to
samo co przed nim: obejmuje wagi, skalowanie danych i próg naraz. Pełne porównanie na całym zbiorze testowym
(431 629 rekordów) dało wyniki identyczne co do bitu ([07-pomiary.md](07-pomiary.md)).

## Co może się zepsuć i kto to wykrywa

| Krok | Co może się zepsuć | Kto wykrywa | Zdarzenie / powód | Reakcja | Sprawdzono |
|---|---|---|---|---|---|
| publikacja (A) | FTP niedostępny | klient FTP w A | `publish_failed` | A dalej obsługuje ruch swoim modelem; nowej wersji nie ma na FTP | – |
| | przerwane wysyłanie | – | katalog `.tmp-…` | czytelnicy go nie widzą; usuwany przy kolejnej publikacji | test |
| | ta sama wersja już istnieje | serwer FTP | `exists` | publikacja odrzucona, stara wersja bez zmian | test |
| wykrycie awarii A | pod A usunięty | failover-controller | `a_deleted` | od razu polecenie dla B | F1 |
| | A niegotowy (np. brak pamięci) | sonda readiness, failover-controller | `a_not_ready` | polecenie dla B po 1 s | F3 |
| | węzeł A nie działa | kontroler węzłów, failover-controller | `a_node_not_ready` | polecenie dla B, gdy Kubernetes oznaczy węzeł jako `NotReady` (po ok. 40–50 s) | – |
| | failover-controller przestał działać | sonda liveness controllera | restart | Kubernetes restartuje controller | – |
| wybór B | nie ma poda B | failover-controller | `no_standby` | ponawianie | test |
| | B ma już model | failover-controller | `standby_already_ready` | nic do zrobienia | test |
| pobranie | FTP niedostępny | B (klient FTP) | `connect`, `load_failed` | B niegotowy; controller ponawia co 1, 2, 4… do 10 s | test |
| | brak wersji na serwerze | B | `not_found` | wersja z `LATEST`: B próbuje starszej; wersja podana wprost: błąd bez zamiany na inną | test |
| sprawdzenie | uszkodzony plik | B | `sha` | odrzucenie, wczytanie poprzedniej wersji | F-SHA |
| | migawka z innego środowiska | B | `version` | odrzucenie, wczytanie poprzedniej wersji | test |
| | wagi nie pasują do sieci | B | `weights` | odrzucenie, wczytanie poprzedniej wersji | – |
| | model liczy inaczej niż w A | B | `canary` | odrzucenie, wczytanie poprzedniej wersji | test |
| | żadna wersja nie przechodzi | B | `load_failed` | B niegotowy; controller ponawia | test |
| wejście do ruchu | sonda readiness co 1 s | kubelet | pod `Ready` | do ok. 1 s opóźnienia | F1 |
| | kube-proxy synchronizuje najwyżej raz na sekundę | – | – | czasem ok. 1 s dodatkowego przestoju | F1 |
| po przeniesieniu | model zaczyna liczyć inaczej | samotest canary w B, co 5 s | `selftest_failed` | `/readyz` = 503, B zdjęty z ruchu | test |

„Sprawdzono”: oznaczenie awarii z [08-awarie.md](08-awarie.md) – przypadek wywołany w klastrze i zmierzony; „test” –
przypadek sprawdzony testem automatycznym; „–” – przypadek obsłużony w kodzie, ale niewywołany.

Zasada wspólna dla wszystkich punktów: B zgłasza gotowość tylko z modelem, który przeszedł wszystkie sprawdzenia.
Każdy błąd przeniesienia kończy się więc tym, że B jest niegotowy (brak ruchu) albo działa na poprzedniej poprawnej
wersji. Nigdy nie kończy się obsługą ruchu modelem uszkodzonym lub niezgodnym.

Złe dane wejściowe nie są błędem przeniesienia i nie powodują przeniesienia: nowa kopia dostałaby te same dane
([08-awarie.md](08-awarie.md)).
