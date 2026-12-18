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
| **Rate Limit** | Keep requests to what you need |
| **Timezone** | Europe/Berlin |

Data: [VRR](https://www.vrr.de)

!!! info "VRR endpoint"
    Until 2026.12.1 the integration used VRR's directory `static03`. VRR asked us not to use it
    ([#123](https://github.com/NerdySoftPaw/openpublictransport/issues/123)).

    - **Now:** the integration uses VRR's **OpenService** directory by default. It works without
      registration, but VRR intends it for development, not permanent production use.
    - **Next:** we are in contact with VRR's open data team about a production endpoint for the
      integration. Once it is available, the integration switches to it in an update; you don't
      need to do anything.
    - If VRR's terms change, this page will tell you what to do. Production access can be
      requested via [opendata-oepnv@vrr.de](mailto:opendata-oepnv@vrr.de).

    Please do **not** point anything at `static03` yourself.

### Keeping the load low

To keep the load on VRR's servers low, the integration:

- polls VRR at most **once a minute**, even if a shorter scan interval is configured;
- polls **half as often** during rush hours, 7 to 9 and 15 to 18 (local time);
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
