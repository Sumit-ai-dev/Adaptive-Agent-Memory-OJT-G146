import { useEffect, useState } from 'react'
import { Key, Copy, Check, Trash2, Plus } from 'lucide-react'
import { useAuth } from '../context/AuthContext'
import { supabase } from '../lib/supabase'

interface ApiKeyItem {
  id: string
  name: string
  key_prefix: string
  created_at: number
  last_used_at?: number | null
}

const API_BASE = (import.meta.env.VITE_API_URL || '').replace(/\/+$/, '')

export default function ApiKeysCard() {
  const { user } = useAuth()
  const [keys, setKeys] = useState<ApiKeyItem[]>([])
  const [newKeyName, setNewKeyName] = useState('')
  const [createdKey, setCreatedKey] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const getToken = async () => {
    const res = await supabase?.auth.getSession()
    return res?.data?.session?.access_token ?? null
  }

  const fetchKeys = async () => {
    const token = await getToken()
    if (!token) return
    try {
      const res = await fetch(`${API_BASE}/api/v1/auth/api-keys`, {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (res.ok) {
        const data = await res.json()
        setKeys(data.keys || [])
      }
    } catch {
      // ignore initial fetch errors
    }
  }

  useEffect(() => {
    let active = true
    setCreatedKey(null)
    setError(null)
    const load = async () => {
      const token = await getToken()
      if (!token || !active) return
      try {
        const res = await fetch(`${API_BASE}/api/v1/auth/api-keys`, {
          headers: { Authorization: `Bearer ${token}` },
        })
        if (res.ok && active) {
          const data = await res.json()
          setKeys(data.keys || [])
        }
      } catch {
        // ignore initial fetch errors
      }
    }
    load()
    return () => {
      active = false
    }
  }, [user?.id])

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    const token = await getToken()
    if (!token) {
      setError('Sign in to generate an API key.')
      return
    }
    setLoading(true)
    setError(null)
    try {
      const res = await fetch(`${API_BASE}/api/v1/auth/api-keys`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ name: newKeyName.trim() || 'Default Key' }),
      })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const data = await res.json()
      setCreatedKey(data.key)
      setNewKeyName('')
      await fetchKeys()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to create API key')
    } finally {
      setLoading(false)
    }
  }

  const handleRevoke = async (id: string) => {
    const token = await getToken()
    if (!token) return
    try {
      const res = await fetch(`${API_BASE}/api/v1/auth/api-keys/${id}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${token}` },
      })
      if (res.ok) {
        setKeys((prev) => prev.filter((k) => k.id !== id))
      }
    } catch {
      // ignore
    }
  }

  const handleCopy = () => {
    if (!createdKey) return
    navigator.clipboard.writeText(createdKey)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div className="rounded-lg border border-[#242422] bg-[#161614] p-6 space-y-4">
      <div className="flex items-center justify-between border-b border-[#242422] pb-3">
        <div className="flex items-center gap-2">
          <Key size={16} className="text-[#4EAA79]" />
          <h3 className="text-xs font-mono font-bold uppercase tracking-wider text-[#EDECE8]">
            AEMA Platform API Keys (MCP · Extension · SDK)
          </h3>
        </div>
      </div>

      <p className="text-[11px] font-mono text-[#7E7D77]">
        Generate a personal <code className="text-[#EDECE8]">aema_sk_...</code> key to connect Cursor MCP, the Chrome Extension, or the Python/TS SDK to your account&apos;s memory bank.
      </p>

      <form onSubmit={handleCreate} className="flex gap-2">
        <input
          type="text"
          value={newKeyName}
          onChange={(e) => setNewKeyName(e.target.value)}
          placeholder="Key name (e.g. Cursor MCP)"
          className="flex-1 px-3 py-2 rounded bg-[#141412] border border-[#242422] text-xs font-mono text-[#EDECE8] focus:outline-none focus:border-[#4EAA79]"
        />
        <button
          type="submit"
          disabled={loading}
          className="px-4 py-2 rounded bg-[#4EAA79] hover:bg-[#5EBA89] text-[#141412] font-semibold text-xs flex items-center gap-1.5 transition-colors cursor-pointer disabled:opacity-50"
        >
          <Plus size={13} />
          <span>{loading ? 'Generating...' : 'Generate Key'}</span>
        </button>
      </form>

      {error && <p className="text-[11px] font-mono text-red-400">{error}</p>}

      {createdKey && (
        <div className="p-3 rounded bg-[#141412] border border-[#4EAA79]/40 space-y-1.5">
          <div className="flex items-center justify-between text-[11px] font-mono text-[#4EAA79]">
            <span>Copy your new API key now — it won&apos;t be shown again:</span>
            <button
              type="button"
              onClick={handleCopy}
              className="flex items-center gap-1 px-2 py-0.5 rounded bg-[#242422] text-[#EDECE8] hover:bg-[#2f2f2c] cursor-pointer"
            >
              {copied ? <Check size={12} /> : <Copy size={12} />}
              <span>{copied ? 'Copied' : 'Copy'}</span>
            </button>
          </div>
          <code className="block text-xs font-mono text-[#EDECE8] break-all select-all">{createdKey}</code>
        </div>
      )}

      <details className="rounded border border-[#242422] bg-[#141412] p-3 text-[11px] font-mono">
        <summary className="cursor-pointer text-[#EDECE8] font-semibold">
          Quick Connect Snippets (Cursor MCP · Python · TypeScript)
        </summary>
        <div className="mt-3 space-y-2.5 text-[#7E7D77]">
          <div>
            <div className="text-[#4EAA79] mb-1">Cursor MCP (~/.cursor/mcp.json)</div>
            <pre className="p-2 rounded bg-[#0e0e0c] text-[#EDECE8] overflow-x-auto">{`{
  "mcpServers": {
    "aema-memory": {
      "url": "https://aema.live/mcp/sse",
      "headers": { "Authorization": "Bearer ${createdKey || 'aema_sk_YOUR_KEY'}" }
    }
  }
}`}</pre>
          </div>
          <div>
            <div className="text-[#4EAA79] mb-1">Python (pip install aema httpx)</div>
            <pre className="p-2 rounded bg-[#0e0e0c] text-[#EDECE8] overflow-x-auto">{`import httpx
r = httpx.get("https://aema.live/api/v1/auth/api-keys",
              headers={"Authorization": "Bearer ${createdKey || 'aema_sk_YOUR_KEY'}"})
print(r.json())`}</pre>
          </div>
          <div>
            <div className="text-[#4EAA79] mb-1">TypeScript (npm i @sumitaidev/aema)</div>
            <pre className="p-2 rounded bg-[#0e0e0c] text-[#EDECE8] overflow-x-auto">{`import { AEMAClient } from "@sumitaidev/aema";
const client = new AEMAClient({ baseUrl: "https://aema.live", apiKey: "${createdKey || 'aema_sk_YOUR_KEY'}" });`}</pre>
          </div>
        </div>
      </details>

      {keys.length > 0 && (
        <div className="divide-y divide-[#242422] border border-[#242422] rounded bg-[#141412]">
          {keys.map((k) => (
            <div key={k.id} className="flex items-center justify-between px-3 py-2 text-xs font-mono">
              <div>
                <span className="text-[#EDECE8] font-semibold">{k.name}</span>
                <span className="ml-2 text-[#7E7D77]">{k.key_prefix}</span>
              </div>
              <button
                type="button"
                onClick={() => handleRevoke(k.id)}
                className="text-[#7E7D77] hover:text-red-400 p-1 cursor-pointer"
                title="Revoke key"
              >
                <Trash2 size={13} />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
