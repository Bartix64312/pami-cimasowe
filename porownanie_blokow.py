#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
porownanie_blokow.py - jak bardzo zmieniaja sie bloki 8 KB po UPDATE
w tabeli jawnej (heap) i szyfrowanej pg_tde (tde_heap).

Co robi (wszystko samo, bez recznych krokow):
  1. laczy sie z baza (przez psql) i dla kazdej proby tworzy swieze kopie
     tabeli zrodlowej: bench_plain (heap) i bench_tde (tde_heap),
     robi VACUUM + CHECKPOINT i zapisuje plik tabeli (migawka PRZED),
  2. wykonuje UPDATE N wartosci (N = 5, 10, 20, ... 1000), rozrzuconych po
     calej tabeli (spread), obok siebie (clustered) albo rownomiernie (even),
     te same wiersze i te same nowe wartosci dla obu tabel,
  3. robi CHECKPOINT, zapisuje migawke PO i porownuje plik strona po stronie
     (8 KB): ile stron sie zmienilo, jaki jest dystans Hamminga (bity) miedzy
     strona przed i po, jak zmiany rozkladaja sie wewnatrz strony,
     ile WAL wygenerowal UPDATE,
  4. liczy metryki lokalnosci (rozmieszczenia zmienionych stron w pliku),
  5. powtarza kazda konfiguracje kilka razy, zapisuje CSV i rysuje wykresy.

Uzycie (z konta, ktore jest superuserem bazy, np. postgres z peer auth):
    sudo -u postgres python3 porownanie_blokow.py all --out /tmp/wyniki_blokow
    python3 porownanie_blokow.py plot --out /tmp/wyniki_blokow   # same wykresy

Wymagania: psql w PATH, numpy, matplotlib. Baza z setup.md (tde_lab,
tabela zrodlowa plain_faker z kolumnami id i phone).
Analizowany jest tylko glowny plik tabeli (main fork), bez indeksow, FSM i VM.
"""
import argparse
import csv
import math
import os
import random
import re
import shlex
import subprocess
import sys
import time
from collections import defaultdict

import numpy as np

PAGE = 8192            # rozmiar strony PostgreSQL
SEGMENTS = 8           # profil wewnatrz strony: 8 odcinkow po 1 KiB
TABLES = {"plain": "bench_plain", "tde": "bench_tde"}
RUN_FIELDS = ["repeat", "N", "pattern", "table", "seed", "pages_before",
              "pages_after", "pages_modified", "pages_appended", "bits_total",
              "bytes_total", "mean_hamming", "mean_bytes_frac",
              "mean_span_frac", "wal_bytes", "extents", "fragmentation",
              "span_frac", "density"]
PAGE_FIELDS = (["repeat", "N", "pattern", "table", "page", "kind",
                "hamming_bits", "changed_bytes", "first", "last"]
               + [f"seg{i}" for i in range(SEGMENTS)])


# ----------------------------------------------------------------- baza (psql)
class Db:
    def __init__(self, dbname, psql_args):
        self.cmd = ["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1",
                    "-d", dbname] + psql_args

    def run(self, sql):
        r = subprocess.run(self.cmd, input=sql, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"psql zwrocil blad:\n{r.stderr.strip()}\n"
                               f"--- SQL ---\n{sql[:400]}")
        return r.stdout.strip()


def ident(name):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        sys.exit(f"Niedozwolona nazwa: {name!r}")
    return name


def make_table(db, table, am, source, fillfactor):
    db.run(f"""
DROP TABLE IF EXISTS {table};
CREATE TABLE {table} (LIKE {source}) USING {am}
    WITH (autovacuum_enabled = off, fillfactor = {fillfactor});
INSERT INTO {table} SELECT * FROM {source} ORDER BY id;
VACUUM {table};
CHECKPOINT;
""")


def read_main_fork(db, table):
    hexstr = db.run("SELECT encode(pg_read_binary_file("
                    f"pg_relation_filepath('{table}')), 'hex');")
    data = bytes.fromhex(hexstr)
    if len(data) % PAGE:
        raise RuntimeError(f"Plik {table} ma rozmiar niepodzielny przez {PAGE}")
    return data


def do_update(db, table, col, ids, vals, commit_each):
    """Zwraca liczbe bajtow WAL wygenerowanych przez UPDATE."""
    sql = "SELECT pg_current_wal_lsn() AS lsn0 \\gset\n"
    if commit_each:   # kazdy wiersz w osobnej transakcji (autocommit)
        sql += "".join(f"UPDATE {table} SET {col} = '{v}' WHERE id = {i};\n"
                       for i, v in zip(ids, vals))
    else:             # jedno zapytanie
        values = ",".join(f"({i},'{v}')" for i, v in zip(ids, vals))
        sql += (f"WITH u AS (UPDATE {table} AS t SET {col} = v.val "
                f"FROM (VALUES {values}) AS v(id, val) WHERE t.id = v.id "
                f"RETURNING 1) SELECT count(*) FROM u;\n")
    sql += "SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), :'lsn0');\n"
    lines = db.run(sql).splitlines()
    if not commit_each and int(lines[-2]) != len(ids):
        raise RuntimeError(f"UPDATE zmienil {lines[-2]} wierszy, "
                           f"a mial {len(ids)}")
    return int(float(lines[-1]))


# ------------------------------------------------------------- wybor wierszy
def pick_ids(all_ids, n, pattern, rng):
    m = len(all_ids)
    if pattern == "spread":        # losowo z calej tabeli
        return rng.sample(all_ids, n)
    if pattern == "clustered":     # n kolejnych wierszy (sasiednie strony)
        start = rng.randrange(0, m - n + 1)
        return all_ids[start:start + n]
    if pattern == "even":          # rowny krok, losowe przesuniecie
        step = m / n
        off = rng.random() * step
        return [all_ids[min(m - 1, int(off + k * step))] for k in range(n)]
    raise ValueError(pattern)


def new_values(n, rng):
    return ["+48 " + "".join(rng.choice("0123456789") for _ in range(9))
            for _ in range(n)]


# ------------------------------------------------------- porownanie plikow
def compare_pages(before, after):
    n0, n1 = len(before) // PAGE, len(after) // PAGE
    if n1 < n0:
        raise RuntimeError("Plik po zmianach jest krotszy niz przed")
    A = np.frombuffer(before, np.uint8).reshape(n0, PAGE)
    B = np.frombuffer(after, np.uint8)[:n0 * PAGE].reshape(n0, PAGE)
    X = A ^ B
    nz = X != 0
    pages = []
    for p in np.nonzero(nz.any(axis=1))[0]:
        pos = np.nonzero(nz[p])[0]
        pages.append(dict(
            page=int(p),
            bits=int(np.unpackbits(X[p]).sum()),     # dystans Hamminga (bity)
            bytes=int(pos.size),
            first=int(pos[0]), last=int(pos[-1]),
            segs=nz[p].reshape(SEGMENTS, -1).mean(axis=1).tolist()))
    return dict(n0=n0, n1=n1, pages=pages, appended=list(range(n0, n1)))


def locality(pages, total):
    """Metryki rozmieszczenia zmienionych stron (liczone dla stron
    zmodyfikowanych w miejscu; strony dopisane na koncu pliku sa zawsze
    jednym ciaglym odcinkiem).
      extents       - liczba ciaglych odcinkow zmienionych stron
      fragmentation - (extents-1)/(n-1): 0 = jeden odcinek, 1 = kazda strona osobno
      span_frac     - jaka czesc pliku obejmuje zakres od pierwszej do ostatniej
      density       - n / zakres: 1 = zmienione strony stoja jedna przy drugiej
    """
    pages = sorted(pages)
    n = len(pages)
    if n == 0:
        return dict(extents=0, fragmentation=0.0, span_frac=0.0, density=0.0)
    extents = 1 + sum(1 for a, b in zip(pages, pages[1:]) if b - a > 1)
    span = pages[-1] - pages[0] + 1
    return dict(extents=extents,
                fragmentation=0.0 if n == 1 else (extents - 1) / (n - 1),
                span_frac=span / total, density=n / span)


def summarize(cmp, wal):
    pg = cmp["pages"]
    m = len(pg)
    mean = (lambda f: sum(f(p) for p in pg) / m) if m else (lambda f: 0.0)
    row = dict(pages_before=cmp["n0"], pages_after=cmp["n1"],
               pages_modified=m, pages_appended=len(cmp["appended"]),
               bits_total=sum(p["bits"] for p in pg),
               bytes_total=sum(p["bytes"] for p in pg),
               mean_hamming=mean(lambda p: p["bits"] / (PAGE * 8)),
               mean_bytes_frac=mean(lambda p: p["bytes"] / PAGE),
               mean_span_frac=mean(lambda p: (p["last"] - p["first"] + 1) / PAGE),
               wal_bytes=wal)
    row.update(locality([p["page"] for p in pg], cmp["n0"]))
    return row


# ------------------------------------------------------------ zbieranie danych
def read_done(path):
    if not os.path.exists(path):
        return set()
    with open(path, newline="", encoding="utf-8") as f:
        return {(r["repeat"], r["N"], r["pattern"], r["table"])
                for r in csv.DictReader(f)}


def collect(a):
    os.makedirs(a.out, exist_ok=True)
    runs_path = os.path.join(a.out, "runs.csv")
    pages_path = os.path.join(a.out, "pages.csv")
    done = read_done(runs_path) if a.resume else set()
    if not a.resume:
        for pth in (runs_path, pages_path):
            if os.path.exists(pth):
                os.remove(pth)

    db = Db(a.db, shlex.split(a.psql_args))
    src, col = ident(a.source), ident(a.column)
    print("Polaczono z:", db.run("SELECT version();").split(",")[0])
    all_ids = [int(x) for x in db.run(f"SELECT id FROM {src} ORDER BY id").split()]
    sizes = [int(x) for x in a.sizes.split(",")]
    patterns = a.patterns.split(",")
    print(f"Tabela zrodlowa {src}: {len(all_ids)} wierszy; zmieniana kolumna: {col}")

    new_runs = not os.path.exists(runs_path)
    new_pages = not os.path.exists(pages_path)
    fr = open(runs_path, "a", newline="", encoding="utf-8")
    fp = open(pages_path, "a", newline="", encoding="utf-8")
    wr = csv.DictWriter(fr, RUN_FIELDS)
    wp = csv.DictWriter(fp, PAGE_FIELDS)
    if new_runs:
        wr.writeheader()
    if new_pages:
        wp.writeheader()

    ams = {"plain": "heap", "tde": a.enc_am}
    total = a.repeats * len(sizes) * len(patterns) * 2
    k = 0
    t0 = time.time()
    try:
        for rep in range(a.repeats):
            for n in sizes:
                if n > len(all_ids):
                    print(f"Pomijam N={n} (tabela ma {len(all_ids)} wierszy)")
                    k += len(patterns) * 2
                    continue
                for pat in patterns:
                    seed = f"{a.seed}-{n}-{pat}-{rep}"
                    rng = random.Random(seed)       # te same wiersze i wartosci
                    ids = pick_ids(all_ids, n, pat, rng)   # dla obu tabel
                    vals = new_values(n, rng)
                    for tname in ("plain", "tde"):
                        k += 1
                        key = (str(rep), str(n), pat, tname)
                        if key in done:
                            continue
                        table = TABLES[tname]
                        make_table(db, table, ams[tname], src, a.fillfactor)
                        if tname == "tde" and a.enc_am == "tde_heap":
                            enc = db.run(f"SELECT pg_tde_is_encrypted('{table}'::regclass);")
                            if enc != "t":
                                sys.exit(f"{table} nie jest szyfrowana (pg_tde_is_encrypted={enc})")
                        before = read_main_fork(db, table)
                        wal = do_update(db, table, col, ids, vals, a.commit_each)
                        db.run("CHECKPOINT;")
                        after = read_main_fork(db, table)
                        cmp = compare_pages(before, after)
                        row = summarize(cmp, wal)
                        for p in cmp["pages"]:
                            wp.writerow(dict(
                                repeat=rep, N=n, pattern=pat, table=tname,
                                page=p["page"], kind="m", hamming_bits=p["bits"],
                                changed_bytes=p["bytes"], first=p["first"],
                                last=p["last"],
                                **{f"seg{i}": round(s, 4) for i, s in enumerate(p["segs"])}))
                        for p in cmp["appended"]:
                            wp.writerow(dict(repeat=rep, N=n, pattern=pat,
                                             table=tname, page=p, kind="a"))
                        fp.flush()
                        row.update(repeat=rep, N=n, pattern=pat, table=tname, seed=seed)
                        wr.writerow(row)
                        fr.flush()
                        eta = (time.time() - t0) / k * (total - k)
                        print(f"[{k}/{total}] powt.{rep + 1} N={n:<4} {pat:<9} {tname:<5} "
                              f"stron zmien.={row['pages_modified']:<4} dopisanych={row['pages_appended']:<3} "
                              f"Hamming={row['mean_hamming']:.3f} WAL={wal // 1024} KiB "
                              f"(ok. {eta / 60:.1f} min do konca)")
    finally:
        fr.close()
        fp.close()
        if not a.keep:
            db.run("\n".join(f"DROP TABLE IF EXISTS {t};" for t in TABLES.values()))
    print(f"Zapisano: {runs_path}, {pages_path}")


# ------------------------------------------------------------------ wykresy
def load_csv(path):
    def conv(v):
        for t in (int, float):
            try:
                return t(v)
            except ValueError:
                pass
        return v
    with open(path, newline="", encoding="utf-8") as f:
        return [{k: conv(v) for k, v in r.items()} for r in csv.DictReader(f)]


STYLE = {"plain": dict(color="#4C78A8", marker="o", ms=7, label="jawna (heap)"),
         "tde": dict(color="#E45756", marker="x", ms=8, label="pg_tde (tde_heap)")}
LS = {"spread": "-", "clustered": "--", "even": ":"}
PL = {"spread": "rozrzucone", "clustered": "obok siebie", "even": "równomiernie"}


def print_summary(runs):
    g = defaultdict(list)
    for r in runs:
        g[(r["pattern"], r["N"], r["table"])].append(r)
    avg = lambda rs, f: sum(f(r) for r in rs) / len(rs)
    print("\nPodsumowanie (srednie z powtorzen): stron zmienionych / Hamming "
          "(udzial zmienionych bitow) / WAL KiB")
    print(f"{'wzorzec':<10}{'N':>6} | {'jawna':^28} | {'pg_tde':^28}")
    for pat, n in sorted({(k[0], k[1]) for k in g}):
        cells = []
        for t in ("plain", "tde"):
            rs = g.get((pat, n, t))
            cells.append("-" if not rs else
                         f"{avg(rs, lambda r: r['pages_modified']):7.1f} {avg(rs, lambda r: r['mean_hamming']):7.3f} "
                         f"{avg(rs, lambda r: r['wal_bytes']) / 1024:9.0f}")
        print(f"{pat:<10}{n:>6} | {cells[0]:^28} | {cells[1]:^28}")


def plot_all(a):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import cm
    from matplotlib.colors import LogNorm

    runs = load_csv(os.path.join(a.out, "runs.csv"))
    pages = load_csv(os.path.join(a.out, "pages.csv"))
    if not runs:
        sys.exit("Brak danych w runs.csv - najpierw uruchom: run")
    print_summary(runs)

    patterns = [p for p in ("spread", "clustered", "even")
                if any(r["pattern"] == p for r in runs)]
    ngroups = defaultdict(list)
    for r in runs:
        ngroups[(r["table"], r["pattern"], r["N"])].append(r)
    xs = sorted({r["N"] for r in runs})
    nrep = max(r["repeat"] for r in runs) + 1

    def line_panel(ax, fn, ylabel, title, logy=False):
        for pat in patterns:
            for t in ("plain", "tde"):
                m, s = [], []
                for n in xs:
                    v = [fn(r) for r in ngroups.get((t, pat, n), [])]
                    m.append(np.mean(v) if v else np.nan)
                    s.append(np.std(v) if v else np.nan)
                m, s = np.array(m), np.array(s)
                st = STYLE[t]
                ax.plot(xs, m, ls=LS[pat], color=st["color"], marker=st["marker"],
                        ms=st["ms"], mfc="none" if t == "tde" else st["color"],
                        label=f"{st['label']}, {PL[pat]}")
                ax.fill_between(xs, m - s, m + s, color=st["color"], alpha=0.12, lw=0)
        ax.set_xscale("log")
        if logy:
            ax.set_yscale("log")
        ax.set_xlabel("liczba zmienionych wartości N")
        ax.set_ylabel(ylabel)
        ax.set_title(title, fontsize=10)
        ax.grid(alpha=0.25)
        ax.spines[["top", "right"]].set_visible(False)

    def save(fig, name):
        fig.suptitle(f"(średnia ± odch. std. z {nrep} powtórzeń; linie jawna/pg_tde mogą się pokrywać)",
                     fontsize=8, y=0.995)
        fig.tight_layout()
        path = os.path.join(a.out, name)
        fig.savefig(path, dpi=150)
        plt.close(fig)
        print("zapisano", path)

    # 1. ile stron (8 KB) sie zmienilo
    fig, ax = plt.subplots(1, 3, figsize=(16, 4.6))
    line_panel(ax[0], lambda r: r["pages_modified"], "strony 8 KB",
               "Strony zmodyfikowane w miejscu", logy=True)
    line_panel(ax[1], lambda r: r["pages_appended"], "strony 8 KB",
               "Strony dopisane na końcu pliku (nowe wersje wierszy)", logy=False)
    line_panel(ax[2], lambda r: (r["pages_modified"] + r["pages_appended"]) / r["N"],
               "strony na jedną zmianę", "Wzmocnienie zapisu: dotknięte strony / N", logy=True)
    ax[0].legend(fontsize=7)
    save(fig, "blok_01_zmienione_strony.png")

    # 2. jak bardzo zmienily sie bloki (Hamming)
    fig, ax = plt.subplots(1, 3, figsize=(16, 4.6))
    line_panel(ax[0], lambda r: r["mean_hamming"],
               "udział zmienionych bitów (0-1)",
               "Dystans Hamminga strony przed/po,\nśrednio na zmodyfikowaną stronę")
    ax[0].legend(fontsize=7)
    mod = [p for p in pages if p["kind"] == "m"]
    bins = np.linspace(0, 0.6, 31)
    for t in ("plain", "tde"):
        h = [p["hamming_bits"] / (PAGE * 8) for p in mod if p["table"] == t]
        if h:
            w = np.ones(len(h)) / len(h)
            ax[1].hist(h, bins=bins, weights=w, histtype="step", lw=2,
                       color=STYLE[t]["color"], label=STYLE[t]["label"])
    ax[1].set_yscale("log")
    ax[1].set_xlabel("udział zmienionych bitów w stronie")
    ax[1].set_ylabel("udział stron")
    ax[1].set_title("Rozkład dystansu Hamminga po zmodyfikowanych stronach", fontsize=10)
    ax[1].legend(fontsize=8)
    ax[1].grid(alpha=0.25)
    for t in ("plain", "tde"):
        prof = [np.mean([p[f"seg{i}"] for p in mod if p["table"] == t] or [np.nan])
                for i in range(SEGMENTS)]
        ax[2].plot(range(SEGMENTS), prof, color=STYLE[t]["color"], marker=STYLE[t]["marker"],
                   ms=STYLE[t]["ms"], mfc="none" if t == "tde" else STYLE[t]["color"],
                   label=STYLE[t]["label"])
    ax[2].set_xticks(range(SEGMENTS))
    ax[2].set_xticklabels([f"{i}-{i + 1} KiB" for i in range(SEGMENTS)], fontsize=7, rotation=30)
    ax[2].set_ylabel("udział zmienionych bajtów")
    ax[2].set_title("Profil wewnątrz strony (średnio po zmodyfikowanych stronach)", fontsize=10)
    ax[2].legend(fontsize=8)
    ax[2].grid(alpha=0.25)
    for x in ax[1:]:
        x.spines[["top", "right"]].set_visible(False)
    save(fig, "blok_02_hamming.png")

    # 3. lacznie bajtow i WAL
    fig, ax = plt.subplots(1, 2, figsize=(11, 4.6))
    line_panel(ax[0], lambda r: r["bytes_total"] / 1024, "KiB",
               "Łącznie zmienionych bajtów w plikach tabeli", logy=True)
    line_panel(ax[1], lambda r: r["wal_bytes"] / 1024, "KiB",
               "WAL wygenerowany przez UPDATE", logy=True)
    ax[0].legend(fontsize=7)
    save(fig, "blok_03_bajty_i_wal.png")

    # 4. metryki lokalnosci
    fig, ax = plt.subplots(1, 3, figsize=(16, 4.6))
    line_panel(ax[0], lambda r: r["fragmentation"], "0 = jeden odcinek, 1 = każda osobno",
               "Fragmentacja: (odcinki-1)/(strony-1)")
    line_panel(ax[1], lambda r: r["span_frac"], "udział pliku",
               "Zasięg: od pierwszej do ostatniej zmienionej strony")
    line_panel(ax[2], lambda r: r["density"], "1 = strony jedna przy drugiej",
               "Gęstość: zmienione strony / zasięg")
    ax[0].legend(fontsize=7)
    save(fig, "blok_04_lokalnosc.png")

    # 5. mapa rozmieszczenia zmienionych stron w pliku
    map_n = [int(x) for x in a.map_n.split(",") if int(x) in xs] or [xs[len(xs) // 2]]
    rep = 0
    cmap, norm = cm.plasma, LogNorm(5e-4, 0.5, clip=True)   # skala log: 0,05% ... 50% bitów
    by_key = defaultdict(list)
    for p in pages:
        by_key[(p["repeat"], p["N"], p["pattern"], p["table"])].append(p)
    rows_idx = {(r["repeat"], r["N"], r["pattern"], r["table"]): r for r in runs}
    fig, axes = plt.subplots(len(map_n), 1, figsize=(13, 2.3 * len(map_n) + 1.2), squeeze=False)
    for ax, n in zip(axes[:, 0], map_n):
        labels, lines = [], []
        width = max([r["pages_after"] for r in runs if r["N"] == n] or [1])
        for pat in patterns:
            for t in ("plain", "tde"):
                run = rows_idx.get((rep, n, pat, t))
                if not run:
                    continue
                line = np.ones((width, 3))
                line[:run["pages_after"]] = 0.92                       # strona bez zmian
                for p in by_key[(rep, n, pat, t)]:
                    line[p["page"]] = ((0.17, 0.63, 0.17) if p["kind"] == "a"
                                       else cmap(norm(p["hamming_bits"] / (PAGE * 8)))[:3])
                lines.append(line)
                labels.append(f"{STYLE[t]['label']}, {PL[pat]}")
        ax.imshow(np.array(lines), aspect="auto", interpolation="nearest")
        ax.set_yticks(range(len(labels)))
        ax.set_yticklabels(labels, fontsize=8)
        ax.set_title(f"N = {n} zmian (powtórzenie {rep + 1})", fontsize=10, loc="left")
        ax.set_xlabel("numer strony 8 KB w pliku tabeli" if ax is axes[-1, 0] else "")
    cax = fig.add_axes([0.93, 0.15, 0.012, 0.7])
    fig.colorbar(cm.ScalarMappable(norm, cmap), cax=cax,
                 label="udział zmienionych bitów (Hamming, skala log.)")
    fig.text(0.5, 0.005, "szary = strona bez zmian, zielony = strona dopisana na końcu pliku",
             ha="center", fontsize=8)
    fig.subplots_adjust(left=0.2, right=0.9, top=0.95, bottom=0.09, hspace=0.6)
    path = os.path.join(a.out, "blok_05_mapa_blokow.png")
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print("zapisano", path)


# --------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Porownanie zmian blokow 8 KB: heap vs pg_tde",
                                 formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("cmd", choices=["run", "plot", "all"],
                    help="run = zbierz dane, plot = narysuj wykresy z CSV, all = oba")
    ap.add_argument("--db", default="tde_lab")
    ap.add_argument("--source", default="plain_faker", help="tabela zrodlowa (kolumna id + dane)")
    ap.add_argument("--column", default="phone", help="zmieniana kolumna tekstowa")
    ap.add_argument("--enc-am", default="tde_heap", help="access method tabeli szyfrowanej")
    ap.add_argument("--sizes", default="5,10,20,50,100,200,500,1000")
    ap.add_argument("--patterns", default="spread,clustered", help="spread, clustered, even")
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--seed", default="1")
    ap.add_argument("--fillfactor", type=int, default=100)
    ap.add_argument("--commit-each", action="store_true",
                    help="kazda zmiana w osobnej transakcji (domyslnie jedno UPDATE)")
    ap.add_argument("--psql-args", default="", help='dodatkowe opcje psql, ze znakiem =: --psql-args="-h 127.0.0.1 -U postgres"')
    ap.add_argument("--out", default="wyniki_blokow")
    ap.add_argument("--resume", action="store_true", help="dokoncz przerwany przebieg")
    ap.add_argument("--keep", action="store_true", help="nie usuwaj tabel bench_*")
    ap.add_argument("--map-n", default="10,100,1000", help="N pokazywane na mapie blokow")
    a = ap.parse_args()
    if a.cmd in ("run", "all"):
        collect(a)
    if a.cmd in ("plot", "all"):
        plot_all(a)


if __name__ == "__main__":
    main()
