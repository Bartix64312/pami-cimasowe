# Metodologia i wyniki wstępne

## 1. Metodologia

Aby wyniki były wiarygodne i nie zawierały szumu z systemu operacyjnego, skopiowaliśmy naszą bazę PostgreSQL 16 na odizolowane, 300-megabajtowe obrazy dysków. Wszystkie porównania wykonaliśmy na wyłączonej bazie danych po wymuszeniu `CHECKPOINT`, dzięki czemu mamy pewność, że wszystkie dane z pamięci RAM zostały zapisane na dysku.

## 2. Wybór trybu szyfrowania

Przeanalizowaliśmy tryby szyfrowania blokowego (ECB, CBC, XTS, CTR/GCM). Do testów praktycznych wybraliśmy AES-XTS (przez LUKS), ponieważ jest to obecny standard przemysłowy dla dysków – w przeciwieństwie do ECB ukrywa wzorce danych, a w przeciwieństwie do CBC nie propaguje zmian na kolejne bloki aż do końca sektora.

## 3. Co się dzieje pod spodem w PostgreSQL

Zmieniliśmy tylko 5 komórek w tabeli `klienci`, ale na poziomie dysku zmodyfikowanych bloków jest znacznie więcej. Wynika to ze specyfiki PostgreSQL: mechanizm MVCC nie nadpisuje wierszy w miejscu, tylko tworzy ich nowe wersje, zapis odbywa się całymi stronami 8 KB, a dodatkowo aktualizowane są nagłówki stron, dziennik transakcji (WAL) i metadane systemu plików `ext4`.

## 4. Kluczowa różnica: baza jawna vs. zaszyfrowana

Liczba zmienionych bloków w obu testach jest zbliżona, bo tryb XTS izoluje zmiany w obrębie sektorów. Zasadniczą różnicę widać jednak wewnątrz samych bloków – w bazie zaszyfrowanej zmienia się znacznie większy procent bajtów ze względu na efekt lawinowy szyfru AES. W praktyce oznacza to wysoką entropię danych, co utrudnia deduplikację i zwiększa rozmiar kopii przyrostowych na poziomie blokowym.

## 5. Kolejne kroki

- Wygenerowanie wykresów porównawczych na podstawie `wyniki.txt` i wstawienie ich do końcowego raportu.
- Opcjonalne uzupełnienie analizy statycznej o logi dynamiczne z `blktrace` / `blkparse` (pokazanie dokładnych adresów LBA i kolejności zapisów podczas wykonywania `UPDATE`).
