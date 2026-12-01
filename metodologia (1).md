# Metodologia i wyniki wstępne

## 1\. Metodologia

Aby wyniki były wiarygodne i nie zawierały szumu z systemu operacyjnego, skopiowaliśmy naszą bazę PostgreSQL 16 na odizolowane, 300-megabajtowe obrazy dysków. Wszystkie porównania wykonaliśmy na wyłączonej bazie danych po wymuszeniu `CHECKPOINT`, dzięki czemu mamy pewność, że wszystkie dane z pamięci RAM zostały zapisane na dysku.

## 2\. Wybór trybu szyfrowania

Przeanalizowaliśmy tryby szyfrowania blokowego (ECB, CBC, XTS, CTR/GCM). Do testów praktycznych wybraliśmy AES-XTS (przez LUKS), ponieważ jest to obecny standard przemysłowy dla dysków \- w przeciwieństwie do ECB ukrywa wzorce danych, a w przeciwieństwie do CBC nie propaguje zmian na kolejne bloki aż do końca sektora.

## 3\. Co się dzieje pod spodem w PostgreSQL

Zmieniliśmy tylko 5 komórek w tabeli `klienci`, ale na poziomie dysku zmodyfikowanych bloków jest znacznie więcej. Wynika to ze specyfiki PostgreSQL: mechanizm MVCC nie nadpisuje wierszy w miejscu, tylko tworzy ich nowe wersje, zapis odbywa się całymi stronami 8 KB, a dodatkowo aktualizowane są nagłówki stron, dziennik transakcji (WAL) i metadane systemu plików `ext4`.

## 4\. Kluczowa różnica: baza jawna vs. zaszyfrowana

Liczba zmienionych bloków w obu testach jest zbliżona, bo tryb XTS izoluje zmiany w obrębie sektorów. Zasadniczą różnicę widać jednak wewnątrz samych bloków – w bazie zaszyfrowanej zmienia się znacznie większy procent bajtów ze względu na efekt lawinowy szyfru AES. W praktyce oznacza to wysoką entropię danych, co utrudnia deduplikację i zwiększa rozmiar kopii przyrostowych na poziomie blokowym.

## 5\. Analiza statystyczna i wykresy porównawcze

Na koniec zrobiliśmy z naszych pomiarów analizę statystyczną i trzy wykresy porównawcze. Najważniejszy wniosek widać na pierwszym wykresie: po zaszyfrowaniu bazy w trybie AES-XTS średni procent zmienionych bajtów wewnątrz zmodyfikowanego sektora 512 B skoczył z niecałych 19% do prawie 46% – czyli wzrósł niemal dwa i pół razy. Przełożyło się to na ponad 65% więcej zmienionych bajtów na całym obrazie dysku – 279 kilobajtów wobec 169 w bazie nieszyfrowanej. To jest właśnie ten efekt lawinowy szyfru AES.

### Wykres 3 – liczba zmienionych bloków

Na trzecim wykresie widać, że w bazie nieszyfrowanej zmieniło się trochę więcej samych bloków. Wynika to z tego, że między zrzutami `plain` baza działała o kilka minut dłużej i w tle zapisały się dodatkowe operacje systemowe. Mimo mniejszej liczby bloków w wersji zaszyfrowanej, objętość zmienionych bajtów była tam znacznie większa, co jeszcze mocniej potwierdza wpływ szyfrowania.

## 6\. Analiza dynamiczna (`blktrace`)

Uzupełniliśmy to jeszcze o śledzenie operacji dyskowych w locie przez `blktrace` i `blkparse`. I tu wyszła bardzo ciekawa rzecz: na poziomie samego ruchu I/O szyfrowanie nie dokłada narzutu rozmiarowego – w obu testach system odczytał dokładnie 1828 KiB i zapisał niemal tyle samo, około 540–544 KiB. Widać jednak, co robi pod spodem warstwa `dm-crypt`: wszystkie zapisy przechwytuje wątek `dmcrypt_write`, adresy sektorów są przesunięte dokładnie o rozmiar nagłówka LUKS2, czyli 16 megabajtów, a jądro rzadziej łączy sąsiednie zapisy – mieliśmy 29 złączeń zamiast 37\.

## 7\. Podsumowanie

Podsumowując: `blktrace` pokazał, że AES-XTS nie zwiększa samej objętości zapisów na dysk, ale analiza binarna udowodniła, że przez efekt lawinowy drastycznie rośnie zmienność bajtów wewnątrz bloków – co w praktyce obciąża kopie przyrostowe i utrudnia deduplikację.

&nbsp;