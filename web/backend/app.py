"""
FastAPI backend for the IBM pricing scripts.

Each endpoint runs the newest script for that service (unchanged), feeds the
form values into its input() prompts, and returns the printed output plus the
key totals parsed out of it.

Run:  uvicorn app:app --reload --port 8010   (from this folder)
"""
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[2]          # .../curl for IBM
RUNNER = Path(__file__).resolve().parent / "runner.py"

# Newest version of each script. Change these to try another version.
SCRIPTS = {
    "vpc": ROOT / "VPC" / "profile_selection27.py",
    "baremetal": ROOT / "Bare metal" / "profile_selection10.py",
    "storage": ROOT / "Storage" / "profile_selection3.py",
}

TIMEOUT_SECONDS = 300

app = FastAPI(title="IBM Cloud pricing")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5180", "http://127.0.0.1:5180"],
    allow_methods=["*"],
    allow_headers=["*"],
)

Plan = Literal["general-purpose", "5iops-tier", "10iops-tier", "custom"]
Region = Field(..., pattern=r"^[a-z]{2}-[a-z]+$", examples=["us-south"])
Range = Field(..., pattern=r"^\d+(-\d+)?$", examples=["24", "64-96"])
Text = Field("", max_length=120)


# ---------------------------------------------------------------- requests
class StorageRequest(BaseModel):
    region: str = Region
    plan: Plan
    volume: int = Field(..., ge=1, le=48000)


class BareMetalRequest(BaseModel):
    region: str = Region
    vcpu: str = Range
    ram: str = Range
    sap_profile: bool = False
    sap_os: bool = False
    os: str = Text
    arch: Literal["amd64", "s390x"] = "amd64"
    storage_plan: Optional[Plan] = None
    storage_volume: Optional[int] = Field(None, ge=1, le=48000)


class VpcRequest(BaseModel):
    region: str = Region
    vcpu: str = Range
    ram: str = Range
    boot_storage: int = Field(100, ge=10, le=250)
    os: str = Text
    arch: Literal["amd64", "s390x"] = "amd64"
    sap_profile: bool = False
    sap_image: bool = False
    attached_plan: Optional[Plan] = None
    attached_gb: Optional[int] = Field(None, ge=1, le=48000)


# ---------------------------------------------------------------- helpers
def _clean(value) -> str:
    """One answer per line: never let a value spill into the next prompt."""
    return re.sub(r"[\r\n]+", " ", str(value)).strip()


def run_script(key: str, answers: list) -> dict:
    stdin = "".join(_clean(a) + "\n" for a in answers)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    try:
        proc = subprocess.run(
            [sys.executable, str(RUNNER), str(SCRIPTS[key])],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=TIMEOUT_SECONDS,
            env=env,
        )
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
        return {"ok": False, "output": out,
                "error": f"Script took longer than {TIMEOUT_SECONDS}s and was stopped."}

    output = proc.stdout
    if proc.stderr.strip():
        output += "\n--- stderr ---\n" + proc.stderr
    errors = [ln.strip() for ln in proc.stdout.splitlines() if "❌" in ln]
    error = None
    if proc.returncode != 0:
        last = proc.stderr.strip().splitlines()[-1:] or ["unknown error"]
        error = errors[-1] if errors else last[0]
    return {"ok": proc.returncode == 0, "output": output, "error": friendly_error(error),
            "warnings": errors if proc.returncode == 0 else []}


# Known failures → a short message the person can act on.
_KNOWN_ERRORS = [
    ("BXNIM0415E", "IBM rejected the API key (it was deleted, expired, or mistyped). "
                   "Create a new key in IBM Cloud → Manage → Access (IAM) → API keys, put it in "
                   "IBM_CLOUD_API_KEY in the .env files in VPC, Bare metal and Storage, then try again."),
    ("IBM_CLOUD_API_KEY not found", "No IBM_CLOUD_API_KEY in that folder's .env file."),
    ("NameResolutionError", "Couldn't reach cloud.ibm.com (network or DNS problem). Check your internet connection."),
    ("ConnectionError", "Couldn't connect to IBM Cloud. Check your internet connection."),
]


def friendly_error(error):
    if not error:
        return error
    for needle, message in _KNOWN_ERRORS:
        if needle in error:
            return message
    return error


def _find(pattern: str, text: str, group: int = 1):
    m = re.search(pattern, text)
    return m.group(group).strip() if m else None


def _num(s):
    return float(s.replace(",", "")) if s else None


def yn(flag: bool, yes="y", no="n") -> str:
    return yes if flag else no


# ---------------------------------------------------------------- endpoints
@app.get("/api/health")
def health():
    return {"ok": True, "scripts": {k: str(v.relative_to(ROOT)) for k, v in SCRIPTS.items()}}


@app.post("/api/storage")
def storage(req: StorageRequest):
    res = run_script("storage", [req.region, req.plan, req.volume])
    out = res["output"]
    res["summary"] = {
        "monthly": _num(_find(r"Total Cost : ([\d.,]+)", out)),
        "hourly": _num(_find(r"Hourly Cost: ([\d.]+)", out)),
        "currency": _find(r"Total Cost : [\d.,]+ (\w+)", out),
    }
    if "VALIDATION ERROR" in out or "ERROR OCCURRED" in out:
        res["ok"] = False
        res["error"] = friendly_error(out.strip().splitlines()[-1])
    return res


@app.post("/api/baremetal")
def baremetal(req: BareMetalRequest):
    answers = [req.region, req.vcpu, req.ram,
               yn(req.sap_profile), yn(req.sap_os),
               req.os, req.arch,
               "n"]  # "Show raw metrics?"
    if req.storage_plan and req.storage_volume:
        # If the script rejects the size it asks "Try again?" — answer no.
        answers += [req.storage_plan, req.storage_volume, "n"]
    else:
        # The script always asks for storage; give an invalid plan then decline retry.
        answers += ["none", "0", "n"]

    res = run_script("baremetal", answers)
    out = res["output"]
    res["summary"] = {
        "profile": _find(r"COST SUMMARY[\s\S]*?\n  Profile {4}(\S+)", out),
        "hourly": _num(_find(r"Total hourly\s+\$([\d.,]+)/hr", out)),
        "monthly": _num(_find(r"Total monthly \(~730 hrs\)\s+\$([\d.,]+)", out)),
        "storage_monthly": _num(_find(r"BLOCK STORAGE COST\n-+\n💰 Total Cost : ([\d.,]+)", out)),
        "grand_total": _num(_find(r"Final cost totally with storage ==>\n.*= \$([\d.,]+)", out)),
        "currency": _find(r"Currency\s+(\w+)", out),
    }
    return res


@app.post("/api/vpc")
def vpc(req: VpcRequest):
    answers = [req.region, req.vcpu, req.ram, req.boot_storage,
               req.os, req.arch,
               yn(req.sap_profile, "yes", "no"), yn(req.sap_image, "yes", "no")]
    if req.attached_plan and req.attached_gb:
        answers += [req.attached_plan, req.attached_gb]
    else:
        answers += [""]  # blank = skip attached volume

    res = run_script("vpc", answers)
    out = res["output"]
    res["summary"] = {
        "profile": _find(r"SELECTED PROFILE: (\S+)", out),
        "image": _find(r"SELECTED IMAGE: (.+)", out),
        "hourly": _num(_find(r"Total hourly\s+\$([\d.,]+)/hr", out)),
        "monthly": _num(_find(r"Total estimated cost\s+\$\s*([\d.,]+)/mo", out)),
        "subtotal": _num(_find(r"Subtotal\s+\$\s*([\d.,]+)/mo", out)),
        "discount": _num(_find(r"Sustained usage discount\s+\$\s*(-?[\d.,]+)", out)),
        "currency": _find(r"Currency\s+(\w+)", out),
    }
    return res
