import { useSyncExternalStore } from 'react'

/** Touch screens too small for the panels and editing tools; a narrow window on a computer is not one. */
const query = window.matchMedia(
  '(pointer: coarse) and (max-width: 700px), (pointer: coarse) and (max-height: 500px)'
)

function subscribe(listener: () => void) {
  query.addEventListener('change', listener)
  return () => query.removeEventListener('change', listener)
}

export const usePhone = () => useSyncExternalStore(subscribe, () => query.matches)
