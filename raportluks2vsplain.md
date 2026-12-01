# Raport Techniczny: Wpływ Szyfrowania LUKS2 na Operacje I/O

**Środowisko testowe:** PostgreSQL 16.15 / Ubuntu 24.04.5 LTS / Linux `ext4`  
**Algorytm szyfrowania:** AES-XTS (`aes-xts-plain64`, klucz 512-bitowy, LUKS2)  
**Narzędzia:** `blktrace`, `blkparse`, Python (`analiza.py`, `matplotlib`)  

---

## 1. Zestawienie Wyników Analizy Dynamicznej I/O (`blktrace` + `blkparse`)

| Parametr (`Total`) | Baza nieszyfrowana (`plain`) | Baza zaszyfrowana (`LUKS2`) | Różnica / Obserwacja |
| :--- | :---: | :---: | :--- |
| **Odczyty zakolejkowane (Reads Queued)** | 110 (1828 KiB) | 110 (1828 KiB) | Identyczna objętość |
| **Odczyty zakończone (Reads Completed)** | 132 (1828 KiB) | 140 (1828 KiB) | Identyczny wolumen KiB |
| **Zapisy zakolejkowane (Writes Queued)** | 86 (540 KiB) | 95 (544 KiB) | +4 KiB (+0,7%) |
| **Zapisy wysłane (Write Dispatches)** | 43 (540 KiB) | 52 (544 KiB) | +20,9% dyspozycji zapisu |
| **Zapisy zakończone (Writes Completed)** | 57 (540 KiB) | 74 (544 KiB) | Więcej operacji po `dm-crypt` |
| **Łączenie zapisów (Write Merges)** | 37 (148 KiB) | 29 (116 KiB) | Mniejsza scalalność (-21,6%) |
| **Przepustowość R / W** | 7030 KiB/s / 2076 KiB/s | 9881 KiB/s / 2940 KiB/s | Czas testu: ~0,18–0,26 s |
| **Liczba zdarzeń w logu (Events)** | 890 zdarzeń | 1168 zdarzeń | +31,2% (dodatkowy remap) |

---

## 2. Wnioski z Logów Blokowych

- **Brak narzutu rozmiarowego AES-XTS:** Szyfrowanie nie zwiększa fizycznej liczby bajtów przekazywanych na dysk (~540 KiB vs ~544 KiB). Tryb AES-XTS zachowuje strukturę 1:1.
- **Przechwytywanie przez warstwę `dm-crypt`:** Wszystkie operacje zapisu są przechwytywane przez wątek jądra `[dmcrypt_write/2]`, co powoduje wzrost zarejestrowanych zdarzeń (z 890 do 1168) na skutek remapowania z urządzenia wirtualnego na fizyczne.
- **Stałe przesunięcie LBA:** Zauważono stałe przesunięcie adresów sektorów o dokładnie **32 768 sektorów (16 MiB)**, co wynika z rozmiaru nagłówka LUKS2 na początku wolumenu.
- **Zmniejszenie efektywności Write Merging:** Narzut warstwy szyfrującej negatywnie wpływa na scalanie żądań sąsiadujących – liczba złączeń spadła z 37 (148 KiB) do 29 (116 KiB).

---

## 3. Statyczna Analiza Zmian Bajtowych i Efekt Lawinowy

### Rysunek 1: Średni % zmienionych bajtów w zmodyfikowanym bloku
![Intensywność zmian wewnątrz zmodyfikowanych bloków](wykres1_procent_zmian.png)

### Rysunek 2: Łączny wolumen zmodyfikowanych danych (KiB)
![Całkowita objętość zmienionych bajtów](wykres2_laczne_bajty.png)

### Rysunek 3: Liczba zmodyfikowanych bloków w zależności od rozmiaru okna
![Liczba zmodyfikowanych bloków w zależności od rozmiaru okna](wykres3_liczba_blokow.png)

---

## 4. Podsumowanie i Synteza Raportu

> **Kluczowa konkluzja:** Analiza dynamiczna (`blktrace`) dowodzi, że szyfrowanie AES-XTS nie zwiększa wolumenu operacji I/O na poziomie warstwy blokowej (~540 KiB vs 544 KiB), a jedynie wprowadza przesunięcie LBA (32 768 sektorów) i dodatkowy narzut procesowy `dmcrypt_write`. Dopiero statyczna analiza obrazu dysku ujawnia właściwy koszt kryptograficzny: efekt lawinowy AES powoduje wzrost całkowitej objętości zmienionych bajtów o **+65,3%** (z 168,7 KiB do 278,9 KiB) przy niemal 2,5-krotnym wzroście zagęszczenia zmian wewnątrz pojedynczego bloku (z 18,8% do 45,8%).