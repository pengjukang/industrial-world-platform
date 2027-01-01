import { useEffect, useState } from 'react'
import { Wrench } from 'lucide-react'
import { canOperate } from '../live/access'
import { HMI_URL } from '../live/useSimulation'

const EVERY_MS = 10_000

interface WorkOrder {
  id: number
  equipment_id: string
  task: string
  reason: string
  priority: string
  open: boolean
}

/** Open maintenance work orders, which the maintenance agent writes when asked. Nothing is shown when there are none. */
export function WorkOrders() {
  const [orders, setOrders] = useState<WorkOrder[]>([])
  const [error, setError] = useState('')
  const base = new URL(HMI_URL).origin

  const load = async () => {
    try {
      const res = await fetch(`${base}/api/work-orders`)
      if (res.ok) setOrders((await res.json()).orders)
    } catch {
      // The status line already says when the simulation cannot be reached.
    }
  }
  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), EVERY_MS)
    return () => window.clearInterval(timer)
  }, [])

  const close = async (id: number) => {
    try {
      const res = await fetch(`${base}/api/work-orders/${id}/close`, { method: 'POST' })
      setError(res.ok ? '' : 'The work order could not be closed')
    } catch {
      setError('The work order could not be closed')
    }
    void load()
  }

  const open = orders.filter((o) => o.open)
  if (open.length === 0 && !error) return null
  return (
    <section className="card">
      <div className="card-title">
        <Wrench size={14} />
        <span>Work Orders ({open.length})</span>
      </div>
      {error && <p className="err">{error}</p>}
      <ul className="work-orders">
        {open.map((o) => (
          <li key={o.id}>
            <strong>
              {o.equipment_id}, {o.priority}
            </strong>
            <p>{o.task}</p>
            {o.reason && <p className="muted">{o.reason}</p>}
            {canOperate && (
              <button type="button" className="chip" onClick={() => void close(o.id)}>
                Done
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}
