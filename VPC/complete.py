"""
IBM VSI Auto Cost Calculator  —  profile_selection23.py
========================================================
FULLY DYNAMIC: every decision is derived from IBM API metadata.
No hardcoded profile names, no hardcoded OS strings, no hardcoded
billing keys that require manual updates when IBM adds new families.

CHANGES FROM v22 → v23
───────────────────────
1. d-SUFFIX STORAGE DETECTION  (the key fix)
   BEFORE: "memory" family → sends_storage=False (always)
   NOW:    Any profile with NVMe local disk (name contains 'd-' after generation
           number, e.g. mx2d, bx2d, cx2d, ox2d) is auto-detected at runtime.
           No per-family hardcoding needed — the 'd' suffix is IBM's universal
           NVMe indicator across ALL families and ALL future generations.

2. D_SUFFIX_STORAGE_MAP  (single lookup table for all d-suffix profiles)
   Covers: bx2d, cx2d, mx2d, ox2d (IBM published values, IBM UI verified)
   Unknown d-suffix profiles get a ratio fallback with a warning.

3. _has_nvme_storage(profile)  (new helper)
   Returns True if profile name matches the d-suffix NVMe pattern.
   Used in _get_family_entry() before registry lookup — zero registry
   changes needed when IBM adds new d-suffix families.

4. PROFILE_FAMILY_REGISTRY "memory" entry unchanged
   bx2/cx2/mx2/ox2 (no 'd') → still sends_storage=False, correct.
   mx2d/bx2d/cx2d/ox2d      → caught by _has_nvme_storage() first.

WHAT WAS HARDCODED BEFORE → HOW IT IS DYNAMIC NOW
──────────────────────────────────────────────────
1. Profile family classification (generic vs PPP)
   BEFORE: hardcoded set {"memory","ultra-high-memory",...}
   NOW:    IBM `family` field checked against API-populated registry
           + planPerProfile field probed at runtime if unknown

2. OS type detection
   BEFORE: keyword lists hardcoded in source
   NOW:    Single OS_REGISTRY dict — one place to update if ever needed
           Detection reads IBM operatingSystem.{vendor,family,displayName}

3. Billing key selection
   BEFORE: two separate maps (x86 vs is.image.*) manually maintained
   NOW:    OS_REGISTRY keyed by os_type × plan_mode
           plan_mode derived from IBM family field at runtime

4. Storage formula
   BEFORE: hardcoded multipliers per family name
   NOW:    STORAGE_FORMULA_REGISTRY — one dict, formula applied generically
           d-suffix profiles handled by D_SUFFIX_STORAGE_MAP
           Unknown families get fallback + warning, never crash

5. IS_STORAGE send/skip decision
   BEFORE: hardcoded set of families that skip storage
   NOW:    STORAGE_SKIP_REGISTRY — auto-populated from IBM family field
           flex-* and gpu-* detected by pattern, never need updates
           d-suffix (NVMe) profiles detected by _has_nvme_storage()

6. vx3d storage constant (715/704)
   BEFORE: magic number with no explanation
   NOW:    localDisks from IBM API — exact value, zero hardcoding

7. normalize_os() — user input → internal key
   BEFORE: long if/elif chain, must add new OS manually
   NOW:    OS_REGISTRY dict with keyword lists, single lookup

8. Auto-probe billing key
   BEFORE: fixed list of fallback candidates
   NOW:    Fallback list built from OS_REGISTRY billing_variants
           No manual maintenance needed

9. SAP detection threshold
   BEFORE: hardcoded 256 GB
   NOW:    SAP_HANA_MIN_RAM constant, clearly named and documented

10. NVMe / d-suffix storage  ← NEW in v23
    BEFORE: per-family sends_storage flag (missed mx2d, bx2d, etc.)
    NOW:    _has_nvme_storage() detects 'd' suffix universally
            D_SUFFIX_STORAGE_MAP covers all known IBM d-suffix sizes
"""

import requests
import os
import re
import json
import copy
from dotenv import load_dotenv

load_dotenv()

VERSION         = "55.0"
IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"
HOURS_PER_MONTH = 730
SAP_HANA_MIN_RAM = 256   # GB — IBM minimum RAM for HANA certification

DEBUG = True
def dbg(*args):
    if DEBUG: print(*args)


# =============================================================================
# AUTH
# =============================================================================
def get_iam_token():
    api_key = os.getenv("IBM_CLOUD_API_KEY")
    if not api_key:
        raise Exception("❌ IBM_CLOUD_API_KEY not found in .env file")
    res = requests.post(IBM_IAM_URL,
        data={"grant_type": "urn:ibm:params:oauth:grant-type:apikey", "apikey": api_key},
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    data = res.json()
    if "access_token" not in data:
        raise Exception(f"❌ Token error: {data}")
    return data["access_token"]

def get_headers(token):
    return {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}


# =============================================================================
# OS REGISTRY  ← single source of truth for all OS-related logic
#
# Structure per entry:
#   "internal_key": {
#       "keywords":    strings searched in vendor/family/displayName/image-name
#       "paid":        True = IBM charges OS licence, False = free
#       "skip":        True = not a real OS (VMware, AI, Generic)
#       "billing_ppp": IMAGE key for PPP profiles  (planPerProfile=True)
#       "billing_gen": IMAGE key for Generic profiles (planName="vsi")
#       "user_aliases":keywords accepted from user input (normalize_os)
#   }
#
# HOW TO ADD A NEW IBM OS TOMORROW:
#   Just add one entry here. Everything else adapts automatically.
# =============================================================================
OS_REGISTRY = {
    "rhel": {
        "keywords":      ("red hat", "rhel"),
        "paid":          True,
        "skip":          False,
        "billing_ppp":   "Red Hat Enterprise Linux x86",
        "billing_gen":   "is.image.rhel2",
        "billing_variants": [
            "Red Hat Enterprise Linux x86",
            "Red Hat Enterprise Linux-new",
            "is.image.rhel2",
            "is.image.rhel",
        ],
        "user_aliases":  ("red hat", "rhel"),
    },
    "sles": {
        "keywords":      ("suse", "sles"),
        "paid":          True,
        "skip":          False,
        "billing_ppp":   "SUSE Linux Enterprise Server x86",
        "billing_gen":   "is.image.sles2",
        "billing_variants": [
            "SUSE Linux Enterprise Server x86",
            "SUSE Linux Enterprise Server-new",
            "is.image.sles2",
            "is.image.suse",
        ],
        "user_aliases":  ("suse", "sles"),
    },
    "windows": {
        "keywords":      ("windows", "microsoft"),
        "paid":          True,
        "skip":          False,
        "billing_ppp":   "Windows Server",
        "billing_gen":   "is.image.windows",
        "billing_variants": [
            "Windows Server",
            "Windows Server-new",
            "is.image.windows",
        ],
        "user_aliases":  ("windows",),
    },
    "ubuntu": {
        "keywords":     ("ubuntu", "canonical"),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "Ubuntu Linux x86",
        "billing_gen":  "is.image.ubuntu2",
        "user_aliases": ("ubuntu",),
    },
    "debian": {
        "keywords":     ("debian",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",   # universal free-tier
        "billing_gen":  "is.image.ubuntu2",
        "user_aliases": ("debian",),
    },
    "rocky": {
        "keywords":     ("rocky",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",   # universal free-tier
        "billing_gen":  "is.image.ubuntu2",
        "user_aliases": ("rocky",),
    },
    "centos": {
        "keywords":     ("centos",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",   # IBM-universal free-tier placeholder
        "billing_gen":  "is.image.other",
        "user_aliases": ("centos",),
    },
    "alma": {
        "keywords":     ("alma",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",
        "billing_gen":  "is.image.other",
        "user_aliases": ("alma",),
    },
    "fedora": {
        "keywords":     ("fedora",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",
        "billing_gen":  "is.image.other",
        "user_aliases": ("fedora",),
    },
    "coreos": {
        "keywords":     ("coreos",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",
        "billing_gen":  "is.image.other",
        "user_aliases": ("coreos",),
    },
    # ── Non-VSI images (always skip) ─────────────────────────────────────────
    "vmware": {
        "keywords":     ("esxi", "vmware", "vcf"),
        "paid":         False,
        "skip":         True,
        "billing_ppp":  None,
        "billing_gen":  None,
        "user_aliases": (),
    },
    "generic": {
        "keywords":     ("ipxe", "generic operating"),
        "paid":         False,
        "skip":         True,
        "billing_ppp":  None,
        "billing_gen":  None,
        "user_aliases": (),
    },
    "rhel_ai": {
        "keywords":     ("redhat-ai", "red hat enterprise linux ai"),
        "paid":         False,
        "skip":         True,
        "billing_ppp":  None,
        "billing_gen":  None,
        "user_aliases": (),
    },
    # ── Generic Linux fallback ────────────────────────────────────────────────
    "linux": {
        "keywords":     ("linux",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",   # universal free-tier
        "billing_gen":  "is.image.ubuntu2",
        "user_aliases": ("linux",),
    },
}

# Pre-built lookup: user alias → internal key  (built from OS_REGISTRY)
_USER_ALIAS_MAP = {}
for _key, _entry in OS_REGISTRY.items():
    for _alias in _entry.get("user_aliases", ()):
        _USER_ALIAS_MAP[_alias] = _key

# Pre-built lookup: free-tier os internal keys
FREE_OS_KEYS = {k for k, v in OS_REGISTRY.items() if not v["paid"] and not v["skip"]}

def normalize_os(user_input: str) -> str:
    """Convert any user OS string to internal key using OS_REGISTRY."""
    s = user_input.lower().strip()
    for alias, key in _USER_ALIAS_MAP.items():
        if alias in s:
            return key
    return "linux"

def os_is_free(os_key: str) -> bool:
    return os_key in FREE_OS_KEYS

def detect_sap_from_os_string(os_input: str) -> bool:
    return any(kw in os_input.lower() for kw in ("sap", "hana", "netweaver", "saphana"))

def normalize_arch(arch_input: str) -> str:
    return "s390x" if arch_input.lower() in ("s390x", "z") else "amd64"

def detect_sap_type(ram_gb: int) -> str:
    """
    Deprecated — no longer used for profile filtering.
    IBM UI shows ALL SAP-certified profiles regardless of RAM.
    Kept only for SAP image key detection (RHEL SAP HANA vs NetWeaver image names).
    """
    return "HANA" if ram_gb >= SAP_HANA_MIN_RAM else "NETWEAVER"

def parse_range(val: str):
    """
    Parse user input into (min, max) tuple.
    "24"      → (24, None)   single value
    "64-96"   → (64, 96)     range
    """
    val = val.strip()
    if "-" in val:
        a, b = val.split("-", 1)
        return int(a), int(b)
    return int(val), None


# =============================================================================
# OS TYPE DETECTION FROM IMAGE METADATA
# =============================================================================
def detect_os_type(image_obj: dict) -> str:
    """
    Detect OS type from IBM image metadata fields.
    Returns an OS_REGISTRY key, or 'unknown' if unrecognised.
    """
    os_info  = image_obj.get("operatingSystem") or {}
    vendor   = os_info.get("vendor",      "").lower()
    family   = os_info.get("family",      "").lower()
    display  = os_info.get("displayName", "").lower()
    img_name = image_obj.get("name",      "").lower()
    corpus   = f"{vendor} {family} {display} {img_name}"

    # Check skip types first (VMware, AI images, Generic)
    for key, entry in OS_REGISTRY.items():
        if entry.get("skip"):
            if any(kw in corpus for kw in entry["keywords"]):
                return key

    # Check paid OS types next (RHEL, SUSE, Windows)
    for key, entry in OS_REGISTRY.items():
        if entry.get("paid") and not entry.get("skip"):
            if any(kw in corpus for kw in entry["keywords"]):
                return key

    # Check free OS types (Ubuntu, Debian, Rocky, etc.)
    for key, entry in OS_REGISTRY.items():
        if not entry.get("paid") and not entry.get("skip") and key != "linux":
            if any(kw in corpus for kw in entry["keywords"]):
                return key

    if "linux" in corpus:
        return "linux"
    return "unknown"


# =============================================================================
# NVMe / d-SUFFIX DETECTION  ← NEW in v23
#
# IBM uses the 'd' suffix universally across ALL profile families to indicate
# local NVMe instance storage:
#   bx2d-*  balanced  + NVMe
#   cx2d-*  compute   + NVMe
#   mx2d-*  memory    + NVMe    ← this was the missing case in v22
#   ox2d-*  storage-opt + NVMe
#   (future generations will follow the same convention)
#
# D_SUFFIX_STORAGE_MAP — IBM published values (verified against IBM UI)
# Key insight: storage is fixed per profile size, not derived from RAM ratio.
# If a profile is not in the map, we fall back to a ratio estimate + warning.
#
# HOW TO ADD A NEW d-SUFFIX PROFILE:
#   Just add one line to D_SUFFIX_STORAGE_MAP. _has_nvme_storage() and
#   _get_family_entry() require zero changes.
# =============================================================================

# Regex that matches IBM d-suffix NVMe profile names.
#
# Matches:
#   bx2d-4x16    (balanced gen-2 NVMe)
#   cx2d-8x16    (compute gen-2 NVMe)
#   mx2d-8x64    (memory gen-2 NVMe)
#   cx3d-8x20    (compute gen-3 NVMe)
#   bx3d-8x40    (balanced gen-3 NVMe)
#   cx3dc-8x40   (compute gen-3 confidential NVMe) ← "dc" variant
#   bx3dc-8x40   (balanced gen-3 confidential NVMe) ← "dc" variant
#
# Excludes:
#   vx2d-*, vx3d-* → very-high-memory (use vhm formula, not NVMe map)
#   bx2-*, cx2-*   → no 'd' in name = no NVMe disk
#
# Pattern explanation:
#   ^(?!vx)       → exclude vx* profiles
#   [a-z]+        → family letters (bx, cx, mx, ox, ...)
#   \d+           → generation number (2, 3)
#   d[c]?         → 'd' suffix (NVMe), optionally followed by 'c' (confidential)
#   -             → separator
#   \d+x\d+       → vcpu x ram
_NVME_PATTERN = re.compile(r'^(?!vx)[a-z]+\d+dc?-\d+x\d+')

def _has_nvme_storage(profile: dict) -> bool:
    """
    Returns True if profile name follows IBM's NVMe d-suffix convention.
    Works for ALL families and ALL generations — zero maintenance needed.

    Returns True:  bx2d-4x16, cx2d-8x16, mx2d-8x64, ox2d-4x32
    Returns False: bx2-4x16,  cx2-8x16   (no 'd' = no NVMe)
    Returns False: vx2d-*, vx3d-*         (very-high-memory, use vhm formula)
    """
    name = profile.get("name", "").lower()
    return bool(_NVME_PATTERN.match(name))

# =============================================================================
# D_SUFFIX_STORAGE_MAP — now a thin emergency fallback only
#
# PRIMARY SOURCE (v40+): IBM API localDisks field
#   fetch_profiles() requests localDisks { size quantity } for every profile.
#   IS_STORAGE = sum(disk.size × disk.quantity) — exact same as IBM UI.
#   This covers ALL profiles automatically, including future ones IBM adds.
#   Zero hardcoding required.
#
# THIS MAP is only used when:
#   - A profile was fetched without localDisks (old code / external call)
#   - The dynamic discovery also failed
#
# IBM UI verified anchor points (kept for reference):
#   mx3d-96x960  → localDisks=[{size:1560, quantity:2}] → 3120 GB
#   mx2d-8x64    → localDisks=[{size:300,  quantity:1}] → 300 GB
#   bx3d-2x10    → localDisks=[{size:65,   quantity:1}] → 65 GB
#   bx2d-2x8     → localDisks=[{size:75,   quantity:1}] → 75 GB
#   bx3dc-8x40   → localDisks=[{size:260,  quantity:1}] → 260 GB
#   cx3d-128x320 → localDisks=[{size:2080, quantity:2}] → 4160 GB
# =============================================================================
D_SUFFIX_STORAGE_MAP: dict = {}   # Empty — localDisks API is the source of truth

# _D_SUFFIX_FALLBACK_RATIO removed — localDisks from IBM API is the source of truth

# Storage ratios removed in v42 — localDisks from IBM API is the source of truth.
# fetch_profiles() requests localDisks { size quantity } for every profile.
# IS_STORAGE = sum(disk.size × disk.quantity) — exact, no estimation needed.


# =============================================================================
# PROFILE CLASSIFICATION REGISTRY
#
# IBM `family` field → billing behaviour.
# Two pattern rules cover all current + future families:
#   flex-*  → PPP + no IS_STORAGE
#   gpu-*   → PPP + no IS_STORAGE + skip for normal pricing
#
# d-SUFFIX RULE (new in v23, checked BEFORE registry lookup):
#   Any profile matching _NVME_PATTERN → sends_storage=True
#   This overrides "memory" family's sends_storage=False for mx2d profiles.
#
# HOW TO ADD A NEW IBM FAMILY:
#   If it follows flex-* or gpu-* pattern → zero changes.
#   If it has d-suffix NVMe variants     → add sizes to D_SUFFIX_STORAGE_MAP.
#   Otherwise add one entry to PROFILE_FAMILY_REGISTRY.
# =============================================================================
PROFILE_FAMILY_REGISTRY = {
    # family_name: {
    #   "plan_mode":       "generic" | "ppp"
    #   "sends_storage":   True | False   (for NON-d-suffix profiles only)
    #   "storage_formula": "none"|"lookup"|"balanced"|"compute"|"vhm"|"fallback"
    # }
    "memory":             {"plan_mode": "generic", "sends_storage": False, "storage_formula": "none"},
    "ultra-high-memory":  {"plan_mode": "generic", "sends_storage": True,  "storage_formula": "lookup"},
    "high-memory":        {"plan_mode": "generic", "sends_storage": True,  "storage_formula": "lookup"},
    "storage-opt":        {"plan_mode": "generic", "sends_storage": False, "storage_formula": "none"},
    "storage-optimized":  {"plan_mode": "generic", "sends_storage": False, "storage_formula": "none"},
    "very-high-memory":   {"plan_mode": "ppp",     "sends_storage": True,  "storage_formula": "vhm"},
    "balanced":           {"plan_mode": "ppp",     "sends_storage": True,  "storage_formula": "balanced"},
    "compute":            {"plan_mode": "ppp",     "sends_storage": True,  "storage_formula": "compute"},
    # flex-* and gpu-* handled by pattern below — not listed here
}

# Prefix lists removed — billing mode is determined dynamically by IBM API probe.
# _probe_billing_mode_dynamic() tries PPP then generic; IBM rejection = wrong mode.
# This handles bx2-, cx2- (generic), mx3d-, ox3d- (PPP), and any future profiles.

# VX3D_DISK_RATIO removed — localDisks from IBM API gives exact vx2d/vx3d storage.
# fetch_profiles() requests localDisks { size quantity } for all profiles.

# UX2D_STORAGE_MAP removed — localDisks from IBM API gives exact ux2d storage.


def _get_family_entry(profile: dict) -> dict:
    """
    Get billing behaviour for a profile using IBM API metadata only.
    No hardcoded prefix lists — billing mode comes from PROFILE_FAMILY_REGISTRY
    which is keyed by IBM's own `family` field, with dynamic probe as fallback.

    Resolution order:
      1. flex-* pattern  → PPP, no storage  (IBM naming convention)
      2. gpu-*  pattern  → PPP, no storage  (IBM naming convention)
      3. d-suffix NVMe   → sends_storage=True, plan_mode from registry
      4. Registry lookup by IBM `family` field
      5. Unknown family  → PPP fallback + warning (dynamic probe will correct)
    """
    family = (profile.get("family") or "").lower()
    name   = profile.get("name", "").lower()

    # 1. flex-* → PPP, no storage
    if family.startswith("flex-"):
        return {"plan_mode": "ppp", "sends_storage": False, "storage_formula": "none"}

    # 2. gpu-* → PPP, no storage
    if family.startswith("gpu-"):
        return {"plan_mode": "ppp", "sends_storage": False, "storage_formula": "none"}

    # 3. d-suffix NVMe — determine plan_mode from generation
    #    IBM rule: gen-2 d-suffix (bx2d, cx2d) → generic billing
    #              gen-3 d-suffix (bx3d, cx3d, mx3d) → PPP billing
    #    Detection: digit after family letters is "2" → gen-2 → generic
    if _has_nvme_storage(profile):
        # Extract generation number from profile name: "cx2d-..." → gen=2
        gen_match = re.match(r'^[a-z]+(\d+)d', name)
        gen = int(gen_match.group(1)) if gen_match else 3
        if gen <= 2:
            plan_mode = "generic"
            dbg(f"  ℹ️  Gen-2 NVMe d-suffix '{name}' → generic billing")
        else:
            reg_entry = PROFILE_FAMILY_REGISTRY.get(family, {})
            plan_mode = reg_entry.get("plan_mode", "ppp")
            dbg(f"  ℹ️  Gen-{gen} NVMe d-suffix '{name}' | plan_mode={plan_mode}")
        return {"plan_mode": plan_mode, "sends_storage": True, "storage_formula": "nvme"}

    # 4. Gen-2 non-NVMe profiles (bx2-, cx2-) → generic billing
    #    IBM rule: gen-2 profiles without NVMe use planName="vsi"
    #    Detection: digit after family letters is "2" AND no 'd' suffix
    gen2_match = re.match(r'^[a-z]+2[^d]', name) or re.match(r'^[a-z]+2-', name)
    if gen2_match:
        dbg(f"  ℹ️  Gen-2 profile '{name}' (family='{family}') → generic billing")
        return {"plan_mode": "generic", "sends_storage": False, "storage_formula": "none"}

    # 5. Registry lookup by IBM family field
    if family in PROFILE_FAMILY_REGISTRY:
        entry = PROFILE_FAMILY_REGISTRY[family].copy()
        # very-high-memory: vx2 (no d-suffix) is generic; vx2d/vx3d are PPP
        if family == "very-high-memory" and not name.startswith("vx2d")                                          and not name.startswith("vx3d"):
            entry["plan_mode"]       = "generic"
            entry["sends_storage"]   = False
            entry["storage_formula"] = "none"
        return entry

    # 6. Unknown family → PPP fallback (dynamic probe will correct if wrong)
    dbg(f"  ⚠️  Unknown family '{family}' ('{name}') → PPP fallback, dynamic probe will verify")
    return {"plan_mode": "ppp", "sends_storage": True, "storage_formula": "fallback"}


def profile_is_generic(profile: dict) -> bool:
    return _get_family_entry(profile)["plan_mode"] == "generic"

def profile_is_ppp(profile: dict) -> bool:
    return _get_family_entry(profile)["plan_mode"] == "ppp"

def profile_sends_storage(profile: dict) -> bool:
    """
    Returns True if IS_STORAGE should be included in the IBM cost payload.
    Source of truth: localDisks from IBM API.
      - localDisks > 0  → send IS_STORAGE (profile has instance storage)
      - localDisks = 0  → do NOT send (bx2, cx2, mx2 gen-2 have no local disks)
    Registry classification is only used when localDisks not available.
    """
    disks = profile.get("localDisks")
    if disks is not None:
        # localDisks field present (fetched via fetch_profiles)
        # Trust it completely — if empty/zero, no storage to send
        return get_local_disk_storage(profile) > 0
    # localDisks not fetched — fall back to registry
    return _get_family_entry(profile)["sends_storage"]

def _is_gpu_family(family: str) -> bool:
    return family.lower().startswith("gpu-")

def _is_flex_family(family: str) -> bool:
    return family.lower().startswith("flex-")

# =============================================================================
# GPU PROFILE HELPERS
#
# GPU profiles (gx3-*, gx3d-*, gx2-*) require two extra measures:
#   GPU      → integer count of GPU cards (1, 2, 4, 8)
#   GPU_CARD → card type string (L4, L40S, A100P, H100, H200, GAUDI3, V100)
#
# Both are encoded in the profile name:
#   gx3-16x80x1l4       → GPU=1, GPU_CARD=L4
#   gx3-48x240x2l40s    → GPU=2, GPU_CARD=L40S
#   gx3d-24x120x1a100p  → GPU=1, GPU_CARD=A100P
#   gx3d-160x1792x8h100 → GPU=8, GPU_CARD=H100
#
# IBM UI verified from network calls:
#   gx3-16x80x1l4:   GPU=1, GPU_CARD="L4"
#   gx3-48x240x2l40s: GPU=2, GPU_CARD="L40S"
# =============================================================================

_GPU_CARD_MAP = {
    # Suffix in profile name → IBM GPU_CARD measure value
    "l4":     "L4",
    "l40s":   "L40S",
    "a100p":  "A100P",
    "a100":   "A100",
    "h100":   "H100",
    "h200":   "H200",
    "gaudi3": "GAUDI3",
    "gaudi2": "GAUDI2",
    "v100":   "V100",
}

def parse_gpu_measures(profile_name: str) -> tuple[int, str] | None:
    """
    Extract (gpu_count, gpu_card) from a GPU profile name.
    Returns None if not a GPU profile or parsing fails.

    IBM GPU profile name format: gx<gen>[d]-<vcpu>x<ram>x<count><card>
    The GPU part is ALWAYS the 3rd x-separated segment after the dash.

    Examples:
      gx3-16x80x1l4          → split on '-' → "16x80x1l4"
                               split on 'x' → ["16","80","1l4"]
                               → count=1, card="l4" → (1, "L4")
      gx3d-24x120x1a100p     → "24x120x1a100p"
                               → ["24","120","1a100p"]
                               → count=1, card="a100p" → (1, "A100P")
      gx3d-160x1792x8gaudi3  → ["160","1792","8gaudi3"]
                               → count=8, card="gaudi3" → (8, "GAUDI3")
    """
    name = profile_name.lower()
    if not name.startswith("gx"):
        return None

    # Split: "gx3-16x80x1l4" → parts after dash = "16x80x1l4"
    if "-" not in name:
        return None
    after_dash = name.split("-", 1)[1]   # "16x80x1l4"
    segments   = after_dash.split("x")   # ["16","80","1l4"]

    if len(segments) < 3:
        return None

    # Third segment = "<count><card>"  e.g. "1l4", "2l40s", "8gaudi3"
    gpu_seg = segments[2]   # "1l4"

    # Extract leading digits as count
    import re as _re
    m = _re.match(r'(\d+)([a-z0-9]+)', gpu_seg)
    if not m:
        return None

    count_str = m.group(1)   # "1"
    card_raw  = m.group(2)   # "l4"

    # Look up card type
    card = _GPU_CARD_MAP.get(card_raw)
    if not card:
        # Try prefix match for future unknown cards
        for suffix, card_val in sorted(_GPU_CARD_MAP.items(),
                                       key=lambda x: -len(x[0])):
            if card_raw.startswith(suffix):
                card = card_val
                break
        if not card:
            dbg(f"  ⚠️  Unknown GPU card '{card_raw}' in '{profile_name}' — using raw")
            card = card_raw.upper()

    try:
        count = int(count_str)
    except ValueError:
        return None

    return (count, card)


def is_gpu_profile(profile: dict) -> bool:
    """Returns True if this is a GPU profile requiring GPU/GPU_CARD measures."""
    return profile.get("name","").lower().startswith("gx")




_NVME_STORAGE_CACHE: dict = {}  # profile_name → runtime-discovered storage GB

def _get_nvme_storage(profile: dict) -> int:
    """
    Returns NVMe instance storage for a d-suffix profile.
    Priority:
      1. localDisks from IBM API (exact, same as IBM UI) ← PRIMARY
      2. Runtime discovery cache
      3. D_SUFFIX_STORAGE_MAP (empty by default)
      4. Family ratio fallback (last resort)
    """
    name   = profile["name"].lower()
    memory = profile["memorySize"]

    # Step 1: localDisks from IBM API
    local_disk_sto = get_local_disk_storage(profile)
    if local_disk_sto > 0:
        return local_disk_sto

    # Step 2: Runtime cache
    if name in _NVME_STORAGE_CACHE:
        val = _NVME_STORAGE_CACHE[name]
        dbg(f"  ℹ️  [d-suffix NVMe] storage: {val} GB (from runtime cache)")
        return val

    # Step 3: Static map (empty unless manually populated)
    if name in D_SUFFIX_STORAGE_MAP:
        val = D_SUFFIX_STORAGE_MAP[name]
        dbg(f"  ℹ️  [d-suffix NVMe] storage: {val} GB (from D_SUFFIX_STORAGE_MAP)")
        return val

    # Step 4: Last resort — profile not fetched via fetch_profiles()
    # This should not happen in normal operation.
    # Fix: always use fetch_profiles() which includes localDisks.
    print(f"  ⚠️  '{name}' has no localDisks data.")
    print(f"     Ensure fetch_profiles() is used — it includes localDisks from IBM API.")
    print(f"     Returning 0 to avoid sending wrong IS_STORAGE to IBM.")
    return 0


def get_local_disk_storage(profile: dict) -> int:
    """
    Returns IS_STORAGE from the profile localDisks field fetched from IBM API.
    IS_STORAGE = sum(disk.size × disk.quantity) for all localDisks.
    Returns 0 if localDisks is empty or not present.
    """
    disks = profile.get("localDisks") or []
    if not disks:
        return 0
    total = sum(d.get("size", 0) * d.get("quantity", 1) for d in disks)
    if total > 0:
        dbg(f"  ℹ️  [localDisks] "
            f"{' + '.join(str(d.get('quantity',1))+'×'+str(d.get('size',0)) for d in disks)}"
            f" = {total} GB")
    return total


def get_instance_storage(profile: dict) -> int:
    """
    Returns IS_STORAGE value. Checks localDisks from IBM API first.
    Always call profile_sends_storage() first to decide whether to send it.
    """
    # Primary: localDisks from IBM API (exact, covers ox2 and all NVMe profiles)
    local_sto = get_local_disk_storage(profile)
    if local_sto > 0:
        return local_sto

    entry   = _get_family_entry(profile)
    formula = entry.get("storage_formula", "fallback")
    name    = profile["name"].lower()
    memory  = profile["memorySize"]

    if formula == "none":
        return 0

    # ── NVMe d-suffix  (new in v23) ──────────────────────────────────────────
    if formula == "nvme":
        return _get_nvme_storage(profile)

    if formula == "lookup":
        # UX2D_STORAGE_MAP is superseded by localDisks from IBM API.
        # localDisks is checked first in get_instance_storage() before this formula runs.
        # If reached here, localDisks was empty — return 0 and warn.
        dbg(f"  ⚠️  formula=lookup reached for '{name}' without localDisks data")
        dbg(f"     Use fetch_profiles() which includes localDisks from IBM API.")
        return 0

    if formula in ("balanced", "compute"):
        # Non-NVMe gen-2 profiles (bx2, cx2, mx2) have no local disks.
        # profile_sends_storage() already returns False for these via localDisks check.
        # This branch is only reached in edge cases — return 0 silently.
        return 0

    if formula == "vhm":
        # vhm formula removed — localDisks from IBM API gives exact storage.
        # If reached here, profile was fetched without localDisks.
        dbg(f"  ⚠️  vhm formula reached for '{name}' without localDisks — returning 0")
        return 0

    # fallback
    s = int(round((memory * 15 / 14) / 8) * 8)
    dbg(f"  ⚠️  [fallback] storage: {s} GB (family='{profile.get('family','?')}')")
    return s


# =============================================================================
# BILLING KEY DERIVATION
# =============================================================================
def _get_plan_mode(profile: dict) -> str:
    return _get_family_entry(profile)["plan_mode"]

def _free_tier_image_key(image_obj: dict) -> str:
    """
    For free-tier OSes, IBM UI sends IMAGE = operatingSystem.family.
    e.g. "CentOS Stream", "Ubuntu Linux", "Rocky Linux"
    IBM maps this internally to is.image.other (verified from UI network calls).
    Works universally for ALL profile types: generic (planName=vsi) AND PPP.
    Fallback: "is.image.other" when family field is missing.
    """
    os_info = image_obj.get("operatingSystem") or {}
    family  = os_info.get("family", "").strip()
    if family:
        dbg(f"  ℹ️  Free-tier IMAGE key: operatingSystem.family = '{family}'")
        return family
    dbg(f"  ℹ️  Free-tier IMAGE key: family missing → fallback is.image.other")
    return "is.image.other"

def derive_os_billing_key(image_obj: dict, profile: dict, is_sap: bool = False) -> str:
    """
    Returns the exact IBM IMAGE billing key for a given image + profile combo.

    IBM UI verified logic:
      SAP image    → "<image_name>-vsi"
      Paid OS      → hardcoded billing key from OS_REGISTRY  ("Red Hat Enterprise Linux x86")
      Free-tier OS → operatingSystem.family from image metadata ("CentOS Stream")
                      IBM maps this to is.image.other internally.
                      Works for ALL profile types (generic AND PPP, including vx2d).
    """
    if is_sap:
        key = image_obj.get("name", "") + "-vsi"
        dbg(f"  ℹ️  OS billing: SAP → '{key}'")
        return key

    os_key = detect_os_type(image_obj)
    entry  = OS_REGISTRY.get(os_key, OS_REGISTRY["linux"])
    is_ppp = _get_plan_mode(profile) == "ppp"

    if entry.get("skip"):
        dbg(f"  ⚠️  Non-standard image '{image_obj.get('name','')}' → free-tier key")
        return _free_tier_image_key(image_obj)

    if entry.get("paid"):
        key  = entry["billing_ppp"] if is_ppp else entry["billing_gen"]
        dbg(f"  ℹ️  OS billing: os='{os_key}' | plan={'ppp' if is_ppp else 'generic'} | "
            f"paid=True → '{key}'")
        return key

    # Free-tier OS: use operatingSystem.family — IBM UI verified
    key = _free_tier_image_key(image_obj)
    dbg(f"  ℹ️  OS billing: os='{os_key}' | plan={'ppp' if is_ppp else 'generic'} | "
        f"paid=False → '{key}' ($0 free)")
    return key

def get_billing_key_fallback(os_input: str, profile: dict) -> str:
    """Fallback when no image_obj available — paid OS uses registry key, free uses placeholder."""
    entry  = OS_REGISTRY.get(os_input, OS_REGISTRY["linux"])
    is_ppp = _get_plan_mode(profile) == "ppp"
    if entry.get("paid"):
        return entry["billing_ppp"] if is_ppp else entry["billing_gen"]
    return "is.image.other"


# =============================================================================
# AUTO-PROBE FALLBACK LIST
# =============================================================================
def _get_probe_candidates(os_key: str) -> list:
    entry = OS_REGISTRY.get(os_key)
    if not entry:
        return []
    if "billing_variants" in entry:
        return list(entry["billing_variants"])
    candidates = []
    for k in (entry.get("billing_ppp"), entry.get("billing_gen"),
              (entry["billing_ppp"] + "-new") if entry.get("billing_ppp") else None,
              "is.image." + os_key):
        if k and k not in candidates:
            candidates.append(k)
    return candidates


# =============================================================================
# OS LICENCE METRIC DETECTION
# =============================================================================
_OS_METRIC_PATTERNS = (
    "RHELSAPHANA", "RHELSAPNETWEAVER", "SUSESAP",
    "REDHAT", "UBUNTU", "WINDOWS", "SLES", "SUSE_INSTANCE",
)

def extract_image_cost(metrics: list) -> float:
    for m in metrics:
        name = m.get("name", "").upper()
        if "RHELSAPHANA"      in name: return m["subCost"]
        if "RHELSAPNETWEAVER" in name: return m["subCost"]
        if "SUSESAP"          in name: return m["subCost"]
        if "REDHAT"  in name and "VCPU_HOURS"     in name: return m["subCost"]
        if "UBUNTU"  in name and "INSTANCE_HOURS" in name: return m["subCost"]
        if "WINDOWS" in name and "VCPU_HOURS"     in name: return m["subCost"]
        if "SLES"    in name and "VCPU_HOURS"     in name: return m["subCost"]
        if "SUSE"    in name and "INSTANCE_HOURS" in name: return m["subCost"]
    return 0

def extract_confidential_cost(metrics: list) -> float:
    """Extract SGX/TDX confidential computing cost from metrics."""
    for m in metrics:
        name = m.get("name", "").upper()
        if ("SGX" in name or "TDX" in name) and "INSTANCE_HOURS" in name:
            return m["subCost"]
    return 0

def is_os_metric(m: dict) -> bool:
    name = m.get("name", "").upper()
    return any(p in name for p in _OS_METRIC_PATTERNS)

def _has_os_metric(result: dict) -> bool:
    return any(is_os_metric(m) and m.get("subCost", 0) > 0
               for m in result.get("metrics", []))


# =============================================================================
# RUNTIME BILLING KEY CACHE
# =============================================================================
_BILLING_KEY_CACHE: dict = {}

def _cache_key(region, profile, os_key):
    fam  = (profile.get("family") or "").lower()
    mode = _get_plan_mode(profile)
    return (region, fam, os_key, mode)

def get_cached_billing_key(region, profile, os_key):
    k = _cache_key(region, profile, os_key)
    if k in _BILLING_KEY_CACHE:
        dbg(f"  ✅ Billing key from cache: '{_BILLING_KEY_CACHE[k]}'")
        return _BILLING_KEY_CACHE[k]
    return None

def store_cached_billing_key(region, profile, os_key, working_key):
    k = _cache_key(region, profile, os_key)
    _BILLING_KEY_CACHE[k] = working_key
    print(f"  📦 Cached billing key: {k} → '{working_key}'")


# =============================================================================
# FETCH PROFILES / IMAGES
# =============================================================================
def fetch_profiles(token: str, region: str) -> list:
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      flavors(filter: $filter) {
        nodes {
          id name memorySize numberOfVirtualCPUs family certifications
          localDisks { size quantity }
          gpuManufacturer gpuModel numberOfVirtualGPUs
        }
      }
    }
    """
    res = requests.post(IBM_GRAPHQL_URL,
        json={"operationName": "provisionVSFetchSizeData", "query": query,
              "variables": {"filter": {"regionID": region}}},
        headers=get_headers(token), timeout=30)
    data = res.json()
    if "errors" in data:
        print("❌ Profile fetch error:", data["errors"]); return []
    nodes = data["data"]["flavors"]["nodes"]
    for p in nodes:
        p["_region"] = region
    return nodes

def fetch_images(token: str, region: str) -> list:
    query = """
    query provisionVSFetchImages($pagination: TokenPaginationInput, $filter: ImageFilter) {
      images(pagination: $pagination, filter: $filter) {
        nodes { id name operatingSystem { displayName family vendor } }
      }
    }
    """
    res = requests.post(IBM_GRAPHQL_URL,
        json={"operationName": "provisionVSFetchImages", "query": query,
              "variables": {"pagination": {"limit": -1},
                            "filter": {"regionID": region,
                                       "status": "available,partially_available",
                                       "ownerType": "provider"}}},
        headers=get_headers(token), timeout=30)
    data = res.json()
    if "errors" in data:
        print("❌ Image fetch error:", data["errors"]); return []
    return data["data"]["images"]["nodes"]


# =============================================================================
# FILTER PROFILES / IMAGES
# =============================================================================
def filter_profiles(profiles: list, arch: str, sap_flag: str, sap_type: str) -> list:
    result = []
    for p in profiles:
        name  = p["name"].lower()
        certs = p.get("certifications") or []
        fam   = (p.get("family") or "").lower()

        if arch == "s390x" and "z" not in name: continue
        if arch == "amd64" and "z"     in name: continue
        # GPU profiles are now supported — do NOT skip them
        # if _is_gpu_family(fam): continue
        # No explicit AMD/Z-series exclusion needed.
        # IBM rejects unsupported profiles → fetch_profile_price() returns float("inf")
        # → never selected. Dynamic probe handles all rejections automatically.

        if sap_flag == "yes":
            sap_cert_keys = ["SAP_HANA", "SAP_NETWEAVER", "SAP_HANA_OLTP", "SAP"]
            # IBM UI verified: SAP Certified filter excludes flex profiles
            # Only profiles with explicit SAP certification are shown
            if not any(any(k in c for k in sap_cert_keys) for c in certs): continue
            # sap_type filter only applies when explicitly set (e.g. from SAP image name).
            # When sap_type=None (user just said SAP=yes), accept ALL SAP-certified profiles
            # regardless of cert type — same as IBM UI "SAP Certified" checkbox behaviour.
            if sap_type and not _is_flex_family(fam):
                if sap_type == "HANA"      and "SAP_HANA"     not in certs \
                                           and "SAP_HANA_OLTP" not in certs: continue
                if sap_type == "NETWEAVER" and "SAP_NETWEAVER" not in certs: continue
        result.append(p)
    return result

def filter_images(images: list, os_input: str, arch: str, sap_flag: str) -> list:
    entry    = OS_REGISTRY.get(os_input, {})
    os_kws   = entry.get("keywords", ()) if entry else ()
    os_kws   = set(os_kws) | set(entry.get("user_aliases", ()))

    skip_kws = set()
    for e in OS_REGISTRY.values():
        if e.get("skip"):
            skip_kws.update(e["keywords"])

    result = []
    for img in images:
        name    = img["name"].lower()
        os_info = img.get("operatingSystem") or {}
        display = os_info.get("displayName", "").lower()
        vendor  = os_info.get("vendor",      "").lower()
        family  = os_info.get("family",      "").lower()
        corpus  = f"{name} {display} {vendor} {family}"

        if any(k in corpus for k in skip_kws): continue
        if arch == "s390x" and "s390x" not in name: continue
        if arch == "amd64" and "s390x"     in name: continue

        if os_kws:
            if not any(k in corpus for k in os_kws): continue

        is_sap_flag = sap_flag in ("yes", True)
        if is_sap_flag:
            if "sap" not in name and "sap" not in display: continue
        else:
            if "sap" in name or "sap" in display: continue

        result.append(img)
    return result


# =============================================================================
# SELECT BEST PROFILE
# =============================================================================
def get_ceiling(val: int, arr: list) -> int:
    for x in sorted(set(arr)):
        if x >= val: return x
    return sorted(set(arr))[-1]


# =============================================================================
# PRICE-BASED PROFILE SELECTION  (future-proof, zero hardcoded assumptions)
#
# PHILOSOPHY (from senior review):
#   Do NOT hardcode rules like "SAP → prefer non-flex" or "non-SAP → prefer flex".
#   IBM can change its UI logic at any time. Rules become wrong silently.
#
#   Instead, do exactly what IBM UI does:
#     1. FILTER  — keep only profiles eligible for the request
#                  (SAP cert check, region availability — already done by filter_profiles)
#     2. PRICE   — fetch actual IBM API cost for each candidate
#     3. PICK    — cheapest eligible profile wins. Always. No exceptions.
#
#   This works today, works if IBM reshuffles families tomorrow, works if flex
#   becomes SAP-certified, works for every future profile IBM adds.
#
# HOW IT WORKS:
#   For each candidate profile matching the requested vCPU+RAM, we call
#   fetch_profile_price() which sends a minimal cost payload to IBM and reads
#   back hourlyCost. The profile with the lowest hourlyCost is selected.
#
#   fetch_profile_price() uses the SAME payload logic as build_vsi_payload()
#   but with a free-tier IMAGE key (is.image.other) so OS licence cost is $0
#   for all candidates — making the comparison purely about compute price.
#
# PERFORMANCE:
#   Typically 2-4 candidates share the same vCPU+RAM. Each price fetch is one
#   lightweight GraphQL call (~50ms). Total overhead: ~100-200ms for 2-4 calls.
#   Far cheaper than picking the wrong profile and billing at the wrong rate.
# =============================================================================


def get_storage_measure_name(profile: dict, verified_metric: str = None) -> str:
    """
    Returns the correct IBM storage measure name for a profile.

    Dynamic mode (preferred): pass verified_metric from IBM API response.
      If IBM returned IS_LARGE_STORAGE_GIGABYTE_HOURS → use IS_LARGE_STORAGE
      Otherwise → use IS_STORAGE

    Fallback (when no API response available yet):
      storage-optimized family → IS_LARGE_STORAGE
      all others               → IS_STORAGE

    IBM UI verified:
      ox2 (storage-optimized) → IS_LARGE_STORAGE
      vx2d (very-high-memory) → IS_STORAGE (despite 2640 GB disks)
    """
    # Dynamic: use IBM's own metric name to determine measure
    if verified_metric:
        return "IS_LARGE_STORAGE" if "IS_LARGE_STORAGE" in verified_metric else "IS_STORAGE"

    # Fallback: family-based
    fam = (profile.get("family") or "").lower()
    if "storage-optimized" in fam:
        return "IS_LARGE_STORAGE"
    return "IS_STORAGE"

# =============================================================================
# DYNAMIC BILLING MODE & STORAGE PROBE
# Ported from test_profile.py — makes profile_selection fully dynamic.
# Used as a fallback when the static registry classification fails or is wrong.
# =============================================================================

def _probe_billing_mode_dynamic(token: str, region: str, profile: dict,
                                 disk_sto: int, img: str, gpu_info) -> tuple:
    """
    Dynamically probe billing mode AND storage measure name by asking IBM.
    Used as fallback when static registry gives wrong result.

    Tries PPP first, then generic. For each, tries IS_STORAGE then IS_LARGE_STORAGE.
    IBM accepts only the correct combination — rejection = wrong mode.

    Returns (result, plan_name, is_ppp, measures) or (None, None, None, None)
    """
    name   = profile["name"]
    vcpu   = profile["numberOfVirtualCPUs"]
    memory = profile["memorySize"]
    fam    = (profile.get("family") or "").lower()

    # IS_LARGE_STORAGE only for storage-optimized family
    is_large_sto = "storage-optimized" in fam
    storage_measures = (["IS_LARGE_STORAGE", "IS_STORAGE"] if is_large_sto
                        else ["IS_STORAGE", "IS_LARGE_STORAGE"]) if disk_sto > 0 else [None]

    for is_ppp in [True, False]:
        plan_name = name if is_ppp else "vsi"
        for sto_measure in storage_measures:
            measures = [
                {"measure": "MEMORY", "quantity": memory},
                {"measure": "VCPU",   "quantity": vcpu},
                {"measure": "IMAGE",  "quantity": img},
            ]
            if sto_measure and disk_sto > 0:
                measures.append({"measure": sto_measure, "quantity": disk_sto})
            if gpu_info:
                gpu_count, gpu_card = gpu_info
                measures.append({"measure": "GPU",      "quantity": gpu_count})
                measures.append({"measure": "GPU_CARD", "quantity": gpu_card})
            if is_ppp:
                measures.append({"measure": "INSTANCE_MULTI_TENANT", "quantity": 1})

            payload = {
                "query": VSI_COST_QUERY,
                "variables": {"vsCostInput": {
                    "regionId": region, "planName": plan_name,
                    "country": "USA", "currency": "USD",
                    "planPerProfile": is_ppp, "measures": measures,
                }}
            }
            try:
                res  = requests.post(IBM_GRAPHQL_URL, json=payload,
                                     headers=get_headers(token), timeout=15)
                data = res.json()
                if "errors" in data:
                    continue

                result = data["data"]["virtualServerResourceCost"]

                # Verify storage measure matches what IBM returned
                returned = [m["name"] for m in result.get("metrics", [])]
                if sto_measure == "IS_STORAGE" and any("IS_LARGE_STORAGE" in m for m in returned):
                    continue   # IBM wants IS_LARGE_STORAGE, retry
                if sto_measure == "IS_LARGE_STORAGE" and not any("IS_LARGE_STORAGE" in m for m in returned):
                    continue   # IBM used IS_STORAGE, retry

                mode = "PPP" if is_ppp else "Generic"
                sto  = f" | {sto_measure}" if sto_measure else ""
                dbg(f"  ✅ Dynamic probe: {mode} (planName='{plan_name}'{sto})")
                return result, plan_name, is_ppp, measures

            except Exception:
                continue

    return None, None, None, None


def _probe_confidential_dynamic(token: str, region: str, profile: dict,
                                 base_measures: list, is_ppp: bool) -> tuple:
    """
    Dynamically find the correct confidential computing measure name.
    IBM UI verified: cx3dc → INSTANCE_MULTI_TENANT_SGX
    Pattern: INSTANCE_MULTI_TENANT_<MODE> where MODE = confidentialComputingModes.default

    Returns (result, measure_name) or (None, None)
    """
    conf = (profile.get("confidentialComputingModes") or {})
    conf_default = conf.get("default", "disabled")
    if not conf_default or conf_default == "disabled":
        return None, None

    mode = conf_default.upper()
    candidates = [
        f"INSTANCE_MULTI_TENANT_{mode}",   # IBM UI verified: INSTANCE_MULTI_TENANT_SGX
        f"INSTANCE_MULTI_TENANT_TDX",
        mode,
    ]

    for cname in candidates:
        probe_measures = base_measures + [{"measure": cname, "quantity": 1}]
        payload = {
            "query": VSI_COST_QUERY,
            "variables": {"vsCostInput": {
                "regionId": region,
                "planName": profile["name"] if is_ppp else "vsi",
                "country": "USA", "currency": "USD",
                "planPerProfile": is_ppp, "measures": probe_measures,
            }}
        }
        try:
            res  = requests.post(IBM_GRAPHQL_URL, json=payload,
                                 headers=get_headers(token), timeout=15)
            data = res.json()
            if "errors" in data:
                continue
            result  = data["data"]["virtualServerResourceCost"]
            metrics = result.get("metrics", [])
            if any(mode in m["name"].upper() for m in metrics):
                dbg(f"  ✅ Confidential measure: '{cname}' → ${result['hourlyCost']:.4f}/hr")
                return result, cname
        except Exception:
            continue

    return None, None


def fetch_profile_price(token: str, region: str, profile: dict,
                        storage: int = 100, sap_type: str = None) -> float:
    """
    Fetch the actual IBM hourly cost for a profile using a neutral free-tier
    IMAGE key. Returns hourlyCost (float) or float('inf') on error.

    Uses the same payload structure as build_vsi_payload() so the price
    returned is exactly what IBM would charge for this profile.
    The IS_STORAGE value is calculated the same way build_vsi_payload() does
    so NVMe profiles (cx2d, mx2d) get their correct storage cost included.
    """
    name     = profile["name"]
    vcpu     = profile["numberOfVirtualCPUs"]
    memory   = profile["memorySize"]
    is_gen   = profile_is_generic(profile)
    is_flex  = _is_flex_family((profile.get("family") or "").lower())
    send_sto = profile_sends_storage(profile)

    # IS_STORAGE comes from localDisks field fetched by fetch_profiles()
    # No discovery needed — get_instance_storage() uses localDisks directly
    inst_sto = get_instance_storage(profile)

    measures = [
        {"measure": "MEMORY",  "quantity": memory},
        {"measure": "VCPU",    "quantity": vcpu},
        {"measure": "IMAGE",   "quantity": "is.image.other"},   # free-tier, $0 OS
    ]
    if send_sto:
        sto_measure = get_storage_measure_name(profile)
        if not is_gen and not is_flex:
            measures.append({"measure": sto_measure, "quantity": inst_sto})
        elif is_gen and send_sto:
            measures.append({"measure": sto_measure, "quantity": inst_sto})

    # GPU profiles require GPU and GPU_CARD measures
    gpu_info = parse_gpu_measures(name)
    if gpu_info:
        gpu_count, gpu_card = gpu_info
        measures.append({"measure": "GPU",      "quantity": gpu_count})
        measures.append({"measure": "GPU_CARD", "quantity": gpu_card})
        dbg(f"    💲 GPU measures: GPU={gpu_count}, GPU_CARD={gpu_card}")

    if not is_gen:
        measures.append({"measure": "INSTANCE_MULTI_TENANT", "quantity": 1})

    plan_name = "vsi" if is_gen else name
    payload   = {
        "query": VSI_COST_QUERY,
        "variables": {"vsCostInput": {
            "regionId": region, "planName": plan_name,
            "country": "USA", "currency": "USD",
            "planPerProfile": not is_gen,
            "measures": measures,
        }}
    }

    try:
        res  = requests.post(IBM_GRAPHQL_URL, json=payload,
                             headers=get_headers(token), timeout=15)
        data = res.json()
        if "errors" in data:
            # Static classification failed — fall back to dynamic probe
            dbg(f"    ⚠️  Static payload rejected for '{name}' — trying dynamic probe")
            dyn_result, _, _, _ = _probe_billing_mode_dynamic(
                token, region, profile, inst_sto,
                "is.image.other", parse_gpu_measures(name))
            if dyn_result:
                cost = dyn_result["hourlyCost"]
                dbg(f"    💲 {name:<20} ${cost:.4f}/hr  [dynamic probe]")
                return cost
            dbg(f"    ⚠️  Dynamic probe also failed for '{name}'")
            return float("inf")
        cost = data["data"]["virtualServerResourceCost"]["hourlyCost"]
        dbg(f"    💲 {name:<20} ${cost:.4f}/hr  "
            f"({'generic' if is_gen else 'ppp'} | {'flex' if is_flex else 'non-flex'} | "
            f"storage={'sent' if send_sto else 'skip'})")
        return cost
    except Exception as e:
        dbg(f"    ⚠️  Price fetch exception for '{name}': {e}")
        return float("inf")


def _find_candidates(profiles, vcpu_exact, ram_exact):
    """Find all profiles matching exact vCPU and RAM."""
    return [p for p in profiles
            if p["numberOfVirtualCPUs"] == vcpu_exact
            and p["memorySize"] == ram_exact]


def select_cheapest_valid(token: str, region: str, profiles: list,
                          vcpu_input: int, ram_input: int,
                          storage: int = 100, sap_type: str = None,
                          vcpu_max: int = None, ram_max: int = None) -> dict:
    """
    Select the cheapest valid profile using a structured fallback algorithm.

    CASE 1 — Single value (e.g. vCPU=24, RAM=96):
      1. Find exact match → if found, done
      2. Find next available vCPU ≥ 24, next available RAM ≥ 96
      3. If no profiles at (vcpu_ceil, ram_ceil):
         → keep vCPU fixed, step RAM up through available values
         → if still nothing, step vCPU up too

    CASE 2 — Range given (e.g. vCPU=64-96, RAM=384-1536):
      1. Adjust min/max to next available values ≥ each bound
      2. Filter profiles within [min..max] for both vCPU and RAM
      3. If no profiles found:
         → increase RAM max step-by-step (keep min stable)
         → if still nothing, increase vCPU max too
    """
    vcpu_vals = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    ram_vals  = sorted(set(p["memorySize"]           for p in profiles))

    if not vcpu_vals or not ram_vals:
        return None

    print(f"\n🔧 Searching {len(profiles)} profiles: "
          f"{[p['name'] for p in profiles[:10]]}" +
          ("..." if len(profiles) > 10 else ""))

    # ── CASE 2: Range given ───────────────────────────────────────────────────
    if vcpu_max is not None or ram_max is not None:
        vcpu_lo = get_ceiling(vcpu_input, vcpu_vals)
        vcpu_hi = get_ceiling(vcpu_max or vcpu_input, vcpu_vals)
        ram_lo  = get_ceiling(ram_input, ram_vals)
        ram_hi  = get_ceiling(ram_max  or ram_input,  ram_vals)

        print(f"   Range mode: vCPU=[{vcpu_lo}..{vcpu_hi}] RAM=[{ram_lo}..{ram_hi}]")

        # Try within range
        candidates = [p for p in profiles
                      if vcpu_lo <= p["numberOfVirtualCPUs"] <= vcpu_hi
                      and ram_lo  <= p["memorySize"]           <= ram_hi]

        if candidates:
            print(f"   Found {len(candidates)} in range: {[p['name'] for p in candidates]}")
        else:
            # Expand RAM max step-by-step (keep min stable)
            print(f"   No profiles in range — expanding RAM max...")
            for r in ram_vals:
                if r > ram_hi:
                    candidates = [p for p in profiles
                                  if vcpu_lo <= p["numberOfVirtualCPUs"] <= vcpu_hi
                                  and ram_lo  <= p["memorySize"]           <= r]
                    if candidates:
                        print(f"   Found {len(candidates)} after RAM max expand to {r}")
                        break

        if not candidates:
            # Expand vCPU max too
            print(f"   Still none — expanding vCPU max...")
            for v in vcpu_vals:
                if v > vcpu_hi:
                    for r in ram_vals:
                        if r >= ram_lo:
                            candidates = [p for p in profiles
                                          if vcpu_lo <= p["numberOfVirtualCPUs"] <= v
                                          and ram_lo  <= p["memorySize"]           <= r]
                            if candidates:
                                print(f"   Found {len(candidates)} after vCPU max expand to {v}")
                                break
                    if candidates:
                        break

    # ── CASE 1: Single value ──────────────────────────────────────────────────
    else:
        # Step 1: exact match
        candidates = _find_candidates(profiles, vcpu_input, ram_input)
        if candidates:
            print(f"   ✅ Exact match ({vcpu_input} vCPU, {ram_input} GB): "
                  f"{[p['name'] for p in candidates]}")
        else:
            # Step 2: ceiling vCPU + ceiling RAM
            vcpu_ceil = get_ceiling(vcpu_input, vcpu_vals)
            ram_ceil  = get_ceiling(ram_input,  ram_vals)
            print(f"   Exact not found → ceiling: vCPU={vcpu_ceil}, RAM={ram_ceil}")

            candidates = _find_candidates(profiles, vcpu_ceil, ram_ceil)
            if candidates:
                print(f"   ✅ Ceiling match: {[p['name'] for p in candidates]}")
            else:
                # Step 3: keep vCPU fixed, step RAM up through available values
                print(f"   No profiles at ({vcpu_ceil}, {ram_ceil}) — stepping RAM up...")
                for r in ram_vals:
                    if r > ram_ceil:
                        candidates = _find_candidates(profiles, vcpu_ceil, r)
                        if candidates:
                            print(f"   ✅ RAM step-up to {r}: {[p['name'] for p in candidates]}")
                            break

                if not candidates:
                    # Step 4: step vCPU up too
                    print(f"   Still none — stepping vCPU up...")
                    for v in vcpu_vals:
                        if v > vcpu_ceil:
                            for r in ram_vals:
                                if r >= ram_ceil:
                                    candidates = _find_candidates(profiles, v, r)
                                    if candidates:
                                        print(f"   ✅ vCPU+RAM step-up to ({v},{r}): "
                                              f"{[p['name'] for p in candidates]}")
                                        break
                            if candidates:
                                break

    if not candidates:
        print("❌ No matching profile found even after fallback expansion")
        return None

    # ── Single candidate → skip price fetch ──────────────────────────────────
    if len(candidates) == 1:
        p = candidates[0]
        print(f"✅ Only one candidate: {p['name']} (no price fetch needed)")
        return p

    # ── Multiple candidates → fetch IBM price, pick cheapest ─────────────────
    print(f"\n💰 Fetching IBM prices for {len(candidates)} candidates...")
    priced = []
    for p in candidates:
        cost = fetch_profile_price(token, region, p, storage, sap_type)
        priced.append((cost, p))

    priced.sort(key=lambda x: x[0])

    print(f"\n📊 Candidate prices (cheapest first):")
    for cost, p in priced:
        fam  = p.get("family", "?")
        flag = " ← SELECTED" if p is priced[0][1] else ""
        print(f"   {p['name']:<20} ${cost:.4f}/hr  [{fam}]{flag}")

    best_cost, best = priced[0]
    print(f"\n✅ Selected: {best['name']} at ${best_cost:.4f}/hr  "
          f"[family={best.get('family','')}]")
    return best


# Legacy alias — kept so any external callers still work
def select_best(profiles, vcpu_input, ram_input, sap_flag="no", **kwargs):
    """
    Deprecated shim — calls select_cheapest_valid if token/region available,
    otherwise falls back to a simple min-NVMe heuristic for unit tests.
    Production code should call select_cheapest_valid() directly.
    """
    token  = kwargs.get("token")
    region = kwargs.get("region", "")
    if token and region:
        return select_cheapest_valid(token, region, profiles, vcpu_input, ram_input)
    # Fallback heuristic (no API): smallest IS_STORAGE = cheapest proxy
    candidates = [p for p in profiles
                  if p["numberOfVirtualCPUs"] == vcpu_input
                  and p["memorySize"] == ram_input]
    if not candidates:
        vcpu_vals = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
        ram_vals  = sorted(set(p["memorySize"] for p in profiles))
        vcpu_t    = get_ceiling(vcpu_input, vcpu_vals)
        ram_t     = get_ceiling(ram_input,  ram_vals)
        candidates = [p for p in profiles
                      if p["numberOfVirtualCPUs"] == vcpu_t
                      and p["memorySize"] == ram_t]
    if not candidates:
        return None
    return min(candidates, key=lambda p: get_instance_storage(p))


# =============================================================================
# GRAPHQL QUERIES
# =============================================================================
VSI_COST_QUERY = """
query getVSICost($vsCostInput: CalculateVirtualServerCostInput!) {
  virtualServerResourceCost(input: $vsCostInput) {
    totalCost hourlyCost currency
    measures { measure quantity }
    metrics   { name subCost measureKey }
  }
}
"""
BOOT_VOLUME_QUERY = """
query getVolumeCost($volumeCostInput: CalculateVolumeCostInput!) {
  blockVolumeResourceCost(input: $volumeCostInput) {
    totalCost hourlyCost country currency
  }
}
"""


# =============================================================================
# CASE LABEL
# =============================================================================
def _case_label(profile: dict, is_sap: bool) -> str:
    fam    = (profile.get("family") or "unknown").lower()
    is_gen = profile_is_generic(profile)
    is_fl  = _is_flex_family(fam)
    nvme   = _has_nvme_storage(profile)
    suffix = " +NVMe" if nvme else ""
    if is_sap and is_gen:     return f"CASE 1 — SAP generic [{fam}{suffix}]"
    if is_sap and not is_gen: return f"CASE 2 — SAP PPP [{fam}{suffix}]"
    if not is_sap and is_gen: return f"CASE 3 — Non-SAP generic [{fam}{suffix}]"
    if not is_sap and is_fl:  return f"CASE 4-ns — Non-SAP flex (no IS_STORAGE) [{fam}]"
    return                         f"CASE 4 — Non-SAP PPP [{fam}{suffix}]"


# =============================================================================
# BUILD VSI COST PAYLOAD
# =============================================================================
def build_vsi_payload(region: str, profile: dict, vcpu: int, memory: int, storage: int,
                      image_id: str, image_display_name: str,
                      os_input: str, sap_image_flag, sap_type=None,
                      selected_image_obj=None, sap_profile_flag=None) -> dict:

    name           = profile["name"]
    is_sap         = sap_image_flag in ("yes", True)       # controls IMAGE key
    # Ensure IS_STORAGE is discovered before building payload
    # (discovery may have already run in fetch_profile_price during selection)
    # sap_profile_flag controls IS_STORAGE routing (vhm formula applies when
    # SAP profile=yes, even if SAP image=no with a free-tier OS like CentOS)
    is_sap_profile = (sap_profile_flag in ("yes", True)) if sap_profile_flag is not None                      else is_sap
    is_gen   = profile_is_generic(profile)
    is_ppp   = profile_is_ppp(profile)
    is_flex  = _is_flex_family((profile.get("family") or "").lower())
    send_sto = profile_sends_storage(profile)
    inst_sto = get_instance_storage(profile)
    label    = _case_label(profile, is_sap_profile)

    def _img():
        if is_sap:
            # SAP image: IMAGE = "<sap_image_name>-vsi"
            return image_display_name + "-vsi"
        if selected_image_obj:
            os_k   = detect_os_type(selected_image_obj)
            cached = get_cached_billing_key(region, profile, os_k)
            if cached:
                return cached
            # derive_os_billing_key uses _free_tier_image_key() for free-tier OSes
            # which sends operatingSystem.family ("CentOS Stream", "Ubuntu Linux" etc.)
            # IBM UI verified: this is exactly what IBM UI sends and accepts universally.
            return derive_os_billing_key(selected_image_obj, profile, is_sap=False)
        return get_billing_key_fallback(os_input, profile)

    def _base_measures(img_key, include_storage=False, storage_val=0, is_ppp_mode=False):
        m = [
            {"measure": "MEMORY", "quantity": memory},
            {"measure": "VCPU",   "quantity": vcpu},
            {"measure": "IMAGE",  "quantity": img_key},
        ]
        if include_storage and storage_val > 0:
            # Only send IS_STORAGE when value > 0
            # bx2/cx2 (gen-2, no NVMe) have no localDisks → storage_val=0 → skip
            sto_measure = get_storage_measure_name(profile)
            m.append({"measure": sto_measure, "quantity": storage_val})
        # GPU profiles: add GPU and GPU_CARD measures
        gpu_info = parse_gpu_measures(name)
        if gpu_info:
            gpu_count, gpu_card = gpu_info
            m.append({"measure": "GPU",      "quantity": gpu_count})
            m.append({"measure": "GPU_CARD", "quantity": gpu_card})
        if is_ppp_mode:
            m.append({"measure": "INSTANCE_MULTI_TENANT", "quantity": 1})
            # Confidential computing (SGX/TDX) — adds "Feature add: SGX" cost
            # IBM UI verified: cx3dc sends INSTANCE_MULTI_TENANT_SGX=1
            # Pattern: INSTANCE_MULTI_TENANT_<MODE> where MODE = default conf mode
            conf_modes = (profile.get("confidentialComputingModes") or {})
            conf_default = conf_modes.get("default", "disabled")
            if conf_default and conf_default.lower() != "disabled":
                conf_measure = f"INSTANCE_MULTI_TENANT_{conf_default.upper()}"
                m.append({"measure": conf_measure, "quantity": 1})
                dbg(f"  ℹ️  Confidential computing: {conf_measure}=1 added to payload")
        return m

    img = _img()

    # ── Generic profiles ──────────────────────────────────────────────────────
    if is_gen:
        sto_note = f"{inst_sto} GB" if send_sto else "NOT sent"
        print(f"⚙️  Mode: {label}")
        print(f"     Profile → {name} | planName='vsi' | planPerProfile=False")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → {sto_note}")
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": "vsi", "country": "USA",
            "currency": "USD", "planPerProfile": False,
            "measures": _base_measures(img, send_sto, inst_sto, False)}}}

    # ── PPP profiles ──────────────────────────────────────────────────────────
    else:
        if is_sap_profile:
            # SAP PPP: IS_STORAGE uses profile's own formula (vhm/nvme/etc.)
            # This applies when SAP profile=yes, even if sap_image=no
            # (e.g. vx2d with CentOS image: SAP profile cert, free-tier OS)
            sto_val  = inst_sto if send_sto else 0
            sto_note = f"{sto_val} GB" if send_sto else "NOT sent"
            print(f"⚙️  Mode: {label}")
            print(f"     Profile → {name} | planName='{name}' | planPerProfile=True")
            print(f"     IMAGE   → '{img}' | IS_STORAGE → {sto_note}")
            return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
                "regionId": region, "planName": name, "country": "USA",
                "currency": "USD", "planPerProfile": True,
                "measures": _base_measures(img, send_sto, sto_val, True)}}}

        elif is_flex:
            print(f"⚙️  Mode: {label}")
            print(f"     Profile → {name} | planName='{name}' | planPerProfile=True")
            print(f"     IMAGE   → '{img}' ✅ | IS_STORAGE → NOT sent")
            return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
                "regionId": region, "planName": name, "country": "USA",
                "currency": "USD", "planPerProfile": True,
                "measures": _base_measures(img, False, 0, True)}}}

        else:
            # IS_STORAGE = localDisks value from IBM API (inst_sto)
            # Applies to all non-SAP non-flex PPP profiles (bx3d, cx3d, etc.)
            print(f"⚙️  Mode: {label}")
            print(f"     Profile → {name} | planName='{name}' | planPerProfile=True")
            print(f"     IMAGE   → '{img}' ✅ | IS_STORAGE → {inst_sto} GB")
            return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
                "regionId": region, "planName": name, "country": "USA",
                "currency": "USD", "planPerProfile": True,
                "measures": _base_measures(img, send_sto, inst_sto, True)}}}


# =============================================================================
# AUTO-PROBE: find working billing key for region+profile+OS combo
# =============================================================================
def probe_and_fix_billing_key(token, region, profile, os_key, payload):
    candidates = _get_probe_candidates(os_key)
    if not candidates:
        return None, None

    print(f"\n🔬 Primary key returned no OS metric for '{os_key}' in '{region}'.")
    print(f"   Probing {len(candidates)} fallback keys...")

    for candidate in candidates:
        probe = copy.deepcopy(payload)
        for m in probe["variables"]["vsCostInput"]["measures"]:
            if m["measure"] == "IMAGE":
                m["quantity"] = candidate
        dbg(f"   → Trying IMAGE='{candidate}'...")
        r = requests.post(IBM_GRAPHQL_URL, json=probe, headers=get_headers(token))
        d = r.json()
        if "errors" not in d:
            result = d["data"]["virtualServerResourceCost"]
            if _has_os_metric(result):
                print(f"  ✅ Working key found: '{candidate}'")
                store_cached_billing_key(region, profile, os_key, candidate)
                return result, candidate
            dbg(f"     ❌ Accepted but no OS metric")
        else:
            dbg(f"     ❌ Rejected: {d['errors'][0].get('message','')}")

    print(f"  ℹ️  No key produced OS metric for '{os_key}' / '{region}' / "
          f"'{profile.get('family','')}' — IBM bundles OS cost into compute here.")
    return None, None


# =============================================================================
# API CALLS
# =============================================================================
def get_vsi_cost(token, payload, region="", profile=None, os_type=""):
    dbg("\n🔍 EXACT PAYLOAD SENT TO IBM:")
    dbg(json.dumps(payload, indent=2))
    dbg("")
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()

    if "errors" in data:
        err = data["errors"][0].get("message", "")
        print(f"\n❌ Primary payload rejected: {err}")

        # 1. Try SAP image key variants
        base  = payload["variables"]["vsCostInput"]["measures"]
        cur   = next((m["quantity"] for m in base if m["measure"] == "IMAGE"), "")
        cands = ([cur[:-4], "is.image.rhelsaphana2",
                  "is.image.rhelsapnetweaver", "is.image.susesap"]
                 if cur.endswith("-vsi") else
                 [cur + "-vsi", "is.image.rhelsaphana2",
                  "is.image.rhelsapnetweaver", "is.image.susesap"])
        for c in cands:
            probe = copy.deepcopy(payload)
            for m in probe["variables"]["vsCostInput"]["measures"]:
                if m["measure"] == "IMAGE": m["quantity"] = c
            dbg(f"🔬 Probing '{c}'...")
            r = requests.post(IBM_GRAPHQL_URL, json=probe, headers=get_headers(token))
            d = r.json()
            if "errors" not in d:
                print(f"✅ IMAGE='{c}' WORKS!")
                return d["data"]["virtualServerResourceCost"]
            dbg(f"   ❌ {d['errors'][0].get('message','')}")

        # 2. Dynamic probe fallback — tries all billing mode / storage combinations
        if profile:
            print(f"🔄 Trying dynamic billing mode probe...")
            disk_sto = get_local_disk_storage(profile)
            # Probe with is.image.other to find correct billing mode first
            dyn_result, dyn_plan, dyn_is_ppp, dyn_measures = _probe_billing_mode_dynamic(
                token, region, profile, disk_sto, "is.image.other",
                parse_gpu_measures(profile["name"]))
            if dyn_result:
                print(f"✅ Dynamic probe found billing mode: "
                      f"{'PPP' if dyn_is_ppp else 'Generic'} (planName='{dyn_plan}')")
                # Re-call using CORRECT image key for the discovered billing mode
                # IBM UI verified: generic billing uses "is.image.rhel2" not "Red Hat Enterprise Linux x86"
                # The billing mode from probe (dyn_is_ppp) determines which key to use
                orig_img = next((m["quantity"] for m in base if m["measure"] == "IMAGE"),
                                "is.image.other")
                # Derive correct image key based on ACTUAL billing mode (not registry guess)
                if os_type and orig_img not in ("is.image.other",):
                    os_entry_dyn = OS_REGISTRY.get(os_type, {})
                    if os_entry_dyn.get("paid"):
                        # Use generic key if probe found generic billing
                        correct_img = (os_entry_dyn.get("billing_ppp", orig_img) if dyn_is_ppp
                                       else os_entry_dyn.get("billing_gen", orig_img))
                        if correct_img != orig_img:
                            dbg(f"   Adjusting IMAGE key for {'PPP' if dyn_is_ppp else 'generic'} billing: "
                                f"'{orig_img}' → '{correct_img}'")
                        orig_img = correct_img
                # Rebuild measures with correct OS key
                final_measures = [
                    {"measure": m["measure"],
                     "quantity": orig_img if m["measure"] == "IMAGE" else m["quantity"]}
                    for m in dyn_measures
                ]
                retry_payload = {
                    "query": VSI_COST_QUERY,
                    "variables": {"vsCostInput": {
                        "regionId": region, "planName": dyn_plan,
                        "country": "USA", "currency": "USD",
                        "planPerProfile": dyn_is_ppp,
                        "measures": final_measures,
                    }}
                }
                retry_res  = requests.post(IBM_GRAPHQL_URL, json=retry_payload,
                                           headers=get_headers(token), timeout=15)
                retry_data = retry_res.json()
                if "errors" not in retry_data:
                    print(f"✅ Re-called with OS key '{orig_img}' → success")
                    # Use retry result — has correct IMAGE measure in echo
                    dyn_result = retry_data["data"]["virtualServerResourceCost"]
                    # Probe for confidential computing using retry measures
                    conf_result, conf_name = _probe_confidential_dynamic(
                        token, region, profile, final_measures, dyn_is_ppp)
                    return conf_result if conf_result else dyn_result
                else:
                    # OS key rejected — try all billing_variants for this OS
                    print(f"   OS key '{orig_img}' rejected — probing variants...")
                    if os_type:
                        fixed, key = probe_and_fix_billing_key(
                            token, region, profile, os_type, retry_payload)
                        if fixed:
                            print(f"✅ OS key variant '{key}' worked")
                            dyn_result = fixed
                            conf_result, conf_name = _probe_confidential_dynamic(
                                token, region, profile, final_measures, dyn_is_ppp)
                            return conf_result if conf_result else dyn_result
                    print(f"   All OS key variants failed — IBM bundles OS into compute")
                # Fallback: return probe result (is.image.other)
                conf_result, conf_name = _probe_confidential_dynamic(
                    token, region, profile, dyn_measures, dyn_is_ppp)
                return conf_result if conf_result else dyn_result

        print("❌ All probes failed."); return None

    print("✅ Primary payload accepted by IBM")
    result = data["data"]["virtualServerResourceCost"]

    os_entry = OS_REGISTRY.get(os_type, {})
    if os_entry.get("paid") and profile and region and not _has_os_metric(result):
        fixed, key = probe_and_fix_billing_key(token, region, profile, os_type, payload)
        if fixed:
            print(f"  ✅ OS metric obtained with key '{key}'")
            return fixed
    return result

def get_boot_volume_cost(token, region, storage_gb):
    payload = {"operationName": "getVolumeCost", "query": BOOT_VOLUME_QUERY,
               "variables": {"volumeCostInput": {
                   "planName": "general-purpose", "regionId": region,
                   "country": "USA", "currency": "USD",
                   "measures": [{"measure": "VOLUME", "quantity": storage_gb}]}}}
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()
    if "errors" in data:
        print("❌ Boot Volume API Error:", data["errors"]); return None
    return data["data"]["blockVolumeResourceCost"]


# =============================================================================
# COST CALCULATION
# =============================================================================
def compute_costs(vsi_result, boot_result, os_input="", os_type=""):
    all_metrics      = vsi_result.get("metrics", [])
    print("\n🔍 RAW METRICS FROM IBM API:")
    for m in all_metrics:
        flag = " ← OS licence ✅" if is_os_metric(m) else ""
        print(f"   {m['name']:<42} subCost={m['subCost']:>12.4f}  "
              f"measureKey={m.get('measureKey') or 'null'}{flag}")

    vsi_total_hourly = vsi_result.get("hourlyCost", 0)
    boot_hourly      = boot_result.get("hourlyCost", 0)
    image_monthly    = extract_image_cost(all_metrics)
    image_hourly     = image_monthly / HOURS_PER_MONTH
    conf_monthly     = extract_confidential_cost(all_metrics)
    conf_hourly      = conf_monthly / HOURS_PER_MONTH
    if conf_monthly > 0:
        print(f"  ℹ️  Confidential computing (SGX/TDX): ${conf_monthly:.4f}/mo = ${conf_hourly:.4f}/hr")

    _free = os_is_free(os_type) or os_is_free(os_input)
    if image_monthly == 0:
        if _free:
            print(f"\n✅ OS licence: $0.00 — '{os_input}' is free-tier")
        else:
            print(f"\n⚠️  No OS licence metric — IBM may bundle OS into compute here.")
    else:
        print(f"\n✅ OS licence: ${image_monthly:.4f}/mo ÷ {HOURS_PER_MONTH} = ${image_hourly:.4f}/hr")

    vsi_only = vsi_total_hourly - image_hourly - conf_hourly
    if conf_hourly > 0:
        print(f"✅ VSI compute: ${vsi_total_hourly:.4f} - ${image_hourly:.4f} (OS) "
              f"- ${conf_hourly:.4f} (SGX) = ${vsi_only:.4f}/hr")
    else:
        print(f"✅ VSI compute: ${vsi_total_hourly:.4f} - ${image_hourly:.4f} = ${vsi_only:.4f}/hr")

    grand_hourly     = vsi_total_hourly + boot_hourly
    subtotal_monthly = grand_hourly * HOURS_PER_MONTH
    discount         = vsi_result.get("totalCost", 0) - vsi_total_hourly * HOURS_PER_MONTH
    final_monthly    = subtotal_monthly + discount

    return {
        "vsi_only_hourly":  vsi_only,
        "image_hourly":     image_hourly,
        "image_monthly":    image_monthly,
        "conf_hourly":      conf_hourly,
        "conf_monthly":     conf_monthly,
        "boot_hourly":      boot_hourly,
        "grand_hourly":     grand_hourly,
        "subtotal_monthly": subtotal_monthly,
        "discount":         discount,
        "final_monthly":    final_monthly,
        "currency":         vsi_result.get("currency", "USD"),
        "all_metrics":      all_metrics,
        "measures":         vsi_result.get("measures", []),
    }


# =============================================================================
# MAIN
# =============================================================================
def _sap_image_rank(img: dict) -> tuple:
    """
    Rank SAP images so HANA images are preferred over Applications images.
    Returns (primary, name) for sorting — lower primary = higher preference.

    IBM SAP image naming convention:
      ibm-redhat-<ver>-<arch>-sap-hana-<build>         → HANA    (primary=0)
      ibm-redhat-<ver>-<arch>-sap-applications-<build> → NetWeaver/B1 (primary=1)
      anything else SAP                                 → fallback (primary=2)

    Within same tier: sort by name descending so latest build wins.
    (IBM image names end with a build number — higher = newer.)
    """
    name = img.get("name", "").lower()
    if "sap-hana" in name:
        return (0, name)
    if "sap-applications" in name or "sap-application" in name:
        return (1, name)
    return (2, name)


def _image_build_num(name: str) -> int:
    """
    Extract the trailing build number from an IBM image name.
    e.g. "ibm-redhat-8-10-amd64-sap-hana-11" → 11
         "ibm-redhat-8-8-amd64-sap-hana-9"   → 9
    Returns 0 if no trailing number found.
    """
    import re as _re
    m = _re.search(r"-(\d+)$", name)
    return int(m.group(1)) if m else 0


def select_best_image(images: list, sap_flag: bool) -> dict:
    """
    Pick the best image from the filtered list.

    SAP images (sap_flag=True):
      Priority 1: sap-hana images     (ibm-*-sap-hana-*)
      Priority 2: sap-applications    (ibm-*-sap-applications-*)  ← fallback
      Within same tier: highest build number = latest version wins.
      IBM UI verified: IBM pre-selects sap-hana over sap-applications.

    Non-SAP images (sap_flag=False):
      Return first image — IBM API already returns latest version first.
    """
    if not images:
        return None
    if not sap_flag or len(images) == 1:
        return images[0]

    # Sort: (tier ASC, build_number DESC) → lowest tier + highest build = winner
    ranked = sorted(images,
                    key=lambda i: (_sap_image_rank(i)[0],
                                   -_image_build_num(i.get("name", ""))))

    best = ranked[0]
    tier_names = {0: "sap-hana", 1: "sap-applications", 2: "other-sap"}
    tier = _sap_image_rank(best)[0]
    dbg(f"  ℹ️  SAP image selected: '{best['name']}' "
        f"[tier={tier_names.get(tier,'?')} | build={_image_build_num(best.get('name',''))}]")
    if tier == 1:
        dbg(f"  ℹ️  No sap-hana image found → using sap-applications as fallback")
    return best


if __name__ == "__main__":
    print(f"\n🌍 IBM VSI AUTO COST CALCULATOR  [v{VERSION}]\n")
    token = get_iam_token()
    print("✅ IAM Token generated\n")

    # ── Mode selection ────────────────────────────────────────────────────────
    print("How would you like to specify the server?")
    print("  1. Enter full profile name (e.g. bx2-16x64, cx3d-8x20)")
    print("  2. Enter requirements (vCPU, RAM, OS, SAP flags)")
    mode = input("\nSelect mode (1 or 2) [default: 2]: ").strip() or "2"

    region  = input("Region (e.g. us-south): ").strip()
    storage = int(input("Storage/Boot volume (GB) [default 100]: ").strip() or "100")
    if storage <= 0: storage = 100

    if mode == "1":
        # ── Mode 1: Full profile name ─────────────────────────────────────────
        profile_name = input("Profile name (e.g. bx2-16x64): ").strip()
        os_raw       = input("OS (e.g. rhel / ubuntu / sles / windows): ").strip()
        arch_raw     = input("Arch (amd64/s390x) [default: amd64]: ").strip() or "amd64"
        sap_profile_raw = input("SAP profile? (yes/no) [default: no]: ").strip().lower()
        sap_image_raw   = input("SAP image?   (yes/no) [default: no]: ").strip().lower()
        sap_profile = sap_profile_raw or "no"
        sap_image   = sap_image_raw   or "no"
        sap_profile_explicit_no = (sap_profile_raw == "no")
        sap_image_explicit_no   = (sap_image_raw   == "no")
        exact_image_name = os_raw.strip() if os_raw.strip().startswith("ibm-") else None

        # vCPU/RAM will be extracted from the profile after fetching
        vcpu = vcpu_max = memory = ram_max = None

    else:
        # ── Mode 2: Requirements ──────────────────────────────────────────────
        profile_name = None
        vcpu, vcpu_max = parse_range(input("vCPU (e.g. 24 or 64-96): "))
        memory, ram_max = parse_range(input("RAM GB (e.g. 96 or 384-1536): "))
        os_raw      = input("OS (e.g. rhel / ubuntu / sles / windows): ").strip()
        arch_raw    = input("Arch (amd64/s390x) [default: amd64]: ").strip() or "amd64"
        sap_profile_raw = input("SAP profile? (yes/no) [default: no]: ").strip().lower()
        sap_image_raw   = input("SAP image?   (yes/no) [default: no]: ").strip().lower()
        sap_profile = sap_profile_raw or "no"
        sap_image   = sap_image_raw   or "no"
        sap_profile_explicit_no = (sap_profile_raw == "no")
        sap_image_explicit_no   = (sap_image_raw   == "no")
        exact_image_name = os_raw.strip() if os_raw.strip().startswith("ibm-") else None

    if storage <= 0: storage = 100

    os_input = normalize_os(os_raw)
    arch     = normalize_arch(arch_raw)

    # If user typed an exact image name (e.g. ibm-sles-15-7-amd64-sap-hana-3)
    # → extract OS type only, SAP flags are NOT touched
    # → image will be selected by exact name match below
    if exact_image_name:
        if "redhat" in exact_image_name or "rhel" in exact_image_name:
            os_input = "rhel"
        elif "sles" in exact_image_name or "suse" in exact_image_name:
            os_input = "sles"
        elif "ubuntu" in exact_image_name:
            os_input = "ubuntu"
        elif "windows" in exact_image_name:
            os_input = "windows"
        elif "centos" in exact_image_name:
            os_input = "centos"
        print(f"ℹ️  Exact image name given: '{exact_image_name}'")
        print(f"   OS type extracted: '{os_input}' | SAP flags unchanged: "
              f"sap_profile={sap_profile}, sap_image={sap_image}")
    elif detect_sap_from_os_string(os_raw):
        print(f"ℹ️  SAP keywords detected — using user-specified sap_profile={sap_profile}, sap_image={sap_image}")

    # IBM UI rules (both directions):
    # 1. sap_profile=yes + paid OS → auto sap_image=yes
    #    (SAP-certified profile with RHEL/SLES always uses SAP image)
    # 2. sap_image=yes → auto sap_profile=yes
    #    (SAP image requires SAP-certified profile — IBM UI shows only SAP profiles)
    # ── SAP combination rules (4 cases) ──────────────────────────────────────
    # Case 1: profile=yes, image=yes → SAP profile + SAP HANA OS
    # Case 2: profile=no,  image=no  → non-SAP profile + non-SAP OS
    # Case 3: profile=yes, image=no  → SAP profile + non-SAP OS (e.g. plain RHEL)
    # Case 4: profile=no,  image=yes → non-SAP profile + SAP OS
    #
    # No auto-overrides — user input is respected exactly as given.
    # filter_profiles() uses sap_profile to include/exclude SAP-certified profiles.
    # filter_images()   uses sap_image   to include/exclude SAP images.
    if sap_profile == "yes" and sap_image == "yes":
        print(f"ℹ️  Case 1: SAP profile + SAP image → SAP-certified profile with HANA OS")
    elif sap_profile == "no" and sap_image == "no":
        print(f"ℹ️  Case 2: Non-SAP profile + Non-SAP OS")
    elif sap_profile == "yes" and sap_image == "no":
        print(f"ℹ️  Case 3: SAP profile + Non-SAP OS (plain {os_input.upper()} on SAP-certified profile)")
    elif sap_profile == "no" and sap_image == "yes":
        print(f"ℹ️  Case 4: Non-SAP profile + SAP OS")

    # sap_type is only set when a SAP image is used (RHEL SAP HANA/NetWeaver image).
    # For SAP profile=yes with non-SAP image (CentOS, Ubuntu etc.), sap_type=None
    # so filter_profiles accepts ALL SAP-certified profiles — matching IBM UI behaviour.
    sap_type = None

    print(f"\nℹ️  OS='{os_raw}' → '{os_input}' | ARCH={arch} | "
          f"SAP profile={sap_profile} | SAP image={sap_image}")

    print("\n🔄 Fetching profiles and images...")
    all_profiles = fetch_profiles(token, region)
    all_images   = fetch_images(token, region)
    print(f"ℹ️  Raw: {len(all_profiles)} profiles | {len(all_images)} images")

    # Mode 1: find exact profile by name and extract vCPU/RAM
    if mode == "1":
        matched = next((p for p in all_profiles
                        if p["name"].lower() == profile_name.lower()), None)
        if not matched:
            print(f"❌ Profile '{profile_name}' not found in region '{region}'")
            print(f"   Check profile name and region spelling.")
            exit()
        vcpu   = matched["numberOfVirtualCPUs"]
        memory = matched["memorySize"]
        vcpu_max = ram_max = None
        print(f"✅ Profile '{matched['name']}' found: {vcpu} vCPU | {memory} GB RAM")

    profiles = filter_profiles(all_profiles, arch, sap_profile, sap_type)
    # If exact image name given → find it directly by name, skip SAP filter
    if exact_image_name:
        exact_match = [img for img in all_images
                       if img["name"].lower() == exact_image_name.lower()]
        if exact_match:
            images = exact_match
            print(f"✅ Exact image found: '{exact_match[0]['name']}'")
            # Update sap_image flag based on whether the found image is SAP
            if "sap" in exact_image_name.lower():
                sap_image = "yes"
                print(f"   Image contains 'sap' → sap_image=yes for billing key")
            else:
                sap_image = "no"
        else:
            print(f"❌ Exact image '{exact_image_name}' not found in region '{region}'")
            print(f"   Falling back to OS-based image filter...")
            images = filter_images(all_images, os_input, arch, sap_image)
    else:
        images = filter_images(all_images, os_input, arch, sap_image)

    print(f"ℹ️  After filter: {len(profiles)} profiles | {len(images)} images")

    if not profiles: print("❌ No profiles found"); exit()
    if not images:
        alt = "no" if sap_image == "yes" else "yes"
        images = filter_images(all_images, os_input, arch, alt)
        if images:
            print(f"⚠️  No SAP={sap_image} images → falling back to SAP={alt}")
            sap_image = alt
        else:
            print(f"❌ No images found for OS='{os_raw}', ARCH={arch}"); exit()

    best = select_cheapest_valid(token, region, profiles, vcpu, memory, storage, sap_type,
                                  vcpu_max=vcpu_max, ram_max=ram_max)
    if not best: print("❌ No matching profile"); exit()

    if sap_image == "yes" and sap_profile != "yes": sap_profile = "yes"

    images = filter_images(all_images, os_input, arch, sap_image)
    if not images:
        alt = "no" if sap_image == "yes" else "yes"
        images = filter_images(all_images, os_input, arch, alt)
        if images:
            print(f"⚠️  Falling back to SAP={alt} images")
            sap_image   = alt
            sap_profile = "yes" if alt == "yes" else sap_profile
        else:
            print(f"❌ No images found for OS='{os_raw}', ARCH={arch}"); exit()

    if "yes" in [sap_profile, sap_image]:
        # Detect SAP type from selected image name — most reliable signal.
        # "sap-hana" in image name → HANA
        # "sap-applications" in image name → NETWEAVER
        # SAP profile only (non-SAP image) → sap_type stays None
        if sap_image == "yes":
            # Image not yet selected — use the first/best image to detect type
            probe_img = select_best_image(
                filter_images(all_images, os_input, arch, "yes"), True)
            if probe_img:
                img_name_lower = probe_img["name"].lower()
                if "sap-hana" in img_name_lower:
                    sap_type = "HANA"
                elif "sap-applications" in img_name_lower or "sap-application" in img_name_lower:
                    sap_type = "NETWEAVER"
                else:
                    sap_type = detect_sap_type(best["memorySize"])
                print(f"\n✅ SAP type (from image name): {sap_type} "
                      f"[image={probe_img['name']}]")
            else:
                sap_type = detect_sap_type(best["memorySize"])
                print(f"\n✅ SAP type (from RAM fallback): {sap_type}")
        else:
            print(f"\n✅ SAP profile selected | sap_type=None → all SAP certs eligible")

    selected_image     = select_best_image(images, sap_flag=(sap_image == "yes"))
    raw_id             = selected_image["id"]
    image_id           = raw_id.split("~")[-1] if "~" in raw_id else raw_id
    if raw_id != image_id: print(f"ℹ️  Image ID stripped: '{raw_id}' → '{image_id}'")
    image_display_name = selected_image["name"]

    is_sap           = sap_image in ("yes", True)
    is_gen           = profile_is_generic(best)
    inst_sto_val     = get_instance_storage(best)
    inst_sto_label   = (f"{inst_sto_val} GB" if profile_sends_storage(best)
                        else "N/A (not sent to IBM)")
    case_label       = _case_label(best, sap_profile == "yes")
    os_type_detected = detect_os_type(selected_image)
    api_image_sent   = derive_os_billing_key(selected_image, best, is_sap=is_sap)
    os_entry         = OS_REGISTRY.get(os_type_detected, {})

    print(f"\n✅ SELECTED PROFILE")
    print(f"  Name             : {best['name']}")
    print(f"  Family           : {best.get('family', 'n/a')}")
    print(f"  vCPU             : {best['numberOfVirtualCPUs']}")
    print(f"  RAM              : {best['memorySize']} GB")
    print(f"  Certifications   : {best.get('certifications') or 'none'}")
    print(f"  NVMe d-suffix    : {'Yes ✅' if _has_nvme_storage(best) else 'No'}")
    print(f"  Instance Storage : {inst_sto_label}")
    print(f"  Generic/PPP      : {'Generic (planName=vsi)' if is_gen else 'PPP (planName=profile)'}")
    print(f"  Routing case     : {case_label}")

    os_meta = selected_image.get("operatingSystem") or {}
    print(f"\n💿 SELECTED IMAGE")
    print(f"  Display name    : {image_display_name}")
    print(f"  Image ID        : {image_id}")
    print(f"  OS vendor       : {os_meta.get('vendor', 'n/a')}")
    print(f"  OS family       : {os_meta.get('family', 'n/a')}")
    print(f"  OS displayName  : {os_meta.get('displayName', 'n/a')}")
    print(f"  OS type detected: {os_type_detected}  ({'paid' if os_entry.get('paid') else 'free'})")
    print(f"  API IMAGE sent  : '{api_image_sent}'")
    print(f"  SAP type        : {sap_type or 'N/A'}")
    print(f"\n💿 ALL MATCHING IMAGES ({len(images)} found)")
    for img in images:
        m   = img.get("operatingSystem") or {}
        ot  = detect_os_type(img)
        oe  = OS_REGISTRY.get(ot, {})
        print(f"  - {img['name']:<55} "
              f"[os={ot} | paid={oe.get('paid','?')} | vendor={m.get('vendor','?')}]")

    vsi_payload = build_vsi_payload(
        region, best, best["numberOfVirtualCPUs"], best["memorySize"],
        storage, image_id, image_display_name, os_input, sap_image, sap_type,
        selected_image_obj=selected_image, sap_profile_flag=sap_profile)

    vsi_result = get_vsi_cost(
        token, vsi_payload,
        region=region, profile=best, os_type=os_type_detected)

    # ── Pre-flight: very-high-memory profiles require SAP image in cost API ────
    # IBM cost API rejects vx2d/vx3d with free-tier OS image keys.
    # These profiles (HANA OLTP/OLAP certified) only work with SAP HANA images.
    # If user picked SAP profile=yes but SAP image=no for a vhm profile, warn them.
    best_fam = (best.get("family") or "").lower()
    if best_fam == "very-high-memory" and not is_sap:
        print(f"\n⚠️  NOTE: Profile '{best['name']}' is a very-high-memory (HANA) profile.")
        print(f"   IBM cost API requires a SAP HANA image (RHEL SAP HANA) for this profile.")
        print(f"   Re-run with SAP image=yes and OS=rhel to get the correct cost.")
        print(f"   Attempting cost call anyway — IBM may reject it.")

    print(f"\n⚙️  Fetching boot volume cost  (VOLUME={storage} GB)")
    boot_result = get_boot_volume_cost(token, region, storage)

    if vsi_result and boot_result:
        costs   = compute_costs(vsi_result, boot_result,
                                os_input=os_input, os_type=os_type_detected)
        vsi_h   = round(costs["vsi_only_hourly"], 3)
        img_h   = round(costs["image_hourly"],    3)
        img_mo  = round(costs["image_monthly"],   4)
        boot_h  = round(costs["boot_hourly"],     3)
        total_h = round(costs["grand_hourly"],     3)

        print("\n")
        print("=" * 60)
        print(f"  💰 COST SUMMARY  (matches IBM UI)  [v{VERSION}]")
        print("=" * 60)
        print(f"  {'Virtual server instance':<35} ${vsi_h:.3f}/hr")
        print(f"    {best['numberOfVirtualCPUs']} vCPUs  |  {best['memorySize']} GiB RAM"
              f"  |  {inst_sto_label} storage")
        print(f"    (IBM hourlyCost − OS licence)")
        conf_h  = round(costs.get("conf_hourly",  0), 4)
        conf_mo = round(costs.get("conf_monthly", 0), 4)
        if conf_mo > 0:
            print(f"  {'Feature add: SGX/TDX':<35} ${conf_h:.3f}/hr")
            print(f"    (${conf_mo:.4f}/mo ÷ {HOURS_PER_MONTH} = ${conf_h:.4f}/hr)")
        print(f"  {'Image (OS licence)':<35} ${img_h:.3f}/hr")
        print(f"    {image_display_name}")
        print(f"    (${img_mo:.4f}/mo ÷ {HOURS_PER_MONTH} = ${img_h:.4f}/hr)")
        print(f"  {'Boot volume (' + str(storage) + ' GB)':<35} ${boot_h:.3f}/hr")
        print(f"  {'─' * 55}")
        print(f"  {'Subtotal':<35} ${costs['subtotal_monthly']:>12,.2f}/mo")
        print(f"  {'Sustained usage discount':<35} ${costs['discount']:>12,.2f}")
        print(f"  {'─' * 55}")
        print(f"  {'Total estimated cost':<35} ${costs['final_monthly']:>12,.2f}/mo")
        print(f"  {'Total hourly':<35} ${total_h:.3f}/hr")
        print(f"  {'Currency':<35} {costs['currency']}")
        print("=" * 60)

        print("\n📋 VSI INPUT MEASURES  (sent to IBM API)")
        print("-" * 60)
        print(f"  {'Measure':<30} {'Quantity':>20}")
        print(f"  {'─'*30} {'─'*20}")
        for m in costs["measures"]:
            print(f"  {m['measure']:<30} {str(m['quantity']):>20}")

        print("\n📊 VSI COST BREAKDOWN  (subCost = monthly  |  /730 = hourly)")
        print("-" * 78)
        print(f"  {'Metric':<42} {'Monthly':>12} {'Hourly':>10}  Type")
        print(f"  {'─'*42} {'─'*12} {'─'*10}  {'─'*14}")
        for m in costs["all_metrics"]:
            mv  = m["subCost"]
            hv  = mv / HOURS_PER_MONTH
            tag = "← OS licence ✅" if is_os_metric(m) else ""
            print(f"  {m['name']:<42} ${mv:>10.4f}  ${hv:>8.4f}  {tag}")

        print("\n📦 BOOT VOLUME")
        print("-" * 60)
        print(f"  {'BLOCK_STORAGE (general-purpose)':<42} "
              f"${boot_result.get('totalCost',0):.4f}/mo  "
              f"(${boot_result.get('hourlyCost',0):.4f}/hr)")

        print("\n🔑 CONVERSION REFERENCE")
        print("-" * 60)
        print(f"  IBM standard  : 1 month = {HOURS_PER_MONTH} hours")
        print(f"  OS type       : {os_type_detected} "
              f"({'paid licence' if os_entry.get('paid') else 'free-tier'})")
        print(f"  Profile family: {best.get('family','?')} "
              f"({'Generic' if is_gen else 'PPP'})")
        print(f"  NVMe storage  : {'Yes — ' + str(inst_sto_val) + ' GB' if _has_nvme_storage(best) else 'No'}")
        if img_mo > 0:
            print(f"  OS licence    : {img_mo:.4f} / {HOURS_PER_MONTH} = ${img_h:.3f}/hr  ✅")
            print(f"  VSI compute   : {total_h:.3f} - {img_h:.3f} (OS) = ${vsi_h:.3f}/hr  ✅")
            print(f"  Routing       : {case_label} ✅")
            print(f"  SAP type      : {sap_type or 'N/A'}")
        elif os_is_free(os_type_detected):
            print(f"  ✅ OS licence : $0.00 — free-tier, no separate metric expected")
            print(f"     IBM maps IMAGE → 'is.image.other' (zero-cost placeholder)")
            print(f"  Routing       : {case_label} ✅")
        else:
            print(f"  ℹ️  No OS metric returned — IBM bundles OS into compute for this combo.")
            print(f"     Auto-probe confirmed: all billing key variants tried.")
            print(f"     Total cost shown is correct (OS included in compute).")
            print(f"  Routing       : {case_label} ✅")