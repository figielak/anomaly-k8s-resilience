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
| Pomiar zużycia zasobów | metrics-server (`kubectl top`) |

Konfiguracja: `cluster/kind-3nodes.yaml`, uruchomienie: `cluster/create.sh`.

**Dlaczego kind:** cały klaster wielowęzłowy uruchamia się jednym poleceniem na dowolnym komputerze z Dockerem.
Dwa workery są potrzebne, żeby rozmieścić dwie kopie usługi na różnych węzłach i zasymulować awarię węzła.
Lokalny rejestr sprawia, że węzeł naprawdę pobiera obraz, więc czas pobierania można zmierzyć.

## Migawka usługi

W pierwszej wersji projektu migawką był **obraz kontenera wskazany przez digest** (np. `ad-service@sha256:132eaed…`),
zawierający kod usługi i model. Kubernetes odtwarzał z niego identyczny kontener.

Obecnie te dwie rzeczy są rozdzielone:

- **obraz kontenera** (nadal wskazywany przez digest, nigdy przez tag `:latest`) zawiera tylko środowisko:
  Pythona, biblioteki i kod,
- **migawka modelu** zawiera tylko wyuczony stan modelu i jest przechowywana na serwerze FTP w klastrze.

Opis migawki: [03-model.md](03-model.md), magazyn migawek: [05-magazyn-migawek.md](05-magazyn-migawek.md).

## Warianty wdrożenia

| Wariant | Repliki | Działanie po awarii |
|---|---|---|
| **cold** | 1 | usługa jest niedostępna, dopóki Kubernetes nie uruchomi nowego poda z migawki |
| **hot** | 2, na różnych węzłach | ruch od razu trafia do drugiej repliki, a nowy pod startuje w tle |
| **hot-prestop** | jak hot | pod przed zamknięciem czeka 5 s, aż przestanie do niego trafiać ruch (wariant do porównania) |

W wariancie hot obie repliki stoją za jednym Service i dzielą ruch (active-active). Reguła `podAntiAffinity`
nie pozwala umieścić obu replik na jednym węźle, więc awaria węzła nie wyłącza obu naraz.

Manifesty są w `deploy/` (Kustomize): wspólna baza i warianty w `deploy/overlays/`.
Parametry sond i limity zasobów są zapisane w manifeście `deploy/base/deployment.yaml`:

| Parametr | Wartość | Znaczenie |
|---|---|---|
| sonda startowa (`/readyz`) | co 1 s, do 30 porażek | pod ma 30 s na gotowość; do tego czasu pozostałe sondy nie działają |
| sonda readiness (`/readyz`) | co 1 s, 1 porażka | po pierwszej porażce pod przestaje dostawać ruch |
| sonda liveness (`/healthz`) | co 5 s, 3 porażki | po 3 kolejnych porażkach kontener jest restartowany |
| czas na zamknięcie przy restarcie z liveness | 5 s | zawieszony proces i tak nie zamknie się sam; przy zwykłym usunięciu poda 30 s |
| CPU: rezerwacja / limit | 0,25 / 1 rdzeń | przy limicie 0,25 rdzenia start trwał 5,0 s zamiast 1,2 s |
| pamięć: rezerwacja / limit | 128 / 256 MiB | szczytowe zużycie ok. 96 MiB; po przekroczeniu limitu proces zostaje zabity (OOMKilled) |

Ustawienia watchdoga aplikacji (co ile samotest modelu, progi alarmu złych danych) są w tym samym manifeście
jako zmienne środowiskowe. Ich znaczenie opisuje [04-usluga.md](04-usluga.md).

## Metoda pomiaru

**Prober** (`experiments/prober.py`) działa poza klastrem. Co 100 ms wysyła żądanie do usługi (timeout 500 ms)
i zapisuje wynik do pliku CSV: czas, kod odpowiedzi, opóźnienie i nazwę poda, który odpowiedział.
Wysyła poprawny rekord NSL-KDD, więc odpowiedź 200 oznacza, że zadziałał model, a nie tylko serwer HTTP.
Zawieszony model jest więc w pomiarze widoczny jako przestój.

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

Wyniki dotyczą atrapy. Usługa z modelem staje się gotowa ok. 1 s po starcie procesu, więc przestój cold
zostanie zmierzony ponownie.
