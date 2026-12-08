---
name: tuvl-data
description: "Define and change data models (ModelDefinition): fields, secure PII, access scopes and per-operation CRUD."
---
# Data models

A `kind: DataSource` `connection` takes its parts or one `url: ${DATABASE_URL}`; a `host` that is a directory is a Unix socket
directory. Behind PgBouncer in transaction mode set `pooling.statement_cache_size: 0`. Redis takes `redis://`, `rediss://` or
`unix://` URLs. Never write a password into YAML: use a `${VAR}`.

```yaml
kind: ModelDefinition
version: v1
metadata: { name: Refund, schema_version: v1, description: A refund issued for an order. }
spec:
  tablename: refunds
  api: { crud: [list, read] }          # off by default; each listed operation is IAM-guarded
  access: { read_groups: [support] }   # optional group gates on top of scopes
  fields:
    - { name: id, type: uuid, primary_key: true, default: uuid4, input: false }
    - { name: order_id, type: uuid, required: true, index: true }
    - { name: amount, type: numeric, required: true }
    - { name: status, type: enum, enum_values: [pending, paid], required: true }
    - { name: customer_email, type: string, secure: true }     # PII: redacted, never to models
    - { name: created_at, type: timestamptz, input: false }
```
- A `secure: true` field is left out of CRUD responses unless the token has `<model>:read_secure` (for `Refund`:
  `refund:read_secure`) or `iam:admin`, and is masked in prompts and tool results. A UI that must show it needs a role with that scope.
- Field types: `string text integer bigint numeric float boolean uuid date timestamptz jsonb enum`. Money is
  `numeric` (exact `NUMERIC`, a `Decimal` in Python, a number in JSON), never `float`.
- On create the server fills only the primary key, `created_at`, `updated_at` and fields with an explicit `default`
  (`uuid4`, `now`, `utcnow`, `today`, or a value): a `required` field left out, a `uuid` or date included, is `422`.
- One document per model name and version, and one model per table: a second one stops the load.
- In contracts the model is a type: `Refund` (read), `Refund.create`, `Refund.update`, `list[Refund]`.
- Workflows list the models their agents touch in `spec.models`; writes go through workflows
  (journaled, contract-checked), not CRUD.
- After changing a model: `tuvl lint project`, `tuvl generate code`, `tuvl generate lock`; row-level security comes from
  `tuvl generate rls` (check it with `tuvl verify rls`) — never edit tables by hand.
- Multi-tenant: CRUD has no tenant filter of its own, the policies are the isolation. Apply the generated SQL again after
  adding a model, and run the server as a role that is neither a superuser nor `BYPASSRLS`, or production will not start.
