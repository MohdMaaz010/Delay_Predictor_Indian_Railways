# Train Delay Analysis and Live Status Web Application

A Flask-based railway information application for train and station search, route/network exploration, historical delay analytics, and live running-status lookup. The repository also includes a separate PyTorch LSTM research notebook for train-arrival-delay modelling.

> **Current implementation status:** The Flask website currently serves historical delay analytics, route/station/network information, and live running status fetched from RailYatri's webpage. The LSTM notebook is a separate training/experimentation workflow. In the supplied source snapshot, the trained checkpoint is not included and the Flask app does not load the LSTM or expose an ML inference endpoint. Therefore, do not describe the current website as serving LSTM-generated future delay predictions yet.

## Features currently present

- Search trains and stations.
- View train routes and station information.
- Calculate historical delay summaries from a supplied CSV.
- Retrieve live train running-status information from RailYatri's webpage.
- Explore railway network connections and shortest paths using the edge data.
- Look up station-to-zone mappings.
- Upload or clear a delay CSV during a running application session (protect these endpoints before public deployment).

## Machine-learning work included

- `zone_eta_model.py`: PyTorch sequence LSTM and quantile-regression utilities, including optional zone embeddings.
- `eta_features.py`: delay feature engineering and chronological data splitting.
- `zone_aware_train_delay_cuda.ipynb`: Colab/Jupyter experiments and baseline comparisons.

The notebook's recorded main run uses the **global/no-zone LSTM** (`USE_ZONES=False`). It reports a test MAE of 8.270 minutes and RMSE of 29.039 minutes in its saved outputs. These are notebook-recorded results, not independently reproduced here. The zone-enabled experiment has not been run in the supplied notebook output. The railway edge CSV is used by the Flask route/network functionality; it is **not yet integrated into the LSTM training pipeline**.

## Planned next ML development

1. Enable and evaluate zone embeddings as a separate experiment.
2. Build a graph-based station representation from `IRN_edges.csv` and evaluate it separately.
3. Compare no-zone LSTM, zone-aware LSTM, graph-enhanced model, and combined model using the same chronological split.
4. Save the best model checkpoint and preprocessing metadata.
5. Implement and test a Flask inference endpoint before connecting predictions to the website.

These are planned experiments, not features already completed in this repository snapshot. Do not claim a graph neural network or RSTGCN reproduction until implemented and evaluated.

## Technology

- Python, Flask, pandas, NumPy
- HTML, CSS, JavaScript
- Jupyter Notebook / Google Colab
- PyTorch, scikit-learn and XGBoost for ML experiments

## Repository structure

```text
.
├── app.py
├── build_delay_app.py
├── delay_checker_template.html
├── eta_features.py
├── zone_eta_model.py
├── zone_aware_train_delay_cuda.ipynb
├── requirements.txt
├── requirements-ml.txt
├── CITATION.md
├── DATASETS.md
├── MODEL_EXPORT_INSTRUCTIONS.md
├── SECURITY_AND_RELEASE_CHECKLIST.md
├── static/
│   ├── app.js
│   └── styles.css
└── templates/
    └── index.html
```

## Data files needed to run the Flask application

The current `app.py` expects these files in the **same directory as `app.py`**:

- `IRN_edges.csv`
- `stations_zones_mapping.csv`
- `train_routes_Sep2024.csv`
- A compatible historical delay CSV, such as `train_routes_delays_Sep2024.csv`

The raw CSVs are intentionally not included in this GitHub starter package. Check the original dataset licence and redistribution terms before committing them, even to a private repository. See [`DATASETS.md`](DATASETS.md). If permitted, place the files beside `app.py` with the exact filenames above. The large historical delay CSV is approximately 84.9 MB in the supplied archive, which exceeds GitHub's 50 MB warning threshold.

## Run the website locally (Windows)

Use Python 3.10 or newer. After obtaining the permitted CSV files and placing them beside `app.py`:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python app.py
```

Then open `http://127.0.0.1:5000` in your browser.

If PowerShell blocks virtual-environment activation, use Command Prompt and run `.venv\Scripts\activate.bat`.

## Run the ML notebook in Google Colab

1. Open `zone_aware_train_delay_cuda.ipynb` in Google Colab.
2. Upload or mount the permitted training CSV and zone mapping file.
3. Set `CSV_PATH` and `ZONE_CSV` to the actual file locations in the notebook configuration.
4. Select a GPU runtime if desired; use the PyTorch installation instructions appropriate to the runtime.
5. Run the notebook and record the test metrics for each experiment.
6. Use `MODEL_EXPORT_INSTRUCTIONS.md` to save a trained checkpoint and metadata.

The saved checkpoint is not part of this repository yet. Exporting a checkpoint also does not automatically connect it to Flask; inference code and a tested API route are still required.

For local ML dependencies, see `requirements-ml.txt`. For GPU training, follow the official PyTorch installation selector: https://pytorch.org/get-started/locally/.

## References and dataset acknowledgement

See [`CITATION.md`](CITATION.md) for the research reference identified by the notebook, and [`DATASETS.md`](DATASETS.md) for dataset handling. Verify the exact paper citation and the dataset's own licence/source statement before publication. Research-paper attribution does not automatically grant permission to redistribute its dataset.

## Security and limitations

- Live status depends on an external RailYatri webpage, not an official railway API integration; page changes or access restrictions may break it.
- The CSV upload and clear-data endpoints do not include authentication in the supplied source. Add authentication, validation, upload-size limits and operational safeguards before public deployment.
- Do not commit passwords, API keys, tokens, `.env` files, private data or datasets without permission.
- GitHub stores source code; it does not host/run this Flask application. Deploy separately to a suitable Python hosting service using a production WSGI server.
- Choose a project licence only after confirming you have rights to license all code and assets in the repository.
