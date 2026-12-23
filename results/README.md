# Wyniki pomiarów

| Katalog lub plik | Zawartość |
|---|---|
| `raw/` | surowe pliki każdej próby, nigdy niepoprawiane ani nieusuwane |
| `processed/` | czasy etapów policzone z surowych plików (`make stages`) |
| `plots/` | wykresy użyte w raporcie (`make plots`) |
| `rejected.csv` | próby odrzucone wraz z powodem |

Format plików i sposób pomiaru opisuje [docs/07-pomiary.md](../docs/07-pomiary.md).

## Próby uwzględnione w raporcie

| Seria w `raw/` | Awaria | Liczba prób |
|---|---|---:|
| `F1_cold`, `F1_warm`, `F1_hot` | usunięcie poda A | 31 |
| `F1_zero` | usunięcie poda A, ponowne uczenie (punkt odniesienia) | 5 |
| `F3_*` | brak pamięci w A | 31 |
| `F-SHA_*` | uszkodzona migawka | 11 |
| `F5_warm` | błędne dane | 4 |
| **Razem** | | **82** |

Osobno zapisano dwa testy zgodności modelu w A i B (`EQ_r01`, `EQ_r02`) oraz pomiar rozmiarów i pamięci (`SIZES_r01`).

## Próby spoza końcowego zakresu

W trakcie projektu zakres zawężono do czterech awarii. Wcześniejsze próby pozostawiono w `raw/` dla kompletności,
ale nie wchodzą one do wyników i wniosków w raporcie.

| Seria w `raw/` | Czego dotyczyła | Liczba prób |
|---|---|---:|
| `F4_*` | zawieszony model | 31, w tym 1 odrzucona |
| `F6_warm` | awaria węzła z kontenerem A | 3 |
| `F-VER_warm` | migawka w niezgodnej wersji | 5 |
| `F-FTP_warm` | niedostępny serwer FTP | 5 |
| `F1_cold_cache`, `F1_hot_cache` | pierwsze pomiary na atrapie usługi, bez modelu | 12, w tym 1 przerwana |
