# Hot Strip Mill Line Simulator v3.1

A comprehensive digital twin of a complete hot strip mill production line for electrical steel. This 25,000+ line single-file HTML application simulates the entire production chain from reheating furnace through finishing mill to runout table cooling and coiling.

## What's New in v3.1

### FDT Control System Overhaul
The finishing delivery temperature (FDT) control system has been completely redesigned for accurate, stable operation:

- **Iterative ISC Flow Calculation** - Replaces unreliable inverse calculations with convergent iterative approach
- **Model Consistency** - Schedule and runtime physics models now use identical formulas
- **Actual Entry Parameters** - Schedule recalculated when bar arrives using measured (not predicted) entry temperature
- **Feedforward + Feedback Architecture** - Accurate model-based feedforward with PID feedback for disturbance rejection

**Performance Results:**
| Metric | Target | Achieved |
|--------|--------|----------|
| FDT Accuracy | ±10°C | ±5°C |
| Thickness Control | ±10μm | ±5μm |
| Campaign Yield | >95% | 100% Good |

## System Overview

```
Reheating Furnace → Roughing Mill → Crop Shear → Finishing Mill (7 stands) → ROT Cooling → Coiler
```

### Major Components

| Component | Features |
|-----------|----------|
| **Reheating Furnace** | 3-zone (preheat/heat/soak), discharge temp control |
| **Roughing Mill** | 5-pass reversing mill, transfer bar formation |
| **Crop Shear** | Head/tail cropping, cobble detection |
| **Finishing Mill** | 7 tandem stands, ISC cooling, FDT control |
| **Runout Table** | 120m laminar cooling, bank-based CT control |
| **Coiler** | Wrapper roll, pinch roll, coil building |

## Features

### Physics Models
- **Hensel-Spittel Flow Stress** - Temperature, strain, strain-rate dependent material behavior
- **Sims' Rolling Force Model** - Accurate force prediction with friction geometry
- **ISC Cooling Model** - Physics-based heat transfer with boiling regimes
- **Thermal Crown Evolution** - Dynamic roll profile changes with first-order lag
- **Scale Growth Kinetics** - Arrhenius-based oxidation modeling

### Control Systems
- **Cascaded FDT Control** - Zone ISC spray (primary) + speed trim (secondary)
- **Zone PID Controllers** - Individual control for each ISC zone
- **Mass Flow AGC** - Automatic gauge control between stands
- **Crown Control** - Work roll bending and CVC shift optimization
- **Looper Control** - Inter-stand tension regulation
- **CT Control** - Bank-based runout table cooling

### Materials (Electrical Steel)
- **Non-Oriented (NO)**: 50W800, 50W600, 35W440, 35W300, 35W270, 35W250
- **Grain-Oriented CGO**: 27G120, 27G130
- **Grain-Oriented Hi-B**: 23G110, 23G100
- **Grain-Oriented Domain Refined**: 20G085, 18G070

### Production Features
- Campaign management (up to 50 coils)
- Automatic thickness transitions
- Grade change scheduling
- Roll change tracking
- Cobble detection and recovery
- Production statistics and export

## Quick Start

1. Open `hot_strip_mill_sim_v3_final.html` in a modern browser
2. Select material grade and enter dimensions in the **Setup** tab
3. Click **Optimize Schedule** to generate rolling parameters
4. Go to **Run** tab and click **Start** to begin simulation
5. Monitor results across all tabs

## User Interface

| Tab | Purpose |
|-----|---------|
| **Run** | Main operation view, line schematic, coil list |
| **Setup** | Material, dimensions, schedule optimization |
| **FM Control** | Finishing mill stands, ISC spray, AGC |
| **ROT/Coiler** | Runout table cooling, coiler control |
| **Operations** | Alarms, transitions, roll changes, downtime |
| **Analytics** | Charts, trends, data export, coil passport |

## Console API

```javascript
// Access simulation
window.HSMLineAPI

// Main modules
LineSim           // Line simulation controller
FM                // Finishing mill
ROT               // Runout table
Coiler            // Coiler
Operations        // Production operations

// Control systems
FM_Controls       // FM control parameters
FM_Physics        // FM physics calculations
AdvancedControls  // MPC, adaptive learning

// Data export
DataExport.exportCampaignCSV()
DataExport.exportCoilPassport(coilId)
```

## FDT Control Architecture

```
Bar arrives at FM
    ↓
Read actual: temp, thickness, width
    ↓
┌─────────────────────────────────────┐
│ Calculate base temps (no ISC)       │
│ baseFDT = ~980°C                    │
└─────────────────────────────────────┘
    ↓
┌─────────────────────────────────────┐
│ Iterative ISC Flow Calculation      │
│ • Start: [40,45,50,55,60,65]%       │
│ • Iterate until FDT ≈ target        │
│ • Converges in ~4 iterations        │
│ → Schedule flows (feedforward)      │
└─────────────────────────────────────┘
    ↓
┌─────────────────────────────────────┐
│ Runtime Simulation                  │
│ • Apply schedule flows              │
│ • Add process noise (±2°C)          │
│ • Measure zone temps                │
└─────────────────────────────────────┘
    ↓
┌─────────────────────────────────────┐
│ Zone PID Controllers                │
│ • Compare actual vs target temps    │
│ • Calculate corrections             │
│ • Adjust flows (feedback)           │
└─────────────────────────────────────┘
    ↓
FDT = 880°C ± 5°C
```

## Technical Specifications

### Simulation Parameters
| Parameter | Value | Unit |
|-----------|-------|------|
| Base time step | 0.05 | seconds |
| Speed multiplier | 200× | - |
| Strip length | 800 | meters |
| Finishing stands | 7 | - |
| ISC zones | 6 | - |
| ROT length | 120 | meters |
| ROT cooling banks | 15 | - |

### Control Tuning (Zone ISC)
| Parameter | Value |
|-----------|-------|
| Kp | 0.8 |
| Ki | 0.15 |
| Kd | 0.05 |
| Update interval | 0.1s |

## Version History

### v3.1 (Current - December 2024)
- **FDT Control Fix** - Iterative ISC flow calculation replaces broken inverse
- **Model Alignment** - Schedule and runtime use identical physics
- **Entry Recalculation** - Fresh schedule with actual bar parameters
- **Production Logging** - Clean console output for production use
- **Campaign Validation** - 50-coil campaigns with 100% yield

### v3.0 (November 2024)
- Complete line simulation (furnace → coiler)
- Modular ES6 architecture
- Advanced MPC control system
- Comprehensive operations module
- Data export and coil passport

### v2.0 (October 2024)
- Runout table cooling simulation
- Coiler simulation with wrapper rolls
- Campaign management
- Production statistics

### v1.7 (September 2024)
- 7-stand finishing mill simulation
- Cascaded FDT control
- Schedule optimization
- Material database

## Browser Compatibility

| Browser | Supported |
|---------|-----------|
| Chrome 90+ | ✓ |
| Firefox 88+ | ✓ |
| Edge 90+ | ✓ |
| Safari 14+ | ✓ |

**Requirements:**
- JavaScript enabled
- Canvas support
- LocalStorage (for settings persistence)

## File Structure

Single HTML file (~25,000 lines) containing:
- HTML structure (~8,000 lines)
- CSS styles (~1,200 lines)  
- JavaScript application (~16,000 lines)
  - Core constants & configuration
  - Physics models (flow stress, rolling force, heat transfer)
  - Control systems (FDT, AGC, crown, looper, CT)
  - Simulation engine
  - Operations module
  - Data export
  - UI rendering

## License

Developed for electrical steel hot strip mill simulation and training. The source is public to view, but no open-source license has been granted: all rights reserved.
