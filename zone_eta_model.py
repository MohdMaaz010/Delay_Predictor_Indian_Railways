"""
Zone-aware per-train delay model (PyTorch, CUDA-ready).

Idea: one global model that sees (a) a sequence of the train's recent stops,
(b) a learned ZONE EMBEDDING for the zone of the target station, and
(c) predicts several QUANTILES of the arrival delay (prediction intervals).

You need a station -> zone mapping (the CSV in Table I of RSTGCN has no zone
column). Build `zone_id` (0..16) for every row before using this file.

Expected columns in `data` (from build_features + a zone_id column):
  FEATURES (list of numeric columns), "arr_delay" (target, minutes),
  "zone_id" (int), "train_no", "date", "stop_seq"
"""
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
QUANTILES = (0.1, 0.5, 0.9)


# ---------------------------------------------------------------- data ------
class RunSequenceDataset(Dataset):
    """For each stop i of a run, use the previous K stops' features as a sequence."""

    def __init__(self, data, features, k=5, target="arr_delay"):
        data = data.sort_values(["train_no", "date", "stop_seq"])
        X = data[features].to_numpy(dtype=np.float32)
        y = data[target].to_numpy(dtype=np.float32)
        z = data["zone_id"].to_numpy(dtype=np.int64)
        run_key = (data["train_no"].astype(str) + "_" + data["date"].astype(str)).to_numpy()

        idx = []
        start = 0
        for i in range(1, len(data) + 1):
            if i == len(data) or run_key[i] != run_key[start]:
                # stops start..i-1 belong to one run; target stop j needs k-1 earlier stops
                for j in range(start + k - 1, i):
                    idx.append(j)
                start = i
        self.idx = np.array(idx)
        self.X, self.y, self.z, self.k = np.nan_to_num(X), y, z, k

    def __len__(self):
        return len(self.idx)

    def __getitem__(self, n):
        j = self.idx[n]
        seq = self.X[j - self.k + 1: j + 1]
        return torch.from_numpy(seq), torch.tensor(self.z[j]), torch.tensor(self.y[j])


# --------------------------------------------------------------- model ------
class ZoneQuantileLSTM(nn.Module):
    def __init__(self, n_feat, n_zones=17, zone_dim=8, hidden=64, n_q=len(QUANTILES)):
        super().__init__()
        self.zone_emb = nn.Embedding(n_zones, zone_dim)
        self.lstm = nn.LSTM(n_feat, hidden, batch_first=True)
        self.head = nn.Sequential(
            nn.Linear(hidden + zone_dim, 64), nn.ReLU(), nn.Linear(64, n_q)
        )

    def forward(self, x, zone):
        out, _ = self.lstm(x)
        h = torch.cat([out[:, -1], self.zone_emb(zone)], dim=1)
        q = self.head(h)
        return torch.sort(q, dim=1).values  # keeps quantiles ordered (no crossing)


def pinball_loss(pred, y, quantiles=QUANTILES):
    y = y.unsqueeze(1)
    q = torch.tensor(quantiles, device=pred.device).unsqueeze(0)
    err = y - pred
    return torch.maximum(q * err, (q - 1) * err).mean()


# ------------------------------------------------------------ training ------
def train_model(train_ds, val_ds, n_feat, epochs=15, batch_size=1024, lr=1e-3):
    tl = DataLoader(train_ds, batch_size=batch_size, shuffle=True,
                    num_workers=2, pin_memory=True)
    vl = DataLoader(val_ds, batch_size=batch_size, num_workers=2, pin_memory=True)
    model = ZoneQuantileLSTM(n_feat).to(device)
    opt = torch.optim.Adam(model.parameters(), lr=lr)
    scaler = torch.amp.GradScaler("cuda", enabled=device.type == "cuda")
    best, best_state = float("inf"), None

    for ep in range(epochs):
        model.train()
        for xb, zb, yb in tl:
            xb, zb, yb = xb.to(device, non_blocking=True), zb.to(device), yb.to(device)
            opt.zero_grad()
            with torch.autocast(device_type=device.type, enabled=device.type == "cuda"):
                loss = pinball_loss(model(xb, zb), yb)
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()

        model.eval()
        v, n = 0.0, 0
        with torch.no_grad():
            for xb, zb, yb in vl:
                xb, zb, yb = xb.to(device), zb.to(device), yb.to(device)
                v += pinball_loss(model(xb, zb), yb).item() * len(yb)
                n += len(yb)
        v /= n
        print(f"epoch {ep+1:02d}  val pinball {v:.3f}")
        if v < best:
            best, best_state = v, {k: t.clone() for k, t in model.state_dict().items()}

    model.load_state_dict(best_state)
    return model


@torch.no_grad()
def predict(model, ds, batch_size=2048):
    model.eval()
    preds, ys = [], []
    for xb, zb, yb in DataLoader(ds, batch_size=batch_size):
        preds.append(model(xb.to(device), zb.to(device)).cpu())
        ys.append(yb)
    return torch.cat(preds).numpy(), torch.cat(ys).numpy()


def evaluate(pred, y):
    """pred columns follow QUANTILES; the median is the point forecast."""
    med = pred[:, QUANTILES.index(0.5)]
    mae = np.abs(y - med).mean()
    rmse = np.sqrt(((y - med) ** 2).mean())
    lo, hi = pred[:, 0], pred[:, -1]
    coverage = ((y >= lo) & (y <= hi)).mean()   # should be near 0.8 for q10-q90
    return dict(MAE=mae, RMSE=rmse, interval_coverage=coverage,
                interval_width=(hi - lo).mean())


# ------------------------------------------- leave-one-zone-out helper ------
def leave_zone_out(data, held_out_zone):
    """Train on all other zones, test on `held_out_zone` (zero-shot transfer)."""
    return data[data["zone_id"] != held_out_zone], data[data["zone_id"] == held_out_zone]


# --------------------------------------------------------------- usage ------
# from eta_features import build_features, chronological_split, FEATURES
# data = build_features(df)                      # then add data["zone_id"]
# data = data.dropna(subset=["delay_last_station", "delay_same_hr_prev_week"])
# train, val, test = chronological_split(data)
# tr, va, te = (RunSequenceDataset(d, FEATURES) for d in (train, val, test))
# model = train_model(tr, va, n_feat=len(FEATURES))
# print(evaluate(*predict(model, te)))
