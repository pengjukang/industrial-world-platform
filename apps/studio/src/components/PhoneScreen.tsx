import { useEffect, type ReactNode } from 'react'
import { AlertTriangle, Box, ChartLine, Eye, EyeOff, Gauge, X } from 'lucide-react'
import type { CameraBookmark, EquipmentNode, WorldDocument } from '@forgeworld/schema'
import { useIsTwin, useLiveSource, useTelemetry, useWaitingMessage } from '../live/telemetryStore'
import type { StudioViewMode } from '../scene/viewColors'
import { CoilQuality } from './CoilQuality'
import { ScadaTelemetryBar } from './ScadaTelemetryBar'
import { TelemetryCard } from './TelemetryCard'
import { ViewLegend } from './ViewLegend'

export type PhoneTab = 'view' | 'live' | 'alarms' | 'coils'

interface PhoneScreenProps {
  world: WorldDocument
  tab: PhoneTab
  onTab: (tab: PhoneTab) => void
  connected: boolean
  notice: string | null
  onDismissNotice: () => void
  selected: EquipmentNode | null
  onSelect: (id: string | null) => void
  activeCamera: CameraBookmark | null
  onCamera: (camera: CameraBookmark) => void
  viewModes: StudioViewMode[]
  viewMode: StudioViewMode
  onViewMode: (mode: StudioViewMode) => void
  showLabels: boolean
  onLabels: (show: boolean) => void
}

/** Says at a glance whether the values are live, and whether they are real. */
function Status({ connected }: { connected: boolean }) {
  const isPlant = useLiveSource() === 'plant'
  const isPlc = useTelemetry((f) => Boolean(f?.simulated_plc))
  const hasValues = useTelemetry((f) => f !== null)
  const text = !connected ? 'Not connected' : !hasValues ? 'No live values' : isPlc ? 'Simulated PLC' : isPlant ? 'Real plant' : 'Simulation'
  return <span className={`sync-pill ${connected && hasValues ? 'online' : 'offline'}`}>{text}</span>
}

/** What one machine measures now. */
function Machine({ machine, onClose }: { machine: EquipmentNode; onClose: () => void }) {
  const live = useTelemetry((f) => f?.equipment[machine.id])
  const values = [
    live?.temp_c !== undefined && `${live.temp_c.toFixed(0)} °C`,
    live?.force_kn !== undefined && `${(live.force_kn / 1000).toFixed(1)} MN`,
    live?.exit_gauge_mm !== undefined && `${live.exit_gauge_mm.toFixed(2)} mm`,
    live?.speed_ms !== undefined && `${live.speed_ms.toFixed(1)} m/s`,
    live?.tension_mpa !== undefined && `${live.tension_mpa.toFixed(0)} MPa`,
    live?.power_kw !== undefined && `${(live.power_kw / 1000).toFixed(2)} MW`,
  ].filter(Boolean)
  return (
    <div className="phone-machine">
      <div>
        <strong>{machine.name}</strong>
        <span>{values.join(' • ') || 'no live values'}</span>
      </div>
      <button type="button" className="btn" onClick={onClose} aria-label="Close">
        <X size={16} />
      </button>
    </div>
  )
}

function Alarms({ world, onShow }: { world: WorldDocument; onShow: (id: string) => void }) {
  const alarms = useTelemetry((f) => f?.alarms)
  const waiting = useWaitingMessage()
  const isPlant = useLiveSource() === 'plant'
  if (!alarms) return <p className="muted">{waiting ?? 'No live values, so alarms are not known.'}</p>
  return (
    <>
      {alarms.length === 0 && <p>No alarms or warnings now.</p>}
      {isPlant && <p className="muted">Limits for the plant are not set up, so watch its own alarm system.</p>}
      <ul className="issue-list">
        {alarms.map((a) => {
          const machine = world.equipment.find((e) => e.id === a.equipmentId)
          return (
            <li key={`${a.equipmentId}:${a.message}`} className={a.severity === 'alarm' ? 'error' : 'warning'}>
              <span>
                <strong>{a.severity === 'alarm' ? 'Alarm' : 'Warning'}</strong>: {a.message}
              </span>
              {machine && (
                <button type="button" className="btn" onClick={() => onShow(machine.id)}>
                  Show {machine.name}
                </button>
              )}
            </li>
          )
        })}
      </ul>
    </>
  )
}

/** The Studio on a phone: everything to look at, and nothing that changes the plant or the process. */
export function PhoneScreen(props: PhoneScreenProps) {
  const { world, tab, onTab, connected, notice, onDismissNotice, selected, onSelect, activeCamera, onCamera } = props
  const { viewModes, viewMode, onViewMode, showLabels, onLabels } = props
  const isTwin = useIsTwin()
  const hasLive = useTelemetry((f) => f !== null)
  const waiting = useWaitingMessage()
  const alarmCount = useTelemetry((f) => f?.alarms.length ?? 0)
  // Only the hot strip mill makes coils.
  useEffect(() => {
    if (tab === 'coils' && hasLive && !isTwin) onTab('view')
  }, [tab, hasLive, isTwin, onTab])

  const button = (id: PhoneTab, name: string, icon: ReactNode, badge = 0) => (
    <button type="button" aria-current={tab === id ? 'page' : undefined} onClick={() => onTab(id)}>
      {icon}
      {name}
      {badge > 0 && <b aria-label={`${badge} active`}>{badge}</b>}
    </button>
  )

  return (
    <>
      <header className="phone-head">
        <h1>{world.name}</h1>
        <Status connected={connected} />
      </header>
      {notice && (
        <div className="card notice phone-notice" role="alert">
          <span>{notice}</span>
          <button type="button" className="btn" onClick={onDismissNotice} aria-label="Dismiss">
            <X size={16} />
          </button>
        </div>
      )}

      {tab === 'view' && (
        <div className="phone-view">
          {selected && <Machine machine={selected} onClose={() => onSelect(null)} />}
          {viewMode !== 'metallic' && <ViewLegend view={viewMode} />}
          <div className="phone-row" role="group" aria-label="View">
            {viewModes.map((mode) => (
              <button key={mode} type="button" className={`chip ${viewMode === mode ? 'active' : ''}`} onClick={() => onViewMode(mode)}>
                {mode[0].toUpperCase() + mode.slice(1)}
              </button>
            ))}
            <button type="button" className={`chip ${showLabels ? 'active' : ''}`} aria-pressed={showLabels} onClick={() => onLabels(!showLabels)}>
              {showLabels ? <Eye size={14} /> : <EyeOff size={14} />} Labels
            </button>
          </div>
          <div className="phone-row" role="group" aria-label="Cameras">
            {world.cameras.map((cam) => (
              <button key={cam.id} type="button" className={`chip ${activeCamera?.id === cam.id ? 'active' : ''}`} onClick={() => onCamera({ ...cam })}>
                {cam.label}
              </button>
            ))}
          </div>
        </div>
      )}
      {tab === 'live' && (
        <main className="phone-panel scroller">
          {!hasLive && !waiting && <p className="muted">No live values. Check that the plant computer is on and Tailscale is connected.</p>}
          <TelemetryCard readOnly />
          <ScadaTelemetryBar selectedId={selected?.id ?? null} onSelectEquipment={onSelect} />
        </main>
      )}
      {tab === 'alarms' && (
        <main className="phone-panel scroller">
          <Alarms
            world={world}
            onShow={(id) => {
              onSelect(id)
              onTab('view')
            }}
          />
        </main>
      )}
      {tab === 'coils' && <CoilQuality onClose={() => onTab('view')} />}

      <nav className="phone-tabs" aria-label="Screens">
        {button('view', '3D view', <Box size={20} />)}
        {button('live', 'Live', <Gauge size={20} />)}
        {button('alarms', 'Alarms', <AlertTriangle size={20} />, alarmCount)}
        {(isTwin || tab === 'coils') && button('coils', 'Coils', <ChartLine size={20} />)}
      </nav>
    </>
  )
}
