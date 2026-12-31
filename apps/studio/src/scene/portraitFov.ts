const MAX_FOV = 75
const radians = Math.PI / 180

/** The vertical angle that keeps the width a square view would have; more would distort the edges. */
export function portraitFov(fov: number, aspect: number): number {
  if (!(aspect > 0) || aspect >= 1) return fov
  return Math.min(MAX_FOV, (2 * Math.atan(Math.tan((fov * radians) / 2) / aspect)) / radians)
}
