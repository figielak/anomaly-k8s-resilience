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
