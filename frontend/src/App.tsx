import { Suspense, lazy, useEffect } from 'react'
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { AuthProvider } from './context/AuthContext'
import { ThemeProvider } from './context/ThemeContext'
import LandingPage from './pages/LandingPage'

const DashboardPage = lazy(() => import('./pages/DashboardPage'))
const DocumentationPage = lazy(() => import('./pages/DocumentationPage'))
const ResearchPage = lazy(() => import('./pages/ResearchPage'))
const BenchmarksPage = lazy(() => import('./pages/BenchmarksPage'))
const ApiKeysPage = lazy(() => import('./pages/ApiKeysPage'))

function ScrollToTop() {
  const { pathname, hash } = useLocation()

  useEffect(() => {
    if (!hash) {
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' as ScrollBehavior })
    }
  }, [pathname, hash])

  return null
}

export default function App() {
  return (
    <ThemeProvider>
      <AuthProvider>
        <BrowserRouter>
          <ScrollToTop />
          <Suspense fallback={null}>
            <Routes>
              <Route path="/" element={<LandingPage />} />
              <Route path="/docs" element={<DocumentationPage />} />
              <Route path="/documentation" element={<DocumentationPage />} />
              <Route path="/research" element={<ResearchPage />} />
              <Route path="/benchmarks" element={<BenchmarksPage />} />
              <Route path="/api-keys" element={<ApiKeysPage />} />
              <Route path="/dashboard" element={<DashboardPage />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Suspense>
        </BrowserRouter>
      </AuthProvider>
    </ThemeProvider>
  )
}
