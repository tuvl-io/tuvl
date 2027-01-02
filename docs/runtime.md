# Runtime and journal

tuvl 2.x runs every workflow on a **durable runner**: one deterministic loop that walks the graph,
invokes engines and records everything. There is no master process — any worker can continue any
run, because run state lives in Postgres, not in worker memory.

## Storage

| Table (`tuvl_system_` prefix) | Contents |
|---|---|
| `runs` | id, workflow name + content hash, status, trigger (`http`, `api`, `schedule:<slot>` or `schedule:<slot>:<tenant>`, `mcp`, `child:<key>` for a child run (`child:<agent>:<item>` for a `map` item), `tool` for a child started without a key, `dev`, `probe`, `test`), principal, tenant, parent run, current agent, lease owner + expiry, tokens used, output, error |
| `run_events` | The **journal**: append-only `(run_id, seq)` events with type, agent, payload, tokens and latency |
| `run_checkpoints` | The context after each completed agent — the resume state |
| `approvals` | Open human forms and tool-call approvals: run, agent, kind, payload, required group, expiry |
| `run_deltas` | The **live draft** of an agent's answer while it is still being written: text pieces and resets, written in batches by the worker and read by the event stream. Not part of the journal. Rows stay for a minute after the run ends (a client may still be reading the last pieces) and a sweep then removes them; a run that never finished loses them after a day |

On boot tuvl builds the indexes on the vector store, and `run_deltas (created_at)` for the draft sweep, including the partial indexes agent memory
uses (by `memory_key` and by `step`), and four on `runs`: the queued runs by age (`WHERE status = 'queued'`, so a claim reads
the head of the backlog instead of sorting it), a caller's runs and all runs by newest first (`GET /api/runs`), and a unique one on
`(workflow, trigger) WHERE trigger LIKE 'schedule:%'`, which makes a scheduled fire one run for good (a process that loses the race
is told it was already fired). They are built with
`CREATE INDEX CONCURRENTLY IF NOT EXISTS`, so upgrading a deployment with a large table does not block writes. One process builds them (an
advisory lock; the others skip) and an index an interrupted build left invalid is rebuilt.

Statuses: `queued`, `running`, `waiting_human`, `waiting_approval`, `paused`, `completed`, `failed`,
`aborted`, `compensated` (`compensating` while compensators run).

## Lifecycle

1. **Trigger** — HTTP route, `POST /api/workflows/{name}/runs`, schedule, MCP or a parent loop. The
   principal is verified, the input validated against `trigger.input`, and a run is queued.
2. **Sync path** (HTTP): the receiving process claims the run and executes it inline. If it ends
   within `trigger.http.sync_timeout` (default 30 s) the response is the end's `status`/`body`;
   otherwise `202` with `{ run_id, status_url, events_url, … }`, and the run keeps going.
3. **Async path:** workers claim queued runs with `SELECT … FOR UPDATE SKIP LOCKED` and hold a
   heartbeat-renewed **lease**.
4. **Per agent:** `agent_started` → engine → output validation → `agent_completed` + signal →
   checkpoint → route. The step's database writes commit in the same transaction as its checkpoint.
5. **Pause** (human form, tool approval, breakpoint, supervisor or operator): checkpoint, set the
   status, release the lease. A decision or resume re-queues the run; any worker continues from the
   last checkpoint.
6. **End:** `run_completed` with the end name and response; compensation if the end has
   `rollback: true`.

### Roles

`tuvl serve app --role all | api | worker` (Helm: `split: true`):

- `all` serves HTTP and executes the queue (default);
- `api` serves HTTP and only executes synchronous requests inline;
- `worker` executes the queue (and serves `/health` and `/ready`).

`--concurrency` bounds runs per process.

### Health and readiness

- `GET /health` is the **liveness** probe. It answers `503` only when the worker's poll loop, the scheduler or the
  webhook dispatcher (where this process runs them) has stopped, or has not come round for `TUVL_WORKER_STALL_SECONDS`
  (300): a restart helps then. A database outage does not fail it. In dev mode the body also carries `started`, the
  time the process started, so a client can tell when `tuvl dev` has restarted it.
- `GET /ready` is the **readiness** probe. It answers `503` before the runtime has started, while the primary database
  does not answer within two seconds, and once shutdown has begun, so the load balancer stops sending traffic first.
  In production the body says only `ready` or `unavailable`. The Helm chart's `readinessProbe` uses it and the
  `livenessProbe` uses `/health`.

The housekeeping sweeps (expiring approvals, draft and memory retention) run every 15 seconds, not before every claim.
A request or a parent run waiting for another run is woken by the commit that ends it when that happens in the same process,
and otherwise asks again after 20 ms, 40 ms, 80 ms ... up to once a second (it used to open a session every 20 to 250 ms).
A claim takes a crashed worker's runs (expired leases) first, then the oldest queued ones.

**Starting several replicas.** The schema is created and altered under one advisory lock, taken by trying it a few
times a second rather than waiting on it (a waiting session would hold a snapshot that another process's
`CREATE INDEX CONCURRENTLY` needs): replicas that boot together on an empty database find the tables made by the
first, and an up-to-date database is not altered at all (a column or index is added only after the catalog shows it
missing, so no replica takes the brief exclusive lock of an `ALTER TABLE` on every boot). A process that cannot get
the lock within two minutes stops with a message instead of hanging. A datasource without `ro_host` has **one**
connection pool, not a read and a write pool to the same server; with `ro_host` the reads use their own. If the
database cannot be reached at startup, in production the process exits with the error (the supervisor restarts it);
only `tuvl dev` also stops its reloader. In production, two workflows (or a workflow and a route) claiming one
`method path` stop the boot with the names; in development the later one is skipped and logged.
`TUVL_LLM_MAX_CONNECTIONS` (unset: no cap) bounds the connections the model client opens; calls past it wait.

A failing claim, sweep or heartbeat is logged and retried; it never ends the poll loop or the heartbeat for good. A
sweep that fails is skipped and the others still run. A heartbeat that fails is retried sooner than the lease runs
out. When the heartbeat finds that the run is no longer this worker's, or a whole lease passes without a good beat,
the running step is **cancelled** (`runtime.lease.cancelled`): carrying on would repeat its outside effects next to
the worker that owns the run now.

## Crash recovery

An expired lease makes a run claimable again (it keeps its status, `running` or `compensating`); the next claimer resumes from the last checkpoint and
re-executes the in-flight agent. Per-agent semantics are **at-least-once**, made safe by:

- `tool: db` on the primary datasource — writes commit with the checkpoint (exactly-once);
- `tool: http` — `idempotency: auto` sends a stable `Idempotency-Key`;
- `code` — `ctx.idempotency_key`, and `ctx.db` writes commit with the checkpoint;
- MCP and other external calls — at-least-once; give write/destructive ones a `compensate` (V015).
- a loop tool call a person approved runs **once**: its outcome is committed with the request (and the call's writes)
  before the loop goes on, and a later attempt of the step reads it back instead of calling again;
- a loop's `workflow:` tool starts its child under a key of the step, the tool and its arguments: the same call in a
  later attempt follows that child instead of starting another.

A human agent's idempotency key counts finished steps, so it is stable across suspend and resume.

## Transactions

| `spec.transaction` | Semantics | Constraints |
|---|---|---|
| `per_agent` (default) | Each agent's writes commit with its checkpoint. Cross-agent atomicity comes from compensation | — |
| `per_run` | One transaction for the whole run, each step in a savepoint; committed with the run's end, rolled back on failure. No checkpoints — a crash reruns the run | No `human`, approvals or async triggers; sync only (V021); no `parallel` (V042) |

## Compensation

Reaching an end with `rollback: true`, an unhandled `error`, or an abort runs the `compensate` agent
of every **completed** agent that declares one, in **reverse completion order**. A compensator reads its own declared
`inputs` from the run context. When every compensator succeeds, a failed run ends as `compensated`, an aborted run
stays `aborted`, and a rolled-back end ends as `compensated`. A failing compensator does not stop the rest; the run
then ends `failed`, keeping its original `error_type` with `compensation: "failed"` added to the error (a rolled-back
end still journals `run_completed`).

A compensating run holds its lease like any other: its heartbeat goes on (the status is `compensating`) and a
compensator that takes longer than the lease does not let another worker take the run. When a worker is lost half
way, another claims the run, still `compensating`, and **finishes the compensation**: a compensator that completed
is not run again, the agent that failed is not tried again, and the run ends the way it was going to (the error is
recorded when compensation begins; an end that rolls back keeps its name). A compensator that was running when the
worker was lost runs again, so give it an idempotency key like any step.

## Journal events

Every event: `{ run_id, seq, ts, type, agent_id, engine, tokens, latency_ms, payload }`.

`run_queued` · `run_started` · `agent_started` · `agent_completed` · `signal` · `llm_turn` ·
`tool_call` · `tool_result` · `map_started` · `map_item` · `map_finished` · `parallel_started` · `parallel_branch` · `parallel_finished` ·
`memory_recalled` · `memory_written` · `memory_compacted` · `decision` · `judge_verdict` · `supervisor` · `approval_requested` ·
`approval_decided` · `paused` · `resumed` · `checkpoint` · `compensation_started` ·
`compensation_completed` · `run_completed` · `run_failed` · `run_aborted`

Read them with `GET /api/runs/{id}/events` (SSE: replay, then live), `tuvl follow run`, the Insight
Runs page, or `RunHandle.events()` in `@tuvl/client`. Events are redacted when they are written (secure fields, and
secret variable values in an event's `message` and `error`); a payload larger than 64 KiB is stored as `{ "_truncated": true, "bytes": <size> }`.
Checkpoints and the run input keep real values (they are the resume state) and are redacted on export.

## Keeping the tables small

Nothing removes a run, so `tuvl_system_runs` and the rows that belong to it (the journal, checkpoints, approvals, webhook
deliveries and drafts) grow with use. `tuvl prune runs --older-than 30d [--status failed] [--dry-run] [--with-uploads]`
removes the runs that **ended** (`completed`, `failed`, `aborted`, `compensated`) before the cutoff, in batches that each
commit; a run that is queued, running, waiting or paused is never touched. The files a trigger stored from an upload are
left alone unless `--with-uploads` names them for deletion (they may be the only copy); a run whose file cannot be
deleted right now (the store is down) is kept for the next time, and a file that is already gone does not keep it.
`TUVL_RUN_RETENTION_DAYS` (0, off) makes the worker's sweep do the database part by itself, 500 runs every 15 seconds.

## Replay and fixtures

The journal is the recording. **Replay** re-executes a run's graph but serves `llm`, `loop`, decide
model, `tool` and judge results from recorded events. `tuvl pin run <run_id>` (or 📌 in Insight)
exports a run to `tests/fixtures/<workflow>/<name>.journal.json`; a `Test` with `replay:` then runs
with zero tokens, and `tuvl replay runs <fixture>` fails if the end or output differ. Insight's
**Change engine** check replays fixtures with only the changed agent live.

## Operator control

`POST /api/runs/{id}/pause | resume | abort | steer` (scope `runs:control`). Control is read by the
runner between agents and loop iterations, under the run's lock, so it works across workers. In dev
mode, Insight breakpoints and step mode pause runs through the same mechanism.

An abort always ends the run as `aborted` (a `run_aborted` event, completed agents compensated):

- it stays on the run until the transaction that ends it, and a later pause or steer is refused with `409`;
- a run waiting for a person or an approval has its requests closed and is ended by the next worker; a run that is
  about to wait sees the abort in the transaction that would suspend it, and does not wait;
- inside a loop it ends the run; the reserved signal `aborted`, which a route can catch, stays the supervisor's;
- it reaches the run's child runs (map items, `workflow:` tools) at any depth, and a child the run starts after it
  ends before its first agent.

## Deploying a changed workflow

A run records a hash of its workflow when it starts. After a deploy that changes that workflow, every run
that is still **queued, paused or waiting for a person** fails with `workflow_changed` the next time a worker
claims it (`workflow_not_found` when the workflow is gone), and compensation does not run: the run cannot be
loaded. A synchronous request that finishes within its `sync_timeout` is not affected.

At boot the runtime logs `runtime.runs.will_fail` for each workflow with such runs, with their number, so a
deploy that would fail waiting approvals is visible before anyone is told. To avoid losing them:

- let the waiting runs finish, or decide or abort them, before deploying the change;
- or ship the change as a new workflow (a new name and trigger path) and leave the old one in place until its
  runs have ended;
- or accept it: the failed run keeps its journal and error, and the caller starts it again.

## Production server and shutdown

A production server does not start without something it was given: a project YAML file that does not parse (they are named),
a `config.yaml` or `.tuvl/system.yaml` that does not parse, a `deployment_mode` it does not know, an unset variable declared
`required`, or in multi-tenant mode a tenant table without its policy. Development logs an unreadable file and goes on.

`tuvl serve app` starts uvicorn and *replaces* the `tuvl` process with it, so in a
container uvicorn is PID 1 and receives SIGTERM itself. On SIGTERM it stops taking requests and lets open
ones finish for `--graceful-timeout` seconds (20), then the runtime stops claiming runs and waits
`--drain-timeout` seconds (20) for the running ones. A run still going is interrupted, not failed: its
lease expires and another worker resumes it from the last checkpoint. `terminationGracePeriodSeconds` in the
chart (60) must exceed the sum, and a `preStop` pause lets the load balancer stop sending traffic first.

`--allow-host` always lets loopback through, so a reverse proxy on the same host reaches the server whatever the list says unless its `X-Forwarded-For` is trusted: set `--forwarded-allow-ips` below.

Behind an ingress, `--forwarded-allow-ips` (`forwardedAllowIps` in the chart) names the proxies whose
`X-Forwarded-For` is trusted, so `--allow-host`, the logs and the per-address sign-in limit (`TUVL_LOGIN_IP_FAILURES`) see the real client. Leave it empty to trust
only `127.0.0.1`; `*` trusts every sender and lets a client spoof its address. `--limit-max-requests`
restarts a worker after that many requests. The `Server` response header is off.

`tuvl serve app --bundle` serves a verified [`.tuvlpkg`](bundles.md#serving-a-bundle) instead of a project
directory. It runs uvicorn inside the `tuvl` process, one worker, so that the extracted files are removed at
shutdown, and exits 3 when the startup fails, as it does for a project directory.

The chart runs the pod as a non-root user with no privilege escalation, every capability dropped and the
runtime-default seccomp profile (`securityContext` in `values.yaml`). `readOnlyRootFilesystem` is off by
default because some admin features write under `/app`; turn it on once yours do not (a writable `/tmp` is
mounted when it is on).

### Datasource connections

A `DataSource` `connection` takes either its parts (`host`, `port`, `database`, `username`,
`password`) or a standard `url` (`postgresql://user:pass@host:6432/db?sslmode=require`). A `host` that is
a directory path is a Unix socket directory (`host: /run/postgresql`). Under `pooling`, `min_size` and
`max_size` size the pool, `poolclass: NullPool` leaves pooling to an external pooler, and
`statement_cache_size: 0` makes asyncpg work behind PgBouncer in transaction mode; `command_timeout`,
`server_settings` and `ssl` go to asyncpg. A `RedisConfig` (or `type: redis` datasource) takes
`connection.url` too: `redis://`, `rediss://` or `unix:///path/to/redis.sock?db=0`. Model clients keep
httpx's standard proxy variables and each AgentModel's `api_base`.

## Scheduler

`trigger.schedule` (cron) enqueues one run per slot across all workers, guarded by a Postgres
advisory lock.

```yaml
trigger:
  schedule:
    cron: "0 9 * * 1-5"
    enabled: true            # false pauses it and keeps the settings
    input: { report: daily } # every scheduled run starts with this; checked against trigger.input
    timezone: Asia/Riyadh    # the zone the cron is read in; default TUVL_SCHEDULE_TIMEZONE (UTC)
```

A bare cron string (`schedule: "0 9 * * 1-5"`) is the same schedule with no input. Scheduled runs have
no caller, so a workflow whose `trigger.input` has required fields needs them in `input`.
`tuvl lint project` reports a mismatch (V019). The schedule is read at boot; in dev the server reloads
when the YAML changes.

**Time zone.** The cron is read in the schedule's `timezone`, else in `TUVL_SCHEDULE_TIMEZONE` (set per
deployment, checked at start), else UTC. A zone is an IANA name (`Europe/Berlin`); the engine carries the
`tzdata` package, so the same names resolve on every system, also a slim image without the old aliases
(`US/Eastern`). An unknown name is refused like an invalid cron: by `tuvl lint project`, by `tuvl ship` and when
the workflow loads. Every fire time is UTC from then on: the run's trigger (`schedule:2027-03-28T01:00:00+00:00`),
the once-only lock, the logs and the API. With no zone anywhere nothing changes. Daylight saving follows Debian
cron: `30 2 * * *` in Europe/Berlin fires at 03:00 local (01:00 UTC) on 2027-03-28, when 02:30 does not exist, and
once on 2027-10-31, when it exists twice; `0 * * * *` fires every real hour.

**A late start.** A slot missed while no process ran is skipped. With `TUVL_SCHEDULE_CATCH_UP_SECONDS` set (0,
off, by default) a starting process also runs each schedule's latest slot when it passed at most that many
seconds ago: one slot per schedule, never a backlog, and once, however many processes start (a slot that already
has its run is not fired again). The run is the slot's own (trigger `schedule:<slot>`); the log line
`scheduler.catch_up` names the workflow, the slot and how many seconds late it ran.

**Fire times for a host.** `tuvl.schedules.upcoming(cron, timezone, after, count)` returns the next fire times
in UTC with the engine's own evaluator, without an app, settings or a database (`timezone` `None` is UTC). A host
that wakes an app for its schedules computes the wake times with it; a bundle lists its schedules in
`runtime_summary.schedules` ([bundles](bundles.md)).

## Multi-tenant mode

When the project is locked to `multi_tenant`, the run tables carry a `tenant_id` column and every
run belongs to one tenant:

- **Starting a run needs a tenant.** An HTTP or API run takes it from the caller's token (`tenant`
  claim); code that starts runs binds it with `tuvl.tenancy.tenant_scope()`. A run started with no
  tenant is refused (`MissingTenantContextError`) unless `TUVL_REQUIRE_TENANT_CONTEXT=false`.
- **Workers execute a run under its tenant.** The tenant is bound while the run executes, so its
  `db` calls, logs, journal rows and child runs carry it, and the runtime engine sets
  `app.current_tenant_id` for row-level security (`tuvl generate rls`). Policies bind only a role that is neither a superuser nor `BYPASSRLS`. Model CRUD has no tenant filter of its own, so the policies are the isolation: in multi-tenant mode a production server checks at start that every tenant table that exists has row-level security enabled, forced on its owner and carrying the policy, and that its role does not bypass them, and **refuses to start** otherwise (`rls.not_enforced` names the tables; development logs it and starts). The tables are created at start, before the check, so the first start of a new database, or of a release that adds a model, stops there: apply the SQL of `tuvl generate rls` and start again. `tuvl verify rls` makes the same check.
- **Callers reach only their own tenant's runs.** Reads, the event stream, export, pause/resume/abort,
  the run list and approvals are filtered by tenant, whatever scopes the caller holds, `iam:admin`
  and `runs:control` included. Another tenant's run answers `404`.
- **Uploaded artifacts belong to the tenant that uploaded them.** What the project ships (its `artifacts/` files and its `artifact_sources` packs) is every tenant's. An artifact uploaded through `/api/artifacts` is seen, listed and resolved by its own tenant only; its version numbers and the `(tenant, name, version)` constraint are per tenant; and it is read from the database, by tenant and under that tenant's policy, the first time a process serves that tenant (a start has no tenant, so nothing is loaded then). A workflow may refer to a name the project does not ship: the start does not check it, and a run of a tenant that has not uploaded it fails with `unknown artifact`.
- **What the database enforces, and what the application does.** The row-level-security policy that
  `tuvl generate rls` writes covers your **model tables** and the system tables for the vector store and artifacts. The
  **run tables** (`runs`, `run_events`, `run_checkpoints`, `approvals`, `webhook_deliveries`, `run_deltas`) have no
  database policy: a tenant's runs are isolated by the checks above, in the application, because the worker's own
  housekeeping (claiming, heartbeats, sweeps) binds no tenant and would need a policy of its own. A role that can read
  those tables reads every tenant's runs, so give the application's database role only the access it needs and do not
  share it with other tools.
- **Scheduled workflows list their tenants.** A scheduled run has no request to take a tenant from:

  ```yaml
  trigger:
    schedule: "0 6 * * *"
    tenants: [acme, globex]
  ```

  Each slot enqueues one run per tenant (trigger `schedule:<slot>:<tenant>`), once, across all
  workers. A scheduled workflow with no `tenants` is not scheduled in multi-tenant mode (the
  runtime logs `workflow.schedule_needs_tenants`); in single-tenant mode `tenants` is ignored.
- **Upgrading.** A database first booted in multi-tenant mode by an earlier build lacks the column;
  the runtime adds it at boot (`ALTER TABLE … ADD COLUMN IF NOT EXISTS`, default `default_tenant`).
