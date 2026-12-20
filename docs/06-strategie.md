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

## Kiedy model trafia do kontenera

We wszystkich strategiach przenoszony jest ten sam wyuczony model (migawka z serwera FTP) i tą samą procedurą
([09-przenoszenie-modelu.md](09-przenoszenie-modelu.md)). Strategie różnią się **momentem**, w którym model trafia
do kontenera, który ma obsługiwać ruch:

| Strategia | Kiedy model trafia do kontenera | Czy po awarii model jest przenoszony |
|---|---|---|
| **zero** | nigdy – nowy kontener uczy model od nowa | nie; to punkt odniesienia: ile kosztuje odtworzenie bez migawki |
| **cold** | przy starcie nowego kontenera, już po awarii | tak, do nowego kontenera, który najpierw musi wystartować |
| **warm** | po awarii, na polecenie failover-controllera, do kontenera B, który już działa | tak – to dokładnie scenariusz „przeniesienie wyuczonego modelu do drugiego kontenera z gotowym środowiskiem” |
| **hot** | przed awarią, przy starcie drugiej kopii | nie; model już jest w drugiej kopii, Kubernetes tylko przestaje kierować ruch do A |

Im wcześniej model trafia do kontenera, tym krótszy przestój i tym wyższy koszt gotowości. W cold po awarii trzeba
uruchomić środowisko i przenieść model, w warm już tylko przenieść model, w hot nie trzeba robić nic poza zdjęciem A
z ruchu.

Pomiary pokazały dwie rzeczy, które z tej tabeli nie wynikają wprost:

- **Samo przeniesienie jest krótkie.** Pobranie, sprawdzenie i wczytanie migawki zajmuje kilkadziesiąt milisekund,
  z rekordami kontrolnymi ok. 0,2 s. O przestoju częściej decyduje to, jak szybko awaria zostanie zauważona. Przy
  zawieszeniu procesu sondy potrzebują kilku sekund, a przy awarii węzła Kubernetes zauważa ją dopiero po ok. 44 s,
  więc przeniesienie stanowi ok. 1% przestoju ([08-awarie.md](08-awarie.md)).
- **Serwer FTP jest potrzebny tylko w chwili przeniesienia.** Gdy jest niedostępny w chwili awarii, cold i warm nie
  mają skąd wziąć modelu i usługa czeka, aż serwer wróci. Hot nie zależy od niego, bo druga kopia wczytała model
  wcześniej. Dopóki A działa, niedostępność FTP niczego nie zmienia w żadnej strategii.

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

## Pierwszy pomiar

Usunięcie poda A (`kubectl delete pod`) przy działającym proberze (żądanie co 100 ms, timeout 500 ms), po jednej próbie
na strategię, wykonane ręcznie. Przestój to najdłuższy ciąg nieudanych żądań (`analysis/metrics.py`). Liczby są
orientacyjne; serie z wieloma powtórzeniami i ich mediany są w [07-pomiary.md](07-pomiary.md), a inne awarie
w [08-awarie.md](08-awarie.md).

| Strategia | Przestój | Nieudane żądania |
|---|---|---|
| zero | 15,4 s | 34 |
| cold | 4,7 s | 17 |
| warm | 1,1 s | 11 |
| hot | 0,1 s | 1 |

W strategii zero nowy kontener od startu procesu do gotowości potrzebował 13,7 s, z czego wczytanie danych zajęło
4,1 s, a samo uczenie 1,8 s. Resztę stanowi start procesu z PyTorch.

Rozkład przestoju w strategii warm (zdarzenia z controllera i kontenera B):

| Etap | Czas |
|---|---|
| controller zauważa usunięcie A | kilka ms |
| controller sprawdza B i wysyła polecenie | 0,10 s |
| B pobiera migawkę z FTP (146 KB) | 0,03 s |
| B sprawdza sumy SHA-256 i wersje, wczytuje wagi | 0,01 s |
| B przelicza rekordy kontrolne (pierwsze wywołanie PyTorch w procesie) | 0,10 s |
| Kubernetes zauważa gotowość B przy kolejnej sondzie readiness (co 1 s) | ok. 0,85 s |

Samo przeniesienie modelu trwa ok. 0,27 s. Większość przestoju w warm to czekanie na sondę readiness. Kubernetes nie
pozwala ustawić jej częściej niż co 1 s, więc to jest dolna granica tej strategii przy obecnej budowie. Serie pomiarów
pokazały jeszcze jeden składnik: kube-proxy przepisuje reguły ruchu najwyżej raz na sekundę, co czasem wydłuża
przestój do ok. 2,2 s ([07-pomiary.md](07-pomiary.md)).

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
