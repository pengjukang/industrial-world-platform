/**
 * Connects the hot strip mill HMI to the ForgeWorld simulation bridge.
 *
 * The bridge adds this script to the end of the HMI page, so it reads and drives the
 * HMI's own process models (LineSim, Furnace, FinishingMill, ...). The HMI file itself
 * is not modified. The same script runs in the background copy started by background.mjs.
 *
 * One copy leads at a time. When another copy takes over, the bridge passes the whole
 * process state along, so there is always a single process.
 */
;(() => {
  const TICK_MS = 100
  const DRAWING_STOPPED_MS = 400
  const SAVE_EVERY_TICKS = 20
  const MAX_STEP_SEC = 0.1
  const FAST_FORWARD_STEP_SEC = 0.25
  const isBackground = Boolean(window.HSM_TWIN_BACKGROUND)
  const model = isBackground ? window.HSM_TWIN_BACKGROUND.model : document.currentScript?.dataset.model

  // ---------------------------------------------------------------- coil quality

  /**
   * Thickness and temperatures along each strip, read from the models without changing
   * them. ROT follows the strip in short pieces, so each piece gets the values it had when
   * it left F7 and the coiling temperature it had when it reached the coiler.
   */
  const CoilQuality = { strips: {}, finished: [] }

  const updateROT = ROT.update
  ROT.update = function (...args) {
    const id = this.current?.id
    const before = this.state === 'cooling' && id !== undefined ? [...this.pieces] : null
    const result = updateROT.apply(this, args)
    if (!before) return result

    if (before.length === 1 && before[0].s === 0 && before[0].bank === 0) {
      CoilQuality.strips[id] = { spacing_m: this.pieceLength, thickness_mm: [], fdt_c: [], ct_c: [] }
    }
    const strip = CoilQuality.strips[id]
    if (!strip) return result // its head passed before recording began
    const left = new Set(this.pieces)
    // In the model the tail leaves F7 about 5 % before the calculated length has come out.
    // F7 rolls nothing then, so those readings stay empty instead of repeating the last one.
    const inF7 = FinishingMill.isRollingStrip(this.current) && FinishingMill.activeStands[6]
    for (const piece of [...before, ...this.pieces]) {
      const i = Math.round(piece.s / strip.spacing_m)
      if (i in strip.fdt_c) continue
      strip.thickness_mm[i] = inF7 ? round(FinishingMill.current.thickness, 4) : null
      strip.fdt_c[i] = inF7 ? round(this.entryTemp, 2) : null
    }
    for (const piece of before) {
      if (!left.has(piece)) strip.ct_c[Math.round(piece.s / strip.spacing_m)] = round(piece.temp, 2)
    }
    return result
  }

  const updateCoiler = Coiler.update
  Coiler.update = function (...args) {
    const id = this.current?.id
    const coil = updateCoiler.apply(this, args)
    const strip = CoilQuality.strips[id]
    if (coil && strip) {
      CoilQuality.finished.push({
        coil: coil.id,
        finished_at: coil.timestamp,
        grade: coil.material,
        width_mm: round(coil.width),
        length_m: round(coil.length / 1000),
        weight_t: round(coil.weight, 2),
        targets: {
          thickness_mm: LineSim.config.targetThickness,
          fdt_c: FinishingMill.targetFDT ?? LineSim.config.targetFDT,
          ct_c: ROT.effectiveTargetCT ?? ROT.targetCT,
        },
        spacing_m: strip.spacing_m,
        profile: { thickness_mm: strip.thickness_mm, fdt_c: strip.fdt_c, ct_c: strip.ct_c },
      })
      delete CoilQuality.strips[id]
    }
    return coil
  }

  // ---------------------------------------------------------------- saved state

  const MODULES = {
    FM_Config, FM_Controls, FM_GaugeModel, ScheduleOptimizer, ROT_CONSTANTS, ISC_CoolingModel,
    AdvancedPhysics, AdvancedControls, Analytics, Operations, Furnace, Descaler,
    RoughingMill, SecondaryDescaler, Coilbox, FinishingMill, ROT, Coiler, FMControl, LineSim,
    CoilQuality,
  }

  const isPlain = (v) =>
    v !== null && typeof v === 'object' && Object.getPrototypeOf(v) === Object.prototype

  /** Copy plain data. Functions, page elements and lists containing them return undefined. */
  function encode(value, parents = []) {
    if (value === null || typeof value === 'string' || typeof value === 'boolean') return value
    if (typeof value === 'number') return Number.isFinite(value) ? value : { $number: String(value) }
    if (value instanceof Date) return { $date: value.getTime() }
    if (parents.includes(value)) return undefined
    const path = [...parents, value]
    if (Array.isArray(value)) {
      if (value === LineSim.equipment) return undefined
      const items = value.map((item) => (item === undefined ? null : encode(item, path)))
      return items.includes(undefined) ? undefined : items
    }
    if (!isPlain(value)) return undefined
    const copy = {}
    for (const [key, item] of Object.entries(value)) {
      const encoded = encode(item, path)
      if (encoded !== undefined) copy[key] = encoded
    }
    return copy
  }

  function decode(value) {
    if (Array.isArray(value)) return value.map(decode)
    if (!isPlain(value)) return value
    if ('$number' in value) return Number(value.$number)
    if ('$date' in value) return new Date(value.$date)
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, decode(v)]))
  }

  /** Put saved data back in place, keeping the functions the module defines. */
  function restoreInto(target, saved) {
    for (const key of Object.keys(target)) {
      if (!(key in saved) && encode(target[key]) !== undefined) delete target[key]
    }
    for (const [key, value] of Object.entries(saved)) {
      const isTagged = isPlain(value) && ('$number' in value || '$date' in value)
      if (isPlain(value) && !isTagged && isPlain(target[key])) restoreInto(target[key], value)
      else target[key] = decode(value)
    }
  }

  const inputs = () => [...document.querySelectorAll('input[id]:not([type=file]), select[id]')]

  function save() {
    const modules = {}
    for (const [name, module] of Object.entries(MODULES)) modules[name] = encode(module)
    const fields = {}
    for (const el of inputs()) fields[el.id] = el.type === 'checkbox' ? el.checked : el.value
    return { modules, fields }
  }

  function restore({ modules, fields }) {
    for (const [name, module] of Object.entries(MODULES)) {
      if (modules[name]) restoreInto(module, modules[name])
    }
    for (const el of inputs()) {
      if (!(el.id in fields)) continue
      if (el.type === 'checkbox') el.checked = fields[el.id]
      else el.value = fields[el.id]
    }
  }

  // ---------------------------------------------------------------- live snapshot

  const round = (value, digits = 1) =>
    Number.isFinite(value) ? Number(value.toFixed(digits)) : null
  const isRunning = () => LineSim.state === 'running' && !LineSim.paused

  /** What the 3D factory shows. Units: m, mm, °C, m/s, MN, MW, MPa, t. */
  function snapshot() {
    const residenceSec = Furnace.residenceTime * 60
    const pass = RoughingMill.state === 'rolling' && RoughingMill.schedule.passes[RoughingMill.currentPass]
    const passFraction = pass
      ? (pass.dir === 'fwd' ? RoughingMill.position : 100 - RoughingMill.position) / 100
      : 0
    const between = (a, b) => a + (b - a) * passFraction
    const inBite = pass && RoughingMill.position > 40 && RoughingMill.position < 60
    const box = Coilbox.current
    const boxLength = box ? box.length / 1000 : 0
    const rolling = FinishingMill.state === 'rolling'
    const cooling = ROT.state === 'cooling'
    const coiling = Coiler.state === 'coiling'
    const totals = Coiler.getStats()

    return {
      time: round(LineSim.time, 2),
      state: LineSim.state,
      paused: LineSim.paused,
      speed: Number($('simSpeed').value),
      agc: isControlEnabled('ctrlAGCMonitor') && isControlEnabled('ctrlAGCFeedforward') &&
        isControlEnabled('ctrlMassFlowAGC'),
      product: {
        grade: LineSim.config.material,
        slab_mm: LineSim.config.slabThickness,
        thickness_mm: LineSim.config.targetThickness,
        width_mm: LineSim.config.slabWidth,
        fdt_target_c: FinishingMill.targetFDT ?? LineSim.config.targetFDT,
        ct_target_c: ROT.effectiveTargetCT ?? ROT.targetCT,
      },
      production: {
        charged: LineSim.currentCoil,
        planned: LineSim.totalCoils,
        coils: totals.coilCount,
        tons: round(totals.totalWeight),
        last: encode(Coiler.completedCoils.at(-1)) ?? null,
      },
      furnace: {
        capacity: Furnace.capacity,
        zones: Object.fromEntries(Object.entries(Furnace.zones).map(([name, zone]) =>
          [name, { actual_c: round(zone.actual), setpoint_c: round(zone.setpoint) }])),
        slabs: Furnace.slabs.map((slab) => ({
          id: slab.id,
          progress: round(slab.processTime / residenceSec, 4),
          temp_c: round(slab.surfaceTemp),
        })),
      },
      descaler: Descaler.current && Descaler.state !== 'ready'
        ? { slab: Descaler.current.id, position: round(Descaler.barPosition, 3), temp_c: round(Descaler.current.temp) }
        : null,
      rougher: pass
        ? {
            slab: RoughingMill.current.id,
            pass: RoughingMill.currentPass + 1,
            passes: RoughingMill.schedule.n,
            forward: pass.dir === 'fwd',
            position: round(RoughingMill.position / 100, 4),
            thickness_mm: round(between(pass.H1, pass.H2)),
            length_m: round(between(pass.L1, pass.L2) / 1000, 2),
            temp_c: round(between(pass.T1, pass.T2)),
            force_mn: inBite ? round(pass.F, 2) : 0,
            speed_ms: round(pass.V, 2),
          }
        : null,
      bar_descaler: SecondaryDescaler.current && SecondaryDescaler.state !== 'ready'
        ? {
            slab: SecondaryDescaler.current.id,
            position: round(SecondaryDescaler.barPosition, 3),
            temp_c: round(SecondaryDescaler.current.temp),
          }
        : null,
      coilbox: box && Coilbox.state !== 'ready'
        ? {
            slab: box.id,
            state: Coilbox.state,
            diameter_mm: round(Coilbox.coilOD),
            uncoiled: Coilbox.state === 'uncoiling' ? round(Coilbox.uncoiledLength / boxLength, 4) : 0,
            temp_c: round(box.temp),
          }
        : null,
      finishing: {
        slab: rolling ? FinishingMill.current.id : null,
        phase: rolling ? FinishingMill.phase : 'idle',
        head_m: rolling ? round(FinishingMill.headPosition, 2) : null,
        tail_m: rolling ? round(FinishingMill.tailPosition, 2) : null,
        entry_length_m: rolling ? round(FinishingMill.entryLength, 2) : null,
        strip_length_m: rolling ? round(FinishingMill.stripLength) : null,
        stand_spacing_m: FM_Config.standSpacing,
        entry_c: rolling ? round(FinishingMill.entryTemp) : null,
        fdt_c: rolling && FinishingMill.activeStands[6] ? round(FinishingMill.lastFDT) : null,
        stands: FM_Config.stands.map((stand, i) => {
          const active = rolling && FinishingMill.activeStands[i]
          return {
            active,
            force_mn: active ? round(stand.force, 2) : 0,
            max_force_mn: stand.maxForce,
            entry_mm: active ? round(stand.entryH, 3) : null,
            exit_mm: active ? round(stand.exitH, 3) : null,
            exit_c: active ? round(stand.exitT) : null,
            speed_ms: active ? round(stand.speed, 2) : 0,
            roll_mm: stand.workRollDia,
            power_mw: active ? round(stand.power, 3) : 0,
          }
        }),
        loopers: FM_Config.loopers.map((looper, i) => ({
          angle_deg: round(looper.angle),
          tension_mpa: rolling && FinishingMill.activeStands[i + 1] ? round(looper.tension) : null,
        })),
        spray_pct: Array.from({ length: 6 }, (_, i) =>
          rolling && FinishingMill.activeStands[i] ? round(FinishingMill.iscZoneFlows?.[i] ?? 0) : 0),
      },
      runout: {
        slab: cooling ? ROT.current.id : null,
        head_m: cooling ? round(ROT.headPosition, 2) : null,
        tail_m: cooling ? round(ROT.tailPosition, 2) : null,
        length_m: ROT.rotLength,
        entry_c: cooling ? round(ROT.entryTemp) : null,
        ct_c: cooling && ROT.coilingStarted ? round(ROT.exitCT) : null,
        speed_ms: cooling ? round(ROT.stripSpeed, 2) : 0,
        banks: (ROT.banks ?? []).map((bank) => ({
          strip: cooling && bank.stripPresent,
          flow_pct: cooling && bank.stripPresent ? round((bank.topFlow + bank.bottomFlow) / 2) : 0,
          temp_c: cooling && bank.stripPresent ? round(bank.localTemp ?? ROT.actualCT) : null,
        })),
      },
      coiler: {
        slab: coiling ? Coiler.current.id : null,
        progress: coiling ? round(Coiler.coilProgress, 4) : 0,
        diameter_mm: coiling ? round(Coiler.currentOD) : null,
        mandrel_mm: Coiler.mandrelDia,
        temp_c: coiling ? round(Coiler.current.temp) : null,
        tension_mpa: coiling ? round(Coiler.actualTension) : null,
        speed_ms: coiling ? round(Coiler.mandrelSpeed, 2) : 0,
        weight_t: coiling ? round(Coiler.coilWeight, 2) : null,
      },
      alarms: Operations.alarms.active.map(({ id, message, severity }) => ({ id, message, severity })),
    }
  }

  // ---------------------------------------------------------------- driving the process

  let stepCount = 0
  /** What the HMI's own loop does each frame, without its drawing. */
  function advance(seconds, maxStep = MAX_STEP_SEC) {
    const steps = Math.ceil(seconds / maxStep)
    for (let i = 0; i < steps && isRunning(); i++) {
      LineSim.update(seconds / steps)
      if (++stepCount % 10 === 0) Operations.update(seconds / steps)
    }
  }

  function showButtons() {
    $('btnStart').disabled = LineSim.state !== 'ready'
    $('btnPause').disabled = LineSim.state !== 'running'
    $('btnPause').textContent = LineSim.paused ? '▶' : '⏸'
  }

  function stopLoop() {
    if (animId) cancelAnimationFrame(animId)
    animId = null
    lastT = 0
  }

  function resumeLoop() {
    stopLoop()
    showButtons()
    if (isRunning() && !isBackground) animId = requestAnimationFrame(loop)
  }

  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

  /** Background copy only: set up a campaign with the HMI's defaults and run to the first rolling. */
  async function startCampaign() {
    LineSim.reset()
    $('setupCoilCount').value = $('setupCoilCount').max || 50
    await calculateAllSchedules()
    applyScheduleToLine()
    while (LineSim.state !== 'ready') await wait(50)
    LineSim.start()
    // The first slab needs two hours in the furnace. Rolling it takes about a minute,
    // so look for it often enough not to miss it.
    for (let i = 1; leading && isRunning() && RoughingMill.state !== 'rolling'; i++) {
      advance(5, FAST_FORWARD_STEP_SEC)
      if (i % 20 === 0) await wait(0)
    }
  }

  function applyControls({ running, sim_speed, agc_enabled }) {
    if (sim_speed !== undefined) $('simSpeed').value = String(sim_speed)
    if (agc_enabled !== undefined) {
      for (const [mode, id] of [['agcFeedforward', 'ctrlAGCFeedforward'],
        ['agcMonitor', 'ctrlAGCMonitor'], ['massFlowAGC', 'ctrlMassFlowAGC']]) {
        $(id).checked = agc_enabled
        FMControl.toggleMode(mode, agc_enabled)
      }
    }
    if (running !== undefined && LineSim.state === 'running' && running === LineSim.paused) {
      LineSim.pause()
      resumeLoop()
    } else if (running && LineSim.state === 'ready') {
      startSim()
    }
  }

  // ---------------------------------------------------------------- connection to the bridge

  let socket = null
  let leading = false
  let preparing = false
  let ticks = 0
  let lastTick = 0
  let lastDrawn = -Infinity

  const send = (message) => {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message))
  }

  /** An HMI that nobody has set up yet has no stands, and so no process to show or keep. */
  const hasProcess = () => FM_Config.stands.length > 0

  async function lead(state) {
    leading = true
    showReleased(false)
    lastTick = performance.now()
    if (state) {
      stopLoop()
      restore(state)
      resumeLoop()
    }
    if (isBackground && !['running', 'ready'].includes(LineSim.state)) await prepare()
  }

  async function prepare() {
    if (preparing) return
    preparing = true
    try {
      await startCampaign()
    } finally {
      preparing = false
      lastTick = performance.now()
    }
  }

  function release() {
    send({ type: 'state', state: save() })
    leading = false
    stopLoop()
    // Stop here; the copy that took over continues from the state just sent.
    LineSim.paused = true
    showReleased(true)
  }

  function tick() {
    const now = performance.now()
    const elapsed = Math.min((now - lastTick) / 1000, 1)
    lastTick = now
    if (!leading || preparing) return
    // Browsers stop the HMI's own loop when its page is hidden or covered, so keep the
    // process going here. The background copy never draws and always runs this way.
    if (now - lastDrawn > DRAWING_STOPPED_MS && isRunning()) {
      advance(elapsed * Number($('simSpeed').value))
      lastT = now
    }
    if (socket?.readyState === WebSocket.OPEN) {
      const coils = CoilQuality.finished.splice(0)
      for (const coil of coils) send({ type: 'coil', data: coil })
      // The bridge stores this with the coil, so that a restart cannot roll the coil again.
      if (coils.length) send({ type: 'state', state: save() })
    }
    if (!hasProcess()) return
    send({ type: 'snapshot', data: snapshot() })
    if (++ticks % SAVE_EVERY_TICKS === 0) send({ type: 'state', state: save() })
    if (isBackground && LineSim.state === 'complete') void prepare()
  }

  function connect() {
    socket = new WebSocket(`ws://${location.host}/ws/source`)
    socket.onopen = () => send({
      type: 'hello',
      source: isBackground ? 'background' : 'hmi',
      model,
      // After a lost connection this page still holds the process, so keep it.
      state: leading && hasProcess() ? save() : null,
    })
    socket.onmessage = ({ data }) => {
      const message = JSON.parse(data)
      if (message.type === 'lead') void lead(message.state)
      else if (message.type === 'release') release()
      else if (message.type === 'reload') location.reload()
      else if (message.type === 'controls') applyControls(message.patch)
      else if (message.type === 'disturbance') FMControl.applyStep('thickness', message.delta_mm)
    }
    socket.onclose = () => {
      if (isBackground) window.HSM_TWIN_BACKGROUND.closed()
      else if (document.getElementById('hsmTwinReleased') === null) setTimeout(connect, 1500)
    }
  }

  function showReleased(visible) {
    document.getElementById('hsmTwinReleased')?.remove()
    if (!visible || isBackground) return
    const cover = document.createElement('div')
    cover.id = 'hsmTwinReleased'
    cover.style.cssText = 'position:fixed;inset:0;z-index:100000;display:grid;place-content:center;' +
      'gap:14px;text-align:center;background:rgba(5,10,20,.86);color:#e2e8f0;font:16px sans-serif'
    cover.innerHTML = '<div>The mill is now controlled from another HMI window.</div>' +
      '<button class="btn btn-success" style="justify-self:center">Take control here</button>'
    cover.querySelector('button').onclick = () => send({ type: 'take_lead' })
    document.body.append(cover)
  }

  /** A worker's timer keeps its pace while the tab is hidden; a page's own timer does not. */
  function startTimer() {
    if (typeof Worker === 'undefined') {
      setInterval(tick, TICK_MS)
      return
    }
    const code = `setInterval(() => postMessage(0), ${TICK_MS})`
    new Worker(URL.createObjectURL(new Blob([code], { type: 'text/javascript' }))).onmessage = tick
  }

  window.HSMTwin = { snapshot, save, restore, advance, coils: CoilQuality }
  const noteDrawing = () => {
    lastDrawn = performance.now()
    requestAnimationFrame(noteDrawing)
  }
  const begin = () => {
    if (!isBackground) requestAnimationFrame(noteDrawing)
    startTimer()
    connect()
    // Hand over the very latest state when this page closes.
    window.addEventListener('pagehide', () => leading && send({ type: 'state', state: save() }))
  }
  if (window.HSM_TWIN_OFFLINE) return
  if (document.readyState === 'complete') begin()
  else window.addEventListener('load', () => setTimeout(begin, 0))
})()
