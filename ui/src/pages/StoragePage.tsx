/**
 * StoragePage — the blob stores a project declares in storage/*.yaml.
 *
 * A store is created and edited with a form, its YAML beside it ("Advanced" edits the file as text). A saved
 * store shows the environment variables it still needs, is checked (write, read back, delete a probe object)
 * and has its objects browsed read-only.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { TopBar } from '../components/TopBar'
import { SidebarHeader } from '../components/SidebarHeader'
import { EmptyPanel } from '../components/EmptyPanel'
import { CodeEditor } from '../components/CodeEditor'
import { YamlPanel } from '../components/YamlPanel'
import { useResizablePanel } from '../hooks/useResizablePanel'
import { parseYaml } from '../lib/yaml'
import {
  checkStore,
  listObjects,
  listStores,
  readText,
  writeText,
  type StoreCheck,
  type StoreRow,
  type StoredObject,
} from '../devApi'
import {
  COMMON_KEYS,
  CREDENTIALS_HINT,
  DEFAULT_STORE_FORM,
  FIELD,
  PROVIDER_KEYS,
  PROVIDER_LABEL,
  REQUIRED,
  type StoreForm,
  type StoreKey,
  formProblems,
  formToStore,
  showsPathStyle,
  storeText,
  storeToForm,
} from './forms/storage'

const textKey = (file: string) => ['dev', 'text', 'storage', file]

const inputCls =
  'w-full rounded border border-slate-700 bg-slate-800/80 px-2 py-1.5 text-xs font-mono text-slate-100 outline-none focus:ring-1 focus:border-sky-500 focus:ring-sky-500/30 disabled:opacity-60'
const labelCls = 'block text-[10px] font-medium text-slate-400 mb-0.5'
const legendCls = 'text-[10px] font-semibold uppercase tracking-wider text-slate-500 mb-2'
const primaryCls =
  'px-4 py-1.5 rounded-lg bg-sky-600 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-40'
const secondaryCls =
  'px-4 py-1.5 rounded-lg border border-slate-600 text-sm text-slate-200 hover:border-slate-400 disabled:opacity-40'

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

function Field({
  id,
  label,
  value,
  onChange,
  placeholder,
  hint,
  required,
  disabled,
}: {
  id: string
  label: string
  value: string
  onChange: (v: string) => void
  placeholder?: string
  hint?: string
  required?: boolean
  disabled?: boolean
}) {
  return (
    <div>
      <div className="flex gap-1">
        <label htmlFor={id} className={labelCls}>
          {label}
        </label>
        {required && (
          <span aria-hidden="true" className="text-[10px] text-rose-400">
            *
          </span>
        )}
      </div>
      <input
        id={id}
        className={inputCls}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        disabled={disabled}
        aria-required={required}
        spellCheck={false}
        autoComplete="off"
      />
      {hint && <p className="text-[10px] text-slate-500 mt-0.5">{hint}</p>}
    </div>
  )
}

function StoreFields({
  form,
  onChange,
  isNew,
  file,
}: {
  form: StoreForm
  onChange: (f: StoreForm) => void
  isNew: boolean
  file: string
}) {
  const keys = PROVIDER_KEYS[form.provider]
  const field = (key: StoreKey) => (
    <Field
      key={key}
      id={`store-${key}`}
      label={FIELD[key].label}
      value={form.spec[key]}
      onChange={(v) => onChange({ ...form, spec: { ...form.spec, [key]: v } })}
      placeholder={FIELD[key].placeholder}
      hint={FIELD[key].hint}
      required={REQUIRED[form.provider]?.includes(key)}
    />
  )
  return (
    <div className="space-y-5 max-w-2xl">
      <div className="grid grid-cols-2 gap-3">
        <Field
          id="store-name"
          label="Name"
          required
          value={form.name}
          onChange={(name) => onChange({ ...form, name })}
          placeholder="invoices"
          disabled={!isNew}
          hint={
            isNew
              ? `Saved as storage/${form.name.trim() || '<name>'}.yaml. Workflows use the name.`
              : `In storage/${file}. Workflows use the name; it is changed in the YAML (Advanced).`
          }
        />
        <div>
          <label htmlFor="store-provider" className={labelCls}>
            Provider
          </label>
          <select
            id="store-provider"
            className={inputCls}
            value={form.provider}
            onChange={(e) => onChange({ ...form, provider: e.target.value })}
          >
            {Object.keys(PROVIDER_KEYS).map((p) => (
              <option key={p} value={p}>
                {PROVIDER_LABEL[p]}
              </option>
            ))}
            {!keys && <option value={form.provider}>{form.provider} (unknown)</option>}
          </select>
        </div>
      </div>

      {keys && (
        <fieldset>
          <legend className={legendCls}>Location</legend>
          <div className="grid grid-cols-2 gap-3">
            {keys.place.map(field)}
            {showsPathStyle(form.provider) && (
              <div>
                <label htmlFor="store-path-style" className={labelCls}>
                  Addressing
                </label>
                <select
                  id="store-path-style"
                  className={inputCls}
                  value={form.pathStyle}
                  onChange={(e) => onChange({ ...form, pathStyle: e.target.value as StoreForm['pathStyle'] })}
                >
                  <option value="">Default (path-style with an endpoint)</option>
                  <option value="on">Path-style</option>
                  <option value="off">Virtual-hosted</option>
                </select>
              </div>
            )}
          </div>
        </fieldset>
      )}

      {keys && keys.secrets.length > 0 && (
        <fieldset>
          <legend className={legendCls}>Credentials</legend>
          <p className="text-[10px] text-slate-500 mb-2">
            Keys and tokens are {'${ENV_VAR}'} references only; a literal one is refused. {CREDENTIALS_HINT[form.provider]}
          </p>
          <div className="grid grid-cols-2 gap-3">{keys.secrets.map(field)}</div>
        </fieldset>
      )}

      <fieldset>
        <legend className={legendCls}>Options</legend>
        <div className="grid grid-cols-2 gap-3">{COMMON_KEYS.map(field)}</div>
        <label className="mt-3 flex items-center gap-2 text-xs text-slate-300">
          <input
            type="checkbox"
            checked={form.readonly}
            onChange={(e) => onChange({ ...form, readonly: e.target.checked })}
          />
          Read-only: put, copy, delete and presigned PUT are refused
        </label>
      </fieldset>
    </div>
  )
}

function StoreObjects({ store, unsaved }: { store: StoreRow; unsaved: boolean }) {
  const [prefix, setPrefix] = useState('')
  const [applied, setApplied] = useState('')
  const [pages, setPages] = useState<StoredObject[][]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [browseError, setBrowseError] = useState<string | null>(null)
  const [result, setResult] = useState<StoreCheck | null>(null)

  const check = useMutation({ mutationFn: () => checkStore(store.name), onSuccess: setResult })
  const browse = useMutation({
    mutationFn: ({ prefix: p, cursor: c }: { prefix: string; cursor: string | null }) =>
      listObjects(store.name, p, c),
    onSuccess: (data, vars) => {
      setBrowseError(null)
      setPages((old) => (vars.cursor ? [...old, data.items] : [data.items]))
      setCursor(data.cursor)
      setApplied(vars.prefix)
    },
    onError: (e) => setBrowseError((e as Error).message),
  })
  const items = pages.flat()

  return (
    <div className="space-y-6 border-t border-slate-800 pt-5">
      <section className="space-y-2">
        <h3 className={legendCls}>Connection</h3>
        <div className="flex items-center gap-3">
          <button
            onClick={() => check.mutate()}
            disabled={check.isPending || unsaved}
            className="px-3 py-1.5 rounded-lg border border-slate-600 text-sm text-slate-200 hover:border-sky-500 disabled:opacity-40"
          >
            {check.isPending ? 'Checking…' : 'Check connection'}
          </button>
          {unsaved && <span className="text-[11px] text-slate-500">The check uses the saved file: save first.</span>}
          {check.error && <span className="text-xs text-rose-400">{(check.error as Error).message}</span>}
        </div>
        {result && (
          <ul className="text-xs font-mono space-y-1" aria-label="Check result">
            {result.steps.map((s) => (
              <li key={s.step} className={s.error ? 'text-rose-400' : 'text-emerald-400'}>
                {s.error ? '✗' : '✓'} {s.step}
                {s.error ? ` — ${s.error}` : ''}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="space-y-2">
        <h3 className={legendCls}>Objects</h3>
        <div className="flex gap-2">
          <input
            aria-label="Key prefix"
            placeholder="key prefix"
            value={prefix}
            onChange={(e) => setPrefix(e.target.value)}
            className="flex-1 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-sm font-mono text-slate-100"
          />
          <button
            onClick={() => browse.mutate({ prefix, cursor: null })}
            disabled={browse.isPending}
            className="px-3 py-1.5 rounded-lg bg-sky-600 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-40"
          >
            List
          </button>
        </div>
        {browseError && <p className="text-xs text-rose-400 font-mono">{browseError}</p>}
        {(items.length > 0 || pages.length > 0) && (
          <div className="overflow-x-auto">
            <table className="w-full text-xs font-mono">
              <thead className="text-slate-500 text-left">
                <tr>
                  <th className="py-1 pr-4">Key</th>
                  <th className="py-1 pr-4 text-right">Size</th>
                  <th className="py-1">Modified</th>
                </tr>
              </thead>
              <tbody className="text-slate-300">
                {items.map((o) => (
                  <tr key={o.key} className="border-t border-slate-800">
                    <td className="py-1 pr-4 break-all">{o.key}</td>
                    <td className="py-1 pr-4 text-right whitespace-nowrap">{formatBytes(o.size)}</td>
                    <td className="py-1 whitespace-nowrap">{o.modified || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {items.length === 0 && <p className="text-xs text-slate-500 py-2">No objects.</p>}
            {cursor && (
              <button
                onClick={() => browse.mutate({ prefix: applied, cursor })}
                className="mt-2 text-xs text-sky-400 hover:text-sky-300"
              >
                Load more
              </button>
            )}
          </div>
        )}
      </section>
    </div>
  )
}

function StoreWorkspace({
  row,
  initial,
  savedText,
  stores,
  onSaved,
  onCancel,
}: {
  /** The store as listed; null for a new one. */
  row: StoreRow | null
  initial: StoreForm
  /** The file as read, comments included; a new store has none. */
  savedText?: string
  stores: StoreRow[]
  onSaved: (file: string) => void
  onCancel?: () => void
}) {
  const qc = useQueryClient()
  const isNew = row === null
  const [form, setForm] = useState(initial)
  const [baseline, setBaseline] = useState({ form: initial, text: savedText })
  const [advanced, setAdvanced] = useState(false)
  const [problems, setProblems] = useState<string[]>([])
  const { width, handleMouseDown } = useResizablePanel(380)

  const file = row?.file ?? `${form.name.trim()}.yaml`
  const doc = formToStore(form)
  const dirty = isNew || JSON.stringify(doc) !== JSON.stringify(formToStore(baseline.form))
  const text = dirty || baseline.text === undefined ? storeText(form, baseline.text) : baseline.text

  const problemsOf = (f: StoreForm): string[] => {
    const found = formProblems(f, isNew)
    const name = f.name.trim()
    if (isNew && stores.some((s) => s.file === `${name}.yaml`)) found.push(`storage/${name}.yaml already exists.`)
    else if (isNew && stores.some((s) => s.name === name)) found.push(`A store named '${name}' is already declared.`)
    return found
  }

  const save = useMutation({
    mutationFn: (v: { file: string; text: string }) => writeText('storage', v.file, v.text),
    onSuccess: (_data, v) => {
      qc.setQueryData(textKey(v.file), v.text)
      qc.invalidateQueries({ queryKey: ['storage'] })
      const saved = storeToForm(parseYaml(v.text))
      setForm(saved)
      setBaseline({ form: saved, text: v.text })
      setAdvanced(false)
      onSaved(v.file)
    },
  })

  const submit = () => {
    const found = problemsOf(form)
    setProblems(found)
    if (found.length === 0) save.mutate({ file, text })
  }

  return (
    <div className="flex flex-1 min-w-0">
      <div className="flex-1 min-w-0 overflow-y-auto p-6 space-y-6">
        <div>
          <h2 className="text-slate-100 font-medium">{row ? row.name : 'New store'}</h2>
          {row && !row.error && (
            <p className="text-xs text-slate-500 font-mono">
              {PROVIDER_LABEL[row.provider ?? ''] ?? row.provider} · {row.target}
              {row.prefix ? ` · prefix ${row.prefix}` : ''}
              {row.readonly ? ' · read-only' : ''}
            </p>
          )}
          {row && row.missing.length > 0 && (
            <p className="mt-2 text-xs text-amber-400">
              Missing environment: <span className="font-mono">{row.missing.join(', ')}</span>
            </p>
          )}
          {row?.error && <p className="mt-2 text-xs text-rose-400 font-mono break-words">{row.error}</p>}
        </div>

        <StoreFields
          form={form}
          onChange={(f) => {
            setForm(f)
            setProblems([])
          }}
          isNew={isNew}
          file={file}
        />

        {!advanced && (
          <div className="space-y-2">
            {problems.map((p) => (
              <p key={p} className="text-xs text-rose-400">
                {p}
              </p>
            ))}
            {save.error && <p className="text-xs text-rose-400 font-mono break-words">{(save.error as Error).message}</p>}
            <div className="flex items-center gap-3">
              <button onClick={submit} disabled={!dirty || save.isPending} className={primaryCls}>
                {save.isPending ? 'Saving…' : isNew ? 'Create store' : 'Save'}
              </button>
              {isNew ? (
                <button onClick={onCancel} className={secondaryCls}>
                  Cancel
                </button>
              ) : (
                <button
                  onClick={() => {
                    setForm(baseline.form)
                    setProblems([])
                    save.reset()
                  }}
                  disabled={!dirty}
                  className={secondaryCls}
                >
                  Revert
                </button>
              )}
              {save.isSuccess && !dirty && <span className="text-xs text-emerald-400">Saved</span>}
            </div>
          </div>
        )}

        {row && !row.error && <StoreObjects store={row} unsaved={dirty} />}
      </div>

      <aside style={{ width }} className="shrink-0 relative flex flex-col bg-slate-950/40" aria-label="Store YAML">
        <div
          onMouseDown={handleMouseDown}
          className="absolute left-0 top-0 h-full w-1 cursor-col-resize hover:bg-violet-500/40 transition-colors z-10"
        />
        <YamlPanel
          obj={doc}
          text={text}
          advanced={advanced}
          onAdvancedChange={setAdvanced}
          title={isNew ? 'YAML Preview' : 'YAML'}
          onParsed={(parsed) => setForm(storeToForm(parsed))}
          validate={(parsed) => problemsOf(storeToForm(parsed))[0] ?? null}
          saveLabel="Validate & Save"
          onSave={async (raw) => {
            try {
              await save.mutateAsync({ file, text: raw })
            } catch {
              // the panel shows it as saveError
            }
          }}
          savePending={save.isPending}
          saveError={save.error ? (save.error as Error).message : null}
        />
      </aside>
    </div>
  )
}

/** The file as text, for one the form cannot read (not YAML, or not a mapping). */
function StoreFile({ file }: { file: string }) {
  const qc = useQueryClient()
  const text = useQuery({ queryKey: textKey(file), queryFn: () => readText('storage', file) })
  const [draft, setDraft] = useState<string | null>(null)
  const saved = text.data
  const value = draft ?? saved ?? ''
  const dirty = draft !== null && draft !== saved
  const save = useMutation({
    mutationFn: () => writeText('storage', file, value),
    onSuccess: () => {
      qc.setQueryData(textKey(file), value)
      setDraft(null)
      qc.invalidateQueries({ queryKey: ['storage'] })
    },
  })
  return (
    <section className="space-y-2" aria-label="Store file">
      <p className="text-[11px] text-slate-500 font-mono">storage/{file}</p>
      <div className="h-80 rounded-lg border border-slate-700 overflow-hidden">
        {saved !== undefined && <CodeEditor value={value} onChange={setDraft} />}
      </div>
      <div className="flex items-center gap-3">
        <button onClick={() => save.mutate()} disabled={!dirty || save.isPending} className={primaryCls}>
          {save.isPending ? 'Saving…' : 'Save'}
        </button>
        <button onClick={() => setDraft(null)} disabled={!dirty} className={secondaryCls}>
          Revert
        </button>
        {save.error && <span className="text-xs text-rose-400">{(save.error as Error).message}</span>}
      </div>
    </section>
  )
}

function StoreEditor({ row, stores, onSaved }: { row: StoreRow; stores: StoreRow[]; onSaved: (file: string) => void }) {
  const text = useQuery({ queryKey: textKey(row.file), queryFn: () => readText('storage', row.file) })
  if (text.isLoading) return <p className="p-6 text-xs text-slate-500">Loading…</p>
  if (text.error) return <p className="p-6 text-xs text-rose-400 font-mono">{(text.error as Error).message}</p>
  let doc: unknown
  try {
    doc = parseYaml(text.data ?? '')
  } catch {
    doc = undefined
  }
  if (typeof doc !== 'object' || doc === null || Array.isArray(doc)) {
    return (
      <div className="flex-1 min-w-0 overflow-y-auto p-6 space-y-4 text-sm">
        <h2 className="text-slate-100 font-medium">{row.name}</h2>
        <p className="text-rose-400 font-mono break-words">{row.error ?? 'The file is not a YAML mapping.'}</p>
        <StoreFile file={row.file} />
      </div>
    )
  }
  return <StoreWorkspace row={row} initial={storeToForm(doc)} savedText={text.data} stores={stores} onSaved={onSaved} />
}

export function StoragePage() {
  const {
    data: stores = [],
    isLoading,
    isFetching,
    error,
  } = useQuery({
    queryKey: ['storage'],
    queryFn: listStores,
    // a save restarts tuvl dev: the list is read again once it answers
    retry: 4,
    retryDelay: (attempt) => 1000 * (attempt + 1),
  })
  const [selected, setSelected] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const found = stores.find((s) => s.file === selected)
  const current = found ?? (selected && isFetching ? null : (stores[0] ?? null))

  return (
    <div className="flex flex-col h-full min-h-0">
      <TopBar title="Storage" subtitle="blob stores" />
      <div className="flex flex-1 min-h-0">
        <aside className="w-64 shrink-0 border-r border-slate-800 flex flex-col">
          <SidebarHeader title="Storage" onNew={() => setAdding(true)} newLabel="New store" />
          <ul className="flex-1 overflow-y-auto">
            {isLoading && <li className="p-3 text-xs text-slate-500">Loading…</li>}
            {error && <li className="p-3 text-xs text-rose-400">{(error as Error).message}</li>}
            {!isLoading && stores.length === 0 && (
              <li className="p-3 text-xs text-slate-500">No storage declared. Add one to storage/.</li>
            )}
            {stores.map((s) => (
              <li key={s.file}>
                <button
                  onClick={() => {
                    setSelected(s.file)
                    setAdding(false)
                  }}
                  className={`w-full text-left px-3 py-2 border-b border-slate-800/60 hover:bg-slate-800/60 ${
                    !adding && current?.file === s.file ? 'bg-slate-800' : ''
                  }`}
                >
                  <div className="text-sm text-slate-100">{s.name}</div>
                  <div className="text-[11px] text-slate-500 font-mono">
                    {s.error ? <span className="text-rose-400">invalid</span> : PROVIDER_LABEL[s.provider ?? '']}
                    {s.missing.length > 0 && <span className="text-amber-400"> · env missing</span>}
                  </div>
                </button>
              </li>
            ))}
          </ul>
        </aside>
        <main className="flex-1 min-w-0 flex">
          {adding && (
            <StoreWorkspace
              key="new"
              row={null}
              initial={DEFAULT_STORE_FORM}
              stores={stores}
              onSaved={(file) => {
                setAdding(false)
                setSelected(file)
              }}
              onCancel={() => setAdding(false)}
            />
          )}
          {!adding && !isLoading && !error && stores.length === 0 && (
            <EmptyPanel
              icon="storage"
              title="No store declared"
              description="A store is where files live: S3, Azure Blob, Google Cloud Storage or a local folder. Workflows read and write it by name."
              actionLabel="New Store"
              onAction={() => setAdding(true)}
            />
          )}
          {!adding && current && <StoreEditor key={current.file} row={current} stores={stores} onSaved={setSelected} />}
          {!adding && !current && selected && isFetching && <p className="p-6 text-xs text-slate-500">Loading…</p>}
        </main>
      </div>
    </div>
  )
}
