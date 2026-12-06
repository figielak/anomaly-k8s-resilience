# Model detekcji anomalii

## Rola modelu w projekcie

Model jest **obciążeniem testowym** usługi, a nie przedmiotem badań. Badamy, jak Kubernetes i CI/CD wdrażają
i odtwarzają usługę z modelem, dlatego model jest celowo prosty i nie był strojony. Wystarczy, że działa poprawnie
i daje sensowne wyniki.

## Uczenie

Autoenkoder uczy się odtwarzać **wyłącznie ruch normalny**. Rekord, którego nie potrafi dobrze odtworzyć,
różni się od tego, co model widział, więc uznawany jest za anomalię. Dzięki temu do uczenia nie są potrzebne
przykłady ataków, a model może wykryć także ataki, których nie było w danych treningowych.

| Element | Wartość |
|---|---|
| Dane uczące | rekordy `normal` z KDDTrain+: 53 875 do uczenia, 13 468 do walidacji (podział 80/20) |
| Wejście | 122 liczby: 38 cech liczbowych (`log1p` dla cech o dużym zakresie, potem skalowanie do 0–1) + one-hot 3 cech tekstowych (3 + 70 + 11) |
| Architektura | 122 → 64 → 16 → 64 → 122, ReLU, funkcja straty MSE, Adam (lr 0,001), 20 epok |
| Czas uczenia | ok. 5 s na CPU |
| Wynik anomalii | średni kwadrat błędu odtworzenia rekordu |
| Próg | 95. percentyl wyniku na walidacyjnym ruchu normalnym (0,00294) |

Próg liczony jest na odłożonym ruchu normalnym, a nie na zbiorze testowym. W rzeczywistym wdrożeniu przyszłe ataki
nie są znane, a dobieranie progu pod zbiór testowy zawyżyłoby wyniki.

Wartości większe niż w danych uczących nie są przycinane. Rekord z wartością większą niż cokolwiek w treningu
jest źle odtwarzany i zostaje oznaczony jako anomalia, a o to w detekcji chodzi.

## Wyniki na KDDTest+ (22 544 rekordy)

| Próg | Precyzja | Czułość | F1 | Fałszywe alarmy |
|---|---|---|---|---|
| p95 (używany) | 0,925 | 0,863 | 0,893 | 9,3% |
| p99 | 0,975 | 0,655 | 0,783 | 2,2% |

ROC-AUC: 0,966. Czułość według kategorii ataku (próg p95): DoS 0,92, Probe 0,99, R2L 0,62, U2R 0,85.
Ataki nieobecne w danych uczących (3 750 rekordów): 0,79.

- R2L jest wykrywane najsłabiej, bo takie ataki (np. zgadywanie hasła) w statystykach połączenia wyglądają
  jak zwykłe logowanie. Różnica tkwi w treści sesji, której NSL-KDD nie opisuje.
- Fałszywych alarmów na teście jest więcej niż 5% wynikające z p95, bo ruch normalny w KDDTest+ ma inny rozkład
  niż w KDDTrain+.

Źródło: `results/processed/model_eval.json`, wykres `results/plots/model_score_hist.pdf`.
Szczegóły i odtworzenie: `model/README.md`.

## Format w usłudze

Model jest eksportowany do formatu **ONNX** i w usłudze uruchamiany przez ONNX Runtime, bez PyTorcha.
Sam PyTorch zajmuje kilkaset MB, a cały obraz usługi ma 104 MB do pobrania.
Mniejszy obraz szybciej się pobiera, gdy odtwarzany pod trafia na węzeł bez obrazu w pamięci podręcznej.
Wyeksportowany graf zwraca od razu wynik anomalii, więc usługa porównuje go tylko z progiem.

Eksport jest sprawdzany na wszystkich rekordach testowych: maksymalna różnica wyniku między PyTorchem a ONNX
wynosi 3·10⁻⁸, a decyzje (anomalia czy nie) są identyczne dla 22 544 z 22 544 rekordów.
Wczytanie modelu trwa kilka milisekund, więc nie wpływa istotnie na czas odtwarzania usługi.

Przetwarzanie rekordu na wejście modelu (`model/preprocess.py` i jego parametry w `model/preprocess.json`)
jest jednym kodem używanym zarówno przy uczeniu, jak i w usłudze. Usługa uruchomiona na KDDTest+ daje dokładnie
te same wyniki co skrypt uczący (precyzja 0,925, czułość 0,863).
