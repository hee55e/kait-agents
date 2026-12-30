import { useState, type ChangeEvent } from 'react'
import { Play, Clock, CheckCircle, XCircle, Key, ChevronDown, ChevronRight } from 'lucide-react'
import clsx from 'clsx'
import apiClient from '../../api/client'

/** Property schema */
interface PropertySchema {
  type?: string
  description?: string
  default?: unknown
}

/** Input schema */
interface InputSchema {
  type?: string
  properties?: Record<string, PropertySchema>
  required?: string[]
}

/** Tool definition */
interface ToolDefinition {
  inputs?: InputSchema
  parameters?: InputSchema
}

/** Test result */
interface TestResult {
  success: boolean
  result?: unknown
  error?: string
  execution_time_ms?: number
}

/** Component props */
interface ToolTesterProps {
  definition?: ToolDefinition
  toolId?: string
  inputSchema?: InputSchema
}

/** Input field props */
interface InputFieldProps {
  name: string
  schema: PropertySchema
  required: boolean
  value: unknown
  onChange: (value: unknown) => void
}

/** Secret input props */
interface SecretInputProps {
  secrets: Record<string, string>
  onChange: (secrets: Record<string, string>) => void
}

/**
 * Tool Tester Component
 *
 * 도구 테스트 실행 및 결과 Confirm
 */
function ToolTester({ definition, toolId, inputSchema }: ToolTesterProps) {
  const [testInputs, setTestInputs] = useState<Record<string, unknown>>({})
  const [clientSecrets, setClientSecrets] = useState<Record<string, string>>({})
  const [showSecrets, setShowSecrets] = useState(false)
  const [testing, setTesting] = useState(false)
  const [result, setResult] = useState<TestResult | null>(null)

  const handleTest = async () => {
    setTesting(true)
    setResult(null)
    try {
      const response = await apiClient.testUserTool({
        toolId,
        definition: toolId ? undefined : definition as any,
        testInputs,
        clientSecrets: Object.keys(clientSecrets).length > 0 ? clientSecrets : undefined
      })
      setResult(response as TestResult)
    } catch (err) {
      const error = err as { response?: { data?: { detail?: string } }; message?: string }
      setResult({
        success: false,
        error: error.response?.data?.detail || error.message || 'Unknown error'
      })
    } finally {
      setTesting(false)
    }
  }

  // Generate input fields from schema
  const resolvedSchema = inputSchema || definition?.inputs || definition?.parameters || {}
  const properties = resolvedSchema?.properties || {}
  const required = resolvedSchema?.required || []

  return (
    <div className="space-y-4">
      {/* Test Inputs */}
      <div>
        <h4 className="text-xs font-medium text-ide-text mb-2">Test Inputs</h4>
        {Object.keys(properties).length === 0 ? (
          <p className="text-xs text-ide-muted">No inputs defined in schema</p>
        ) : (
          <div className="space-y-3">
            {Object.entries(properties).map(([key, prop]) => (
              <InputField
                key={key}
                name={key}
                schema={prop}
                required={required.includes(key)}
                value={testInputs[key]}
                onChange={value => setTestInputs(prev => ({ ...prev, [key]: value }))}
              />
            ))}
          </div>
        )}
      </div>

      {/* Client Secrets */}
      <div>
        <button
          onClick={() => setShowSecrets(!showSecrets)}
          className="flex items-center gap-1 text-xs text-ide-muted hover:text-ide-text"
        >
          {showSecrets ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          <Key size={14} />
          Client Secrets (API Keys)
        </button>

        {showSecrets && (
          <div className="mt-2 p-3 bg-ide-bg rounded border border-ide-border space-y-2">
            <p className="text-3xs text-ide-muted mb-2">
              Provide API keys or tokens for testing. These are NOT stored.
            </p>
            <SecretInput
              secrets={clientSecrets}
              onChange={setClientSecrets}
            />
          </div>
        )}
      </div>

      {/* Run Test Button */}
      <div className="flex items-center gap-3">
        <button
          onClick={handleTest}
          disabled={testing}
          className="btn-primary text-xs flex items-center gap-1.5"
        >
          <Play size={14} />
          {testing ? 'Testing...' : 'Run Test'}
        </button>

        {result && (
          <div className={clsx(
            'flex items-center gap-1.5 text-xs',
            result.success ? 'status-text-success' : 'status-text-error'
          )}>
            {result.success ? <CheckCircle size={14} /> : <XCircle size={14} />}
            {result.success ? 'Success' : 'Failed'}
            {result.execution_time_ms && (
              <span className="text-ide-muted flex items-center gap-1">
                <Clock size={12} />
                {result.execution_time_ms.toFixed(0)}ms
              </span>
            )}
          </div>
        )}
      </div>

      {/* Result Display */}
      {result && (
        <div className={clsx(
          'p-3 rounded border text-xs',
          result.success
            ? 'status-bg-success status-border-success'
            : 'status-bg-error status-border-error'
        )}>
          <h4 className="font-medium mb-2">
            {result.success ? 'Result' : 'Error'}
          </h4>
          <pre className="font-mono text-xs overflow-x-auto whitespace-pre-wrap">
            {result.success
              ? JSON.stringify(result.result, null, 2)
              : result.error}
          </pre>
        </div>
      )}
    </div>
  )
}

/**
 * Dynamic Input Field based on schema type
 */
function InputField({ name, schema, required, value, onChange }: InputFieldProps) {
  const type = schema.type || 'string'
  const description = schema.description

  const handleTextChange = (e: ChangeEvent<HTMLInputElement>) => {
    onChange(e.target.value)
  }

  const handleNumberChange = (e: ChangeEvent<HTMLInputElement>) => {
    onChange(e.target.value ? Number(e.target.value) : undefined)
  }

  const handleCheckboxChange = (e: ChangeEvent<HTMLInputElement>) => {
    onChange(e.target.checked)
  }

  const handleArrayChange = (e: ChangeEvent<HTMLTextAreaElement>) => {
    onChange(e.target.value.split('\n').filter(Boolean))
  }

  const handleObjectChange = (e: ChangeEvent<HTMLTextAreaElement>) => {
    try {
      onChange(JSON.parse(e.target.value))
    } catch {
      // Ignore parse errors while typing
    }
  }

  return (
    <div>
      <label className="block text-xs text-ide-muted mb-1">
        {name}
        {required && <span className="status-text-error ml-1">*</span>}
        {description && <span className="text-ide-muted ml-2">- {description}</span>}
      </label>

      {type === 'string' && (
        <input
          type="text"
          value={(value as string) || ''}
          onChange={handleTextChange}
          placeholder={String(schema.default || '') || `Enter ${name}`}
          className="input-sm w-full"
        />
      )}

      {(type === 'integer' || type === 'number') && (
        <input
          type="number"
          value={(value as number) ?? ''}
          onChange={handleNumberChange}
          placeholder={schema.default?.toString() || '0'}
          className="input-sm w-full"
        />
      )}

      {type === 'boolean' && (
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={(value as boolean) ?? (schema.default as boolean) ?? false}
            onChange={handleCheckboxChange}
            className="rounded border-ide-border"
          />
          <span className="text-xs text-ide-text">{name}</span>
        </label>
      )}

      {type === 'array' && (
        <textarea
          value={Array.isArray(value) ? (value as string[]).join('\n') : ''}
          onChange={handleArrayChange}
          placeholder="One item per line"
          rows={3}
          className="input-sm w-full resize-none font-mono text-xs"
        />
      )}

      {type === 'object' && (
        <textarea
          value={value ? JSON.stringify(value, null, 2) : ''}
          onChange={handleObjectChange}
          placeholder="{}"
          rows={4}
          className="input-sm w-full resize-none font-mono text-xs"
        />
      )}
    </div>
  )
}

/**
 * Secret Input Component
 */
function SecretInput({ secrets, onChange }: SecretInputProps) {
  const [newKey, setNewKey] = useState('')
  const [newValue, setNewValue] = useState('')

  const addSecret = () => {
    if (newKey && newValue) {
      onChange({ ...secrets, [newKey]: newValue })
      setNewKey('')
      setNewValue('')
    }
  }

  const removeSecret = (key: string) => {
    const updated = { ...secrets }
    delete updated[key]
    onChange(updated)
  }

  return (
    <div className="space-y-2">
      {Object.entries(secrets).map(([key, value]) => (
        <div key={key} className="flex items-center gap-2">
          <span className="text-xs text-ide-muted flex-1">{key}</span>
          <span className="text-xs text-ide-text flex-1">{'*'.repeat(Math.min(value.length, 20))}</span>
          <button
            onClick={() => removeSecret(key)}
            className="text-xs status-text-error hover:opacity-80"
          >
            Remove
          </button>
        </div>
      ))}

      <div className="flex items-center gap-2">
        <input
          type="text"
          value={newKey}
          onChange={e => setNewKey(e.target.value)}
          placeholder="Variable name (e.g., API_KEY)"
          className="input-sm flex-1 text-xs"
        />
        <input
          type="password"
          value={newValue}
          onChange={e => setNewValue(e.target.value)}
          placeholder="Value"
          className="input-sm flex-1 text-xs"
        />
        <button
          onClick={addSecret}
          disabled={!newKey || !newValue}
          className="btn-secondary text-xs"
        >
          Add
        </button>
      </div>
    </div>
  )
}

export default ToolTester
