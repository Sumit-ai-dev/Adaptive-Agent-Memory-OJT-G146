import { useState, useEffect, useCallback } from 'react'
import { Link } from 'react-router-dom'
import {
  KeyRound,
  Plus,
  Copy,
  Check,
  Trash2,
  Terminal,
  Cpu,
  Chrome,
  Package,
  ShieldCheck,
  Activity,
  Clock,
  X,
  AlertTriangle,
  BookOpen,
  FlaskConical,
  Award,
  Github,
  ArrowRight,
} from 'lucide-react'
import ThemeToggle from '../components/ThemeToggle'
import AuthModal from '../components/AuthModal'
import { useAuth } from '../context/AuthContext'
import { useTheme } from '../context/ThemeContext'
import { usePageMeta } from '../hooks/usePageMeta'
import { supabase } from '../lib/supabase'

interface ApiKeyItem {
  id: string
  name: string
  key_prefix: string
  created_at: number
  last_used_at?: number | null
  request_count?: number
}

type GuideTab = 'pip' | 'npm' | 'mcp' | 'extension'

const API_BASE = (import.meta.env.VITE_API_URL || '').replace(/\/+$/, '')

function formatDate(ts?: number | null): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  })
}

function formatRelative(ts?: number | null): string {
  if (!ts) return 'Never'
  const diffSec = Math.max(0, Math.floor(Date.now() / 1000 - ts))
  if (diffSec < 60) return 'Just now'
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`
  return `${Math.floor(diffSec / 86400)}d ago`
}

export default function ApiKeysPage() {
  usePageMeta({
    title: 'API Keys & Setup — AEMA',
    description: 'Generate AEMA API keys, monitor per-key request usage, and configure MCP, Python, TypeScript, and Chrome Extension clients.',
    path: '/api-keys',
  })

  const { user } = useAuth()
  const { theme } = useTheme()
  const isLight = theme === 'light'
  const [showAuthModal, setShowAuthModal] = useState(false)
  const [authMode, setAuthMode] = useState<'signin' | 'signup'>('signin')

  const [keys, setKeys] = useState<ApiKeyItem[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [showCreateModal, setShowCreateModal] = useState(false)
  const [newKeyName, setNewKeyName] = useState('')
  const [creating, setCreating] = useState(false)
  const [revealedKey, setRevealedKey] = useState<string | null>(null)
  const [copiedId, setCopiedId] = useState<string | null>(null)

  const [activeTab, setActiveTab] = useState<GuideTab>('pip')

  const handleOpenAuth = (mode: 'signin' | 'signup') => {
    setAuthMode(mode)
    setShowAuthModal(true)
  }

  const getAuthHeaders = useCallback(async (): Promise<Record<string, string>> => {
    if (!supabase) return {}
    const { data } = await supabase.auth.getSession()
    const accessToken = data.session?.access_token
    return accessToken ? { Authorization: `Bearer ${accessToken}` } : {}
  }, [])

  const fetchKeys = useCallback(async () => {
    if (!user) {
      setKeys([])
      return
    }
    setLoading(true)
    setError(null)
    try {
      const headers = await getAuthHeaders()
      const res = await fetch(`${API_BASE}/api/v1/auth/api-keys`, {
        headers,
      })
      if (!res.ok) {
        throw new Error(`Failed to load API keys (${res.status})`)
      }
      const data = await res.json()
      setKeys(Array.isArray(data.keys) ? data.keys : [])
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to fetch API keys')
    } finally {
      setLoading(false)
    }
  }, [user, getAuthHeaders])

  useEffect(() => {
    fetchKeys()
  }, [fetchKeys])

  const handleCreateKey = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!user) {
      handleOpenAuth('signin')
      return
    }
    setCreating(true)
    setError(null)
    try {
      const authHeaders = await getAuthHeaders()
      const res = await fetch(`${API_BASE}/api/v1/auth/api-keys`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...authHeaders,
        },
        body: JSON.stringify({ name: newKeyName.trim() || 'Default Key' }),
      })
      if (!res.ok) {
        throw new Error(`Failed to create key (${res.status})`)
      }
      const created = await res.json()
      setRevealedKey(created.key)
      setNewKeyName('')
      await fetchKeys()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create API key')
    } finally {
      setCreating(false)
    }
  }

  const handleRevokeKey = async (keyId: string) => {
    if (!window.confirm('Revoke this API key? Any client using it will immediately lose access.')) {
      return
    }
    try {
      const headers = await getAuthHeaders()
      const res = await fetch(`${API_BASE}/api/v1/auth/api-keys/${encodeURIComponent(keyId)}`, {
        method: 'DELETE',
        headers,
      })
      if (!res.ok) {
        throw new Error(`Failed to revoke key (${res.status})`)
      }
      setKeys((prev) => prev.filter((k) => k.id !== keyId))
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to revoke API key')
    }
  }

  const copyText = async (text: string, id: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedId(id)
      setTimeout(() => setCopiedId(null), 1800)
    } catch {
      // ignore clipboard errors
    }
  }

  const totalRequests = keys.reduce((acc, k) => acc + (k.request_count ?? 0), 0)
  const latestUsedTs = keys.reduce<number | null>((latest, k) => {
    if (!k.last_used_at) return latest
    return !latest || k.last_used_at > latest ? k.last_used_at : latest
  }, null)

  const sampleKey = revealedKey || 'aema_sk_YOUR_API_KEY'

  const snippets: Record<
    GuideTab,
    {
      title: string
      subtitle: string
      steps: { num: string; title: string; desc: string; code?: string; copyId?: string }[]
    }
  > = {
    pip: {
      title: 'Python SDK (pip)',
      subtitle: 'Install via pip and authenticate with AEMA_API_KEY.',
      steps: [
        {
          num: '01',
          title: 'Install the Python package',
          desc: 'Add the AEMA memory SDK to your environment.',
          code: 'pip install aema-memory',
          copyId: 'pip-1',
        },
        {
          num: '02',
          title: 'Export your API key',
          desc: 'Set AEMA_API_KEY in your shell or .env file.',
          code: `export AEMA_API_KEY="${sampleKey}"`,
          copyId: 'pip-2',
        },
        {
          num: '03',
          title: 'Initialize AEMAClient',
          desc: 'Run tasks with 5-node experiential memory.',
          code: `from aema import AEMAClient\n\nclient = AEMAClient(base_url="https://aema.live", api_key="${sampleKey}")\nres = client.execute("Debug async race condition in FastAPI", domain="coding")`,
          copyId: 'pip-3',
        },
      ],
    },
    npm: {
      title: 'JavaScript / TypeScript (npm)',
      subtitle: 'Authenticate via @aema/sdk or standard fetch headers.',
      steps: [
        {
          num: '01',
          title: 'Install the TypeScript SDK',
          desc: 'Install @aema/sdk in your Node or web project.',
          code: 'npm install @aema/sdk',
          copyId: 'npm-1',
        },
        {
          num: '02',
          title: 'Configure your API key',
          desc: 'Store your key in .env as AEMA_API_KEY.',
          code: `AEMA_API_KEY=${sampleKey}`,
          copyId: 'npm-2',
        },
        {
          num: '03',
          title: 'Call AEMA from your app',
          desc: 'Pass apiKey to AEMAClient or send X-API-Key header.',
          code: `import { AEMAClient } from '@aema/sdk';\n\nconst aema = new AEMAClient({ baseUrl: 'https://aema.live', apiKey: '${sampleKey}' });\nconst result = await aema.execute({ taskInput: 'Summarize Theorem 1', taskDomain: 'research' });`,
          copyId: 'npm-3',
        },
      ],
    },
    mcp: {
      title: 'MCP Server (Claude / Cursor / Antigravity)',
      subtitle: 'Connect AEMA as an MCP server in 3 quick steps.',
      steps: [
        {
          num: '01',
          title: 'Open your MCP config',
          desc: 'Edit claude_desktop_config.json or .mcp.json in your workspace.',
        },
        {
          num: '02',
          title: 'Add the aema-memory server',
          desc: 'Paste this configuration with your API key.',
          code: `{\n  "mcpServers": {\n    "aema-memory": {\n      "command": "npx",\n      "args": ["-y", "@aema/mcp-server"],\n      "env": {\n        "AEMA_BASE_URL": "https://aema.live",\n        "AEMA_API_KEY": "${sampleKey}"\n      }\n    }\n  }\n}`,
          copyId: 'mcp-2',
        },
        {
          num: '03',
          title: 'Restart your AI client',
          desc: 'Your agent now has persistent, trust-calibrated AEMA memory tools.',
        },
      ],
    },
    extension: {
      title: 'AEMA Copilot (Chrome Extension)',
      subtitle: 'Sync your browser side panel & Memory Bank with your account.',
      steps: [
        {
          num: '01',
          title: 'Open AEMA Copilot',
          desc: 'Press Cmd+Shift+E (Mac) or Ctrl+Shift+E (Windows) in Chrome.',
        },
        {
          num: '02',
          title: 'Open Extension Settings (⚙)',
          desc: 'Click the gear icon in the top-right bar of the side panel.',
        },
        {
          num: '03',
          title: 'Paste your AEMA API Key & Save',
          desc: 'Your Memory Bank and 5-node traces now sync 1:1 with your account.',
          code: sampleKey,
          copyId: 'ext-3',
        },
      ],
    },
  }

  return (
    <div
      className={`min-h-screen flex flex-col transition-colors ${
        isLight ? 'bg-[#FAFAF7] text-[#141413]' : 'bg-[#0E0E0D] text-[#EDECE8]'
      }`}
    >
      {/* Top Global Navbar matching Documentation & Benchmarks */}
      <header
        className={`sticky top-0 z-40 w-full border-b backdrop-blur-md transition-colors ${
          isLight
            ? 'border-[#EAE8E3] bg-[#FAFAF7]/95 text-[#141413]'
            : 'border-[#242422] bg-[#141412]/95 text-[#EDECE8]'
        }`}
      >
        <div className="max-w-[1600px] mx-auto px-4 sm:px-8 h-14 flex items-center justify-between gap-4">
          <div className="flex items-center gap-6">
            <Link to="/" className="flex items-center gap-2 group">
              <span
                className={`font-mono font-bold text-sm tracking-tight transition-colors ${
                  isLight ? 'text-[#141413] group-hover:text-black' : 'text-[#EDECE8] group-hover:text-white'
                }`}
              >
                AEMA
              </span>
              <span
                className={`text-[10px] font-mono px-1.5 py-0.5 rounded border ${
                  isLight
                    ? 'bg-[#F0EFEA] border-[#E5E3DC] text-[#6B6A65]'
                    : 'bg-[#1E1E1B] border-[#2E2E2A] text-[#9E9D96]'
                }`}
              >
                API Keys
              </span>
            </Link>

            <nav className="hidden md:flex items-center gap-5 text-xs font-mono">
              <Link
                to="/docs"
                className={`pb-4 pt-4 flex items-center gap-1.5 transition-colors ${
                  isLight ? 'text-[#6B6A65] hover:text-[#141413]' : 'text-[#7E7D77] hover:text-[#EDECE8]'
                }`}
              >
                <BookOpen size={12} />
                <span>Documentation</span>
              </Link>
              <Link
                to="/research"
                className={`pb-4 pt-4 flex items-center gap-1.5 transition-colors ${
                  isLight ? 'text-[#6B6A65] hover:text-[#141413]' : 'text-[#7E7D77] hover:text-[#EDECE8]'
                }`}
              >
                <FlaskConical size={12} />
                <span>Research &amp; Proofs</span>
              </Link>
              <Link
                to="/benchmarks"
                className={`pb-4 pt-4 flex items-center gap-1.5 transition-colors ${
                  isLight ? 'text-[#6B6A65] hover:text-[#141413]' : 'text-[#7E7D77] hover:text-[#EDECE8]'
                }`}
              >
                <Award size={12} />
                <span>Benchmarks</span>
              </Link>
              <span
                className={`font-medium border-b-2 pb-4 pt-4 flex items-center gap-1.5 ${
                  isLight
                    ? 'text-[#141413] border-[#059669]'
                    : 'text-[#EDECE8] border-[#4EAA79]'
                }`}
              >
                <KeyRound size={12} className="text-[#4EAA79]" />
                <span>API Keys</span>
              </span>
              <a
                href="https://github.com/Sumit-ai-dev/Adaptive-Agent-Memory-OJT-G146"
                target="_blank"
                rel="noopener noreferrer"
                className={`pb-4 pt-4 flex items-center gap-1.5 transition-colors ${
                  isLight ? 'text-[#6B6A65] hover:text-[#141413]' : 'text-[#7E7D77] hover:text-[#EDECE8]'
                }`}
              >
                <Github size={12} />
                <span>GitHub</span>
              </a>
            </nav>
          </div>

          <div className="flex items-center gap-3">
            <ThemeToggle />
            <Link
              to="/dashboard?tab=studio"
              className="px-3.5 py-1.5 rounded bg-[#4EAA79] text-[#0E2016] text-xs font-semibold hover:bg-[#3F9668] transition-colors flex items-center gap-1.5"
            >
              <span>Launch Studio</span>
              <ArrowRight size={13} />
            </Link>
          </div>
        </div>
      </header>

      <main className="flex-1 max-w-5xl w-full mx-auto px-6 sm:px-10 py-10 space-y-10">
        {/* Header */}
        <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-4 border-b border-[#20201E] pb-6">
          <div className="space-y-1.5">
            <div className="text-[11px] font-mono uppercase tracking-widest text-[#7E7D77]">
              Authentication &amp; Access
            </div>
            <h1 className="font-serif-headline text-3xl sm:text-4xl font-normal tracking-tight text-[#EDECE8]">
              API Keys
            </h1>
            <p className="text-sm text-[#9E9D96] max-w-2xl">
              Generate scoped <code className="px-1.5 py-0.5 rounded bg-[#1A1A17] border border-[#262624] text-[#4EAA79] font-mono text-xs">aema_sk_...</code> keys to connect your Python/Node SDKs, MCP servers, and Chrome extension to your private AEMA Memory Bank.
            </p>
          </div>

          {user ? (
            <button
              onClick={() => {
                setRevealedKey(null)
                setShowCreateModal(true)
              }}
              className="px-4 py-2.5 rounded-lg bg-[#4EAA79] text-[#0E2016] text-xs font-semibold hover:bg-[#3F9668] transition-colors flex items-center gap-2 cursor-pointer shrink-0 shadow-sm"
            >
              <Plus size={14} />
              <span>Create API Key</span>
            </button>
          ) : (
            <button
              onClick={() => handleOpenAuth('signin')}
              className="px-4 py-2.5 rounded-lg bg-[#4EAA79] text-[#0E2016] text-xs font-semibold hover:bg-[#3F9668] transition-colors flex items-center gap-2 cursor-pointer shrink-0 shadow-sm"
            >
              <KeyRound size={14} />
              <span>Sign In to Generate Key</span>
            </button>
          )}
        </div>

        {/* Usage Summary Cards */}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          <div className="rounded-xl border border-[#20201E] bg-[#131311] p-4 space-y-1">
            <div className="flex items-center justify-between text-xs text-[#7E7D77] font-mono">
              <span>Active Keys</span>
              <KeyRound size={14} className="text-[#4EAA79]" />
            </div>
            <div className="text-2xl font-semibold font-mono text-[#EDECE8]">{user ? keys.length : '—'}</div>
          </div>
          <div className="rounded-xl border border-[#20201E] bg-[#131311] p-4 space-y-1">
            <div className="flex items-center justify-between text-xs text-[#7E7D77] font-mono">
              <span>Total API Requests</span>
              <Activity size={14} className="text-[#4EAA79]" />
            </div>
            <div className="text-2xl font-semibold font-mono text-[#EDECE8]">{user ? totalRequests.toLocaleString() : '—'}</div>
          </div>
          <div className="rounded-xl border border-[#20201E] bg-[#131311] p-4 space-y-1">
            <div className="flex items-center justify-between text-xs text-[#7E7D77] font-mono">
              <span>Last Activity</span>
              <Clock size={14} className="text-[#4EAA79]" />
            </div>
            <div className="text-2xl font-semibold font-mono text-[#EDECE8]">{user ? formatRelative(latestUsedTs) : '—'}</div>
          </div>
        </div>

        {/* Keys Table */}
        <section className="rounded-xl border border-[#20201E] bg-[#131311] overflow-hidden shadow-xl">
          {!user ? (
            <div className="p-8 text-center space-y-3">
              <ShieldCheck size={28} className="mx-auto text-[#4EAA79]" />
              <h2 className="text-sm font-medium text-[#EDECE8]">Sign in to manage your API keys</h2>
              <p className="text-xs text-[#9E9D96] max-w-md mx-auto">
                Your keys isolate your experiential memories and track per-key request usage across SDKs, MCP, and the Chrome extension.
              </p>
              <button
                onClick={() => handleOpenAuth('signin')}
                className="px-4 py-2 rounded-lg bg-[#4EAA79] text-[#0E2016] text-xs font-semibold hover:bg-[#3F9668] cursor-pointer"
              >
                Sign In / Create Account
              </button>
            </div>
          ) : loading ? (
            <div className="p-8 text-center text-xs font-mono text-[#7E7D77]">Loading API keys...</div>
          ) : error ? (
            <div className="p-6 text-center text-xs text-red-400 font-mono">{error}</div>
          ) : keys.length === 0 ? (
            <div className="p-8 text-center space-y-2">
              <p className="text-sm font-medium text-[#EDECE8]">No API keys yet</p>
              <p className="text-xs text-[#9E9D96]">
                Click <strong>Create API Key</strong> above to generate your first key.
              </p>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#181816] border-b border-[#20201E] font-mono text-[11px] text-[#7E7D77] uppercase">
                  <tr>
                    <th className="py-3 px-4">Name</th>
                    <th className="py-3 px-4">Key</th>
                    <th className="py-3 px-4">Created</th>
                    <th className="py-3 px-4">Last Used</th>
                    <th className="py-3 px-4">Usage</th>
                    <th className="py-3 px-4 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1C1C1A]">
                  {keys.map((k) => (
                    <tr key={k.id} className="hover:bg-[#1A1A17] transition-colors">
                      <td className="py-3 px-4 font-medium text-[#EDECE8]">{k.name}</td>
                      <td className="py-3 px-4 font-mono text-[#9E9D96]">
                        <div className="inline-flex items-center gap-1.5">
                          <span>{k.key_prefix}</span>
                          <button
                            onClick={() => copyText(k.key_prefix, `prefix-${k.id}`)}
                            className="p-1 rounded hover:bg-[#262624] text-[#7E7D77] cursor-pointer"
                            title="Copy key prefix"
                          >
                            {copiedId === `prefix-${k.id}` ? <Check size={12} className="text-[#4EAA79]" /> : <Copy size={12} />}
                          </button>
                        </div>
                      </td>
                      <td className="py-3 px-4 font-mono text-[#7E7D77]">{formatDate(k.created_at)}</td>
                      <td className="py-3 px-4 font-mono text-[#7E7D77]">{formatRelative(k.last_used_at)}</td>
                      <td className="py-3 px-4">
                        <span className="inline-flex items-center px-2 py-0.5 rounded-full bg-[#4EAA79]/15 text-[#4EAA79] font-mono text-[11px]">
                          {(k.request_count ?? 0).toLocaleString()} reqs
                        </span>
                      </td>
                      <td className="py-3 px-4 text-right">
                        <button
                          onClick={() => handleRevokeKey(k.id)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-red-500/30 text-red-400 hover:bg-red-500/10 transition-colors cursor-pointer"
                        >
                          <Trash2 size={12} />
                          <span>Revoke</span>
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {/* Step-by-Step Integration Guide */}
        <section className="space-y-4">
          <div className="space-y-1">
            <div className="text-[11px] font-mono uppercase tracking-widest text-[#7E7D77]">
              Integration Guide
            </div>
            <h2 className="font-serif-headline text-2xl font-normal text-[#EDECE8]">
              Connect your API key in 3 steps
            </h2>
          </div>

          {/* Tabs */}
          <div className="flex flex-wrap gap-2">
            {[
              { id: 'pip', label: 'Python (pip)', icon: Terminal },
              { id: 'npm', label: 'Node / TS (npm)', icon: Package },
              { id: 'mcp', label: 'MCP Server', icon: Cpu },
              { id: 'extension', label: 'Chrome Extension', icon: Chrome },
            ].map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                onClick={() => setActiveTab(id as GuideTab)}
                className={`px-3.5 py-2 rounded-lg text-xs font-medium flex items-center gap-1.5 border transition-colors cursor-pointer ${
                  activeTab === id
                    ? 'bg-[#4EAA79] text-[#0E2016] border-[#4EAA79] font-semibold'
                    : 'bg-[#131311] text-[#9E9D96] border-[#20201E] hover:text-[#EDECE8] hover:border-[#2E2E2A]'
                }`}
              >
                <Icon size={13} />
                <span>{label}</span>
              </button>
            ))}
          </div>

          {/* Step-by-Step Cards */}
          <div className="rounded-xl border border-[#20201E] bg-[#131311] p-5 space-y-4 shadow-xl">
            <div className="border-b border-[#20201E] pb-3">
              <div className="text-sm font-medium text-[#EDECE8]">{snippets[activeTab].title}</div>
              <div className="text-xs text-[#9E9D96]">{snippets[activeTab].subtitle}</div>
            </div>

            <div className="space-y-3">
              {snippets[activeTab].steps.map((step) => (
                <div
                  key={step.num}
                  className="rounded-lg border border-[#20201E] bg-[#181816] p-4 space-y-2"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-start gap-3">
                      <span className="font-mono text-xs font-semibold text-[#4EAA79] mt-0.5">
                        {step.num}.
                      </span>
                      <div>
                        <div className="text-xs font-medium text-[#EDECE8]">{step.title}</div>
                        <div className="text-[11px] text-[#9E9D96] mt-0.5">{step.desc}</div>
                      </div>
                    </div>
                    {step.code && step.copyId && (
                      <button
                        onClick={() => copyText(step.code!, step.copyId!)}
                        className="px-2.5 py-1 rounded bg-[#20201E] hover:bg-[#2A2A27] text-[11px] font-mono text-[#EDECE8] flex items-center gap-1 shrink-0 cursor-pointer"
                      >
                        {copiedId === step.copyId ? (
                          <>
                            <Check size={12} className="text-[#4EAA79]" />
                            <span>Copied</span>
                          </>
                        ) : (
                          <>
                            <Copy size={12} />
                            <span>Copy</span>
                          </>
                        )}
                      </button>
                    )}
                  </div>
                  {step.code && (
                    <pre className="mt-2 p-3 rounded bg-[#0E0E0D] border border-[#20201E] text-[11px] font-mono text-[#A3E635] overflow-x-auto leading-relaxed">
                      <code>{step.code}</code>
                    </pre>
                  )}
                </div>
              ))}
            </div>
          </div>
        </section>
      </main>

      {/* Minimal Obsidian Footer */}
      <footer className={`border-t py-6 px-6 sm:px-10 text-xs font-mono ${isLight ? 'border-[#EAE8E3] text-[#6B6A65]' : 'border-[#20201E] text-[#7E7D77]'}`}>
        <div className="max-w-5xl mx-auto flex flex-col sm:flex-row items-center justify-between gap-3">
          <span>© 2026 AEMA · MIT License</span>
          <div className="flex items-center gap-5">
            <Link to="/docs" className="hover:text-[#4EAA79] transition-colors">Documentation</Link>
            <Link to="/benchmarks" className="hover:text-[#4EAA79] transition-colors">Benchmarks</Link>
            <a
              href="https://github.com/Sumit-ai-dev/Adaptive-Agent-Memory-OJT-G146"
              target="_blank"
              rel="noopener noreferrer"
              className="hover:text-[#4EAA79] transition-colors"
            >
              GitHub
            </a>
          </div>
        </div>
      </footer>

      {/* Create API Key Modal */}
      {showCreateModal && (
        <div
          className="fixed inset-0 z-50 bg-black/70 backdrop-blur-xs flex items-center justify-center p-4"
          onClick={() => setShowCreateModal(false)}
        >
          <div
            className="w-full max-w-md rounded-2xl bg-[#131311] border border-[#262624] shadow-2xl p-6 space-y-4 text-[#EDECE8]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-[#20201E] pb-3">
              <h3 className="font-serif-headline text-xl font-normal text-[#EDECE8]">
                {revealedKey ? 'Save your new API key' : 'Create API Key'}
              </h3>
              <button
                onClick={() => setShowCreateModal(false)}
                className="p-1.5 rounded hover:bg-[#20201E] text-[#9E9D96] cursor-pointer"
              >
                <X size={16} />
              </button>
            </div>

            {revealedKey ? (
              <div className="space-y-4">
                <div className="rounded-lg bg-amber-500/10 border border-amber-500/30 p-3 flex gap-2 text-xs text-amber-200">
                  <AlertTriangle size={15} className="shrink-0 mt-0.5 text-amber-400" />
                  <span>Copy this key now. For security, you won&apos;t be able to view it again.</span>
                </div>
                <div className="rounded-lg border border-[#262624] bg-[#0E0E0D] p-3 font-mono text-xs text-[#4EAA79] break-all select-all">
                  {revealedKey}
                </div>
                <div className="flex items-center justify-end gap-2">
                  <button
                    onClick={() => copyText(`AEMA_API_KEY=${revealedKey}`, 'modal-env')}
                    className="px-3 py-2 rounded-lg border border-[#262624] bg-[#181816] text-xs font-mono text-[#EDECE8] hover:bg-[#20201E] cursor-pointer"
                  >
                    {copiedId === 'modal-env' ? 'Copied .env!' : 'Copy .env'}
                  </button>
                  <button
                    onClick={() => copyText(revealedKey, 'modal-key')}
                    className="px-4 py-2 rounded-lg bg-[#4EAA79] text-[#0E2016] text-xs font-semibold hover:bg-[#3F9668] flex items-center gap-1.5 cursor-pointer"
                  >
                    {copiedId === 'modal-key' ? <Check size={13} /> : <Copy size={13} />}
                    <span>{copiedId === 'modal-key' ? 'Copied!' : 'Copy Key'}</span>
                  </button>
                </div>
              </div>
            ) : (
              <form onSubmit={handleCreateKey} className="space-y-4">
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-[#9E9D96]">Key Name</label>
                  <input
                    type="text"
                    value={newKeyName}
                    onChange={(e) => setNewKeyName(e.target.value)}
                    placeholder="e.g., Chrome Extension, MCP Server"
                    className="w-full px-3 py-2 rounded-lg border border-[#262624] bg-[#0E0E0D] text-[#EDECE8] text-xs outline-none focus:border-[#4EAA79]"
                    autoFocus
                  />
                </div>
                <div className="flex items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setShowCreateModal(false)}
                    className="px-4 py-2 rounded-lg border border-[#262624] bg-[#181816] text-xs font-medium text-[#9E9D96] cursor-pointer"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={creating}
                    className="px-4 py-2 rounded-lg bg-[#4EAA79] text-[#0E2016] text-xs font-semibold hover:bg-[#3F9668] disabled:opacity-50 cursor-pointer"
                  >
                    {creating ? 'Generating...' : 'Generate Key'}
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>
      )}

      <AuthModal
        isOpen={showAuthModal}
        onClose={() => setShowAuthModal(false)}
        initialMode={authMode}
      />
    </div>
  )
}

