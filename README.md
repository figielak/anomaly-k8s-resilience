# anomaly-k8s-resilience

**Analiza i opracowanie mechanizmów automatyzacji wdrażania, skalowania i odtwarzania usług detekcji anomalii w sieciach komputerowych**
Projekt z przedmiotu *Projektowanie systemów i sieci komputerowych*, Politechnika Rzeszowska.

## Po co

Usługa detekcji anomalii (IDS oparty na uczeniu maszynowym, tu: autoenkoder) chroni sieć tylko wtedy, gdy działa,
a jej wartością jest wyuczony model. Kubernetes potrafi sam odtworzyć kontener, ale nie odtwarza tego, czego model
się nauczył. W projekcie opracowujemy i mierzymy mechanizm przenoszenia wyuczonego modelu PyTorch (**migawki**)
z kontenera A do kontenera B z gotowym środowiskiem, bez ponownego uczenia, zautomatyzowany przez Kubernetes
i watchdogi. Porównujemy go z ponownym uczeniem, zimnym startem i gorącą kopią.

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
| `service/` | usługa FastAPI: wczytanie migawki z FTP, trening w kontenerze A, watchdogi |
| `controller/` | failover-controller: watchdog, który po awarii A każe B wczytać migawkę (obraz, RBAC) |
| `deploy/` | manifesty Kubernetes (Kustomize): `model-store/`, część wspólna usługi, strategie `overlays/{zero,cold,warm,hot}` |
| `experiments/` | prober, watcher, symulator ruchu, skrypty awarii |
| `results/` | surowe pomiary, dane przetworzone, wykresy |
| `analysis/` | liczenie metryk i generowanie wykresów |
| `report/` | raport w LaTeX |
| `docs/` | dokumentacja: środowisko, zbiór danych, model i migawka, usługa, magazyn migawek, strategie, pomiary, awarie, przenoszenie modelu, źródła |

## Stan projektu

| Element | Stan |
|---|---|
| Klaster kind (1 control plane + 2 workery), lokalny rejestr, metrics-server | działa |
| Zbiór CIC-IoT2023: fragment 2,16 mln rekordów, 39 cech, podział 80/20 | `data/stats.json` |
| Model: autoenkoder PyTorch uczony na ruchu normalnym | ROC-AUC 0,994, uczenie 1,6 s |
| Migawka modelu: wagi + skalowanie + próg + rekordy kontrolne + sumy SHA-256 | `ae-v1`, 146 KB, wczytanie 3,6 ms |
| Magazyn migawek: serwer FTP w klastrze, przesył między podami na różnych węzłach | publikacja 37 ms, pobranie 14 ms |
| Obraz środowiska `ad-env` (Python 3.12 + PyTorch CPU + kod, bez wag) | 414 MB, start pustego kontenera 2,7 s |
| Usługa: A uczy i publikuje migawkę, B wczytuje ją na polecenie bez restartu | A gotowy po 12 s, B wczytuje model w 170 ms |
| Strategie zero/cold/warm/hot, failover-controller | wdrażane jednym poleceniem |
| Usunięcie poda A, mediany (n = 5/10/11/10) | zero 13,7 s, cold 4,75 s, warm 1,0 s, hot 0 s |
| Równoważność A i B na 431 629 rekordach | 0 różnych decyzji, wyniki identyczne co do bitu |
| Brak pamięci (F3), mediany cold/warm/hot | 4,0 s, 2,8 s, 0,25 s; zawsze `OOMKilled` |
| Zawieszenie procesu (F4), mediany cold/warm/hot | 21,1 s, 4,0 s, 0,6 s; restart przez sondę liveness |
| Uszkodzona migawka (F-SHA) | zawsze odrzucona przez SHA-256, wczytana poprzednia wersja |
| Błędne dane (F5) | 422 i alarm, bez restartu i bez przełączenia, 0 nieudanych poprawnych żądań |
| Niezgodna wersja (F-VER) | zawsze odrzucona przez porównanie wersji, wczytana poprzednia |
| Niedostępny magazyn FTP (F-FTP), warm | 34,3 s: B ponawia pobieranie, wraca po powrocie FTP |
| Awaria węzła (F6), warm | 45,6 s, z czego ~44 s to wykrycie awarii węzła przez Kubernetes |
| Przeniesienie modelu A → B krok po kroku (warm) | model w B po 0,40 s, ruch wraca po ok. 1,2 s; 10 warunków zgodności |
| Poziomy przenoszenia: obraz / uczenie / migawka / zrzut procesu | 414 MB / dane 389 MB / **146 KB** / ok. 169 MiB (szacunek CRIU) |
| Koszt gotowości (pamięć procesu) | pusty B 243 MiB, B z modelem 258 MiB: warm 501 MiB, czyli ok. 97% hot (516 MiB) |
| Raport | wstęp, procedura przeniesienia, rozmiary i koszt gotowości; pozostałe rozdziały w toku |
| Wykresy | w toku |

## Szybki start

Z katalogu głównego repozytorium (wymagane: Docker, kind, kubectl, uv).
Do raportu: TeX Live z pakietami szablonu WEiI; na Fedorze oprócz podstawowej instalacji potrzebne są
`texlive-times`, `texlive-courier` i `sudo dnf install 'tex(enumitem.sty)' 'tex(listingsutf8.sty)' 'tex(tocloft.sty)'
'tex(chngcntr.sty)' 'tex(nowidow.sty)' 'tex(scalerel.sty)' 'tex(multirow.sty)'`.

```bash
uv venv --python 3.12 .venv && source .venv/bin/activate
uv pip install -r data/requirements.txt
uv pip install -r service/requirements-dev.txt --index-strategy unsafe-best-match

./data/download.sh && python data/prepare.py     # fragment CIC-IoT2023 → data/ciciot2023/, data/stats.json
python -m model.train                           # migawka → model/snapshots/ae-v1/
pytest model/tests service/tests controller/tests experiments/tests -q

make cluster                                    # klaster kind + rejestr localhost:5001 + metrics-server
make ftp-image ftp                              # serwer FTP z migawkami (obraz przypięty po digeście)
make ftp-e2e                                    # publikacja na jednym węźle, pobranie na drugim
make env-image                                  # obraz środowiska (bez wag) → rejestr, digest → deploy/base
make env-size env-smoke                         # rozmiar obrazu z klastra; start pustego kontenera B
make controller-image                          # obraz failover-controllera → rejestr, digest → controller/
make train                                      # A uczy się w klastrze i publikuje migawkę na FTP (strategia zero)
make deploy-warm                                # A z migawką, pusty B, failover-controller (też: zero, cold, hot)
make status                                     # pody, kto jest w Service, zdarzenia controllera
make verify                                     # cały zbiór testowy przez A i B: identyczne decyzje?
make experiment STRATEGY=warm FAULT=F1 N=10     # seria awarii → results/raw/
make stages FAULT=F1                            # przestój i jego etapy, mediany dla strategii (też F3, F4, F-SHA, F5…)
make report                                     # raport LaTeX → report/main.pdf (szablon WEiI)
curl -s -X POST localhost:8080/predict -H 'Content-Type: application/json' -d @experiments/record_benign.json
```
