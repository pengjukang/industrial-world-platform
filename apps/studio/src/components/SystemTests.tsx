import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Circle,
  Clock,
  Loader,
  Play,
  Radio,
  RotateCw,
  Square,
  X,
  XCircle,
} from "lucide-react";
import { canOperate } from "../live/access";
import {
  SIGNALS,
  VIEWS,
  useSstColumns,
  useSstOverview,
  type SstCase,
} from "../live/sstTests";
import {
  useSystemOverview,
  useSystemResult,
  type SystemCase,
  type SystemOverview,
} from "../live/systemTests";
import { useTelemetry } from "../live/telemetryStore";
import {
  LINK_RANGE_V,
  LINK_V,
  MODULE_COLORS,
  MODULES_PER_PHASE,
  moduleColor,
} from "../scene/moduleColors";
import { SstChart } from "./SstChart";

type AnyCase = SstCase | SystemCase;

function Result({ test }: { test: AnyCase }) {
  const [Icon, name, kind] =
    test.status === "computing"
      ? ([Loader, "Computing", "busy"] as const)
      : test.status === "queued"
        ? ([Clock, "Waiting", ""] as const)
        : test.status === "failed"
          ? ([XCircle, "Could not run", "err"] as const)
          : test.passed === null
            ? ([Circle, "Not run", ""] as const)
            : test.passed
              ? ([CheckCircle2, "Passed", "ok"] as const)
              : ([XCircle, "Failed", "err"] as const);
  return (
    <span className={`sst-result ${kind}`}>
      <Icon size={13} /> {name}
    </span>
  );
}

/** The 72 modules, as in the 3D view. */
function ModuleMap() {
  const test = useTelemetry((f) => f?.sst_test);
  if (!test?.link || !test.bypass) return null;
  const { link, bypass } = test;
  return (
    <div className="sst-modules">
      {["A", "B", "C"].map((phase, p) => (
        <div key={phase}>
          <span>{phase}</span>
          {Array.from({ length: MODULES_PER_PHASE }, (_, n) => {
            const i = p * MODULES_PER_PHASE + n;
            const off = Boolean(bypass[i]);
            return (
              <i
                key={n}
                style={{ background: moduleColor(link[i], off) }}
                title={`Phase ${phase}, module ${n + 1}: ${off ? "bypassed" : `${link[i].toFixed(0)} V`}`}
              />
            );
          })}
        </div>
      ))}
      <p>
        Link voltage: <i style={{ background: MODULE_COLORS.low }} />{" "}
        {LINK_V - LINK_RANGE_V} V{" "}
        <i style={{ background: MODULE_COLORS.normal }} /> {LINK_V} V{" "}
        <i style={{ background: MODULE_COLORS.high }} /> {LINK_V + LINK_RANGE_V}{" "}
        V <i style={{ background: MODULE_COLORS.empty }} /> empty{" "}
        <i style={{ background: MODULE_COLORS.bypassed }} /> bypassed
      </p>
    </div>
  );
}

function useWidth() {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) =>
      setWidth(Math.floor(entry.contentRect.width)),
    );
    observer.observe(box.current!);
    return () => observer.disconnect();
  }, []);
  return [box, width] as const;
}

function Charts({
  test,
  onSeek,
}: {
  test: SstCase;
  onSeek?: (t: number) => void;
}) {
  const [box, width] = useWidth();
  const [chosen, setChosen] = useState("");
  const shown = chosen ? [chosen] : test.views;
  const keys = [
    ...new Set(shown.flatMap((v) => VIEWS[v].panels.flatMap((p) => p.keys))),
  ].join();
  const data = useSstColumns(test.id, keys);
  const ready =
    data &&
    data.cols.t?.length > 1 &&
    keys.split(",").some((k) => data.cols[k]);
  const groups = [...new Set(Object.values(VIEWS).map((v) => v.group))];
  return (
    <div ref={box}>
      <label className="sst-pick">
        Charts{" "}
        <select value={chosen} onChange={(e) => setChosen(e.target.value)}>
          <option value="">Chosen for this case</option>
          {groups.map((group) => (
            <optgroup key={group} label={group}>
              {Object.entries(VIEWS)
                .filter(([, v]) => v.group === group)
                .map(([id, v]) => (
                  <option key={id} value={id}>
                    {v.title}
                  </option>
                ))}
            </optgroup>
          ))}
        </select>
        <span className="muted">
          Time in ms{onSeek && ". Click a chart to go there"}
        </span>
      </label>
      {!ready && (
        <p className="muted">
          {test.status === "not run"
            ? "Run this case to see its curves."
            : "No values yet."}
        </p>
      )}
      {ready &&
        width > 0 &&
        shown.map((v) => (
          <section key={v}>
            <h3>{VIEWS[v].title}</h3>
            {VIEWS[v].panels
              .filter((p) => p.keys.every((k) => SIGNALS[k] && data.cols[k]))
              .map((p) => (
                <SstChart
                  key={p.title}
                  panel={p}
                  data={data}
                  end={test.t_end}
                  width={width}
                  onSeek={onSeek}
                />
              ))}
          </section>
        ))}
    </div>
  );
}

/** Curves and alarms of a case of the whole data center. */
function SystemCharts({
  test,
  signals,
}: {
  test: SystemCase;
  signals: SystemOverview["signals"];
}) {
  const [box, width] = useWidth();
  const result = useSystemResult(test.id);
  return (
    <div ref={box}>
      {!result && (
        <p className="muted">
          {test.status === "not run"
            ? "Run this case to see its curves."
            : "No values yet."}
        </p>
      )}
      {result && width > 0 && (
        <>
          <p className="muted">Time in seconds</p>
          {test.panels.map((p) => (
            <SstChart
              key={p.title}
              panel={p}
              data={result}
              end={test.t_end}
              width={width}
              signals={signals}
              seconds
            />
          ))}
          <h3>Alarms in order</h3>
          {result.alarms.length === 0 && <p className="muted">None</p>}
          <ul className="sst-checks">
            {result.alarms.map(([t, id, severity, message]) => (
              <li key={id + message}>
                <b className={severity === "alarm" ? "err" : undefined}>
                  {t.toFixed(1)} s
                </b>{" "}
                {message}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

const AREAS = {
  all: "All",
  sst: "SST",
  dcdc: "Battery converter",
  plant: "Whole data center",
  jobs: "Job scheduler",
};
type Area = keyof typeof AREAS;
const ABOUT: Record<Area, string> = {
  all: "Every test of the transformer, the battery converter and the data center as a whole.",
  sst: "The cases of the SST dashboard, in milliseconds, on its own detailed model of one transformer.",
  dcdc: "Electrical cases in milliseconds on the detailed SST model, and cases of minutes for converter cooling, BMS and cells on the model of the live data center. The switching of the converter is not modelled.",
  plant:
    "Grid, three SSTs, batteries, racks and cooling together, over minutes, on the model of the live data center.",
  jobs: "What the job scheduler does for the grid and the 800 V buses. Four of the faults of the whole data center again, with its power budget and the same limits.",
};
const isSystem = (test: AnyCase): test is SystemCase => "panels" in test;

/** All tests: run them, see their results, and play them through the 3D view. */
export function SystemTests({
  send,
  onClose,
}: {
  send: (msg: unknown) => void;
  onClose: () => void;
}) {
  const { overview: bench, error } = useSstOverview();
  const system = useSystemOverview();
  const playing = useTelemetry(
    (f) => f?.sst_test?.case ?? f?.system_test?.case ?? null,
  );
  const benchRun = useTelemetry((f) => f?.sst_tests);
  const systemRun = useTelemetry((f) => f?.system_tests);
  const benchSpeed = useTelemetry((f) => f?.sst_test?.speed ?? null);
  const systemSpeed = useTelemetry((f) => f?.system_test?.speed ?? null);
  const [area, setArea] = useState<Area>("all");
  const [picked, setPicked] = useState<string | null>(null);
  const [speeds, setSpeeds] = useState({ bench: 0.02, system: 2 });
  useEffect(() => {
    if (benchSpeed !== null) setSpeeds((s) => ({ ...s, bench: benchSpeed }));
    if (systemSpeed !== null) setSpeeds((s) => ({ ...s, system: systemSpeed }));
  }, [benchSpeed, systemSpeed]);
  // The charts go along with the 3D view until another case is picked, and stay when the live values return.
  const last = useRef<string | null>(null);
  useEffect(() => {
    const before = last.current;
    if (playing) setPicked(null);
    else if (before) setPicked((p) => p ?? before);
    last.current = playing;
  }, [playing]);
  const command = (
    test: AnyCase | "bench" | "system",
    action: string,
    more = {},
  ) =>
    send({
      type:
        test === "system" || (typeof test === "object" && isSystem(test))
          ? "system_test"
          : "sst_test",
      action,
      ...more,
    });
  const seek = useCallback(
    (t: number) => send({ type: "sst_test", action: "seek", t }),
    [send],
  );

  const all: AnyCase[] = [...(system?.cases ?? []), ...(bench?.cases ?? [])];
  const cases = all.filter((c) => area === "all" || c.area === area);
  const shown =
    all.find((c) => c.id === (picked ?? playing) && cases.includes(c)) ??
    cases[0];
  const groups = [...new Set(cases.map((c) => c.group))];
  const benchBusy = Boolean(benchRun && benchRun.done < benchRun.total);
  const systemBusy = Boolean(systemRun && systemRun.done < systemRun.total);
  const busy = benchBusy || systemBusy;
  const shownBusy = shown && (isSystem(shown) ? systemBusy : benchBusy);
  const left =
    (benchRun ? benchRun.total - benchRun.done : 0) +
    (systemRun ? systemRun.total - systemRun.done : 0);
  const passed = cases.filter((c) => c.passed).length;
  const failed = cases.filter((c) => c.passed === false).length;
  const runAll = () => {
    const ids = (wanted: boolean) =>
      cases.filter((c) => isSystem(c) === wanted).map((c) => c.id);
    if (ids(true).length) command("system", "run", { cases: ids(true) });
    if (ids(false).length) command("bench", "run", { cases: ids(false) });
  };
  const shownSpeeds =
    (shown && isSystem(shown) ? system?.speeds : bench?.speeds) ?? [];
  return (
    <aside
      className="side-panel coil-panel sst-panel scroller"
      aria-label="System tests"
    >
      <header>
        <h2>System tests</h2>
        <button
          type="button"
          className="btn"
          onClick={onClose}
          aria-label="Close the system tests"
        >
          <X size={14} />
        </button>
      </header>
      {error && <p className="err">Could not load the test cases: {error}</p>}
      <div
        className="chip-grid test-areas"
        role="group"
        aria-label="What to test"
      >
        {(Object.keys(AREAS) as Area[]).map((a) => (
          <button
            key={a}
            type="button"
            className={`chip ${a === area ? "active" : ""}`}
            aria-pressed={a === area}
            onClick={() => setArea(a)}
          >
            {AREAS[a]} ({all.filter((c) => a === "all" || c.area === a).length})
          </button>
        ))}
      </div>
      <p className="muted">
        {ABOUT[area]}{" "}
        {bench &&
          area !== "plant" &&
          area !== "jobs" &&
          `The SST model is ${bench.model.kv} kV, ${bench.model.f} Hz and ${bench.model.mw.toFixed(1)} MW; the live data center has three SSTs of 9.7 MW at 60 Hz.`}{" "}
        The live values wait while a case is played.
      </p>
      {shown && (
        <>
          <div className="coil-actions">
            {canOperate && (
              <>
                <button
                  type="button"
                  className="btn primary"
                  disabled={busy}
                  onClick={runAll}
                >
                  <Play size={13} /> Run {area === "all" ? "all" : "these"}{" "}
                  {cases.length}
                </button>
                {busy && (
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      if (benchBusy) command("bench", "stop");
                      if (systemBusy) command("system", "stop");
                    }}
                  >
                    <Square size={13} /> Stop computing
                  </button>
                )}
                {playing && (
                  <button
                    type="button"
                    className="btn"
                    onClick={() =>
                      command(
                        systemSpeed === null ? "bench" : "system",
                        "leave",
                      )
                    }
                  >
                    <Radio size={13} /> Back to live values
                  </button>
                )}
                <label>
                  Speed{" "}
                  <select
                    value={isSystem(shown) ? speeds.system : speeds.bench}
                    onChange={(e) => {
                      const speed = Number(e.target.value);
                      setSpeeds((s) =>
                        isSystem(shown)
                          ? { ...s, system: speed }
                          : { ...s, bench: speed },
                      );
                      command(shown, "speed", { speed });
                    }}
                  >
                    {shownSpeeds.map((s) => (
                      <option key={s} value={s}>
                        {s < 1
                          ? `1/${Math.round(1 / s)} of real`
                          : s === 1
                            ? "real"
                            : `${s} times real`}
                      </option>
                    ))}
                  </select>
                </label>
              </>
            )}
            <strong className="sst-score">
              {passed} of {cases.length} passed
              {failed > 0 && `, ${failed} failed`}
              {left > 0 && `, ${left} still to compute`}
            </strong>
          </div>

          <label className="sst-pick">
            Test{' '}
            <select value={shown.id} onChange={(e) => setPicked(e.target.value)}>
              {groups.map((group) => (
                <optgroup key={group} label={group}>
                  {cases
                    .filter((c) => c.group === group)
                    .map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.title}
                        {c.passed === null ? '' : c.passed ? ' (passed)' : ' (failed)'}
                      </option>
                    ))}
                </optgroup>
              ))}
            </select>
          </label>

          <section className="sst-shown">
            <div className="sst-head">
              <h3>{shown.title}</h3>
              <Result test={shown} />
            </div>
            <p>{shown.note}</p>
            {canOperate && (
              <div className="coil-actions">
                <button
                  type="button"
                  className="btn"
                  onClick={() => command(shown, "run", { cases: [shown.id] })}
                  disabled={shownBusy}
                >
                  <RotateCw size={13} />{" "}
                  {shown.passed === null ? "Run" : "Run again"}
                </button>
                {(isSystem(shown) || (shown.passed !== null && !benchBusy)) && (
                  <button
                    type="button"
                    className="btn"
                    onClick={() => command(shown, "play", { case: shown.id })}
                  >
                    <Play size={13} />{" "}
                    {playing === shown.id
                      ? "Play from the start"
                      : "Play in 3D"}
                  </button>
                )}
              </div>
            )}
            {playing === shown.id && <ModuleMap />}
            {shown.check && (
              <ul className="sst-checks">
                {shown.check.map(([ok, text]) => (
                  <li key={text}>
                    {ok ? (
                      <CheckCircle2 size={13} className="ok" />
                    ) : (
                      <XCircle size={13} className="err" />
                    )}{" "}
                    {text}
                  </li>
                ))}
              </ul>
            )}
            {isSystem(shown) ? (
              <SystemCharts
                key={shown.id}
                test={shown}
                signals={system!.signals}
              />
            ) : (
              <Charts
                key={shown.id}
                test={shown}
                onSeek={canOperate && playing === shown.id ? seek : undefined}
              />
            )}
          </section>

          {groups.map((group) => (
            <section key={group}>
              <h3>{group}</h3>
              <ul className="sst-list">
                {cases
                  .filter((c) => c.group === group)
                  .map((c) => (
                    <li key={c.id}>
                      <button
                        type="button"
                        aria-current={c.id === shown.id}
                        onClick={() => setPicked(c.id)}
                      >
                        <span>{c.title}</span>
                        <Result test={c} />
                      </button>
                    </li>
                  ))}
              </ul>
            </section>
          ))}
        </>
      )}
    </aside>
  );
}
