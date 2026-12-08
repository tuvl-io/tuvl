import { keepUnshown } from '../../lib/keepUnshown'
import type { ModelConfig, ModelField, ModelRelation } from '../../types'

export interface FieldRow {
  id: string
  name: string
  type: string
  /** Comma-separated enum values — only used when type === 'enum'. */
  enum_values: string
  primary_key: boolean
  required: boolean
  unique: boolean
  index: boolean
  default: string
  input: boolean
  secure: boolean
  description: string
  /** The field as it was read; a save keeps its keys the form does not show and the type of its default. */
  base?: ModelField
}

export interface RelationRow {
  id: string
  name: string
  model: string
  foreign_key: string
  type: 'many_to_one' | 'one_to_many'
  base?: ModelRelation
}

export interface ModelFormState {
  modelName: string
  description: string
  enabled: boolean
  tablename: string
  datasource: string
  generateSchema: boolean
  fields: FieldRow[]
  relations: RelationRow[]
  /** The model as it was read (or typed in the YAML box); a save keeps what the form does not show. */
  base?: ModelConfig
}

const SHOWN = [
  'kind', 'version', 'enabled', 'metadata.name', 'metadata.description',
  'spec.tablename', 'spec.datasource', 'spec.schema', 'spec.fields', 'spec.relations',
  // the legacy flat shape is written back in the spec shape
  'name', 'table', 'datasource', 'fields',
] as const
const FIELD_SHOWN = [
  'name', 'type', 'enum_values', 'primary_key', 'required', 'unique', 'index', 'default', 'input', 'secure',
  'description',
] as const
const RELATION_SHOWN = ['name', 'model', 'foreign_key', 'type'] as const
const NUMERIC = new Set(['integer', 'float', 'bigint', 'smallint', 'numeric'])

/** The file a new model is written to, named as code generation names it (`PurchaseOrder` → `purchase_order.yaml`). */
export function modelFileName(name: string): string {
  return `${name.trim().replace(/(?<!^)(?=[A-Z])/g, '_').toLowerCase()}.yaml`
}

export function newField(): FieldRow {
  return {
    id: crypto.randomUUID(),
    name: '',
    type: 'string',
    enum_values: '',
    primary_key: false,
    required: false,
    unique: false,
    index: false,
    default: '',
    input: true,
    secure: false,
    description: '',
  }
}

export function newRelation(): RelationRow {
  return { id: crypto.randomUUID(), name: '', model: '', foreign_key: '', type: 'many_to_one' }
}

export function emptyForm(): ModelFormState {
  return { modelName: '', description: '', enabled: true, tablename: '', datasource: 'main_postgres', generateSchema: true, fields: [newField()], relations: [] }
}

export function configToForm(cfg: ModelConfig): ModelFormState {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const anyC = cfg as any
  const specFields = cfg.spec?.fields ?? cfg.fields ?? []
  const specRelations: ModelRelation[] = cfg.spec?.relations ?? []
  return {
    modelName: cfg.metadata?.name ?? anyC.name ?? '',
    description: cfg.metadata?.description ?? '',
    enabled: cfg.enabled !== false,
    tablename: cfg.spec?.tablename ?? anyC.table ?? '',
    datasource: cfg.spec?.datasource ?? anyC.datasource ?? 'main_postgres',
    generateSchema: cfg.spec?.schema !== false,
    fields: specFields.length > 0
      ? specFields.map((f) => ({
          id: crypto.randomUUID(),
          name: f.name,
          type: f.type,
          enum_values: Array.isArray(f.enum_values) ? f.enum_values.join(', ') : '',
          primary_key: f.primary_key ?? false,
          required: f.required ?? false,
          unique: f.unique ?? false,
          index: f.index ?? false,
          default: f.default !== undefined && f.default !== null ? String(f.default) : '',
          input: f.input !== false,
          secure: f.secure ?? false,
          description: f.description ?? '',
          base: f,
        }))
      : [newField()],
    relations: specRelations.map((r) => ({
      id: crypto.randomUUID(),
      name: r.name,
      model: r.model,
      foreign_key: r.foreign_key,
      type: r.type,
      base: r,
    })),
    base: cfg,
  }
}

export function yamlToForm(raw: unknown): ModelFormState {
  if (!raw || typeof raw !== 'object') return emptyForm()
  return configToForm(raw as ModelConfig)
}

/** A default typed as text, written with the type it had (or the field's type gives it). */
function typedDefault(text: string, type: string, before: unknown): unknown {
  const t = text.trim()
  if (!t) return undefined
  if (typeof before === 'string') return t
  if ((type === 'boolean' || typeof before === 'boolean') && (t === 'true' || t === 'false')) return t === 'true'
  if (NUMERIC.has(type) || typeof before === 'number') {
    const n = Number(t)
    if (Number.isFinite(n)) return n
  }
  return t
}

function buildField(f: FieldRow): Record<string, unknown> {
  const out: Record<string, unknown> = { name: f.name.trim(), type: f.type }
  if (f.type === 'enum') {
    const vals = f.enum_values.split(',').map((v) => v.trim()).filter(Boolean)
    if (vals.length > 0) out.enum_values = vals
  }
  if (f.primary_key) out.primary_key = true
  if (f.required) out.required = true
  if (f.unique) out.unique = true
  if (f.index) out.index = true
  const value = typedDefault(f.default, f.type, f.base?.default)
  if (value !== undefined) out.default = value
  if (!f.base || !f.input || 'input' in f.base) out.input = f.input
  if (f.secure) out.secure = true
  if (f.description.trim()) out.description = f.description.trim()
  return keepUnshown(f.base, out, FIELD_SHOWN)
}

export function buildYaml(form: ModelFormState): object {
  const validRelations = form.relations.filter(
    (r) => r.name.trim() && r.model.trim() && r.foreign_key.trim()
  )
  const keepSchema = !form.base || !form.generateSchema || 'schema' in (form.base.spec ?? {})
  const built = {
    kind: 'ModelDefinition',
    version: 'v1',
    enabled: form.enabled,
    metadata: {
      name: form.modelName,
      ...(form.description.trim() && { description: form.description.trim() }),
    },
    spec: {
      tablename: form.tablename.trim() || `${form.modelName.toLowerCase()}s`,
      datasource: form.datasource || 'main_postgres',
      ...(keepSchema && { schema: form.generateSchema }),
      fields: form.fields.filter((f) => f.name.trim()).map(buildField),
      ...(validRelations.length > 0 && {
        relations: validRelations.map((r) =>
          keepUnshown(
            r.base,
            { name: r.name.trim(), model: r.model.trim(), foreign_key: r.foreign_key.trim(), type: r.type },
            RELATION_SHOWN,
          )),
      }),
    },
  }
  return keepUnshown(form.base, built, SHOWN)
}
