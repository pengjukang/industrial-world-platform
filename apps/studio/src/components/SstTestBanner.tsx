import { FlaskConical, ScanSearch } from 'lucide-react'
import { useTelemetry } from '../live/telemetryStore'

/** Says over the 3D view that it shows a test case and not the live data center. */
export function SstTestBanner() {
  const test = useTelemetry((f) => f?.sst_test)
  if (!test) return null
  const doing = {
    waiting: 'computing the first values',
    computing: 'waiting for the computation',
    playing: `1/${Math.round(1 / test.speed)} of real speed`,
    finished: 'end of the case',
    failed: 'could not be computed',
  }[test.state]
  return (
    <div className="sst-banner" role="status">
      <div>
        <FlaskConical size={14} />
        <strong>{test.title}</strong>
        {test.mode && <span className={`sst-mode ${test.mode_ok ? 'ok' : 'changed'}`}>{test.mode}</span>}
        <span className="sst-time">{(test.t * 1000).toFixed(0)} ms</span>
        <small>{doing}</small>
      </div>
      {test.detector && (
        <p className={`sst-detector ${test.detector.kind === 'normal' ? '' : 'found'}`} title="A neural network that sees only measured signals">
          <ScanSearch size={13} aria-hidden /> Detector: {test.detector.name}
          {test.detector.probability !== null && `, ${Math.round(test.detector.probability * 100)} %`}
        </p>
      )}
      {test.on.length > 0 && <p>Simulated: {test.on.map(([, text]) => text).join(' • ')}</p>}
      <small>
        SST test bench: {test.model.f} Hz, {test.model.mw.toFixed(1)} MW. Not the live values.
      </small>
    </div>
  )
}
