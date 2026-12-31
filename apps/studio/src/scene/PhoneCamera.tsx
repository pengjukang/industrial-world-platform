import { useLayoutEffect } from 'react'
import { useThree } from '@react-three/fiber'
import * as THREE from 'three'
import { portraitFov } from './portraitFov'

/** Widens the lens on an upright phone, so that a camera shows the same machines as on a wide screen. */
export function PhoneCamera() {
  const { camera, size } = useThree()
  useLayoutEffect(() => {
    if (!(camera instanceof THREE.PerspectiveCamera)) return
    const usual = camera.fov
    camera.fov = portraitFov(usual, size.width / size.height)
    camera.updateProjectionMatrix()
    return () => {
      camera.fov = usual
      camera.updateProjectionMatrix()
    }
  }, [camera, size.width, size.height])
  return null
}
