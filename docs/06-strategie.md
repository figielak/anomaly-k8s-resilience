# Strategie odtworzenia i failover-controller

Usługę można przygotować na awarię na cztery sposoby. Różnią się tym, ile kosztuje gotowość (ile kontenerów
działa przed awarią) i jak szybko usługa wraca po awarii. Wszystkie korzystają z tego samego obrazu środowiska
i tych samych sond; różnią je tylko zmienne środowiskowe i liczba kontenerów.

| Strategia | Przed awarią | Po awarii kontenera A | Koszt gotowości |
|---|---|---|---|
| **zero** | A z modelem wyuczonym przy starcie | Kubernetes tworzy nowy A, który **uczy model od nowa** | 1 kontener |
| **cold** | A z modelem pobranym z FTP | Kubernetes tworzy nowy A, który **pobiera migawkę** przy starcie | 1 kontener |
| **warm** | A z modelem + **pusty B** (środowisko bez modelu, poza ruchem) | failover-controller każe B pobrać migawkę; B wchodzi do ruchu | 1 kontener + pusty kontener |
| **hot** | A i B, oba z modelem i oba w ruchu | Service przestaje wysyłać ruch do A; B obsługuje wszystko | 2 pełne kontenery |

W każdej strategii o tym, który kontener dostaje ruch, decyduje wyłącznie sonda readiness (`/readyz`):
Service `ad` kieruje żądania tylko do podów gotowych. Kontener bez załadowanego i sprawdzonego modelu nigdy nie jest
gotowy, więc nie da się „przełączyć” ruchu na kontener, który nie umie go obsłużyć.

## Jak to jest zbudowane

Manifesty Kubernetes są złożone z części wspólnej i nakładek (kustomize):

```
deploy/base/                      A (uczy), B (pusty), Service "ad" – część wspólna
deploy/components/no-b/           usuwa B (zero, cold)
deploy/components/a-from-snapshot A pobiera migawkę zamiast uczyć (cold, warm, hot)
deploy/overlays/zero|cold|warm|hot  złożenie części dla każdej strategii
controller/                       failover-controller (tylko warm)
```

Dzięki temu parametry wspólne (sondy, limity pamięci, liczba wątków PyTorch) są w jednym miejscu i są takie same
we wszystkich strategiach, więc wyniki można porównywać.

Dlaczego A w strategiach cold, warm i hot nie uczy modelu: każdy restart A publikowałby nową wersję migawki i trwał
dłużej, a kolejne powtórzenia eksperymentu nie zaczynałyby się od tego samego stanu. Migawkę tworzy raz
`make train` (to jest właśnie strategia zero). A w tych strategiach loguje się do FTP kontem tylko do odczytu.

### Dwa węzły i aktualizacje

A i B nigdy nie stoją na tym samym węźle (`podAntiAffinity`), żeby awaria jednego węzła nie zabrała obu kopii.
Klaster ma dwa węzły robocze, więc gdy A i B działają, nie ma wolnego węzła na dodatkowy pod. Domyślna aktualizacja
Kubernetes najpierw uruchamia nowy pod, a dopiero potem usuwa stary – tu nowy pod czekałby bez końca. Dlatego
Deploymenty mają `maxSurge: 0, maxUnavailable: 1`: najpierw znika stary pod, potem powstaje nowy. Z tego samego powodu
po usunięciu A (strategie warm i hot) nowy A czeka, aż stary pod całkiem zniknie.

## failover-controller

failover-controller (`controller/failover.py`) to watchdog strategii warm. Obserwuje przez API Kubernetes pody A,
pody B i węzły (mechanizm *watch*: serwer API sam wysyła informację o każdej zmianie). Gdy żaden pod A nie jest
zdrowy, wywołuje na B `POST /admin/load-model`. B pobiera migawkę z FTP, sprawdza ją (SHA-256, wersje, rekordy
kontrolne) i dopiero wtedy zgłasza gotowość; Service zaczyna kierować do niego ruch.

Kiedy controller uznaje, że A uległ awarii:

| Co widzi | Przykład awarii | Reakcja |
|---|---|---|
| pod A jest usuwany albo zniknął | usunięcie poda | od razu |
| węzeł z A ma stan `NotReady` | awaria węzła | od razu |
| A ma `Ready=False` dłużej niż 1 s | zawieszenie, brak pamięci, restart | po 1 s |

Próg 1 s chroni przed fałszywym alarmem, gdy pojedyncza sonda A nie zdąży odpowiedzieć. Controller zaczyna
pilnować A dopiero wtedy, gdy raz zobaczy go zdrowego – podczas zwykłego wdrożenia (A jeszcze startuje) nie ładuje
modelu do B. Jedna awaria powoduje jedno przeniesienie; gdy A wróci, controller znowu go pilnuje.

Jeśli B nie może pobrać migawki (np. serwer FTP nie działa), controller ponawia próbę co 1, 2, 4… do 10 s. Przestaje,
gdy B się uda albo gdy A wróci do zdrowia.

Controller niczego nie zmienia w klastrze: ma tylko prawo odczytu podów i węzłów. Nie przełącza Service ani nie
usuwa podów – jego jedyne działanie to polecenie dla B. Działa na węźle control-plane (jak serwer FTP), bo awaria
węzła roboczego z A nie może wyłączyć watchdoga, który ma na nią zareagować. Ma własny obraz (Python + biblioteka
`kubernetes`, bez PyTorch) i własną sondę liveness: jeśli jego pętla przestanie działać, Kubernetes go zrestartuje.

Każdy krok controller zapisuje jako zdarzenie JSON z czasem, w tym samym formacie co usługa:

```
a_unhealthy → failover_detected → failover_triggered → (B: load_requested … canary_ok) → failover_done
```

Razem ze zdarzeniami z B pozwala to rozłożyć przestój na etapy: wykrycie, polecenie, pobranie, sprawdzenie, wejście
do ruchu.

## Uruchomienie

```bash
make controller-image          # obraz failover-controllera → rejestr, digest → controller/kustomization.yaml
make train                     # strategia zero: A uczy model i publikuje migawkę na FTP
make deploy-cold               # albo deploy-zero | deploy-warm | deploy-hot
make status                    # pody i węzły, kto jest w Service, ostatnie zdarzenia controllera
make undeploy                  # usuwa bieżącą strategię (serwer FTP i migawki zostają)
```

Każde `make deploy-<strategia>` najpierw usuwa poprzednią strategię i czeka, aż jej pody znikną, więc każde
wdrożenie zaczyna od tego samego stanu.
