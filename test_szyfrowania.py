#!/usr/bin/env python3
"""
Automatyczny test: ile bajtów/sektorów zmienia sie na dysku po UPDATE 5 wierszy,
dla bazy jawnej vs. szyfrowanej wbudowanymi mechanizmami PostgreSQL (pgcrypto).

Uzycie (jako zwykly uzytkownik, nie root; w PATH musza byc initdb, pg_ctl, psql):
    python3 test_szyfrowania.py --mode plain
    python3 test_szyfrowania.py --mode pgcrypto
    python3 test_szyfrowania.py --mode both        # oba po kolei + porownanie

Co robi skrypt (bez recznych krokow):
  1. initdb w katalogu tymczasowym, start serwera
  2. tworzy tabele `klienci` i ladowanie N wierszy
  3. CHECKPOINT, stop, migawka katalogu danych (PRZED)
  4. start, UPDATE losowych 5 wierszy (te same id przy tym samym --seed), CHECKPOINT, stop
  5. migawka (PO), porownanie sektor po sektorze
"""
import argparse
import os
import random
import shutil
import subprocess
import tempfile

PORT = 54329
KEY = "klucz-testowy-123"


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


class Pg:
    def __init__(self, root):
        self.data = os.path.join(root, "pgdata")
        self.sock = root

    def initdb(self):
        run(["initdb", "-D", self.data, "-A", "trust", "--no-sync"],
            stdout=subprocess.DEVNULL)

    def start(self):
        opts = f"-p {PORT} -k {self.sock} -c listen_addresses='' -c fsync=on"
        run(["pg_ctl", "-D", self.data, "-o", opts, "-l",
             os.path.join(self.sock, "pg.log"), "-w", "start"],
            stdout=subprocess.DEVNULL)

    def stop(self):
        run(["pg_ctl", "-D", self.data, "-m", "fast", "-w", "stop"],
            stdout=subprocess.DEVNULL)

    def sql(self, q):
        run(["psql", "-h", self.sock, "-p", str(PORT), "-d", "postgres",
             "-v", "ON_ERROR_STOP=1", "-q", "-c", q])


def snapshot(src, dst):
    if os.path.exists(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst)


def setup_sql(mode, rows):
    if mode == "plain":
        return f"""
        CREATE TABLE klienci (id serial PRIMARY KEY, imie text, email text, telefon text);
        INSERT INTO klienci (imie, email, telefon)
        SELECT 'Imie' || g, 'user' || g || '@example.com', '+48' || (500000000 + g)
        FROM generate_series(1, {rows}) g;
        """
    # pgcrypto: szyfrowanie kolumn (PGP symetryczne) wewnatrz bazy
    return f"""
    CREATE EXTENSION pgcrypto;
    CREATE TABLE klienci (id serial PRIMARY KEY, imie text, email bytea, telefon bytea);
    INSERT INTO klienci (imie, email, telefon)
    SELECT 'Imie' || g,
           pgp_sym_encrypt('user' || g || '@example.com', '{KEY}'),
           pgp_sym_encrypt('+48' || (500000000 + g), '{KEY}')
    FROM generate_series(1, {rows}) g;
    """


def update_sql(mode, ids):
    lst = ",".join(map(str, ids))
    if mode == "plain":
        return (f"UPDATE klienci SET email = 'zmienione' || id || '@example.com', "
                f"telefon = '+48' || (600000000 + id) WHERE id IN ({lst});")
    return (f"UPDATE klienci SET "
            f"email = pgp_sym_encrypt('zmienione' || id || '@example.com', '{KEY}'), "
            f"telefon = pgp_sym_encrypt('+48' || (600000000 + id), '{KEY}') "
            f"WHERE id IN ({lst});")


def scope_of(rel):
    if rel.startswith("base" + os.sep):
        return "base"
    if rel.startswith("pg_wal" + os.sep):
        return "pg_wal"
    return "inne"


def compare(before, after, sector=512):
    """Porownanie plikow wspolnych sektor po sektorze; wynik per zakres."""
    res = {s: dict(sectors=0, changed=0, changed_bytes=0, pct_sum=0.0)
           for s in ("base", "pg_wal", "inne")}
    for dirpath, _, files in os.walk(before):
        for name in files:
            p1 = os.path.join(dirpath, name)
            rel = os.path.relpath(p1, before)
            p2 = os.path.join(after, rel)
            if not os.path.isfile(p2) or name == "postmaster.pid":
                continue
            r = res[scope_of(rel)]
            with open(p1, "rb") as f1, open(p2, "rb") as f2:
                while True:
                    b1, b2 = f1.read(sector), f2.read(sector)
                    if not b1 or not b2:
                        break
                    r["sectors"] += 1
                    if b1 != b2:
                        diff = sum(x != y for x, y in zip(b1, b2))
                        r["changed"] += 1
                        r["changed_bytes"] += diff
                        r["pct_sum"] += 100.0 * diff / len(b1)
    return res


def run_mode(mode, rows, nupd, seed, keep):
    root = tempfile.mkdtemp(prefix=f"pgtest_{mode}_")
    pg = Pg(root)
    try:
        pg.initdb()
        pg.start()
        pg.sql(setup_sql(mode, rows))
        pg.sql("CHECKPOINT;")
        pg.stop()
        before = os.path.join(root, "before")
        snapshot(pg.data, before)

        ids = random.Random(seed).sample(range(1, rows + 1), nupd)
        pg.start()
        pg.sql(update_sql(mode, ids))
        pg.sql("CHECKPOINT;")
        pg.stop()
        after = os.path.join(root, "after")
        snapshot(pg.data, after)

        res = compare(before, after)
        print(f"\n=== tryb: {mode} | zmienione id: {sorted(ids)} ===")
        print(f"{'zakres':8} {'sektory':>9} {'zmienione':>10} {'bajty zm.':>10} {'sr. % w sektorze':>17}")
        for scope, r in res.items():
            avg = r["pct_sum"] / r["changed"] if r["changed"] else 0.0
            print(f"{scope:8} {r['sectors']:>9} {r['changed']:>10} "
                  f"{r['changed_bytes']:>10} {avg:>16.1f}%")
        return res
    finally:
        if os.path.exists(os.path.join(pg.data, "postmaster.pid")):
            pg.stop()
        if keep:
            print(f"(katalog zachowany: {root})")
        else:
            shutil.rmtree(root, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["plain", "pgcrypto", "both"], default="both")
    ap.add_argument("--rows", type=int, default=100000)
    ap.add_argument("--updates", type=int, default=5)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--keep", action="store_true", help="nie usuwaj katalogow tymczasowych")
    a = ap.parse_args()
    modes = ["plain", "pgcrypto"] if a.mode == "both" else [a.mode]
    for m in modes:
        run_mode(m, a.rows, a.updates, a.seed, a.keep)


if __name__ == "__main__":
    main()
