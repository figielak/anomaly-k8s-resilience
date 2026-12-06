# Środowisko badawcze

## Klaster

Usługa działa w lokalnym klastrze Kubernetes uruchomionym narzędziem **kind** (Kubernetes in Docker) [kind].
Każdy węzeł klastra to kontener Dockera.

| Element | Konfiguracja |
|---|---|
| Węzły | 1 control-plane + 2 workery |
| Wersja Kubernetes | v1.37.0 |
| Rejestr obrazów | lokalny, `localhost:5001` |
| Dostęp do usługi | Service typu NodePort (port 30080) → `http://localhost:8080` na komputerze |
| Dane | katalog `data/` udostępniony węzłom jako `/data` |

Konfiguracja: `cluster/kind-3nodes.yaml`, uruchomienie: `cluster/create.sh`.

**Dlaczego kind:** cały klaster wielowęzłowy uruchamia się jednym poleceniem na dowolnym komputerze z Dockerem.
Dwa workery są potrzebne, żeby rozmieścić dwie kopie usługi na różnych węzłach i zasymulować awarię węzła.
Lokalny rejestr sprawia, że węzeł naprawdę pobiera obraz, więc czas pobierania można zmierzyć.

## Migawka usługi

Odpowiednikiem migawki (obrazu .ISO), z której odtwarza się usługę, jest **obraz kontenera wskazany przez digest**,
np. `localhost:5001/ad-service@sha256:6ac9…`. Digest to skrót zawartości obrazu, więc jednoznacznie
identyfikuje dokładnie jeden obraz. Tag (np. `:latest`) można przenieść na inny obraz, dlatego w manifestach
go nie używamy. Po awarii Kubernetes tworzy nowy kontener z tego samego, identycznego obrazu.

## Warianty wdrożenia

| Wariant | Repliki | Działanie po awarii |
|---|---|---|
| **cold** | 1 | usługa jest niedostępna, dopóki Kubernetes nie uruchomi nowego poda z migawki |
| **hot** | 2, na różnych węzłach | ruch od razu trafia do drugiej repliki, a nowy pod startuje w tle |

W wariancie hot obie repliki stoją za jednym Service i dzielą ruch (active-active). Reguła `podAntiAffinity`
nie pozwala umieścić obu replik na jednym węźle, więc awaria węzła nie wyłącza obu naraz.

Manifesty są w `deploy/` (Kustomize): wspólna baza i dwa warianty w `deploy/overlays/cold` i `deploy/overlays/hot`.
Parametry sond i limity zasobów są zapisane w manifeście `deploy/base/deployment.yaml`:

| Parametr | Wartość | Znaczenie |
|---|---|---|
| sonda readiness (`/readyz`) | co 1 s, 1 porażka | po pierwszej porażce pod przestaje dostawać ruch |
| sonda liveness (`/healthz`) | co 5 s, 3 porażki | po 3 kolejnych porażkach kontener jest restartowany |
| limit pamięci | 256 MiB | po przekroczeniu proces zostaje zabity (OOMKilled) |
| limit CPU | 250m (0,25 rdzenia) | |

## Metoda pomiaru

**Prober** (`experiments/prober.py`) działa poza klastrem. Co 100 ms wysyła żądanie do usługi (timeout 500 ms)
i zapisuje wynik do pliku CSV: czas, kod odpowiedzi, opóźnienie i nazwę poda, który odpowiedział.

**Przestój** to najdłuższy ciąg nieudanych żądań, liczony od pierwszego błędu do pierwszej poprawnej odpowiedzi.
Dokładność pomiaru wynosi około 0,1 s.

Prober łączy się z usługą przez NodePort, tak jak zwykły klient. Ruch przechodzi więc przez Service
i trafia do dowolnej gotowej repliki. Polecenie `kubectl port-forward` łączy się z jednym, konkretnym podem
i nie przełącza się na drugą replikę, co zafałszowałoby pomiar wariantu hot.

## Pierwszy pomiar: usunięcie poda

Pomiar wykonano na uproszczonej usłudze (atrapie), która zamiast ładować model czeka 3 s przy starcie.
Pod usuwano poleceniem `kubectl delete pod` w 10. sekundzie 60-sekundowego pomiaru. Obraz był już pobrany na węzłach.

| Wariant | Powtórzenia | Przestój [s] | Nieudane żądania |
|---|---|---|---|
| cold | 5 | 7,6 ± 0,3 | 18–22 na przebieg |
| hot | 6 | 0 | 0 |

Źródło: `results/raw/F1_*_cache_r*.csv`, `python analysis/metrics.py`.

- **cold:** przestój obejmuje usunięcie starego poda, utworzenie nowego, przydzielenie go do węzła, start kontenera,
  3 s startu aplikacji i pierwszą udaną sondę readiness.
- **hot:** druga replika przejęła cały ruch od razu. Odtworzenie usuniętego poda przywraca zapas, a nie dostępność.

Wyniki dotyczą atrapy. Po podmianie jej na usługę z modelem czas startu się zmieni.
