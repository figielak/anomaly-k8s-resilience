# Awarie i watchdogi

Ten dokument opisuje cztery symulowane awarie: jak się je wywołuje i który mechanizm (watchdog) ma każdą z nich
wykryć. Wybrano je tak, żeby każda sprawdzała inną warstwę: usunięcie poda (Kubernetes odtwarza kontener),
brak pamięci (jądro systemu zabija proces), uszkodzona migawka (sprawdzenie przenoszonego modelu) i błędne dane
(walidacja wejścia). Dwie ostatnie wymienił wprost prowadzący. Metoda pomiaru (reset, prober, watcher, pliki wyników) jest taka sama jak przy usunięciu poda, opisana
w [07-pomiary.md](07-pomiary.md).

## Trzy warstwy watchdogów

| Warstwa | Mechanizm | Na co reaguje |
|---|---|---|
| Kubernetes | sonda readiness (`/readyz`, co 1 s, 1 porażka) | usługa bez działającego modelu przestaje dostawać ruch |
| | sonda liveness (`/healthz`, co 5 s, 3 porażki) | proces, który przestał odpowiadać, jest restartowany |
| | `limits.memory` i OOM killer jądra | proces przekraczający limit pamięci jest zabijany i restartowany |
| | ReplicaSet | brakujący pod jest tworzony od nowa |
| aplikacja | walidacja wejścia (39 cech, liczby skończone, zakresy) | błędny rekord dostaje odpowiedź 422, usługa działa dalej |
| | samotest canary co 5 s | model daje inne wyniki niż w chwili publikacji |
| | sprawdzenie migawki (SHA-256, wersja, canary) | uszkodzona albo niezgodna migawka nie zostaje wczytana |
| | failover-controller | A zniknął albo przestał być gotowy: B wczytuje model |
| zewnętrzna | prober, watcher, logi zdarzeń | pomiar, nie reakcja |

## Katalog awarii

| ID | Awaria | Jak wywołana | Kto wykrywa | Oczekiwana reakcja | Strategie |
|---|---|---|---|---|---|
| F1 | usunięcie poda A | `kubectl delete pod` | ReplicaSet, failover-controller | zależnie od strategii | cold, warm, hot |
| F3 | brak pamięci w A | `/debug/leak` zajmuje 1024 MB przy limicie 512 MiB | OOM killer | restart kontenera A; w warm przejęcie przez B, w hot przez drugą kopię | cold, warm, hot |
| F-SHA | uszkodzona migawka | zmiana jednego bajtu w `model.pt` najnowszej wersji, potem F1 | sprawdzenie SHA-256 | migawka odrzucona, wczytana poprzednia wersja | cold, warm |
| F5 | błędne dane | symulator ruchu wysyła błędne rekordy przez 30 s | walidacja wejścia | odpowiedź 422 i alarm, **bez restartu, bez przełączenia, bez zdejmowania z ruchu** | wszystkie |

Uszkodzenie migawki (F-SHA) dotyczy tylko pliku na serwerze FTP. Kopia oryginału jest odkładana obok
i przywracana po każdym powtórzeniu, więc kolejne powtórzenia zaczynają z poprawnym magazynem. Odpowiada za to
skrypt `experiments/faults/store_fault.py`, uruchamiany wewnątrz poda magazynu.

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

## Wyniki

Mediany z `make stages`, czasy w sekundach od wstrzyknięcia awarii. Dla porównania przy usunięciu poda (F1) przestój
wynosił: cold 4,75 s, warm 1,0 s, hot 0 s ([07-pomiary.md](07-pomiary.md)).

### Brak pamięci (F3)

| Strategia | Powtórzenia | Przestój | Zakres | A poza ruchem | Restart A | Ruch wraca |
|---|---|---|---|---|---|---|
| cold | 10 | 4,0 s | 3,8–5,1 s | 1,3 s | 1,6 s | 4,3 s (A z modelem) |
| warm | 11 | 2,8 s | 2,2–3,7 s | 0,9 s | 1,5 s | 2,7 s (B z modelem po 2,1 s) |
| hot | 10 | 0,25 s | 0–0,5 s | 1,2 s | 1,4 s | druga kopia cały czas w ruchu |

We wszystkich powtórzeniach kontener zakończył się z powodem `OOMKilled` (kod 137): proces przekroczył limit 512 MiB
i jądro go zabiło. Pierwsze nieudane żądanie pojawia się ok. 0,5 s po wywołaniu, czyli wtedy, gdy zajmowana pamięć
dochodzi do limitu.

Kubernetes restartuje ten sam kontener w tym samym podzie, bez tworzenia nowego poda. Dlatego cold odtwarza się
tu nieco szybciej niż po usunięciu poda.

W warm przestój jest dłuższy niż przy F1 (2,8 s wobec 1,0 s). Usunięcie poda failover-controller widzi od razu.
Zabity kontener oznacza dla niego tylko, że A „przestał być gotowy”, a na taki sygnał controller czeka 1 s, żeby nie
reagować na chwilowe zakłócenia. Wykrycie następuje więc po ok. 2 s: sonda gotowości (co 1 s) i ta 1 s
oczekiwania.

### Uszkodzona migawka (F-SHA)

Najnowsza wersja migawki (`ae-v17`) ma zmieniony jeden bajt w `model.pt`, po czym pod A jest usuwany. Uszkodzenie
pliku i usunięcie poda trwają razem ok. 0,6 s; czasy liczone są od początku tej operacji.

| Strategia | Powtórzenia | Przestój | Zakres | Odrzucona wersja | Wczytana wersja | Wczytanie migawki w nowym A |
|---|---|---|---|---|---|---|
| cold | 5 | 3,5 s | 3,4–3,6 s | `ae-v17` (SHA-256) | `ae-v16` | 33 ms |
| warm | 6 | 1,0 s | 0,9–2,2 s | `ae-v17` (SHA-256) w B i w nowym A | `ae-v16` | 34 ms |

We wszystkich powtórzeniach uszkodzona wersja została odrzucona już przy sprawdzaniu sum SHA-256, przed wczytaniem wag.
Kontener wczytał wtedy poprzednią poprawną wersję i dopiero z nią zgłosił gotowość. Uszkodzony model nie obsłużył
ani jednego żądania.

Przestój nie jest dłuższy niż przy zwykłym usunięciu poda. W cold jest nawet krótszy (3,5 s wobec 4,75 s), ale
różnica mieści się w okresie sondy startowej (1 s), od której zależy, kiedy gotowy kontener zostanie zauważony.
W warm dwa powtórzenia z przestojem ok. 2,2 s mają tę samą przyczynę co przy F1: kube-proxy przepisuje reguły ruchu
najwyżej raz na sekundę. Odrzucenie
i wczytanie starszej wersji wydłuża samo ładowanie o kilka milisekund (33 ms wobec 26 ms przy F1). Ceną jest to,
że usługa działa na starszym modelu, dopóki nie zostanie opublikowana nowa poprawna wersja; zdarzenie
`snapshot_rejected` w logach pozwala to zauważyć.

### Błędne dane (F5)

W 4 powtórzeniach (strategia warm) symulator przez 30 s wysyłał 10 błędnych żądań na sekundę, razem 1200 żądań:

- wszystkie błędne żądania dostały odpowiedź 422, łącznie z pustą treścią i treścią, która nie jest JSON-em;
- alarm `bad_input_alarm` pojawił się 5,2–5,3 s po rozpoczęciu;
- prober z poprawnymi rekordami nie stracił ani jednego żądania;
- kontener A nie został zrestartowany ani zdjęty z ruchu, a failover-controller nie zareagował.

Restart ani przeniesienie modelu nie usunęłyby tej awarii: nowy kontener dostawałby te same błędne dane.

## Zestawienie

| Awaria | Kto wykrył | cold | warm | hot | Co decyduje o przestoju |
|---|---|---|---|---|---|
| F1 usunięcie poda | ReplicaSet, failover-controller | 4,75 s | 1,0 s | 0 s | start kontenera (cold), sondy i kube-proxy (warm) |
| F3 brak pamięci | OOM killer | 4,0 s | 2,8 s | 0,25 s | restart w miejscu; w warm próg controllera 1 s |
| F-SHA uszkodzona migawka | SHA-256 | 3,5 s | 1,0 s | – | jak F1; wczytana poprzednia wersja |
| F5 błędne dane | walidacja wejścia | – | 0 s | – | nie ma przestoju; 422 i alarm |

Mediany przestoju; „–” oznacza, że ta para nie była mierzona. Przeniesienie modelu (pobranie, sprawdzenie, wczytanie)
trwa w każdym przypadku kilkadziesiąt milisekund. O długości przestoju decydują czas wykrycia awarii (sondy,
próg controllera) i start środowiska w cold.
