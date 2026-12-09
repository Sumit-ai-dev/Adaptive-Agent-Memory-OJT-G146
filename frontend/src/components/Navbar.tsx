import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Github, ArrowRight, Menu, X } from 'lucide-react'
import { useAuth } from '../context/AuthContext'

interface NavbarProps {
  onOpenAuth: (mode: 'signin' | 'signup') => void
}

export default function Navbar({ onOpenAuth }: NavbarProps) {
  const { user } = useAuth()
  const navigate = useNavigate()
  const [mobileOpen, setMobileOpen] = useState(false)

  return (
    <header className="sticky top-0 z-40 w-full border-b border-black/[0.05] bg-white/70 backdrop-blur-md transition-colors">
      <div className="max-w-7xl mx-auto px-4 sm:px-10 lg:px-16 h-14 flex items-center justify-between gap-2">
        {/* Left: Brand Wordmark */}
        <div className="flex items-center gap-8">
          <Link to="/" className="flex items-center gap-2 group">
            <span className="font-mono font-bold text-sm tracking-tight text-[#141413]">
              AEMA
            </span>
          </Link>

          {/* Navigation Links */}
          <nav className="hidden sm:flex items-center gap-6 text-xs text-[#6B6A65]">
            <Link
              to="/docs"
              className="hover:text-[#141413] transition-colors"
            >
              Documentation
            </Link>
            <Link
              to="/research"
              className="hover:text-[#141413] transition-colors"
            >
              Research
            </Link>
            <Link
              to="/benchmarks"
              className="hover:text-[#141413] transition-colors"
            >
              Benchmarks
            </Link>
            <Link
              to="/api-keys"
              className="hover:text-[#141413] transition-colors"
            >
              API Keys
            </Link>
            <a
              href="https://github.com/Sumit-ai-dev/Adaptive-Agent-Memory-OJT-G146"
              target="_blank"
              rel="noopener noreferrer"
              className="flex items-center gap-1.5 hover:text-[#141413] transition-colors"
            >
              <Github size={13} />
              <span>GitHub</span>
            </a>
          </nav>
        </div>

        {/* Right: Actions */}
        <div className="flex items-center gap-2 sm:gap-4 shrink-0">
          {user ? (
            <Link
              to="/dashboard?tab=studio"
              className="px-3 sm:px-3.5 py-1.5 rounded text-xs font-medium text-[#FAFAF7] bg-[#141413] hover:bg-[#2B2B28] transition-colors flex items-center gap-1.5 shadow-sm whitespace-nowrap"
            >
              <span>Open Studio</span>
              <ArrowRight size={13} />
            </Link>
          ) : (
            <>
              <button
                onClick={() => onOpenAuth('signin')}
                className="text-xs text-[#6B6A65] hover:text-[#141413] transition-colors cursor-pointer whitespace-nowrap"
              >
                Sign In
              </button>

              <button
                onClick={() => navigate('/dashboard?demo=true&tab=overview')}
                className="px-3 sm:px-3.5 py-1.5 rounded text-xs font-medium text-[#FAFAF7] bg-[#141413] hover:bg-[#2B2B28] transition-colors flex items-center gap-1.5 cursor-pointer shadow-sm whitespace-nowrap"
              >
                <span>Launch Studio</span>
                <ArrowRight size={13} />
              </button>
            </>
          )}

          {/* Mobile Menu Toggle */}
          <button
            onClick={() => setMobileOpen((prev) => !prev)}
            className="sm:hidden p-1.5 rounded border border-black/10 bg-white/80 text-[#141413] hover:bg-white transition-colors"
            aria-label="Toggle navigation menu"
          >
            {mobileOpen ? <X size={16} /> : <Menu size={16} />}
          </button>
        </div>
      </div>

      {/* Mobile Dropdown Navigation */}
      {mobileOpen && (
        <div className="sm:hidden border-t border-black/[0.06] bg-[#FAFAF7]/95 backdrop-blur-md px-4 py-3 space-y-1 text-xs font-medium text-[#141413]">
          <Link
            to="/docs"
            onClick={() => setMobileOpen(false)}
            className="block px-3 py-2 rounded-md hover:bg-black/[0.04] transition-colors"
          >
            Documentation
          </Link>
          <Link
            to="/research"
            onClick={() => setMobileOpen(false)}
            className="block px-3 py-2 rounded-md hover:bg-black/[0.04] transition-colors"
          >
            Research
          </Link>
          <Link
            to="/benchmarks"
            onClick={() => setMobileOpen(false)}
            className="block px-3 py-2 rounded-md hover:bg-black/[0.04] transition-colors"
          >
            Benchmarks
          </Link>
          <Link
            to="/api-keys"
            onClick={() => setMobileOpen(false)}
            className="block px-3 py-2 rounded-md hover:bg-black/[0.04] transition-colors"
          >
            API Keys
          </Link>
          <a
            href="https://github.com/Sumit-ai-dev/Adaptive-Agent-Memory-OJT-G146"
            target="_blank"
            rel="noopener noreferrer"
            onClick={() => setMobileOpen(false)}
            className="flex items-center gap-2 px-3 py-2 rounded-md hover:bg-black/[0.04] transition-colors"
          >
            <Github size={14} />
            <span>GitHub</span>
          </a>
        </div>
      )}
    </header>
  )
}
