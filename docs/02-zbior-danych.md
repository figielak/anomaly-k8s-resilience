# Zbiór danych CIC-IoT2023

## Do czego służy

Usługa wykrywa anomalie w ruchu sieciowym za pomocą autoenkodera. Dane są potrzebne do:

- trenowania modelu (tylko ruch normalny, 80% danych),
- sprawdzenia skuteczności modelu (pozostałe 20%),
- sprawdzenia, czy model przeniesiony do drugiego kontenera daje te same wyniki co oryginał,
- generowania ruchu testowego w eksperymentach (rekordy wysyłane do usługi oraz plik przekazywany do kontenera).

## Pochodzenie

CIC-IoT2023 przygotował Canadian Institute for Cybersecurity (University of New Brunswick) [Neto2023].
Ruch nagrano w sieci z 105 urządzeniami IoT, w której przeprowadzono 33 ataki w 7 kategoriach: DDoS, DoS,
rekonesans, ataki webowe, łamanie haseł, podszywanie się (spoofing) i Mirai.

Zbiór zastąpił w projekcie NSL-KDD (1998), który jest syntetyczny i nie zawiera współczesnych ataków ani urządzeń
IoT [McHugh2000].

Oficjalne pobieranie wymaga formularza [CICIoT2023], dlatego skrypt `data/download.sh` pobiera pliki z publicznej
kopii w serwisie Hugging Face, przypiętej do jednej wersji. Zgodność plików sprawdzają sumy SHA-256 zapisane
w `data/manifest.txt`. Plików danych nie umieszczamy w repozytorium.

## Budowa rekordu

Jeden rekord opisuje **okno kolejnych pakietów** jednego przepływu, a nie pojedyncze połączenie. Wartości są
uśrednione w oknie, dlatego np. flagi TCP mają postać ułamka (0,9 = flaga w 90% pakietów okna).
Kolumna `Number` podaje liczbę pakietów w oknie.

Rekord ma 39 cech liczbowych i etykietę `Label`:

| Grupa | Cechy | Przykład znaczenia |
|---|---|---|
| nagłówki | `Header_Length`, `Protocol Type`, `Time_To_Live`, `Rate` | `Rate` – szybkość wysyłania pakietów |
| flagi TCP | `fin_`, `syn_`, `rst_`, `psh_`, `ack_`, `ece_`, `cwr_flag_number` | udział pakietów z daną flagą |
| liczniki flag | `ack_count`, `syn_count`, `fin_count`, `rst_count` | liczba pakietów z daną flagą |
| protokoły | `HTTP`, `HTTPS`, `DNS`, `Telnet`, `SMTP`, `SSH`, `IRC`, `TCP`, `UDP`, `DHCP`, `ARP`, `ICMP`, `IGMP`, `IPv`, `LLC` | udział pakietów danego protokołu |
| rozmiary pakietów | `Tot sum`, `Min`, `Max`, `AVG`, `Std`, `Tot size`, `Variance` | statystyki długości pakietów |
| czas | `IAT`, `Number` | odstęp między pakietami, liczba pakietów w oknie |

Etykieta przyjmuje 34 wartości: `BENIGN` (ruch normalny) i nazwy 33 ataków, np. `DDOS-ICMP_FLOOD`.

Opis na stronie zbioru wymienia 46 cech. Udostępnione pliki zbiorcze (`MERGED_CSV`) mają ich 39: nie ma m.in.
`flow_duration`, `Srate`, `Magnitue` i `Weight`, są za to `Time_To_Live` i `IGMP`. W projekcie używamy plików
w obecnej postaci.

## Fragment i podział

Pełny zbiór ma ok. 45 mln rekordów w 63 plikach. Używamy 3 plików (`Merged01`–`Merged03`, 425 MiB). Każdy plik
zawiera wymieszane rekordy wszystkich klas, więc fragment zachowuje proporcje klas. Do wytrenowania autoenkodera
na zwykłym procesorze w kilka minut wystarcza ok. 40 tys. rekordów ruchu normalnego.

Źródło liczb: `python data/prepare.py` → `data/stats.json`.

| | Rekordy |
|---|---|
| wczytane | 2 158 185 |
| odrzucone (wartości NaN lub nieskończone w `Rate`, `Std`, `Variance`) | 44 |
| zbiór treningowy (80%) | 1 726 512 |
| zbiór testowy (20%) | 431 629 |
| w tym ruch normalny: treningowy / testowy | 40 539 / 10 135 (2,35%) |

Podział jest **stratyfikowany**: każda klasa jest dzielona osobno w proporcji 80/20, więc rzadkie ataki
(np. `UPLOADING_ATTACK`, 63 rekordy) trafiają do obu części. Ziarno losowania jest stałe (42), więc podział jest
powtarzalny.

| Kategoria | Rekordy | Udział |
|---|---|---|
| DDoS | 1 559 529 | 72,26% |
| DoS | 371 190 | 17,20% |
| Mirai | 120 711 | 5,59% |
| ruch normalny (`BENIGN`) | 50 674 | 2,35% |
| rekonesans (w tym `VULNERABILITYSCAN`) | 31 814 | 1,47% |
| spoofing | 22 484 | 1,04% |
| ataki webowe | 1 136 | 0,05% |
| łamanie haseł | 603 | 0,03% |

## Dlaczego ten zbiór

- **Jest współczesny i dotyczy sieci IoT.** Zawiera ataki stosowane dziś, w tym botnet Mirai.
- **Pasuje do detekcji anomalii.** Autoenkoder uczy się wyłącznie ruchu normalnego, a za anomalię uznaje wszystko,
  czego nie potrafi dobrze odtworzyć. Nie musi więc znać ataków.
- **Ma stałą, opisaną strukturę.** Wszystkie cechy są liczbowe, co ułatwia sprawdzanie poprawności danych
  wejściowych w usłudze i celowe przygotowywanie błędnych danych do testów awarii.

## Ograniczenia

- **Silne niezrównoważenie klas:** ruch normalny to tylko 2,35% rekordów. Dla autoenkodera uczonego wyłącznie
  na ruchu normalnym nie jest to przeszkodą, ale miary takie jak dokładność (accuracy) są przez to mało czytelne.
- **Duplikaty:** 735 813 rekordów (34%) to dokładne powtórzenia, prawie wyłącznie w atakach typu flood, gdzie
  kolejne okna pakietów są identyczne. W ruchu normalnym duplikatów prawie nie ma (34 w zbiorze treningowym).
- **Cecha, która zdradza klasę:** `Number` wynosi 10 w 99,9% rekordów ruchu normalnego i 100 w większości ataków.
  Ruch normalny i ataki najwyraźniej przetwarzano z inną wielkością okna. Model może więc wykrywać ataki
  częściowo „po wielkości okna”, a nie po zachowaniu ruchu, co zawyża jego wyniki.
- **Cechy bez informacji:** `Telnet` i `SMTP` mają w ruchu normalnym zawsze wartość 0, a `AVG` i `Tot size`
  są identyczne w każdym rekordzie.

W projekcie nie ma to dużego znaczenia, bo badamy przenoszenie i odtwarzanie usługi, a nie skuteczność modelu.
Model pełni rolę realistycznego obciążenia, a ograniczenia zbioru opisujemy, nie poprawiamy ich.
