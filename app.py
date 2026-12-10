"""
Spot Your Train - Backend Server
Serves train routes, station-zone mappings, rail network shortest-path
distances, historical delay analytics, and live running status.
"""
import heapq
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd
from flask import Flask, jsonify, render_template, request

BASE_DIR = Path(__file__).resolve().parent
LATE_THRESHOLD_MIN = 15

app = Flask(__name__, template_folder="templates", static_folder="static")


def parse_time_minutes(val: str):
    """Parse '08:00 AM' or '14:30' into minutes since midnight [0, 1440)."""
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return None
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "-", "--", "src", "dst"}:
        return None
    for fmt in ("%I:%M %p", "%H:%M", "%I:%M%p", "%H:%M:%S"):
        try:
            dt = pd.to_datetime(s, format=fmt)
            return int(dt.hour * 60 + dt.minute)
        except (ValueError, TypeError):
            continue
    return None


def tod_series(col: pd.Series) -> pd.Series:
    """Vectorized time-of-day parser returning minutes since midnight."""
    t = pd.to_datetime(col, format="%I:%M %p", errors="coerce")
    if t.isna().mean() > 0.5:
        t = pd.to_datetime(col, format="%H:%M", errors="coerce")
    return t.dt.hour * 60 + t.dt.minute


def format_duration(minutes: int) -> str:
    if minutes is None or minutes < 0:
        return "N/A"
    h, m = divmod(int(round(minutes)), 60)
    if h == 0:
        return f"{m}m"
    return f"{h}h {m:02d}m"


class DataStore:
    def __init__(self, base_dir: Path):
        self.base_dir = base_dir
        self.zones = {}           # station_code -> zone
        self.station_names = {}   # station_code -> station_name
        self.stations = {}        # station_code -> {code, name, zone, n_trains}
        self.adj = {}             # u -> {v: {distance, ntrains}}
        self.edges_count = 0
        self.trains = {}          # trainNumber -> {trainNumber, trainName, stops, ...}
        self.station_trains = {}  # station_code -> list of stop summaries
        self.train_delays = {}    # trainNumber -> {station_code: {...}, _overall: {...}}
        self.station_delays = {}  # station_code -> {...}
        self.delay_meta = None

        self._load_zones()
        self._load_edges()
        self._load_routes()
        self._auto_load_delay_csv()

    def _load_zones(self):
        path = self.base_dir / "stations_zones_mapping.csv"
        df = pd.read_csv(path, dtype={"station_code": str, "zone": str})
        for row in df.itertuples(index=False):
            code = str(row.station_code).strip().upper()
            zone = str(row.zone).strip().upper()
            self.zones[code] = zone

    def _load_edges(self):
        path = self.base_dir / "IRN_edges.csv"
        df = pd.read_csv(path, dtype={"from": str, "to": str})
        self.edges_count = len(df)
        for u_raw, v_raw, dist_raw, nt_raw in zip(df["from"], df["to"], df["distance"], df["ntrains"]):
            u = str(u_raw).strip().upper()
            v = str(v_raw).strip().upper()
            dist = float(dist_raw)
            nt = int(nt_raw)
            for a, b in ((u, v), (v, u)):
                nbrs = self.adj.setdefault(a, {})
                if b not in nbrs or dist < nbrs[b]["distance"]:
                    nbrs[b] = {"distance": dist, "ntrains": nt}
                elif dist == nbrs[b]["distance"] and nt > nbrs[b]["ntrains"]:
                    nbrs[b]["ntrains"] = nt

    def _load_routes(self):
        path = self.base_dir / "train_routes_Sep2024.csv"
        df = pd.read_csv(
            path,
            dtype={"trainNumber": str, "station_code": str, "trainName": str, "station_name": str},
        )
        df["trainNumber"] = df["trainNumber"].str.strip()
        df["station_code"] = df["station_code"].str.strip().str.upper()

        # Build clean station code -> name dictionary from non-null entries
        valid_names = df.dropna(subset=["station_name"]).drop_duplicates("station_code")
        for row in valid_names.itertuples(index=False):
            self.station_names[row.station_code] = str(row.station_name).strip()

        # Preserve CSV order per train so loop/duplicate serial rows stay accurate
        for tn, grp in df.groupby("trainNumber", sort=False):
            tname = str(grp["trainName"].dropna().iloc[0]).strip() if grp["trainName"].notna().any() else f"Train {tn}"
            stops = []
            day_offset = 0
            prev_abs_dep = None
            prev_code = None

            for idx, row in enumerate(grp.itertuples(index=False), start=1):
                code = row.station_code
                raw_name = row.station_name
                if pd.notna(raw_name) and str(raw_name).strip():
                    sname = str(raw_name).strip()
                    self.station_names.setdefault(code, sname)
                else:
                    sname = self.station_names.get(code, code)

                zone = self.zones.get(code, "N/A")
                dist = float(row.distance)
                arr_str = str(row.arrivalTime).strip() if pd.notna(row.arrivalTime) else ""
                dep_str = str(row.departureTime).strip() if pd.notna(row.departureTime) else ""
                arr_m = parse_time_minutes(arr_str)
                dep_m = parse_time_minutes(dep_str)

                abs_arr = None
                abs_dep = None
                if arr_m is not None:
                    if prev_abs_dep is not None and (arr_m + day_offset * 1440) < prev_abs_dep:
                        day_offset += 1
                    abs_arr = arr_m + day_offset * 1440
                if dep_m is not None:
                    base_day = day_offset
                    if abs_arr is not None and (dep_m + base_day * 1440) < abs_arr:
                        day_offset += 1
                    elif prev_abs_dep is not None and abs_arr is None and (dep_m + base_day * 1440) < prev_abs_dep:
                        day_offset += 1
                    abs_dep = dep_m + day_offset * 1440

                halt_min = None
                if idx > 1 and idx < len(grp) and abs_arr is not None and abs_dep is not None:
                    halt_min = abs_dep - abs_arr

                if abs_dep is not None:
                    prev_abs_dep = abs_dep
                elif abs_arr is not None:
                    prev_abs_dep = abs_arr

                edge_dist = None
                edge_ntrains = None
                edge_matched = False
                if prev_code is not None:
                    e = self.adj.get(prev_code, {}).get(code)
                    if e is not None:
                        edge_dist = e["distance"]
                        edge_ntrains = e["ntrains"]
                        edge_matched = True
                    else:
                        edge_dist = round(max(0.0, dist - stops[-1]["distance"]), 1)

                stops.append({
                    "seq": idx,
                    "station_code": code,
                    "station_name": sname,
                    "zone": zone,
                    "distance": round(dist, 1),
                    "arrivalTime": arr_str,
                    "departureTime": dep_str,
                    "absArrMin": abs_arr,
                    "absDepMin": abs_dep,
                    "day": (abs_arr // 1440 + 1) if abs_arr is not None else ((abs_dep // 1440 + 1) if abs_dep is not None else 1),
                    "haltMinutes": halt_min,
                    "edgeDistance": edge_dist,
                    "edgeNtrains": edge_ntrains,
                    "edgeMatched": edge_matched,
                })
                prev_code = code

                self.station_trains.setdefault(code, []).append({
                    "trainNumber": tn,
                    "trainName": tname,
                    "seq": idx,
                    "distance": round(dist, 1),
                    "arrivalTime": arr_str,
                    "departureTime": dep_str,
                    "originCode": None,  # filled after loop
                    "originName": None,
                    "destCode": None,
                    "destName": None,
                })

            origin = stops[0]
            dest = stops[-1]
            total_dur = None
            if origin["absDepMin"] is not None and dest["absArrMin"] is not None:
                total_dur = dest["absArrMin"] - origin["absDepMin"]

            self.trains[tn] = {
                "trainNumber": tn,
                "trainName": tname,
                "originCode": origin["station_code"],
                "originName": origin["station_name"],
                "destCode": dest["station_code"],
                "destName": dest["station_name"],
                "totalDistance": dest["distance"],
                "totalDurationMinutes": total_dur,
                "nStops": len(stops),
                "stops": stops,
            }

            # Fill origin/dest for station_trains entries
            for s in stops:
                # update last appended entry for this station
                lst = self.station_trains[s["station_code"]]
                for entry in reversed(lst):
                    if entry["trainNumber"] == tn and entry["originCode"] is None:
                        entry["originCode"] = origin["station_code"]
                        entry["originName"] = origin["station_name"]
                        entry["destCode"] = dest["station_code"]
                        entry["destName"] = dest["station_name"]
                        break

        # Build master station index (covering all route & edge/zone stations)
        all_codes = set(self.station_names.keys()) | set(self.zones.keys()) | set(self.adj.keys())
        for code in all_codes:
            self.stations[code] = {
                "station_code": code,
                "station_name": self.station_names.get(code, code),
                "zone": self.zones.get(code, "N/A"),
                "nTrains": len(self.station_trains.get(code, [])),
                "nEdges": len(self.adj.get(code, {})),
            }

    def _auto_load_delay_csv(self):
        """Scan workspace for any supported delay CSV (precomputed or RSTGCN Table I)."""
        precomputed_req = {"train", "date", "station", "arr_delay"}
        rstgcn_req = {"Date", "Train No.", "Code", "Dist.", "Sch. Arr.", "Act. Arr.", "Sch. Dep.", "Act. Dep."}
        for p in sorted(self.base_dir.glob("*.csv")):
            if p.name in {"train_routes_Sep2024.csv", "IRN_edges.csv", "stations_zones_mapping.csv"}:
                continue
            try:
                cols = set(pd.read_csv(p, nrows=0).columns)
                if precomputed_req.issubset(cols) or rstgcn_req.issubset(cols):
                    self.load_delays_csv(p, source_name=p.name)
                    return
            except Exception:
                continue

    def clear_delays(self):
        self.train_delays = {}
        self.station_delays = {}
        self.delay_meta = None

    def load_delays_csv(self, file_or_path, source_name="uploaded.csv"):
        """Load historical delay CSV (supports train_routes_delays_* and RSTGCN Table I formats)."""
        header = list(pd.read_csv(file_or_path, nrows=0).columns)
        header_set = set(header)
        if hasattr(file_or_path, "seek"):
            file_or_path.seek(0)

        precomputed_req = {"train", "date", "station", "arr_delay"}
        rstgcn_req = {"Date", "Train No.", "Code", "Dist.", "Sch. Arr.", "Act. Arr.", "Sch. Dep.", "Act. Dep."}

        if precomputed_req.issubset(header_set):
            usecols = ["train", "date", "station", "arr_delay"] + (["dep_delay"] if "dep_delay" in header_set else [])
            df = pd.read_csv(file_or_path, usecols=usecols, dtype={"train": str, "station": str})
            df["train"] = df["train"].str.strip()
            df["station"] = df["station"].str.strip().str.upper()
            arr_d = pd.to_numeric(df["arr_delay"], errors="coerce")
            if "dep_delay" in df.columns:
                dep_d = pd.to_numeric(df["dep_delay"], errors="coerce")
                use_dep = arr_d.isna() & dep_d.notna()
                df["delay"] = arr_d.where(arr_d.notna(), dep_d)
            else:
                use_dep = pd.Series(False, index=df.index)
                df["delay"] = arr_d
            df["dep_based"] = use_dep
            df = df.dropna(subset=["train", "station", "delay"]).copy()
            date_col = "date"
        elif rstgcn_req.issubset(header_set):
            need = ["Date", "Train No.", "Code", "Dist.", "Sch. Arr.", "Act. Arr.", "Sch. Dep.", "Act. Dep."]
            optional = [c for c in ["Train Name", "Station"] if c in header_set]
            df = pd.read_csv(file_or_path, usecols=need + optional, dtype={"Train No.": str, "Code": str})
            df["train"] = df["Train No."].str.strip()
            df["station"] = df["Code"].str.strip().str.upper()
            df["dist"] = df["Dist."].astype(str).str.extract(r"(\d+\.?\d*)")[0].astype(float)

            sa, aa = tod_series(df["Sch. Arr."]), tod_series(df["Act. Arr."])
            sd, ad = tod_series(df["Sch. Dep."]), tod_series(df["Act. Dep."])
            use_arr = sa.notna() & aa.notna()
            use_dep = ~use_arr & sd.notna() & ad.notna()
            sched = sa.where(use_arr, sd)
            act = aa.where(use_arr, ad)
            df["delay"] = ((act - sched + 720) % 1440) - 720
            df["dep_based"] = use_dep
            df = df[use_arr | use_dep].dropna(subset=["dist", "delay"]).copy()
            date_col = "Date"
        else:
            raise ValueError(
                "Unsupported CSV columns. Expected either (train, date, station, arr_delay) "
                "or (Date, Train No., Code, Dist., Sch. Arr., Act. Arr., Sch. Dep., Act. Dep.)."
            )

        if df.empty:
            raise ValueError("No valid arrival/departure delay rows found in CSV.")

        df["late"] = (df["delay"] > LATE_THRESHOLD_MIN).astype(float)

        # Date range
        try:
            s = df[date_col].astype(str).str.replace("Sept.", "Sep.", regex=False).str.replace(".", "", regex=False)
            dates = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
            if dates.isna().mean() > 0.5:
                dates = pd.to_datetime(s, format="%d %b %Y", errors="coerce")
            if dates.isna().mean() > 0.5:
                dates = pd.to_datetime(df[date_col], errors="coerce")
            period = f"{dates.min():%d %b %Y} to {dates.max():%d %b %Y}"
        except Exception:
            period = "Uploaded period"

        g = df.groupby(["train", "station"], sort=False)
        ts = g.agg(
            n=("delay", "size"),
            mean=("delay", "mean"),
            med=("delay", "median"),
            late=("late", "mean"),
            dep=("dep_based", "mean"),
        )
        ts["p90"] = g["delay"].quantile(0.9)
        ts = ts.reset_index()

        train_delays = {}
        for tn, grp in ts.groupby("train", sort=False):
            by_stn = {}
            tot_w = 0.0
            tot_n = 0
            for stn, n_val, mean_val, med_val, p90_val, late_val, dep_val in zip(
                grp["station"], grp["n"], grp["mean"], grp["med"], grp["p90"], grp["late"], grp["dep"]
            ):
                n_int = int(n_val)
                mean_f = float(mean_val)
                by_stn[stn] = {
                    "runs": n_int,
                    "mean": round(mean_f, 1),
                    "median": round(float(med_val), 1),
                    "p90": round(float(p90_val), 1),
                    "latePct": round(float(late_val * 100), 1),
                    "depBased": bool(dep_val >= 0.5),
                }
                tot_w += mean_f * n_int
                tot_n += n_int
            train_delays[tn] = {
                "overallMean": round(tot_w / tot_n, 1) if tot_n else None,
                "totalRecords": int(tot_n),
                "byStation": by_stn,
            }

        gs = df.groupby("station", sort=False)
        st = gs.agg(
            n=("delay", "size"),
            mean=("delay", "mean"),
            med=("delay", "median"),
            late=("late", "mean"),
        )
        st["p90"] = gs["delay"].quantile(0.9)
        station_delays = {
            code: {
                "runs": int(r["n"]),
                "mean": round(float(r["mean"]), 1),
                "median": round(float(r["med"]), 1),
                "p90": round(float(r["p90"]), 1),
                "latePct": round(float(r["late"] * 100), 1),
            }
            for code, r in st.iterrows()
        }

        self.train_delays = train_delays
        self.station_delays = station_delays
        self.delay_meta = {
            "source": source_name,
            "rows": int(len(df)),
            "trainsWithDelay": len(train_delays),
            "stationsWithDelay": len(station_delays),
            "period": period,
            "lateThresholdMin": LATE_THRESHOLD_MIN,
        }
        return self.delay_meta

    def shortest_path(self, src_code: str, dst_code: str):
        """Dijkstra shortest rail distance over IRN_edges.csv."""
        src = src_code.upper()
        dst = dst_code.upper()
        if src not in self.adj or dst not in self.adj:
            return None
        if src == dst:
            st = self.stations.get(src, {"station_code": src, "station_name": src, "zone": "N/A"})
            return {
                "distance": 0.0,
                "hops": 0,
                "path": [{"station_code": src, "station_name": st["station_name"], "zone": st["zone"], "cumDistance": 0.0, "legDistance": 0.0, "ntrains": None}],
            }

        dist_map = {src: 0.0}
        prev = {}
        pq = [(0.0, src)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist_map.get(u, float("inf")):
                continue
            if u == dst:
                break
            for v, edge in self.adj.get(u, {}).items():
                nd = d + edge["distance"]
                if nd < dist_map.get(v, float("inf")):
                    dist_map[v] = nd
                    prev[v] = (u, edge["distance"], edge["ntrains"])
                    heapq.heappush(pq, (nd, v))

        if dst not in dist_map:
            return None

        # Reconstruct path
        chain = []
        cur = dst
        while cur != src:
            u, leg_d, nt = prev[cur]
            chain.append((cur, leg_d, nt))
            cur = u
        chain.append((src, 0.0, None))
        chain.reverse()

        cum = 0.0
        path = []
        for code, leg_d, nt in chain:
            cum += leg_d
            st = self.stations.get(code, {"station_name": code, "zone": "N/A"})
            path.append({
                "station_code": code,
                "station_name": st["station_name"],
                "zone": st["zone"],
                "legDistance": round(leg_d, 1),
                "cumDistance": round(cum, 1),
                "ntrains": nt,
            })

        return {
            "distance": round(dist_map[dst], 1),
            "hops": len(path) - 1,
            "path": path,
        }


STORE = DataStore(BASE_DIR)


# ------------------------------------------------------------------ Routes --
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/meta")
def api_meta():
    return jsonify({
        "trains": len(STORE.trains),
        "stations": len(STORE.stations),
        "edges": STORE.edges_count,
        "zones": len(set(STORE.zones.values())),
        "delayLoaded": STORE.delay_meta is not None,
        "delayMeta": STORE.delay_meta,
    })


@app.route("/api/trains/search")
def api_trains_search():
    q = request.args.get("q", "").strip()
    limit = min(int(request.args.get("limit", 20)), 50)
    if not q:
        # Return popular/sample express trains when empty
        sample = list(STORE.trains.values())[:limit]
        return jsonify([_train_summary(t) for t in sample])

    ql = q.lower()
    exact = []
    num_prefix = []
    name_prefix = []
    substr = []

    for tn, t in STORE.trains.items():
        tnl = tn.lower()
        namel = t["trainName"].lower()
        if tnl == ql:
            exact.append(t)
        elif tnl.startswith(ql):
            num_prefix.append(t)
        elif namel.startswith(ql):
            name_prefix.append(t)
        elif ql in tnl or ql in namel:
            substr.append(t)

    matches = (exact + num_prefix + name_prefix + substr)[:limit]
    return jsonify([_train_summary(t) for t in matches])


def _train_summary(t: dict) -> dict:
    td = STORE.train_delays.get(t["trainNumber"])
    return {
        "trainNumber": t["trainNumber"],
        "trainName": t["trainName"],
        "originCode": t["originCode"],
        "originName": t["originName"],
        "destCode": t["destCode"],
        "destName": t["destName"],
        "totalDistance": t["totalDistance"],
        "totalDuration": format_duration(t["totalDurationMinutes"]),
        "nStops": t["nStops"],
        "avgDelay": td["overallMean"] if td else None,
    }


@app.route("/api/train/<train_no>")
def api_train(train_no: str):
    tn = train_no.strip()
    t = STORE.trains.get(tn)
    if not t:
        suggestions = [
            _train_summary(tr)
            for k, tr in STORE.trains.items()
            if k.startswith(tn) or tn.lower() in tr["trainName"].lower()
        ][:8]
        return jsonify({"error": f"Train {tn} not found in dataset.", "suggestions": suggestions}), 404

    td = STORE.train_delays.get(tn)
    stops_out = []
    for s in t["stops"]:
        d_info = td["byStation"].get(s["station_code"]) if td else None
        stops_out.append({**s, "delay": d_info})

    from_code = request.args.get("from", "").strip().upper()
    to_code = request.args.get("to", "").strip().upper()

    i0 = next((i for i, s in enumerate(stops_out) if s["station_code"] == from_code), -1) if from_code else -1
    i1 = next((i for i, s in enumerate(stops_out) if s["station_code"] == to_code), -1) if to_code else -1

    segment = None
    order_error = False
    if from_code and to_code:
        if i0 == -1 or i1 == -1:
            return jsonify({"error": "Selected source or destination is not on this train's route."}), 400
        if i0 >= i1:
            order_error = True
        else:
            corridor = stops_out[i0: i1 + 1]
            route_dist = round(stops_out[i1]["distance"] - stops_out[i0]["distance"], 1)
            legs = corridor[1:]
            edge_sum = round(sum(s["edgeDistance"] or 0.0 for s in legs), 1)
            edges_matched = sum(1 for s in legs if s["edgeMatched"])
            ntrains_vals = [s["edgeNtrains"] for s in legs if s["edgeNtrains"] is not None]
            avg_ntrains = round(sum(ntrains_vals) / len(ntrains_vals), 1) if ntrains_vals else None

            bottleneck = None
            if ntrains_vals:
                max_idx = max(range(len(legs)), key=lambda k: legs[k]["edgeNtrains"] or -1)
                b_leg = legs[max_idx]
                prev_s = corridor[max_idx]
                bottleneck = {
                    "fromCode": prev_s["station_code"],
                    "fromName": prev_s["station_name"],
                    "toCode": b_leg["station_code"],
                    "toName": b_leg["station_name"],
                    "ntrains": b_leg["edgeNtrains"],
                    "distance": b_leg["edgeDistance"],
                }

            dep0 = stops_out[i0]["absDepMin"] if stops_out[i0]["absDepMin"] is not None else stops_out[i0]["absArrMin"]
            arr1 = stops_out[i1]["absArrMin"] if stops_out[i1]["absArrMin"] is not None else stops_out[i1]["absDepMin"]
            dur_min = (arr1 - dep0) if (dep0 is not None and arr1 is not None and arr1 >= dep0) else None
            avg_speed = round(route_dist / (dur_min / 60.0), 1) if (dur_min and dur_min > 0) else None

            zones_seen = []
            for s in corridor:
                if s["zone"] not in zones_seen:
                    zones_seen.append(s["zone"])

            # Delay summary across the selected Source -> Destination segment
            delay_summary = None
            if td:
                d_src = stops_out[i0]["delay"]
                d_dst = stops_out[i1]["delay"]
                corridor_delays = [s["delay"] for s in corridor if s["delay"] is not None]
                c_runs = sum(d["runs"] for d in corridor_delays)
                c_mean = round(sum(d["mean"] * d["runs"] for d in corridor_delays) / c_runs, 1) if c_runs else None
                delay_delta = None
                if d_src and d_dst:
                    delay_delta = round(d_dst["mean"] - d_src["mean"], 1)
                delay_summary = {
                    "source": d_src,
                    "destination": d_dst,
                    "corridorMean": c_mean,
                    "corridorRuns": c_runs,
                    "delayDelta": delay_delta,
                }

            # Also compute shortest IRN network path between src and dst for comparison
            net_path = STORE.shortest_path(from_code, to_code)

            segment = {
                "fromIndex": i0,
                "toIndex": i1,
                "from": stops_out[i0],
                "to": stops_out[i1],
                "routeDistance": route_dist,
                "edgeDistanceSum": edge_sum,
                "edgesMatched": edges_matched,
                "legsCount": len(legs),
                "intermediateStops": max(0, len(corridor) - 2),
                "durationMinutes": dur_min,
                "durationFormatted": format_duration(dur_min),
                "avgSpeedKmph": avg_speed,
                "avgEdgeNtrains": avg_ntrains,
                "bottleneckEdge": bottleneck,
                "zonesTraversed": zones_seen,
                "networkShortestDistance": net_path["distance"] if net_path else None,
                "networkShortestHops": net_path["hops"] if net_path else None,
                "delaySummary": delay_summary,
            }

    return jsonify({
        "trainNumber": t["trainNumber"],
        "trainName": t["trainName"],
        "originCode": t["originCode"],
        "originName": t["originName"],
        "destCode": t["destCode"],
        "destName": t["destName"],
        "totalDistance": t["totalDistance"],
        "totalDurationMinutes": t["totalDurationMinutes"],
        "totalDurationFormatted": format_duration(t["totalDurationMinutes"]),
        "nStops": t["nStops"],
        "overallAvgDelay": td["overallMean"] if td else None,
        "delayLoaded": STORE.delay_meta is not None,
        "delayMeta": STORE.delay_meta,
        "stops": stops_out,
        "orderError": order_error,
        "segment": segment,
    })


@app.route("/api/stations/search")
def api_stations_search():
    q = request.args.get("q", "").strip()
    limit = min(int(request.args.get("limit", 25)), 60)
    if not q:
        popular = sorted(STORE.stations.values(), key=lambda x: -x["nTrains"])[:limit]
        return jsonify(popular)

    qu = q.upper()
    ql = q.lower()
    exact_code = []
    code_prefix = []
    name_prefix = []
    substr = []

    for code, st in STORE.stations.items():
        nl = st["station_name"].lower()
        if code == qu:
            exact_code.append(st)
        elif code.startswith(qu):
            code_prefix.append(st)
        elif nl.startswith(ql):
            name_prefix.append(st)
        elif ql in nl or qu in code:
            substr.append(st)

    for bucket in (code_prefix, name_prefix, substr):
        bucket.sort(key=lambda x: -x["nTrains"])
    return jsonify((exact_code + code_prefix + name_prefix + substr)[:limit])


@app.route("/api/station/<query>")
def api_station(query: str):
    q = query.strip()
    qu = q.upper()
    code = qu if qu in STORE.stations else None
    if code is None:
        ql = q.lower()
        for c, st in STORE.stations.items():
            if st["station_name"].lower() == ql:
                code = c
                break
    if code is None:
        return jsonify({"error": f"Station '{q}' not found."}), 404

    st = STORE.stations[code]
    trains_here = []
    for entry in STORE.station_trains.get(code, []):
        td = STORE.train_delays.get(entry["trainNumber"], {}).get("byStation", {}).get(code)
        trains_here.append({**entry, "delay": td})

    edges_here = []
    for nbr, e in STORE.adj.get(code, {}).items():
        nst = STORE.stations.get(nbr, {"station_name": nbr, "zone": "N/A"})
        edges_here.append({
            "toCode": nbr,
            "toName": nst["station_name"],
            "toZone": nst["zone"],
            "distance": round(e["distance"], 1),
            "ntrains": e["ntrains"],
        })
    edges_here.sort(key=lambda x: (-x["ntrains"], x["distance"]))

    return jsonify({
        **st,
        "delay": STORE.station_delays.get(code),
        "delayLoaded": STORE.delay_meta is not None,
        "trains": trains_here,
        "edges": edges_here,
    })


@app.route("/api/between")
def api_between():
    src = request.args.get("from", "").strip().upper()
    dst = request.args.get("to", "").strip().upper()
    if not src or not dst:
        return jsonify({"error": "Both 'from' and 'to' station codes are required."}), 400
    if src not in STORE.stations or dst not in STORE.stations:
        return jsonify({"error": "Unknown source or destination station code."}), 404
    if src == dst:
        return jsonify({"error": "Source and destination must be different stations."}), 400

    # Find direct trains passing src before dst
    src_trains = {e["trainNumber"]: e for e in STORE.station_trains.get(src, [])}
    dst_trains = {e["trainNumber"]: e for e in STORE.station_trains.get(dst, [])}
    common = set(src_trains.keys()) & set(dst_trains.keys())

    direct_trains = []
    for tn in common:
        t = STORE.trains[tn]
        i0 = next((i for i, s in enumerate(t["stops"]) if s["station_code"] == src), -1)
        i1 = next((i for i, s in enumerate(t["stops"]) if s["station_code"] == dst), -1)
        if 0 <= i0 < i1:
            s0 = t["stops"][i0]
            s1 = t["stops"][i1]
            dep0 = s0["absDepMin"] if s0["absDepMin"] is not None else s0["absArrMin"]
            arr1 = s1["absArrMin"] if s1["absArrMin"] is not None else s1["absDepMin"]
            dur = (arr1 - dep0) if (dep0 is not None and arr1 is not None and arr1 >= dep0) else None
            td = STORE.train_delays.get(tn)
            d_dst = td["byStation"].get(dst) if td else None
            d_src = td["byStation"].get(src) if td else None
            direct_trains.append({
                "trainNumber": tn,
                "trainName": t["trainName"],
                "departureFromSrc": s0["departureTime"] or s0["arrivalTime"],
                "arrivalAtDst": s1["arrivalTime"] or s1["departureTime"],
                "distance": round(s1["distance"] - s0["distance"], 1),
                "durationMinutes": dur,
                "durationFormatted": format_duration(dur),
                "intermediateStops": i1 - i0 - 1,
                "srcDelayMean": d_src["mean"] if d_src else None,
                "dstDelayMean": d_dst["mean"] if d_dst else None,
            })

    direct_trains.sort(key=lambda x: (x["distance"], x["durationMinutes"] or 99999))
    shortest = STORE.shortest_path(src, dst)

    return jsonify({
        "from": STORE.stations[src],
        "to": STORE.stations[dst],
        "directTrains": direct_trains,
        "shortestNetworkPath": shortest,
        "delayLoaded": STORE.delay_meta is not None,
    })


LIVE_CACHE = {}  # (train_no, start_day) -> (timestamp, payload)
LIVE_CACHE_TTL = 45


def _clean_stn_name(name):
    if not name:
        return ""
    return str(name).strip().rstrip("~.").strip()


def _fetch_railyatri_day(train_no: str, start_day: int):
    url = f"https://www.railyatri.in/live-train-status/{train_no}?start_day={start_day}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
        },
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        body = resp.read().decode("utf-8", errors="ignore")

    for sc in re.findall(r"<script[^>]*>([\s\S]*?)</script>", body):
        if "ltsData" in sc:
            parsed = json.loads(sc)
            lts = parsed.get("props", {}).get("pageProps", {}).get("ltsData")
            if lts:
                return lts
    return None


def fetch_live_train_status(train_no: str, start_day: str = "auto", force_refresh: bool = False):
    tn = train_no.strip()
    cache_key = (tn, str(start_day))
    now = time.time()
    if not force_refresh and cache_key in LIVE_CACHE:
        ts, cached = LIVE_CACHE[cache_key]
        if now - ts < LIVE_CACHE_TTL:
            return {**cached, "cached": True}

    used_day = 0 if start_day == "auto" else int(start_day)
    lts = _fetch_railyatri_day(tn, used_day)
    if start_day == "auto" and lts and lts.get("is_run_day") is False:
        for alt_day in (1, 2):
            alt_lts = _fetch_railyatri_day(tn, alt_day)
            if alt_lts and alt_lts.get("is_run_day"):
                lts = alt_lts
                used_day = alt_day
                break

    if not lts or not lts.get("success", True):
        raise ValueError(f"Live status unavailable for train {tn}.")

    stations_map = {}
    for st in lts.get("previous_stations") or []:
        code = str(st.get("station_code") or "").strip().upper()
        if not code:
            continue
        stations_map[code] = {
            "stationCode": code,
            "stationName": _clean_stn_name(st.get("station_name")),
            "sta": st.get("sta") or "",
            "std": st.get("std") or "",
            "eta": st.get("eta") or "",
            "etd": st.get("etd") or "",
            "arrivalDelay": st.get("arrival_delay"),
            "platform": st.get("platform_number") or None,
            "state": "passed",
        }

    for st in lts.get("upcoming_stations") or []:
        code = str(st.get("station_code") or "").strip().upper()
        if not code:
            continue
        stations_map[code] = {
            "stationCode": code,
            "stationName": _clean_stn_name(st.get("station_name")),
            "sta": st.get("sta") or "",
            "std": st.get("std") or "",
            "eta": st.get("eta") or "",
            "etd": st.get("etd") or "",
            "arrivalDelay": st.get("arrival_delay"),
            "platform": st.get("platform_number") or None,
            "state": "upcoming",
        }

    cur_code = str(lts.get("current_station_code") or "").strip().upper()
    if cur_code:
        cur_delay = lts.get("delay")
        stations_map[cur_code] = {
            "stationCode": cur_code,
            "stationName": _clean_stn_name(lts.get("current_station_name")),
            "sta": lts.get("cur_stn_sta") or stations_map.get(cur_code, {}).get("sta", ""),
            "std": lts.get("cur_stn_std") or stations_map.get(cur_code, {}).get("std", ""),
            "eta": lts.get("eta") or "",
            "etd": lts.get("etd") or "",
            "arrivalDelay": cur_delay,
            "platform": lts.get("platform_number") or None,
            "state": "current",
        }

    loc_msgs = []
    for item in lts.get("current_location_info") or []:
        if item.get("type") in (1, 2, 3, 4) and item.get("message"):
            msg = str(item["message"]).replace("~", "")
            hint = str(item.get("hint") or "").strip()
            loc_msgs.append(f"{msg} ({hint})" if hint else msg)

    next_info = lts.get("next_stoppage_info") or {}
    payload = {
        "trainNumber": tn,
        "trainName": lts.get("train_name") or "",
        "trainStartDate": lts.get("train_start_date") or "",
        "startDayUsed": used_day,
        "runDays": lts.get("run_days") or "",
        "isRunDay": bool(lts.get("is_run_day")),
        "atSrc": bool(lts.get("at_src")),
        "atDstn": bool(lts.get("at_dstn")),
        "atSrcDstn": bool(lts.get("at_src_dstn")),
        "title": lts.get("title") or "",
        "message": lts.get("new_message") or "",
        "statusCode": lts.get("status") or "",
        "liveDelay": lts.get("delay"),
        "currentStationCode": cur_code or None,
        "currentStationName": _clean_stn_name(lts.get("current_station_name")) or None,
        "eta": lts.get("eta") or None,
        "etd": lts.get("etd") or None,
        "platform": lts.get("platform_number") or None,
        "aheadDistanceText": lts.get("ahead_distance_text") or "",
        "distanceFromSource": lts.get("distance_from_source"),
        "statusAsOf": lts.get("status_as_of") or "",
        "nextStop": {
            "name": _clean_stn_name(next_info.get("next_stoppage")),
            "timeDiff": next_info.get("next_stoppage_time_diff") or "",
            "delay": next_info.get("next_stoppage_delay"),
        } if next_info.get("next_stoppage") else None,
        "locationSummary": loc_msgs,
        "stations": stations_map,
        "source": "RailYatri Live Feed",
        "fetchedAt": time.strftime("%I:%M:%S %p"),
        "cached": False,
    }
    LIVE_CACHE[cache_key] = (now, payload)
    return payload


@app.route("/api/train/<train_no>/live")
def api_train_live(train_no: str):
    start_day = request.args.get("start_day", "auto").strip()
    if start_day not in {"auto", "0", "1", "2"}:
        start_day = "auto"
    force_refresh = request.args.get("refresh", "0") == "1"
    try:
        data = fetch_live_train_status(train_no, start_day=start_day, force_refresh=force_refresh)
        return jsonify(data)
    except urllib.error.URLError as exc:
        return jsonify({"error": f"Live feed network error: {exc.reason}"}), 502
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502


@app.route("/api/upload-delays", methods=["POST"])
def api_upload_delays():
    if "file" not in request.files:
        return jsonify({"error": "No file field provided."}), 400
    f = request.files["file"]
    if not f.filename:
        return jsonify({"error": "Empty filename."}), 400
    try:
        raw = io.BytesIO(f.read())
        meta = STORE.load_delays_csv(raw, source_name=f.filename)
        return jsonify({"ok": True, "delayMeta": meta})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/clear-delays", methods=["POST"])
def api_clear_delays():
    STORE.clear_delays()
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
