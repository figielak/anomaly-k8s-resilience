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
| F-FTP | magazyn migawek niedostępny | serwer FTP zatrzymany, zaraz potem F1; FTP wraca po 30 s | błąd pobierania | B (lub nowy A) nie jest gotowy, ponawia pobieranie, wraca po powrocie FTP | cold, warm |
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

### Zawieszenie procesu (F4)

| Strategia | Powtórzenia | Przestój | Zakres | A poza ruchem | Restart A | Ruch wraca |
|---|---|---|---|---|---|---|
| cold | 10 | 21,1 s | 19,5–24,5 s | 1,6 s | 18,4 s | 21,2 s (A z modelem) |
| warm | 10 | 4,0 s | 3,6–4,2 s | 2,1 s | 18,1 s | 4,1 s (B z modelem po 3,3 s) |
| hot | 10 | 0,6 s | 0,6–2,4 s | 2,2 s | 21,5 s | druga kopia cały czas w ruchu |

Zawieszony proces nie kończy się sam. Wykrywają go dwie różne sondy:

- **sonda gotowości** (`/readyz`, co 1 s, limit 1 s) po 1,5–2,5 s zdejmuje A z ruchu;
- **sonda życia** (`/healthz`, co 5 s, 3 porażki) każe go zrestartować. Zawieszony proces nie reaguje na SIGTERM,
  więc po kolejnych 5 s zostaje zabity sygnałem SIGKILL (kod 137). Restart następuje po ok. 17 s albo ok. 21,5 s,
  zależnie od tego, w którym miejscu 5-sekundowego cyklu sondy nastąpiło zawieszenie.

W cold nie ma kto przejąć ruchu, więc przestój to w praktyce czas do restartu i ponownego wczytania migawki: ok. 20 s.
To największy przestój spośród awarii mierzonych w cold. Wynika z ustawień sondy życia, a nie z przenoszenia modelu,
którego wczytanie trwa ok. 27 ms. Krótsza sonda życia skróciłaby przestój, ale zwiększyłaby ryzyko restartu
kontenera, który jest tylko chwilowo przeciążony.

W warm B przejmuje ruch po ok. 4 s i nie czeka na restart A. W hot przestój nie wynosi 0: zanim sonda gotowości
zdejmie zawieszoną kopię z ruchu, część żądań trafia do niej i nie dostaje odpowiedzi.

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

### Niezgodna wersja migawki (F-VER)

Najnowsza wersja migawki ma w `meta.json` inną wersję PyTorch (`1.13.1`) niż środowisko w obrazie (`2.15`), a sumy
kontrolne są do tego dopasowane, więc sprawdzenie SHA-256 przechodzi. Potem pod A jest usuwany (strategia warm,
5 powtórzeń).

| Przestój | Zakres | Odrzucona wersja | Wczytana wersja | Wczytanie migawki w nowym A |
|---|---|---|---|---|
| 1,1 s | 0,9–2,2 s | `ae-v17` (wersja), w B i w nowym A | `ae-v16` | 37 ms |

Niezgodną migawkę wykryło porównanie wersji ze środowiskiem, zanim wczytano wagi. Przebieg jest taki sam jak przy
uszkodzonej migawce: przestój jak przy zwykłym usunięciu poda, model ze złą wersją nie obsłużył żadnego żądania.
Sprawdzenie sum SHA-256 nie wystarcza: chroni przed uszkodzeniem pliku, ale nie przed poprawnym plikiem, który nie
pasuje do środowiska.

### Niedostępny magazyn migawek (F-FTP)

Serwer FTP jest zatrzymywany, zaraz potem usuwany jest pod A, a po 30 s serwer FTP jest uruchamiany ponownie
(strategia warm, 5 powtórzeń). Zatrzymanie serwera trwa ok. 31 s, bo serwer nie kończy pracy po sygnale SIGTERM
i Kubernetes zabija go dopiero po upływie domyślnych 30 s. Czasy w tabeli liczone są od usunięcia poda A.

| Przestój | Zakres | Próby wczytania w B (controller) | Próby wczytania w nowym A | B gotowy | Wczytana wersja |
|---|---|---|---|---|---|
| 34,3 s | 33,5–34,5 s | 5 nieudanych | 5 nieudanych | 33,2 s (3,4 s po powrocie FTP) | `ae-v17` |

failover-controller wykrył utratę A od razu i kazał B wczytać model, ale B nie mógł pobrać migawki. Controller
ponawiał polecenie z rosnącymi odstępami (1, 2, 4… do 10 s), a nowy A tak samo ponawiał pobieranie przy starcie.
Żaden z nich nie zgłosił gotowości bez modelu, więc usługa przez cały czas niedostępności FTP nie miała żadnej
gotowej kopii. Po powrocie serwera B wczytał najnowszą wersję przy kolejnej próbie, ok. 3 s później (start serwera
FTP i odstęp między próbami).

Wynik pokazuje, że w strategiach cold i warm magazyn migawek jest pojedynczym punktem awarii, ale tylko w chwili
odtwarzania: dopóki A działa, niedostępność FTP niczego nie zmienia. Strategia hot jest na to odporna, bo druga kopia
wczytała model wcześniej.

### Awaria węzła (F6)

Zatrzymywany jest cały węzeł, na którym działa A (strategia warm, 3 powtórzenia, pomiar 420 s).

| Przestój | Zakres | A poza ruchem | Wykrycie przez controller | B gotowy | Ruch wraca |
|---|---|---|---|---|---|
| 45,6 s | 44,1–47,7 s | 44,5 s | 44,4 s | 44,8 s | 45,8 s |

To najdłuższy przestój w strategii warm i prawie w całości jest to czas wykrycia awarii. Na zatrzymanym węźle nie
działa kubelet, więc nikt nie wykonuje sond A i nie zgłasza, że A przestał działać. W Service A pozostaje „gotowy”,
a żądania kierowane do niego od razu kończą się błędem. Dopiero kontroler węzłów, po ok. 40–50 s bez sygnału od węzła
(parametr `node-monitor-grace-period`), oznacza węzeł jako `NotReady`, a jego pody jako niegotowe. Od tej chwili
przełączenie trwa jak zwykle: B jest gotowy po 0,4 s, a ruch wraca po ok. 1 s.

Samo przeniesienie modelu stanowi tu ok. 1% przestoju. Skrócenie go wymagałoby szybszego wykrycia awarii węzła:
krótszego `node-monitor-grace-period` (kosztem fałszywych alarmów przy chwilowych problemach z siecią) albo
bezpośredniego sprawdzania A przez failover-controller.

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
| F4 zawieszenie | readiness, liveness | 21,1 s | 4,0 s | 0,6 s | sonda liveness 3 × 5 s (cold) |
| F6 awaria węzła | kontroler węzłów | – | 45,6 s | – | wykrycie awarii węzła ~44 s |
| F-SHA uszkodzona migawka | SHA-256 | 3,5 s | 1,0 s | – | jak F1; wczytana poprzednia wersja |
| F-VER niezgodna wersja | porównanie wersji | – | 1,1 s | – | jak F1; wczytana poprzednia wersja |
| F-FTP brak magazynu | błąd pobierania | – | 34,3 s | – | czas niedostępności FTP (30 s) |
| F5 błędne dane | walidacja wejścia | – | 0 s | – | nie ma przestoju; 422 i alarm |

Mediany przestoju; „–” oznacza, że ta para nie była mierzona. Przeniesienie modelu (pobranie, sprawdzenie, wczytanie)
trwa w każdym przypadku kilkadziesiąt milisekund. O długości przestoju decydują: czas wykrycia awarii (sondy,
kontroler węzłów, próg controllera), start środowiska w cold i dostępność magazynu migawek.
