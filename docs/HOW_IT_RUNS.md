# How the LIFE Compute validator actually runs

This documents the **live deployment on the validator rig**, verified against the
running process (pm2 id 9, `life-validator-c2`) rather than from the source tree.
Every secret value is replaced with `XXXX` — only variable *names* appear here.

---

## 1. Process manager: pm2 (not systemd)

There is no systemd unit. The validator runs under **pm2** in fork mode.

```
┌────┬──────────────────────────┬─────────┬────────┬──────────┐
│ id │ name                     │ mode    │ status │ restarts │
├────┼──────────────────────────┼─────────┼────────┼──────────┤
│  9 │ life-validator-c2        │ fork    │ online │ 6        │
│  7 │ life-peg-observer        │ fork    │ online │ 0        │
│  1 │ life-validator-dashboard │ fork    │ online │ 19       │
└────┴──────────────────────────┴─────────┴────────┴──────────┘
```

Effective configuration of the running app, read from `pm2 jlist` and `/proc/<pid>`:

| pm2 field | live value |
|---|---|
| `pm_exec_path` | `/root/scratch/validator_c2/validator_daemon.py` |
| `pm_cwd` | `/root/scratch/validator_c2` |
| `exec_interpreter` | `/root/life-validator/.venv/bin/python3` |
| `exec_mode` | `fork_mode` |
| `args` | *(none)* |
| `env_file` | **`None`** — see note below |
| `autorestart` | `true` |
| `max_restarts` | `20` |
| `exp_backoff_restart_delay` | `5000` |
| `watch` | `false` |
| `log_date_format` | `YYYY-MM-DD HH:mm:ss` |

Actual process command line (`/proc/<pid>/cmdline`):

```
/root/life-validator/.venv/bin/python3 /root/scratch/validator_c2/validator_daemon.py
```

Logs: `/root/.pm2/logs/life-validator-c2-out.log` and `-error.log`.

### Two important deployment facts

1. **`env_file` is `None`.** The daemon does *not* read a `.env` through pm2. All
   configuration was **exported into the shell** that ran `pm2 start`, and pm2 captured
   that environment. `pm2 restart` reuses the captured copy; changing a variable requires
   `pm2 delete` + re-`start` from a shell with the new value exported (or
   `pm2 restart life-validator-c2 --update-env`).
2. **`start_validator.sh` is not what starts this process.** The committed wrapper is:

   ```bash
   #!/bin/bash
   cd /tmp/validator
   source .venv/bin/activate
   python3 validator_daemon.py
   ```

   It points at `/tmp/validator`, a *different, older* checkout. The live C2 validator runs
   from `/root/scratch/validator_c2` under pm2 with an absolute-path interpreter. The
   wrapper is kept for the single-checkout/`install.sh` layout described in §8.

### `install.sh` describes a different deployment

The committed `install.sh` is the **public onboarding installer** and is kept unchanged.
It runs the validator as a **Docker container** (`ghcr.io/life-compute/validator:latest`,
`docker run -d --name life-compute-validator --restart unless-stopped --gpus all`) with
config bind-mounted from `~/.life-compute`.

That is *not* how this rig runs. The live rig uses a bare-metal venv + pm2 + a pip-installed
Boltz (§5), with no container involved. Section 7 documents the live path; use `install.sh`
only if you want the containerised onboarding flow.

### `ecosystem.config.js`

The committed ecosystem file defines `life-validator` (the pre-coordinator app) and
`life-validator-dashboard`. The live `life-validator-c2` app was **started from the command
line, not from this file**, so its settings above take precedence over what the file says.

---

## 2. Environment variables — NAMES ONLY

Read from `/proc/<pid>/environ` of the running daemon. Values shown only where they are
non-secret operational settings; everything identity- or endpoint-bearing is `XXXX`.

| Variable | Live value | Meaning |
|---|---|---|
| `COORDINATOR_URL` | `XXXX` | Coordinator API base URL |
| `VALIDATOR_KEYPAIR` | `XXXX` | **Path** to the validator wallet JSON. Never the key itself |
| `MSA_DIR` | `/mnt/life-data/msa_files` | a3m MSA library (fail-closed input) |
| `WORK_DIR` | `/root/scratch/validator_c2` | Checkout root; `output/` is written here |
| `BOLTZ_SEED` | `68` | Must match the miner seed |
| `NUM_SUBSAMPLED_MSA` | `1024` | MSA depth cap; deeper OOMs an 8 GB RTX 4060 |
| `POLL_SECONDS` | `30` | Coordinator poll interval |
| `HTTP_TIMEOUT` | `30` | Per-request HTTP timeout (s) |
| `READ_MAX_ATTEMPTS` | `5` | Capped backoff attempts on 5xx |
| `MAX_ITEM_ATTEMPTS` | `6` | Local per-result attempt cap |
| `RESCORE_TIMEOUT_S` | `1200` | Re-score abandoned past this (contract: 20 min) |
| `PYTHONUNBUFFERED` | `1` | Line-flushed pm2 logs |
| `PYTHONDONTWRITEBYTECODE` | `1` | No `__pycache__` writes |
| `VIRTUAL_ENV` | `/root/life-validator/.venv` | Active venv |
| `NODE_ENV` | `production` | Set by pm2 |

Additional names the code accepts but which are **not set live** (defaults in
`coordinator_client/config.py` apply): `WORKER_NAME`, `PROGRESS_DB`, `VERDICT_LOG`,
`READ_BACKOFF_BASE`, `READ_BACKOFF_CAP`, `GPU_BIAS_PATH`, `GPU_BIAS_MIN_SAMPLES`,
`BIAS_FACTOR_LO`, `BIAS_FACTOR_HI`, `COORDINATOR_USER_AGENT`, `MINER_GPU_MODEL`.

Names used by the legacy on-chain path / `.env.example` only: `PROGRAM_ID`, `SOLANA_RPC`,
`PAYER_KEYPAIR`, `TARGETS_URL`, `ANCHOR_DIR`, `MINER_WALLET`.

> The keypair is referenced **by path only**. `coordinator_client/signing.Signer` reads it
> once at startup; it is never logged and never passed in argv. `config.host_only()` strips
> paths and query strings from any URL before it reaches a log line.

---

## 3. Python

- Interpreter: **Python 3.10.12** (`/root/life-validator/.venv/bin/python3`, real exe
  `/usr/bin/python3.10`)
- Venv: `/root/life-validator/.venv` — note it lives **outside** the code checkout
- System python3 on the rig is 3.11.16 and is *not* used by the validator

### `pip freeze` of the live venv (113 packages)

```
aiohappyeyeballs==2.7.1
aiohttp==3.14.3
aiosignal==1.4.0
anchorpy==0.20.1
anchorpy-core==0.2.0
antlr4-python3-runtime==4.9.3
anyio==4.14.2
async-timeout==5.0.1
attrs==26.1.0
base58==2.1.1
based58==0.1.1
biopython==1.84
boltz==2.2.1
borsh-construct==0.1.0
certifi==2026.7.22
charset-normalizer==3.5.0
chembl-structure-pipeline==1.2.2
click==8.1.7
construct==2.10.68
construct-typing==0.5.6
cuda-bindings==13.3.1
cuda-pathfinder==1.6.0
cuda-toolkit==13.0.3.0
dm-tree==0.1.8
docker-pycreds==0.4.0
einops==0.8.0
einx==0.3.0
exceptiongroup==1.3.1
fairscale==0.4.13
filelock==3.32.2
frozendict==2.4.7
frozenlist==1.8.0
fsspec==2026.7.0
gemmi==0.6.5
gitdb==4.0.12
GitPython==3.1.59
h11==0.16.0
httpcore==1.0.9
httpx==0.28.1
hydra-core==1.3.2
idna==3.18
ihm==2.11
Jinja2==3.1.6
joblib==1.5.3
jsonalias==0.1.1
lightning-utilities==0.15.3
llvmlite==0.44.0
MarkupSafe==3.0.3
mashumaro==3.14
modelcif==1.2
more-itertools==8.14.0
mpmath==1.3.0
msgpack==1.2.1
multidict==6.7.1
networkx==3.4.2
numba==0.61.0
numpy==1.26.4
nvidia-cublas==13.1.1.3
nvidia-cuda-cupti==13.0.85
nvidia-cuda-nvrtc==13.0.88
nvidia-cuda-runtime==13.0.96
nvidia-cudnn-cu13==9.20.0.48
nvidia-cufft==12.0.0.61
nvidia-cufile==1.15.1.6
nvidia-curand==10.4.0.35
nvidia-cusolver==12.0.4.66
nvidia-cusparse==12.6.3.3
nvidia-cusparselt-cu13==0.8.1
nvidia-nccl-cu13==2.29.7
nvidia-nvjitlink==13.3.33
nvidia-nvshmem-cu13==3.4.5
nvidia-nvtx==13.0.85
omegaconf==2.3.1
packaging==26.3
pandas==2.3.3
pillow==12.3.0
platformdirs==4.11.2
propcache==0.5.2
protobuf==5.29.6
psutil==7.2.2
py-spy==0.4.2
pyflakes==3.4.0
pyheck==0.1.5
python-dateutil==2.9.0.post0
pytorch-lightning==2.5.0
pytz==2026.3.post1
PyYAML==6.0.2
rdkit==2024.9.4
requests==2.32.3
scikit-learn==1.6.1
scipy==1.13.1
sentry-sdk==2.67.1
setproctitle==1.3.7
six==1.17.0
smmap==5.0.3
solana==0.34.0
solders==0.21.0
sumtypes==0.1a6
sympy==1.14.0
threadpoolctl==3.6.0
toml==0.10.2
toolz==0.11.2
torch==2.13.0
torchmetrics==1.9.0
tqdm==4.70.0
triton==3.7.1
types-requests==2.33.0.20260712
typing_extensions==4.16.0
tzdata==2026.3
urllib3==2.7.0
wandb==0.18.7
websockets==10.4
yarl==1.24.5
```

---

## 4. Node

- `node v26.7.0`, `npm 11.19.0`
- Node is used only by the sidecars — `dashboard/server.cjs` (pm2 `life-validator-dashboard`,
  `DASHBOARD_PORT=3002`) and the peg observer config. The validator daemon itself is pure
  Python.
- `dashboard/dist/` is committed prebuilt, so a dashboard run needs no `npm install`.

---

## 5. How Boltz is run

**Local pip install — no Docker.** `docker` exists on the rig but the validator does not
use it; the repo `Dockerfile` is not part of the live path.

- `boltz==2.2.1` installed into the venv at
  `/root/life-validator/.venv/lib/python3.10/site-packages/boltz`
- The validator calls the **Python API in-process**, not a CLI subprocess:
  `from boltz.main import predict` (`validator_daemon.py`)
- `coordinator_client/rescore.py` puts the invocation behind a `BoltzRunner` Protocol so
  tests can substitute a mock; `coordinator_client/boltzspec.py` validates every token
  against the pinned `boltz predict` option surface and fails closed on anything 2.2.1
  would reject.
- Inference settings pinned to match the miner: `_RECYCLING_STEPS=1`, `_SAMPLING_STEPS=25`,
  `_DIFFUSION_SAMPLES=1`, `_SAMPLING_STEPS_AFF=25`, `_DIFFUSION_SAMPLES_AFF=1`,
  `BOLTZ_SEED=68`, `_NUM_SUBSAMPLED_MSA=1024`.
- CRISPR path (`run_boltz2_crispr_iptm`) runs Boltz **structure-only** (no affinity block)
  on a 3-chain complex (Cas9 protein / spacer+scaffold RNA / DNA target), reads top-level
  `iptm`, and converts via `-6.0 - 3.0 × iptm`. Scratch dirs are
  `/tmp/life-validator-crispr-<uuid>`.
- GPU on this rig: **NVIDIA GeForce RTX 4060 (8 GB)** — the memory limit that forces the
  1024 MSA cap.

---

## 6. Large files downloaded on first run

### Boltz model weights — ~7.6 GB in `~/.boltz`

Downloaded automatically by `boltz.main` on first predict:

| File | Size | Source |
|---|---|---|
| `boltz2_conf.ckpt` | 2.29 GB | `https://model-gateway.boltz.bio/boltz2_conf.ckpt`, falling back to `https://huggingface.co/boltz-community/boltz-2/resolve/main/boltz2_conf.ckpt` |
| `boltz2_aff.ckpt` | 2.06 GB | `https://model-gateway.boltz.bio/boltz2_aff.ckpt`, falling back to the same HF repo |
| `mols.tar` (+ extracted `mols/`) | 1.86 GB | `https://huggingface.co/boltz-community/boltz-2/resolve/main/mols.tar` |
| `ccd.pkl` | — | `https://huggingface.co/boltz-community/boltz-1/resolve/main/ccd.pkl` |

### MSA library — 17 GB, 1964 `.a3m` files in `/mnt/life-data/msa_files`

Not downloaded by the daemon. Fetched ahead of time by `scripts/download_all_msas.py`
(in the operator's toolbox, not in this repo) from **ColabFold** `https://api.colabfold.com`,
with sequences from `https://rest.uniprot.org/uniprotkb/{id}.fasta`. It combines the
uniref and bfd/env a3m from each result tar and writes `{UniProt_ID}.a3m`.

`MSA_DIR` is a **fail-closed** input: if the directory is missing, `rescore.msa_dir_ok`
stops everything from being scored rather than silently falling back to single-sequence
mode.

### Targets

`targets.json` is pulled from
`https://raw.githubusercontent.com/life-compute/targets/master/targets.json` (`TARGETS_URL`).

---

## 7. Start the validator from scratch on a clean machine

```bash
# 1. System prerequisites: NVIDIA driver + CUDA-capable GPU (>=8 GB), Python 3.10, Node 20+
sudo apt update && sudo apt install -y python3.10 python3.10-venv git curl
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash - && sudo apt install -y nodejs
sudo npm install -g pm2

# 2. Get the code
git clone https://github.com/life-compute/validator.git /opt/life-validator
cd /opt/life-validator

# 3. Virtualenv + dependencies (Python 3.10 specifically — torch/boltz wheels)
#    NOTE: this repo has no requirements.txt. The live venv was built by installing
#    boltz and the Solana stack directly; pip resolved the rest. The exact pinned
#    set that is running is the pip freeze in section 3 above.
python3.10 -m venv .venv
./.venv/bin/python3 -m pip install --upgrade pip
./.venv/bin/python3 -m pip install boltz==2.2.1 solana==0.34.0 anchorpy==0.20.1 \
    base58==2.1.1 biopython==1.84 requests==2.32.3 websockets==10.4
# To reproduce the live venv byte-for-byte, save section 3 as requirements.txt and:
#   ./.venv/bin/python3 -m pip install -r requirements.txt

# 4. Wallet — generate or install the validator keypair (NEVER commit this file)
mkdir -p ~/.life-compute && chmod 700 ~/.life-compute
solana-keygen new -o ~/.life-compute/wallet.json    # or copy an existing keypair in
chmod 600 ~/.life-compute/wallet.json

# 5. MSA library (17 GB) — must exist before scoring, fail-closed
sudo mkdir -p /mnt/life-data/msa_files
python3 scripts/download_all_msas.py --out /mnt/life-data/msa_files

# 6. Boltz weights (~7.6 GB) — downloaded automatically on the first predict.
#    To pre-warm instead of paying the cost on the first real job:
./.venv/bin/python3 -c "from boltz.main import download_boltz2; from pathlib import Path; \
    import os; p=Path(os.path.expanduser('~/.boltz')); p.mkdir(exist_ok=True); download_boltz2(p)"

# 7. Export configuration. pm2 captures this environment at start time —
#    there is no env_file. Replace every XXXX.
export COORDINATOR_URL=XXXX
export VALIDATOR_KEYPAIR=$HOME/.life-compute/wallet.json
export MSA_DIR=/mnt/life-data/msa_files
export WORK_DIR=/opt/life-validator
export BOLTZ_SEED=68
export NUM_SUBSAMPLED_MSA=1024
export POLL_SECONDS=30
export HTTP_TIMEOUT=30
export READ_MAX_ATTEMPTS=5
export MAX_ITEM_ATTEMPTS=6
export RESCORE_TIMEOUT_S=1200
export PYTHONUNBUFFERED=1
export PYTHONDONTWRITEBYTECODE=1

# 8. Start under pm2, exactly as the live rig does
pm2 start validator_daemon.py \
  --name life-validator-c2 \
  --interpreter /opt/life-validator/.venv/bin/python3 \
  --cwd /opt/life-validator \
  --max-restarts 20 \
  --exp-backoff-restart-delay 5000 \
  --no-autorestart=false

# 9. Optional dashboard sidecar (port 3002, prebuilt dist/ is committed)
pm2 start dashboard/server.cjs --name life-validator-dashboard

# 10. Persist across reboot, then watch it come up
pm2 save
pm2 startup
pm2 logs life-validator-c2 --lines 50
```

### Verify it is healthy

```bash
pm2 describe life-validator-c2 | grep -E 'status|script path|exec cwd|interpreter'
ls /mnt/life-data/msa_files | wc -l        # expect ~1964 .a3m files
du -sh ~/.boltz                            # expect ~7.6G
nvidia-smi                                 # GPU visible to the process
```

### Run the test suite

```bash
./run_tests.sh          # pytest.ini pins the config
```

---

## 8. Things that are intentionally NOT in this repo

`.env` and any wallet/keypair JSON, `output/` (sqlite progress DB, verdict and audit
JSONL), `payout_state/`, `__pycache__/`, `.venv/` and `.venv-test/`, pm2 logs, Boltz
weights (`~/.boltz`), and the MSA library (`/mnt/life-data/msa_files`). See `.gitignore`.
