import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { Mic, Square } from 'lucide-react'
import { Button } from '@/components/ui/primitives'

interface Recognition {
  lang: string
  continuous: boolean
  interimResults: boolean
  onresult: (event: { results: SpeechRecognitionResultList }) => void
  onerror: (event: { error: string }) => void
  onend: () => void
  start(): void
  stop(): void
  abort(): void
}

type VoiceWindow = Window & {
  SpeechRecognition?: new () => Recognition
  webkitSpeechRecognition?: new () => Recognition
}

const errors: Record<string, string> = {
  'no-speech': '没有听到声音。',
  'not-allowed': '浏览器未获得麦克风权限。',
  'service-not-allowed': '浏览器禁用了语音识别服务。',
  'audio-capture': '麦克风不可用。',
  network: '无法连接语音识别服务。',
  'language-not-supported': '当前语音服务不支持中文。',
}

// Remember this notice only for the current page, never the audio or transcript.
let noticeAccepted = false

interface Props {
  onTranscript: (value: string) => void
  disabled?: boolean
}

export function VoiceInput({ onTranscript, disabled = false }: Props) {
  const titleId = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const session = useRef<Recognition | null>(null)
  const [listening, setListening] = useState(false)
  const [error, setError] = useState('')
  const browser = window as VoiceWindow
  const Engine = browser.SpeechRecognition ?? browser.webkitSpeechRecognition

  function abort() {
    const current = session.current
    session.current = null
    current?.abort()
  }

  function cancel() {
    abort()
    setListening(false)
    dialog.current?.close()
  }

  useLayoutEffect(() => {
    if (disabled) cancel()
    return abort
  }, [disabled])

  useEffect(() => {
    if (!listening) return
    const hide = () => { if (document.hidden) cancel() }
    document.addEventListener('visibilitychange', hide)
    const timeout = window.setTimeout(() => {
      abort()
      setListening(false)
      setError('本次听写超时。')
    }, 30_000)
    return () => {
      window.clearTimeout(timeout)
      document.removeEventListener('visibilitychange', hide)
    }
  }, [listening])

  function start() {
    if (disabled || !Engine || session.current) return
    noticeAccepted = true
    setError('')
    try {
      const current = new Engine()
      session.current = current
      current.lang = 'zh-CN'
      current.continuous = false
      current.interimResults = false
      current.onresult = ({ results }) => {
        if (session.current !== current) return
        const text = Array.from(results)
          .filter((result) => result.isFinal)
          .map((result) => result[0]?.transcript)
          .join('').trim()
        if (!text) return
        cancel()
        onTranscript(text)
      }
      current.onerror = (event) => {
        if (session.current !== current) return
        session.current = null
        setListening(false)
        setError(errors[event.error] ?? '这次语音识别未完成。')
      }
      current.onend = () => {
        if (session.current !== current) return
        session.current = null
        setListening(false)
        setError('没有识别到文字。')
      }
      setListening(true)
      current.start()
    } catch {
      abort()
      setListening(false)
      setError('无法启动语音识别。')
    }
  }

  return (
    <>
      <button
        type="button"
        disabled={disabled}
        aria-label="语音输入"
        title="中文听写 · 浏览器语音服务可能联网"
        className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ink-secondary hover:text-accent hover:bg-accent-soft disabled:opacity-40"
        onClick={() => {
          dialog.current?.showModal()
          setError(Engine ? '' : '此浏览器不支持语音识别。')
          if (noticeAccepted && Engine) start()
        }}
      >
        <Mic size={17} />
      </button>
      <dialog
        ref={dialog}
        aria-labelledby={titleId}
        className="m-auto w-[340px] max-w-[calc(100vw-2rem)] rounded-2xl border border-line bg-surface p-5 text-ink shadow-xl backdrop:bg-black/35"
        onKeyDown={(e) => { if (e.key === 'Escape') e.stopPropagation() }}
        onCancel={(event) => {
          event.preventDefault()
          event.stopPropagation()
          cancel()
        }}
      >
        <h3 id={titleId} className="flex items-center gap-2 font-semibold">
          <Mic size={18} className="text-accent" />
          {listening ? '正在听写，请说中文…' : '语音输入'}
        </h3>
        <p className="my-4 text-sm leading-6 text-ink-secondary" aria-live="polite">
          {error ? error + '可以继续打字。' : listening
            ? '说完自动停止，文字会填入输入框。'
            : '浏览器可能将音频发送到联网的语音服务。只听写这一段，转成文字后由你编辑、发送。'}
        </p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={cancel}>{error ? '继续打字' : '取消'}</Button>
          {listening ? (
            <Button type="button" variant="primary" onClick={() => session.current?.stop()}>
              <Square size={13} /> 结束听写
            </Button>
          ) : Engine && (
            <Button type="button" variant="primary" onClick={start}>{error ? '重试' : '开始听写'}</Button>
          )}
        </div>
      </dialog>
    </>
  )
}
