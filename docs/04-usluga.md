# Usługa detekcji anomalii

Usługa (`service/`) przyjmuje rekordy ruchu sieciowego ze zbioru CIC-IoT2023, ocenia je autoenkoderem
i zwraca decyzję: anomalia czy ruch normalny. Ten sam program działa w obu kontenerach:

- **kontener A** uczy model na zbiorze danych, publikuje migawkę na serwerze FTP i od razu ją serwuje,
- **kontener B** ma to samo środowisko, ale nie ma modelu; na polecenie pobiera migawkę, sprawdza ją i dopiero
  wtedy zaczyna obsługiwać ruch.

Rolę wybierają zmienne środowiskowe w manifeście, nie kod.

## Endpointy

| Endpoint | Działanie |
|---|---|
| `POST /predict` | jeden rekord albo lista (do 1000) → `{anomaly, score, threshold, model_version, pod}` |
| `POST /batch?file=…` | ocena całego pliku CSV ze zbioru danych przekazanego do kontenera (`/data`) |
| `POST /admin/load-model` | pobranie, sprawdzenie i podmiana modelu bez restartu procesu; zwraca czasy etapów |
| `GET /healthz` | sonda liveness: czy kontener trzeba zrestartować |
| `GET /readyz` | sonda readiness: czy pod ma dostawać ruch |
| `GET /stats` | wersja modelu, liczniki, stan samotestu i alarmu, zużycie pamięci, faza startu |
| `POST /debug/*` | wywoływanie awarii, włączane zmienną `DEBUG_FAULTS=1` |

Pola `pod` i `model_version` w odpowiedzi pokazują, który pod i która wersja modelu obsłużyły żądanie.
Dzięki nim w pomiarach widać przełączenie ruchu z A na B.

## Start kontenera

| Zmienne | Rola | Co robi proces po starcie |
|---|---|---|
| `TRAIN_ON_START=1` | A | uczy model na `/data`, sprawdza migawkę, serwuje ją, publikuje na FTP jako nową wersję |
| `LOAD_ON_START=1` | A albo B (strategie cold i hot) | pobiera migawkę z `MODEL_URI`; przy błędzie ponawia co 1, 2, 4… 10 s |
| oba `0` | B (strategia warm) | czeka na `POST /admin/load-model` |

Serwer HTTP odpowiada od razu po starcie procesu, a `/readyz` zwraca 503, dopóki model nie jest gotowy.
Pole `startup.phase` w `/stats` mówi, na jakim etapie jest kontener (`training`, `loading`, `waiting`, `serving`).

**Co się dzieje, gdy coś się nie uda:**

- **nieudane uczenie** (np. brak danych): proces kończy się kodem 1, a Kubernetes widzi to od razu
  i restartuje kontener; uczenie, które nie może się udać, nie naprawi się samo,
- **nieudana publikacja na FTP:** kontener A dalej serwuje swój model, a w logu jest zdarzenie `publish_failed`;
  magazyn można naprawić niezależnie,
- **nieudane pobranie migawki przy starcie:** kontener żyje i ponawia próby, ale nie dostaje ruchu;
  ponowienie jest tanie, a restart kontenera kosztowałby kilka sekund startu środowiska.

## Wczytanie migawki

`POST /admin/load-model` (i start z `LOAD_ON_START=1`) wykonuje kolejno:

1. pobranie pliku `LATEST` i katalogu wskazanej wersji z serwera FTP,
2. sprawdzenie sum SHA-256 wszystkich plików,
3. sprawdzenie zgodności ze środowiskiem: wersja PyTorch, architektura, lista 39 cech,
4. wczytanie wag (`torch.load(..., weights_only=True)`),
5. ocena rekordów kontrolnych (canary) i porównanie z wynikami zapisanymi przez kontener A,
6. podmiana modelu.

Szczegóły kroków 2–5: [03-model.md](03-model.md). Podmiana odbywa się pod blokadą: żądanie w toku kończy się
na starym modelu, następne trafia już na nowy. Proces nie jest restartowany.

Jeśli migawka zostanie odrzucona (uszkodzona, niezgodna wersja, zły wynik canary), usługa próbuje kolejno
starszych wersji z serwera, od najnowszej. Jeśli żadna się nie nadaje, odpowiada 503, a dotychczasowy model
(jeśli był) zostaje. Wyjątek: gdy wywołujący poprosi o konkretną wersję, a jej nie ma, usługa odpowiada 503
i nie wczytuje innej, bo to byłoby ukrycie błędu wywołującego.

## Walidacja danych wejściowych

Każdy rekord jest sprawdzany przed oceną. Walidacja odpowiada na pytanie „czy to w ogóle jest poprawny rekord”,
a model na pytanie „czy jest podejrzany”. Dlatego zakresy wynikają ze znaczenia cech, a nie z danych uczących:

| Cechy | Dozwolone wartości |
|---|---|
| flagi i udziały protokołów (`syn_flag_number`, `HTTP`, `TCP`, …; 22 cechy) | 0–1 |
| `Protocol Type`, `Time_To_Live` | 0–255 |
| `Number` (liczba pakietów w oknie) | ≥ 1 |
| pozostałe (rozmiary, liczniki, `Rate`, `IAT`, …; 14 cech) | ≥ 0, bez górnej granicy |

Odrzucane są także: brak pola, nieznane pole, zły typ (tekst, wartość logiczna), NaN, nieskończoność,
dane, które nie są JSON-em, pusta lista i ponad 1000 rekordów w żądaniu. Wszystkie rekordy z części testowej
zbioru (431 629) przechodzą walidację.

Rekord nietypowy, ale możliwy (np. bardzo duże `Rate`), trafia do modelu i zostaje oceniony jako anomalia.
Gdyby walidacja odrzucała wszystko spoza zakresu ruchu normalnego, część ataków zamiast wykrycia dostałaby
tylko błąd danych.

Każde złe wejście daje odpowiedź **HTTP 422** z opisem, które pole jest błędne (bez odsyłania złych danych).

## Watchdog aplikacji

Kubernetes sprawdza, czy proces odpowiada po HTTP. Nie wie, czy działa model ani czy dane są poprawne.
Te dwie rzeczy sprawdza watchdog w aplikacji, a reakcję nadal wykonuje Kubernetes.

**Samotest modelu.** Co 5 s wątek w tle ocenia rekordy kontrolne (canary) zapisane w migawce. Samotest jest udany,
gdy w ciągu 1 s zwróci te same wyniki i decyzje co model w kontenerze A. Brak sukcesu oznacza awarię bez względu
na przyczynę, także wtedy, gdy model zawiesił się i nigdy nie odpowie.

| Sytuacja | `/readyz` | `/healthz` | Reakcja Kubernetesa |
|---|---|---|---|
| kontener bez modelu (uczenie, oczekiwanie, pobieranie) | 503 | 200 | brak ruchu do poda, bez restartu |
| samotest udany | 200 | 200 | – |
| ostatni samotest nieudany | 503 | 200 | pod przestaje dostawać ruch |
| brak udanego samotestu > 15 s | 503 | 503 | restart kontenera |
| złe dane wejściowe | 200 | 200 | żadna |

**Złe dane.** Watchdog liczy odrzucone żądania w oknie 30 s. Gdy stanowią ponad 20% (przy co najmniej
20 żądaniach), zapisuje zdarzenie `bad_input_alarm` i ustawia flagę w `/stats`. Usługa **nie jest restartowana
ani zdejmowana z ruchu**: restart ani przeniesienie modelu nie naprawią źródła danych, a niedostępny system
wykrywania włamań nie wykryje niczego, także wtedy, gdy ktoś celowo podaje mu błędne dane.

Wszystkie czasy i progi są ustawiane zmiennymi środowiskowymi w manifestach (`deploy/base/`).

## Dziennik zdarzeń

Usługa zapisuje ważne zdarzenia jako pojedyncze linie JSON na standardowym wyjściu (`kubectl logs`).
Każda linia ma czas zegarowy (`t_wall`), czas monotoniczny (`t_mono`), nazwę zdarzenia, poda i rolę.
Z różnic czasów liczone są etapy przeniesienia modelu.

Przykład z klastra: kontener B wczytuje migawkę `ae-v2` opublikowaną przez A.

| Zdarzenie | Czas od żądania [ms] |
|---|---|
| `load_requested` | 0 |
| `download_start` | 0,2 |
| `download_done` (146 431 B, z kontrolą SHA-256) | 23,8 |
| `verify_sha_done` | 24,5 |
| `verify_version_done` | 26,5 |
| `weights_loaded` | 51,1 |
| `canary_ok` | 169,4 |
| `model_swapped`, `model_ready` | 169,8 |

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

## Obraz środowiska

Jeden obraz `ad-env` służy kontenerowi A, kontenerowi B i wszystkim strategiom odtwarzania. Zawiera Pythona 3.12,
PyTorch w wersji na procesor, FastAPI i kod, ale **nie zawiera wag modelu**. Polecenie budujące (`make env-image`)
sprawdza, że w obrazie nie ma plików z wagami. Obraz jest wdrażany wyłącznie przez digest.

| Parametr | Wartość |
|---|---|
| Rozmiar pobierany przez węzeł (warstwy skompresowane) | 414 MB |
| Rozmiar po rozpakowaniu | 1 410 MB, w tym PyTorch 805 MB |
| Kod usługi i modelu | 112 KB |
| Start pustego kontenera (`docker run` → `/healthz` 200) | 2,7 s |
| Dla porównania: migawka modelu | 146 KB; w klastrze pobranie 24 ms, całe wczytanie ze sprawdzeniem 170 ms |

Obraz pobierany przez węzeł jest ok. 2800 razy większy od migawki. Start środowiska trwa ok. 110 razy dłużej
niż pobranie migawki (24 ms) i ok. 16 razy dłużej niż całe jej wczytanie ze sprawdzeniem (170 ms). To uzasadnia strategię, w której kontener B ze środowiskiem czeka gotowy, a po awarii
przenosi się tylko stan modelu.

## Zasoby

Pamięć procesu usługi (RSS) w klastrze. Wiersze dotyczące uczenia pochodzą ze zdarzeń `train_done` i `model_ready`,
pozostałe z odczytu `/proc/1/status` (`results/raw/SIZES_r01.json`):

| Kontener | Pamięć (RSS) | Uwagi |
|---|---|---|
| A w trakcie uczenia | szczyt 1 290 MiB | wczytanie części testowej (431 629 rekordów) i ocena modelu |
| A po uczeniu, serwuje model | 427 MiB | po oddaniu pamięci systemowi (`malloc_trim`) |
| B bez modelu | 243 MiB | sam Python z bibliotekami |
| B z modelem (wczytanym z migawki) | 258 MiB | tyle samo co A, który wczytał migawkę zamiast uczyć |

A po uczeniu zajmuje więcej niż kontener, który model tylko wczytał (427 wobec 258 MiB): część pamięci po uczeniu
nie wraca do systemu. `docker stats` i `kubectl top` pokazują mniej niż RSS (pusty B: 168 MiB w Dockerze,
167 MiB w klastrze), bo nie zawsze doliczają do kontenera strony bibliotek współdzielone z obrazem. Szczegóły
i koszt gotowości każdej strategii: [09-przenoszenie-modelu.md](09-przenoszenie-modelu.md).

Z tych pomiarów wynikają limity w manifestach: A 2 GiB (uczenie), B 512 MiB (B nigdy nie uczy).
Uczenie wczytuje z części treningowej tylko rekordy ruchu normalnego (ok. 2% pliku), kawałkami, więc szczyt
pamięci nie zależy od rozmiaru całego pliku.

## Testy

`pytest service/tests` (31 testów) uruchamia usługę razem z prawdziwym serwerem FTP z dwiema migawkami
i sprawdza między innymi:

- kontener bez modelu: żyje, nie jest gotowy, nie ocenia rekordów,
- wczytanie migawki na polecenie, podmianę wersji bez restartu i start z wczytaniem,
- odrzucenie uszkodzonej migawki (SHA-256) i niezgodnej wersji PyTorch z powrotem do poprzedniej wersji,
- niedostępny serwer FTP: brak gotowości, ponawianie, brak restartu,
- uczenie w kontenerze A, publikację i identyczne decyzje oraz wyniki w kontenerze B,
- zawieszony model: najpierw utrata gotowości, potem liveness,
- odrzucenie błędnych danych kodem 422 i alarm bez zdejmowania z ruchu,
- zgodność listy cech z danymi i przyjęcie wszystkich prawdziwych rekordów testowych.
