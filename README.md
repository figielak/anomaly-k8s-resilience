# anomaly-k8s-resilience

**Analiza i opracowanie mechanizmów automatyzacji wdrażania, skalowania i odtwarzania usług detekcji anomalii w sieciach komputerowych**
Projekt z przedmiotu *Projektowanie systemów i sieci komputerowych*, Politechnika Rzeszowska.

## Po co

Usługa detekcji anomalii (IDS oparty na uczeniu maszynowym, tu: autoenkoder) chroni sieć tylko wtedy, gdy działa.
Każda chwila jej niedostępności to okno, w którym atak przechodzi niezauważony. Ręczne wdrażanie i odtwarzanie
jest wolne i niepowtarzalne. W projekcie budujemy zautomatyzowany mechanizm wdrażania (CI/CD) i odtwarzania
(Kubernetes, odtworzenie z niezmiennej „migawki”, czyli obrazu kontenera przypiętego po digeście) z wielowarstwowymi
watchdogami. Następnie mierzymy, z jakich etapów składa się odtworzenie po różnych awariach, ile trwa
i czy utrzymywanie gorącej kopii usługi jest warte swojego kosztu.

## Pytania badawcze

- **RQ1:** Z jakich etapów składa się automatyczne odtworzenie usługi po awarii i który dominuje?
- **RQ2:** O ile gorąca kopia skraca przestój względem zimnego startu z migawki i ile kosztuje (CPU/RAM)?
- **RQ3:** Który mechanizm (watchdog) wykrywa który typ awarii, w jakim czasie, i których awarii restart NIE naprawia?

## Struktura

| Katalog | Zawartość |
|---|---|
| `cluster/` | konfiguracja klastra kind (1 control plane + 2 workery) |
| `model/` | trening autoenkodera (PyTorch) i migawka modelu |
| `service/` | usługa FastAPI z modelem i watchdogami, Dockerfile |
| `deploy/` | manifesty Kubernetes (Kustomize): warianty `cold`, `hot`, `hot-prestop` |
| `experiments/` | prober, watcher, symulator ruchu, skrypty awarii |
| `results/` | surowe pomiary, dane przetworzone, wykresy |
| `analysis/` | liczenie metryk i generowanie wykresów |
| `report/` | raport w LaTeX |
| `docs/` | dokumentacja: środowisko, zbiór danych, model, usługa, źródła |

## Stan projektu

| Element | Stan |
|---|---|
| Klaster kind (1 control plane + 2 workery), lokalny rejestr, metrics-server | działa |
| Model: autoenkoder trenowany na ruchu normalnym NSL-KDD, eksport ONNX | ROC-AUC 0,966 na KDDTest+ |
| Usługa: `/predict`, `/batch`, walidacja danych, watchdog aplikacji, endpointy awarii | działa w klastrze, 23 testy |
| Migawka: obraz z modelem przypięty po digeście | `ad-service@sha256:132eaed…`, 104 MB |
| Pomiar: prober (co 100 ms, przez NodePort), runner eksperymentu F1 | działa |
| Symulator ruchu, watcher zdarzeń, skrypty awarii F1–F6, pełne serie pomiarów | w toku |
| CI/CD (GitHub Actions), `Makefile`, wykresy, raport | kolejne etapy |

Opis usługi i watchdogów: [docs/04-usluga.md](docs/04-usluga.md).

## Szybki start

Do czasu dodania `Makefile` kroki wykonuje się ręcznie, z katalogu głównego repozytorium
(wymagane: Docker, kind, kubectl, Python 3.11+).

```bash
./data/download_nslkdd.sh                                  # NSL-KDD do data/ (montowane w klastrze jako /data)
./cluster/create.sh                                 # klaster kind + rejestr localhost:5001 + metrics-server

# migawka: obraz z modelem, tag = commit
IMG=localhost:5001/ad-service:$(git rev-parse --short HEAD)
docker build -f service/Dockerfile -t $IMG .
docker push $IMG                                    # wypisuje digest; jest przypięty w deploy/base/kustomization.yaml

kubectl apply -k deploy/overlays/cold               # albo: hot, hot-prestop
kubectl rollout status deploy/ad-service
curl -s -X POST localhost:8080/predict -H 'Content-Type: application/json' -d @service/app/canary.json
```

Wdrażany jest zawsze obraz o digeście zapisanym w `deploy/base/kustomization.yaml`, a nie ostatnio zbudowany.
Testy usługi: `pip install -r service/requirements-dev.txt && pytest service/tests`.

## Demo: ręczny eksperyment F1 (usunięcie poda)

**Cel:** zmierzyć, jak długo usługa jest niedostępna, gdy Kubernetes musi zastąpić usunięty pod.
Porównujemy dwa warianty: **cold** (1 replika, czyli zimny start z migawki) i **hot** (2 repliki za jednym Service).
Prober przez 60 s co 100 ms wysyła do usługi poprawny rekord NSL-KDD (`service/app/canary.json`),
więc mierzy dostępność modelu, a nie samego serwera HTTP. Po około 10 s ręcznie usuwamy pod.

> Ręczne przebiegi służą do obserwacji i zrozumienia procesu, dlatego zapisujemy je **poza** `results/raw/`
> (tutaj: `/tmp/f1-manual/`). Dane do raportu pochodzą z powtarzalnego runnera
> (`python experiments/run_experiment.py --variant cold --n 5`), który zapisuje też `meta.json`
> z dokładnym czasem wstrzyknięcia awarii.

### Przygotowanie

```bash
kubectl get nodes                                  # 3 węzły w stanie Ready
kubectl apply -k deploy/overlays/cold              # albo: deploy/overlays/hot
kubectl rollout status deploy/ad-service
curl -s -X POST localhost:8080/predict -H 'Content-Type: application/json' \
     -d @service/app/canary.json                   # usługa odpowiada, można mierzyć
```

### Przebieg jednego powtórzenia (3 terminale)

#### Terminal 1: obserwacja podów

```bash
kubectl get pods -l app=ad-service -o wide -w
```

#### Terminal 2: prober (60 s)

```bash
python experiments/prober.py --duration 60 --out /tmp/f1-manual/cold_r01.csv
```

#### Terminal 3: wstrzyknięcie awarii, około 10 s po starcie probera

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

### Wynik

```bash
python analysis/metrics.py /tmp/f1-manual/cold_r*.csv
python analysis/metrics.py /tmp/f1-manual/hot_r*.csv
```

Dla każdego powtórzenia skrypt liczy przestój (najdłuższe okno ciągłych błędów) i liczbę nieudanych żądań.

### Co widać podczas demo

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
