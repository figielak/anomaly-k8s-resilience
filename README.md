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
| `model/` | trening autoenkodera, eksport ONNX |
| `service/` | usługa FastAPI z modelem i watchdogami, Dockerfile |
| `deploy/` | manifesty Kubernetes (Kustomize): warianty `cold` i `hot` |
| `experiments/` | prober, watcher, symulator ruchu, skrypty awarii |
| `results/` | surowe pomiary, dane przetworzone, wykresy |
| `analysis/` | liczenie metryk i generowanie wykresów |
| `report/` | raport w LaTeX |
| `docs/adr/` | decyzje architektoniczne („dlaczego X”) |

## Szybki start

*W przygotowaniu (`make cluster && make deploy-hot && make experiment ...`).*

## Demo: ręczny eksperyment F1 (usunięcie poda)

**Cel:** zmierzyć, jak długo usługa jest niedostępna, gdy Kubernetes musi zastąpić usunięty pod.
Porównujemy dwa warianty: **cold** (1 replika, czyli zimny start z migawki) i **hot** (2 repliki za jednym Service).
Prober przez 60 s co 100 ms wysyła żądania do usługi. Po około 10 s ręcznie usuwamy pod.

> Ręczne przebiegi służą do obserwacji i zrozumienia procesu, dlatego zapisujemy je **poza** `results/raw/`
> (tutaj: `/tmp/f1-manual/`). Dane do raportu pochodzą z powtarzalnego runnera
> (`python experiments/run_experiment.py --variant cold --n 5`), który zapisuje też `meta.json`
> z dokładnym czasem wstrzyknięcia awarii.

### Przygotowanie

```bash
kubectl get nodes                                  # 3 węzły w stanie Ready
kubectl apply -k deploy/overlays/cold              # albo: deploy/overlays/hot
kubectl rollout status deploy/ad-service
curl -s -X POST localhost:8080/predict -d '{}'     # usługa odpowiada, można mierzyć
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
  kubectl delete pod $(kubectl get pods -l app=ad-service -o name | head -1) --wait=false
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
- **hot:** ruch od razu przechodzi na drugą replikę. Kolumna `pod` w CSV pokazuje przełączenie.
  Przestój jest bliski zeru, choć nowy pod tworzy się tak samo jak w cold. Mogą wystąpić **pojedyncze błędy**,
  wynikające z wyścigu: pod jest już zamykany, a jeszcze nie zniknął z EndpointSlice.
  Możliwe rozwiązanie (`preStop: sleep 5`) badamy jako parametr w kolejnej części.
