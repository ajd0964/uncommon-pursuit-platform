# 0040. Preventive maintenance

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-08: "we must include a preventive maintenance module for our equipment that is managed by the system along with an inventory of parts and orders." This decision covers the preventive maintenance part. Parts inventory and purchase orders follow in their own decisions.

Canon trace, read on the canon folder 2026-12-08:

- D02 v157 §15, Preventive Maintenance: "The standard is not only reactive. Seasonal system checks, home condition assessments, and common area inspections prevent failures before they affect the resident." Scheduling details live in each property's Operating Supplement per D17.
- D17 v94 S-04, Physical Plant: every system entry carries manufacturer and model, location, install date, warranty, "maintenance schedule per manufacturer recommendation, adapted to operational experience", shut-off location and preferred vendor. The supplement keeps "a 12-month preventive maintenance calendar organized by system and frequency: daily, weekly, monthly, quarterly, semi-annual, and annual tasks", reviewed quarterly by the General Manager.
- D17 v94 S-09, Seasonal Operations: the work each season names (Spring: HVAC transition from heating to cooling, irrigation activation; Summer: pool operations; Fall: heating system pre-season service, winterization; Winter: emergency generator testing).
- D07 v68: a vendor's documentation of work done, materials used and time on site "feeds the property's maintenance records and the preventive maintenance program."

Cohort trace: register v04 F06.06 (Preventive maintenance, Parity): PM matrix MNT03, preventive maintenance scheduling, offered by 11 of 14 property management systems, native at 11. The cohort coverage audit of 2026-12-08 marks F06.06 not built.

## Decision

1. **Equipment carries the D17 S-04 fields and its lifecycle** (migration 0036): shut-off location, preferred vendor, expected life, replacement cost, and a meter unit (run hours, cycles, gallons, miles, starts). New kinds cover community plant: boiler, generator, well pump, lift station, water treatment, irrigation, fire and life safety, roof.
2. **Templates** (`service.pm_template`, `service.pm_step`) say what to do and how often: every so long (daily to annual, the D17 frequencies), every so many on the meter, or at the start of a season. A template is for one kind and, optionally, one manufacturer, and names its source. Steps may ask for a photo or a reading in a unit.
3. **The library** carries the nine schedules the canon itself names (D17 S-09 seasons, by kind). Manufacturer schedules are written per property from the manual, with the manual as the source. No manufacturer interval is invented.
4. **Plans** (`service.pm_plan`) apply a template at a property to one piece or to every piece of a kind (and maker), with who does it: a team member or a vendor from the register. The database refuses a template for another kind or maker.
5. **Generation** turns each plan that has come due into a service request (category `preventive_maintenance`, channel `scheduled`, no response clock: its clock is the due date) naming the equipment, with a work order when the plan names who does it. It reaches the Service queue and the field phone like any other request. A vendor's access is bounded to the work (D24 v15 §09). Generation is safe to run again.
6. **The checklist** is marked step by step on the phone: OK, Attention, Failed or N/A, with the reading or photo a step asks for, and a few words for Attention or Failed. Each mark is append-only. Preventive work is completed only when every step is marked; the checklist stands in for the after photo, and the resident's sign-off is asked only when the work is at a home site. The console cannot resolve preventive work around its checklist.
7. **Failed steps** open a corrective request on the same piece that points back to the preventive work.
8. **Skipping** takes a reason and cancels the request, with the reason on its history.
9. **Compliance**: preventive work due in the last 90 days, done on time, late, overdue and skipped, and the on-time rate. The rail's Maintenance entry counts work overdue.
10. **The replacement forecast**: community-owned equipment placed by the year its planning life runs out, with the replacement cost on file, ten years out. Planning life is the piece's own expected life, else the kind's planning life from `inventory.equipment_life` (InterNACHI, Standard Estimated Life Expectancy Chart for Homes, nachi.org/life-expectancy.html, read 2026-12-08; the page shows no revision date).
11. **Screens**: /team/maintenance (schedule, KPIs, forecast, "Open work that is due"), /team/maintenance/templates (library and the property's own), and on each piece of equipment its plans, lifecycle, meter and preferred vendor with Call, Text and Email.

## Rulings held for the owner's veto

- Time plans run on the calendar from their start date: the next due date follows the last due date, not the completion date, so the D17 calendar holds its shape.
- Seasons start on 1 March, 1 June, 1 September and 1 December, the months D17 S-09 gives each season.
- Work opens 7 days ahead by default (14 for the library's seasons); each template can set 0 to 60 days.
- One open occurrence per plan and piece: work does not stack up behind itself.
- A Failed step opens a corrective request; Attention is noted on the record only.
- Planning life is the midpoint of InterNACHI's published range unless the piece has its own.
- The forecast counts community-owned equipment only; resident-owned equipment is the resident's.
- A class plan (every piece of a kind) covers community-owned pieces only. A resident-owned piece is planned one by one, where the community has taken its care on.
- A meter plan's first service falls one interval after the reading at the time the plan was made.

## Named gaps

- **Scheduler.** Generation runs from the "Open work that is due" button. The platform has no job runner yet, so nothing opens due work overnight on its own. The deployment needs a daily job that calls `upp.service.pm.generate` for every property.
- **Costs.** Parts and vendor invoices are not yet on the equipment's history. They arrive with the parts inventory and purchase orders.
- **Dashboards.** The maintenance tech, supervisor and property manager dashboards take their widgets from the role model in PR 42; preventive maintenance widgets follow once it merges.

## Consequences

- F06.06 moves from not built to built in the next coverage audit revision.
- The field phone's "Parts used" note becomes a structured part issue with the parts inventory.
