import { FlaskConical, Radio, ScanSearch } from 'lucide-react'
import { canOperate } from '../live/access'
import { useTelemetry } from '../live/telemetryStore'

/** Says over the 3D view that it shows a test case and not the live data center. */
export function SstTestBanner({ send }: { send?: (msg: unknown) => void }) {
  const test = useTelemetry((f) => f?.sst_test)
  const plant = useTelemetry((f) => f?.system_test)
  if (plant)
    return (
      <div className="sst-banner" role="status">
        <div>
          <FlaskConical size={14} />
          <strong>{plant.title}</strong>
          <span className="sst-time">
            {plant.t.toFixed(0)} of {plant.t_end} s
          </span>
          <small>
            {plant.state === 'finished' ? 'end of the case' : plant.speed === 1 ? 'real speed' : `${plant.speed} times real speed`}
            {plant.live_in !== undefined && `, live values in ${plant.live_in} s`}
          </small>
        </div>
        {plant.on.length > 0 && <p>Simulated: {[...new Set(plant.on.map(([, text]) => text))].join(' • ')}</p>}
        <small>A data center of its own that is played here. The live one waits.</small>
        {canOperate && send && (
          <button type="button" className="btn" onClick={() => send({ type: 'system_test', action: 'leave' })}>
            <Radio size={13} /> Back to live values
          </button>
        )}
      </div>
    )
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
        <small>
          {doing}
          {test.live_in !== undefined && `, live values in ${test.live_in} s`}
        </small>
      </div>
      {test.detector && (
        <p className={`sst-detector ${test.detector.kind === 'normal' ? '' : 'found'}`} title="A neural network that sees only measured signals">
          <ScanSearch size={13} aria-hidden /> Detector: {test.detector.name}
          {test.detector.probability !== null && `, ${Math.round(test.detector.probability * 100)} %`}
        </p>
      )}
      {test.on.length > 0 && <p>Simulated: {test.on.map(([, text]) => text).join(' • ')}</p>}
      <small>
        Played on SST 1, the others wait. Test bench: {test.model.f} Hz, {test.model.mw.toFixed(1)} MW. Not the live values.
      </small>
      {canOperate && send && (
        <button type="button" className="btn" onClick={() => send({ type: 'sst_test', action: 'leave' })}>
          <Radio size={13} /> Back to live values
        </button>
      )}
    </div>
  )
}
