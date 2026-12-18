# Trip Planner

Plan routes from A to B with real-time connection monitoring, transfer risk assessment, and delay tracking.

## Overview

The Trip Planner feature lets you:

- **Plan trips** between any two stops via the `openpublictransport.plan_trip` service call
- **Monitor connections** with a persistent trip sensor that updates automatically
- **Assess transfer risk** -- each connection is rated as `low`, `medium`, `high`, or `missed`
- **Track delays** in real time across all legs of your journey

## Supported Providers

Trip planning needs a routing endpoint, which only part of the providers offer. Two
families are supported: EFA providers with an `XML_TRIP_REQUEST2` endpoint, and OTP2
providers.

### EFA providers

| Provider | Provider ID | Region |
|----------|-------------|--------|
| VRR | `vrr` | Rhein-Ruhr (NRW) |
| KVV | `kvv` | Karlsruhe |
| HVV | `hvv` | Hamburg |
| MVV | `mvv` | Munich |
| VVS | `vvs` | Stuttgart |
| VGN | `vgn` | Nuremberg |
| VAG | `vagfr` | Freiburg |
| VRN | `vrn` | Rhein-Neckar |
| VVO | `vvo` | Dresden |
| DING | `ding` | Ulm |
| AVV | `avv_augsburg` | Augsburg |
| RVV | `rvv` | Regensburg |
| BSVG | `bsvg` | Braunschweig |
| NWL | `nwl` | Westfalen-Lippe |
| VMV | `vmv` | Mecklenburg-Vorpommern |
| GVH | `gvh` | Hannover |

### HAFAS providers

| Provider | Provider ID | Region |
|----------|-------------|--------|
| BART | `bart_us` | San Francisco, USA |
| DART | `dart_us` | Des Moines, USA |
| VBN | `vbn_hafas` | Bremen / Niedersachsen |
| NVV | `nvv` | Nordhessen (Kassel) |
| VOS | `vos` | Osnabrück |
| VSN | `vsn` | Südniedersachsen (Göttingen) |
| VAO | `vao_at` | Austria (all networks) |
| Irish Rail | `irishrail_ie` | Ireland |
| TPG | `tpg_ch` | Geneva, Switzerland |
| NAH.SH | `nahsh` | Schleswig-Holstein |
| INSA | `insa` | Sachsen-Anhalt |
| VMT | `vmt` | Thüringen (Erfurt / Jena / Weimar) |
| saarVV | `saarvv` | Saarland |

HAFAS trip planning (mgate `TripSearch`) routes stop to stop, so both stops must be picked in the
config flow. Connections with a cancelled leg are left out.

### OTP providers

| Provider | Provider ID | Region |
|----------|-------------|--------|
| OTP2 Custom | `otp_custom` | Any self-hosted OTP2 instance |
| VBN | `vbn_otp` | Bremen / Niedersachsen |

OTP trip planning routes stop to stop, so both stops must be picked in the config flow
(or passed as stop IDs) — a plain name search is not enough.

!!! note "Departure monitor only"

    All other providers — including ÖBB, NS, mobilitéit.lu, SBB, BVG, DB, RMV, NVBW,
    BEG, Transitous, Entur and the GTFS-RT/HAFAS providers — have no routing endpoint
    in this integration. They only power the departure monitor. Selecting the Trip
    Planner entry type for them is rejected in the config flow.

## Setting Up a Trip Sensor

A trip sensor gives you a persistent entity that always shows the next best connection for a configured route.

### Via Config Flow

1. Go to **Settings** > **Devices & Services**
2. Click **+ Add Integration**
3. Search for "Public Transport Departures"
4. Select your provider and choose **"Verbindungssuche / Trip Planner"** as the entry type:

    ![Trip mode selection](assets/screenshots/config-flow/07-trip-provider-select.png)

5. Enter origin stop name:

    ![Origin search](assets/screenshots/config-flow/09-trip-origin-search.png)

6. Enter destination stop name
7. Optionally enter a **via stop** and how long you stay there (see [Via Stop and Dwell Time](#via-stop-and-dwell-time)). Leave it empty for a direct connection
8. Configure update interval

The sensor will appear as `sensor.openpublictransport_trip_<origin>_to_<destination>`.

### Example Sensor State and Attributes

**State:** `08:15 → 08:42 (27 min, 1 transfers)`

**Attributes:**

```json
{
  "origin": "Holthausen, Dusseldorf",
  "destination": "Hauptbahnhof, Dusseldorf",
  "id": "7c2e90d41b5a",
  "departure": "08:15",
  "arrival": "08:42",
  "departure_timestamp": "2026-04-09T08:15:00+02:00",
  "arrival_timestamp": "2026-04-09T08:42:00+02:00",
  "in_minutes": 6,
  "duration_minutes": 27,
  "transfers": 1,
  "connection_feasible": true,
  "transfer_risk": "low",
  "min_transfer_time": 5,
  "legs": [
    {
      "origin": "Holthausen",
      "destination": "Dusseldorf Hbf",
      "line": "U79",
      "product": "U-Bahn",
      "departure_planned": "08:15",
      "departure_estimated": "08:17",
      "arrival_planned": "08:35",
      "arrival_estimated": "08:35",
      "delay": 2,
      "duration_minutes": 20,
      "platform": "1"
    },
    {
      "origin": "Dusseldorf Hbf",
      "destination": "Hauptbahnhof",
      "line": "RE5",
      "product": "Regional",
      "departure_planned": "08:40",
      "departure_estimated": "08:40",
      "arrival_planned": "08:42",
      "arrival_estimated": "08:42",
      "delay": 0,
      "duration_minutes": 2,
      "platform": "3"
    }
  ],
  "alternative_journeys": 3,
  "next_journeys": [
    {
      "id": "a3f19c4e7b02",
      "departure": "08:30",
      "arrival": "08:57",
      "departure_timestamp": "2026-04-09T08:30:00+02:00",
      "arrival_timestamp": "2026-04-09T08:57:00+02:00",
      "in_minutes": 21,
      "duration_minutes": 27,
      "transfers": 1,
      "transfer_risk": "low"
    }
  ]
}
```

`departure` / `arrival` are `HH:MM` for display. Use `departure_timestamp` and `in_minutes` when
you need to compare against the current time — a bare `HH:MM` cannot tell 23:50 tonight from
23:50 tomorrow.

Both `departure` and `in_minutes` refer to the **start of the journey**. On some providers that
is a footpath to the platform, so the countdown is to when you have to set off, not to when the
vehicle leaves.

Connections that have already departed are not reported — the sensor always shows the next one
you can still reach.

`legs` belongs to the connection in the state; the alternatives under `next_journeys` are
summaries, and `alternative_journeys` is a count, not a list. Attributes go to the recorder on
every state change, so carrying the legs of four connections would roughly triple what a trip
sensor stores. To get an alternative in full — its legs, platforms and per-leg delays — call
[`openpublictransport.get_journeys`](services.md#openpublictransportget_journeys), which reads
the connections the coordinator already holds and asks the provider for nothing.

Each alternative carries an `id` that names that connection, and the action returns the same id,
so a caller says which one it means instead of matching on times. Two connections regularly leave
on the same minute, and two routes on parallel lines can agree on their times and their number of
changes as well.

## Using the plan_trip Service

You can also plan trips on demand via a service call.

### Service Call

```yaml
service: openpublictransport.plan_trip
data:
  provider: vrr
  origin: Holthausen
  origin_city: Dusseldorf
  destination: Hauptbahnhof
  destination_city: Dusseldorf
```

### Parameters

| Parameter | Required | Description |
|-----------|----------|-------------|
| `provider` | Yes | Provider ID (`vrr`, `kvv`, `mvv`, `vvs`, `vagfr`, `hvv`) |
| `origin` | Yes | Origin stop name |
| `origin_city` | No | City of origin stop (improves accuracy) |
| `destination` | Yes | Destination stop name |
| `destination_city` | No | City of destination stop (improves accuracy) |
| `arrival_time` | No | Arrive by this time (`HH:MM`) |
| `via` / `via_city` | No | A stop every connection has to pass through |
| `via_id` | No | Stop ID of the via stop (needed for HAFAS and OTP2) |
| `via_dwell_minutes` | No | Minimum stay at the via stop, in minutes |

The service fires an `openpublictransport_trip_result` event with the trip data.

## Connection Monitoring

Every trip result includes transfer risk assessment:

| Risk Level | Meaning |
|------------|---------|
| `low` | Comfortable transfer time (more than 5 min), or no transfer at all |
| `medium` | Tight but feasible (4-5 min) |
| `high` | At risk due to delays (1-3 min) |
| `missed` | Connection is no longer reachable (0 min or less) |

The rating uses the gap between two **vehicles**, reported as `min_transfer_time` (`null` for a
direct connection). A walk to the platform is not a transfer — it ends exactly when the
connecting vehicle leaves, and rating it as one would mark every walk-in journey as `missed`.

The `connection_feasible` attribute is `true` when all transfers can still be made, and `false` when any transfer is missed.

## Walking Time

The **walking time** option (**Configure** on the trip entry) is the time you need to reach the
origin stop. It shifts the search and hides connections you could not reach in time, so a trip
sensor with 10 minutes walking time never shows a connection leaving in 5 minutes.

## Arriving by a Set Time

Instead of the next connection from now, a trip entry can look for the **latest connection that
still arrives by a target time** — handy for a school run or the start of a shift. Set it under
**Configure** on the trip device:

| Option | Meaning |
|--------|---------|
| **Target arrival time** | A fixed time of day, e.g. `07:45`. The next occurrence is used — today while it is still ahead, otherwise tomorrow. |
| **Entity for a dynamic arrival time** | An `input_datetime` or timestamp `sensor`, read on every update — for a timetable that changes from day to day. It wins over the fixed time whenever it holds a valid time. |
| **Minutes before the entity time** | Arrive this many minutes before the entity's time, e.g. 15 minutes before the first lesson. Only applies to the entity. |

The sensor then shows the latest connection that arrives by the target; connections arriving
later are left out. The attribute `target_arrival_time` shows the time it is planning against.
Leave both fields empty to go back to "next connection from now".

Arrive-by planning works with every trip-capable provider: EFA, HAFAS and OTP.

## Via Stop and Dwell Time

A trip can be planned **through a stop of your choice**, optionally with a **minimum stay** there:
Düsseldorf → Wuppertal (30 minutes for shopping) → Essen. Set it in the step after the destination
when adding the trip, or pass `via` / `via_dwell_minutes` to `plan_trip`.

| Provider type | Via stop | Dwell time |
|---------------|----------|------------|
| EFA (VRR, KVV, VVS, MVV, …) | ✅ | ✅ planned as two connections: to the via stop, then on from it after the stay |
| HAFAS mgate (NAH.SH, VMT, VBN HAFAS, …) | ✅ | ✅ |
| OTP2 (own instance) | ✅ | ✅ if the server supports via locations; otherwise the trip says so |
| VBN OTP | ❌ | ❌ |

A provider that cannot do what you asked for **refuses** it: the config flow doesn't offer the
step, and the action fails with a clear message. Nothing is quietly planned without the via stop.

The stay counts as a change, and the leg before it carries `via_stay: true` and the length of the
stay in `transfer_minutes`; it is not part of the transfer risk. The sensor shows the configured
stop as `via` and the stay as `via_dwell_minutes`.

!!! note "Why EFA uses two requests"
    EFA documents a `dwellTime_via` parameter, but none of the servers tested (VRR, VVS, KVV, MVV)
    honours it. So the integration asks for the first half, then for the second half from the via
    stop once the stay is over, and joins them. A trip with a dwell time therefore costs two
    requests per update.

## Dynamic Trips

One trip entry can serve **changing destinations**, and it can **stop polling** while nobody
needs it. Both are optional fields, at setup and under **Configure** on the trip entry:

| Option | Meaning |
|--------|---------|
| **Destination from entity** | An `input_text`, `input_select`, `select`, `text` or `sensor`. Its value is searched as a stop with the provider's stop search (the first match wins) and replaces the destination you picked at setup. While it is empty or unavailable, the configured destination is used. |
| **Only update while on** | An `input_boolean`, `binary_sensor`, `switch` or `schedule`. While it is `off`, the trip makes **no requests** and keeps its last result. If the entity is missing or unavailable, the trip keeps polling. |

A change of either entity updates the trip right away; you do not have to wait for the next
poll. Each new destination text costs one stop search, after that it is cached. A text the
provider cannot find makes the sensor unavailable with a log message naming the text.

The sensor shows the destination it is planning to in `destination`, plus `destination_entity`,
`active_entity` and `paused`.

!!! tip "Use the name the stop search finds"
    The text is searched exactly as entered, so use names the config flow would find too, e.g.
    `Essen Hbf` or `Düsseldorf, Flughafen`. With an `input_select` you control the exact names.

### Example: one trip for every destination, only on weekday mornings

```yaml
input_select:
  trip_destination:
    name: Trip destination
    options:
      - "Essen Hbf"
      - "Düsseldorf Hbf"
      - "Köln Hbf"

schedule:
  commute:
    name: Commute
    monday: [{ from: "06:30:00", to: "09:00:00" }]
    tuesday: [{ from: "06:30:00", to: "09:00:00" }]
    wednesday: [{ from: "06:30:00", to: "09:00:00" }]
    thursday: [{ from: "06:30:00", to: "09:00:00" }]
    friday: [{ from: "06:30:00", to: "09:00:00" }]
```

Add a trip from your home stop to any of the three, then set **Destination from entity** to
`input_select.trip_destination` and **Only update while on** to `schedule.commute`. Outside the
schedule the trip makes no requests; changing the select plans the new trip at once.

For a one-off check without any polling at all, use the [`plan_trip`](#using-the-plan_trip-service)
action instead.

## Filtering Connections

The **line filter** and the **transportation types** selector (**Configure** on the trip entry)
also apply to a trip sensor. They work per connection, not per leg: a connection is shown only
when *every* vehicle on it is one you asked for. A journey that starts on the U43 and finishes
on the 400 bus disappears when the line filter is `U43, U47`, or when **Bus** is deselected —
it is not shown with the bus leg stripped out, because the remaining legs would no longer get
you there.

| Setting | Effect on a trip |
|---------|------------------|
| **Line filter** (`U43, U47`) | Drops a connection that uses any other line |
| **Transportation types** | Drops a connection that uses a deselected type |
| **Destination / platform filter** | Departure monitors only — no effect on a trip |

Walking legs are ignored by both filters. So are transport types the selector does not offer,
such as ferries and taxis: they cannot be deselected, so they are never used to drop a
connection. A leg whose type the provider does not describe well enough to classify is kept
rather than hidden on a guess.

!!! note
    Filtering happens after the provider has answered. If every connection it offers uses a
    line you excluded, the sensor reads `No connections` — the provider is not asked for a
    different route.

## Example Automations

### Notify When Connection Is at Risk

```yaml
automation:
  - alias: "Warn about risky connection"
    trigger:
      - platform: state
        entity_id: sensor.openpublictransport_trip_holthausen_to_hauptbahnhof
        attribute: transfer_risk
        to: "high"
    action:
      - service: notify.mobile_app
        data:
          title: "Connection at risk!"
          message: >
            Your transfer at {{ state_attr('sensor.openpublictransport_trip_holthausen_to_hauptbahnhof', 'legs')[0]['arrival_stop'] }}
            is at risk. Consider taking an earlier connection.
```

### Morning Commute Check

```yaml
automation:
  - alias: "Morning commute notification"
    trigger:
      - platform: time
        at: "07:00:00"
    condition:
      - condition: time
        weekday: [mon, tue, wed, thu, fri]
    action:
      - service: openpublictransport.plan_trip
        data:
          provider: vrr
          origin: Holthausen
          origin_city: Dusseldorf
          destination: Hauptbahnhof
          destination_city: Dusseldorf
      - delay:
          seconds: 3
      - service: notify.mobile_app
        data:
          title: "Commute Update"
          message: >
            Next connection: {{ states('sensor.openpublictransport_trip_holthausen_to_hauptbahnhof') }}
            ({{ state_attr('sensor.openpublictransport_trip_holthausen_to_hauptbahnhof', 'duration_minutes') }} min,
            {{ state_attr('sensor.openpublictransport_trip_holthausen_to_hauptbahnhof', 'transfers') }} transfer(s),
            risk: {{ state_attr('sensor.openpublictransport_trip_holthausen_to_hauptbahnhof', 'transfer_risk') }})
```

### Alert on Missed Connection

```yaml
automation:
  - alias: "Missed connection alert"
    trigger:
      - platform: state
        entity_id: sensor.openpublictransport_trip_holthausen_to_hauptbahnhof
        attribute: connection_feasible
        to: "False"
    action:
      - service: notify.mobile_app
        data:
          title: "Connection missed"
          message: "Your planned connection is no longer feasible. Check the app for alternatives."
```
