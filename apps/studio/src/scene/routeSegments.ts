import type { Vec3 } from '@forgeworld/schema'

export interface RouteSegment {
  from: Vec3
  to: Vec3
  /** Distance from the start of the route to the start of this piece, in metres. */
  at: number
  length: number
}

/** The straight pieces between the corners of a route. Corners on the same spot are left out. */
export function routeSegments(corners: Vec3[]): RouteSegment[] {
  const segments: RouteSegment[] = []
  let at = 0
  for (let i = 1; i < corners.length; i++) {
    const [from, to] = [corners[i - 1], corners[i]]
    const length = Math.hypot(to[0] - from[0], to[1] - from[1], to[2] - from[2])
    if (length < 1e-3) continue
    segments.push({ from, to, at, length })
    at += length
  }
  return segments
}
