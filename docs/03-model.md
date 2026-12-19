# Model detekcji anomalii i migawka modelu

## Rola modelu w projekcie

Model jest **obciążeniem testowym** usługi, a nie przedmiotem badań. Badamy, jak przenieść wyuczony model
do drugiego kontenera bez ponownego uczenia, dlatego model jest celowo prosty i nie był strojony.
Wystarczy, że działa poprawnie i daje sensowne wyniki.

## Uczenie

Autoenkoder uczy się odtwarzać **wyłącznie ruch normalny**. Rekord, którego nie potrafi dobrze odtworzyć,
różni się od tego, co model widział, więc uznawany jest za anomalię. Do uczenia nie są potrzebne przykłady ataków.

| Element | Wartość |
|---|---|
| Dane uczące | rekordy `BENIGN` ze zbioru treningowego (80%): 32 431 do uczenia, 8 108 do wyznaczenia progu |
| Wejście | 39 cech liczbowych: `log1p` dla 16 cech o dużym zakresie, potem skalowanie min–max |
| Architektura | 39 → 64 → 16 → 64 → 39, ReLU, 7 223 parametry |
| Uczenie | funkcja straty MSE, Adam (lr 0,001), 20 epok, paczki po 256 rekordów, stałe ziarno losowania |
| Czas uczenia | 1,6 s (procesor AMD Ryzen 7 7735U, 2 wątki); wczytanie danych 4,6 s |
| Wynik anomalii | średni kwadrat błędu odtworzenia rekordu |
| Próg | 99. percentyl wyniku na odłożonym ruchu normalnym (0,00769) |

Parametry skalowania i próg liczone są tylko na ruchu normalnym ze zbioru treningowego. Zbiór testowy nie wpływa
na model, więc wyniki na nim nie są zawyżone przez dopasowanie.

Cechy stałe w ruchu normalnym (`Telnet`, `SMTP`) nie powodują dzielenia przez zero: dostają zakres 1.
Pojawienie się takiej cechy w rekordzie jest dla modelu nowością i podnosi wynik anomalii.

## Wyniki na zbiorze testowym (431 629 rekordów)

| Próg | Precyzja | Czułość | F1 | Fałszywe alarmy |
|---|---|---|---|---|
| p99 (używany) | 0,9997 | 0,977 | 0,988 | 1,1% |
| p95 | 0,9988 | 0,981 | 0,990 | 5,0% |

ROC-AUC: 0,994.

Wyniki wyglądają bardzo dobrze, ale trzeba je czytać ostrożnie:

- **Ataki typu flood** (DDoS, DoS, Mirai) są wykrywane w 100%. To 97% rekordów ataków.
- **Ataki podobne do zwykłego ruchu** są wykrywane słabo: podszywanie się (`MITM-ARPSPOOFING`, `DNS_SPOOFING`)
  w 2–4%, ataki webowe (`SQLINJECTION`, `XSS` itd.) w 6–13%, rekonesans w 6–55%.
- **Duża część skuteczności wynika z cechy `Number`** (liczba pakietów w oknie). Ataki z `Number` = 100
  wykrywane są w 100%, a pozostałe ataki tylko w 18%. Ruch normalny w zbiorze ma prawie zawsze `Number` = 10,
  więc model odróżnia ataki w dużej mierze po sposobie przygotowania danych, a nie po zachowaniu ruchu
  (opis w [02-zbior-danych.md](02-zbior-danych.md)).

Dla projektu to wystarcza: model daje powtarzalne, sprawdzalne wyniki, a przedmiotem badań jest jego przenoszenie.

## Migawka modelu

Migawka to katalog z wyuczonym stanem modelu, bez środowiska (Pythona, bibliotek, kodu). Środowisko jest
w obrazie kontenera, a migawka zawiera tylko to, czego model się nauczył.

| Plik | Rozmiar | Zawartość |
|---|---|---|
| `model.pt` | 32 KB | wagi sieci (`state_dict`) |
| `preprocess.json` | 1,8 KB | kolejność cech i parametry skalowania |
| `threshold.json` | 0,3 KB | próg anomalii |
| `canary.json` | 107 KB | 256 rekordów kontrolnych z wynikami, które dał model w chwili utworzenia migawki |
| `meta.json` | 5,3 KB | wersja, dane, podział, architektura, przebieg uczenia, wyniki, wersje bibliotek |
| `SHA256SUMS` | 0,4 KB | sumy kontrolne pięciu plików |
| **razem** | **146 KB** | |

Same wagi sieci zajmują 32 KB. Ponad 70% migawki to rekordy kontrolne (`canary.json`).

### Dlaczego same wagi, a nie cały obiekt modelu

PyTorch pozwala zapisać cały obiekt modelu, ale taki plik przy wczytaniu może wykonać dowolny kod (format
pickle). Migawka zawiera tylko tablice liczb (`state_dict`), wczytywane w trybie `weights_only=True`, który
nie wykonuje kodu [PyTorchSerialization]. Definicja sieci jest w kodzie w obrazie kontenera, a `meta.json`
opisuje architekturę, żeby można było wykryć niezgodność.

### Sprawdzanie migawki przy wczytaniu

Kontener wczytujący migawkę sprawdza ją w czterech krokach. Każdy krok wykrywa inny rodzaj problemu:

| Krok | Wykrywa |
|---|---|
| 1. sumy SHA-256 wszystkich plików | uszkodzony lub niekompletny plik |
| 2. zgodność wersji PyTorcha (główna i poboczna), architektury i listy cech | migawkę z niezgodnego środowiska |
| 3. wczytanie wag do sieci | niepasujące tablice wag |
| 4. przeliczenie rekordów kontrolnych i porównanie z zapisanymi wynikami | migawkę spójną, ale błędną, np. ze skalowaniem z innego uczenia |

Krok 4 jest potrzebny, bo kroki 1–3 nie wykryją migawki, która jest poprawnie zapisana, ale zawiera niewłaściwy
stan. Rekordy kontrolne wybierane są tak, żeby żaden nie leżał bliżej niż 1% od progu. Dzięki temu drobna różnica
numeryczna między maszynami nie zmieni decyzji i nie odrzuci poprawnej migawki.

Migawka jest zapisywana najpierw do katalogu tymczasowego, a na końcu zmienia się nazwę katalogu. Nikt nie wczyta
więc migawki zapisanej do połowy. Raz zapisana wersja nie jest nadpisywana.

### Pomiar

| Etap wczytania | Czas |
|---|---|
| sprawdzenie sum SHA-256 | 0,3 ms |
| sprawdzenie wersji | 0,9 ms |
| wczytanie wag | 1,6 ms |
| rekordy kontrolne | 0,8 ms |
| **razem** | **3,6 ms** |

Model wczytany z migawki daje wyniki identyczne co do bitu z modelem tuż po uczeniu, na wszystkich 431 629 rekordach
testowych. Testy automatyczne (`pytest model/tests`) sprawdzają każdy rodzaj odrzucenia migawki.

Szczegóły i odtworzenie: `model/README.md`.
