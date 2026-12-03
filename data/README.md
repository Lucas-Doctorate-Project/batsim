# Environmental Trace CSV Format

This document describes the standard format for environmental trace CSV files used in Batsim/SimGrid to simulate dynamic energy grids, operational environmental impacts, and hardware replacements. Each host starts with the embodied carbon and water values from the SimGrid platform file (`embodied_carbon`, `embodied_water`); hardware replacement rows in this trace add to them.

## Format Overview

Unlike simple time-series files, this trace is **Event-Based**. Rows represent specific *changes* to the environment state. You only need to list a row when a value actually changes.

The CSV file starts with a header line (skipped by the reader) and must contain the following columns, strictly in this order:

1.  **timestamp**: Simulation seconds (when the event occurs).
2.  **target**: A **zone** name for intensity, PUE and WUE rows (the update reaches every host of the zone), or a **host** name for hardware replacement rows (only that host is affected).
3.  **property_name**: The specific attribute being updated.
4.  **new_value**: The numeric data for that property.

## Supported Properties

The trace directly feeds consolidated intensities and infrastructure metrics to the simulation, avoiding complex string parsing at runtime.

| Property Name | Target | Description | Unit | Value Format Example |
| :--- | :--- | :--- | :--- | :--- |
| `carbon_intensity` | zone | Overwrites the consolidated **off-site** carbon intensity of the grid. | gCO₂eq/kWh | `500.0` |
| `water_intensity` | zone | Overwrites the consolidated **off-site** water intensity of the grid. | L/kWh | `15.5` |
| `wue` | zone | Overwrites the **on-site** Water Usage Effectiveness, which usually fluctuates based on weather/cooling needs. | L/kWh | `1.8` |
| `pue` | zone | Overwrites the datacenter's Power Usage Effectiveness. | — | `1.2` |
| `additional_embodied_carbon` | host | Hardware replacement: **adds** the embodied carbon of the new hardware to the host. | gCO₂eq | `20000` |
| `additional_embodied_water` | host | Hardware replacement: **adds** the embodied water of the new hardware to the host. | L | `500` |

A replacement with both carbon and water uses two rows with the same timestamp, one per property.

## Technical Specifications

* **Delimiter:** Comma (`,`).
* **Ordering:** Rows must be strictly ordered chronologically by the `timestamp`.
* **Update Behavior:**
    * Intensity, PUE and WUE rows **overwrite** the previous value. The environmental footprint plugin calculates operational accumulation using the *old* value for the elapsed time interval before applying the *new* value to future calculations.
    * `additional_embodied_*` rows **add** their amount to the host's embodied footprint once, at the row's timestamp. Embodied values never grow with time otherwise. The amount must be a finite, non-negative number, and the target must be an existing host; otherwise Batsim aborts instead of skipping the row.
    * The `host_lifetime` platform property is unsupported by the current plugin and has no effect.
* **Outputs:**
    * `carbon_total` / `total_carbon_footprint` = operational + embodied carbon.
    * `water_total` / `total_water_footprint` = on-site + off-site + embodied water.
    * The components are reported in their own columns. A replacement changes only the embodied and total values; operational values are unaffected.
    * Scheduler queries (`carbon_footprint`, `water_footprint`) and per-job `consumed_carbon` / `consumed_water` values are operational-only.
* **Units:**
    * Energy is handled internally in Joules and converted to kWh to apply the intensities.
    * Carbon is expressed in grams (g).
    * Water is expressed in liters (L).

## Usage Example

```csv
timestamp,target,property_name,new_value
0,AS0,carbon_intensity,120.5
0,AS0,water_intensity,15.2
0,AS0,wue,0.8
0,AS0,pue,1.15
3600,AS0,carbon_intensity,150.0
3600,AS0,wue,1.2
3600,Earth,additional_embodied_carbon,20000
3600,Earth,additional_embodied_water,500
7200,AS0,carbon_intensity,200.0
7200,AS0,water_intensity,18.0
14400,AS0,wue,0.4
```
