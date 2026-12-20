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
