"""
IBM VSI Auto Cost Calculator  —  profile_selection26_v55_5.py
===================================================================
INTEGRATED VERSION: VSI cost + Boot volume + Attached block volumes

FIX v55.5
─────────
- _sap_image_rank() / select_best_image(): Keyword-based SAP image routing.
  BEFORE: Always preferred sap-hana over sap-applications regardless of
          what the user typed.
  AFTER:  Routes purely by keyword in the user's OS input:
            db / hana / database        → sap-hana image
            sap / app / application /
            dev / netweaver / nw /
            anything else (default)     → sap-applications image
  No RAM size or profile-family logic involved — name keyword only.

  New helpers added:
    _SAP_HANA_KEYWORDS        — tuple of keywords that trigger hana image
    _SAP_APPS_KEYWORDS        — tuple of keywords that trigger apps image
    _resolve_sap_image_type() — returns 'hana' or 'applications'
    _sap_image_rank()         — updated to accept prefer= argument
    select_best_image()       — updated to accept user_os_raw= argument

  Call-site changes in main():
    probe_img    = select_best_image(..., user_os_raw=os_raw)
    selected_image = select_best_image(..., user_os_raw=os_raw)

FIX v55.4
─────────
- select_cheapest_valid(): Two-pass profile search fixes cross-family
  ceiling matching (e.g. 88 vCPU / 1922 GB correctly selects vx3d-176x2816
  instead of cx3d-96x240).

FIX v55.3
─────────
- compute_costs(): Fixed double-discount bug.
- Attached block volume support added.
"""

import requests
import os
import re
import json
import copy
from dotenv import load_dotenv

load_dotenv()

VERSION         = "55.5"
IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"
HOURS_PER_MONTH = 730
SAP_HANA_MIN_RAM = 256

DEBUG = True
def dbg(*args):
    if DEBUG: print(*args)


# =============================================================================
# ATTACHED BLOCK VOLUME LIMITS
# =============================================================================
VOLUME_LIMITS = {
    "general-purpose": (10,  4800),
    "5iops-tier":      (5,   4800),
    "10iops-tier":     (10,  4800),
    "custom":          (100, 48000),
}

def validate_volume(plan: str, volume_gb: int):
    if plan not in VOLUME_LIMITS:
        raise ValueError(f"❌ Unknown block storage plan: '{plan}'. "
                         f"Choose from: {list(VOLUME_LIMITS.keys())}")
    lo, hi = VOLUME_LIMITS[plan]
    if not (lo <= volume_gb <= hi):
        raise ValueError(
            f"❌ Volume {volume_gb} GB is outside allowed range for '{plan}': "
            f"{lo} – {hi} GB")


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
# OS REGISTRY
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
        "billing_ppp":  "is.image.other",
        "billing_gen":  "is.image.ubuntu2",
        "user_aliases": ("debian",),
    },
    "rocky": {
        "keywords":     ("rocky",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",
        "billing_gen":  "is.image.ubuntu2",
        "user_aliases": ("rocky",),
    },
    "centos": {
        "keywords":     ("centos",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",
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
    "linux": {
        "keywords":     ("linux",),
        "paid":         False,
        "skip":         False,
        "billing_ppp":  "is.image.other",
        "billing_gen":  "is.image.ubuntu2",
        "user_aliases": ("linux",),
    },
}

_USER_ALIAS_MAP = {}
for _key, _entry in OS_REGISTRY.items():
    for _alias in _entry.get("user_aliases", ()):
        _USER_ALIAS_MAP[_alias] = _key

FREE_OS_KEYS = {k for k, v in OS_REGISTRY.items() if not v["paid"] and not v["skip"]}

def normalize_os(user_input: str) -> str:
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
    return "HANA" if ram_gb >= SAP_HANA_MIN_RAM else "NETWEAVER"

def parse_range(val: str):
    val = val.strip()
    if "-" in val:
        a, b = val.split("-", 1)
        return int(a), int(b)
    return int(val), None


# =============================================================================
# OS TYPE DETECTION
# =============================================================================
def detect_os_type(image_obj: dict) -> str:
    os_info  = image_obj.get("operatingSystem") or {}
    vendor   = os_info.get("vendor",      "").lower()
    family   = os_info.get("family",      "").lower()
    display  = os_info.get("displayName", "").lower()
    img_name = image_obj.get("name",      "").lower()
    corpus   = f"{vendor} {family} {display} {img_name}"

    for key, entry in OS_REGISTRY.items():
        if entry.get("skip"):
            if any(kw in corpus for kw in entry["keywords"]):
                return key

    for key, entry in OS_REGISTRY.items():
        if entry.get("paid") and not entry.get("skip"):
            if any(kw in corpus for kw in entry["keywords"]):
                return key

    for key, entry in OS_REGISTRY.items():
        if not entry.get("paid") and not entry.get("skip") and key != "linux":
            if any(kw in corpus for kw in entry["keywords"]):
                return key

    if "linux" in corpus:
        return "linux"
    return "unknown"


# =============================================================================
# NVMe / d-SUFFIX DETECTION
# =============================================================================
_NVME_PATTERN = re.compile(r'^(?!vx)[a-z]+\d+dc?-\d+x\d+')

def _has_nvme_storage(profile: dict) -> bool:
    name = profile.get("name", "").lower()
    return bool(_NVME_PATTERN.match(name))

D_SUFFIX_STORAGE_MAP: dict = {}


# =============================================================================
# PROFILE CLASSIFICATION REGISTRY
# =============================================================================
PROFILE_FAMILY_REGISTRY = {
    "memory":             {"plan_mode": "generic", "sends_storage": False, "storage_formula": "none"},
    "ultra-high-memory":  {"plan_mode": "generic", "sends_storage": True,  "storage_formula": "lookup"},
    "high-memory":        {"plan_mode": "generic", "sends_storage": True,  "storage_formula": "lookup"},
    "storage-opt":        {"plan_mode": "generic", "sends_storage": False, "storage_formula": "none"},
    "storage-optimized":  {"plan_mode": "generic", "sends_storage": False, "storage_formula": "none"},
    "very-high-memory":   {"plan_mode": "ppp",     "sends_storage": True,  "storage_formula": "vhm"},
    "balanced":           {"plan_mode": "ppp",     "sends_storage": True,  "storage_formula": "balanced"},
    "compute":            {"plan_mode": "ppp",     "sends_storage": True,  "storage_formula": "compute"},
}

def _get_family_entry(profile: dict) -> dict:
    family = (profile.get("family") or "").lower()
    name   = profile.get("name", "").lower()

    if family.startswith("flex-"):
        return {"plan_mode": "ppp", "sends_storage": False, "storage_formula": "none"}

    if family.startswith("gpu-"):
        return {"plan_mode": "ppp", "sends_storage": False, "storage_formula": "none"}

    if _has_nvme_storage(profile):
        gen_match = re.match(r'^[a-z]+(\d+)d', name)
        gen = int(gen_match.group(1)) if gen_match else 3
        if gen <= 2:
            plan_mode = "generic"
            dbg(f"  ℹ️  Gen-2 NVMe d-suffix '{name}' → generic billing")
        else:
            plan_mode = "ppp"
            dbg(f"  ℹ️  Gen-{gen} NVMe d-suffix '{name}' → PPP billing (INSTANCE_MULTI_TENANT=1)")
        return {"plan_mode": plan_mode, "sends_storage": True, "storage_formula": "nvme"}

    gen2_match = re.match(r'^[a-z]+2[^d]', name) or re.match(r'^[a-z]+2-', name)
    if gen2_match:
        return {"plan_mode": "generic", "sends_storage": False, "storage_formula": "none"}

    if family in PROFILE_FAMILY_REGISTRY:
        entry = PROFILE_FAMILY_REGISTRY[family].copy()
        if family == "very-high-memory" and not name.startswith("vx2d") \
                                        and not name.startswith("vx3d"):
            entry["plan_mode"]       = "generic"
            entry["sends_storage"]   = False
            entry["storage_formula"] = "none"
        return entry

    dbg(f"  ⚠️  Unknown family '{family}' ('{name}') → PPP fallback")
    return {"plan_mode": "ppp", "sends_storage": True, "storage_formula": "fallback"}


def profile_is_generic(profile: dict) -> bool:
    return _get_family_entry(profile)["plan_mode"] == "generic"

def profile_is_ppp(profile: dict) -> bool:
    return _get_family_entry(profile)["plan_mode"] == "ppp"

def profile_sends_storage(profile: dict) -> bool:
    disks = profile.get("localDisks")
    if disks is not None:
        return get_local_disk_storage(profile) > 0
    return _get_family_entry(profile)["sends_storage"]

def _is_gpu_family(family: str) -> bool:
    return family.lower().startswith("gpu-")

def _is_flex_family(family: str) -> bool:
    return family.lower().startswith("flex-")


# =============================================================================
# GPU PROFILE HELPERS
# =============================================================================
_GPU_CARD_MAP = {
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

def parse_gpu_measures(profile_name: str) -> tuple:
    name = profile_name.lower()
    if not name.startswith("gx"):
        return None
    if "-" not in name:
        return None
    after_dash = name.split("-", 1)[1]
    segments   = after_dash.split("x")
    if len(segments) < 3:
        return None
    gpu_seg = segments[2]
    import re as _re
    m = _re.match(r'(\d+)([a-z0-9]+)', gpu_seg)
    if not m:
        return None
    count_str = m.group(1)
    card_raw  = m.group(2)
    card = _GPU_CARD_MAP.get(card_raw)
    if not card:
        for suffix, card_val in sorted(_GPU_CARD_MAP.items(), key=lambda x: -len(x[0])):
            if card_raw.startswith(suffix):
                card = card_val
                break
        if not card:
            card = card_raw.upper()
    try:
        count = int(count_str)
    except ValueError:
        return None
    return (count, card)

def is_gpu_profile(profile: dict) -> bool:
    return profile.get("name","").lower().startswith("gx")


# =============================================================================
# STORAGE HELPERS
# =============================================================================
_NVME_STORAGE_CACHE: dict = {}

def _get_nvme_storage(profile: dict) -> int:
    name = profile["name"].lower()
    local_disk_sto = get_local_disk_storage(profile)
    if local_disk_sto > 0:
        return local_disk_sto
    if name in _NVME_STORAGE_CACHE:
        return _NVME_STORAGE_CACHE[name]
    if name in D_SUFFIX_STORAGE_MAP:
        return D_SUFFIX_STORAGE_MAP[name]
    print(f"  ⚠️  '{name}' has no localDisks data. Returning 0.")
    return 0

def get_local_disk_storage(profile: dict) -> int:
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
    local_sto = get_local_disk_storage(profile)
    if local_sto > 0:
        return local_sto
    entry   = _get_family_entry(profile)
    formula = entry.get("storage_formula", "fallback")
    memory  = profile["memorySize"]
    if formula == "none":
        return 0
    if formula == "nvme":
        return _get_nvme_storage(profile)
    if formula == "lookup":
        return 0
    if formula in ("balanced", "compute"):
        return 0
    if formula == "vhm":
        return 0
    s = int(round((memory * 15 / 14) / 8) * 8)
    return s

def get_storage_measure_name(profile: dict, verified_metric: str = None) -> str:
    if verified_metric:
        return "IS_LARGE_STORAGE" if "IS_LARGE_STORAGE" in verified_metric else "IS_STORAGE"
    fam = (profile.get("family") or "").lower()
    if "storage-optimized" in fam:
        return "IS_LARGE_STORAGE"
    return "IS_STORAGE"


# =============================================================================
# BILLING KEY DERIVATION
# =============================================================================
def _get_plan_mode(profile: dict) -> str:
    return _get_family_entry(profile)["plan_mode"]

def _free_tier_image_key(image_obj: dict) -> str:
    os_info = image_obj.get("operatingSystem") or {}
    family  = os_info.get("family", "").strip()
    if family:
        return family
    return "is.image.other"

def derive_os_billing_key(image_obj: dict, profile: dict, is_sap: bool = False) -> str:
    if is_sap:
        return image_obj.get("name", "") + "-vsi"
    os_key = detect_os_type(image_obj)
    entry  = OS_REGISTRY.get(os_key, OS_REGISTRY["linux"])
    is_ppp = _get_plan_mode(profile) == "ppp"
    if entry.get("skip"):
        return _free_tier_image_key(image_obj)
    if entry.get("paid"):
        return entry["billing_ppp"] if is_ppp else entry["billing_gen"]
    return _free_tier_image_key(image_obj)

def get_billing_key_fallback(os_input: str, profile: dict) -> str:
    entry  = OS_REGISTRY.get(os_input, OS_REGISTRY["linux"])
    is_ppp = _get_plan_mode(profile) == "ppp"
    if entry.get("paid"):
        return entry["billing_ppp"] if is_ppp else entry["billing_gen"]
    return "is.image.other"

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
        if sap_flag == "yes":
            sap_cert_keys = ["SAP_HANA", "SAP_NETWEAVER", "SAP_HANA_OLTP", "SAP"]
            if not any(any(k in c for k in sap_cert_keys) for c in certs): continue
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
# SELECT BEST PROFILE  (v55.4 two-pass ceiling fix)
# =============================================================================
def get_ceiling(val: int, arr: list) -> int:
    for x in sorted(set(arr)):
        if x >= val: return x
    return sorted(set(arr))[-1]

def _find_candidates(profiles, vcpu_exact, ram_exact):
    return [p for p in profiles
            if p["numberOfVirtualCPUs"] == vcpu_exact
            and p["memorySize"] == ram_exact]

def _find_candidates_gte(profiles, vcpu_min, ram_min):
    result = [p for p in profiles
              if p["numberOfVirtualCPUs"] >= vcpu_min
              and p["memorySize"] >= ram_min]
    result.sort(key=lambda p: (p["memorySize"], p["numberOfVirtualCPUs"]))
    return result


def fetch_profile_price(token, region, profile, storage=100, sap_type=None):
    name     = profile["name"]
    vcpu     = profile["numberOfVirtualCPUs"]
    memory   = profile["memorySize"]
    is_gen   = profile_is_generic(profile)
    send_sto = profile_sends_storage(profile)
    inst_sto = get_instance_storage(profile)
    measures = [
        {"measure": "MEMORY",  "quantity": memory},
        {"measure": "VCPU",    "quantity": vcpu},
        {"measure": "IMAGE",   "quantity": "is.image.other"},
    ]
    if send_sto:
        sto_measure = get_storage_measure_name(profile)
        measures.append({"measure": sto_measure, "quantity": inst_sto})
    gpu_info = parse_gpu_measures(name)
    if gpu_info:
        gpu_count, gpu_card = gpu_info
        measures.append({"measure": "GPU",      "quantity": gpu_count})
        measures.append({"measure": "GPU_CARD", "quantity": gpu_card})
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
            dyn_result, _, _, _ = _probe_billing_mode_dynamic(
                token, region, profile, inst_sto,
                "is.image.other", parse_gpu_measures(name))
            if dyn_result:
                return dyn_result["hourlyCost"]
            return float("inf")
        return data["data"]["virtualServerResourceCost"]["hourlyCost"]
    except Exception:
        return float("inf")


def select_cheapest_valid(token, region, profiles, vcpu_input, ram_input,
                          storage=100, sap_type=None,
                          vcpu_max=None, ram_max=None):
    print(f"\n🔧 Searching {len(profiles)} profiles...")

    all_vcpu_vals = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    all_ram_vals  = sorted(set(p["memorySize"]           for p in profiles))
    dbg(f"  ℹ️  Available vCPU values: {all_vcpu_vals}")
    dbg(f"  ℹ️  Available RAM  values: {all_ram_vals}")

    if not all_vcpu_vals or not all_ram_vals:
        return None

    if vcpu_max is not None or ram_max is not None:
        vcpu_lo = get_ceiling(vcpu_input, all_vcpu_vals)
        vcpu_hi = get_ceiling(vcpu_max or vcpu_input, all_vcpu_vals)
        ram_lo  = get_ceiling(ram_input,  all_ram_vals)
        ram_hi  = get_ceiling(ram_max  or ram_input,  all_ram_vals)

        candidates = [p for p in profiles
                      if vcpu_lo <= p["numberOfVirtualCPUs"] <= vcpu_hi
                      and ram_lo  <= p["memorySize"]           <= ram_hi]

        if not candidates:
            for r in all_ram_vals:
                if r > ram_hi:
                    candidates = [p for p in profiles
                                  if vcpu_lo <= p["numberOfVirtualCPUs"] <= vcpu_hi
                                  and ram_lo  <= p["memorySize"]           <= r]
                    if candidates:
                        dbg(f"  ℹ️  Expanded RAM upper bound to {r} GB")
                        break

        if not candidates:
            for v in all_vcpu_vals:
                if v > vcpu_hi:
                    for r in all_ram_vals:
                        if r >= ram_lo:
                            candidates = [p for p in profiles
                                          if vcpu_lo <= p["numberOfVirtualCPUs"] <= v
                                          and ram_lo  <= p["memorySize"]           <= r]
                            if candidates:
                                dbg(f"  ℹ️  Expanded vCPU upper bound to {v}, RAM to {r} GB")
                                break
                    if candidates:
                        break
    else:
        vcpu_ceil = get_ceiling(vcpu_input, all_vcpu_vals)
        ram_ceil  = get_ceiling(ram_input,  all_ram_vals)
        dbg(f"  ℹ️  vCPU ceiling: {vcpu_ceil}  |  RAM ceiling: {ram_ceil} GB")

        # Pass 1: exact match on both ceilings
        candidates = _find_candidates(profiles, vcpu_ceil, ram_ceil)
        if candidates:
            dbg(f"  ✅ Pass 1 exact match: {[p['name'] for p in candidates]}")
        else:
            dbg(f"  ℹ️  Pass 1: no profile with exactly {vcpu_ceil} vCPU "
                f"AND {ram_ceil} GB RAM — running Pass 2 (GTE search)")
            # Pass 2: any profile where vCPU >= vcpu_ceil AND RAM >= ram_ceil
            candidates = _find_candidates_gte(profiles, vcpu_ceil, ram_ceil)
            if candidates:
                dbg(f"  ✅ Pass 2 GTE match: {[p['name'] for p in candidates]}")
            else:
                dbg(f"  ℹ️  Pass 2 found nothing — trying RAM-only GTE")
                candidates = [p for p in profiles if p["memorySize"] >= ram_ceil]
                candidates.sort(key=lambda p: (p["memorySize"], p["numberOfVirtualCPUs"]))

    if not candidates:
        print("❌ No matching profile found")
        return None

    if len(candidates) == 1:
        dbg(f"  ✅ Single candidate: {candidates[0]['name']}")
        return candidates[0]

    print(f"\n💰 Fetching IBM prices for {len(candidates)} candidates...")
    priced = []
    for p in candidates:
        cost = fetch_profile_price(token, region, p, storage, sap_type)
        priced.append((cost, p))
    priced.sort(key=lambda x: x[0])

    print(f"\n📊 Candidate prices:")
    for cost, p in priced:
        flag = " ← SELECTED" if p is priced[0][1] else ""
        print(f"   {p['name']:<25} {p['numberOfVirtualCPUs']:>4} vCPU  "
              f"{p['memorySize']:>6} GB RAM  ${cost:.4f}/hr{flag}")

    return priced[0][1]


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
# DYNAMIC PROBES
# =============================================================================
def _probe_billing_mode_dynamic(token, region, profile, disk_sto, img, gpu_info):
    name   = profile["name"]
    vcpu   = profile["numberOfVirtualCPUs"]
    memory = profile["memorySize"]
    fam    = (profile.get("family") or "").lower()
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
                returned = [m["name"] for m in result.get("metrics", [])]
                if sto_measure == "IS_STORAGE" and any("IS_LARGE_STORAGE" in m for m in returned):
                    continue
                if sto_measure == "IS_LARGE_STORAGE" and not any("IS_LARGE_STORAGE" in m for m in returned):
                    continue
                mode = "PPP" if is_ppp else "Generic"
                dbg(f"  ✅ Dynamic probe: {mode} (planName='{plan_name}')")
                return result, plan_name, is_ppp, measures
            except Exception:
                continue
    return None, None, None, None


def _probe_confidential_dynamic(token, region, profile, base_measures, is_ppp):
    conf = (profile.get("confidentialComputingModes") or {})
    conf_default = conf.get("default", "disabled")
    if not conf_default or conf_default == "disabled":
        return None, None
    mode = conf_default.upper()
    candidates = [
        f"INSTANCE_MULTI_TENANT_{mode}",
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
                return result, cname
        except Exception:
            continue
    return None, None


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
def build_vsi_payload(region, profile, vcpu, memory, storage,
                      image_id, image_display_name,
                      os_input, sap_image_flag, sap_type=None,
                      selected_image_obj=None, sap_profile_flag=None):
    name           = profile["name"]
    is_sap         = sap_image_flag in ("yes", True)
    is_sap_profile = (sap_profile_flag in ("yes", True)) if sap_profile_flag is not None \
                     else is_sap
    is_gen   = profile_is_generic(profile)
    is_ppp   = profile_is_ppp(profile)
    is_flex  = _is_flex_family((profile.get("family") or "").lower())
    send_sto = profile_sends_storage(profile)
    inst_sto = get_instance_storage(profile)
    label    = _case_label(profile, is_sap_profile)

    def _img():
        if is_sap:
            return image_display_name + "-vsi"
        if selected_image_obj:
            os_k   = detect_os_type(selected_image_obj)
            cached = get_cached_billing_key(region, profile, os_k)
            if cached:
                return cached
            return derive_os_billing_key(selected_image_obj, profile, is_sap=False)
        return get_billing_key_fallback(os_input, profile)

    def _base_measures(img_key, include_storage=False, storage_val=0, is_ppp_mode=False):
        m = [
            {"measure": "MEMORY", "quantity": memory},
            {"measure": "VCPU",   "quantity": vcpu},
            {"measure": "IMAGE",  "quantity": img_key},
        ]
        if include_storage and storage_val > 0:
            sto_measure = get_storage_measure_name(profile)
            m.append({"measure": sto_measure, "quantity": storage_val})
        gpu_info = parse_gpu_measures(name)
        if gpu_info:
            gpu_count, gpu_card = gpu_info
            m.append({"measure": "GPU",      "quantity": gpu_count})
            m.append({"measure": "GPU_CARD", "quantity": gpu_card})
        if is_ppp_mode:
            m.append({"measure": "INSTANCE_MULTI_TENANT", "quantity": 1})
            conf_modes   = (profile.get("confidentialComputingModes") or {})
            conf_default = conf_modes.get("default", "disabled")
            if conf_default and conf_default.lower() != "disabled":
                conf_measure = f"INSTANCE_MULTI_TENANT_{conf_default.upper()}"
                m.append({"measure": conf_measure, "quantity": 1})
        return m

    img = _img()

    if is_gen:
        sto_note = f"{inst_sto} GB" if send_sto else "NOT sent"
        print(f"⚙️  Mode: {label}")
        print(f"     Profile → {name} | planName='vsi' | planPerProfile=False")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → {sto_note}")
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": "vsi", "country": "USA",
            "currency": "USD", "planPerProfile": False,
            "measures": _base_measures(img, send_sto, inst_sto, False)}}}
    else:
        if is_sap_profile:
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
            print(f"     IMAGE   → '{img}' | IS_STORAGE → NOT sent")
            return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
                "regionId": region, "planName": name, "country": "USA",
                "currency": "USD", "planPerProfile": True,
                "measures": _base_measures(img, False, 0, True)}}}
        else:
            print(f"⚙️  Mode: {label}")
            print(f"     Profile → {name} | planName='{name}' | planPerProfile=True")
            print(f"     IMAGE   → '{img}' | IS_STORAGE → {inst_sto} GB")
            return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
                "regionId": region, "planName": name, "country": "USA",
                "currency": "USD", "planPerProfile": True,
                "measures": _base_measures(img, send_sto, inst_sto, True)}}}


# =============================================================================
# AUTO-PROBE
# =============================================================================
def probe_and_fix_billing_key(token, region, profile, os_key, payload):
    candidates = _get_probe_candidates(os_key)
    if not candidates:
        return None, None
    print(f"\n🔬 Probing {len(candidates)} fallback keys for '{os_key}'...")
    for candidate in candidates:
        probe = copy.deepcopy(payload)
        for m in probe["variables"]["vsCostInput"]["measures"]:
            if m["measure"] == "IMAGE":
                m["quantity"] = candidate
        r = requests.post(IBM_GRAPHQL_URL, json=probe, headers=get_headers(token))
        d = r.json()
        if "errors" not in d:
            result = d["data"]["virtualServerResourceCost"]
            if _has_os_metric(result):
                print(f"  ✅ Working key found: '{candidate}'")
                store_cached_billing_key(region, profile, os_key, candidate)
                return result, candidate
    print(f"  ℹ️  No key produced OS metric — IBM bundles OS into compute here.")
    return None, None


# =============================================================================
# API CALLS
# =============================================================================
def get_vsi_cost(token, payload, region="", profile=None, os_type=""):
    dbg("\n🔍 EXACT PAYLOAD SENT TO IBM:")
    dbg(json.dumps(payload, indent=2))
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()

    if "errors" in data:
        err = data["errors"][0].get("message", "")
        print(f"\n❌ Primary payload rejected: {err}")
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
            r = requests.post(IBM_GRAPHQL_URL, json=probe, headers=get_headers(token))
            d = r.json()
            if "errors" not in d:
                print(f"✅ IMAGE='{c}' WORKS!")
                return d["data"]["virtualServerResourceCost"]

        if profile:
            print(f"🔄 Trying dynamic billing mode probe...")
            disk_sto = get_local_disk_storage(profile)
            dyn_result, dyn_plan, dyn_is_ppp, dyn_measures = _probe_billing_mode_dynamic(
                token, region, profile, disk_sto, "is.image.other",
                parse_gpu_measures(profile["name"]))
            if dyn_result:
                orig_img = next((m["quantity"] for m in base if m["measure"] == "IMAGE"),
                                "is.image.other")
                if os_type and orig_img not in ("is.image.other",):
                    os_entry_dyn = OS_REGISTRY.get(os_type, {})
                    if os_entry_dyn.get("paid"):
                        correct_img = (os_entry_dyn.get("billing_ppp", orig_img) if dyn_is_ppp
                                       else os_entry_dyn.get("billing_gen", orig_img))
                        orig_img = correct_img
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
                    dyn_result = retry_data["data"]["virtualServerResourceCost"]
                    conf_result, _ = _probe_confidential_dynamic(
                        token, region, profile, final_measures, dyn_is_ppp)
                    return conf_result if conf_result else dyn_result
                else:
                    if os_type:
                        fixed, key = probe_and_fix_billing_key(
                            token, region, profile, os_type, retry_payload)
                        if fixed:
                            dyn_result = fixed
                            conf_result, _ = _probe_confidential_dynamic(
                                token, region, profile, final_measures, dyn_is_ppp)
                            return conf_result if conf_result else dyn_result
                conf_result, _ = _probe_confidential_dynamic(
                    token, region, profile, dyn_measures, dyn_is_ppp)
                return conf_result if conf_result else dyn_result

        print("❌ All probes failed."); return None

    print("✅ Primary payload accepted by IBM")
    result = data["data"]["virtualServerResourceCost"]
    os_entry = OS_REGISTRY.get(os_type, {})
    if os_entry.get("paid") and profile and region and not _has_os_metric(result):
        fixed, key = probe_and_fix_billing_key(token, region, profile, os_type, payload)
        if fixed:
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
# ATTACHED BLOCK VOLUME COST
# =============================================================================
def get_attached_volume_cost(token: str, region: str,
                              plan_name: str, volume_gb: int,
                              country: str = "USA",
                              currency: str = "USD") -> dict | None:
    validate_volume(plan_name, volume_gb)
    payload = {
        "operationName": "getVolumeCost",
        "query": BOOT_VOLUME_QUERY,
        "variables": {"volumeCostInput": {
            "planName":  plan_name,
            "regionId":  region,
            "country":   country,
            "currency":  currency,
            "measures":  [{"measure": "VOLUME", "quantity": volume_gb}],
        }}
    }
    res = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))

    if not res.text or not res.text.strip():
        print(f"❌ Attached volume API: empty response — check region/plan")
        return None
    if res.text.lstrip().startswith("<"):
        print(f"❌ Attached volume API: got HTML instead of JSON (HTTP {res.status_code})")
        print(f"   This usually means the token expired mid-run. Try again.")
        return None

    try:
        data = res.json()
    except Exception as e:
        print(f"❌ Attached volume API: invalid JSON — {e}")
        print(f"   Raw: {res.text[:300]}")
        return None

    if "errors" in data:
        print(f"❌ Attached volume API error: {data['errors']}")
        return None
    return data["data"]["blockVolumeResourceCost"]


# =============================================================================
# COST CALCULATION  (v55.3 fix: no double-discount)
# =============================================================================
def compute_costs(vsi_result, boot_result, os_input="", os_type="",
                  attached_result=None):
    all_metrics      = vsi_result.get("metrics", [])
    print("\n🔍 RAW METRICS FROM IBM API:")
    for m in all_metrics:
        flag = " ← OS licence ✅" if is_os_metric(m) else ""
        print(f"   {m['name']:<42} subCost={m['subCost']:>12.4f}  "
              f"measureKey={m.get('measureKey') or 'null'}{flag}")

    vsi_total_hourly  = vsi_result.get("hourlyCost", 0)
    vsi_total_monthly = vsi_result.get("totalCost",  0)

    boot_hourly  = boot_result.get("hourlyCost", 0) if boot_result else 0
    boot_monthly = boot_result.get("totalCost",  0) if boot_result else 0

    image_monthly = extract_image_cost(all_metrics)
    image_hourly  = image_monthly / HOURS_PER_MONTH
    conf_monthly  = extract_confidential_cost(all_metrics)
    conf_hourly   = conf_monthly / HOURS_PER_MONTH

    attached_hourly  = 0.0
    attached_monthly = 0.0
    if attached_result:
        attached_hourly  = attached_result.get("hourlyCost", 0.0)
        attached_monthly = attached_result.get("totalCost",  0.0)

    _free = os_is_free(os_type) or os_is_free(os_input)
    if image_monthly == 0:
        if _free:
            print(f"\n✅ OS licence: $0.00 — '{os_input}' is free-tier")
        else:
            print(f"\n⚠️  No OS licence metric — IBM may bundle OS into compute here.")
    else:
        print(f"\n✅ OS licence: ${image_monthly:.4f}/mo ÷ {HOURS_PER_MONTH} = "
              f"${image_hourly:.4f}/hr")

    vsi_only = vsi_total_hourly - image_hourly - conf_hourly

    vsi_prediscount  = vsi_total_hourly * HOURS_PER_MONTH
    subtotal_monthly = vsi_prediscount + boot_monthly + attached_monthly
    discount         = vsi_total_monthly - vsi_prediscount
    final_monthly    = vsi_total_monthly + boot_monthly + attached_monthly
    grand_hourly     = vsi_total_hourly  + boot_hourly  + attached_hourly

    return {
        "vsi_only_hourly":    vsi_only,
        "vsi_total_monthly":  vsi_total_monthly,
        "image_hourly":       image_hourly,
        "image_monthly":      image_monthly,
        "conf_hourly":        conf_hourly,
        "conf_monthly":       conf_monthly,
        "boot_hourly":        boot_hourly,
        "boot_monthly":       boot_monthly,
        "attached_hourly":    attached_hourly,
        "attached_monthly":   attached_monthly,
        "grand_hourly":       grand_hourly,
        "subtotal_monthly":   subtotal_monthly,
        "discount":           discount,
        "final_monthly":      final_monthly,
        "currency":           vsi_result.get("currency", "USD"),
        "all_metrics":        all_metrics,
        "measures":           vsi_result.get("measures", []),
    }


# =============================================================================
# IMAGE SELECTION HELPERS  ← FIX v55.5: keyword-based SAP image routing
# =============================================================================

# Keywords that map to sap-hana image
_SAP_HANA_KEYWORDS = ("db", "hana", "database")

# Keywords that map to sap-applications image (also the default/fallback)
_SAP_APPS_KEYWORDS = ("sap", "app", "application", "dev", "netweaver", "nw")


def _resolve_sap_image_type(user_os_raw: str) -> str:
    """
    Returns 'hana' or 'applications' based purely on keywords in user input.

    Routing table:
      db / hana / database          → 'hana'
      sap / app / application / dev /
      netweaver / nw / anything else → 'applications'  (default)
    """
    s = user_os_raw.lower().strip()
    if any(kw in s for kw in _SAP_HANA_KEYWORDS):
        return "hana"
    return "applications"


def _sap_image_rank(img: dict, prefer: str = "applications") -> tuple:
    """
    prefer='hana'         → sap-hana images ranked first
    prefer='applications' → sap-applications images ranked first (default)
    """
    name    = img.get("name", "").lower()
    is_hana = "sap-hana" in name
    is_apps = "sap-applications" in name or "sap-application" in name

    if prefer == "hana":
        if is_hana: return (0, name)
        if is_apps: return (1, name)
    else:
        if is_apps: return (0, name)
        if is_hana: return (1, name)

    return (2, name)


def _image_build_num(name: str) -> int:
    m = re.search(r"-(\d+)$", name)
    return int(m.group(1)) if m else 0


def select_best_image(images: list, sap_flag: bool,
                      sap_type: str = None,
                      user_os_raw: str = "") -> dict:
    """
    Select the best image from a filtered list.

    For SAP images, preference is determined purely by keyword in user_os_raw:
      db / hana / database  → prefer sap-hana
      everything else       → prefer sap-applications  (default)

    Within the same preference tier, the highest build number wins
    (e.g. sap-applications-11 beats sap-applications-9).
    """
    if not images:
        return None
    if not sap_flag or len(images) == 1:
        return images[0]

    prefer = _resolve_sap_image_type(user_os_raw) if user_os_raw else "applications"
    dbg(f"  ℹ️  SAP image preference: '{prefer}' (from os_raw='{user_os_raw}')")

    ranked = sorted(images,
                    key=lambda i: (_sap_image_rank(i, prefer)[0],
                                   -_image_build_num(i.get("name", ""))))
    return ranked[0]


# =============================================================================
# MAIN
# =============================================================================
if __name__ == "__main__":
    print(f"\n🌍 IBM VSI AUTO COST CALCULATOR  [v{VERSION}]\n")
    token = get_iam_token()
    print("✅ IAM Token generated\n")

    region          = input("Region (e.g. us-south): ").strip()
    vcpu, vcpu_max  = parse_range(input("vCPU (e.g. 24 or 64-96): "))
    memory, ram_max = parse_range(input("RAM GB (e.g. 96 or 384-1536): "))
    storage         = int(input("Boot volume storage (GB) [default 100]: ").strip() or "100")
    os_raw          = input("OS (e.g. rhel / ubuntu / sles / windows / sap / hana / db): ").strip()
    arch_raw        = input("Arch (amd64/s390x) [default: amd64]: ").strip() or "amd64"
    sap_profile_raw = input("SAP profile? (yes/no) [default: no]: ").strip().lower()
    sap_image_raw   = input("SAP image?   (yes/no) [default: no]: ").strip().lower()

    print("\n── Attached Block Volume (optional) ──")
    print("   Plans: general-purpose | 5iops-tier | 10iops-tier | custom")
    print("   Leave blank to skip attached volume")
    attached_plan_raw = input("Attached volume plan [blank = skip]: ").strip().lower()
    attached_gb       = 0
    attached_plan     = None
    if attached_plan_raw:
        if attached_plan_raw not in VOLUME_LIMITS:
            print(f"⚠️  Unknown plan '{attached_plan_raw}' — skipping attached volume")
            attached_plan_raw = ""
        else:
            attached_plan = attached_plan_raw
            try:
                attached_gb = int(input("Attached volume size (GB): ").strip())
                validate_volume(attached_plan, attached_gb)
            except ValueError as ve:
                print(f"⚠️  {ve} — skipping attached volume")
                attached_plan = None
                attached_gb   = 0

    sap_profile = sap_profile_raw or "no"
    sap_image   = sap_image_raw   or "no"

    if storage <= 0: storage = 100

    os_input = normalize_os(os_raw)
    arch     = normalize_arch(arch_raw)

    exact_image_name = os_raw.strip() if os_raw.strip().startswith("ibm-") else None
    if exact_image_name:
        if "redhat" in exact_image_name or "rhel" in exact_image_name:   os_input = "rhel"
        elif "sles" in exact_image_name or "suse" in exact_image_name:   os_input = "sles"
        elif "ubuntu" in exact_image_name:                               os_input = "ubuntu"
        elif "windows" in exact_image_name:                              os_input = "windows"
        elif "centos" in exact_image_name:                               os_input = "centos"

    sap_type = None

    print(f"\nℹ️  OS='{os_raw}' → '{os_input}' | ARCH={arch} | "
          f"SAP profile={sap_profile} | SAP image={sap_image}")
    if attached_plan:
        print(f"ℹ️  Attached volume: {attached_gb} GB  [{attached_plan}]")
    else:
        print(f"ℹ️  Attached volume: none")

    print("\n🔄 Fetching profiles and images...")
    all_profiles = fetch_profiles(token, region)
    all_images   = fetch_images(token, region)
    print(f"ℹ️  Raw: {len(all_profiles)} profiles | {len(all_images)} images")

    profiles = filter_profiles(all_profiles, arch, sap_profile, sap_type)

    if exact_image_name:
        exact_match = [img for img in all_images
                       if img["name"].lower() == exact_image_name.lower()]
        if exact_match:
            images = exact_match
            sap_image = "yes" if "sap" in exact_image_name.lower() else "no"
        else:
            print(f"⚠️  Exact image '{exact_image_name}' not found — falling back")
            images = filter_images(all_images, os_input, arch, sap_image)
    else:
        images = filter_images(all_images, os_input, arch, sap_image)

    print(f"ℹ️  After filter: {len(profiles)} profiles | {len(images)} images")

    if not profiles:
        print("❌ No profiles found"); exit()
    if not images:
        alt    = "no" if sap_image == "yes" else "yes"
        images = filter_images(all_images, os_input, arch, alt)
        if images:
            print(f"⚠️  Falling back to SAP={alt} images")
            sap_image = alt
        else:
            print(f"❌ No images found"); exit()

    best = select_cheapest_valid(token, region, profiles, vcpu, memory, storage,
                                  sap_type, vcpu_max=vcpu_max, ram_max=ram_max)
    if not best:
        print("❌ No matching profile"); exit()

    if sap_image == "yes" and sap_profile != "yes":
        sap_profile = "yes"

    images = filter_images(all_images, os_input, arch, sap_image)
    if not images:
        alt    = "no" if sap_image == "yes" else "yes"
        images = filter_images(all_images, os_input, arch, alt)
        if images:
            sap_image   = alt
            sap_profile = "yes" if alt == "yes" else sap_profile
        else:
            print("❌ No images found"); exit()

    if "yes" in [sap_profile, sap_image] and sap_image == "yes":
        # ── FIX v55.5: pass user_os_raw so probe also respects keyword routing ──
        probe_img = select_best_image(
            filter_images(all_images, os_input, arch, "yes"), True,
            user_os_raw=os_raw)
        if probe_img:
            img_name_lower = probe_img["name"].lower()
            if "sap-hana" in img_name_lower:
                sap_type = "HANA"
            elif "sap-applications" in img_name_lower:
                sap_type = "NETWEAVER"
            else:
                sap_type = detect_sap_type(best["memorySize"])
            print(f"\n✅ SAP type: {sap_type} [{probe_img['name']}]")
            print(f"   (image preference: '{_resolve_sap_image_type(os_raw)}' "
                  f"← based on os_raw='{os_raw}')")

    # ── FIX v55.5: pass user_os_raw for final image selection ─────────────────
    selected_image     = select_best_image(images, sap_flag=(sap_image == "yes"),
                                           user_os_raw=os_raw)
    raw_id             = selected_image["id"]
    image_id           = raw_id.split("~")[-1] if "~" in raw_id else raw_id
    image_display_name = selected_image["name"]

    is_sap           = sap_image in ("yes", True)
    is_gen           = profile_is_generic(best)
    inst_sto_val     = get_instance_storage(best)
    inst_sto_label   = (f"{inst_sto_val} GB" if profile_sends_storage(best)
                        else "N/A (not sent to IBM)")
    os_type_detected = detect_os_type(selected_image)
    api_image_sent   = derive_os_billing_key(selected_image, best, is_sap=is_sap)
    os_entry         = OS_REGISTRY.get(os_type_detected, {})

    print(f"\n✅ SELECTED PROFILE: {best['name']}")
    print(f"   Family: {best.get('family','n/a')} | "
          f"{best['numberOfVirtualCPUs']} vCPU | {best['memorySize']} GB RAM | "
          f"{'NVMe ✅' if _has_nvme_storage(best) else 'No NVMe'} | "
          f"{'Generic' if is_gen else 'PPP'}")

    print(f"\n💿 SELECTED IMAGE: {image_display_name}")

    vsi_payload = build_vsi_payload(
        region, best, best["numberOfVirtualCPUs"], best["memorySize"],
        storage, image_id, image_display_name, os_input, sap_image, sap_type,
        selected_image_obj=selected_image, sap_profile_flag=sap_profile)

    vsi_result = get_vsi_cost(
        token, vsi_payload,
        region=region, profile=best, os_type=os_type_detected)

    print(f"\n⚙️  Fetching boot volume cost ({storage} GB)...")
    boot_result = get_boot_volume_cost(token, region, storage)

    attached_result = None
    if attached_plan and attached_gb > 0:
        print(f"\n⚙️  Fetching attached volume cost ({attached_gb} GB, {attached_plan})...")
        attached_result = get_attached_volume_cost(
            token, region, attached_plan, attached_gb)
        if attached_result:
            print(f"✅ Attached volume: ${attached_result['hourlyCost']:.4f}/hr  "
                  f"(${attached_result['totalCost']:.4f}/mo)")
        else:
            print("⚠️  Attached volume cost fetch failed — skipping")

    if vsi_result and boot_result:
        costs       = compute_costs(vsi_result, boot_result,
                                    os_input=os_input, os_type=os_type_detected,
                                    attached_result=attached_result)
        vsi_h       = round(costs["vsi_only_hourly"],  3)
        img_h       = round(costs["image_hourly"],     3)
        img_mo      = round(costs["image_monthly"],    4)
        boot_h      = round(costs["boot_hourly"],      3)
        attached_h  = round(costs["attached_hourly"],  3)
        attached_mo = round(costs["attached_monthly"], 4)
        total_h     = round(costs["grand_hourly"],     3)
        conf_h      = round(costs.get("conf_hourly",   0), 4)
        conf_mo     = round(costs.get("conf_monthly",  0), 4)

        print("\n")
        print("=" * 60)
        print(f"  💰 COST SUMMARY  (matches IBM UI)  [v{VERSION}]")
        print("=" * 60)

        print(f"  {'Virtual server instance':<35} ${vsi_h:.3f}/hr")
        print(f"    {best['numberOfVirtualCPUs']} vCPUs  |  {best['memorySize']} GiB RAM"
              f"  |  {inst_sto_label} storage")

        if conf_mo > 0:
            print(f"  {'Feature add: SGX/TDX':<35} ${conf_h:.3f}/hr")
            print(f"    (${conf_mo:.4f}/mo ÷ {HOURS_PER_MONTH} = ${conf_h:.4f}/hr)")

        print(f"  {'Image (OS licence)':<35} ${img_h:.3f}/hr")
        print(f"    {image_display_name}")
        print(f"    (${img_mo:.4f}/mo ÷ {HOURS_PER_MONTH} = ${img_h:.4f}/hr)")

        print(f"  {'Boot volume (' + str(storage) + ' GB)':<35} ${boot_h:.3f}/hr")

        if attached_result and attached_h > 0:
            print(f"  {'Attached block volumes (1)':<35} ${attached_h:.3f}/hr")
            print(f"    {attached_gb} GB  [{attached_plan}]")
            print(f"    (${attached_mo:.4f}/mo ÷ {HOURS_PER_MONTH} = ${attached_h:.4f}/hr)")
        else:
            print(f"  {'Attached block volumes':<35} none")

        print(f"  {'Network interface':<35} provided")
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

        if attached_result:
            print("\n📦 ATTACHED BLOCK VOLUME")
            print("-" * 60)
            att_tc = attached_result.get("totalCost",  0)
            att_hc = attached_result.get("hourlyCost", 0)
            print(f"  {'BLOCK_STORAGE (' + attached_plan + ')':<42} "
                  f"${att_tc:.4f}/mo  (${att_hc:.4f}/hr)")
            print(f"  Volume: {attached_gb} GB")

        print("\n🔑 CONVERSION REFERENCE")
        print("-" * 60)
        print(f"  IBM standard  : 1 month = {HOURS_PER_MONTH} hours")
        print(f"  OS type       : {os_type_detected} "
              f"({'paid licence' if os_entry.get('paid') else 'free-tier'})")
        print(f"  Profile family: {best.get('family','?')} "
              f"({'Generic' if is_gen else 'PPP'})")
        print(f"  NVMe storage  : "
              f"{'Yes — ' + str(inst_sto_val) + ' GB' if _has_nvme_storage(best) else 'No'}")
        if attached_plan:
            lo, hi = VOLUME_LIMITS[attached_plan]
            print(f"  Attached vol  : {attached_gb} GB [{attached_plan}]  "
                  f"(valid range: {lo}–{hi} GB)")
        if img_mo > 0:
            print(f"  OS licence    : {img_mo:.4f} / {HOURS_PER_MONTH} = ${img_h:.3f}/hr  ✅")
        elif os_is_free(os_type_detected):
            print(f"  OS licence    : $0.00 — free-tier ✅")
        else:
            print(f"  OS metric     : IBM bundles OS into compute for this combo.")
        print(f"  SAP img pref  : '{_resolve_sap_image_type(os_raw)}' "
              f"(os_raw='{os_raw}') ✅")
        print(f"  Routing       : {_case_label(best, sap_profile == 'yes')} ✅")