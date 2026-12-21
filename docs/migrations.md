# App schema migrations

The engine creates the tables your models need when it starts (`create_all`), and never alters one. A release that
changes a model (a new column, a new enum value, a renamed field) carries the change as SQL you write, in
`migrations/`, and the host applies it to the database before the release starts. tuvl does not generate these
files from your models: write each one, additive changes included.

## Writing them

- One folder, `migrations/` at the project root, holding `*.sql` files directly (subfolders are not read; `tuvl ship`
  lists one that holds `.sql` files as skipped).
- A name has letters, digits, `.`, `_` and `-` only, and the files apply in the byte order of their names: number
  them (`0001_add_note.sql`) or date them (`2026-12-10_add_note.sql`). Digits sort before letters, and capitals
  before small letters. A new file must sort after every file a database has applied already.
- An applied file never changes (its sha256 is recorded): put a fix in a new file.
- Each file is sent to PostgreSQL whole, as one script, and its record is appended to it, so the file and its record
  commit in one transaction: a file that fails leaves no change and no record. Statements are not split, so a
  `DO $$ … $$` block is fine.
- A new enum value cannot be used in the transaction that adds it. Use it in a later file, or put `COMMIT;` between
  the `ALTER TYPE … ADD VALUE` and its first use.
- Statements that refuse to run in a transaction block (`CREATE INDEX CONCURRENTLY`, `VACUUM`) are not supported in
  this version.
- A file may control its own transactions (`BEGIN; … COMMIT;`); its record then commits just after it, so such a
  file must be safe to run again (`IF NOT EXISTS`, `ADD VALUE IF NOT EXISTS`). A file that opens a transaction and
  does not close it is rolled back and stops the run.
- Migrations run before the new release starts, so before it creates its new tables: a migration must not touch a
  table that only the new models create. The new release creates that table when it starts.
- **A migration must keep the previous release working.** Between the migrations and the switch-over the previous
  release still serves, on the new schema, and a host may roll back to it after a migration has run. So add first
  (new tables, nullable columns or columns with a default, new enum values) and remove or rename only in a later
  release, once no running release needs the old shape. A rename is two releases: add the new column and copy the
  data, move the code to it, then drop the old one.

```sql
-- 1.4.0 / 0007_add_display_name.sql: 1.3.0 ignores the new column and keeps working
ALTER TABLE customer ADD COLUMN IF NOT EXISTS display_name text;
UPDATE customer SET display_name = name WHERE display_name IS NULL;

-- 1.5.0 / 0008_drop_customer_name.sql: no running release reads "name" any more
ALTER TABLE customer DROP COLUMN IF EXISTS name;
```

`tuvl ship --format bundle` carries the files and lists them in the manifest (`migrations`: name and sha256 in apply
order; see [bundles](bundles.md#bundle-manifestjson)). Container images and archives do not carry the folder yet: run
the command from a checkout of the release.

## Running them

At every deploy, the first one included: apply the new release's migrations, then start the new release.

```bash
tuvl db migrate -d .                                   # a project directory
tuvl db migrate --bundle dist/app-1.4.0.tuvlpkg \
  --verify-key sign.pub --decrypt-key host.key --env-file prod.env
```

It connects to the project's primary datasource, as the engine does, and runs no `create_all`. With `--bundle`
the key options, `TUVL_BUNDLE_VERIFY_KEY` / `TUVL_BUNDLE_DECRYPT_KEY` and `--env-file` work as for
[`tuvl serve app --bundle`](bundles.md#serving-a-bundle), with the same environment.

- The pending files run in order, each once; a second run finds nothing to do. The first file that fails stops the
  run with its name, its line when the database gives one, and the database's message (never the SQL); the files
  before it stay applied. Fix the cause and run again.
- **A new database:** when the engine has never started on it (no `tuvl_system_runs` table), nothing runs and every
  file is recorded as applied: the first start creates the current tables, on which the files would fail.
- **A database migrated by other means before** (SQL applied by hand): `--mark-applied NAME` records the files up to
  and including `NAME` without running them. Do it once, then run `tuvl db migrate` as usual.
- `--dry-run` says what would run or be recorded and changes nothing.
- **A rollback does not undo a migration.** There are no down files: going back to the previous release leaves the
  schema as the migrations made it, which is why each one must keep that release working (see
  [Writing them](#writing-them)). To undo a change, write a new forward file.
- One run at a time per database: a run holds a PostgreSQL advisory lock, and a second one tries again for up to
  120 seconds, then fails. Each file runs on a new connection. The lock belongs to a session, so connect to the
  server directly or through a pooler in session mode, not one in transaction mode.

The table `tuvl_system_migrations` keeps one row per file: `name`, `sha256`, `applied_at`, `seconds` (empty for a
file recorded without running) and `engine_version`.

### From Python

A host that manages releases itself calls the runner directly, as the app's own database role:

```python
from tuvl.bundle import BundleRuntime
from tuvl.core import migrations

prepared = BundleRuntime.prepare(bundle_path, verify_key=verify_pub, decrypt_key=decrypt_priv,
                                 preimport_agents=False)
try:
    report = await migrations.apply(
        connect,                                      # async () -> a new asyncpg connection
        prepared.extract_dir / migrations.FOLDER,
        prepared.migrations,                          # [{"name", "sha256"}] in apply order
    )
finally:
    prepared.cleanup()
```

`apply()` returns a `Report`: `applied` (the files run), `recorded` (the files recorded without running) and `fresh`
(the engine had never started on the database). It raises `MigrationError` with a stable `code`
(`migration_failed`, `migration_changed`, `migration_out_of_order`, `migration_lock_timeout`, …), the file's `name`,
the `sqlstate` and the files `applied` before it stopped. `mark_applied(connect, listed, through=NAME)` records
without running; both take `dry_run=True` and `lock_seconds=`. `plan(listed, applied)` is the check alone: the
pending names, or the error.
