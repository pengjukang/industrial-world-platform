# Handbook of the AI data center microgrid

For the agent: `microgrid_handbook` returns one section at a time. Sources: `services/sim-bridge/datacenter.py` (live twin) and `docs/DESIGN_BASIS.md` and `docs/SPECIFICATION.md` of PINN_SST_ISOP_improved at commit f2dd5cc (SST and its test cases). Keep the sections short.

## overview
Power path: 35 kV grid line (grid_line) > surge arresters > disconnector > metering CT/VT (grid_metering) > 35 kV switchgear (hv_incoming, hv_metering, hv_sst, hv_relays) > SST, phases sst_a, sst_b, sst_c > 800 V main breaker (dc_main) > 800 V bus > four row feeders (dc_feeder_1 to 4) > 64 racks and 8 coolant units. The battery (ess_1, ess_2) joins the 800 V bus through its DC/DC converter (ess_dcdc) and breaker (dc_battery).
Balance: grid power = SST output + SST losses. SST output + battery discharge = load. Battery power is positive when it discharges.
Ratings: SST 9.72 MW (72 modules of 135 kW). Battery 2.5 MW, 417 kWh. Load at full use 8.82 MW: 64 racks of 130 kW (8.32 MW) plus 0.5 MW for pumps, fans and controls.
It is a microgrid because the battery can carry the 800 V bus alone (an island) when the grid is lost, with reduced load. There is no generator and no solar plant.

## equipment_35kv
Incoming line: three-phase 35 kV, 60 Hz in the live twin. Short-circuit ratio (SCR, grid strength) 10 is assumed: full load lowers the voltage slightly, to about 34.5 kV.
Surge arresters: limit lightning and switching over-voltage to earth; they conduct only during a surge.
Disconnector: isolates visibly for maintenance. It must never be opened under load; open the breaker first.
Metering CT/VT: current and voltage transformers that feed meters and relays. Never open a CT secondary in service.
Incoming breaker hv_incoming and SST breaker hv_sst: switch load and fault current. Either one open separates the SST from the grid.
Relays hv_relays: in the SST model 81R (fast frequency change), 47 (negative-sequence voltage) and island detection.
Current at full load: about 9 MW / (1.732 x 34.5 kV) = 151 A per phase, near unity power factor.

## sst
The solid-state transformer replaces a 60 Hz transformer and rectifier by power electronics. Input series, output parallel (ISOP): each phase has 24 modules in series on the 35 kV side, and all 72 outputs feed the 800 V bus (+400/-400 V) in parallel. The star point floats. It is ONE SST with a three-phase 35 kV input: sst_a, sst_b and sst_c are the strings of its three phases, not three SSTs. Each string holds one phase voltage, which takes its 24 modules in series.
One module, 135 kW: an active front end (3-level NPC bridge, 1.7 kV SiC, 5 kHz) makes a 1490 V DC link (two halves of 745 V). Two resonant CLLC converters at 20 kHz with a small medium-frequency transformer (ratio 1.8625) pass the power isolated to 800 V. At fixed ratio the link follows the bus: link = bus x 1.8625.
The front end controls grid current, power factor and total DC energy. Balancing keeps links equal between phases, modules and halves. 23 modules per phase are enough, so one failed module per phase is bypassed and the SST runs on at 9.3 MW. A module also bypasses itself at a link voltage of 1850 V, whatever the controller does.
Losses (live model): 1.77 P^2 + 9.25 P kW with P in MW: 219 kW at 8.8 MW, efficiency about 97.6 %, best near 30 to 60 % load in the design model.
Junction temperature (live model): about 62 C at light load and 116 C at 8.8 MW. The SST model starts to limit power at 140 C; the C model trips at 150 C.
Overload: 1.10 pu current continuous, 1.2 pu for 60 s, hard clamp at 1.5 pu.

## dc_800v
800 V DC bus, three wires (+400 V, 0, -400 V). Stored energy is small (a few kJ), so the bus moves within milliseconds when power does not balance. Normal band 780 to 820 V.
Levels in the SST model: load is cut in stages below 720 V and 700 V; load supplies switch off below 680 V for 10 ms; bridges stop above 880 V and trip at 950 V.
Breakers: dc_main for the SST output, dc_feeder_1 to 4 for the rows, dc_battery for the battery. In the SST model they are solid-state breakers with arresters, because DC has no current zero and a short circuit rises by 50 A per microsecond or more: they open within about 0.05 ms at 3 to 3.5 kA. They stay open until reset.
Selectivity: only the breaker in front of the fault should open. A feeder fault costs one row; the others see the bus move to about 780 to 860 V.
A fault on the bus itself opens dc_main; the battery then holds or recharges the bus. dc_main closes again by itself after the fault: three attempts, then lockout.

## battery
Two containers, 2.5 MW and 417 kWh together, with a bidirectional DC/DC converter on the 800 V bus. Reserve 20 %, charging stops at 95 %.
While the grid is present: follows the energy management (topic ems), in manual mode battery_mw (positive discharges, negative charges) and helps within milliseconds when the bus leaves 800 V by more than 1 V. Nothing is fed back to the grid in the live twin.
When the grid or SST is lost: holds the bus at about 793 V and carries the load that is left, up to about 2.4 MW.
Time left = (charge - 20 %) x 417 kWh / power. From 60 %: 167 kWh, 4.2 minutes at 2.4 MW.
Above 1 C: 2.5 MW on 417 kWh is a 6 C rate, so it is a bridge for minutes, not for hours. Operators need a generator or an orderly shutdown of computing for longer outages.
Smoothing the training swings works the battery hard, many partial cycles an hour; its wear is not modelled.

## racks_cooling
64 racks in 4 rows of 16 (rack_1_01 to rack_4_16), 130 kW each, fed with 800 V DC.
Training load swings: all racks compute and wait for the network together. In the twin the power falls to 40 % for 0.6 s in every 2 s, with 0.1 s ramps: swings of about 5 MW. The SST follows; the bus moves only some volts. load_profile "steady" stops the swings. Shape and depth are assumed.
Cooling: two coolant distribution units per row (cdu_1_a serves racks 1 to 8, cdu_1_b racks 9 to 16). 88 % of the heat goes into the coolant, the rest into the room air. Supply 40 C, 1000 L/min each; the return is about 54 C at full load. Rise = heat / (flow x 3.95 kJ per litre and K).
A higher return at the same power means less flow (pump, filter, air in the loop); a higher supply means trouble on the facility water side. When a row loses power its pumps stop too. Pump failure (inject_disturbance on a cdu): the racks it serves slow down at a coolant temperature of 60 C after about 15 s and switch off at 66 C, within a minute; after the repair they return below 50 C. Real racks have their own limits.

## operation
Actions, all with set_microgrid_controls unless named otherwise; the person approves each one.
Normal running: all breakers closed, bus 780 to 820 V, SST below 9.72 MW, battery 50 to 95 % charged. Keep charge high: it is the only reserve for a grid loss.
Charge: battery_mw negative, for example -0.4. At full rack load only about 0.4 MW is free in the SST, so lower rack_load_pct to charge faster. Set battery_mw 0 to stop.
Peak shaving: ems_mode limit_grid, or battery_mw positive, lowers the grid power by as much.
Grid lost: the battery takes over at once and load is cut to what it can carry. Check the time left with analyze_microgrid, lower rack_load_pct to stretch it, and prepare shutdown before the 20 % reserve.
Grid back (clear_faults): the SST restarts by itself after 5 s, then load returns in steps. Recharge the battery.
Isolate a row: lower its computing load, open its breaker (breakers {"dc_feeder_3": false}). Return: close it again.
After a trip: find the cause first, then clear_faults, then close the breaker. Closing on a fault that is still there is refused.
Black start: with the battery below reserve and no grid the bus is dead; when the grid returns the SST charges the bus first and load follows.
Practise a fault: inject_disturbance with grid_line or a breaker id. Practise a detailed SST fault: run_sst_tests.

## ems
Energy management: decides what the battery does while the grid is present. Set with set_microgrid_controls; it acts within milliseconds by itself, so the agent chooses the mode and watches the result.
manual: the battery gives battery_mw and nothing else.
smooth: the battery supplies the difference between the load and its average of 8 s, so grid and SST see an even power. At full load the swing of 5 MW falls to about 1.5 MW, because the battery can give only 2.5 MW. Charge is held near reserve_pct. Also lowers the temperature swings of the SST.
limit_grid: keeps grid power below grid_limit_mw (peak shaving) and recharges towards reserve_pct when there is room. With the battery empty the limit is no longer held.
reserve: charges to reserve_pct for an outage and then stands by.
How to choose: outage expected, storm or maintenance on the line: reserve at 90 to 95 %. Utility complains about flicker or swings, or SST wear matters: smooth. Demand charge or a limited connection: limit_grid. Uncertain: reserve 80 %.
How to work: 1 read analyze_microgrid (checks, outlook). 2 state the aim and the trade-off. 3 set one change. 4 wait, read it again and report the measured effect.
A higher reserve means longer running after a grid loss, but less room to charge during smoothing. Prices, weather and forecasts are not available in the twin; ask the person.
All modes stop while the grid is lost: the battery then holds the bus.

## signal_processing
analyze_signal with method fft or wavelet.
FFT answers "which frequencies": use a part without a disturbance, at least 5 grid periods (100 ms at 50 Hz) for harmonics. Resolution is 1 / length. Limits: 1000 Hz in test cases, 5 Hz live. Switching at 5 kHz and 20 kHz cannot be seen; the averaged model does not contain it.
Typical findings: 50 Hz in va, ia: the grid. 5th and 7th (250, 350 Hz): grid harmonics, case H03. 2nd harmonic (100 Hz) in link voltages (vdc1, la, lb, lc): normal single-phase power pulsation; in P, vbus: unbalanced grid voltage. 300 Hz in P or vbus: 5th and 7th harmonics of the grid. 0.5 Hz live: training swings every 2 s and their multiples. 1 to 20 Hz in P: slow control, weak grid.
THD of the grid current: 3 % is the design limit at rated load; at low current a high percentage can be harmless.
Wavelet answers "when": it dates faults and short oscillations. sudden_changes gives the moment of steps within 0.5 ms. Compare the order in different signals to find what came first: the cause comes before the effect.
detect_faults asks a neural network that sees the last 20 ms of measured signals of a test case, and six balances calculated from physics. It was trained on simulated runs of this SST only and knows 11 kinds of fault; anything else gets the nearest name. It cannot see one bypassed module of 72 in the signals; that comes from the SST's own count. It is a second opinion: check it against the events. It does not watch the live data center, which has no 50 Hz waveforms.

## tuning
Controller gains of the SST, as multiples of the design, found with search_sst_tuning:
energy_p, energy_i: energy loop (25 Hz), holds link and bus voltage. Higher: smaller bus dip, more grid current and risk of swings on a weak grid.
feedforward: how fast the grid current follows the load (100 Hz; 40 Hz on a weak grid). Too slow lets the links sag; too fast makes a weak grid swing.
bus_trim: slow correction of the bus voltage (about 1 Hz). Too high meets the energy loop and oscillates near 14 Hz.
current_p: inner current loop (500 Hz). Lower is sluggish; higher loses margin to the delays.
Rules: change only what the aim needs. Judge on the strong AND the weak grid, and on reactor and capacitor tolerances. A proposal is not a release: all SST test cases must still pass, then the responsible engineer decides.
The search changes nothing in the twin. The live data center has its own simple bus control without these gains; the battery settings (topic ems) can be optimised live with compare_ems_options.
Parameter estimation with estimate_parameters: a grid that got weaker, an inductance or a loss curve that moved away from the design, are reasons to tune again or to inspect.

## maintenance
No service history, spare parts list or maker's manuals are available. Intervals below are usual practice, not the makers' instructions; say so.
SST modules (sst_a, sst_b, sst_c; 24 each): a bypassed module: replace at the next stop; each phase can go on with one module fewer. Two bypassed in one phase: replace this week. Hot junctions at normal load: check coolant flow, pump, cold plates, filters.
Link capacitors: check capacitance; below 95 % of the start value is the usual end of life of film capacitors.
Breakers (hv_incoming, hv_sst, dc_*): after a trip on a short circuit inspect contacts and the surge absorbers before closing. Solid-state DC breakers: check leakage and cooling.
CDU (cdu_1_a to cdu_4_b): pump failure: act now, racks slow down after about 15 s and switch off within a minute. Clean strainers and check coolant quality every 3 months.
Battery (ess_1, ess_2, ess_dcdc): many cycles a day wear it; check capacity against 416.7 kWh every 6 months.
35 kV equipment: thermography yearly, relay tests every 2 to 4 years, arrester leakage current yearly.
Earth fault alarm: find it soon; the plant goes on, but a second fault on the other pole is a short circuit.
Safety: isolate, lock, test for no voltage, earth, and wait for the link capacitors to discharge, before any work. Only qualified staff.
Priority: now = safety, or load is lost. this week = redundancy is lost. next stop = wear or a trend.

## protection
SST protection in the test cases (PRT numbers):
PRT-01 link over-voltage in a module; PRT-02 unequal half-links; PRT-03 short circuit on the 800 V side, opens dc_main (on the bus itself, between the breakers, dc_battery opens too and stays open until it is reset); PRT-05 insulation to earth below 10 kohm, alarm only; PRT-11 grid protection: 81R fast frequency change (signals only, it must ride through) and 47 negative-sequence voltage; PRT-12 island detection by a small frequency shift.
Sag ride-through: during a grid sag the SST stays connected, gives reactive current, and sheds only the load it cannot carry. After a 150 ms sag to 20 % the load returns in steps of 5 %.
Load shedding: load is held to 95 % of what SST and battery can supply, in 5 % steps, never below 20 %. It returns after 0.1 s of enough supply.
Modes: Grid connected, Ride-through, DC island, Self start, Resynchronising, Grid forming, Black start, Precharge, Shutting down, Blocked.
In the live twin, protection is simple: a fault trips its breaker, and supply shortage sheds load.

## diagnosis
Work from evidence: what changed first, which breaker opened, what the bus did, and whether the load or the supply changed.
Bus low and load reduced, SST at 0: the grid or a 35 kV breaker is lost. Look at grid_line, hv_incoming, hv_sst.
Bus low, SST at its rating: overload. Lower rack load or use the battery.
Bus at 0: no source left. Grid lost and battery open or at reserve.
Bus dips for 1 to 2 ms then a feeder is at 0: short circuit on that row; its breaker cleared it.
Bus collapses to some 100 V, dc_main opens: short circuit on the bus itself. At full load the battery cannot carry the load in the 2 ms until it is shed.
Bus rises above 820 V: load dropped suddenly (feeder opened, supplies switched off) or the grid came back after a sag.
Regular swing of load and grid power with a steady period: training, not a fault. No fixed period: look at the events.
Links of one phase apart from the others: unbalanced grid voltage (negative sequence). One module at a different voltage or bypassed: a module fault.
Half-links apart: balancing or a capacitor in that module. Poles apart with an insulation alarm: earth fault on one pole.
Junction hot at normal load: cooling (coolant flow or temperature). Hot with high current: overload or low grid voltage, which needs more current for the same power.
Grid voltage falls with load more than usual: weak grid (low SCR). Slow swings of power below SCR 2 to 3 are control on a weak grid. The SST model takes a grid as weak when it swings or is measured below SCR 2: it then follows the grid angle more slowly, holds the voltage with reactive current and limits active current while the voltage is low.
Efficiency below about 97 % at 30 to 90 % load: check for circulating power or a hot, ageing module.

## prognosis
What can be forecast now, with analyze_microgrid: minutes to battery reserve or full, load served and minutes if the grid were lost now, spare SST power, and whether junction or coolant temperature is still rising.
A change per minute near 0 means the temperature has settled. Do not extend a trend of seconds into hours.
What the SST control itself estimates in the test cases: grid strength (within 7 %), reactor inductance, link capacitance (alarm signs: capacitance falling below 0.8 of rated), transformer resistance (alarm at a 60 K equivalent rise) and tank resonance (alarm at 2.5 % drift). The case "Aged plant" shows them.
Wear to watch in a real SST: link capacitors (capacitance down, resistance up), SiC switches (on-resistance and junction rise at the same load), resonant capacitors (resonance drift), fans, pumps and filters (flow down, return temperature up), battery (capacity down, resistance up), breaker operations.
Lifing with estimate_wear: SiC modules wear by junction temperature swings (bond wires and solder; roughly, halving the swing gives 20 times the cycles) and by a high mean temperature. Film capacitors halve their life for 10 C more in the hot spot, and a lower voltage helps by the 7th to 9th power.
It compares ways of operating with published typical curves. Real curves of the parts, humidity, and the history of the plant are missing, so never give a failure date. Training swings every 2 s are about 43,000 cycles a day: that is why smoothing or steadier computing matters.
No neural network forecasts life here; the trained one only names faults in the test cases (detect_faults, topic signal_processing).

## test_cases
42 recorded cases of the SST dashboard: normal operation, load changes, system tests H01 to H12, grid strength, protection tests PRT, and added cases for the 35 kV model. They last 0.3 to 2.5 s and are played at 1/50 of real speed.
They use the dashboard's averaged model: 35 kV, 50 Hz, 9.315 MW (23 of 24 modules per phase needed). The live twin is 60 Hz and 9.72 MW.
Steps: list_sst_tests for ids and results; run_sst_tests to compute again, or play_sst_test to show a recorded one; wait_for_sst_tests; analyze_sst_test for events and extremes; compare_sst_tests for the worst case over all. stop_sst_tests returns to the live values.
Passed means that every check of the case was within its allowed range; the checks give measured values and limits.
Signals: vbus bus, vpos and vneg poles, vp and vn positive and negative sequence voltage, ipk grid current, P Q grid power, Pload, Pbat, served load allowed in percent, lmax lmin highest and lowest link, la lb lc links by phase, spread, tj junction, tmft transformer, i_flt fault current, mov arrester energy, act modules in service, f frequency, scr estimated and scr_true simulated grid strength, soc.

## limits_of_model
Live twin: a simple model fitted to the SST's C model. Assumed, not from a real site: layout, 130 kW per rack, 0.5 MW auxiliaries, the shape of the swings, grid strength 10, coolant flow and temperatures, 5 s restart, alarm limits.
Not in the live twin: differences between modules, transformer temperature, harmonics, reactive power, wear of the battery.
SST design data that must be confirmed by a real design: cooling figures (0.025 K/W junction to case), feeder ratings and breaker settings, losses.
Known weak points found in the SST study: at full load the bus collapses in a bus short circuit because 2 ms of shedding delay is too long for a 2.5 MW battery; on weak grids (SCR 3 to 5) opening at full load can lift links above 1750 V. The own bypass of the modules is therefore set to 1850 V; switches and capacitors must be rated for that.
Nothing here is a protection setting or work instruction for a real installation.
