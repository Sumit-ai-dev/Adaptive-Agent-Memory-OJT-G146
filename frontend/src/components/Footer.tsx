import { Link } from 'react-router-dom'

export default function Footer() {
  return (
    <footer className="relative overflow-hidden border-t border-[#EAE8E3] bg-[#FAFAF7] pt-14 pb-8 text-[#7E7D77]">
      {/* Subtle sky/cloud bookend matching the hero section */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 bg-top bg-cover bg-no-repeat opacity-80"
        style={{
          backgroundImage: "url('/images/hero-sky-bg.jpg')",
        }}
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0"
        style={{
          background:
            'linear-gradient(to bottom, #FAFAF7 0%, rgba(250, 250, 247, 0.35) 50%, rgba(250, 250, 247, 0.1) 100%)',
        }}
      />
      <div className="relative z-10 max-w-7xl mx-auto px-6 sm:px-10 lg:px-16">
        <div className="grid grid-cols-1 md:grid-cols-12 gap-12 pb-12 border-b border-[#EAE8E3]">
          {/* Left: Brand Wordmark + Full Description (7 cols) */}
          <div className="md:col-span-7 space-y-3">
            <div className="text-xl font-semibold tracking-tight text-[#141413]">
              AEMA
            </div>
            <p className="text-sm text-[#6B6A65] leading-relaxed max-w-lg">
              Reliability-aware experiential memory for AI agents. AEMA scores past execution traces, updates trust via Asymmetric EMA, and deterministically quarantines negative transfer before it reaches your agent.
            </p>
          </div>

          {/* Right: 2 Clean Columns (5 cols) */}
          <div className="md:col-span-5 grid grid-cols-2 gap-8">
            {/* Explore */}
            <div className="space-y-3">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-[#141413]">
                Explore
              </div>
              <div className="flex flex-col gap-2.5 text-sm text-[#6B6A65]">
                <Link to="/docs" className="hover:text-[#141413] transition-colors w-fit">
                  Documentation
                </Link>
                <Link to="/research" className="hover:text-[#141413] transition-colors w-fit">
                  Research
                </Link>
                <Link to="/benchmarks" className="hover:text-[#141413] transition-colors w-fit">
                  Benchmarks
                </Link>
              </div>
            </div>

            {/* Connect */}
            <div className="space-y-3">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-[#141413]">
                Connect
              </div>
              <div className="flex flex-col gap-2.5 text-sm text-[#6B6A65]">
                <a
                  href="https://www.linkedin.com/in/sakshidkasat"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="hover:text-[#141413] transition-colors w-fit"
                >
                  Sakshi Kasat
                </a>
                <a
                  href="https://www.linkedin.com/in/sumit-das-42a8522a4"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="hover:text-[#141413] transition-colors w-fit"
                >
                  Sumit Das
                </a>
              </div>
            </div>
          </div>
        </div>

        {/* Bottom Strip */}
        <div className="pt-6 flex flex-col sm:flex-row items-center justify-between gap-4 text-xs text-[#7E7D77]">
          <div>
            &copy; 2026 AEMA &middot; MIT License
          </div>
          <div className="flex items-center gap-6">
            <a
              href="https://github.com/Sumit-ai-dev/Adaptive-Agent-Memory-OJT-G146/issues"
              target="_blank"
              rel="noopener noreferrer"
              className="hover:text-[#141413] transition-colors"
            >
              Report an issue
            </a>
            <a
              href="https://github.com/Sumit-ai-dev/Adaptive-Agent-Memory-OJT-G146"
              target="_blank"
              rel="noopener noreferrer"
              className="hover:text-[#141413] transition-colors"
            >
              View source on GitHub &rarr;
            </a>
          </div>
        </div>
      </div>
    </footer>
  )
}
