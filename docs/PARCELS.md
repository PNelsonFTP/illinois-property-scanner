# County parcel checks

The full collection checks county polygons after active listing verification for large land. Only a county and strict parcel identifiers from structured listing fields are used for lookup. Each read-only request asks for a PIN and polygon in WGS84. No owner or tax bill information is requested. Polygons remain in memory. The public report includes the canonical MLS identifiers, mapped acreage estimates, match counts, source links and review flags.

## Interpreting the evidence

- A PIN match means one distinct polygon was returned for each supplied identifier. It establishes neither the legal acreage nor what portion is included in the offering. Sales may cover parts of a parcel or additional tracts. Check recorded documents and surveys before relying on boundaries.
- Missing, ambiguous, malformed and partial results cannot supply an area total or move a marker. An advertised parcel count above the supplied PIN count triggers a partial result. Text never supplies a PIN. Duplicate PINs across active offerings in one county flag both listings without merging them.
- A city placeholder can move to a representative point inside the largest listed polygon only when all PINs resolve, acreage is consistent, all vertices fall inside the configured search radius and all are within 20 miles of the city marker. The point is an interior chord midpoint. It does not identify an entrance or a building. Dated comparison layers cannot supply replacement coordinates.
- The area comparison sums local ellipsoid approximations from signed polygon rings, subtracting holes. A difference above the larger of two acres or 10% of the advertised acreage triggers review. Points outside the mapped polygons are also flagged. Roadside markers and parcel splits can explain discrepancies. Neither the MLS acreage nor price is changed.
- Eligibility still uses the initial MLS and city fallback filters. Listings rejected before active verification are outside this check. The parcel pass cannot recover tracts absent from the primary listing feed.
- A service outage leaves the MLS result intact and labels the parcel check unavailable. A lookup batch contains up to 50 identifiers. Up to three county lookups run concurrently. Setting `large_land.check_parcels` to `false` disables online checks.

## Source layers

| Illinois county | Public GIS layer | Matching rule |
|---|---|---|
| Bureau | [Bureau parcel polygons](https://services7.arcgis.com/LiP3SciiR8VBXvcO/arcgis/rest/services/BureauParcels_polygons/FeatureServer/29) | PIN with no retirement year |
| DeKalb | [DeKalb GIS parcels](https://services7.arcgis.com/hEXJrPwm89CLXBYe/ArcGIS/rest/services/DeKalbIL_Parcels_View/FeatureServer/0) | Parcel_Number |
| Grundy | [County parcel fabric](https://maps.grundyco.org/arcgis/rest/services/CountyWebsiteMaps/CountyParcelsBaseLayer_ParcelFabric_SPIE/MapServer/0) | PIN with null or zero historical flag |
| Kane | [Kane PIN list](https://gistech.countyofkane.org/arcgis/rest/services/KanePINList/MapServer/0) | 2025 comparison layer |
| Kendall | [County Open GeoData](https://geodata.kendallcountyil.gov/catalog/vector/parcels.html) | Dashless PIN and empty or null retirement document |
| LaSalle | [Tax parcels](https://gis.lasallecounty.org/arcgis/rest/services/TaxParcels/MapServer/0) | Hyphenated PIN |
| Lee | [Parcel polygons](https://gis.leecountyil.gov/leecogis/rest/services/Parcel_Polygons/MapServer/0) | Twelve-digit parcel number. Remove only an extra trailing 00 on fourteen-digit MLS values. |
| McHenry | [McHenry County tax parcels](https://services1.arcgis.com/6iYC5AXXYapRVNzl/ArcGIS/rest/services/McHenry_County_TaxParcels/FeatureServer/0) | Hyphenated ParcelNumber |
| Will | [Tax map parcels](https://gis.willcountyillinois.com/hosting/rest/services/Hosted/Map/FeatureServer/5) | February 2026 comparison layer with sixteen-digit PIN |

The GIS layer dates can differ from listing dates. Verify service version labels when changing layer definitions. Further coverage depends on finding stable county sources for additional Illinois counties and on checking changed parcel IDs after splits.
