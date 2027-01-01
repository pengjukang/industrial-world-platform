import { isValidElement, memo, useEffect, useRef, useState, type ReactNode } from 'react'
import { FileDown, Maximize2, X } from 'lucide-react'
import Markdown, { type Components } from 'react-markdown'
import rehypeKatex from 'rehype-katex'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import 'katex/dist/katex.min.css'
import { plotUrl } from '../live/useSimulation'
import { drawingKind, plotNames, svgAddress, svgSize, unifyMath } from './richText'

let drawings = 0

/** Mermaid is large, so it is loaded with the first diagram. */
async function drawMermaid(source: string): Promise<string> {
  const { default: mermaid } = await import('mermaid')
  mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', theme: 'default', themeVariables: { xyChart: { plotColorPalette: '#2a78d6, #eb6834, #1baf7a, #4a3aa7' } } })
  return (await mermaid.render(`agent-drawing-${++drawings}`, source)).svg
}

async function fetchPlot(name: string): Promise<string> {
  const answer = await fetch(plotUrl(name))
  if (!answer.ok) throw new Error(answer.status === 404 ? 'this plot is not kept any more' : `error ${answer.status}`)
  return answer.text()
}

const DRAW = { svg: async (source: string) => source, mermaid: drawMermaid, plot: fetchPlot }

function Drawing({ kind, source, ready }: { kind: keyof typeof DRAW; source: string; ready: boolean }) {
  const [svg, setSvg] = useState<string | null>(null)
  const [error, setError] = useState('')
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    if (!ready) return
    let current = true
    setError('')
    DRAW[kind](source).then(
      (found) => current && setSvg(found),
      (err) => current && setError(String(err?.message ?? err).split('\n')[0])
    )
    return () => {
      current = false
    }
  }, [kind, source, ready])

  if (error) {
    return (
      <figure className="agent-drawing failed">
        <figcaption className="warn-text">{kind === 'plot' ? 'The plot cannot be shown' : 'This diagram has a mistake and cannot be drawn'}: {error}</figcaption>
        <pre>{source}</pre>
      </figure>
    )
  }
  if (!svg) return <p className="muted">Drawing…</p>
  const picture = (
    <img
      src={svgAddress(svg)}
      alt={kind === 'mermaid' ? `Diagram: ${source}` : kind === 'plot' ? source.startsWith('data/') ? 'Plot of the data' : `Plot: ${source.split('/').pop()?.replace('_', ' ')}` : 'Drawing by the agent'}
      {...svgSize(svg)}
      onError={() => setError('the SVG is not valid')}
    />
  )
  return (
    <figure className="agent-drawing">
      {picture}
      <button type="button" className="btn" aria-label="Show larger" title="Show larger" onClick={() => dialog.current?.showModal()}>
        <Maximize2 size={12} />
      </button>
      <dialog ref={dialog} className="agent-drawing-large" onClick={(e) => e.target === dialog.current && dialog.current?.close()}>
        <button type="button" className="btn" aria-label="Close" onClick={() => dialog.current?.close()}>
          <X size={14} />
        </button>
        {picture}
      </dialog>
    </figure>
  )
}

const plainText = (node: ReactNode): string => (Array.isArray(node) ? node.map(plainText).join('') : typeof node === 'string' ? node : '')

const components = (ready: boolean): Components => ({
  pre({ children }) {
    if (isValidElement<{ className?: string; children?: ReactNode }>(children)) {
      const source = plainText(children.props.children)
      const language = /language-(\w+)/.exec(children.props.className ?? '')?.[1] ?? ''
      const plots = plotNames(source)
      if (plots.length && /^(plot|)$/.test(language)) return <>{plots.map((name) =>
        name.startsWith('report/') ? (
          <a key={name} className="btn report-file" href={plotUrl(name)} download>
            <FileDown size={14} /> {name.endsWith('pdf') ? 'PDF' : 'Word'} report: {name.slice(7)}
          </a>
        ) : (
          <Drawing key={name} kind="plot" source={name} ready={ready} />
        )
      )}</>
      const kind = drawingKind(language, source)
      if (kind) return <Drawing kind={kind} source={source} ready={ready} />
    }
    return <pre>{children}</pre>
  },
  table: ({ children }) => (
    <div className="agent-table scroller">
      <table>{children}</table>
    </div>
  ),
  // Text that the agent has read could hide a link or a picture that carries plant data away.
  a: ({ children, href }) => (
    <span title={href}>
      {children}
      {href && plainText(children) !== href && ` (${href})`}
    </span>
  ),
  img: ({ alt }) => <span className="muted">[Picture{alt ? `: ${alt}` : ''}]</span>,
})
const WRITING = components(false)
const FINISHED = components(true)
const REHYPE = [[rehypeKatex, { throwOnError: false, strict: false, trust: false, maxExpand: 200, maxSize: 20 }]] as const

/** An answer with Markdown, LaTeX formulas, and diagrams in Mermaid or SVG. Raw HTML is never inserted. */
const RichText = memo(function RichText({ text, finished }: { text: string; finished: boolean }) {
  return (
    <Markdown remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={REHYPE as never} components={finished ? FINISHED : WRITING}>
      {unifyMath(text)}
    </Markdown>
  )
})
export default RichText
