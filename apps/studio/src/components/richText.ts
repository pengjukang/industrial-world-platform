/** LaTeX as many models write it, \( \) and \[ \], turned into the $ and $$ that the Markdown reader knows. Code stays as it is. */
export function unifyMath(text: string): string {
  return text
    .split(/(```[\s\S]*?(?:```|$)|`[^`\n]*`)/)
    .map((part, i) =>
      i % 2
        ? part
        : part
            .replace(/\\\[([\s\S]+?)\\\]/g, (_, tex: string) => `\n$$\n${tex.trim()}\n$$\n`)
            .replace(/\\\(([\s\S]+?)\\\)/g, (_, tex: string) => `$${tex.trim()}$`)
            // On one line with other text, $$ would count as a formula inside the text.
            .replace(/^[ \t]*\$\$([^$\n]+)\$\$[ \t]*$/gm, (_, tex: string) => `$$\n${tex.trim()}\n$$`)
    )
    .join('')
}

/** What a code block is to be shown as. Models also put drawings into blocks named xml or html. */
export function drawingKind(language: string, source: string): 'mermaid' | 'svg' | null {
  if (language === 'mermaid') return 'mermaid'
  return /^(svg|xml|html|)$/.test(language) && /^\s*(<\?xml[^>]*>\s*)?<svg[\s>][\s\S]*<\/svg>\s*$/.test(source) ? 'svg' : null
}

/** The plots, and report files, that a block of the kind `plot` asks for, one name per line. Anything else in it is not fetched. */
export const plotNames = (source: string): string[] =>
  source.split('\n').map((line) => line.trim()).filter((line) => /^(stability\/[\d-]+\/[a-z_]+|data\/[\d-]+|report\/[a-z\d-]+\.(docx|pdf))$/.test(line))

/** The picture's address. A picture can neither run scripts nor load anything from outside. */
export function svgAddress(svg: string): string {
  const named = /<svg[^>]*\sxmlns=/.test(svg) ? svg : svg.replace('<svg', '<svg xmlns="http://www.w3.org/2000/svg"')
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(named.trim())}`
}

/** The size in the drawing's own units, as a picture without one would be shown very small or cut off. */
export function svgSize(svg: string): { width: number; height: number } | null {
  const tag = /<svg[^>]*>/.exec(svg)?.[0] ?? ''
  const box = /viewBox=["']([^"']+)["']/.exec(tag)?.[1].trim().split(/[\s,]+/).map(Number)
  if (box?.length === 4 && box[2] > 0 && box[3] > 0) return { width: box[2], height: box[3] }
  const side = (name: string) => Number(new RegExp(`\\s${name}=["']([\\d.]+)(?:px)?["']`).exec(tag)?.[1])
  return side('width') > 0 && side('height') > 0 ? { width: side('width'), height: side('height') } : null
}
