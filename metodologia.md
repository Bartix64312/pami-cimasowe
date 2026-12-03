# Metodologia i wyniki wstępne

## 1. Metodologia

Aby wyniki były wiarygodne i nie zawierały szumu z systemu operacyjnego, skopiowaliśmy naszą bazę PostgreSQL 16 na odizolowane, 300-megabajtowe obrazy dysków. Wszystkie porównania wykonaliśmy na wyłączonej bazie danych po wymuszeniu `CHECKPOINT`, dzięki czemu mamy pewność, że wszystkie dane z pamięci RAM zostały zapisane na dysku.

## 2. Wybór trybu szyfrowania

Przeanalizowaliśmy tryby szyfrowania blokowego (ECB, CBC, XTS, CTR/GCM). Do testów praktycznych wybraliśmy AES-XTS (przez LUKS), ponieważ jest to obecny standard przemysłowy dla dysków – w przeciwieństwie do ECB ukrywa wzorce danych, a w przeciwieństwie do CBC nie propaguje zmian na kolejne bloki aż do końca sektora.

### Dlaczego XTS pasuje do szyfrowania dysku

XTS nie jest „najbezpieczniejszym trybem w ogóle”, tylko trybem najlepiej dopasowanym do ograniczeń dysku. Sektor ma stały rozmiar (512 B lub 4 KB), więc szyfrogram musi mieć tyle samo bajtów co dane jawne – nie ma miejsca na dodatkowy wektor IV, nonce ani znacznik uwierzytelniający. Każdy sektor trzeba też móc odczytać i zapisać niezależnie od pozostałych.

- **ECB** – ten sam blok danych zawsze daje ten sam szyfrogram, więc wzorce w danych pozostają widoczne.
- **CBC** – wymaga wektora IV i łączy bloki w łańcuch, więc zmiana jednego bloku zmienia wszystkie następne w sektorze. Przy przewidywalnym IV jest podatny na ataki typu watermarking i wymaga dodatków (np. ESSIV).
- **CTR i GCM** – dla każdego zapisu wymagają nowego, niepowtarzalnego nonce. Przy nadpisywaniu tego samego sektora bez miejsca na zapisanie nowego nonce użyłoby się go ponownie, a wtedy po zestawieniu dwóch szyfrogramów można odczytać różnicę między danymi. GCM dodatkowo potrzebuje miejsca na znacznik uwierzytelniający, którego sektor nie ma.
- **XTS** – w roli nonce używa numeru sektora (tzw. tweak) i numeru bloku w sektorze. Te same dane w innym miejscu dysku dają inny szyfrogram, niczego nie trzeba dodatkowo zapisywać, każdy sektor szyfruje się niezależnie, a rozmiar danych się nie zmienia.

Ograniczenia XTS: tryb nie uwierzytelnia danych, więc zmodyfikowanie szyfrogramu nie zostanie wykryte (po odszyfrowaniu w tym miejscu pojawią się losowe bajty), a przy nadpisaniu sektora widać, które 16-bajtowe bloki się zmieniły. Mocniejsze uwierzytelnianie dają tryby takie jak GCM, ale kosztem miejsca, którego na dysku brakuje.

## 3. Szyfrowanie w PostgreSQL – co jest wbudowane, a czego nie ma

Standardowy (community) PostgreSQL 16 nie ma wbudowanego szyfrowania danych zapisanych na dysku (TDE): pliki danych, indeksy i dziennik WAL są zapisywane jawnie. Wbudowane są tylko dwa mechanizmy związane z bezpieczeństwem: szyfrowanie połączenia (SSL/TLS), które chroni dane w ruchu między klientem a serwerem, oraz przechowywanie haseł użytkowników w postaci skrótów (`scram-sha-256`). Żaden z nich nie chroni samych plików bazy.

Dlatego każde porównanie „baza jawna vs. zaszyfrowana” dotyczy rozwiązania dodanego z zewnątrz. W projekcie rozważyliśmy trzy podejścia:

- **szyfrowanie dysku (LUKS, AES-XTS)** – działa pod bazą danych, szyfruje każdy sektor, a PostgreSQL o tym nie wie;
- **szyfrowanie kolumn rozszerzeniem `pgcrypto`** – dostarczane razem z PostgreSQL (pakiet `postgresql-contrib`), ale nieużywane domyślnie; szyfruje wybrane wartości w tabelach;
- **pełne TDE w forkach i rozszerzeniach** (np. Percona `pg_tde`, EDB) – wymaga dodatkowej instalacji spoza podstawowej dystrybucji, więc nie było częścią testów.

## 4. Test automatyczny z szyfrowaniem na poziomie PostgreSQL (`pgcrypto`)

Aby uniknąć ręcznego powtarzania kroków i różnic czasowych między zrzutami, przygotowaliśmy skrypt `test_szyfrowania.py`, który wykonuje cały test automatycznie, osobno dla bazy jawnej (`plain`) i szyfrowanej (`pgcrypto`):

1. tworzy tymczasową instancję PostgreSQL (`initdb`) i ładuje tabelę `klienci`,
2. wymusza `CHECKPOINT`, zatrzymuje bazę i robi zrzut katalogu danych (stan „przed”),
3. uruchamia bazę, wykonuje `UPDATE` 5 losowych wierszy – te same `id` w obu trybach dzięki stałemu ziarnu losowania – i ponownie wymusza `CHECKPOINT`,
4. zatrzymuje bazę, robi drugi zrzut (stan „po”),
5. porównuje oba zrzuty sektor po sektorze (512 B) i rozdziela wynik na dane tabel (`base`), dziennik WAL (`pg_wal`) i resztę plików.

W trybie `pgcrypto` kolumny `email` i `telefon` są szyfrowane funkcją `pgp_sym_encrypt`, a zmieniane wiersze są szyfrowane ponownie przy `UPDATE`. Ponieważ obie wersje przechodzą dokładnie tę samą procedurę, nie ma już rozbieżności wynikającej z tego, że jedna z baz działała dłużej między zrzutami.

### Wyniki pojedynczego przebiegu

| zakres | zmienione sektory (jawna / pgcrypto) | zmienione bajty (jawna / pgcrypto) | śr. % zmienionych bajtów w sektorze (jawna / pgcrypto) |
|---|---|---|---|
| dane (`base`) | 273 / 276 | 7516 / 7757 | 5,4% / 5,5% |
| WAL (`pg_wal`) | 177 / 180 | 50 922 / 60 533 | 56,2% / 65,7% |
| inne | 177 / 181 | 7677 / 7753 | 8,5% / 8,4% |

Łącznie zmieniło się 66 115 bajtów w bazie jawnej i 76 043 bajty w bazie z `pgcrypto`, czyli około 15% więcej, przy niemal identycznej liczbie zmienionych sektorów (627 wobec 637). Wartości między kolejnymi uruchomieniami nieznacznie się różnią, bo w WAL i metadanych zapisują się dodatkowe dane tła, dlatego do raportu warto uśrednić kilka przebiegów.

Szyfrowanie na poziomie kolumn działa inaczej niż szyfrowanie dysku: zmieniają się bajty konkretnych zaszyfrowanych wartości, a nie cały sektor, więc nie widać tu efektu lawinowego znanego z AES-XTS. Największa różnica występuje w dzienniku WAL, który zapisuje nowe, dłuższe zaszyfrowane wartości.

## 5. Co się dzieje pod spodem w PostgreSQL

Zmieniliśmy tylko 5 komórek w tabeli `klienci`, ale na poziomie dysku zmodyfikowanych bloków jest znacznie więcej. Wynika to ze specyfiki PostgreSQL: mechanizm MVCC nie nadpisuje wierszy w miejscu, tylko tworzy ich nowe wersje, zapis odbywa się całymi stronami 8 KB, a dodatkowo aktualizowane są nagłówki stron, dziennik transakcji (WAL) i metadane systemu plików `ext4`.

## 6. Kluczowa różnica: baza jawna vs. zaszyfrowana

Liczba zmienionych bloków w obu testach jest zbliżona, bo tryb XTS szyfruje 16-bajtowe bloki niezależnie, więc zmiana nie wychodzi poza sektor, w którym nastąpiła. Efekt lawinowy dotyczy całego 16-bajtowego bloku: zmiana jednego bajtu zmienia cały jego szyfrogram. Zasadniczą różnicę widać jednak wewnątrz samych bloków – w bazie zaszyfrowanej zmienia się znacznie większy procent bajtów ze względu na efekt lawinowy szyfru AES. W praktyce oznacza to wysoką entropię danych, co utrudnia deduplikację i zwiększa rozmiar kopii przyrostowych na poziomie blokowym.

## 7. Analiza statystyczna i wykresy porównawcze

Na koniec zrobiliśmy z naszych pomiarów analizę statystyczną i trzy wykresy porównawcze. Najważniejszy wniosek widać na pierwszym wykresie: po zaszyfrowaniu bazy w trybie AES-XTS średni procent zmienionych bajtów wewnątrz zmodyfikowanego sektora 512 B skoczył z niecałych 19% do prawie 46% – czyli wzrósł niemal dwa i pół razy. Przełożyło się to na ponad 65% więcej zmienionych bajtów na całym obrazie dysku – 279 kilobajtów wobec 169 w bazie nieszyfrowanej. To jest właśnie ten efekt lawinowy szyfru AES.

### Wykres 3 – liczba zmienionych bloków

Na trzecim wykresie widać, że w bazie nieszyfrowanej zmieniło się trochę więcej samych bloków. Wynika to z tego, że między zrzutami `plain` baza działała o kilka minut dłużej i w tle zapisały się dodatkowe operacje systemowe. Mimo mniejszej liczby bloków w wersji zaszyfrowanej, objętość zmienionych bajtów była tam znacznie większa, co jeszcze mocniej potwierdza wpływ szyfrowania.

## 8. Analiza dynamiczna (`blktrace`)

Uzupełniliśmy to jeszcze o śledzenie operacji dyskowych w locie przez `blktrace` i `blkparse`. I tu wyszła bardzo ciekawa rzecz: na poziomie samego ruchu I/O szyfrowanie nie dokłada narzutu rozmiarowego – w obu testach system odczytał dokładnie 1828 KiB i zapisał niemal tyle samo, około 540–544 KiB. Widać jednak, co robi pod spodem warstwa `dm-crypt`: wszystkie zapisy przechwytuje wątek `dmcrypt_write`, adresy sektorów są przesunięte dokładnie o rozmiar nagłówka LUKS2, czyli 16 megabajtów, a jądro rzadziej łączy sąsiednie zapisy – mieliśmy 29 złączeń zamiast 37.

## 9. Podsumowanie

Podsumowując: `blktrace` pokazał, że AES-XTS nie zwiększa samej objętości zapisów na dysk, ale analiza binarna udowodniła, że przez efekt lawinowy drastycznie rośnie zmienność bajtów wewnątrz bloków – co w praktyce obciąża kopie przyrostowe i utrudnia deduplikację.

Porównanie z szyfrowaniem kolumn (`pgcrypto`) pokazuje, że miejsce szyfrowania ma duże znaczenie: szyfrowanie całego sektora (LUKS, AES-XTS) powoduje wyraźny wzrost zmienności bajtów w blokach, a szyfrowanie pojedynczych wartości w PostgreSQL zwiększa ją tylko umiarkowanie, głównie w dzienniku WAL. Ponieważ standardowy PostgreSQL nie ma wbudowanego szyfrowania plików (TDE), wybór rozwiązania zależy od wymagań: pełna ochrona dysku, ochrona wybranych kolumn albo pełne TDE z dodatkowych rozszerzeń.
