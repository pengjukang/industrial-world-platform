import { useState, type FormEvent } from 'react'
import { Cpu, X } from 'lucide-react'
import { canOperate } from '../live/access'
import type { ComputeJob, ComputeJobs } from '../types/telemetry'

interface JobsCardProps {
  jobs: ComputeJobs
  /** Left out where nothing may be changed. */
  send?: (msg: unknown) => void
}

const PRIORITIES = ['high', 'normal', 'low'] as const

const stateText = (job: ComputeJob) =>
  ({
    waiting: 'waits for free rows',
    running: 'full speed',
    slowed: `${job.speed_pct} % speed`,
    paused: 'paused, supply is short',
    off: 'off, no supply',
    finished: 'finished',
    cancelled: 'cancelled',
  })[job.state]

/** The compute jobs on the rows, in order of SST and priority, and a form for the next one. */
export function JobsCard({ jobs, send }: JobsCardProps) {
  const [name, setName] = useState('')
  const [priority, setPriority] = useState<ComputeJob['priority']>('normal')
  const [rows, setRows] = useState(1)
  const change = canOperate ? send : undefined

  const submit = (e: FormEvent) => {
    e.preventDefault()
    change?.({ type: 'submit_job', name, priority, rows })
    setName('')
  }

  const line = (job: ComputeJob) => (
    <li key={job.id} className={job.state}>
      <span>
        {job.name}
        <small>
          {job.priority} priority, {job.on_rows.length ? `row ${job.on_rows.join(', ')}` : `${job.rows} row${job.rows > 1 ? 's' : ''}`}
        </small>
      </span>
      <strong>{stateText(job)}</strong>
      {change && (
        <button type="button" className="btn" aria-label={`Cancel ${job.name}`} title="Cancel this job" onClick={() => change({ type: 'cancel_job', id: job.id })}>
          <X size={12} />
        </button>
      )}
    </li>
  )

  return (
    <section className="card">
      <div className="card-title">
        <Cpu size={14} />
        <span>Compute Jobs ({jobs.compute_pct.toFixed(0)} % of full computing)</span>
      </div>
      <ul className="job-list">
        {jobs.running.map(line)}
        {jobs.waiting.map(line)}
      </ul>
      {change && (
        <form className="chip-grid" onSubmit={submit}>
          <input className="chip" aria-label="Name of the new job" placeholder="New job" required maxLength={60} value={name} onChange={(e) => setName(e.target.value)} />
          <select className="chip" aria-label="Priority" value={priority} onChange={(e) => setPriority(e.target.value as ComputeJob['priority'])}>
            {PRIORITIES.map((p) => (
              <option key={p} value={p}>
                {p} priority
              </option>
            ))}
          </select>
          <select className="chip" aria-label="Rows" value={rows} onChange={(e) => setRows(Number(e.target.value))}>
            {[1, 2, 3, 4].map((n) => (
              <option key={n} value={n}>
                {n} row{n > 1 ? 's' : ''}
              </option>
            ))}
          </select>
          <button type="submit" className="chip">
            Add
          </button>
        </form>
      )}
    </section>
  )
}
