# anomaly-k8s-resilience

**Analiza i opracowanie mechanizmów automatyzacji wdrażania, skalowania i odtwarzania usług detekcji anomalii w sieciach komputerowych**

Projekt z przedmiotu *Projektowanie systemów i sieci komputerowych* na Politechnice Rzeszowskiej.

| Autor | Nr albumu |
|---|---|
| Krystian Figiela | 184216 |
| Sebastian Kraska | 184242 |

[Dokumentacja](docs/README.md) · [Raport](report/main.tex) · [Wykresy](results/plots/) · [Dane pomiarowe](results/raw/)

## Jak działa przeniesienie modelu?

Po usunięciu poda A usługa potrzebowała **13,70 s** na powrót do pracy przy ponownym uczeniu.
Gdy kontener B czekał z gotowym środowiskiem i pobierał wyuczony model po awarii A,
mediana przestoju spadła do **1,00 s**.

1. Kontener A uczy autoenkoder PyTorch na ruchu normalnym z części treningowej zbioru CIC-IoT2023.
   Zbiór zawiera 2 158 141 rekordów i 39 cech. Podział na część treningową i testową wynosi 80/20.
2. A publikuje na serwerze FTP migawkę o rozmiarze 146 kB. Zawiera ona wagi, parametry
   przetwarzania danych, próg detekcji, metadane, rekordy kontrolne i sumy SHA-256.
3. W wariancie *warm* kontroler wykrywa awarię A i zleca działającemu już B pobranie migawki.
   Oba kontenery korzystają z tego samego obrazu z Pythonem, PyTorch i kodem usługi, bez wag modelu.
4. B sprawdza integralność plików, zgodność modelu i wyniki dla 256 rekordów kontrolnych.
   Dopiero po pozytywnej weryfikacji zgłasza gotowość i zaczyna obsługiwać żądania.

[Szczegółowy przebieg przełączenia](docs/09-przenoszenie-modelu.md) opisuje także warunki zgodności i koszt pamięci.

## Wyniki eksperymentów

Przeprowadziliśmy **82 próby** w lokalnym klastrze kind z jednym węzłem sterującym i dwoma roboczymi.
Porównaliśmy jedną i dwie kopie usługi przy stałej liczbie replik w każdym wariancie.
Wszystkie węzły działały na jednym komputerze.

### Usunięcie poda A (F1)

| Wariant | Sposób odtworzenia | Liczba prób | Mediana przestoju | Błędy / żądania |
|---|---|---:|---:|---:|
| Ponowne uczenie | Nowy A ponownie uczy model | 5 | 13,70 s | 169 / 2 485 |
| Cold | Nowy A pobiera migawkę przy starcie | 10 | 4,75 s | 173 / 5 720 |
| Warm | Działający B pobiera migawkę po awarii A | 11 | 1,00 s | 116 / 6 581 |
| Hot | Oba pody obsługują ruch przed awarią, B kontynuuje pracę | 10 | 0,00 s | 1 / 6 010 |

Sonda wysyłała poprawne żądania co 100 ms. Przestój to najdłuższy okres od wysłania
nieudanego żądania do wysłania kolejnego udanego. W wariancie *hot* w 9 z 10 prób
sonda nie zarejestrowała błędów. W jednej próbie przerwa trwała 0,1 s.

**Czy warm się opłaca?** Zamiast ponownego uczenia tak. Zamiast *cold* wtedy, gdy liczą się sekundy,
bo czekający kontener zajmuje 243 MiB. Zamiast *hot* nie, dopóki model jest tak mały.

Dla badanego modelu *hot* zapewnił najkrótszy przestój. Suma RSS procesów usługi wyniosła
516 MiB w *hot* i 501 MiB w *warm*. Różnica wyniosła tylko 15 MiB. Zestawienie RSS
obejmuje procesy A i B, z pominięciem kontrolera i serwera FTP.

### Pozostałe próby i zgodność modelu

- **Brak pamięci (F3, 31 prób).** We wszystkich próbach proces A zakończył się z powodu
  `OOMKilled`. Mediany przestoju wyniosły 4,00 s dla *cold*, 2,80 s dla *warm* i 0,25 s dla *hot*.
- **Uszkodzenie migawki (F-SHA, 11 prób).** Za każdym razem kontrola SHA-256 wykryła
  zmianę w pliku wag i usługa wczytała poprzednią wersję modelu.
- **Błędne dane (F5, 4 próby).** Wszystkie 1 200 błędnych żądań otrzymało HTTP 422,
  a wszystkie 2 404 poprawne żądania HTTP 200. Alarm nie spowodował restartu ani przełączenia.
- **Dwa dodatkowe testy zgodności.** Dla wersji [ae-v6](results/raw/EQ_r01.json)
  i [ae-v17](results/raw/EQ_r02.json) porównaliśmy po 431 629 rekordów testowych.
  A i B zwróciły identyczne wyniki i decyzje dla każdego rekordu.

## Odtworzenie wykresów i raportu

Do odtworzenia wyników z zapisanych pomiarów wystarczą Git, Make, uv, TeX Live z pakietami
szablonu WEiI i latexmk. Ten krok działa bez klastra i pobierania zbioru CIC-IoT2023.
Wszystkie polecenia należy uruchamiać z katalogu głównego repozytorium.

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -r analysis/requirements.txt
make plots
make report
```

Wykresy trafią do `results/plots/`, a raport do `report/main.pdf`.

Na Fedorze szablon raportu może wymagać dodatkowych pakietów TeX Live.

```bash
sudo dnf install texlive-times texlive-courier 'tex(enumitem.sty)' 'tex(listingsutf8.sty)' \
  'tex(tocloft.sty)' 'tex(chngcntr.sty)' 'tex(nowidow.sty)' 'tex(scalerel.sty)' 'tex(multirow.sty)'
```

## Uruchomienie usługi w Kubernetes

Potrzebne są Docker, kind, kubectl, curl oraz aktywne środowisko Python 3.12 z poprzedniej sekcji.
Polecenia wdrożeniowe działają w bieżącym kontekście kubectl. Przed wdrożeniem sprawdź,
czy wskazuje na lokalny klaster `kind-ad`.

```bash
uv pip install -r data/requirements.txt
./data/download.sh
python data/prepare.py
make cluster
kubectl config current-context
```

```bash
make ftp-image ftp                # Budowa i wdrożenie magazynu migawek
make env-image controller-image   # Obrazy usługi i kontrolera
make train                        # Uczenie w A i publikacja migawki na FTP
make deploy-warm                  # Nowe wdrożenie z A, oczekującym B i kontrolerem
make status
curl -fsS http://localhost:8080/predict -H 'Content-Type: application/json' \
  -d @experiments/record_benign.json
```

W stanie początkowym *warm* pod A ma status `1/1 Ready`, a B `0/1 Ready`.
B czeka na polecenie wczytania modelu. Pozostałe warianty uruchamiają
`make deploy-cold` i `make deploy-hot`.

### Pokaz przełączenia i testy

Poniższe polecenia zastępują aktualne wdrożenie usługi w klastrze testowym.
Pierwsze wykonuje jedną próbę *warm* i po 10 s pomiaru usuwa pod A.
Po powrocie A oba pody obsługują ruch. Każda kolejna próba zaczyna się od nowego wdrożenia.

```bash
make experiment STRATEGY=warm FAULT=F1 N=1
make status
make stages FAULT=F1
```

Nowe próby trafiają do `results/raw/` pod kolejnymi numerami. Polecenia `make stages` i `make plots`
uwzględniają je przy ponownym przeliczeniu wyników, więc liczba prób i mediany mogą się zmienić.
Polecenie `make verify` oddzielnie uruchamia uczenie w A i porównuje odpowiedzi A i B na całym zbiorze testowym.

Testy lokalne można uruchomić bez klastra.

```bash
uv pip install -r service/requirements-dev.txt --index-strategy unsafe-best-match
python -m pytest model/tests service/tests controller/tests experiments/tests -q
```

## Struktura repozytorium

| Katalogi | Zawartość |
|---|---|
| [cluster](cluster/), [deploy](deploy/) | Konfiguracja kind i manifesty Kustomize |
| [data](data/), [model](model/) | Przygotowanie danych, trening, zapis i odczyt migawki |
| [service](service/), [controller](controller/), [model-store](model-store/) | Usługa FastAPI, kontroler przełączenia i serwer FTP |
| [experiments](experiments/), [analysis](analysis/), [results](results/) | Symulacja awarii, pomiary, obliczenia i wykresy |
| [docs](docs/), [report](report/) | Dokumentacja techniczna i źródła LaTeX raportu |
