# IBM Cloud pricing scripts: VPC, Bare Metal and Storage

Python scripts that call the IBM Cloud APIs to pick the right server profile for a requested size (vCPU, RAM, OS, SAP) and work out its cost. A small web app (FastAPI + React) puts a form in front of the scripts.

## Folders

| Folder | What it holds |
| --- | --- |
| `VPC/` | Virtual server (VSI) profile selection and pricing. `profile_selection27.py` is the newest version. |
| `Bare metal/` | Bare metal server profile selection and pricing. `profile_selection10.py` is the newest version. |
| `Storage/` | Block storage pricing. `profile_selection3.py` is the newest version. |
| `web/backend/` | FastAPI app that runs the newest script for each service and returns its output. |
| `web/frontend/` | React (Vite) form that talks to the backend. |

The numbered `profile_selectionN.py` files are earlier versions, kept for reference.

## Setup

You need Python 3.12 and Node.js 18 or later.

### 1. Add your IBM Cloud API key

Make a `.env` file in each of `VPC/`, `Bare metal/` and `Storage/`:

```bash
export IBM_CLOUD_API_KEY=your-api-key
```

`VPC/.env` can also hold `IBM_BSS` (billing account ID) and `IBM_CTX` (account context).

`.env` files are listed in `.gitignore`. Never commit them.

### 2. Install the Python packages

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r web/backend/requirements.txt
```

## Running a script from the terminal

Each script asks its questions one at a time:

```bash
cd VPC
python profile_selection27.py
```

```
Region (e.g. us-south): us-south
vCPU: 34
RAM (GB): 22
Storage (GB): 100
OS (e.g. rhel / ubuntu / Red Hat Enterprise Linux for SAP): rhel
...
✅ SELECTED PROFILE
  Name             : ...
```

Ranges such as `64-96` are accepted for vCPU and RAM in the Bare Metal script.

## Running the web app

Start the backend (port 8010):

```bash
cd web/backend
uvicorn app:app --reload --port 8010
```

In a second terminal, start the frontend (port 5180):

```bash
cd web/frontend
npm install
npm run dev
```

Open http://localhost:5180. The frontend forwards `/api/*` calls to the backend.

### API endpoints

| Method | Path | Runs |
| --- | --- | --- |
| GET | `/api/health` | Health check |
| POST | `/api/vpc` | `VPC/profile_selection27.py` |
| POST | `/api/baremetal` | `Bare metal/profile_selection10.py` |
| POST | `/api/storage` | `Storage/profile_selection3.py` |

To try a different script version, change the `SCRIPTS` paths in `web/backend/app.py`.
