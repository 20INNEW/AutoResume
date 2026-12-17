import { useRealtimeWebSocket } from '@/api/useWebSocket'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import { WorkbenchLayout } from '@/components/layout/WorkbenchLayout'
import { ToastViewport } from '@/components/layout/ToastViewport'
import { ResumeDiagnosisView } from '@/views/ResumeDiagnosisView'
import { BossApplyView } from '@/views/BossApplyView'
import { ProgressWallView } from '@/views/ProgressWallView'
import { BossInboxView } from '@/views/BossInboxView'
import { AnalyticsView } from '@/views/AnalyticsView'
import { ReviewView } from '@/views/ReviewView'
import { HomeView } from '@/views/HomeView'

export function App() {
  useRealtimeWebSocket()
  const activeTab = useWorkbenchStore((s) => s.activeTab)

  const renderCanvas = () => {
    switch (activeTab) {
      case 'resume':
        return <ResumeDiagnosisView />
      case 'boss_apply':
        return <BossApplyView />
      case 'review':
        return <ReviewView />
      case 'progress':
        return <ProgressWallView />
      case 'boss':
        return <BossInboxView />
      case 'analytics':
        return <AnalyticsView />
      case 'home':
      default:
        return <HomeView />
    }
  }

  return (
    <WorkbenchLayout>
      {renderCanvas()}
      <ToastViewport />
    </WorkbenchLayout>
  )
}

export default App
