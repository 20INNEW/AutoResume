import { ExternalLink } from 'lucide-react'

export function BossChatLink() {
  return (
    <a href="https://www.zhipin.com/web/geek/chat" target="_blank" rel="noreferrer noopener"
      className="inline-flex items-center gap-1 text-[13px] font-medium text-accent hover:underline">
      打开 BOSS 会话列表<ExternalLink size={13} />
    </a>
  )
}
