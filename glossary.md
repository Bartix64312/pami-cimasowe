# PostgreSQL 18 + pg_tde - Quick Reference

## 1. General Terms

| Term | Definition |
|---|---|
| Table access method | Defines how a table stores and reads rows. Built-in: `heap`; pg_tde: `tde_heap`. Listed in `pg_am`. |
| bindgen | Generates Rust bindings from C headers. Used by pgrx; requires libclang. |
| Cluster | One data directory managed by one server instance, containing multiple databases. |
| Checkpoint | Flushes dirty buffers to data files and writes a checkpoint record to WAL. Forced with `CHECKPOINT`. |
| Contrib | Optional extensions distributed with PostgreSQL. |
| Relation | Table, index, sequence or other catalog object tracked in pg_class system catalog. |
| PostgreSQL extension | Add-on installed with `CREATE EXTENSION`; typically contains a control file, SQL scripts and optional shared library. |
| Control file | Extension metadata file (`.control`). |
| SQL script | Extension installation or upgrade script. |
| Fork | Separate file belonging to a relation: `main`, `fsm`, `vm` or `init`. |
| `main` | Main relation data fork. |
| `fsm` | Free Space Map; tracks available page space. |
| `vm` | Visibility Map; tracks page visibility and freezing status. |
| `init` | Initialization fork used by unlogged tables. |
| GUC | Grand Unified Configuration; PostgreSQL configuration setting. |
| Heap | Default table storage method; unordered rows in 8 KB pages. |
| Hook | Function pointer allowing an extension to intercept server behavior. |
| Internal key | Encrypts a relation file or WAL data; protected by a principal key. |
| Key provider | Source of principal keys, such as a file or external KMS. |
| KMS | Key Management Service; stores and manages encryption keys. |
| LSN | Log Sequence Number; 64-bit WAL position displayed as hexadecimal `X/Y`. Stored in page headers. |
| OID | Object identifier; numeric ID of a catalog object. |
| PGDATA | PostgreSQL cluster data directory. |
| pg_config | Reports PostgreSQL installation paths and build settings. |
| pgrx | Rust framework for building PostgreSQL extensions. |
| Principal key | Encrypts internal keys; stored in a key provider. |
| Server key | Principal key used to encrypt the internal WAL key. |
| relfilenode | Physical file identifier of a relation; not necessarily its OID. |
| shared_preload_libraries | Libraries loaded at server startup; changes require restart. |
| SMGR | Storage Manager API; handles relation file reads, writes and extensions. |
| TDE | Transparent Data Encryption; encrypts data at rest and decrypts it on read. |
| TOAST | Stores oversized column values out of line in associated TOAST tables. |
| Tuple | One physical row version. |
| WAL | Write-Ahead Log; records changes before corresponding data pages are written. |
| `heap` | Default PostgreSQL table access method. |
| `pg_am` | System catalog listing table and index access methods. |
| libclang | C/C++ parsing library used by bindgen. |
| Postgres database | Logical container for schemas and database objects. |
| Postgres schema | Namespace containing tables, functions and other objects. |
| Postgres server instance | Running server process group managing one cluster. |
| Postgres multi-server setup | Multiple server instances managing separate clusters. |
| File OID | Identifier used by pg_tde to associate an internal key with a file. |
| `initdb` | Initializes a new PostgreSQL cluster. |


## 2. Key Hierarchy

| Key | Encrypts | Stored in | Protection |
|---|---|---|---|
| Principal key | Internal relation keys | Key provider | Provider-specific |
| Server key | Internal WAL key | Global key provider | Provider-specific |
| Internal relation key | Table, index and TOAST files | `$PGDATA/pg_tde` | AES-256-GCM |
| Internal WAL key | WAL | `$PGDATA/pg_tde` | AES-256-GCM |

**Algorithms with `pg_tde.cipher = 'aes_256'`:**

| Data | Algorithm |
|---|---|
| `tde_heap` table, index and TOAST files | AES-256-CBC |
| WAL | AES-256-CTR |
| Internal keys | AES-256-GCM |

## 3. Command Reference

### Shell and packaging

| Command | Purpose |
|---|---|
| `dpkg -i file.deb` | Install local Debian package. |
| `percona-release setup ppg-18` | Enable Percona PostgreSQL 18 repository. |
| `apt-get install -y pkg` | Install package. |
| `install -d -o U -g G -m MODE DIR` | Create directory with ownership and permissions. |
| `sudo -u postgres CMD` | Run command as OS user `postgres`. |
| `pg_createcluster 18 main --start` | Create and start cluster. |
| `pg_lsclusters` | List clusters and status. |
| `pg_ctlcluster 18 main restart` | Restart cluster. |
| `createdb NAME` | Create database. |

### psql options

| Option | Meaning |
|---|---|
| `-X` | Ignore `~/.psqlrc`. |
| `-A` | Unaligned output. |
| `-t` | Tuples only. |
| `-d NAME` | Connect to database. |
| `-c "SQL"` | Execute SQL and exit. |
| `-v ON_ERROR_STOP=1` | Stop on first SQL error. |

### SQL

| Statement | Purpose |
|---|---|
| `ALTER SYSTEM SET name = value` | Persist setting in `postgresql.auto.conf`. |
| `SHOW name` | Display setting. |
| `CREATE EXTENSION name` | Install extension in current database. |
| `CHECKPOINT` | Force checkpoint. |
| `ANALYZE table` | Update planner statistics. |
| `CREATE TABLE t (LIKE s) USING am` | Create table like `s` using access method `am`. |
| `pg_relation_filepath(regclass)` | Get relation file path. |
| `pg_relation_size(oid)` | Get main-fork size in bytes. |
| `EXCEPT ALL` | Multiset difference preserving duplicates. |

## 4. pg_tde Functions

| Function | Purpose |
|---|---|
| `pg_tde_add_database_key_provider_file(name, path)` | Register database file key provider. |
| `pg_tde_create_key_using_database_key_provider(key, provider)` | Create database principal key. |
| `pg_tde_set_key_using_database_key_provider(key, provider)` | Set active database principal key. |
| `pg_tde_key_info()` | Show active database principal key. |
| `pg_tde_verify_key()` | Verify database key. |
| `pg_tde_add_global_key_provider_file(name, path)` | Register global file key provider. |
| `pg_tde_create_key_using_global_key_provider(key, provider)` | Create global principal key. |
| `pg_tde_set_server_key_using_global_key_provider(key, provider)` | Set WAL server key. |
| `pg_tde_server_key_info()` | Show server key. |
| `pg_tde_verify_server_key()` | Verify server key. |
| `pg_tde_is_encrypted(regclass)` | Check relation encryption status. |

## 5. Settings Used

| Setting | Value | Restart | Effect |
|---|---|---|---|
| `shared_preload_libraries` | `pg_tde` | Yes | Load pg_tde at startup. |
| `pg_tde.cipher` | `aes_256` | Check version | Select AES key length; default is `aes_128`. |
| `pg_tde.wal_encrypt` | `on` | Yes | Encrypt new WAL writes; not retroactive. |

## 6. Paths

| Path | Content |
|---|---|
| `/var/lib/postgresql/18/main` | Cluster data directory (`PGDATA`). |
| `/etc/postgresql/18/main` | Cluster configuration. |
| `$PGDATA/postgresql.auto.conf` | Settings written by `ALTER SYSTEM`. |
| `$PGDATA/pg_wal` | WAL segments. |
| `$PGDATA/pg_tde` | pg_tde metadata and internal keys. |
| `$PGDATA/base/<db_oid>/<relfilenode>` | Relation files. |
| `/var/lib/postgresql/18/pg_tde-keys` | Lab key files (unencrypted). |
| `/usr/lib/postgresql/18/bin/pg_config` | PostgreSQL `pg_config`. |
| `/usr/lib/postgresql/18/lib` | Extension shared libraries. |
| `/usr/share/postgresql/18/extension` | Extension control and SQL files. |

## 7. Packages

| Package | Content |
|---|---|
| `percona-release` | Percona repository manager. |
| `percona-postgresql-18` | Percona PostgreSQL 18 server. |
| `percona-pg-tde18` | pg_tde extension. |
| `percona-postgresql-contrib` | Contrib extensions. |
| `percona-postgresql-server-dev-18` | Server headers and development files. |
| `libclang-dev` | libclang for bindgen/pgrx. |

## 8. Page Layout

**Standard page size: 8192 bytes.**

| Component | Size / Position | Contents |
|---|---|---|
| Page header | 24 bytes, beginning | LSN, checksum, flags and offsets. |
| Line pointers | 4 bytes each, grow forward | Tuple pointers. |
| Free space | Middle | Available space. |
| Tuples | Grow backward from end | Tuple headers and column data. |
| Special space | End, when used | Access-method-specific data. |
| pg_tde encryption | On disk | Encrypts relation page data, including page headers, line pointers and tuples. |
