"""
Build a self-contained delay-checker web page from the RSTGCN-style CSV.

Usage (Colab or terminal):
    python build_delay_app.py /content/train_delays.csv
    # writes delay_checker.html next to the template

The CSV needs the Table I columns:
    Date, Train No., Code, Dist., Sch. Arr., Act. Arr., Sch. Dep., Act. Dep.
and, if present, "Train Name" and "Station" (used for display names).

Delay = actual - scheduled ARRIVAL, in minutes. Stops with no arrival time
(normally the origin) fall back to DEPARTURE delay and are marked in the page.
Unlike the training notebook, this script keeps the terminus (arrival only).
"""
import json
import sys

import numpy as np
import pandas as pd

LATE_MIN = 15          # "late" threshold in minutes (Indian Railways punctuality yardstick for express trains)
CLIP_EARLY = False     # True: count early arrivals as 0 instead of negative delay


def tod(col):
    """Time of day in minutes from strings like '03:55 PM' (or 24-hour 'HH:MM')."""
    t = pd.to_datetime(col, format="%I:%M %p", errors="coerce")
    if t.isna().mean() > 0.5:
        t = pd.to_datetime(col, format="%H:%M", errors="coerce")
    return t.dt.hour * 60 + t.dt.minute


def load_delays(csv_path):
    header = pd.read_csv(csv_path, nrows=0).columns
    need = ["Date", "Train No.", "Code", "Dist.", "Sch. Arr.", "Act. Arr.", "Sch. Dep.", "Act. Dep."]
    optional = [c for c in ["Train Name", "Station"] if c in header]
    df = pd.read_csv(csv_path, usecols=need + optional,
                     dtype={"Train No.": str, "Code": str})
    n_raw = len(df)

    df["dist"] = df["Dist."].astype(str).str.extract(r"(\d+\.?\d*)")[0].astype(float)
    sa, aa = tod(df["Sch. Arr."]), tod(df["Act. Arr."])
    sd, ad = tod(df["Sch. Dep."]), tod(df["Act. Dep."])

    use_arr = sa.notna() & aa.notna()
    use_dep = ~use_arr & sd.notna() & ad.notna()
    sched = sa.where(use_arr, sd)
    act = aa.where(use_arr, ad)
    wrap = lambda x: ((x + 720) % 1440) - 720          # handles crossing midnight
    df["delay"] = wrap(act - sched)
    df["dep_based"] = use_dep
    df = df[use_arr | use_dep].dropna(subset=["dist", "delay"]).copy()
    if CLIP_EARLY:
        df["delay"] = df["delay"].clip(lower=0)
    print(f"{n_raw:,} rows read, {len(df):,} usable "
          f"({use_dep.sum():,} use departure delay because arrival is missing)")

    try:
        s = df["Date"].astype(str).str.replace("Sept.", "Sep.", regex=False).str.replace(".", "", regex=False)
        dates = pd.to_datetime(s, format="%d %b %Y", errors="coerce")
        if dates.isna().mean() > 0.5:
            dates = pd.to_datetime(df["Date"], errors="coerce")
        period = f"{dates.min():%d %b %Y} to {dates.max():%d %b %Y}"
    except Exception:
        period = "dataset period"
    return df, period


def build_payload(df, period):
    df = df.rename(columns={"Train No.": "train", "Code": "station"})
    df["late"] = (df["delay"] > LATE_MIN).astype(float)

    # ---- per (train, station)
    g = df.groupby(["train", "station"])
    ts = g.agg(n=("delay", "size"), mean=("delay", "mean"), med=("delay", "median"),
               late=("late", "mean"), dist=("dist", "median"), dep=("dep_based", "mean"))
    ts["p90"] = g["delay"].quantile(0.9)
    ts = ts.reset_index().sort_values(["train", "dist", "station"])

    # ---- per station
    gs = df.groupby("station")
    st = gs.agg(n=("delay", "size"), mean=("delay", "mean"), med=("delay", "median"), late=("late", "mean"))
    st["p90"] = gs["delay"].quantile(0.9)

    # ---- names
    tname, sname = {}, {}
    if "Train Name" in df.columns:
        tname = df.dropna(subset=["Train Name"]).drop_duplicates("train").set_index("train")["Train Name"].to_dict()
    if "Station" in df.columns:
        sname = df.dropna(subset=["Station"]).drop_duplicates("station").set_index("station")["Station"].to_dict()

    r1 = lambda x: round(float(x), 1)
    trains = {}
    for tn, grp in ts.groupby("train", sort=False):
        trains[tn] = {
            "n": str(tname.get(tn, "Train " + tn)),
            "s": [[r.station, int(r.n), r1(r.mean), r1(r.med), r1(r.p90), r1(r.late * 100), int(r.dep >= 0.5)]
                  for r in grp.itertuples()],
        }
    stations = {code: [str(sname.get(code, code)), int(r["n"]), r1(r["mean"]), r1(r["med"]),
                       r1(r["p90"]), r1(r["late"] * 100)]
                for code, r in st.iterrows()}

    return {"meta": {"rows": int(len(df)), "period": period, "late_min": LATE_MIN, "clip_early": CLIP_EARLY},
            "trains": trains, "stations": stations}


def main(csv_path, template="delay_checker_template.html", out="delay_checker.html"):
    df, period = load_delays(csv_path)
    payload = build_payload(df, period)
    blob = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    html = open(template, encoding="utf-8").read()
    assert "/*__DATA__*/null" in html, "placeholder missing in template"
    open(out, "w", encoding="utf-8").write(html.replace("/*__DATA__*/null", blob))
    print(f"wrote {out}: {len(payload['trains']):,} trains, {len(payload['stations']):,} stations, "
          f"{len(blob) / 1e6:.1f} MB of data")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python build_delay_app.py path/to/data.csv [template.html] [out.html]")
    main(*sys.argv[1:4])
