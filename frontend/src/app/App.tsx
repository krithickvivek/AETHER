import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useState } from 'react'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { JobTrackerProvider } from '../lib/jobTracker'
import { NoticeProvider } from '../lib/notices'
import { ApprovalsPage } from '../features/approvals/ApprovalsPage'
import { DashboardPage } from '../features/dashboard/DashboardPage'
import { ExecutionPage } from '../features/execution/ExecutionPage'
import { FilesPage } from '../features/files/FilesPage'
import { HistoryPage } from '../features/history/HistoryPage'
import { AgentsPage } from '../features/agents/AgentsPage'
import { OrchestratorPage } from '../features/orchestrator/OrchestratorPage'
import { PlanningPage } from '../features/planning/PlanningPage'
import { ProjectsPage } from '../features/projects/ProjectsPage'
import { SettingsPage } from '../features/settings/SettingsPage'
import { StudioPage } from '../features/studio/StudioPage'
import { AppShell } from './AppShell'

export const makeQueryClient = () =>
  new QueryClient({ defaultOptions: { queries: { refetchOnWindowFocus: true, staleTime: 2000 } } })

export function AppRoutes() {
  return (
    <Routes>
      <Route path="studio/:runId?" element={<StudioPage />} />   {/* full screen: outside the app shell */}
      <Route element={<AppShell />}>
        <Route index element={<DashboardPage />} />
        <Route path="agents/:name?" element={<AgentsPage />} />
        <Route path="orchestrator/:runId?" element={<OrchestratorPage />} />
        <Route path="planning/:runId?" element={<PlanningPage />} />
        <Route path="approvals/:runId?" element={<ApprovalsPage />} />
        <Route path="execution/:runId?" element={<ExecutionPage />} />
        <Route path="projects/:projectId?" element={<ProjectsPage />} />
        <Route path="files/:runId?" element={<FilesPage />} />
        <Route path="history" element={<HistoryPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  )
}

export function App() {
  const [client] = useState(makeQueryClient)
  return (
    <QueryClientProvider client={client}>
      <NoticeProvider>
        <JobTrackerProvider>
          <BrowserRouter>
            <AppRoutes />
          </BrowserRouter>
        </JobTrackerProvider>
      </NoticeProvider>
    </QueryClientProvider>
  )
}
