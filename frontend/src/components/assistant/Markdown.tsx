import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

/** Renders the assistant's answer. Raw HTML is never rendered (react-markdown skips it by default), so a model reply cannot inject markup. */
export function Markdown({ text }: { text: string }) {
  return (
    <div className="space-y-2 text-[15px] leading-relaxed">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          p: ({ node: _n, ...r }) => <p {...r} />,
          strong: ({ node: _n, ...r }) => <strong className="font-semibold" {...r} />,
          ul: ({ node: _n, ...r }) => <ul className="list-disc space-y-1 pl-5" {...r} />,
          ol: ({ node: _n, ...r }) => <ol className="list-decimal space-y-1 pl-5" {...r} />,
          a: ({ node: _n, ...r }) => <a className="underline" style={{ color: 'var(--link)' }} target="_blank" rel="noreferrer" {...r} />,
          h1: ({ node: _n, ...r }) => <p className="font-display text-base font-extrabold" {...r} />,
          h2: ({ node: _n, ...r }) => <p className="font-display text-base font-extrabold" {...r} />,
          h3: ({ node: _n, ...r }) => <p className="font-semibold" {...r} />,
          code: ({ node: _n, ...r }) => <code className="rounded px-1 py-0.5 text-[13px]" style={{ background: 'var(--bg)' }} {...r} />,
          table: ({ node: _n, ...r }) => <div className="overflow-x-auto"><table className="w-full border-collapse text-sm" {...r} /></div>,
          th: ({ node: _n, ...r }) => <th className="border-b px-2 py-1.5 text-left font-semibold" style={{ borderColor: 'var(--border)' }} {...r} />,
          td: ({ node: _n, ...r }) => <td className="border-b px-2 py-1.5" style={{ borderColor: 'var(--border)' }} {...r} />,
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  )
}
