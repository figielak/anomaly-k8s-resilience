# Zbiór danych NSL-KDD

## Do czego służy

Usługa wykrywa anomalie w ruchu sieciowym za pomocą autoenkodera. Dane są potrzebne do:

- trenowania modelu (tylko ruch normalny),
- sprawdzenia skuteczności modelu,
- generowania ruchu testowego w eksperymentach (rekordy wysyłane do usługi oraz plik przekazywany do kontenera).

## Pochodzenie

| Rok | Zbiór | Opis |
|---|---|---|
| 1998 | DARPA IDS Evaluation | ruch nagrany w symulowanej sieci wojskowej, z wstrzykniętymi atakami [Lippmann2000] |
| 1999 | KDD Cup 99 | z nagrań wyliczono rekordy połączeń opisane 41 cechami [KDD99] |
| 2009 | NSL-KDD | poprawiona wersja KDD 99, z której usunięto duplikaty (stanowiły ok. 78% rekordów treningowych) [Tavallaee2009] |

Jeden rekord opisuje jedno **połączenie sieciowe**, np. sesję TCP. Rekord nie zawiera adresów IP ani treści pakietów,
tylko statystyki połączenia.

Pliki `KDDTrain+.txt` i `KDDTest+.txt` pobiera skrypt `data/download.sh`. Plików nie umieszczamy w repozytorium.
Pobierany jest publiczny mirror, bo oficjalna strona [NSLKDD] wymaga formularza. Zgodność z oryginałem
potwierdza liczba rekordów, a sumy SHA-256 zapisano w `data/README.md`.

## Budowa rekordu

Rekord ma 43 kolumny oddzielone przecinkami:

- kolumny 1–41: cechy (38 liczbowych, 3 tekstowe),
- kolumna 42: etykieta (`normal` albo nazwa ataku),
- kolumna 43: poziom trudności rekordu. Jest to informacja o samym zbiorze, a nie cecha ruchu, dlatego nie trafia do modelu.

| Kolumny | Grupa cech | Na czym się opiera | Przykłady |
|---|---|---|---|
| 1–9 | podstawowe | pojedyncze połączenie | `duration`, `protocol_type`, `service`, `flag`, `src_bytes` |
| 10–22 | treści | zawartość sesji | `num_failed_logins`, `logged_in`, `root_shell` |
| 23–31 | ruch w czasie | połączenia z ostatnich 2 s | `count`, `serror_rate`, `same_srv_rate` |
| 32–41 | ruch do hosta | ostatnie 100 połączeń do tego samego hosta | `dst_host_count`, `dst_host_serror_rate` |

Cechy tekstowe: `protocol_type` przyjmuje 3 wartości, `service` 70, a `flag` 11. Do modelu trafiają zakodowane
jako one-hot. Zbiór testowy nie zawiera wartości spoza zbioru treningowego.

Cechy liczbowe mają bardzo różne zakresy. Na przykład `src_bytes` sięga 1,38·10⁹, a cechy `*_rate` mieszczą się
w przedziale 0–1. Dlatego przed treningiem cechy są skalowane. Cecha `num_outbound_cmds` ma w całym zbiorze
treningowym wartość 0, więc nie niesie żadnej informacji.

Przykład: połączenie normalne i atak SYN flood (`neptune`):

| Cecha | normal | neptune |
|---|---|---|
| `flag` | `SF` (połączenie poprawnie zakończone) | `S0` (wysłano SYN, brak odpowiedzi) |
| `src_bytes` | 491 | 0 |
| `count` (2 s) | 2 | 123 |
| `serror_rate` | 0,00 | 1,00 |

## Statystyki

Źródło: `python analysis/dataset_stats.py` → `results/processed/dataset_stats.json`.

| Zbiór | Rekordy | Normalne | Ataki | Typy ataków | Duplikaty |
|---|---|---|---|---|---|
| treningowy | 125 973 | 67 343 (53,5%) | 58 630 | 22 | 0 |
| testowy | 22 544 | 9 711 (43,1%) | 12 833 | 37 | 0 |

| Kategoria ataku | Opis | Treningowy | Testowy |
|---|---|---|---|
| DoS | odmowa usługi, np. `neptune`, `smurf` | 45 927 | 7 460 |
| Probe | skanowanie, np. `satan`, `nmap` | 11 656 | 2 421 |
| R2L | zdalne uzyskanie dostępu, np. `guess_passwd` | 995 | 2 885 |
| U2R | przejęcie uprawnień administratora, np. `rootkit` | 52 | 67 |

W zbiorze testowym występuje **17 typów ataków nieobecnych w zbiorze treningowym**. Należy do nich 3 750 rekordów,
czyli 16,6% zbioru testowego.

## Dlaczego ten zbiór

- **Pasuje do detekcji anomalii.** Autoenkoder uczy się wyłącznie ruchu normalnego, a za anomalię uznaje wszystko,
  czego nie potrafi dobrze odtworzyć. Nie musi więc wcześniej znać ataku. Ataki występujące tylko w zbiorze
  testowym pozwalają to sprawdzić.
- **Ma stałą, opisaną strukturę.** Dzięki temu łatwo sprawdzać poprawność danych wejściowych w usłudze
  i celowo przygotowywać błędne dane do testów awarii.
- **Jest powszechnie używany w literaturze.** Wyniki można porównać z innymi pracami.
- **Jest mały.** Model trenuje się na zwykłym procesorze w kilka minut.

## Ograniczenia

Zbiór jest stary (1998) i syntetyczny, wygenerowany w laboratorium [McHugh2000]. Nie zawiera współczesnych ataków
ani ruchu szyfrowanego. W projekcie nie ma to dużego znaczenia, bo badamy wdrażanie i odtwarzanie usługi
w Kubernetesie, a nie skuteczność samego modelu. Model pełni rolę realistycznego obciążenia.
