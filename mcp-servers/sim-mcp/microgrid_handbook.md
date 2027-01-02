# Handbook of the AI data center microgrid

For the agent: `microgrid_handbook` returns one section at a time. Sources: `services/sim-bridge/datacenter.py` (live twin) and `docs/DESIGN_BASIS.md` and `docs/SPECIFICATION.md` of PINN_SST_ISOP_improved at commit 1cd6b9a (SST and its test cases). Keep the sections short.

## overview
Three equal power blocks share one 35 kV connection: grid line (grid_line) > surge arresters > disconnector > metering CT/VT (grid_metering) > 35 kV switchgear (hv_incoming, hv_metering, hv_relays). From there each block b (1, 2, 3) is on its own: breaker hv_sst_b > a complete SST (sst_b) with a three-phase 35 kV input > 800 V main breaker dc_main_b > its own 800 V bus > four row feeders > 64 racks and 8 coolant units. Its battery joins the bus through converter ess_dcdc_b and breaker dc_battery_b.
Who belongs to whom: SST 1 feeds rows 1 to 4 and has battery containers ess_1 and ess_2; SST 2 rows 5 to 8, ess_3 and ess_4; SST 3 rows 9 to 12, ess_5 and ess_6. Feeders dc_feeder_1 to 12, racks rack_1_01 to rack_12_16, coolant units cdu_1_a to cdu_12_b follow the row numbers.
There is no tie between the 800 V buses (assumed): when one SST stops, only its own battery helps, and the other two blocks go on untouched.
Balance: grid power = SST output + SST losses. SST output + battery discharge = load. Battery power is positive when it discharges.
Ratings of one block: SST 9.72 MW (72 modules of 135 kW), battery 2.5 MW and 417 kWh, load at full use 8.82 MW (64 racks of 130 kW plus 0.5 MW for pumps, fans and controls). Whole plant: three SSTs 29.16 MW, batteries 7.5 MW and 1250 kWh, 192 racks, load 26.46 MW.
It is a microgrid because each battery can carry its 800 V bus alone (an island) when the grid is lost, with reduced load. There is no generator and no solar plant.

## equipment_35kv
Incoming line: three-phase 35 kV, 60 Hz in the live twin. The simulated grid of the live twin has a short-circuit ratio (SCR, grid strength) of 10, an assumption about the grid: full load lowers the voltage slightly, to about 34.5 kV. It is not a setting of the SST: its controller measures the grid strength while running and adapts to it (topic online_estimation).
Surge arresters: limit lightning and switching over-voltage to earth; they conduct only during a surge.
Disconnector: isolates visibly for maintenance. It must never be opened under load; open the breaker first.
Metering CT/VT: current and voltage transformers that feed meters and relays. Never open a CT secondary in service.
Incoming breaker hv_incoming and SST breakers hv_sst_1 to 3: switch load and fault current. hv_incoming open separates all three SSTs from the grid, hv_sst_b only its own.
Relays hv_relays: in the SST model 81R (fast frequency change), 47 (negative-sequence voltage) and island detection.
Current at full load: about 27 MW / (1.732 x 34.5 kV) = 452 A per phase in the incoming line and 151 A in each SST, near unity power factor.

## sst
The solid-state transformer replaces a 60 Hz transformer and rectifier by power electronics. Input series, output parallel (ISOP): each phase has 24 modules in series on the 35 kV side, and all 72 outputs feed the 800 V bus (+400/-400 V) in parallel. The star point floats. Each of the three SSTs (sst_1, sst_2, sst_3) is complete in itself, with a three-phase 35 kV input and its three phase strings of 24 modules inside one cabinet: tier A on top, B, C below. Each string holds one phase voltage, which takes its 24 modules in series.
One module, 135 kW: an active front end (3-level NPC bridge, 1.7 kV SiC, 5 kHz) makes a 1490 V DC link (two halves of 745 V). Two resonant CLLC converters at 20 kHz with a small medium-frequency transformer (ratio 1.8625) pass the power isolated to 800 V. At fixed ratio the link follows the bus: link = bus x 1.8625.
The front end controls grid current, power factor and total DC energy. Balancing keeps links equal between phases, modules and halves. 23 modules per phase are enough, so one failed module per phase is bypassed and the SST runs on at 9.3 MW. A module also bypasses itself at a link voltage of 1850 V, whatever the controller does.
Losses (live model, from the C model): 15.3 + 1.65 P^2 kW with P in MW: 143 kW at 8.8 MW, efficiency about 98.4 %, best near 3 MW (99 %). The 15 kW are there without load: magnetizing current (180 uH), core and turn-off of the DC-DC stages. The averaged Python model of the test cases counts more switching loss in the front end: 97.5 % at 30 % load, 96.3 % at rated.
Junction temperature (live model): about 46 C at light load and 98 C at 8.8 MW. Thermal current limit of the Python model: 1.2 pu up to 140 C, 1.0 at 146 C, 0.5 at 152 C, zero at 155 C, where a module trips and is bypassed. In the C model the limit falls over the last 10 K below its trip, also at 155 C.
Overload: 1.10 pu current continuous, 1.2 pu for 60 s, hard clamp at 1.5 pu.

## dc_800v
One 800 V DC bus for each SST, three wires (+400 V, 0, -400 V). Stored energy is small (a few kJ), so the bus moves within milliseconds when power does not balance. Normal band 780 to 820 V.
Levels in the SST model: load is cut in stages below 720 V and 700 V; load supplies switch off below 680 V for 10 ms; bridges stop above 880 V and trip at 950 V.
Breakers of each bus: dc_main_b for the SST output, four dc_feeder for its rows, dc_battery_b for its battery. In the SST model they are solid-state breakers with arresters, because DC has no current zero and a short circuit rises by 50 A per microsecond or more: they open within about 0.05 ms at 3 to 3.5 kA. They stay open until reset.
Selectivity: only the breaker in front of the fault should open. A feeder fault costs one row; the others see the bus move to about 780 to 860 V.
A fault on the bus itself opens dc_main_b; the battery then holds or recharges the bus. dc_main_b closes again by itself after the fault: three attempts, then lockout.

## battery
For each SST: two containers, 2.5 MW and 417 kWh together, with a bidirectional DC/DC converter on the 800 V bus (topics converter and bms). The plant has three such batteries. Reserve 20 %, charging stops at 95 %.
While the grid is present: follows the energy management (topic ems), in manual mode battery_mw, which is for all three batteries and is shared equally (positive discharges, negative charges), and helps within milliseconds when the bus leaves 800 V by more than 1 V. Nothing is fed back to the grid in the live twin.
When the grid or its SST is lost: brings its bus back to about 800 V and carries the load that is left, up to about 2.4 MW for each battery.
Time left of one battery = (charge - 20 %) x 417 kWh / power. From 60 %: 167 kWh, 4.2 minutes at 2.4 MW.
Above 1 C: 2.5 MW on 417 kWh is a 6 C rate, so it is a bridge for minutes, not for hours. Operators need a generator or an orderly shutdown of computing for longer outages.
Smoothing the training swings works the battery hard, many partial cycles an hour; its wear is not modelled.

## converter
Battery DC/DC converter ess_dcdc_1 to 3, one for each SST: bidirectional, between the battery (about 680 V) and the 800 V bus. Four power modules of 625 kW side by side, 2.5 MW together. All figures are typical assumptions.
What it does: gives or takes the power that the energy management asks for, answers within milliseconds when the bus leaves 800 V by more than 1 V, and holds the bus alone when grid or SST is lost.
Values: power_kw, voltage_v (bus side), battery_v, loss_kw, temp_c (hottest junction), modules_on (of 4), limit_kw: the power that converter and BMS together still allow. Losses about 10 kW for each module at full power, efficiency about 98.4 %.
Temperature: 35 C coolant plus 6 K for each kW of module loss, about 93 C at full power; it settles in about a minute. Warning at 110 C. From 120 C the converter lowers its own limit, to zero at 145 C.
One module off: the other three go on, limit 1.88 MW. In normal running nothing else changes, but after a grid loss less load is served. Redundancy is lost: act this week.
Poor cooling: more K per kW of loss than 6, visible at partial load before any limit is reached. That ratio is the sign to watch, not the temperature alone.

## bms
Battery management system of the containers ess_1 to ess_6 (two for each SST). One container: 1.25 MW, 208 kWh, six racks side by side, each with 208 LFP cells of 52 Ah in series, about 680 V. All figures are typical assumptions.
Values: soc_pct charge, string_a current of each rack, cell_avg_mv, cell_min_mv, cell_max_mv, worst_cell (the one that stands out), cell_avg_c, cell_max_c, cooling_kw, online, limit_kw, throughput_kwh.
Protection by the BMS: cell voltage 2.50 to 3.65 V, power lowered so that no cell leaves it. Cell temperature: warning at 50 C, power lowered from 55 C, container disconnected at 65 C; it returns when repaired and below 45 C. Cells more than 150 mV apart: warning.
LFP voltage is flat (about 3.27 V at 60 %), so cell voltage says little about charge; compare cells with each other under the same current.
Weak cell or loose joint: its voltage falls behind as the current rises (lowest in discharge, highest in charge) and it gets warm. At rest it cannot be seen: if inspect_components says too little current to judge, a discharge or charge test of a minute answers it. Usual cell 0.5 milliohm.
Lost cooling: all cells warm up slowly and cooling_kw stays small for the temperature. At full power the cells gain about 2 to 3 K per minute.
One container off line: the other goes on, 1.25 MW and 208 kWh. Keep the charge high and repair.
Not in the model: ageing, loss of capacity, balancing of the cells, gas or fire detection, insulation monitoring.

## racks_cooling
192 racks in 12 rows of 16 (rack_1_01 to rack_12_16), four rows for each SST, 130 kW each, fed with 800 V DC.
Training load swings: all racks compute and wait for the network together. In the twin the power falls to 40 % for 0.6 s in every 2 s, with 0.1 s ramps: swings of about 5 MW for each SST, 15 MW for the plant. The SST follows; the bus moves only some volts. load_profile "steady" stops the swings. Shape and depth are assumed.
load_profile "DGX H100" (where its file is present) is the shape of a DGX H100 rack in training from a public load profile generator, not a measurement of these racks: 213 s in steps of 0.1 s, then it repeats. Training phases at 75 to 95 % of the racks' set power with noise, a pause about every 21 s in which the power falls to 10 to 20 %, short peaks to 100 %, and about 18 s idle at 10 % at the end; on average 68 %. It gives the share of power only and is scaled to the 130 kW racks; all racks follow it at the same moment, the hardest case. With the job scheduler on, the rows follow their jobs, not this profile.
Cooling: two coolant distribution units for each row, see topic cdu. Real racks have their own temperature limits.

## cdu
Coolant distribution units cdu_1_a to cdu_12_b: two for each row, a for racks 1 to 8, b for racks 9 to 16. 88 % of the racks' heat goes into the coolant, the rest into the room air. Flow 1000 L/min each, supply 40 C, return about 54 C at full load. Rise = heat / (flow x 3.95 kJ per litre and K). Typical assumptions.
Values: flow_lpm, supply_c, temp_c (return), power_kw (heat), pump_pct (speed, usually 70 %), strainer_kpa (pressure drop over the strainer, clean 30 kPa at full flow).
Clogging strainer: first its pressure drop rises and the pump speeds up while flow and temperatures stay normal. Only when the pump reaches 100 % the flow falls, the return gets warmer and the racks slow down. Pressure drop divided by flow squared shows it early; that is strainer_times_clean in inspect_components.
Pump stopped: flow 0, the return rises fast; the racks slow down at 60 C after about 15 s and switch off at 66 C within a minute. After the repair they return below 50 C.
A higher return at the same power means less flow; a higher supply means trouble on the facility water side. When a row loses power its pumps stop too.
Practise with inject_disturbance: kind "strainer" or "pump".

## operation
Actions, all with set_microgrid_controls unless named otherwise; the person approves each one.
Normal running: all breakers closed, bus 780 to 820 V, each SST below 9.72 MW, batteries 50 to 95 % charged. Keep charge high: it is the only reserve for a grid loss.
Charge: battery_mw negative, for example -1.2. At full rack load only about 0.4 MW is free in each SST, 1.2 MW in all, so lower rack_load_pct to charge faster. Set battery_mw 0 to stop.
Peak shaving: ems_mode limit_grid, or battery_mw positive, lowers the grid power by as much.
Grid lost: the batteries take over at once and each block's load is cut to what its battery can carry. One SST lost (hv_sst_b open): only its four rows are cut. Check the time left with analyze_microgrid, lower rack_load_pct to stretch it, and prepare shutdown before the 20 % reserve.
Grid back (clear_faults): the SST restarts by itself after 5 s, then load returns in steps. Recharge the battery.
Isolate a row: lower its computing load, open its breaker (breakers {"dc_feeder_3": false}). Return: close it again.
After a trip: find the cause first, then clear_faults, then close the breaker. Closing on a fault that is still there is refused.
Black start: with the battery below reserve and no grid the bus is dead; when the grid returns each SST charges its bus first and load follows.
Practise a fault: inject_disturbance with grid_line or a breaker id. Practise a detailed SST fault: run_sst_tests.

## ems
Energy management: decides what the three batteries do while the grid is present. Settings are for the whole plant and are shared equally by the blocks. Set with set_microgrid_controls; it acts within milliseconds by itself, so the agent chooses the mode and watches the result.
manual: the battery gives battery_mw and nothing else.
smooth: the battery supplies the difference between the load and its average of 8 s, so grid and SST see an even power. At full load the swing of 15 MW falls to about 4.5 MW, because the batteries can give only 7.5 MW. Charge is held near reserve_pct. Also lowers the temperature swings of the SST.
limit_grid: keeps grid power below grid_limit_mw (peak shaving) and recharges towards reserve_pct when there is room. With the battery empty the limit is no longer held.
reserve: charges to reserve_pct for an outage and then stands by.
How to choose: outage expected, storm or maintenance on the line: reserve at 90 to 95 %. Utility complains about flicker or swings, or SST wear matters: smooth. Demand charge or a limited connection: limit_grid. Uncertain: reserve 80 %.
How to work: 1 read analyze_microgrid (checks, outlook). 2 state the aim and the trade-off. 3 set one change. 4 wait, read it again and report the measured effect.
A higher reserve means longer running after a grid loss, but less room to charge during smoothing. Prices, weather and forecasts are not available in the twin; ask the person.
All modes stop while the grid is lost: the battery then holds the bus.

## jobs
Job scheduler of the live data center (settings with set_microgrid_controls scheduler, jobs with get_jobs, submit_job, cancel_job). A job takes 1 to 4 rows of one SST and has priority high, normal or low.
off: no scheduler. All rows follow one load profile, and a shortage slows all racks alike. Jobs stand still.
priority: the training swings of an SST's jobs are shifted against each other, jobs start one after the other, and in a shortage the lowest priority pauses first. With four jobs on each SST the grid peak falls from 26.9 to 23.0 MW and the swing from 15.3 MW to almost 0, without battery and without lost computing (test JOBS_STAGGER). It does not help the 800 V bus when the grid fails at full load.
budget: as priority, and each SST's load is held at what its bus survives when the grid fails: battery power plus what the bus capacitors can give in the 3 ms until the racks have cut their power, 6.4 MW with a healthy battery. About 80 % of the computing remains with training jobs and 67 % with steady ones; the high-priority jobs keep full speed, the low ones run at half. It protects the first milliseconds; how long the batteries then last depends on their charge.
Why only the budget helps the bus: full load is 8.8 MW for each SST, the battery gives 2.4 MW, and the capacitors hold about 13 kJ between 800 and 700 V. The missing 6.4 MW use that up in about 2 ms, before the racks can react. No scheduler can react in time; the load must be lower beforehand, or battery or capacitors larger, or the racks faster than 2.5 ms.
Tests with a fault at full load, lowest bus voltage without the scheduler and with budget, limit 700 V: grid loss 676 and 726 V, one SST lost 676 and 726 V, two faults 663 and 726 V, battery module 663 and 726 V (JOBS_GRID_LOSS, JOBS_SST_LOST, JOBS_TWO_FAULTS, JOBS_BATTERY_MODULE).
How to choose: normal days: priority. Storm, maintenance on the line or a weak battery: budget for that time, with reserve 90 to 95 %. Nobody can hold the bus on an SST without battery, so budget does nothing there.
In an outage the high-priority job of each SST goes on at about half speed and the others pause; when the supply returns they start one after the other. off as a job's state means that its racks have no power at all.
Assumed: all training jobs have the same rhythm and keep their phase, racks follow a power cap within milliseconds, a paused rack draws 10 %, a job slows in proportion to the power it lacks (real GPUs lose less). Work lost since the last checkpoint is not counted. A job does not move to another SST.

## signal_processing
analyze_signal with method fft or wavelet.
FFT answers "which frequencies": use a part without a disturbance, at least 5 grid periods (100 ms at 50 Hz) for harmonics. Resolution is 1 / length. Limits: 1000 Hz in test cases, 5 Hz live. Switching at 5 kHz and 20 kHz cannot be seen; the averaged model does not contain it.
Typical findings: 50 Hz in va, ia: the grid. 5th and 7th (250, 350 Hz): grid harmonics, case H03. 2nd harmonic (100 Hz) in link voltages (vdc1, la, lb, lc): normal single-phase power pulsation; in P, vbus: unbalanced grid voltage. 300 Hz in P or vbus: 5th and 7th harmonics of the grid. 0.5 Hz live: training swings every 2 s and their multiples. 1 to 20 Hz in P: slow control, weak grid.
THD of the grid current: 3 % is the design limit at rated load; at low current a high percentage can be harmless.
Wavelet answers "when": it dates faults and short oscillations. sudden_changes gives the moment of steps within 0.5 ms. Compare the order in different signals to find what came first: the cause comes before the effect.
detect_faults asks a neural network that sees the last 20 ms of measured signals of a test case, and six balances calculated from physics. It was trained on simulated runs of this SST only and knows 11 kinds of fault; anything else gets the nearest name. It cannot see one bypassed module of 72 in the signals; that comes from the SST's own count. It is a second opinion: check it against the events. It does not watch the live data center, which has no 50 Hz waveforms.

## tuning
Controller gains as multiples of the design, found with search_sst_tuning. SST controller (converter sst):
energy_p, energy_i: energy loop (25 Hz), holds link and bus voltage. Higher: smaller bus dip, more grid current and risk of swings on a weak grid.
feedforward: how fast the grid current follows the load (100 Hz; 40 Hz on a weak grid). Too slow lets the links sag; too fast makes a weak grid swing.
bus_trim: slow correction of the bus voltage (about 1 Hz). Too high meets the energy loop and oscillates near 14 Hz.
current_p: inner current loop (500 Hz). Lower is sluggish; higher loses margin to the delays.
DC/DC converter of the battery (converter dcdc), a dual active bridge that holds the 800 V bus together with the SST:
droop: how far the bus may fall at rated current (40.6 V). Lower: stiffer bus, but the battery takes more of every load change and overshoots more after a grid loss.
response_time: how fast the battery current follows the droop (1 ms). Shorter: smaller dips; too short meets the delays of the inner current loop.
restoration: integral gain (25 per second) in the SST controller, tuned together with the droop: how quickly the SST brings the bus back to 800 V and takes the load over from the battery. Higher: less dip, much more overshoot on a weak grid. With the grid lost it does not act. In the C code the battery converter then has an integral part of its own (ki_rest in dab_controller.c) that brings the bus back to 800 V within a second, as in the live twin; the averaged Python model of the test cases has none, so there the bus stays about 8 V low.
Its test: load steps, then loss of the grid with the battery alone on the bus. Its inner current loop (2 kHz), neutral-point balance and modulation exist in the C code but not in this model: they cannot be tuned here; look them up with search_sst_library and say so. The DC/DC stages inside the SST modules (CLLC) run at resonance without a voltage loop, so there is no gain to tune in normal operation.
PLL (converter pll), which synchronises the SST with the grid and decides most of the margin on a weak grid:
pll_speed: bandwidth (25 Hz on a strong grid, lowered with the measured grid strength), at the same damping. pll_damping: proportional gain at the same integral gain (damping ratio 0.707 in the design).
Its search sweeps the 35 kV connection at a short-circuit ratio of 2.5 with three SSTs at 95 % load, and compares the closest approach to -1, gain margin and phase margin; then it checks ratios 4 and 10. Sags, phase jumps and frequency changes are not part of it: run the SST test cases too.
With engine 1bc5adc, whose control loops are still the present ones (gain margin, distance to -1 at ratio 2.5): design 2.7 dB, 0.21; damping 1.5 times: 3.6 dB, 0.22. The 42 cases have not been run again with other PLL gains on this engine.
Earlier, with engine f2dd5cc (gain margin, distance to -1 at ratio 2.5): design 3.2 dB, 0.22; damping 1.5 times: 3.9 dB, 0.22, all 42 cases pass; 2 times: 4.7 dB, 0.26, but the case BATTERY_SHORT then sheds load; 4 times: 5.0 dB, 0.36, and after the sag to 60 % the bus falls to 672 V instead of 714 V. Other speeds do not help, faster ones hurt. At ratio 2.0 and 95 % load it swings at 2 Hz with either setting. So the PLL alone does not cure the weak grid; 1.5 times is the most that does no harm.
Rules: change only what the aim needs. Judge on the strong AND the weak grid, and on reactor and capacitor tolerances. A proposal is not a release: all SST test cases must still pass, then the responsible engineer decides.
The search changes nothing in the twin. The live data center has its own simple bus control without these gains; the battery settings (topic ems) can be optimised live with compare_ems_options.
Parameter estimation with estimate_parameters: a grid that got weaker, an inductance or a loss curve that moved away from the design, are reasons to tune again or to inspect.

## maintenance
No service history, spare parts list or maker's manuals are available. Intervals below are usual practice, not the makers' instructions; say so.
SST modules (72 in each of sst_1, sst_2, sst_3): a bypassed module: replace at the next stop; each phase can go on with one module fewer. Two bypassed in one phase: replace this week. Hot junctions at normal load: check coolant flow, pump, cold plates, filters.
Link capacitors: check capacitance; below 95 % of the start value is the usual end of life of film capacitors.
Breakers (hv_incoming, hv_sst_*, dc_*): after a trip on a short circuit inspect contacts and the surge absorbers before closing. Solid-state DC breakers: check leakage and cooling.
CDU (cdu_1_a to cdu_12_b): pump failure: act now, racks slow down after about 15 s and switch off within a minute. Strainer above 1.5 times the clean pressure drop: change over and clean it this week; above 3 times: now. Check coolant quality every 3 months.
Battery converters (ess_dcdc_1 to 3): one power module off: this week, as an outage would find less battery power. More than 8 K per kW: check coolant flow, filter and cold plates.
Battery containers and BMS (ess_1 to ess_6): weak cell: keep the power low, measure it at rest and under load, check the busbar joint and its torque, replace the cell module. Cooling lost: now. Check capacity against 208 kWh for each container every 6 months, cell voltage spread monthly. Work on battery strings is work on live parts: they cannot be switched off inside.
35 kV equipment: thermography yearly, relay tests every 2 to 4 years, arrester leakage current yearly.
Earth fault alarm: find it soon; the plant goes on, but a second fault on the other pole is a short circuit.
Safety: isolate, lock, test for no voltage, earth, and wait for the link capacitors to discharge, before any work. Only qualified staff.
Priority: now = safety, or load is lost. this week = redundancy is lost. next stop = wear or a trend.

## protection
SST protection in the test cases (PRT numbers):
PRT-01 link over-voltage in a module; PRT-02 unequal half-links; PRT-03 short circuit on the 800 V side, opens the main breaker (on the bus itself, between the breakers, the battery breaker opens too and stays open until it is reset); PRT-05 insulation to earth below 10 kohm, alarm only; PRT-11 grid protection: 81R fast frequency change (signals only, it must ride through) and 47 negative-sequence voltage; PRT-12 island detection by a small frequency shift.
Sag ride-through: during a grid sag the SST stays connected, gives reactive current, and sheds only the load it cannot carry. After a 150 ms sag to 20 % the load returns in steps of 5 %.
Load shedding: load is held to 95 % of what SST and battery can supply, in 5 % steps, never below 20 %. It returns after 0.1 s of enough supply.
Modes: Grid connected, Ride-through, DC island, Self start, Resynchronising, Grid forming, Black start, Precharge, Shutting down, Blocked.
In the live twin, protection is simple: a fault trips its breaker, and supply shortage sheds load.

## diagnosis
Work from evidence: first whether one SST or all three are affected (sst 1, 2, 3 in analyze_microgrid); the blocks are equal, so the other two show what is normal. Then what changed first, which breaker opened, what the bus did, and whether the load or the supply changed.
Bus low and load reduced, SST at 0: the grid or a 35 kV breaker is lost. Look at grid_line and hv_incoming when all three SSTs are at 0, at hv_sst_b when it is one.
Bus low, SST at its rating: overload. Lower rack load or use the battery.
Bus at 0: no source left. Grid lost and battery open or at reserve.
Bus dips for 1 to 2 ms then a feeder is at 0: short circuit on that row; its breaker cleared it.
Bus collapses to some 100 V, its main breaker opens: short circuit on the bus itself. At full load the battery cannot carry the load in the 2 ms until it is shed.
Bus rises above 820 V: load dropped suddenly (feeder opened, supplies switched off) or the grid came back after a sag.
Regular swing of load and grid power with a steady period: training, not a fault. No fixed period: look at the events.
Links of one phase apart from the others: unbalanced grid voltage (negative sequence). One module at a different voltage or bypassed: a module fault.
Half-links apart: balancing or a capacitor in that module. Poles apart with an insulation alarm: earth fault on one pole.
Battery gives less than asked for: converter module off or hot, or the BMS limits it: inspect_components dcdc and bms.
Return of one CDU warmer than the others at the same load: inspect_components cdu.
Junction hot at normal load: cooling (coolant flow or temperature). Hot with high current: overload or low grid voltage, which needs more current for the same power.
Grid voltage falls with load more than usual: weak grid (low SCR). Slow swings of power below SCR 2 to 3 are control on a weak grid. The SST model takes a grid as weak when it swings or is measured below SCR 2: it then follows the grid angle more slowly, holds the voltage with reactive current and limits active current while the voltage is low.
Efficiency below about 97 % at 30 to 90 % load: check for circulating power or a hot, ageing module.

## fault_detectors
Two small neural networks look for faults beside the fixed rules. Both learned from simulated runs only.
1. Detector of the live data center (network plant): looks every 5 s at the last 2 minutes of what each machine measures. Faults it knows: SST cooled badly; battery converter: a power module stopped, cooled badly; battery container: weak cell, lost cooling; coolant unit: pump stopped, strainer clogging. An idle battery or converter shows no fault. It does not know: grid faults, breakers, short circuits (alarms name those), faults inside the converter's switching (not in the model).
2. Detector of the SST test cases (network sst_cases): looks at the last 20 ms: sag, unbalance, harmonics, weak grid, moving frequency, grid lost, earth fault, short circuit on bus, feeder or battery, battery lost. Use detect_faults.
Scores on 50 new runs (600 machines): the live network named 217 of 219 faults with 1 to 3 false alarms, the fixed rules 218 with 66, as they are not made for sensor noise. The network in use, a new one and the fixed rules are scored on the same virtual plants that the network never learned from: named right, false alarms. More named and not more false alarms is better. If they differ live, trust a finding of inspect_components with its measured value, and say that the network disagrees.
Training with train_fault_detector: existing runs are enough normally; new runs only after the simulation model changed. A new network is a candidate. A person puts it into use, or goes back, in the Studio under Fault Detector; the agent cannot. Scores hold for the simulation, not for a real plant.

## prognosis
What can be forecast now, with analyze_microgrid: minutes to battery reserve or full, load served and minutes if the grid were lost now, spare SST power, and whether junction or coolant temperature is still rising.
A change per minute near 0 means the temperature has settled. Do not extend a trend of seconds into hours.
What the SST control itself estimates in the test cases: grid strength (within 7 %), reactor inductance, link capacitance (alarm signs: capacitance falling below 0.8 of rated), transformer resistance (alarm at a 60 K equivalent rise) and tank resonance (alarm at 2.5 % drift). The case "Aged plant" (PLANT_DRIFT) shows them: estimate_parameters with that case; how they work is in the topic online_estimation. They measure the present state of the parts; estimate_wear is something else, a calculation of this twin about life used up.
Wear to watch in a real SST: link capacitors (capacitance down, resistance up), SiC switches (on-resistance and junction rise at the same load), resonant capacitors (resonance drift), fans, pumps and filters (flow down, return temperature up), battery (capacity down, resistance up), breaker operations.
Lifing with estimate_wear: SiC modules wear by junction temperature swings (bond wires and solder; roughly, halving the swing gives 20 times the cycles) and by a high mean temperature. Film capacitors halve their life for 10 C more in the hot spot, and a lower voltage helps by the 7th to 9th power.
It compares ways of operating with published typical curves. Real curves of the parts, humidity, and the history of the plant are missing, so never give a failure date. Training swings every 2 s are about 43,000 cycles a day: that is why smoothing or steadier computing matters.
No neural network forecasts life here; the trained one only names faults in the test cases (detect_faults, topic signal_processing).

## test_cases
The System Tests tab of the Studio has four parts. SST: the 42 cases of the SST dashboard. Battery converter: 6 electrical cases (DCDC_..., same SST model, milliseconds: support in load steps, reversal, grid loss, power limit, converter lost) and 4 over minutes (BATTERY_...: module fault, cooling fault, weak cell, charging). Whole data center: 13 cases (PLANT_...: training load, load steps, grid loss, long outage, one SST lost, battery lost, row lost, coolant pump, strainer, grid limit, even grid power, two faults). Job scheduler: 5 cases (JOBS_...: shifted training swings, and four of the faults again with its power budget).
PLANT_, BATTERY_ and JOBS_ cases: list_system_tests, run_system_tests, play_system_test. They run on a copy of the live data center's model, so the live one is not disturbed until one is played. All others: the sst_tests tools.
What converter tests leave out: the switching and the fast inner current loop, which are not in the model.
42 recorded cases of the SST dashboard: normal operation, load changes, system tests H01 to H12, grid strength, protection tests PRT, and added cases for the 35 kV model. They last 0.3 to 2.5 s and are played at 1/50 of real speed.
They use the dashboard's averaged model: 35 kV, 50 Hz, 9.315 MW (23 of 24 modules per phase needed). The live twin has three SSTs of 9.72 MW at 60 Hz.
A test case is played on SST 1 in the 3D view; the other two SSTs stand still meanwhile and the live values wait.
Steps: list_sst_tests for ids and results; run_sst_tests to compute again, or play_sst_test to show a recorded one; wait_for_sst_tests; analyze_sst_test for events and extremes; compare_sst_tests for the worst case over all. stop_sst_tests returns to the live values.
Passed means that every check of the case was within its allowed range; the checks give measured values and limits.
Signals: vbus bus, vpos and vneg poles, vp and vn positive and negative sequence voltage, ipk grid current, P Q grid power, Pload, Pbat, served load allowed in percent, lmax lmin highest and lowest link, la lb lc links by phase, spread, tj junction, tmft transformer, i_flt fault current, mov arrester energy, act modules in service, f frequency, scr estimated and scr_true simulated grid strength, soc.

## control_code
Settings: src/pinn_sst/sst_params.py is the one place for the ratings, controller gains, limits, delays and protection levels of the SST and of the battery's DC/DC converter. It is a tree: sys (ratings), grid, hw.pebb (module), bus (800 V bus, load shedding, battery and its DC/DC converter), ctl.ctl01 ... (one branch for each control loop CTL-01 ...), ctl.pll, ctl.est (estimators), prot (protection). Its numbers are first those of a 13.8 kV machine; sst_build_params("cfg_35kV") in the same file then scales them and designs the loops, so the value in use can differ from the one written. Find a setting with search_sst_library, source settings: it gives both; report the value in use and its line. Two things are not in this file: the gain that restores the bus voltage (Ki_sec in sst_ctrl.py) and the converter's inner current loop (in components.py). The C controller has its own copy of the settings in src/c; trace_in_code shows it. Say so when the two differ.
How to look up specifications and control code: search_sst_library, read_sst_library, trace_in_code.
Two machines, never mix them. this_sst and code: the 35 kV star SST with 72 modules of 135 kW, as in this data center and its test cases. spec_pack: full specifications of a 13.8 kV delta SST with 49 kW cells. Its principles and the meaning of the CTL and PRT numbers carry over; its ratings, gains and limits do not. Say from which machine a number comes.
Two versions of the controller for the 35 kV SST: Python (src/pinn_sst/controllers/sst_ctrl.py), which runs the 42 test cases, and C (src/c/sst_controller.c with sst_grid_functions.c and sst_param_est.c) for PSCAD and the DSP. They are close, not equal; the section review 6 compares them with the specification function by function.
The live data center runs neither: it has a simple model of its own. A statement about the code explains a test case, not directly the live values.
Structure in C: sst_controller_step runs every 10 microseconds: sequence filter and PLL, measured values and trips, mode machine, DC energy loop, balancing, current loop, modulation. Settings are in sst_controller_load_defaults and include/sst_controller.h.
How to diagnose code: 1 state the symptom with times from analyze_sst_test. 2 search the function that acts there and read it. 3 trace_in_code each signal and limit in the condition that decided: who sets it, in which order, which unit, which rate. 4 compare with the requirement in the specification. 5 look for the usual faults: wrong sign, per unit against volts, integrator without limit or reset, filter state kept over a mode change, delay between measurement and action, hysteresis missing, peak against RMS, a latch that is never cleared. 6 review lists faults found before and points that are open.
Report: file and line, what the code does, what it should do and where that is written, how the symptom follows, how to prove it (which test case, which signal), and a suggested change. The code cannot be changed or run from here: an engineer does that in the SST project.

## control_theory
Equations of the 35 kV SST's controller, as the Python code of the test cases has them (controllers/components.py, sst_ctrl.py; design values in the section design_basis current-loop). The live data center uses a simpler model. The C controller has the same structure with other gains: look those up.
Order from fast to slow: current loop CTL-01 (20 kHz), PLL CTL-10, energy loop CTL-02, balancing CTL-03/04/05, bus trim CTL-07. Each outer loop is slower than the one inside it.
Series input: each phase has $N=24$ modules in series, so one module sees about $V_{ph}/N$ and carries the whole phase current. Parallel output: the module currents add up on the 800 V bus. The DC-DC stage works at a fixed ratio $n=1.8625$: $V_{link}\approx n\,V_{bus}$.
Plant of the current loop, per axis of the stationary frame $\alpha\beta$: $$L_s\frac{di}{dt}=v_{grid}-v_{conv}-R_s i,\qquad G(s)=\frac{1}{L_s s+R_s}$$ $L_s$ string reactor (H), $R_s$ its resistance (ohm).
Current loop, proportional-resonant (PR), not PI: $$C(s)=K_p+\frac{2K_i s}{s^2+\omega_1^2}+\sum_{h=5,7}\frac{2K_{r,h}\,\omega_c\,(s\cos\varphi_h-h\omega_1\sin\varphi_h)}{s^2+2\omega_c s+(h\omega_1)^2}$$ $\omega_1$ grid frequency in rad/s; $\omega_c=2\pi\cdot 1$ rad/s is the width of the harmonic resonators, not their frequency; $\varphi_h$ phase lead that makes up for the delay. The gain is unlimited at $\omega_1$, so a sinusoidal reference is followed without error and no dq frame is needed.
Voltage reference: $v_{conv}=v_{ff}-C(s)\,(i_{ref}-i)$, where $v_{ff}$ is the measured grid voltage fed forward. Open loop: $L(s)=C(s)\,G(s)\,e^{-sT_d}$ with the delay $T_d\approx 250$ microseconds. Design: $K_p=2\pi\cdot 500\,\mathrm{Hz}\cdot L_s=55$ V/A, $K_i=2\pi\cdot 20\,\mathrm{Hz}\cdot K_p=6909$ V/(A s).
PLL: the grid angle follows $$\theta=\int\Big(\omega_0+K_p^{pll}v_q+K_i^{pll}\!\int v_q\,dt\Big)dt$$ $v_q$ q-component of the positive sequence, separated from the negative one (DDSRF); bandwidth 25 Hz on a strong grid and less on a weak one, following the measured SCR (topic online_estimation), 5 Hz during ride-through so that a disturbed voltage does not pull the angle away.
Energy loop: regulates the energy of all links, $$E=\sum_{k}\tfrac12 C_{half}\,(V_{PO,k}^2+V_{ON,k}^2)$$ A PI controller turns the energy error into active grid current, with a notch at $2\omega_1$ because single-phase power pulsates there; design bandwidth 25 Hz. The load current is fed forward. Bus droop: $V_{bus}^*=V_{nom}-R_d I_{tot}+\Delta V_{trim}$.
Load shedding: allowed part of the load $$k=\min\Big(k_{uv},\;\Delta k\Big\lfloor\frac{1}{\Delta k}\cdot\frac{0.95\,(P_{grid,max}+P_{bat,max})}{P_{demand}}\Big\rfloor\Big),\qquad k\ge 0.2,\ \Delta k=0.05$$ $P_{grid,max}$ falls with the grid voltage because the current is limited: $P_{grid,max}\approx\tfrac32\hat V\hat I_{max}$. $k_{uv}$ is a backstop that acts on a low bus. Below 720 V the supply term is reduced further so that the bus can recover.
Bus voltage: $$C_{eq}V_{bus}\frac{dV_{bus}}{dt}=P_{SST}+P_{bat}-P_{load}$$ With so little stored energy the bus moves within milliseconds; that is why feedforward and fast shedding matter.

## online_estimation
The controller of the SST, Python and C alike, measures the grid and its own parts while it runs. None of these values is fixed in the design. Code: controllers/param_est.py and class SCREstimatorBlock in sst_ctrl.py; in C sst_grid_functions.c (sst_estimator_step) and sst_param_est.c.
Grid impedance, CTL-27. In quiet grid-following operation the SST adds a small reactive current of 3 % in the pattern + - - +, two grid cycles each, 0.16 s together at 50 Hz. From the answer of the voltage: $$Z_g=-\frac{\Delta V}{\Delta I},\qquad SCR=\frac{Z_{base}}{|Z_g|}$$ $Z_g$ grid impedance (ohm), $Z_{base}=131.5$ ohm. A value counts when three readings agree within about 15 %; then the next measurement follows after 10 s. Accuracy 3 to 7 % from SCR 3 to 20. X/R is measured too, but roughly, and only shown.
Before the first accepted value: declared SCR 5. Python sets its gains for 3 at most until then, and again after each ride-through. C uses the declared value, and the gains for SCR 2 when the voltage stays low.
What follows the measured SCR, by table, linear between the rows and constant beyond its ends:

| SCR | PLL bandwidth (Hz) | Energy loop gain | Fastest change of active current (pu/s) |
|---|---|---|---|
| 2 or less | 8 | 0.75 | 52 |
| 3 | 12 | 0.85 | 75 |
| 5 | 18 | 0.95 | 117 |
| 10 | 25 | 1 | 199 |
| 20 or more | 25 | 1 | 200 |

In sst_params.py the SCR column is P_cap_SCR_bp, the others f_pll_SCR_tab, K_eff_SCR_tab and a formula; in C SST_SCHED_SCR, SST_SCHED_PLL (parts of 25 Hz), SST_SCHED_ENERGY. Below SCR 2.5 grid-forming operation is advised, until above 3.5. The gain of the inner current loop does not follow the SCR: it is designed for the stiff grid, its worst case.
Reactor inductance: slope of voltage against current change. Sets the current loop gain, factor 0.7 to 1.3, at most 1 while the grid is weak or not measured. It includes a share of the grid, so it reads 6 to 16 % high with real sensors and more on a weak grid.
Link capacitance: energy against power during load changes. Sets the energy loop gain, factor 0.7 to 1.3. Also measured for each module at pre-charge. Falling capacitance is the sign of an ageing capacitor.
Transformer resistance, two tanks in each of the 72 modules: gives the winding temperature; alarm when it is 60 K above the heat balance (ageing or poor cooling).
Resonance of each tank: the switching frequency follows it within 15 %; alarm at 2.5 % drift (ageing resonant capacitor).
All but the grid measurement need a changing load; at constant load they keep the last value. The gains move by at most 0.5 per second with reactor and capacitance.
How the SCR estimation is doing: estimate_parameters without a case lists every recorded case with a completed measurement, beside the simulated grid. A case shorter than about 0.8 s has none; the 5 it shows is the declared start value.
To see them: estimate_parameters with a case. Z_EST_DOUBLET (SCR 5, 2.5, 2), WEAK_GRID_SCR and GRID_SCR3 for the grid, PLANT_DRIFT for ageing. Signals: scr measured, scr_true simulated, probes count, k_pll, k_l, k_c gain factors, L and C part of design, al_r and al_f number of alarms, al_scr measured strength far from the declared one.
The live data center is a simple model without these estimators: its grid has SCR 10, assumed. Never conclude from that, or from scr 10 in a stability sweep, that the SST's design has a fixed SCR.

## stability
Question: do grid and SSTs, each stable alone, stay stable together? The SST regulates fast, so it looks like a constant power load with negative resistance at low frequency; with a high grid impedance this can swing.
Method: small voltages at 90 frequencies are added to the grid voltage of the full SST model, in two independent directions. Recorders at the 35 kV connection take voltage and current; a run without injection is subtracted. In the dq frame, which turns with the grid, $$Y_{dq}(j\omega)=\begin{bmatrix}i_1 & i_2\end{bmatrix}\begin{bmatrix}v_1 & v_2\end{bmatrix}^{-1}$$ is the 2 x 2 admittance of the SST (S), from the two injections 1 and 2. $Z_g=R_g+(j\omega\pm j\omega_1)L_g$ is the grid impedance (ohm).
Loop: $$L(j\omega)=Z_g(j\omega)\,Y_{dq}(j\omega)$$ Generalised Nyquist criterion: stable when the curves of both eigenvalues of $L$ do not go round $-1$.
Angles of impedances: 360 degrees more or less is the same direction, so the plot draws them continuously and they may go below -180. Positive resistance is within 90 degrees of 0 (or -360); around 180 (or -180) the SST acts as a negative resistance, which at low frequency is normal on the d axis, because it takes constant power. On the q axis the size peaks near 14 Hz and the angle turns fast there; the synchronisation with the grid (PLL, natural frequency about 12 Hz) is the likely cause.
Gain margin: how many dB the loop may grow until a curve reaches $-1$; here it grows with the grid impedance, so a gain margin of $G$ dB means instability near $SCR/10^{G/20}$. Phase margin: angle left where an eigenvalue has size 1 (0 dB). When the loop stays below size 1 at every frequency there is no such place: the phase margin is unlimited, the best case, as usual on the 800 V bus. Say that, never "not available". Usual targets: at least 6 dB and 30 degrees. Closest distance to $-1$: above 0.5 is comfortable.
Middlebrook's criterion: $|Z_{source}|\,|Y_{load}|<1/2$ at every frequency. It is enough for stability but not necessary. At the 35 kV connection of a converter it is usually not met at high frequency, where both sides are inductive and harmless; then the Nyquist curves decide. Not met is therefore not the same as unstable.
800 V bus: $L=Z_{bus}/Z_{rack}$ with the output impedance of SST and battery and the input impedance of the rack supplies, at low frequency $-V^2/P$ (about -72 milliohm per SST at 95 % load). Here the classical Middlebrook criterion fits.
Which frequency means what: 2 to 30 Hz energy loop, PLL and grid strength; 250 and 350 Hz in the phases (near 300 Hz in dq) the resonant controllers; 500 Hz to 2 kHz current loop, its delay and the active damping; above that only the reactors and the damping branch.
Checked against time simulation: with the gains of an unmeasured grid the sweep at SCR 10 expects instability below SCR 1.7 near 13 Hz; in the time simulation the swing dies out at SCR 1.8 and stays at SCR 1.5, at 15 to 18 Hz (engine f2dd5cc; the sweeps with 1bc5adc expect 1.8).
More margin: stronger grid or fewer SSTs on it, battery support that lowers the grid power, slower energy loop and PLL on a weak grid. After a change of gains sweep again and run the SST test cases too.
Damping branch: 0.5 uF and 100 ohm in series per phase at the 35 kV connection of each SST, star point not earthed (since engine 1bcdafe). It keeps the current loop stable with any cable length, costs about 3 kW and gives 192 kvar at 50 Hz. The recorders at the connection see SST and branch together.
Limits: small-signal, averaged 50 Hz model, all SSTs equal, grid without cable capacitance or other plants, whose resonances would show as extra peaks of $Z_g$.

## limits_of_model
Live twin: a simple model fitted to the SST's C model. Assumed, not from a real site: layout, 130 kW per rack, 0.5 MW auxiliaries, the shape of the swings, the simulated grid's strength of 10 (the live model has no estimator, the SST's controller has one), coolant flow and temperatures, 5 s restart, alarm limits, no tie between the 800 V buses, and all figures of battery converter, BMS and CDU.
Not in the live twin: differences between modules, transformer temperature, harmonics, reactive power, wear of the battery.
SST design data that must be confirmed by a real design: cooling figures (0.025 K/W junction to case), feeder ratings and breaker settings, losses.
Known weak points found in the SST study: at full load the bus collapses in a bus short circuit because 2 ms of shedding delay is too long for a 2.5 MW battery; on weak grids (SCR 3 to 5) opening at full load can lift links above 1750 V. The own bypass of the modules is therefore set to 1850 V; switches and capacitors must be rated for that.
Nothing here is a protection setting or work instruction for a real installation.
