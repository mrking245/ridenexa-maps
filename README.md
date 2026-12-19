# Ride Nexa map

The offline Sri Lanka map used by the Ride Nexa app's "My destinations" feature.

It is built each month from [OpenStreetMap](https://www.openstreetmap.org/) by `tools/build_map.py`
(the Geofabrik Sri Lanka extract) and published as the latest release:

- `sri-lanka.rnxm.gz`: the drivable roads as a graph, and towns, roads, postcodes and landmarks to search
- `latest.json`: its build date, size and SHA-256, which the app checks before using it

The app downloads these only when the driver asks for them, through `ridenexa.vercel.app/map/...`.
It never sends anything back.

Map data © OpenStreetMap contributors, available under the
[Open Database License (ODbL)](https://opendatacommons.org/licenses/odbl/). This map is a derived
database under the same licence.

The script is a copy of `tools/mapdata/build_map.py` from the Ride Nexa repository; change both together.
