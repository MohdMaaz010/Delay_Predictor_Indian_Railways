"""
Feature engineering for per-train arrival delay prediction (Colab-ready).

Expected input: ONE ROW PER (train, date, station stop), with these columns.
Rename them in COLS below to match the RSTGCN dataset after you inspect df.columns.

  train      train number
  date       run date
  station    station code
  seq        stop order within the run (1, 2, 3, ...)
  sched_arr  scheduled arrival   (datetime)
  act_arr    actual arrival      (datetime)
  sched_dep  scheduled departure (datetime)
  act_dep    actual departure    (datetime)

If the dataset stores only HH:MM strings, combine them with the date first, e.g.
  df["sched_arrival"] = pd.to_datetime(df["date"].astype(str) + " " + df["sched_arr_time"])
Trains that cross midnight need +1 day on later stops; the delay wrap fix below
handles small cases, but check your data.
"""
import numpy as np
import pandas as pd

COLS = dict(
    train="train_no",
    date="date",
    station="station_code",
    seq="stop_seq",
    sched_arr="sched_arrival",
    act_arr="actual_arrival",
    sched_dep="sched_departure",
    act_dep="actual_departure",
)


def _delay_minutes(actual, scheduled):
    """Delay in minutes; fixes wrap-around at midnight (|delay| > 12 h)."""
    d = (actual - scheduled).dt.total_seconds() / 60.0
    d = np.where(d > 720, d - 1440, d)
    d = np.where(d < -720, d + 1440, d)
    return pd.Series(d, index=actual.index)


def build_features(df_raw: pd.DataFrame, cols: dict = COLS) -> pd.DataFrame:
    # ---- 0. Standardise column names and types --------------------------------
    inv = {v: k for k, v in cols.items()}
    d = df_raw.rename(columns=inv).copy()
    for c in ["sched_arr", "act_arr", "sched_dep", "act_dep"]:
        d[c] = pd.to_datetime(d[c])
    d["date"] = pd.to_datetime(d["date"]).dt.normalize()
    d = d.sort_values(["train", "date", "seq"]).reset_index(drop=True)

    # ---- 1. Delays at each stop -------------------------------------------------
    d["arr_delay"] = _delay_minutes(d["act_arr"], d["sched_arr"])   # TARGET
    d["dep_delay"] = _delay_minutes(d["act_dep"], d["sched_dep"])

    # ---- 2. Per-run features (information available before reaching stop i) ----
    g = d.groupby(["train", "date"], sort=False)
    d["delay_last_station"] = g["arr_delay"].shift(1)       # arrival delay at stop i-1
    d["delay_2_stations_back"] = g["arr_delay"].shift(2)
    d["current_delay"] = g["dep_delay"].shift(1)            # delay when leaving stop i-1
    d["delay_trend"] = d["delay_last_station"] - d["delay_2_stations_back"]
    # scheduled run time from the previous stop's departure to this stop's arrival
    d["sched_run_time"] = (
        d["sched_arr"] - g["sched_dep"].shift(1)
    ).dt.total_seconds() / 60.0

    # ---- 3. Temporal features ---------------------------------------------------
    d["hour"] = d["sched_arr"].dt.hour
    d["weekday"] = d["sched_arr"].dt.weekday
    d["hour_bucket"] = d["sched_arr"].dt.floor("h")

    # ---- 4. Station-hour table (headway, total delay, mean delay) --------------
    # Headway: mean scheduled gap (minutes) between consecutive trains at a station
    # within the same hour bucket.
    s = d.sort_values(["station", "sched_arr"])
    s["gap"] = s.groupby("station")["sched_arr"].diff().dt.total_seconds() / 60.0
    # keep only gaps between trains that fall in the same hour bucket
    same_bucket = s.groupby("station")["hour_bucket"].shift(1) == s["hour_bucket"]
    s.loc[~same_bucket, "gap"] = np.nan

    stat = (
        s.groupby(["station", "hour_bucket"])
        .agg(
            hourly_headway=("gap", "mean"),
            total_delay_hr=("arr_delay", "sum"),
            mean_delay_hr=("arr_delay", "mean"),
            n_trains_hr=("arr_delay", "size"),
        )
        .reset_index()
    )
    # An hour with a single train has no gap: fill with 60 min (no other train nearby)
    stat["hourly_headway"] = stat["hourly_headway"].fillna(60.0)

    # Headway at the target station's own hour (from the timetable, so no leakage)
    d = d.merge(stat[["station", "hour_bucket", "hourly_headway"]],
                on=["station", "hour_bucket"], how="left")

    # ---- 5. Lagged station-hour features ----------------------------------------
    def add_lag(frame, value_col, offset, new_name):
        lag = stat[["station", "hour_bucket", value_col]].copy()
        lag["hour_bucket"] = lag["hour_bucket"] + offset  # value from `offset` ago
        lag = lag.rename(columns={value_col: new_name})
        return frame.merge(lag, on=["station", "hour_bucket"], how="left")

    # total delay at this station during the previous hour
    d = add_lag(d, "total_delay_hr", pd.Timedelta(hours=1), "total_delay_prev_hr")
    # mean delay at this station in the same hour, previous day / previous week
    d = add_lag(d, "mean_delay_hr", pd.Timedelta(days=1), "delay_same_hr_prev_day")
    d = add_lag(d, "mean_delay_hr", pd.Timedelta(days=7), "delay_same_hr_prev_week")

    # Stations with no trains in the previous hour: no queued delay
    d["total_delay_prev_hr"] = d["total_delay_prev_hr"].fillna(0.0)

    return d


FEATURES = [
    "current_delay",
    "delay_last_station",
    "delay_trend",
    "sched_run_time",
    "hour",
    "weekday",
    "hourly_headway",
    "total_delay_prev_hr",
    "delay_same_hr_prev_day",
    "delay_same_hr_prev_week",
]
TARGET = "arr_delay"


def chronological_split(d: pd.DataFrame, train=0.7, val=0.1):
    """70/10/20 split by DATE, so whole runs stay in one split (no leakage)."""
    dates = np.sort(d["date"].unique())
    n = len(dates)
    t_end, v_end = dates[int(train * n) - 1], dates[int((train + val) * n) - 1]
    tr = d[d["date"] <= t_end]
    va = d[(d["date"] > t_end) & (d["date"] <= v_end)]
    te = d[d["date"] > v_end]
    return tr, va, te


if __name__ == "__main__":
    # df = pd.read_csv("your_file.csv")          # inspect df.columns, edit COLS first
    # data = build_features(df)
    #
    # The paper holds back the first week as history only, because the
    # previous-week lag does not exist yet. Drop those rows (and first stops,
    # which have no "last station"):
    # data = data.dropna(subset=["delay_last_station", "delay_same_hr_prev_week"])
    #
    # train, val, test = chronological_split(data)
    # X_train, y_train = train[FEATURES], train[TARGET]
    pass
