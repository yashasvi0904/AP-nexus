import { Navigate, Route, Routes } from 'react-router-dom'
import { Layout } from './components/Layout'
import { Loading } from './components/ui'
import { ApiError } from './lib/api'
import { useSession } from './lib/session'
import Audit from './pages/Audit'
import Communications from './pages/Communications'
import Dashboard from './pages/Dashboard'
import InvoiceDetail from './pages/InvoiceDetail'
import Invoices from './pages/Invoices'
import Login from './pages/Login'
import Memory from './pages/Memory'
import Payments from './pages/Payments'
import Process from './pages/Process'
import Reconciliation from './pages/Reconciliation'
import Reviews from './pages/Reviews'
import RunView from './pages/RunView'
import Runs from './pages/Runs'
import Settings from './pages/Settings'

export default function App() {
  const { user, loading, error } = useSession()
  if (loading) return <div className="p-10"><Loading label="Signing in…" /></div>
  if (!user) return <Login reason={error instanceof ApiError ? error.message : undefined} />
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Dashboard />} />
        <Route path="process" element={<Process />} />
        <Route path="runs" element={<Runs />} />
        <Route path="runs/:jobId" element={<RunView />} />
        <Route path="invoices" element={<Invoices />} />
        <Route path="invoices/:id" element={<InvoiceDetail />} />
        <Route path="reconciliation" element={<Reconciliation />} />
        <Route path="reviews" element={<Reviews />} />
        <Route path="payments" element={<Payments />} />
        <Route path="communications" element={<Communications />} />
        <Route path="memory" element={<Memory />} />
        <Route path="audit" element={<Audit />} />
        <Route path="settings" element={<Settings />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  )
}
