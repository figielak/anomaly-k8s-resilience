# Dokumentacja

Opis tego, jak zbudowano stanowisko badawcze, jakich danych użyto i jakie wyniki uzyskano.
Liczby podane w dokumentach pochodzą ze skryptów w `analysis/` i `data/` oraz z plików w `results/` i `data/stats.json`.

| Dokument | Zawartość |
|---|---|
| [01-srodowisko.md](01-srodowisko.md) | klaster Kubernetes, sposób wdrożenia usługi, metoda pomiaru, pierwszy pomiar |
| [02-zbior-danych.md](02-zbior-danych.md) | zbiór CIC-IoT2023: pochodzenie, budowa rekordu, fragment i podział 80/20, ograniczenia |
| [03-model.md](03-model.md) | autoenkoder: uczenie, próg, wyniki; migawka modelu: zawartość, sprawdzanie, pomiar |
| [04-usluga.md](04-usluga.md) | usługa: endpointy, walidacja danych, watchdog, wywoływanie awarii, obraz |
| [05-magazyn-migawek.md](05-magazyn-migawek.md) | serwer FTP z migawkami: budowa, konta, publikacja bez stanów pośrednich, tryb pasywny, pomiar |
| [06-strategie.md](06-strategie.md) | strategie odtworzenia cold/warm/hot (i ponowne uczenie jako punkt odniesienia) i moment przeniesienia modelu w każdej z nich, failover-controller, wdrożenie |
| [07-pomiary.md](07-pomiary.md) | eksperyment awarii: reset, prober, watcher, pliki wyników, etapy przestoju; równoważność A i B |
| [08-awarie.md](08-awarie.md) | cztery awarie F1, F3, F-SHA, F5: wywołanie, watchdog, oczekiwana reakcja; symulator ruchu; wyniki i zestawienie |
| [09-przenoszenie-modelu.md](09-przenoszenie-modelu.md) | cztery poziomy przenoszenia (obraz, uczenie od zera, migawka, zrzut procesu CRIU): rozmiar, czas, trudność; koszt gotowości (pamięć); przeniesienie z A do B krok po kroku: czasy etapów, diagram sekwencji, warunki zgodności, punkty awarii i watchdogi |
| [zrodla.md](zrodla.md) | literatura i dokumentacja (wpisy BibTeX) |
