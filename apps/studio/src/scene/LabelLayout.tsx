import { useFrame, useThree } from '@react-three/fiber'
import { placeLabels, type LabelBox } from './placeLabels'

/** Labels shrink with distance, but not below this part of their normal size. */
const MIN_SCALE = 0.75

/** Keeps the equipment labels from covering each other, whatever the camera shows. */
export function LabelLayout() {
  // The element that drei's <Html> puts labels in.
  const root = useThree((s) => (s.events.connected as HTMLElement | undefined) ?? s.gl.domElement.parentElement)

  // Runs after the labels' own frame updates, because it is mounted after them.
  useFrame(() => {
    if (!root) return

    const labels: { tag: HTMLElement; scale: number; shown: number; first: boolean; box: LabelBox }[] = []
    // Read every position before changing any, so the browser lays the page out only once.
    for (const anchor of root.querySelectorAll<HTMLElement>('.eq-anchor')) {
      const rect = anchor.getBoundingClientRect()
      const tag = anchor.firstElementChild as HTMLElement
      if (rect.height === 0) continue
      const scale = rect.height / anchor.offsetHeight
      const shown = Math.max(scale, MIN_SCALE)
      const note = tag.querySelector<HTMLElement>('.eq-note')?.offsetWidth ?? 0
      const short = tag.offsetWidth - (tag.classList.contains('short') ? 0 : note)
      labels.push({
        tag,
        scale,
        shown,
        first: tag.classList.contains('selected') || tag.classList.contains('error'),
        box: {
          x: rect.left + rect.width / 2,
          y: rect.top + rect.height / 2,
          width: (short + note) * shown,
          shortWidth: short * shown,
          height: anchor.offsetHeight * shown,
        },
      })
    }
    // Labels also stay clear of the toolbar, which would hide them.
    const fixed = [...root.querySelectorAll('.bay-label, .strip-phase-pill'), ...document.querySelectorAll('.topbar')]
    const obstacles = fixed.map((el) => {
      const r = el.getBoundingClientRect()
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, width: r.width, height: r.height }
    })

    // Alarms and the selection come first, then the nearest machines, which look largest.
    labels.sort((a, b) => Number(b.first) - Number(a.first) || b.scale - a.scale)
    placeLabels(labels.map((l) => l.box), obstacles).forEach(({ dy, short, hidden }, i) => {
      const { tag, scale, shown } = labels[i]
      tag.classList.toggle('short', short)
      tag.style.transform = `translateY(${(dy / scale).toFixed(1)}px) scale(${(shown / scale).toFixed(2)})`
      tag.style.opacity = hidden ? '0' : '1'
    })
  })
  return null
}
