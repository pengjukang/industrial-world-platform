import type { CameraBookmark, Vec3, WorldDocument } from '@forgeworld/schema'

/** Pixels of the 3D view covered by panels on each side. */
export interface Insets {
  left: number
  right: number
  top: number
  bottom: number
}

export const looksStraightDown = ({ position: p, target: t }: CameraBookmark) =>
  p[1] > t[1] && Math.hypot(p[0] - t[0], p[2] - t[2]) < 0.1

/** A camera straight above the plant that shows all of it in the part of the view left free. */
export function planView(
  world: Pick<WorldDocument, 'buildings' | 'equipment'>,
  view: { width: number; height: number },
  insets: Insets,
  fovDeg: number
): { position: Vec3; target: Vec3 } | null {
  const boxes = [
    ...world.buildings.map((b) => ({ at: b.position, size: b.dimensions, turn: b.rotationY })),
    ...world.equipment.map((e) => ({ at: e.position, size: e.dimensions, turn: e.rotation[1] })),
  ]
  const freeWidth = view.width - insets.left - insets.right
  const freeHeight = view.height - insets.top - insets.bottom
  if (boxes.length === 0 || freeWidth < 50 || freeHeight < 50) return null

  let [x0, x1, z0, z1, top] = [Infinity, -Infinity, Infinity, -Infinity, 0]
  for (const { at, size, turn } of boxes) {
    const [c, s] = [Math.abs(Math.cos(turn)), Math.abs(Math.sin(turn))]
    const halfX = (size[0] * c + size[2] * s) / 2
    const halfZ = (size[0] * s + size[2] * c) / 2
    x0 = Math.min(x0, at[0] - halfX)
    x1 = Math.max(x1, at[0] + halfX)
    z0 = Math.min(z0, at[2] - halfZ)
    z1 = Math.max(z1, at[2] + halfZ)
    top = Math.max(top, at[1] + size[1])
  }

  // Fit at roof height, where things look largest; everything lower then fits too.
  const metresPerPixel = 1.06 * Math.max((x1 - x0) / freeWidth, (z1 - z0) / freeHeight)
  const height = top + (metresPerPixel * view.height) / 2 / Math.tan((fovDeg * Math.PI) / 360)
  // Aim beside the plant, so that the plant lands in the middle of the free part.
  const x = (x0 + x1) / 2 - ((insets.left - insets.right) / 2) * metresPerPixel
  const z = (z0 + z1) / 2 - ((insets.top - insets.bottom) / 2) * metresPerPixel
  // A slight tilt keeps north up: exactly from above, the camera would have no heading.
  return { position: [x, height, z + height * 0.02], target: [x, 0, z] }
}
