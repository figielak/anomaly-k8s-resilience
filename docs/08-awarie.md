# Awarie i watchdogi

Ten dokument opisuje, jakie awarie są symulowane, jak się je wywołuje i który mechanizm (watchdog) ma każdą z nich
wykryć. Metoda pomiaru (reset, prober, watcher, pliki wyników) jest taka sama jak przy usunięciu poda, opisana
w [07-pomiary.md](07-pomiary.md).

## Trzy warstwy watchdogów

| Warstwa | Mechanizm | Na co reaguje |
|---|---|---|
| Kubernetes | sonda readiness (`/readyz`, co 1 s, 1 porażka) | usługa bez działającego modelu przestaje dostawać ruch |
| | sonda liveness (`/healthz`, co 5 s, 3 porażki) | zawieszony proces jest restartowany |
| | `limits.memory` i OOM killer jądra | proces przekraczający limit pamięci jest zabijany i restartowany |
| | ReplicaSet i kontroler węzłów | brakujący pod jest tworzony od nowa, pody z niedziałającego węzła są usuwane |
| aplikacja | walidacja wejścia (39 cech, liczby skończone, zakresy) | błędny rekord dostaje odpowiedź 422, usługa działa dalej |
| | samotest canary co 5 s | model daje inne wyniki niż w chwili publikacji |
| | sprawdzenie migawki (SHA-256, wersja, canary) | uszkodzona albo niezgodna migawka nie zostaje wczytana |
| | failover-controller | A zniknął, przestał być gotowy albo jego węzeł nie działa: B wczytuje model |
| zewnętrzna | prober, watcher, logi zdarzeń | pomiar, nie reakcja |

## Katalog awarii

| ID | Awaria | Jak wywołana | Kto wykrywa | Oczekiwana reakcja | Strategie |
|---|---|---|---|---|---|
| F1 | usunięcie poda A | `kubectl delete pod` | ReplicaSet, failover-controller | zależnie od strategii | zero, cold, warm, hot |
| F3 | brak pamięci w A | `/debug/leak` zajmuje 1024 MB przy limicie 512 MiB | OOM killer | restart kontenera A; w warm przejęcie przez B, w hot przez drugą kopię | cold, warm, hot |
| F4 | zawieszenie A | `/debug/hang` blokuje pętlę zdarzeń procesu | readiness (po ~1 s), liveness (po ~15 s) | A zdjęty z ruchu, potem restartowany; w warm przejęcie przez B | cold, warm, hot |
| F6 | awaria węzła A | `docker stop` kontenera węzła kind | kontroler węzłów, failover-controller | węzeł `NotReady`, B albo druga kopia na drugim węźle przejmuje | cold, warm, hot |
| F-SHA | uszkodzona migawka | zmiana jednego bajtu w `model.pt` najnowszej wersji, potem F1 | sprawdzenie SHA-256 | migawka odrzucona, wczytana poprzednia wersja | cold, warm |
| F-VER | niezgodna wersja | inna `torch_version` w `meta.json` (z poprawioną sumą), potem F1 | porównanie wersji ze środowiskiem | migawka odrzucona, wczytana poprzednia wersja | cold, warm |
| F-FTP | magazyn migawek niedostępny | serwer FTP wyłączony na 30 s, potem F1 | błąd pobierania | B (lub nowy A) nie jest gotowy, ponawia pobieranie, wraca po powrocie FTP | cold, warm |
| F5 | błędne dane | symulator ruchu wysyła błędne rekordy przez 30 s | walidacja wejścia | odpowiedź 422 i alarm, **bez restartu, bez przełączenia, bez zdejmowania z ruchu** | wszystkie |

W strategii zero F3, F4 i F6 nie są mierzone: A w tej strategii ma większy limit pamięci (2 GiB na uczenie), więc
wyniki nie byłyby porównywalne, a odtworzenie i tak oznacza ponowne uczenie, zmierzone już przy F1.

Uszkodzenia migawki (F-SHA, F-VER) dotyczą tylko pliku na serwerze FTP. Kopia oryginału jest odkładana obok
i przywracana po każdym powtórzeniu, więc kolejne powtórzenia zaczynają z poprawnym magazynem. Odpowiada za to
skrypt `experiments/faults/store_fault.py`, uruchamiany wewnątrz poda magazynu.

Awaria węzła (F6) trwa długo: Kubernetes uznaje węzeł za niedziałający po około 40–50 s, a pody z takiego węzła
usuwa dopiero po kolejnych 300 s (domyślna tolerancja `not-ready`). Dlatego pomiar F6 trwa 420 s, a po nim węzeł
jest uruchamiany z powrotem i eksperyment czeka, aż znów będzie gotowy.

## Dlaczego złe dane nie powodują przełączenia

Błędny rekord to problem danych, nie usługi. Restart kontenera albo przeniesienie modelu do B nie zmieni danych,
które przychodzą z sieci: nowa kopia dostałaby te same rekordy. Dlatego usługa:

- odrzuca każdy błędny rekord odpowiedzią 422 z opisem błędu,
- liczy udział błędnych żądań w oknie 30 s i przy udziale ponad 20% (co najmniej 20 żądań) zapisuje zdarzenie
  `bad_input_alarm`,
- pozostaje gotowa i dalej obsługuje poprawne rekordy.

W pomiarze F5 sprawdzane jest więc, że prober (poprawne rekordy) nie traci ani jednego żądania, kontener A nie jest
restartowany, a failover-controller nie reaguje.

## Symulator ruchu

`experiments/simulator.py` wysyła do usługi rekordy przez ten sam adres co prober (NodePort, `localhost:8080`):

| Tryb | Co wysyła |
|---|---|
| `good` | prawidłowe rekordy ruchu normalnego (`BENIGN`) ze zbioru testowego |
| `attack` | prawidłowe rekordy ataków ze zbioru testowego |
| `bad` | wyłącznie błędne rekordy, po kolei każdy rodzaj |
| `mixed` | rekordy normalne i ataki, z domieszką błędnych (domyślnie 30%) |

Rodzaje błędnych rekordów: wartość `NaN`, nieskończoność, wartość ujemna, ułamek w polu całkowitym, brak cechy,
dodatkowa cecha, tekst zamiast liczby, wartość logiczna, treść, która nie jest JSON-em, pusta treść. Każde żądanie
idzie przez nowe połączenie TCP, a wynik (kod odpowiedzi, czas, decyzja modelu, pod) trafia do pliku CSV.

```bash
.venv/bin/python experiments/simulator.py --mode mixed --rate 10 --duration 30 --out /tmp/sim.csv
```

W eksperymencie F5 symulator jest uruchamiany automatycznie, a jego wynik zapisywany jako
`results/raw/F5_<strategia>_rNN.sim.csv`.

## Uruchomienie

```bash
make experiment STRATEGY=warm FAULT=F3 N=10
make experiment STRATEGY=warm FAULT=F-SHA N=5
make experiment STRATEGY=warm FAULT=F5 N=3
make stages FAULT=F3
```

`make stages` dla każdej awarii wypisuje, poza etapami przestoju, kolumny właściwe dla awarii: kiedy A przestał
być gotowy, kiedy i dlaczego jego kontener został restartowany (np. `OOMKilled`), które migawki odrzucono
i z jakiego powodu, którą wersję ostatecznie wczytano, ile razy failover-controller albo sam pod ponawiał wczytanie, kiedy
pojawił się alarm złych danych i jaka część błędnych żądań dostała 422.
