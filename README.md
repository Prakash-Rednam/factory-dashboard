# factory-dashboard[README.md](https://github.com/user-attachments/files/36531793/README.md)
# Factory dashboard

1. Machine dashboard: welding and molding good/bad parts, OEE, stoppage reasons.
2. Material planning: demand forecast, shortage alerts, work-order risk, reorder suggestion.

## Start (Windows)
Unzip, then double-click `start.bat`. Create a login the first time.
Open http://localhost:8001. Keep the black window open.

It starts in SIMULATION mode.

## Connect the PLCs (with your automation engineer)
The PLC must offer **Modbus TCP** with these 4 holding registers per machine:

| Offset | Meaning |
|---|---|
| 0 | 1 = running, 0 = stopped |
| 1 | good part counter |
| 2 | bad part counter |
| 3 | stop reason code (0 = not given; codes are in config.json) |

Edit `config.json`: machine names, IP, port, unit, address (starts at 0; PLC
register 40001 is usually address 0), ideal cycle time in seconds. Then set
`"mode": "plc"` and restart. This software only reads from the PLC.
For parts with several cavities, use the time per PART as the ideal cycle.
Machines with no PLC signal show NO SIGNAL and that time is not counted.

## Planning data
Replace the sample CSV files in `data` with ERP exports, keeping the column names.
Dates are YYYY-MM-DD. Use the same units in bom.csv and stock.csv.
stock.csv is today's stock. work_orders.csv holds only work not yet issued.
Seasonality is used only with 104 or more weeks of history.

## How the numbers are worked out
- Availability = run time / (run time + stop time). All stops count, including No Order.
- Performance = parts x ideal cycle / run time
- Quality = good / (good + bad)
- OEE = Availability x Performance x Quality

## Limits
- Runs on one PC only (not on the network or internet).
- Parts made while the program is closed are not counted.
- Back up `machines_plc.db`.
- Change shift timings in config.json (whole hours).
