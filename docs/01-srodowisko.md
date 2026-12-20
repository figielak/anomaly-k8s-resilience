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
Dwa workery są potrzebne, żeby rozmieścić dwie kopie usługi na różnych węzłach, tak żeby awaria jednego węzła nie zabrała obu.
Lokalny rejestr sprawia, że węzeł naprawdę pobiera obraz, więc czas pobierania można zmierzyć.

## Migawka usługi

W pierwszej wersji projektu migawką był **obraz kontenera wskazany przez digest** (np. `ad-service@sha256:132eaed…`),
zawierający kod usługi i model. Kubernetes odtwarzał z niego identyczny kontener.

Obecnie te dwie rzeczy są rozdzielone:

- **obraz kontenera** (nadal wskazywany przez digest, nigdy przez tag `:latest`) zawiera tylko środowisko:
  Pythona, biblioteki i kod,
- **migawka modelu** zawiera tylko wyuczony stan modelu i jest przechowywana na serwerze FTP w klastrze.

Opis migawki: [03-model.md](03-model.md), magazyn migawek: [05-magazyn-migawek.md](05-magazyn-migawek.md).

## Wdrożenie usługi

Manifesty są w `deploy/base/` (Kustomize). Oba kontenery używają tego samego obrazu środowiska, przypiętego
po digeście, a różnią się tylko zmiennymi środowiskowymi:

| Deployment | Rola | Konto FTP | Działanie |
|---|---|---|---|
| `ad-a` | A | `publisher` (może zapisywać) | uczy model, publikuje migawkę, serwuje ją |
| `ad-b` | B | `reader` (tylko odczyt) | czeka bez modelu; po `POST /admin/load-model` pobiera migawkę i wchodzi do ruchu |

Oba stoją za jednym Service `ad` (NodePort 30080). Service wybiera oba pody, ale ruch dostaje tylko pod gotowy
(sonda readiness), więc pusty B nigdy nie dostaje żądań. Reguła `podAntiAffinity` nie pozwala umieścić A i B
na jednym węźle, więc awaria węzła nie wyłącza obu naraz.

| Parametr | Wartość | Znaczenie |
|---|---|---|
| sonda startowa (`/healthz`) | co 1 s, do 30 porażek | proces ma 30 s na uruchomienie serwera; `/healthz`, bo kontener uczący się albo czekający na model jest sprawny |
| sonda readiness (`/readyz`) | co 1 s, 1 porażka | po pierwszej porażce pod przestaje dostawać ruch |
| sonda liveness (`/healthz`) | co 5 s, 3 porażki | po 3 kolejnych porażkach kontener jest restartowany |
| czas na zamknięcie przy restarcie z liveness | 5 s | zawieszony proces i tak nie zamknie się sam; przy zwykłym usunięciu poda 30 s |
| A: CPU rezerwacja / limit | 0,5 / 2 rdzenie | 2 wątki PyTorch przy uczeniu |
| A: pamięć rezerwacja / limit | 768 MiB / 2 GiB | szczyt w trakcie uczenia ok. 1,3 GiB |
| B: CPU rezerwacja / limit | 0,25 / 2 rdzenie | |
| B: pamięć rezerwacja / limit | 256 / 512 MiB | B z modelem zajmuje ok. 255 MiB; po przekroczeniu limitu proces zostaje zabity (OOMKilled) |

Tabela opisuje wdrożenie podstawowe, w którym A uczy model. W strategiach cold, warm i hot A nie uczy, tylko wczytuje
migawkę, więc dostaje takie same zasoby jak B (CPU 0,25 / 2 rdzenie, pamięć 256 / 512 MiB). Dzięki temu koszt A i B
można porównać, a awaria braku pamięci działa w A tak samo we wszystkich trzech strategiach ([06-strategie.md](06-strategie.md)).

Ustawienia watchdoga aplikacji (co ile samotest modelu, progi alarmu złych danych) są w tych samych manifestach
jako zmienne środowiskowe. Ich znaczenie opisuje [04-usluga.md](04-usluga.md).

Pierwszy przebieg w klastrze: A (na `ad-worker2`) był gotowy 12,2 s po starcie procesu, z czego 8,0 s zajęło
uczenie z wczytaniem danych, i opublikował wersję `ae-v2` w 8 ms. B (na `ad-worker`) wczytał ją w 170 ms.
Obie kopie zwracają dla tego samego rekordu identyczny wynik i tę samą wersję modelu.

## Metoda pomiaru

**Prober** (`experiments/prober.py`) działa poza klastrem. Co 100 ms wysyła żądanie do usługi (timeout 500 ms)
i zapisuje wynik do pliku CSV: czas, kod odpowiedzi, opóźnienie i nazwę poda, który odpowiedział.
Wysyła poprawny rekord ruchu normalnego z CIC-IoT2023 (`experiments/record_benign.json`), więc odpowiedź 200 oznacza, że zadziałał model, a nie tylko serwer HTTP.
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

Wyniki dotyczą atrapy i zostają jako punkt odniesienia: odtworzenie samego kontenera, bez stanu modelu.
Obecna usługa ma środowisko z PyTorch (start ok. 2,7 s) i model, który trzeba wyuczyć albo pobrać. Przestoje
wszystkich strategii odtwarzania zmierzono na niej ponownie: usunięcie poda w [07-pomiary.md](07-pomiary.md),
pozostałe awarie w [08-awarie.md](08-awarie.md).
