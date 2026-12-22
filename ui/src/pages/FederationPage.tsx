import { type FormEvent, type KeyboardEvent, type ReactNode, useEffect, useRef, useState } from 'react'
import { TopBar } from '../components/TopBar'
import { YamlPanel } from '../components/YamlPanel'
import { useResizablePanel } from '../hooks/useResizablePanel'
import {
  useFederationProviders,
  useFederationProvider,
  useIamRoles,
  useSaveFederationProvider,
  useDeleteFederationProvider,
} from '../queries'
import type { FederationProviderConfig } from '../types'
import {
  CUSTOM_SCOPE,
  DEFAULT_FEDERATION_FORM,
  type FederationForm,
  PKCE_BY_DEFAULT,
  PROVIDERS,
  PROVIDER_TYPES,
  type TriState,
  URL_LABEL,
  builtinUrl,
  configToForm,
  formProblems,
  formToConfig,
  isOn,
  isProviderType,
  newProviderForm,
  providerName,
  switchProvider,
  unusedFields,
} from './forms/federation'

const LOOK: Record<string, { color: string; icon: string }> = {
  google: { color: 'border-rose-700/40 bg-rose-900/10', icon: 'G' },
  github: { color: 'border-slate-600/50 bg-slate-800/30', icon: '⌥' },
  microsoft: { color: 'border-sky-700/40 bg-sky-900/10', icon: 'M' },
  tuvl: { color: 'border-cyan-700/40 bg-cyan-900/10', icon: 't' },
}

const URL_FIELD = { auth_url: 'authUrl', token_url: 'tokenUrl', userinfo_url: 'userinfoUrl' } as const
const EXAMPLE_URL = {
  auth_url: 'https://idp.example.com/oauth2/authorize',
  token_url: 'https://idp.example.com/oauth2/token',
  userinfo_url: 'https://idp.example.com/oauth2/userinfo',
}

// ── Styles ────────────────────────────────────────────────────────────────────

const inputCls =
  'w-full rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 outline-none font-mono focus:border-violet-500 focus:ring-1 focus:ring-violet-500/20 transition-colors disabled:cursor-not-allowed disabled:opacity-60'
const labelCls = 'block text-xs font-medium text-slate-400'
const sectionCls = 'mb-3 text-xs font-semibold uppercase tracking-widest text-slate-500'
const introCls = '-mt-1 mb-3 text-[11px] text-slate-500'

// ── Fields ────────────────────────────────────────────────────────────────────

function Field({ id, label, required, hint, children }: {
  id: string
  label: string
  required?: boolean
  hint?: ReactNode
  children: ReactNode
}) {
  return (
    <div>
      <div className="mb-1.5 flex gap-1">
        <label htmlFor={id} className={labelCls}>{label}</label>
        {required && <span aria-hidden="true" className="text-xs text-rose-500">*</span>}
      </div>
      {children}
      {hint && <p className="mt-1 text-[10px] text-slate-600">{hint}</p>}
    </div>
  )
}

function TextInput({ id, value, onChange, placeholder, disabled, required, list }: {
  id: string
  value: string
  onChange: (v: string) => void
  placeholder?: string
  disabled?: boolean
  required?: boolean
  /** A datalist of suggestions. */
  list?: string
}) {
  return (
    <input id={id} type="text" value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder}
      disabled={disabled} aria-required={required || undefined} className={inputCls} spellCheck={false} autoComplete="off"
      list={list} />
  )
}

function TriSelect({ id, value, onChange, fallback }: {
  id: string
  value: TriState
  onChange: (v: TriState) => void
  /** What the engine does when the file does not say. */
  fallback: 'on' | 'off'
}) {
  return (
    <select id={id} value={value} onChange={(e) => onChange(e.target.value as TriState)} className={inputCls}>
      <option value="">Default ({fallback})</option>
      <option value="on">On</option>
      <option value="off">Off</option>
    </select>
  )
}

function TagInput({ id, values, onChange, normalize, placeholder }: {
  id: string
  values: string[]
  onChange: (v: string[]) => void
  normalize: (raw: string) => string
  placeholder: string
}) {
  const [input, setInput] = useState('')

  const add = () => {
    const v = normalize(input.trim())
    if (v && !values.includes(v)) onChange([...values, v])
    setInput('')
  }

  const handleKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add() }
    if (e.key === 'Backspace' && !input && values.length) onChange(values.slice(0, -1))
  }

  return (
    <div>
      {values.length > 0 && (
        <div className="flex flex-wrap gap-1.5 mb-2">
          {values.map((v) => (
            <span key={v} className="flex items-center gap-1 px-2 py-0.5 rounded-full bg-violet-900/30 border border-violet-700/40 text-xs text-violet-300 font-mono">
              {v}
              <button
                type="button"
                aria-label={`Remove ${v}`}
                onClick={() => onChange(values.filter((x) => x !== v))}
                className="text-violet-500 hover:text-rose-400 leading-none ml-0.5"
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}
      <input id={id} type="text" value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={handleKey}
        onBlur={add} placeholder={placeholder} className={inputCls} spellCheck={false} autoComplete="off" />
    </div>
  )
}

const domain = (raw: string) => raw.toLowerCase().replace(/^@/, '')
const handle = (raw: string) => raw.replace(/^@/, '')

// ── Empty state ───────────────────────────────────────────────────────────────

function EmptyState({ onNew, some }: { onNew: () => void; some: boolean }) {
  return (
    <div className="flex flex-col items-center text-center px-6">
      <div className="mb-4 rounded-full border border-dashed border-slate-700 p-5">
        <svg className="h-9 w-9 text-slate-600" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.5}>
          <path strokeLinecap="round" strokeLinejoin="round"
            d="M13.19 8.688a4.5 4.5 0 011.242 7.244l-4.5 4.5a4.5 4.5 0 01-6.364-6.364l1.757-1.757m13.35-.622l1.757-1.757a4.5 4.5 0 00-6.364-6.364l-4.5 4.5a4.5 4.5 0 001.242 7.244" />
        </svg>
      </div>
      <p className="text-sm font-medium text-slate-400">{some ? 'Choose a provider, or add one' : 'No federation providers yet'}</p>
      <p className="mt-1 max-w-xs text-xs text-slate-600">
        Add a provider to let users sign in with Google, GitHub, Microsoft, a central tuvl IAM, or any
        OAuth2 / OpenID Connect service.
      </p>
      <button onClick={onNew}
        className="mt-5 flex items-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500 transition-colors">
        <span className="text-base font-light leading-none">+</span>
        New Provider
      </button>
    </div>
  )
}

// ── Provider form ─────────────────────────────────────────────────────────────

function ProviderForm({
  existingName,
  taken,
  onSaved,
  onDeleted,
  onCancel,
}: {
  existingName?: string
  /** Names in use, which a new provider cannot take. */
  taken: string[]
  onSaved: (name: string) => void
  onDeleted: () => void
  onCancel: () => void
}) {
  const isNew = !existingName
  const { data: existing, error: loadError } = useFederationProvider(existingName ?? '')
  const save = useSaveFederationProvider()
  const del = useDeleteFederationProvider()
  const { data: roles = [] } = useIamRoles()

  const [form, setForm] = useState<FederationForm>(() => (isNew ? newProviderForm() : DEFAULT_FEDERATION_FORM))
  const [savedForm, setSavedForm] = useState<FederationForm>(DEFAULT_FEDERATION_FORM)
  const [loaded, setLoaded] = useState<FederationProviderConfig | undefined>(undefined)
  const [error, setError] = useState<string | null>(null)
  const [saveStatus, setSaveStatus] = useState<'idle' | 'saved'>('idle')
  const [yamlAdvanced, setYamlAdvanced] = useState(false)
  const { width: yamlWidth, handleMouseDown: yamlDragStart } = useResizablePanel(320)
  const savedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  // the stored provider replaces the form once each time it (re)loads
  if (existing && existing !== loaded) {
    setLoaded(existing)
    const f = configToForm(existing)
    setForm(f)
    setSavedForm(f)
  }

  useEffect(() => () => { if (savedTimerRef.current) clearTimeout(savedTimerRef.current) }, [])

  const set = <K extends keyof FederationForm>(k: K) => (val: FederationForm[K]) =>
    setForm((f) => ({ ...f, [k]: val }))

  const isDirty = JSON.stringify(form) !== JSON.stringify(savedForm)
  const problemsOf = (f: FederationForm) => formProblems(f, isNew, taken)

  const doSave = async () => {
    setError(null)
    const [problem] = problemsOf(form)
    if (problem) { setError(problem); return }

    const cfg = formToConfig(form)
    // the API takes the provider name; it adds the .yaml itself
    const name = cfg.metadata.name
    try {
      await save.mutateAsync({ name, body: cfg })
      setSavedForm(form)
      setYamlAdvanced(false)
      setSaveStatus('saved')
      if (savedTimerRef.current) clearTimeout(savedTimerRef.current)
      savedTimerRef.current = setTimeout(() => setSaveStatus('idle'), 2500)
      onSaved(name)
    } catch (e: unknown) {
      setError(e instanceof Error && e.message ? `Not saved: ${e.message}` : 'Failed to save. Is the engine running?')
    }
  }

  const handleFormSubmit = (e: FormEvent) => { e.preventDefault(); doSave() }

  const handleDelete = async () => {
    if (!existingName) return
    if (!confirm(`Delete provider "${existingName}"?`)) return
    try {
      await del.mutateAsync(existingName)
      onDeleted()
    } catch {
      setError('Failed to delete.')
    }
  }

  if (!isNew && !loaded) {
    return (
      <p className={`p-6 text-xs ${loadError ? 'text-red-400' : 'text-slate-500'}`}>
        {loadError ? `Could not read federation/${existingName}.yaml: ${loadError.message}` : 'Loading…'}
      </p>
    )
  }

  const type = form.provider
  const info = isProviderType(type) ? PROVIDERS[type] : undefined
  const isTuvl = type === 'tuvl'
  const showUsers = type === 'github' || form.allowedUsers.length > 0
  const showTuvlOptions = isTuvl || !!(form.syncRoles || form.publishRoles || form.localLogin)
  const rolesFromIam = isTuvl && form.syncRoles !== 'off'
  const roleNames = roles.map((r) => r.name)
  const role = form.defaultRole.trim()
  const roleHint = rolesFromIam
    ? "Used only with Sync roles off: the central IAM decides who holds this application's roles."
    : role && roleNames.length > 0 && !roleNames.includes(role)
      ? `No role named '${role}' exists here yet: new users get no role until it does.`
      : 'Given to a user on their first sign-in, when the role exists.'
  const unused = unusedFields(form)
  const previewObj = formToConfig(form)
  const shownName = providerName(form) || info?.name || '<name>'
  const secretHint = form.clientSecret === '***'
    ? '*** keeps the stored secret; type a new value or a ${VAR} to replace it.'
    : 'Use ${ENV_VAR} so the secret stays out of the project files.'

  const clientFields = (
    <>
      <Field id="fed-client-id" label="Client ID" required
        hint={info?.clientIdHint ?? 'Use ${ENV_VAR_NAME} to reference an environment variable.'}>
        <TextInput id="fed-client-id" value={form.clientId} onChange={set('clientId')} required
          placeholder={info?.clientId ?? '${CLIENT_ID}'} />
      </Field>
      <Field id="fed-client-secret" label="Client secret" required
        hint={isTuvl ? `The client's client_secret at the central IAM. ${secretHint}` : secretHint}>
        <TextInput id="fed-client-secret" value={form.clientSecret} onChange={set('clientSecret')} required
          placeholder={info?.clientSecret ?? '${CLIENT_SECRET}'} />
      </Field>
    </>
  )

  const urlFields = (required: boolean) =>
    (['auth_url', 'token_url', 'userinfo_url'] as const).map((key) => (
      <Field key={key} id={`fed-${key}`} label={URL_LABEL[key]} required={required}>
        <TextInput id={`fed-${key}`} value={form[URL_FIELD[key]]} onChange={set(URL_FIELD[key])} required={required}
          placeholder={builtinUrl(type, key, form.tenantId) ?? EXAMPLE_URL[key]} />
      </Field>
    ))

  return (
    <form onSubmit={handleFormSubmit} className="flex flex-1 min-h-0 overflow-hidden">
      {/* ── Scrollable form fields ── */}
      <div className="flex-1 overflow-y-auto p-6 min-w-0">
        <div className="max-w-lg space-y-6">

          <section>
            <h3 className={sectionCls}>Provider</h3>
            <div className="space-y-3">
              <Field id="fed-provider" label="Provider type" required
                hint={isNew ? 'Each type asks for what it needs; changing it starts that type afresh.' : 'Fixed once the provider is saved.'}>
                <select id="fed-provider" value={type} onChange={(e) => setForm((f) => switchProvider(f, e.target.value))}
                  className={inputCls} disabled={!isNew}>
                  {PROVIDER_TYPES.map((t) => <option key={t} value={t}>{PROVIDERS[t].label}</option>)}
                  {!info && <option value={type}>{type} (unknown)</option>}
                </select>
              </Field>
              <div className="grid grid-cols-2 gap-3">
                <Field id="fed-name" label="Name" required
                  hint={isNew ? 'Saved as federation/<name>.yaml; part of the redirect URI.' : `In federation/${existingName}.yaml.`}>
                  <TextInput id="fed-name" value={form.name} onChange={set('name')} placeholder={info?.name || 'sso'}
                    disabled={!isNew} required />
                </Field>
                <Field id="fed-description" label="Description">
                  <TextInput id="fed-description" value={form.description} onChange={set('description')}
                    placeholder={info?.description} />
                </Field>
              </div>
              {!isTuvl && form.issuer && (
                <Field id="fed-issuer" label="Issuer" hint="For provider type tuvl only: clear it.">
                  <TextInput id="fed-issuer" value={form.issuer} onChange={set('issuer')} />
                </Field>
              )}
              <div className="flex items-center gap-3">
                <button type="button" role="switch" aria-checked={form.enabled} aria-label="Enabled"
                  onClick={() => setForm((f) => ({ ...f, enabled: !f.enabled, enabledText: undefined }))}
                  className={`relative inline-flex h-4 w-7 rounded-full transition-colors ${form.enabled ? 'bg-emerald-500' : 'bg-rose-600/80'}`}>
                  <span className={`absolute top-0.5 left-0.5 h-3 w-3 rounded-full bg-white shadow transition-transform ${form.enabled ? 'translate-x-3' : 'translate-x-0'}`} />
                </button>
                <span className={`text-sm ${form.enabled ? 'text-slate-300' : 'text-rose-400'}`}>
                  {form.enabledText !== undefined ? (
                    <>Set by <code className="font-mono text-xs">{form.enabledText}</code>: the switch replaces it</>
                  ) : form.enabled ? 'Enabled' : 'Disabled: the engine skips this provider'}
                </span>
              </div>
            </div>
          </section>

          {isTuvl ? (
            <section>
              <h3 className={sectionCls}>Central IAM</h3>
              <p className={introCls}>
                Users sign in at another tuvl application that serves as the OpenID provider. Its endpoints and
                keys come from the issuer's discovery document, and PKCE is always used.
              </p>
              <div className="space-y-3">
                <Field id="fed-issuer" label="Issuer" required
                  hint="The central IAM's TUVL_OIDC_ISSUER: https://, or http:// to this machine. A ${VAR} works too.">
                  <TextInput id="fed-issuer" value={form.issuer} onChange={set('issuer')} required
                    placeholder="https://iam.example.com" />
                </Field>
                {clientFields}
              </div>
            </section>
          ) : (
            <section>
              <h3 className={sectionCls}>Credentials</h3>
              <div className="space-y-3">
                {clientFields}
                {type === 'microsoft' && (
                  <Field id="fed-tenant" label="Tenant"
                    hint="common (the default): any work, school or personal account; organizations; consumers; or your directory (tenant) ID to admit one organization only.">
                    <TextInput id="fed-tenant" value={form.tenantId} onChange={set('tenantId')} placeholder="common" />
                  </Field>
                )}
              </div>
            </section>
          )}

          {type === 'custom' && (
            <section>
              <h3 className={sectionCls}>Endpoints</h3>
              <p className={introCls}>
                A custom provider has no built-in addresses: give its three endpoints and the scope to ask for. An
                OpenID Connect provider lists them at /.well-known/openid-configuration.
              </p>
              <div className="space-y-3">
                {urlFields(true)}
                <Field id="fed-scope" label="Scope" required hint="Space-separated. The profile must carry the user's email.">
                  <TextInput id="fed-scope" value={form.scope} onChange={set('scope')} placeholder={CUSTOM_SCOPE} required />
                </Field>
                <Field id="fed-pkce" label="PKCE" hint="S256. Turn it on when the provider supports it.">
                  <TriSelect id="fed-pkce" value={form.pkce} onChange={set('pkce')} fallback="off" />
                </Field>
              </div>
            </section>
          )}

          {showTuvlOptions && (
            <section>
              <h3 className={sectionCls}>Roles and local sign-in</h3>
              <div className="space-y-3">
                <Field id="fed-sync-roles" label="Sync roles"
                  hint="On: at each sign-in the user gets exactly the roles of this application that the central IAM grants them. Off: roles are managed here, and Default role applies.">
                  <TriSelect id="fed-sync-roles" value={form.syncRoles} onChange={set('syncRoles')} fallback="on" />
                </Field>
                <Field id="fed-publish-roles" label="Publish roles"
                  hint="On: at startup this application sends its roles to the central IAM, where they can then be granted.">
                  <TriSelect id="fed-publish-roles" value={form.publishRoles} onChange={set('publishRoles')} fallback="off" />
                </Field>
                <Field id="fed-local-login" label="Local sign-in"
                  hint="Password sign-in here (POST /auth/token) next to the central IAM: off, only users holding iam:admin (a break-glass administrator), or everyone.">
                  <select id="fed-local-login" value={form.localLogin}
                    onChange={(e) => set('localLogin')(e.target.value as FederationForm['localLogin'])} className={inputCls}>
                    <option value="">Default (off)</option>
                    <option value="off">Off</option>
                    <option value="admins">Admins only</option>
                    <option value="all">Everyone</option>
                  </select>
                </Field>
              </div>
            </section>
          )}

          <section>
            <h3 className={sectionCls}>Access control</h3>
            <p className={introCls}>Who may sign in through this provider, and the role a new user gets.</p>
            <div className="space-y-3">
              <Field id="fed-domains" label="Allowed domains" hint="Press Enter or , to add. Leave empty to allow any email domain.">
                <TagInput id="fed-domains" values={form.allowedDomains} onChange={set('allowedDomains')} normalize={domain}
                  placeholder="example.com" />
              </Field>
              {showUsers && (
                <Field id="fed-users" label="Allowed users" hint="GitHub login handles. Leave empty to allow anyone the domains allow.">
                  <TagInput id="fed-users" values={form.allowedUsers} onChange={set('allowedUsers')} normalize={handle}
                    placeholder="octocat" />
                </Field>
              )}
              <Field id="fed-default-role" label="Default role" hint={roleHint}>
                <TextInput id="fed-default-role" value={form.defaultRole} onChange={set('defaultRole')} placeholder="viewer"
                  disabled={rolesFromIam} list="fed-roles" />
                <datalist id="fed-roles">
                  {roleNames.map((n) => <option key={n} value={n} />)}
                </datalist>
              </Field>
            </div>
          </section>

          {info?.urls && (
            <section>
              <h3 className={sectionCls}>Overrides</h3>
              <p className={introCls}>Leave blank to use {info.label}'s built-in values, shown greyed.</p>
              <div className="space-y-3">
                <Field id="fed-scope" label="Scope">
                  <TextInput id="fed-scope" value={form.scope} onChange={set('scope')} placeholder={info.scope} />
                </Field>
                <Field id="fed-pkce" label="PKCE" hint="S256 proof key on the authorization-code flow.">
                  <TriSelect id="fed-pkce" value={form.pkce} onChange={set('pkce')}
                    fallback={PKCE_BY_DEFAULT.has(type) ? 'on' : 'off'} />
                </Field>
                {urlFields(false)}
              </div>
            </section>
          )}

          {unused.length > 0 && (
            <p className="rounded-lg border border-amber-800/50 bg-amber-950/20 px-3 py-2 text-[11px] text-amber-300">
              Not used by {info?.label ?? type}, so left out when you save: {unused.map((k) => `spec.${k}`).join(', ')}.
            </p>
          )}

          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <p className="mb-1 text-xs font-semibold text-slate-400">Redirect URI</p>
            <p className="font-mono text-xs text-violet-300 break-all">
              {`{TUVL_OAUTH_BASE_URL}/auth/oauth/${shownName}/callback`}
            </p>
            <p className="mt-1.5 text-[10px] text-slate-600">
              {info?.redirect ?? 'Register it with the provider.'} TUVL_OAUTH_BASE_URL is this application's public address.
            </p>
          </section>

          {error && !yamlAdvanced && <p className="text-xs text-red-400">{error}</p>}

          {/* Actions */}
          <div className="flex items-center gap-3 pb-6">
            <button type="submit" disabled={save.isPending || !isDirty}
              className="rounded-lg bg-violet-600 px-5 py-2 text-sm font-medium text-white hover:bg-violet-500 disabled:opacity-40 transition-colors">
              {save.isPending ? 'Saving…' : saveStatus === 'saved' ? '✓ Saved' : 'Save'}
            </button>
            <button type="button" onClick={isNew ? onCancel : () => { setForm(savedForm); setError(null) }}
              disabled={!isNew && !isDirty}
              className="rounded-lg border border-slate-700 px-4 py-2 text-sm text-slate-400 hover:border-slate-600 hover:text-slate-200 disabled:opacity-40 transition-colors">
              {isNew ? 'Cancel' : 'Revert'}
            </button>
            {existingName && (
              <button type="button" onClick={handleDelete} disabled={del.isPending}
                className="ml-auto rounded-lg border border-red-900/50 px-4 py-2 text-sm text-red-500 hover:bg-red-900/20 hover:text-red-400 disabled:opacity-40 transition-colors">
                {del.isPending ? 'Deleting…' : 'Delete'}
              </button>
            )}
          </div>
        </div>
      </div>

      {/* ── YAML panel ── */}
      <aside aria-label="Provider YAML" style={{ width: yamlWidth }} className="shrink-0 relative border-l border-slate-800">
        <div
          onMouseDown={yamlDragStart}
          className="absolute left-0 top-0 h-full w-1 cursor-col-resize hover:bg-violet-500/40 transition-colors z-10"
        />
        <YamlPanel
          obj={previewObj}
          className="w-full bg-slate-950/50"
          saveLabel="Validate & Save"
          advanced={yamlAdvanced}
          onAdvancedChange={(v) => { setYamlAdvanced(v); if (!v) setError(null) }}
          onParsed={(doc) => setForm(configToForm(doc as FederationProviderConfig))}
          validate={(doc) => problemsOf(configToForm(doc as FederationProviderConfig))[0] ?? null}
          onSave={doSave}
          savePending={save.isPending}
          saveError={yamlAdvanced ? error : null}
        />
      </aside>
    </form>
  )
}

// ── Provider card ─────────────────────────────────────────────────────────────

function ProviderCard({
  name,
  selected,
  onClick,
}: {
  name: string
  selected: boolean
  onClick: () => void
}) {
  const { data: cfg } = useFederationProvider(name)
  const type = cfg?.spec.provider ?? ''
  const look = LOOK[type]
  const fromEnv = typeof cfg?.enabled === 'string' && cfg.enabled.includes('${')
  const enabled = isOn(cfg?.enabled)
  const domains = cfg?.spec.allowed_domains ?? []

  return (
    <button type="button" onClick={onClick}
      className={`w-full rounded-xl border p-4 text-left transition-all ${
        selected
          ? 'border-violet-600/60 bg-violet-900/20 ring-1 ring-violet-600/30'
          : `${look?.color ?? 'border-slate-700 bg-slate-900/40'} hover:border-slate-600`
      }`}>
      <div className="flex items-center gap-3">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-slate-700 bg-slate-800 text-sm font-bold text-slate-300">
          {look?.icon ?? name[0].toUpperCase()}
        </div>
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold text-slate-200">{name}</p>
          <p className="truncate text-[10px] text-slate-500">{isProviderType(type) ? PROVIDERS[type].label : type}</p>
          {domains.length > 0 ? (
            <p className="truncate text-[10px] text-violet-400 font-mono">{domains.join(', ')}</p>
          ) : cfg?.metadata.description ? (
            <p className="truncate text-xs text-slate-500">{cfg.metadata.description}</p>
          ) : null}
        </div>
        <span className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${
          fromEnv ? 'bg-slate-700/60 text-slate-300' : enabled ? 'bg-emerald-900/50 text-emerald-400' : 'bg-slate-700/60 text-slate-500'
        }`}>
          {fromEnv ? 'env' : enabled ? 'on' : 'off'}
        </span>
      </div>
    </button>
  )
}

// ── Page ──────────────────────────────────────────────────────────────────────

export function FederationPage() {
  const { data: providers = [], isLoading } = useFederationProviders()
  const [selected, setSelected] = useState<string | null>(null)
  const [isNew, setIsNew] = useState(false)
  const names = providers.map((name) => name.replace(/\.yaml$/, ''))

  const handleNew = () => {
    setSelected(null)
    setIsNew(true)
  }

  const handleSaved = (name: string) => {
    setIsNew(false)
    setSelected(name)
  }

  const handleDeleted = () => {
    setSelected(null)
    setIsNew(false)
  }

  const showForm = isNew || selected !== null

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <TopBar title="Federation" />

      <div className="flex flex-1 min-h-0 overflow-hidden">
        {/* Sidebar list */}
        <div className="flex w-64 shrink-0 flex-col border-r border-slate-800">
          <div className="flex items-center justify-between px-4 py-3 border-b border-slate-800">
            <span className="text-xs font-semibold uppercase tracking-widest text-slate-500">Providers</span>
            <button onClick={handleNew} title="Add provider" aria-label="Add provider"
              className="flex h-7 w-7 items-center justify-center rounded-md text-sky-400 hover:bg-sky-900/30 hover:text-sky-300 transition-colors text-xl leading-none">
              +
            </button>
          </div>

          <div className="flex-1 overflow-y-auto p-3 space-y-2">
            {isLoading && (
              <>
                {[1, 2].map((i) => (
                  <div key={i} className="h-16 animate-pulse rounded-xl border border-slate-800 bg-slate-800/40" />
                ))}
              </>
            )}

            {!isLoading && providers.length === 0 && !isNew && (
              <p className="px-2 py-4 text-center text-xs text-slate-600">No providers configured yet.</p>
            )}

            {names.map((name) => (
              <ProviderCard
                key={name}
                name={name}
                selected={selected === name}
                onClick={() => { setSelected(name); setIsNew(false) }}
              />
            ))}

            {isNew && (
              <div className="rounded-xl border border-dashed border-violet-700/50 bg-violet-900/10 p-4 text-center text-xs text-violet-400">
                New provider…
              </div>
            )}
          </div>
        </div>

        {/* Detail panel */}
        <div className="flex flex-1 min-w-0 flex-col overflow-hidden">
          {!showForm && (
            <div className="flex flex-1 items-center justify-center h-full">
              <EmptyState onNew={handleNew} some={names.length > 0} />
            </div>
          )}
          {showForm && (
            <ProviderForm
              key={selected ?? 'new'}
              existingName={selected ?? undefined}
              taken={names}
              onSaved={handleSaved}
              onDeleted={handleDeleted}
              onCancel={() => setIsNew(false)}
            />
          )}
        </div>
      </div>
    </div>
  )
}
