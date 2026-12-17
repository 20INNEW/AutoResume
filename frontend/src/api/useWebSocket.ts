import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api, normalizeBrowserControlState } from '@/api/client'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { ChatHistoryResponse, WsEventMessage } from '@/types/api'

function inferLevel(type: string, rawLevel?: string): WsEventMessage['level'] {
  if (rawLevel === 'hitl') return 'warning'
  if (rawLevel === 'error' || rawLevel === 'warning' || rawLevel === 'success' || rawLevel === 'info') {
    return rawLevel
  }
  const t = type.toLowerCase()
  if (t.includes('error') || t.includes('fail') || t.includes('budget')) return 'error'
  if (t.includes('hitl') || t.includes('await') || t.includes('handoff') || t.includes('interview')) {
    return 'warning'
  }
  if (t.includes('complete') || t.includes('offer') || t.includes('launch')) return 'success'
  return 'info'
}

export function useRealtimeWebSocket() {
  const queryClient = useQueryClient()
  const setWsStatus = useWorkbenchStore((s) => s.setWsStatus)
  const setBrowserControl = useWorkbenchStore((s) => s.setBrowserControl)
  const pushEvent = useWorkbenchStore((s) => s.pushEvent)
  const retryRef = useRef<number>(0)

  useEffect(() => {
    let ws: WebSocket | null = null
    let timer: ReturnType<typeof setTimeout> | null = null
    let closed = false

    const connect = () => {
      if (closed) return
      setWsStatus('connecting')

      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      const url = `${proto}//${window.location.host}/ws/events`

      try {
        ws = new WebSocket(url)
      } catch {
        setWsStatus('disconnected')
        scheduleReconnect()
        return
      }

      ws.onopen = () => {
        if (retryRef.current > 0) {
          // Reconnect may miss a handoff, a stop or a receipt: recover from snapshots.
          queryClient.invalidateQueries({ type: 'active' })
          api.getBrowserControlState().then(setBrowserControl).catch(() => {})
        }
        retryRef.current = 0
        setWsStatus('connected')
      }

      ws.onmessage = (evt) => {
        try {
          const parsed = JSON.parse(evt.data) as Record<string, unknown>
          const type = String(parsed.type ?? parsed.event_type ?? 'system.event')
          if (type === 'ping' || type === 'pong' || type === 'heartbeat') {
            return
          }
          if (type === 'boss.watch_updated' || type === 'boss.inbox_updated') {
            // Background refresh signals are not user alerts.
            const key = type === 'boss.watch_updated' ? 'boss-sync-status' : 'boss-conversations'
            queryClient.invalidateQueries({ queryKey: [key] })
            return
          }
          if (type === 'system.connected') {
            const payloadObj = (parsed.payload ?? parsed.data) as Record<string, unknown> | undefined
            if (payloadObj?.browser_control) {
              setBrowserControl(normalizeBrowserControlState(payloadObj.browser_control))
            }
            return
          }
          if (type === 'agent.browser_state') {
            const payloadObj = parsed.payload ?? parsed.data
            if (payloadObj) {
              setBrowserControl(normalizeBrowserControlState(payloadObj))
            }
            queryClient.invalidateQueries({ queryKey: ['browser-control-state'] })
            return
          }

          if (type === 'cu_agent_step' || type === 'cu_agent_completed') {
            const payloadObj = (parsed.payload ?? parsed.data) as Record<string, unknown> | undefined
            if (payloadObj && typeof payloadObj === 'object') {
              const taskId = String(payloadObj.cua_task_id ?? '')
              const messageId = payloadObj.message_id ? String(payloadObj.message_id) : ''
              let patchedInPlace = false

              queryClient.setQueryData<ChatHistoryResponse>(['chat-history'], (prev) => {
                if (!prev) return prev
                const nextMessages = prev.messages.map((m) => {
                  const matchesById = Boolean(messageId && m.id === messageId)
                  const matchesByTask = Boolean(
                    taskId &&
                      m.card_type === 'cu_task' &&
                      String(m.card_payload?.cua_task_id ?? '') === taskId
                  )
                  if (!matchesById && !matchesByTask) return m
                  patchedInPlace = true
                  return {
                    ...m,
                    card_type: 'cu_task' as const,
                    card_payload: payloadObj,
                  }
                })
                return patchedInPlace ? { ...prev, messages: nextMessages } : prev
              })

              if (!patchedInPlace || type === 'cu_agent_completed') {
                queryClient.invalidateQueries({ queryKey: ['chat-history'] })
              }
            } else {
              queryClient.invalidateQueries({ queryKey: ['chat-history'] })
            }

            queryClient.invalidateQueries({ queryKey: ['browser-control-state'] })

            const statusStr = String(payloadObj?.status ?? '').toLowerCase()
            const goalStr = String(payloadObj?.goal ?? '浏览器操作')
            const summaryStr = String(
              payloadObj?.summary ?? payloadObj?.hitl_reason ?? payloadObj?.error ?? ''
            )

            if (type === 'cu_agent_completed') {
              queryClient.invalidateQueries({ queryKey: ['health'] })
              queryClient.invalidateQueries({ queryKey: ['analytics'] })
              queryClient.invalidateQueries({ queryKey: ['llm-usage'] })
              queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
              queryClient.invalidateQueries({ queryKey: ['boss-delivery-readiness'] })

              const level: WsEventMessage['level'] =
                statusStr === 'completed'
                  ? 'success'
                  : statusStr === 'handed_off'
                    ? 'warning'
                    : statusStr === 'failed'
                      ? 'error'
                      : 'info'
              const completedTitle =
                statusStr === 'completed'
                  ? '浏览器操作已完成'
                  : statusStr === 'handed_off'
                    ? '需要人工接管浏览器'
                    : statusStr === 'failed'
                      ? '浏览器操作失败'
                      : '浏览器操作已停止'

              pushEvent(
                {
                  id: String(parsed.id ?? `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`),
                  type,
                  level,
                  title: completedTitle,
                  message: summaryStr || goalStr,
                  timestamp: String(parsed.timestamp ?? new Date().toISOString()),
                  data: payloadObj,
                },
                true
              )
            } else {
              const latestStep = payloadObj?.latest_step as Record<string, unknown> | undefined
              const stepLabel = latestStep?.label ? String(latestStep.label) : goalStr
              const stepLevel: WsEventMessage['level'] =
                statusStr === 'handed_off'
                  ? 'warning'
                  : statusStr === 'failed'
                    ? 'error'
                    : 'info'
              pushEvent(
                {
                  id: String(parsed.id ?? `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`),
                  type,
                  level: stepLevel,
                  title: `CU 执行：${stepLabel}`,
                  message: latestStep?.detail ? String(latestStep.detail) : '',
                  timestamp: String(parsed.timestamp ?? new Date().toISOString()),
                  data: payloadObj,
                },
                stepLevel === 'warning' || stepLevel === 'error'
              )
            }
            return
          }

          const title = String(parsed.title ?? parsed.summary ?? type)
          const message = String(parsed.message ?? parsed.detail ?? '')
          const level = inferLevel(type, parsed.level ? String(parsed.level) : undefined)

          const event: WsEventMessage = {
            id: String(parsed.id ?? `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`),
            type,
            level,
            title,
            message,
            timestamp: String(parsed.timestamp ?? new Date().toISOString()),
            data: (parsed.data ?? parsed.payload) as Record<string, unknown> | undefined,
          }

          const lower = type.toLowerCase()
          if (lower === 'campaign_queue_updated') queryClient.invalidateQueries({ queryKey: ['review'] })
          const shouldToast = lower === 'boss.thread_open' || lower === 'boss.delivery_rechecked' || lower === 'boss.auto_reply_sent' || lower === 'boss.delivery_pending' ||
            level === 'warning' ||
            level === 'error' ||
            lower.includes('hitl') ||
            lower.includes('interview') ||
            lower.includes('wechat_exchanged') ||
            lower.includes('needs_human') ||
            lower.includes('budget')
          pushEvent(event, shouldToast)

          queryClient.invalidateQueries({ queryKey: ['health'] })
          if (lower.includes('diagnosis')) {
            queryClient.invalidateQueries({ queryKey: ['market-insights'] })
            queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
            queryClient.invalidateQueries({ queryKey: ['chat-history'] })
          }
          if (lower.includes('chat') || lower.includes('hitl') || lower.includes('campaign')) {
            queryClient.invalidateQueries({ queryKey: ['chat-history'] })
            queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
            queryClient.invalidateQueries({ queryKey: ['boss-delivery-readiness'] })
          }
          if (
            lower.includes('app') ||
            lower.includes('progress') ||
            lower.includes('widget') ||
            lower.includes('campaign') ||
            lower.includes('queue') ||
            lower.includes('scan') ||
            lower.includes('boss') ||
            lower.includes('chat')
          ) {
            queryClient.invalidateQueries({ queryKey: ['applications'] })
            queryClient.invalidateQueries({ queryKey: ['campaign-queue'] })
            queryClient.invalidateQueries({ queryKey: ['analytics'] })
          }
          if (lower.includes('boss') || lower.includes('interview') || lower.includes('wechat')) {
            queryClient.invalidateQueries({ queryKey: ['boss-conversations'] })
            queryClient.invalidateQueries({ queryKey: ['boss-sync-status'] })
            queryClient.invalidateQueries({ queryKey: ['boss-delivery-readiness'] })
          }
          if (lower.includes('resume') || lower.includes('market') || lower.includes('profile')) {
            queryClient.invalidateQueries({ queryKey: ['resumes'] })
            queryClient.invalidateQueries({ queryKey: ['market-insights'] })
            queryClient.invalidateQueries({ queryKey: ['profile'] })
          }
          if (lower.includes('cost') || lower.includes('budget') || lower.includes('llm')) {
            queryClient.invalidateQueries({ queryKey: ['analytics'] })
            queryClient.invalidateQueries({ queryKey: ['llm-usage'] })
          }
        } catch {
          // ignore malformed frames
        }
      }

      ws.onerror = () => {
        setWsStatus('disconnected')
      }

      ws.onclose = () => {
        setWsStatus('disconnected')
        scheduleReconnect()
      }
    }

    const scheduleReconnect = () => {
      if (closed) return
      const delay = Math.min(1000 * Math.pow(1.6, retryRef.current), 15000)
      retryRef.current += 1
      timer = setTimeout(connect, delay)
    }

    connect()

    return () => {
      closed = true
      if (timer) clearTimeout(timer)
      if (ws) {
        ws.onclose = null
        ws.close()
      }
    }
  }, [queryClient, pushEvent, setWsStatus, setBrowserControl])
}
