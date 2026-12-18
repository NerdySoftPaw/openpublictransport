# VRR (Verkehrsverbund Rhein-Ruhr)

VRR is the transit authority for the Rhein-Ruhr metropolitan area in North Rhine-Westphalia, Germany.

## Coverage Area

- Düsseldorf
- Essen
- Dortmund
- Duisburg
- Bochum
- Wuppertal
- And surrounding areas

## API Details

| Property | Value |
|----------|-------|
| **Base URL** | `https://openservice.vrr.de/openservice/` (OpenService directory, default) |
| **API Key** | Not required |
| **Rate Limit** | No fixed limit; only send the requests you need |
| **Timezone** | Europe/Berlin |

Data: [VRR](https://www.vrr.de)

!!! info "VRR endpoint: what's going on"
    Until 2026.12.1 the integration used VRR's production directory `static03`. The growing number
    of Home Assistant installations put noticeable load on VRR's servers there and even slowed
    down the regular journey planner, so VRR asked us to move off it
    ([#123](https://github.com/NerdySoftPaw/openpublictransport/issues/123)).

    - **Now:** the integration uses VRR's **OpenService** directory by default. It works for
      everyone without registration, but VRR does not intend it for permanent production use.
    - **Next:** we are in contact with VRR's open data team. VRR is setting up a dedicated directory
      for this project; once it is live, the integration switches to it in an update — you don't
      need to do anything.
    - **Maybe:** VRR prefers that heavy users register individually. If VRR decides that every
      user needs their own directory, you can request one free of charge and without a formal
      application by email to [opendata-oepnv@vrr.de](mailto:opendata-oepnv@vrr.de). There is no
      API key; access works through the directory VRR sets up for you. We will update this page
      as soon as VRR has decided (expected in 2027).

    Please do **not** point anything at `static03` yourself.

### Keeping the load low

VRR has no fixed rate limit but asks for no more requests than necessary, especially during its
peak hours. The integration therefore:

- polls VRR at most **once a minute**, even if a shorter scan interval is configured;
- polls **half as often** from 7 to 9 and from 15 to 18 (local time);
- waits **longer after each failed request** (twice the interval, then four times, … up to
  15 minutes) and returns to the normal interval after the next success. This backoff applies to
  every provider, not only VRR.

If you don't need second-by-second updates, a scan interval of 120 seconds or more is kind to
VRR's servers.

## Transport Types

| Class | Type | Description |
|-------|------|-------------|
| 0, 1 | train | Legacy trains |
| 2, 3 | subway | U-Bahn |
| 4 | tram | Tram |
| 5-8, 11 | bus | Various bus types |
| 9 | ferry | Ferry |
| 10 | taxi | Taxi |
| 13 | train | Regional (RE) |
| 15 | train | InterCity (IC) |
| 16 | train | ICE |

## Configuration

### Setup Steps

1. Select **VRR** as provider
2. Search for your stop (e.g., "Düsseldorf Hauptbahnhof")
3. Select the stop from the list
4. Configure departure count and filters

### Example Stops

- Düsseldorf Hauptbahnhof
- Essen Hauptbahnhof
- Dortmund Hauptbahnhof
- Duisburg Hauptbahnhof

## API URLs

### Stop Search (STOPFINDER)

```
https://openservice.vrr.de/openservice/XML_STOPFINDER_REQUEST?outputFormat=rapidJSON&locationServerActive=1&type_sf=stop&name_sf=Düsseldorf%20Hauptbahnhof
```

### Departures (DM_REQUEST)

Using Station ID:
```
https://openservice.vrr.de/openservice/XML_DM_REQUEST?outputFormat=rapidJSON&stateless=1&type_dm=any&name_dm=20018235&mode=direct&useRealtime=1&limit=10
```

Using Place and Name:
```
https://openservice.vrr.de/openservice/XML_DM_REQUEST?outputFormat=rapidJSON&place_dm=Düsseldorf&type_dm=stop&name_dm=Hauptbahnhof&mode=direct&useRealtime=1&limit=10
```

## Features

- Full real-time departure data
- Delay information in minutes
- Platform/track information
- All major transport types supported
- Fuzzy search with typo tolerance
