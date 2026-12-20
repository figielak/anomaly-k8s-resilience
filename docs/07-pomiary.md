# Pomiary: eksperyment awarii i równoważność modelu

## Jeden eksperyment

Eksperyment to seria powtórzeń tej samej awarii w tej samej strategii, np. dziesięć razy „usunięcie poda A”
w strategii warm:

```bash
make experiment STRATEGY=warm FAULT=F1 N=10
```

Każde powtórzenie (`experiments/run_experiment.py`):

1. **Reset:** wdraża strategię od nowa (`make deploy-<strategia>`). Po przełączeniu w warm kontener B ma już model,
   a odtworzony A też działa, więc bez resetu następne powtórzenie zaczynałoby się w innym stanie.
2. **Sprawdzenie stanu:** czy w klastrze działa właśnie ta strategia i czy przez 5 s jest w stanie wyjściowym.
   Dla warm: A gotowy, B uruchomiony, ale bez modelu, failover-controller już pilnuje A.
3. **Pomiar:** startuje watcher i prober, po 10 s wstrzykuje awarię, prober działa łącznie 60 s.
4. **Zebranie danych:** zdarzenia ze wszystkich podów i controllera, w tym z usuniętego A (jego logi są zbierane
   przed awarią, bo po usunięciu poda już ich nie ma).

Pliki nigdy nie są nadpisywane. Kolejne serie dostają kolejne numery powtórzeń.

## Narzędzia pomiarowe

| Narzędzie | Co mierzy | Wynik |
|---|---|---|
| prober (`experiments/prober.py`) | dostępność z zewnątrz: żądanie z prawidłowym rekordem co 100 ms, każde przez nowe połączenie TCP, timeout 500 ms | `.csv` |
| watcher (`experiments/watcher.py`) | co robi Kubernetes: pod dodany, przydzielony do węzła, uruchomiony, gotowy, usuwany; które pody są w Service | zdarzenia w `.jsonl` |
| zdarzenia usługi i controllera | etapy wewnątrz kontenerów: uczenie, pobranie migawki, sprawdzenie, wczytanie, wykrycie awarii | zdarzenia w `.jsonl` |

Pole `source` mówi, skąd pochodzi zdarzenie: `runner` (wstrzyknięcie awarii), `watcher` albo `pod`. Wyjątek: dwa
zdarzenia usługi (`load_requested`, `model_swapped`) mają własne pole `source` ze ścieżką migawki – one też pochodzą
z poda.

Wszystkie trzy źródła używają tego samego zegara monotonicznego (`t_mono`). Węzły klastra kind to kontenery na tym
samym jądrze co host, więc czasy z probera, watchera i podów można odejmować bez korekty.

## Pliki wyników

`results/raw/<AWARIA>_<STRATEGIA>_rNN.*`:

| Plik | Zawartość |
|---|---|
| `.csv` | wynik każdego żądania probera |
| `.jsonl` | wszystkie zdarzenia uporządkowane w czasie, od `fault_injected` |
| `.log` | surowe logi podów, wynik resetu, zdarzenia Kubernetes (do diagnozy) |
| `.meta.json` | parametry: obrazy po digeście, zmienne środowiskowe, sondy, limity, wersja migawki, pody przed i po, wersje narzędzi, krótkie podsumowanie |

## Etapy przestoju

`make stages` (`analysis/stages.py`) liczy dla każdego powtórzenia czasy od chwili awarii:

| Kolumna | Znaczenie |
|---|---|
| `downtime` | najdłuższy ciąg nieudanych żądań probera |
| `no_endpoints`, `endpoints_back` | Service traci ostatni gotowy pod / znowu ma gotowy pod |
| `detected` | failover-controller uznaje A za utracony (warm) |
| `b_ready` | kontener B ma sprawdzony model (warm) |
| `a_scheduled`, `a_started`, `a_model_ready` | nowy A dostaje węzeł / proces odpowiada / model gotowy |
| `a_load_ms`, `a_train_s` | ile nowy A wczytywał migawkę / ile uczył model (zero) |

Wynik: tabela dla każdego powtórzenia, mediany dla każdej strategii i plik `results/processed/<AWARIA>_stages.csv`.

## Odrzucone powtórzenia

Surowe pliki pomiarów nigdy nie są poprawiane ani usuwane. Jeśli powtórzenie okazuje się niepoprawne (np. zakłócenie
po stronie hosta), jego nazwa i powód trafiają do `results/rejected.csv`, a w jego miejsce wykonuje się dodatkowe
powtórzenie z kolejnym numerem. `make stages` pomija pliki z tej listy i wypisuje powód.

Obecnie odrzucone jest jedno powtórzenie, `F4_hot_r07`: w trakcie pomiaru komputer z klastrem przeszedł w uśpienie.
Zegar ścienny przesunął się o 21 minut, a zegar monotoniczny (który nie liczy czasu uśpienia) tylko o 111 s; prober
i watcher nie zapisały nic od 16. do 128. sekundy po awarii. Zastąpiło je powtórzenie `F4_hot_r11`.

## Równoważność modelu w A i w B

Pytanie: czy model po przeniesieniu daje dokładnie te same wyniki co oryginał?

```bash
make verify
```

Kontener A uczy model w klastrze i go serwuje. Kontener B dostaje ten sam model wyłącznie jako migawkę z serwera
FTP. Potem cały zbiór testowy (20%, ok. 430 tys. rekordów) trafia do obu kontenerów: bezpośrednio na adresy podów,
nie przez Service, który mieszałby odpowiedzi. Wyniki są porównywane rekord po rekordzie: czy wynik (błąd
rekonstrukcji) jest identyczny, jaka jest największa różnica i ile decyzji „anomalia / ruch normalny” się różni.
Oczekiwana liczba różnych decyzji to 0.

Skrypt porównujący działa w podzie A, bo adresy podów są osiągalne tylko wewnątrz klastra, a zbiór danych jest tam
już zamontowany. Czyta plik kawałkami po 1000 rekordów, żeby nie zająć pamięci potrzebnej usłudze w tym samym
kontenerze. Wynik: `results/raw/EQ_rNN.json`.

## Wyniki: usunięcie poda A (F1)

Mediany z `make stages`, czasy w sekundach od wstrzyknięcia awarii. Samo usunięcie poda w API Kubernetes następuje
ok. 0,09 s po tej chwili (czas uruchomienia `kubectl`).

| Strategia | Powtórzenia | Przestój | Zakres | Nowy A ma model | Wczytanie migawki / uczenie w nowym A |
|---|---|---|---|---|---|
| zero | 5 | 13,7 s | 13,4–14,7 s | 13,4 s | uczenie z danymi 7,9 s |
| cold | 10 | 4,75 s | 3,5–4,8 s | 3,6 s | 26 ms |
| warm | 11 | 1,0 s | 1,0–2,2 s | (B: 0,41 s) | 26 ms |
| hot | 10 | 0,0 s | 0–0,1 s | – | – |

**zero.** Ponad połowa przestoju (7,9 s) to wczytanie danych i uczenie. Reszta to utworzenie kontenera i import
bibliotek.

**cold.** Rozkład jednego powtórzenia:

| Etap | Czas |
|---|---|
| przydział węzła nowemu podowi | 0,12 s |
| utworzenie kontenera i start procesu | 0,7 s |
| import Pythona, PyTorch i FastAPI | 2,6 s |
| pobranie, sprawdzenie i wczytanie migawki | 0,06 s |
| czekanie na kolejne sprawdzenie sondy startowej | 0,9 s |

Sama migawka zajmuje ok. 1% przestoju. Najwięcej kosztuje start środowiska. Sondy Kubernetes sprawdzają kontener
co 1 s, więc gotowy kontener czeka na najbliższe sprawdzenie; stąd jedno powtórzenie z przestojem 3,5 s zamiast 4,7 s.

**warm.** B ma model po 0,41 s od awarii, a Service kieruje do niego ruch po ok. 1 s. Różnicę stanowią mechanizmy
Kubernetes: sonda gotowości B (co 1 s) i kube-proxy, który przepisuje reguły przekierowania ruchu najwyżej raz na
sekundę. W trzech powtórzeniach zmiana stanu starego A tuż przed gotowością B zajęła tę jedną synchronizację
kube-proxy, a reguły z B weszły dopiero przy następnej – stąd przestój 2,2 s.

**hot.** W 9 z 10 powtórzeń nie było ani jednego nieudanego żądania. Drugi kontener z modelem jest już w ruchu,
a Kubernetes tylko przestaje kierować żądania do usuniętego.

## Wyniki: równoważność

Dwa sprawdzenia, na dwóch różnych wyuczonych wersjach modelu: 431 629 rekordów zbioru testowego, **0 różnych decyzji,
wszystkie wyniki identyczne co do bitu** (największa różnica 0). Model po przeniesieniu przez FTP liczy dokładnie to
samo co kontener, który go wyuczył.
