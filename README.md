# anomaly-k8s-resilience

**Analiza i opracowanie mechanizmów automatyzacji wdrażania, skalowania i odtwarzania usług detekcji anomalii w sieciach komputerowych**
Projekt z przedmiotu *Projektowanie systemów i sieci komputerowych*, Politechnika Rzeszowska.

## Po co

Usługa detekcji anomalii (IDS oparty na uczeniu maszynowym, tu: autoenkoder) chroni sieć tylko wtedy, gdy działa,
a jej wartością jest wyuczony model. Kubernetes potrafi sam odtworzyć kontener, ale nie odtwarza tego, czego model
się nauczył. W projekcie opracowujemy i mierzymy mechanizm przenoszenia wyuczonego modelu PyTorch (**migawki**)
z kontenera A do kontenera B z gotowym środowiskiem, bez ponownego uczenia, zautomatyzowany przez Kubernetes,
watchdogi i CI/CD. Porównujemy go z ponownym uczeniem, zimnym startem i gorącą kopią.

## Pytania badawcze

- **RQ1:** Ile kosztuje odtworzenie usługi z ponownym uczeniem w porównaniu z przeniesieniem migawki modelu?
- **RQ2:** Z jakich etapów składa się przeniesienie modelu do drugiego kontenera i który dominuje (cold, warm, hot)?
- **RQ3:** Ile kosztuje utrzymywanie gotowości (pusty kontener B, kontener B z modelem) i kiedy to się opłaca?
- **RQ4:** Które awarie wykrywa który watchdog (także uszkodzoną migawkę i niezgodną wersję środowiska)
  i których awarii przeniesienie ani restart nie naprawia?

## Struktura

| Katalog | Zawartość |
|---|---|
| `cluster/` | konfiguracja klastra kind (1 control plane + 2 workery) |
| `data/` | pobieranie i przygotowanie zbioru CIC-IoT2023, statystyki |
| `model/` | trening autoenkodera (PyTorch), migawka modelu, przesyłanie migawki przez FTP |
| `model-store/` | serwer FTP z migawkami (obraz) |
| `service/` | usługa FastAPI z modelem i watchdogami (poprzednia wersja, ONNX; do przebudowy) |
| `deploy/` | manifesty Kubernetes (Kustomize): `model-store/`; warianty usługi `cold`, `hot`, `hot-prestop` (poprzednia wersja) |
| `experiments/` | prober, watcher, symulator ruchu, skrypty awarii |
| `results/` | surowe pomiary, dane przetworzone, wykresy |
| `analysis/` | liczenie metryk i generowanie wykresów |
| `report/` | raport w LaTeX |
| `docs/` | dokumentacja: środowisko, zbiór danych, model i migawka, usługa, magazyn migawek, źródła |
| `archive/` | poprzedni model (NSL-KDD, ONNX) |

## Stan projektu

| Element | Stan |
|---|---|
| Klaster kind (1 control plane + 2 workery), lokalny rejestr, metrics-server | działa |
| Zbiór CIC-IoT2023: fragment 2,16 mln rekordów, 39 cech, podział 80/20 | `data/stats.json` |
| Model: autoenkoder PyTorch uczony na ruchu normalnym | ROC-AUC 0,994, uczenie 1,6 s |
| Migawka modelu: wagi + skalowanie + próg + rekordy kontrolne + sumy SHA-256 | `ae-v1`, 146 KB, wczytanie 3,6 ms |
| Magazyn migawek: serwer FTP w klastrze, przesył między podami na różnych węzłach | publikacja 37 ms, pobranie 14 ms |
| Usługa z wczytywaniem migawki, strategie zero/cold/warm/hot, failover-controller | kolejne etapy |
| Eksperymenty awarii, CI/CD, wykresy, raport | kolejne etapy |

## Szybki start

Z katalogu głównego repozytorium (wymagane: Docker, kind, kubectl, uv).

```bash
uv venv --python 3.12 .venv && source .venv/bin/activate
uv pip install -r data/requirements.txt
uv pip install -r model/requirements.txt --index-strategy unsafe-best-match

./data/download.sh && python data/prepare.py     # fragment CIC-IoT2023 → data/ciciot2023/, data/stats.json
python -m model.train                           # migawka → model/snapshots/ae-v1/
pytest model/tests -q                           # migawka, weryfikacja, przesył FTP

make cluster                                    # klaster kind + rejestr localhost:5001 + metrics-server
make ftp-image ftp                              # serwer FTP z migawkami (obraz przypięty po digeście)
make ftp-e2e                                    # publikacja na jednym węźle, pobranie na drugim
```

## Poprzednia wersja (NSL-KDD, ONNX)

Poniższe demo dotyczy pierwszej wersji projektu, w której migawką był obraz kontenera z modelem.
Wyniki tych pomiarów zostają jako punkt odniesienia: odtworzenie samego kontenera bez stanu.

### Demo: ręczny eksperyment F1 (usunięcie poda)

**Cel:** zmierzyć, jak długo usługa jest niedostępna, gdy Kubernetes musi zastąpić usunięty pod.
Porównujemy dwa warianty: **cold** (1 replika, czyli zimny start z migawki) i **hot** (2 repliki za jednym Service).
Prober przez 60 s co 100 ms wysyła do usługi poprawny rekord NSL-KDD (`service/app/canary.json`),
więc mierzy dostępność modelu, a nie samego serwera HTTP. Po około 10 s ręcznie usuwamy pod.

> Ręczne przebiegi służą do obserwacji i zrozumienia procesu, dlatego zapisujemy je **poza** `results/raw/`
> (tutaj: `/tmp/f1-manual/`). Dane do raportu pochodzą z powtarzalnego runnera
> (`python experiments/run_experiment.py --variant cold --n 5`), który zapisuje też `meta.json`
> z dokładnym czasem wstrzyknięcia awarii.

#### Przygotowanie

```bash
kubectl get nodes                                  # 3 węzły w stanie Ready
kubectl apply -k deploy/overlays/cold              # albo: deploy/overlays/hot
kubectl rollout status deploy/ad-service
curl -s -X POST localhost:8080/predict -H 'Content-Type: application/json' \
     -d @service/app/canary.json                   # usługa odpowiada, można mierzyć
```

#### Przebieg jednego powtórzenia (3 terminale)

##### Terminal 1: obserwacja podów

```bash
kubectl get pods -l app=ad-service -o wide -w
```

##### Terminal 2: prober (60 s)

```bash
python experiments/prober.py --duration 60 --out /tmp/f1-manual/cold_r01.csv
```

##### Terminal 3: wstrzyknięcie awarii, około 10 s po starcie probera

- wariant **cold** (usuwamy jedyny pod):

  ```bash
  kubectl delete pod -l app=ad-service --wait=false
  ```

- wariant **hot** (usuwamy **dokładnie jeden** z dwóch podów; selektor `-l` usunąłby oba):

  ```bash
  kubectl delete $(kubectl get pods -l app=ad-service -o name | head -1) --wait=false
  ```

`--wait=false` sprawia, że `kubectl` nie czeka na zakończenie poda i od razu oddaje terminal.

Przed kolejnym powtórzeniem poczekaj, aż wszystkie pody będą `Running` i `1/1` (w hot: oba, na różnych węzłach).
Każdy wariant powtarzamy 3–5 razy. Zmiana wariantu: `kubectl apply -k deploy/overlays/hot`.

#### Wynik

```bash
python analysis/metrics.py /tmp/f1-manual/cold_r*.csv
python analysis/metrics.py /tmp/f1-manual/hot_r*.csv
```

Dla każdego powtórzenia skrypt liczy przestój (najdłuższe okno ciągłych błędów) i liczbę nieudanych żądań.

#### Co widać podczas demo

- **cold:** terminal 1 pokazuje kolejne etapy odtwarzania: stary pod przechodzi w `Terminating`,
  a nowy w `Pending`, `ContainerCreating`, `Running 0/1` i `Running 1/1`. Usługa jest niedostępna do momentu,
  w którym nowy pod przejdzie readiness (`/readyz` po załadowaniu modelu). Przestój wynosi kilka sekund.
  Na początku startu w `kubectl describe pod` widać zdarzenie `Startup probe failed: connection refused`:
  to normalne, serwer jeszcze nie nasłuchuje.
- **hot:** ruch od razu przechodzi na drugą replikę. Kolumna `pod` w CSV pokazuje przełączenie.
  Przestój jest bliski zeru, choć nowy pod tworzy się tak samo jak w cold. Teoretycznie mogą wystąpić
  **pojedyncze błędy** z wyścigu: pod jest już zamykany, a jeszcze nie zniknął z EndpointSlice.
  W dotychczasowych pomiarach (sam prober) nie wystąpiły. Wariant `hot-prestop` (`preStop: sleep 5`)
  służy do sprawdzenia tego pod większym obciążeniem.
