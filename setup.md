# Environment setup for PostgreSQL block analysis

| Component | Version |
|---|---|
| OS | Ubuntu 24.04.5 LTS, noble |
| Server | Percona Server for PostgreSQL 18.7.1 |
| Encryption extension | pg_tde 2.2.2, reported by `pg_extension` as 2.2 |
| Data generator | pgfaker 0.0.3, built with pgrx 0.16.1 |

## 1. Design decisions

### Why Percona

pg_tde is not a pure extension. Table encryption needs hooks in the storage manager and WAL encryption needs hooks in the WAL read and write path. Community PostgreSQL does not expose them, so Percona ships a patched server.

> Therefore, pg_tde currently works only with the Percona Server for PostgreSQL - a binary replacement of community PostgreSQL and included in Percona Distribution for PostgreSQL.

Source: [Percona pg_tde architecture](https://docs.percona.com/pg-tde/architecture/index.html)

> pg_tde relies on a slightly modified version of the SMGR API.

Source: [Encryption architecture](https://docs.percona.com/pg-tde/architecture/encryption-architecture.html#storage-manager-smgr-api)

> The requirement to use Percona Server for PostgreSQL for pg_tde comes from the fact that to make TDE possible, we have to hook into the Storage Manager (SMGR) API, which allows PostgreSQL extensions to integrate custom storage managers and the Write Ahead Logging (WAL) Read/Write API to hook into WAL read and write functions.

Source: [Techzine, quoting a Percona engineer](https://www.techzine.eu/blogs/data-management/132795/percona-offers-clear-view-into-transparent-data-encryption)

The same hooks sit below the heap layer. That is why block level behavior can be measured on a stock looking `heap` table and a `tde_heap` table in one cluster.

## 2. Prerequisites

This guide assumes a fresh system. Upstream PostgreSQL packages must not be present.

> Remove any upstream PostgreSQL packages (postgresql-*) that may already be installed on Debian or other apt-based systems. These packages conflict with Percona Server for PostgreSQL and with the standalone `pg_tde` package.

Source: [Install pg_tde on Debian or Ubuntu](https://docs.percona.com/pg-tde/apt.html#preconditions)

### Build prerequisites for pgfaker

pgfaker is not packaged. It is built from source, which needs a Rust toolchain and the pgrx build tool

System packages. `libclang-dev` is needed because pgrx generates the PostgreSQL bindings with bindgen, which loads libclang.

```bash
sudo apt-get update
sudo apt-get install -y build-essential libreadline-dev zlib1g-dev flex bison \
    libxml2-dev libxslt-dev libssl-dev libxml2-utils xsltproc ccache pkg-config \
    libclang-dev git curl
```

rustup installs the Rust toolchain and cargo, the Rust build tool and package manager.

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
source "$HOME/.cargo/env"
cargo --version
```

cargo-pgrx is the cargo subcommand that builds and installs PostgreSQL extensions written in Rust. The version must equal the pgrx version pinned in the pgfaker `Cargo.toml`, which is 0.16.1.

```bash
cargo install cargo-pgrx --version 0.16.1 --locked
cargo pgrx --version
```

Expected output is `cargo-pgrx 0.16.1`.


## 3. Install Percona PostgreSQL 18 with pg_tde

```bash
sudo apt-get install -y wget gnupg2 curl lsb-release
wget https://repo.percona.com/apt/percona-release_latest.$(lsb_release -sc)_all.deb
sudo dpkg -i percona-release_latest.$(lsb_release -sc)_all.deb
sudo percona-release setup ppg-18
sudo apt-get update
sudo apt-get install -y percona-postgresql-18 percona-pg-tde18 percona-postgresql-contrib percona-postgresql-server-dev-18
```

- `percona-release` enables the Percona Distribution for PostgreSQL 18 repository. 
- `percona-postgresql-18` is the patched server
- `percona-pg-tde18` is the extension 
- `percona-postgresql-contrib` pulls the standard contrib set. 
The Percona guide uses the generic release package and `percona-release enable-only ppg-18`. 

## 4. Create the cluster and load pg_tde

If the packages did not create a cluster, so create one. initdb reports that data page checksums are enabled, which means every page carries a checksum in its header.

```bash
sudo pg_createcluster 18 main --start
sudo pg_lsclusters
sudo -u postgres psql -X -c "SELECT version();"
```

> The pg_tde extension requires additional shared memory. You need to configure PostgreSQL to preload it at startup.

Source: [Configure pg_tde](https://docs.percona.com/pg-tde/setup.html)

```bash
sudo -u postgres psql -X -c "ALTER SYSTEM SET shared_preload_libraries = 'pg_tde';"
sudo pg_ctlcluster 18 main restart
sudo -u postgres psql -X -c "ALTER SYSTEM SET pg_tde.cipher = 'aes_256';"
sudo pg_ctlcluster 18 main restart
sudo -u postgres psql -X -c "SHOW pg_tde.cipher;"
```

The cipher defaults to 128 bit. Set it to 256 before creating any encrypted table.

> A string variable that selects the cipher (encryption algorithm). Currently, the supported values are aes_128 and aes_256, corresponding to AES 128-bit and 256-bit key lengths, respectively.

Source: [GUC variables, pg_tde.cipher](https://docs.percona.com/pg-tde/variables.html)

## 5. Configure keys

pg_tde uses two key levels. Internal keys encrypt the data and live in `$PGDATA/pg_tde`. A principal key encrypts the internal keys and normally lives in an external KMS. Here the principal key lives in a local file.

> This setup is intended for development and stores the keys, unencrypted, in a data file you specify.

Source: [Keyring file configuration](https://docs.percona.com/pg-tde/global-key-provider-configuration/keyring.html)

The key file therefore sits on the same disk as the data.

```bash
sudo -u postgres createdb tde_lab
sudo -u postgres psql -X -d tde_lab -c "CREATE EXTENSION pg_tde;"
sudo install -d -o postgres -g postgres -m 0700 /var/lib/postgresql/18/pg_tde-keys
```

```sql
-- sudo -u postgres psql -X -d tde_lab
SELECT pg_tde_add_database_key_provider_file(
    'lab_keyring',
    '/var/lib/postgresql/18/pg_tde-keys/tde_lab.per'
);
SELECT pg_tde_create_key_using_database_key_provider('lab_master_key', 'lab_keyring');
SELECT pg_tde_set_key_using_database_key_provider('lab_master_key', 'lab_keyring');

SELECT pg_tde_key_info();
SELECT pg_tde_verify_key();
```

In order, the calls register the file as a provider for this database, generate a principal key inside it and make that key the active one. `pg_tde_key_info` should return `lab_master_key` with provider `lab_keyring`.

## 6. Install pgfaker

[pgfaker](https://github.com/rustprooflabs/pgfaker) is a pgrx extension that exposes fake data generators as SQL functions. Its `Cargo.toml` pins `pgrx = "=0.16.1"` and defaults to the `pg18` feature, so install that pgrx version.

```bash
git clone https://github.com/rustprooflabs/pgfaker.git
cd pgfaker
cargo pgrx init --pg18 /usr/lib/postgresql/18/bin/pg_config
cargo pgrx install --release --pg-config /usr/lib/postgresql/18/bin/pg_config --sudo
```

`percona-postgresql-server-dev-18` provides headers and `pg_config` for the Percona build.


```bash
sudo -u postgres psql -X -d tde_lab -c "CREATE EXTENSION pgfaker;"
sudo -u postgres psql -X -d tde_lab -c "SELECT pgfaker.company(), pgfaker.email(), pgfaker.phone();"
```

If `CREATE EXTENSION pgfaker` reports that the extension is not available, fix ownership and permissions of the installed files.

```bash
sudo chown root:root /usr/share/postgresql/18/extension/pgfaker.control \
    /usr/share/postgresql/18/extension/pgfaker--0.0.3.sql \
    /usr/lib/postgresql/18/lib/pgfaker.so
sudo chmod 644 /usr/share/postgresql/18/extension/pgfaker.control \
    /usr/share/postgresql/18/extension/pgfaker--0.0.3.sql
sudo chmod 755 /usr/lib/postgresql/18/lib/pgfaker.so
```


## 7. WAL encryption

Without this step the WAL under `pg_wal` stays in plaintext even for encrypted tables.

> Now WAL files start to be encrypted for both encrypted and unencrypted tables.

Source: [Configure WAL encryption](https://docs.percona.com/pg-tde/wal-encryption.html)

WAL uses a server key from a global provider, separate from the per database key. The key directory from section 5 is reused. Function reference: [Functions](https://docs.percona.com/pg-tde/functions.html).

```sql
-- sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d tde_lab
SELECT pg_tde_add_global_key_provider_file(
    'wal_keyring',
    '/var/lib/postgresql/18/pg_tde-keys/wal_global.per'
);
SELECT pg_tde_create_key_using_global_key_provider('wal_master_key', 'wal_keyring');
SELECT pg_tde_set_server_key_using_global_key_provider('wal_master_key', 'wal_keyring');
SELECT pg_tde_server_key_info();
ALTER SYSTEM SET pg_tde.wal_encrypt = 'on';
```

Creating the key is not enough. Until the set call runs, `pg_tde_server_key_info` returns empty fields and `pg_tde_verify_server_key` fails with `principal key not configured for current database`. After the set call, `pg_tde_server_key_info` should return `wal_master_key` with provider `wal_keyring`. The variable needs a restart.

```bash
sudo pg_ctlcluster 18 main restart
sudo -u postgres psql -X -d tde_lab -c "SHOW pg_tde.wal_encrypt;"
```

The lab runs with `archive_mode = off` and no `restore_command`, so the Percona requirement to use `pg_tde_archive_decrypt` and `pg_tde_restore_encrypt` for archiving and recovery does not apply. Keep archiving off.

The setting is not retroactive.

> The setting only controls writes so that only WAL writes are encrypted when WAL encryption is enabled. This means that WAL files can contain both encrypted and unencrypted data, depending on what the status of this variable was when writing the data.

Source: [Encryption architecture](https://docs.percona.com/pg-tde/architecture/encryption-architecture.html#wal-encryption-functionality)

## 8. Create the test tables

The encrypted table is created with `LIKE`, so the structure is identical. The rows are copied from the plain table, so the content is identical too. `CHECKPOINT` forces dirty buffers to disk so the files reflect the current state.

```sql
-- sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d tde_lab
DROP TABLE IF EXISTS encrypted_faker, plain_faker;

CREATE TABLE plain_faker USING heap AS
SELECT
    n AS id,
    pgfaker.company()           AS company,
    pgfaker.person_first_name() AS first_name,
    pgfaker.person_last_name()  AS last_name,
    pgfaker.person_prefix()     AS prefix,
    pgfaker.person_suffix()     AS suffix,
    pgfaker.email()             AS email,
    pgfaker.phone()             AS phone,
    pgfaker.slogan()            AS slogan,
    pgfaker.username()          AS username,
    pgfaker.domain()            AS domain
FROM generate_series(1, 10000) AS n;

CREATE TABLE encrypted_faker (LIKE plain_faker) USING tde_heap;
INSERT INTO encrypted_faker SELECT * FROM plain_faker;

ANALYZE plain_faker;
ANALYZE encrypted_faker;
CHECKPOINT;
```

Verify encryption status, identical content and size.

```sql
SELECT c.relname, am.amname, pg_tde_is_encrypted(c.oid::regclass) AS encrypted,
       pg_relation_size(c.oid) AS bytes
FROM pg_class c JOIN pg_am am ON am.oid = c.relam
WHERE c.oid IN ('public.plain_faker'::regclass, 'public.encrypted_faker'::regclass);

SELECT count(*) AS differing_rows FROM (
    (SELECT * FROM plain_faker EXCEPT ALL SELECT * FROM encrypted_faker)
    UNION ALL
    (SELECT * FROM encrypted_faker EXCEPT ALL SELECT * FROM plain_faker)
) d;
```

Expected: `plain_faker` is `heap` and not encrypted, `encrypted_faker` is `tde_heap` and encrypted, `differing_rows` is 0.

Locate the physical files.

```bash
PGDATA=$(sudo -u postgres psql -XAt -d tde_lab -c "SHOW data_directory")
PLAIN_FILE="$PGDATA/$(sudo -u postgres psql -XAt -d tde_lab -c "SELECT pg_relation_filepath('public.plain_faker')")"
TDE_FILE="$PGDATA/$(sudo -u postgres psql -XAt -d tde_lab -c "SELECT pg_relation_filepath('public.encrypted_faker')")"
sudo stat -c '%n: %s bytes' "$PLAIN_FILE" "$TDE_FILE"
sudo xxd -l 1024 "$PLAIN_FILE"
sudo xxd -l 1024 "$TDE_FILE"
```

## 9. Encryption modes used by this setup

> pg_tde currently uses the following encryption algorithms:
>
> - AES-128-CBC, AES-256-CBC for encrypting database files; encrypted with internal keys
> - AES-128-CTR, AES-256-CTR for WAL encryption; encrypted with internal keys
> - AES-128-GCM, AES-256-GCM for encrypting internal keys; encrypted with the principal key

Source: [Encryption architecture, Encryption algorithm](https://docs.percona.com/pg-tde/architecture/encryption-architecture.html#encryption-algorithm)

With `pg_tde.cipher = 'aes_256'` from section 4, the effective modes are:

| Data | Mode | Key |
|---|---|---|
| Table, index and TOAST files of `tde_heap` tables | AES-256-CBC | internal key per file |
| WAL, after section 8 | AES-256-CTR | internal key from the server key |
| Internal keys stored in `$PGDATA/pg_tde` | AES-256-GCM | principal key |

Every relation file has its own key, so the same plaintext in `plain_faker` and `encrypted_faker` never produces related ciphertext.

> Internal keys are used for specific database files: each file with a different Object Identifier (OID) has a different internal key.

Source: [Encryption architecture, Two-key hierarchy](https://docs.percona.com/pg-tde/architecture/encryption-architecture.html#two-key-hierarchy)

Scope, from the documentation:

> User data in tables using the extension, including associated TOAST data. The table metadata (column names, data types, etc.) is not encrypted.

> Write-Ahead Log (WAL) data for the entire database cluster. This includes WAL data in encrypted and non-encrypted tables.

Source: [Encrypted data scope](https://docs.percona.com/pg-tde/index/tde-encrypts.html)

The mode tags the table through the access method.

> The tde_heap access method is functionally identical to the heap access method. This allows pg_tde to distinguish between encrypted (tde_heap) and non-encrypted (heap) tables.

Source: [Encryption architecture, Encryption workflow](https://docs.percona.com/pg-tde/architecture/encryption-architecture.html#encryption-workflow)

## 10. Not specified by the documentation

The Percona documentation names the algorithms but does not state how the CBC IV is derived or how far chaining reaches inside an 8 kB page. That decides how many bytes change on disk after a one row update.

An older Percona blog post makes two claims about the on-disk layout.

> Compared to the basic unencrypted table, the encrypted table has one additional fork ending with the “.tde” extension, which contains encryption metadata.

> only the actual tuple data gets encrypted, and the tuple headers remain unencrypted.

Source: [Using the Transparent Data Encryption Extension PG_TDE With PostgreSQL](https://www.percona.com/blog/using-the-transparent-data-encryption-extension-pg_tde-with-postgresql/)

## References

- [pg_tde documentation index](https://docs.percona.com/pg-tde/index.html)
- [Install pg_tde on Debian or Ubuntu](https://docs.percona.com/pg-tde/apt.html)
- [Configure pg_tde](https://docs.percona.com/pg-tde/setup.html)
- [Keyring file configuration](https://docs.percona.com/pg-tde/global-key-provider-configuration/keyring.html)
- [Configure WAL encryption](https://docs.percona.com/pg-tde/wal-encryption.html)
- [Encryption architecture](https://docs.percona.com/pg-tde/architecture/encryption-architecture.html)
- [Encrypted data scope](https://docs.percona.com/pg-tde/index/tde-encrypts.html)
- [GUC variables](https://docs.percona.com/pg-tde/variables.html)
- [Functions](https://docs.percona.com/pg-tde/functions.html)
- [Limitations of pg_tde](https://docs.percona.com/pg-tde/index/tde-limitations.html)
- [pgfaker](https://github.com/rustprooflabs/pgfaker)
