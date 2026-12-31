import * as THREE from 'three'

/** World files use near-black colours, which hide shapes. Mixes in some light grey-blue. */
export function lighten(color: string, amount: number): string {
  return `#${new THREE.Color(color).lerp(new THREE.Color('#94a3b8'), amount).getHexString()}`
}
