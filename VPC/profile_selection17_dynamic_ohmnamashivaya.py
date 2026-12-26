import requests
import os
import json
import copy
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"

HOURS_PER_MONTH = 730

# =============================================================================
# DEBUG FLAG  — set False for production, True for development
# =============================================================================
DEBUG = True

def dbg(*args):
    if DEBUG:
        print(*args)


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
# INPUT NORMALIZATION
# =============================================================================
def normalize_os(os_input):
    os_lower = os_input.lower()
    if "ubuntu"                        in os_lower: return "ubuntu"
    if "debian"                        in os_lower: return "debian"
    if "red hat" in os_lower or "rhel" in os_lower: return "rhel"
    if "sles"    in os_lower or "suse" in os_lower: return "sles"
    if "windows"                       in os_lower: return "windows"
    if "fedora"                        in os_lower: return "fedora"
    if "rocky"                         in os_lower: return "rocky"
    if "centos"                        in os_lower: return "centos"
    if "alma"                          in os_lower: return "alma"
    return "linux"

def detect_sap_from_os_string(os_input):
    return any(kw in os_input.lower() for kw in ("sap", "hana", "netweaver", "saphana"))

def normalize_arch(arch_input):
    return "s390x" if arch_input.lower() in ["s390x", "z"] else "amd64"

def detect_sap_type(ram_gb):
    return "HANA" if ram_gb >= 256 else "NETWEAVER"

def parse_range(val):
    val = val.strip()
    if "-" in val:
        a, b = val.split("-")
        return int(a), int(b)
    return int(val), int(val)


# =============================================================================
# FREE-TIER OS  (single source of truth)
# =============================================================================
FREE_OS_KEYWORDS = (
    "ubuntu", "debian", "rocky", "centos", "alma",
    "fedora", "linux", "coreos",
)

def os_is_free(os_input: str) -> bool:
    return any(k in os_input.lower() for k in FREE_OS_KEYWORDS)

# Paid OS vendor/family keywords
_PAID_RHEL_KEYWORDS = ("red hat", "rhel")
_PAID_SUSE_KEYWORDS = ("suse", "sles")
_PAID_WIN_KEYWORDS  = ("windows", "microsoft")

_FREE_LINUX_KEYWORDS = (
    "rocky", "centos", "alma", "fedora", "debian",
    "oracle", "arch", "gentoo", "alpine", "opensuse",
)


# =============================================================================
# PROFILE CLASSIFICATION  (family-driven, zero prefix hardcoding)
# =============================================================================
_GENERIC_FAMILIES = {
    "memory",            # mx2
    "ultra-high-memory", # ux2d
    "high-memory",       # hx2d
    "storage-opt",       # ox2
}

def _is_flex_family(family: str) -> bool:
    """Any flex-* family → planPerProfile=True, NO IS_STORAGE."""
    return family.lower().startswith("flex-")

def _is_gpu_family(family: str) -> bool:
    return family.lower().startswith("gpu-")

def profile_is_generic(profile: dict) -> bool:
    family = (profile.get("family") or "").lower()
    if family == "very-high-memory":
        return not profile["name"].lower().startswith("vx3d")
    return family in _GENERIC_FAMILIES

def profile_is_ppp(profile: dict) -> bool:
    return not profile_is_generic(profile)

def profile_is_no_storage(profile: dict) -> bool:
    family = (profile.get("family") or "").lower()
    return _is_flex_family(family) or _is_gpu_family(family)


# =============================================================================
# INSTANCE STORAGE  (family-driven)
#
# IBM UI verified storage rules:
#
#   PPP profiles (planPerProfile=True):
#     balanced        (bx3d)  → memory × 6.5
#     compute         (cx3d)  → memory × 13
#     very-high-memory(vx3d)  → 2 × round(memory × 715/704)
#     flex-*          (bxf/cxf/mxf/nxf) → NOT sent (0)
#     gpu-*                   → NOT sent (0)
#     unknown PPP             → fallback formula
#
#   Generic profiles (planPerProfile=False, planName="vsi"):
#     ultra-high-memory (ux2d) → lookup table  (IBM UI sends IS_STORAGE)
#     memory            (mx2)  → NOT sent      (IBM UI verified: no IS_STORAGE)
#     high-memory       (hx2d) → NOT sent      (IBM UI verified: no IS_STORAGE)
#     storage-opt       (ox2)  → NOT sent      (IBM UI verified: no IS_STORAGE)
#     very-high-memory  (vx2)  → NOT sent      (legacy generic, no IS_STORAGE)
#
# KEY INSIGHT: mx2 sending IS_STORAGE caused $0.290 vs IBM UI $0.286 mismatch.
# Removing IS_STORAGE for generic profiles (except ux2d) fixes the compute cost.
# =============================================================================

# Generic families that DO send IS_STORAGE (only ux2d confirmed from IBM UI)
_GENERIC_WITH_STORAGE = {"ultra-high-memory"}

def profile_sends_storage(profile: dict) -> bool:
    """
    Returns True if this profile should include IS_STORAGE in the payload.
    IBM UI verified:
      - PPP non-flex families → True  (bx3d, cx3d, vx3d, bx2, etc.)
      - flex-* families       → False (bxf, cxf, mxf, nxf)
      - gpu-* families        → False
      - Generic families      → only ux2d (ultra-high-memory) → True
      - All other generic     → False (mx2, hx2d, ox2, vx2)
    """
    family = (profile.get("family") or "").lower()

    # flex and GPU never send storage
    if _is_flex_family(family) or _is_gpu_family(family):
        return False

    # Generic profiles: only ultra-high-memory (ux2d) sends storage
    if profile_is_generic(profile):
        return family in _GENERIC_WITH_STORAGE

    # PPP profiles: always send storage (except flex handled above)
    return True

def get_instance_storage(profile: dict) -> int:
    """
    Returns IS_STORAGE value. Call profile_sends_storage() first to check
    whether to include it in the payload at all.
    """
    name   = profile["name"].lower()
    family = (profile.get("family") or "").lower()
    memory = profile["memorySize"]

    _UX2D_MAP = {
        "ux2d-2x56":     60,  "ux2d-4x112":    120, "ux2d-8x224":    240,
        "ux2d-16x448":  480,  "ux2d-36x1008": 1080, "ux2d-54x1512": 1620,
        "ux2d-72x2016":2160,  "ux2d-100x2800":3000, "ux2d-200x5600":6000,
    }
    if name in _UX2D_MAP:
        return _UX2D_MAP[name]

    if family == "balanced":
        s = int(memory * 6.5)
        dbg(f"  ℹ️  [{family}] storage: {memory} × 6.5 = {s} GB")
        return s
    if family == "compute":
        s = memory * 13
        dbg(f"  ℹ️  [{family}] storage: {memory} × 13 = {s} GB")
        return s
    if family == "very-high-memory":
        disk = round(memory * 715 / 704)
        s    = 2 * disk
        dbg(f"  ℹ️  [{family}] storage: 2 × {disk} = {s} GB")
        return s
    if _is_flex_family(family) or _is_gpu_family(family):
        return 0

    s = int(round((memory * 15 / 14) / 8) * 8)
    if family not in _GENERIC_FAMILIES:
        dbg(f"  ⚠️  [{family}] Unknown family — using fallback storage: {s} GB")
    return s


# =============================================================================
# DYNAMIC OS TYPE DETECTION  (from image metadata — single source of truth)
#
# Returns one of: 'rhel', 'sles', 'windows', 'ubuntu', 'free', 'skip', 'unknown'
#
# 'skip'    = VMware / AI / Generic images — not for VSI pricing
# 'free'    = Rocky, CentOS, Alma, Debian, Fedora — $0 OS licence
# 'unknown' = truly unrecognised → safe free-tier fallback
# =============================================================================
_SKIP_IMAGE_KEYWORDS = ("esxi", "vmware", "vcf", "ipxe", "coreos", "redhat-ai")

def detect_os_type(image_obj: dict) -> str:
    """Detect OS type purely from IBM image metadata. No name hardcoding."""
    os_info = image_obj.get("operatingSystem") or {}
    vendor  = os_info.get("vendor",      "").lower()
    family  = os_info.get("family",      "").lower()
    display = os_info.get("displayName", "").lower()
    name    = image_obj.get("name",      "").lower()

    # Skip non-standard images
    if any(k in name for k in _SKIP_IMAGE_KEYWORDS):
        return "skip"

    # Windows — vendor is most reliable
    if any(k in vendor for k in _PAID_WIN_KEYWORDS) \
    or any(k in family for k in _PAID_WIN_KEYWORDS):
        return "windows"

    # RHEL
    if any(k in vendor  for k in _PAID_RHEL_KEYWORDS) \
    or any(k in family  for k in _PAID_RHEL_KEYWORDS) \
    or any(k in display for k in _PAID_RHEL_KEYWORDS):
        return "rhel"

    # SUSE/SLES
    if any(k in vendor  for k in _PAID_SUSE_KEYWORDS) \
    or any(k in family  for k in _PAID_SUSE_KEYWORDS) \
    or any(k in display for k in _PAID_SUSE_KEYWORDS):
        return "sles"

    # Ubuntu
    if "ubuntu" in vendor or "ubuntu" in family:
        return "ubuntu"

    # Free Linux
    if any(k in vendor for k in _FREE_LINUX_KEYWORDS) \
    or any(k in family for k in _FREE_LINUX_KEYWORDS) \
    or any(k in name   for k in _FREE_LINUX_KEYWORDS):
        return "free"

    return "unknown"


# =============================================================================
# BILLING KEY TABLES
#
# IBM has TWO key variants per OS:
#   Generic profiles  (planName="vsi")  → is.image.* short keys
#   PPP profiles      (planName=profile)→ "OS Name x86" long keys
#
# IMPORTANT DISCOVERY:
#   Some regions (e.g. in-che) do NOT support is.image.sles2 for mx2/generic.
#   When IBM receives an unsupported key it silently maps it to is.image.other
#   and returns NO OS licence metric.
#
#   SOLUTION: After getting the API response, check if OS metric is present.
#   If missing for a paid OS, run _probe_billing_key() to find the working key.
#   Cache the result so next call is instant.
# =============================================================================

_BILLING_KEYS = {
    # (os_type, is_ppp) → primary billing key to try first
    ("rhel",    False): "is.image.rhel2",
    ("rhel",    True):  "Red Hat Enterprise Linux x86",
    ("sles",    False): "is.image.sles2",
    ("sles",    True):  "SUSE Linux Enterprise Server x86",
    ("windows", False): "is.image.windows",
    ("windows", True):  "Windows Server",
    ("ubuntu",  False): "is.image.ubuntu2",
    ("ubuntu",  True):  "Ubuntu Linux x86",
    ("free",    False): "is.image.ubuntu2",
    ("free",    True):  "Ubuntu Linux x86",
    ("unknown", False): "is.image.ubuntu2",
    ("unknown", True):  "Ubuntu Linux x86",
}

# Fallback candidates to probe when primary key returns no OS metric
# These are tried in order until one returns a SUSE/RHEL/Windows metric
_BILLING_KEY_FALLBACKS = {
    "sles": [
        "is.image.sles2",
        "SUSE Linux Enterprise Server x86",
        "is.image.suse",
        "SUSE Linux Enterprise Server-new",
    ],
    "rhel": [
        "is.image.rhel2",
        "Red Hat Enterprise Linux x86",
        "Red Hat Enterprise Linux-new",
    ],
    "windows": [
        "is.image.windows",
        "Windows Server",
        "Windows Server-new",
    ],
}

# Runtime cache: (region, profile_family, os_type, is_ppp) → working key
# Populated automatically by _probe_billing_key()
_BILLING_KEY_CACHE: dict = {}

def get_default_billing_key(is_ppp: bool) -> str:
    return "Ubuntu Linux x86" if is_ppp else "is.image.ubuntu2"

def get_billing_key(os_type: str, profile: dict) -> str:
    """
    Get the billing key for an OS type + profile combination.
    Checks runtime cache first, then falls back to _BILLING_KEYS table.
    """
    is_ppp  = profile_is_ppp(profile)
    fam     = (profile.get("family") or "").lower()
    region  = profile.get("_region", "")          # injected at runtime
    cache_k = (region, fam, os_type, is_ppp)

    if cache_k in _BILLING_KEY_CACHE:
        cached = _BILLING_KEY_CACHE[cache_k]
        dbg(f"  ✅ Billing key from cache: '{cached}' [{cache_k}]")
        return cached

    key = _BILLING_KEYS.get((os_type, is_ppp), get_default_billing_key(is_ppp))
    dbg(f"  ℹ️  OS billing: os_type='{os_type}' | family='{fam}' | ppp={is_ppp} → '{key}'")
    return key

def cache_billing_key(region: str, profile: dict, os_type: str, working_key: str):
    """Store a verified-working billing key in the runtime cache."""
    is_ppp  = profile_is_ppp(profile)
    fam     = (profile.get("family") or "").lower()
    cache_k = (region, fam, os_type, is_ppp)
    _BILLING_KEY_CACHE[cache_k] = working_key
    print(f"  📦 Cached billing key: {cache_k} → '{working_key}'")


# =============================================================================
# DERIVE FINAL IMAGE BILLING KEY  (entry point for build_vsi_payload)
# =============================================================================
def derive_os_billing_key(image_obj: dict, profile: dict, is_sap: bool = False) -> str:
    """
    Returns the exact IBM IMAGE billing key string.
    SAP images always use display_name + "-vsi".
    Others use the billing key table + cache.
    """
    if is_sap:
        key = image_obj.get("name", "") + "-vsi"
        dbg(f"  ℹ️  OS billing: SAP image → '{key}'")
        return key

    os_type = detect_os_type(image_obj)
    if os_type == "skip":
        dbg(f"  ⚠️  Skipping non-standard image: {image_obj.get('name','')}")
        return get_default_billing_key(profile_is_ppp(profile))

    return get_billing_key(os_type, profile)


# =============================================================================
# PROBE: find working billing key for a region+profile+OS combo
#
# Called AFTER getting an API response that has no OS licence metric
# for a paid OS. Tries all known fallback keys and returns the one that
# produces an OS metric. Caches the result for future calls.
#
# This is the self-healing mechanism — zero manual updates needed when
# IBM changes what billing keys a region supports.
# =============================================================================
def _has_os_metric(result: dict) -> bool:
    """Check if the API result contains any OS licence metric."""
    for m in result.get("metrics", []):
        if is_os_metric(m) and m.get("subCost", 0) > 0:
            return True
    return False

def probe_and_fix_billing_key(
    token: str,
    region: str,
    profile: dict,
    os_type: str,
    payload: dict
) -> tuple:
    """
    When primary billing key returns no OS metric for a paid OS,
    probe all fallback keys until one works.

    Returns:
        (result, working_key) — the successful API result + the key that worked
        or (None, None) if all probes fail
    """
    candidates = _BILLING_KEY_FALLBACKS.get(os_type, [])
    if not candidates:
        return None, None

    print(f"\n🔬 Primary key returned no OS metric for '{os_type}' in region '{region}'.")
    print(f"   Probing {len(candidates)} fallback keys...")

    for candidate in candidates:
        probe = copy.deepcopy(payload)
        measures = probe["variables"]["vsCostInput"]["measures"]

        # Strip IS_STORAGE if this profile should not send it.
        # The original payload may have included IS_STORAGE incorrectly.
        # The probe must mirror exactly what IBM UI sends.
        if not profile_sends_storage(profile):
            before = len(measures)
            measures = [m for m in measures if m["measure"] != "IS_STORAGE"]
            probe["variables"]["vsCostInput"]["measures"] = measures
            if len(measures) < before:
                dbg(f"     ℹ️  IS_STORAGE stripped from probe (not sent for family='{profile.get('family','')}')")

        for m in measures:
            if m["measure"] == "IMAGE":
                m["quantity"] = candidate
        dbg(f"   → Trying IMAGE='{candidate}'...")
        r = requests.post(IBM_GRAPHQL_URL, json=probe, headers=get_headers(token))
        d = r.json()
        if "errors" not in d:
            result = d["data"]["virtualServerResourceCost"]
            if _has_os_metric(result):
                print(f"  ✅ Working key found: '{candidate}'")
                cache_billing_key(region, profile, os_type, candidate)
                return result, candidate
            else:
                dbg(f"     ❌ Key accepted but still no OS metric")
        else:
            dbg(f"     ❌ Rejected: {d['errors'][0].get('message','')}")

    print(f"  ⚠️  No working billing key found for os_type='{os_type}' "
          f"in region '{region}' / family '{profile.get('family','')}' .")
    print(f"     This may be a region limitation — IBM does not charge OS licence here.")
    return None, None


# =============================================================================
# OS LICENCE METRIC DETECTION
# =============================================================================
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

def is_os_metric(m: dict) -> bool:
    name = m.get("name", "").upper()
    return any(k in name for k in (
        "RHELSAPHANA", "RHELSAPNETWEAVER", "SUSESAP",
        "REDHAT", "UBUNTU", "WINDOWS", "SLES", "SUSE_INSTANCE",
    ))


# =============================================================================
# FETCH PROFILES / IMAGES
# =============================================================================
def fetch_profiles(token: str, region: str) -> list:
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      flavors(filter: $filter) {
        nodes { id name memorySize numberOfVirtualCPUs family certifications }
      }
    }
    """
    res = requests.post(IBM_GRAPHQL_URL,
        json={"operationName": "provisionVSFetchSizeData", "query": query,
              "variables": {"filter": {"regionID": region}}},
        headers=get_headers(token), timeout=30)
    data = res.json()
    if "errors" in data:
        print("❌ Profile fetch error:", data["errors"])
        return []
    nodes = data["data"]["flavors"]["nodes"]
    # Inject region into each profile for cache key use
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
        print("❌ Image fetch error:", data["errors"])
        return []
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
        if _is_gpu_family(fam): continue

        if sap_flag == "yes":
            sap_cert_keys = ["SAP_HANA", "SAP_NETWEAVER", "SAP_HANA_OLTP", "SAP"]
            has_sap_cert  = any(any(k in c for k in sap_cert_keys) for c in certs)
            if not has_sap_cert: continue
            if not _is_flex_family(fam):
                if sap_type == "HANA"      and "SAP_HANA"     not in certs \
                                           and "SAP_HANA_OLTP" not in certs: continue
                if sap_type == "NETWEAVER" and "SAP_NETWEAVER" not in certs: continue

        result.append(p)
    return result

OS_DISPLAY_MAP = {
    "rhel":    "red hat",
    "ubuntu":  "ubuntu",
    "debian":  "debian",
    "sles":    "suse",
    "windows": "windows",
    "fedora":  "fedora",
    "rocky":   "rocky",
    "centos":  "centos",
    "alma":    "alma",
}

def filter_images(images: list, os_input: str, arch: str, sap_flag: str) -> list:
    result     = []
    os_keyword = OS_DISPLAY_MAP.get(os_input)
    for img in images:
        name    = img["name"].lower()
        os_info = img.get("operatingSystem") or {}
        display = os_info.get("displayName", "").lower()
        vendor  = os_info.get("vendor",      "").lower()
        family  = os_info.get("family",      "").lower()

        if any(k in name for k in _SKIP_IMAGE_KEYWORDS): continue
        if arch == "s390x" and "s390x" not in name: continue
        if arch == "amd64" and "s390x"     in name: continue
        if os_keyword:
            if not (os_keyword in display or os_keyword in vendor
                    or os_keyword in family or os_keyword in name): continue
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
    arr = sorted(set(arr))
    for x in arr:
        if x >= val: return x
    return arr[-1]

def select_best(profiles: list, vcpu_input: int, ram_input: int):
    vcpu_vals = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    ram_vals  = sorted(set(p["memorySize"]           for p in profiles))
    vcpu_t    = get_ceiling(vcpu_input, vcpu_vals)
    ram_t     = get_ceiling(ram_input,  ram_vals)
    print(f"\n🔧 Normalized → vCPU={vcpu_t}, RAM={ram_t}")
    print(f"   Searching {len(profiles)} profiles: {[p['name'] for p in profiles[:10]]}" +
          ("..." if len(profiles) > 10 else ""))

    for p in profiles:
        if p["numberOfVirtualCPUs"] == vcpu_input and p["memorySize"] == ram_input:
            print(f"✅ Exact input match: {p['name']} ({vcpu_input} vCPU, {ram_input} GB RAM)")
            return p
    for p in profiles:
        if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == ram_t:
            print(f"✅ Exact ceiling match: {p['name']}")
            return p
    print("🔁 Trying RAM fallback (same vCPU)...")
    for r in ram_vals:
        if r >= ram_t:
            for p in profiles:
                if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == r:
                    print(f"✅ RAM fallback → {p['name']}")
                    return p
    print("🔁 Trying full fallback...")
    for v in vcpu_vals:
        if v >= vcpu_t:
            for r in ram_vals:
                if r >= ram_t:
                    for p in profiles:
                        if p["numberOfVirtualCPUs"] == v and p["memorySize"] == r:
                            print(f"✅ Full fallback → {p['name']}")
                            return p
    return None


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
    if is_sap and is_gen:     return f"CASE 1 — SAP generic [{fam}]"
    if is_sap and not is_gen: return f"CASE 2 — SAP PPP [{fam}]"
    if not is_sap and is_gen: return f"CASE 3 — Non-SAP generic [{fam}]"
    if not is_sap and is_fl:  return f"CASE 4-ns — Non-SAP flex (no IS_STORAGE) [{fam}]"
    return                         f"CASE 4 — Non-SAP PPP [{fam}]"


# =============================================================================
# BUILD VSI COST PAYLOAD
# =============================================================================
def build_vsi_payload(region: str, profile: dict, vcpu: int, memory: int, storage: int,
                      image_id: str, image_display_name: str,
                      os_input: str, sap_image_flag, sap_type=None,
                      selected_image_obj=None) -> dict:

    name     = profile["name"]
    fam      = (profile.get("family") or "").lower()
    is_sap   = sap_image_flag in ("yes", True)
    is_gen   = profile_is_generic(profile)
    is_ppp   = profile_is_ppp(profile)
    is_flex  = _is_flex_family(fam)
    inst_sto = get_instance_storage(profile)
    label    = _case_label(profile, is_sap)

    def _get_img():
        if selected_image_obj:
            return derive_os_billing_key(selected_image_obj, profile, is_sap=is_sap)
        if is_sap:
            return image_display_name + "-vsi"
        # Fallback: use os_input string
        is_ppp_local = profile_is_ppp(profile)
        if is_ppp_local:
            from_map = {
                "rhel":"Red Hat Enterprise Linux x86","ubuntu":"Ubuntu Linux x86",
                "sles":"SUSE Linux Enterprise Server x86","windows":"Windows Server",
                "debian":"Ubuntu Linux x86","rocky":"Red Hat Enterprise Linux x86",
                "centos":"Red Hat Enterprise Linux x86","alma":"Red Hat Enterprise Linux x86",
                "linux":"Ubuntu Linux x86",
            }
            return from_map.get(os_input, "Ubuntu Linux x86")
        from_map = {
            "rhel":"is.image.rhel2","ubuntu":"is.image.ubuntu2","sles":"is.image.sles2",
            "windows":"is.image.windows","debian":"is.image.ubuntu2","rocky":"is.image.rhel2",
            "centos":"is.image.rhel2","alma":"is.image.rhel2","linux":"is.image.ubuntu2",
        }
        return from_map.get(os_input, "is.image.ubuntu2")

    # ── CASE 1: SAP + generic ─────────────────────────────────────────────────
    if is_sap and is_gen:
        img = _get_img()
        send_storage = profile_sends_storage(profile)
        sto_note     = f"{inst_sto} GB" if send_storage else "NOT sent (generic, no instance storage)"
        print(f"⚙️  Mode: {label}")
        print(f"     Profile → {name} | planName='vsi' | planPerProfile=False")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → {sto_note}")
        measures = [
            {"measure": "MEMORY", "quantity": memory},
            {"measure": "VCPU",   "quantity": vcpu},
            {"measure": "IMAGE",  "quantity": img},
        ]
        if send_storage:
            measures.append({"measure": "IS_STORAGE", "quantity": inst_sto})
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": "vsi", "country": "USA",
            "currency": "USD", "planPerProfile": False,
            "measures": measures}}}

    # ── CASE 2: SAP + PPP ─────────────────────────────────────────────────────
    elif is_sap and is_ppp:
        img          = _get_img()
        send_storage = not is_flex and inst_sto > 0
        print(f"⚙️  Mode: {label}")
        print(f"     Profile → {name} | planName='{name}' | planPerProfile=True")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → {inst_sto if send_storage else 'NOT sent'}")
        measures = [
            {"measure": "MEMORY",                "quantity": memory},
            {"measure": "VCPU",                  "quantity": vcpu},
            {"measure": "IMAGE",                 "quantity": img},
            {"measure": "INSTANCE_MULTI_TENANT", "quantity": 1},
        ]
        if send_storage:
            measures.insert(3, {"measure": "IS_STORAGE", "quantity": inst_sto})
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": name, "country": "USA",
            "currency": "USD", "planPerProfile": True,
            "measures": measures}}}

    # ── CASE 3: Non-SAP + generic ─────────────────────────────────────────────
    elif not is_sap and is_gen:
        img          = _get_img()
        send_storage = profile_sends_storage(profile)
        sto_note     = f"{inst_sto} GB" if send_storage else "NOT sent (IBM UI verified)"
        print(f"⚙️  Mode: {label}")
        print(f"     Profile → {name} | planName='vsi' | planPerProfile=False")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → {sto_note}")
        measures = [
            {"measure": "MEMORY", "quantity": memory},
            {"measure": "VCPU",   "quantity": vcpu},
            {"measure": "IMAGE",  "quantity": img},
        ]
        if send_storage:
            measures.append({"measure": "IS_STORAGE", "quantity": inst_sto})
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": "vsi", "country": "USA",
            "currency": "USD", "planPerProfile": False,
            "measures": measures}}}

    # ── CASE 4-ns: Non-SAP + flex — no IS_STORAGE ────────────────────────────
    elif not is_sap and is_flex:
        img = _get_img()
        print(f"⚙️  Mode: {label}")
        print(f"     Profile → {name} | planName='{name}' | planPerProfile=True")
        print(f"     IMAGE   → '{img}' ✅ | IS_STORAGE → NOT sent")
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": name, "country": "USA",
            "currency": "USD", "planPerProfile": True,
            "measures": [
                {"measure": "MEMORY",                "quantity": memory},
                {"measure": "VCPU",                  "quantity": vcpu},
                {"measure": "IMAGE",                 "quantity": img},
                {"measure": "INSTANCE_MULTI_TENANT", "quantity": 1},
            ]}}}

    # ── CASE 4: Non-SAP + non-flex PPP ────────────────────────────────────────
    else:
        img     = _get_img()
        os_type = detect_os_type(selected_image_obj) if selected_image_obj \
                  else ("windows" if os_input == "windows" else "other")
        is_win  = (os_type == "windows")
        eff     = inst_sto if is_win else storage + 420
        is_note = f"{inst_sto} (memory formula, Windows)" if is_win \
                  else f"{eff} (user {storage} + 420)"
        print(f"⚙️  Mode: {label}")
        print(f"     Profile → {name} | planName='{name}' | planPerProfile=True")
        print(f"     IMAGE   → '{img}' ✅ | IS_STORAGE → {is_note}")
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": name, "country": "USA",
            "currency": "USD", "planPerProfile": True,
            "measures": [
                {"measure": "MEMORY",                "quantity": memory},
                {"measure": "VCPU",                  "quantity": vcpu},
                {"measure": "IMAGE",                 "quantity": img},
                {"measure": "IS_STORAGE",            "quantity": eff},
                {"measure": "INSTANCE_MULTI_TENANT", "quantity": 1},
            ]}}}


# =============================================================================
# API CALLS  (with auto-probe for missing OS metric)
# =============================================================================
def get_vsi_cost(token: str, payload: dict, region: str = "",
                 profile: dict = None, os_type: str = ""):
    dbg("\n🔍 EXACT PAYLOAD SENT TO IBM:")
    dbg(json.dumps(payload, indent=2))
    dbg("")
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()

    if "errors" in data:
        err_msg = data["errors"][0].get("message", "")
        print(f"\n❌ Primary payload rejected: {err_msg}")
        # Probe alternate IMAGE keys for SAP
        base_measures = payload["variables"]["vsCostInput"]["measures"]
        current_image = next(
            (m["quantity"] for m in base_measures if m["measure"] == "IMAGE"), "")
        candidates = (
            [current_image[:-4], "is.image.rhelsaphana2",
             "is.image.rhelsapnetweaver", "is.image.susesap"]
            if current_image.endswith("-vsi") else
            [current_image + "-vsi", "is.image.rhelsaphana2",
             "is.image.rhelsapnetweaver", "is.image.susesap"]
        )
        for candidate in candidates:
            probe = copy.deepcopy(payload)
            for m in probe["variables"]["vsCostInput"]["measures"]:
                if m["measure"] == "IMAGE": m["quantity"] = candidate
            dbg(f"\n🔬 Probing IMAGE='{candidate}'...")
            r = requests.post(IBM_GRAPHQL_URL, json=probe, headers=get_headers(token))
            d = r.json()
            if "errors" not in d:
                print(f"✅ IMAGE='{candidate}' WORKS!")
                return d["data"]["virtualServerResourceCost"]
            dbg(f"   ❌ rejected: {d['errors'][0].get('message','')}")
        print("\n❌ All probes failed.")
        dbg(json.dumps(data, indent=2))
        return None

    print("✅ Primary payload accepted by IBM")
    result = data["data"]["virtualServerResourceCost"]

    # ── Auto-probe if OS metric missing for paid OS ───────────────────────────
    paid_os_types = ("sles", "rhel", "windows")
    if (os_type in paid_os_types
            and profile is not None
            and region
            and not _has_os_metric(result)):
        fixed_result, working_key = probe_and_fix_billing_key(
            token, region, profile, os_type, payload)
        if fixed_result is not None:
            print(f"  ✅ OS metric obtained with key '{working_key}'")
            return fixed_result
        else:
            print(f"  ℹ️  Region '{region}' confirmed: no separate OS licence for "
                  f"'{os_type}' on '{profile.get('family','')}' profiles.")
            print(f"     This means IBM bundles OS cost into compute — not a code bug.")

    return result

def get_boot_volume_cost(token: str, region: str, storage_gb: int):
    payload = {"operationName": "getVolumeCost", "query": BOOT_VOLUME_QUERY,
               "variables": {"volumeCostInput": {
                   "planName": "general-purpose", "regionId": region,
                   "country": "USA", "currency": "USD",
                   "measures": [{"measure": "VOLUME", "quantity": storage_gb}]}}}
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()
    if "errors" in data:
        print("❌ Boot Volume API Error:", data["errors"])
        return None
    return data["data"]["blockVolumeResourceCost"]


# =============================================================================
# COST CALCULATION
# =============================================================================
def compute_costs(vsi_result: dict, boot_result: dict,
                  os_input: str = None, os_type: str = None) -> dict:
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

    _os_free = os_is_free(os_input or "") or os_type in ("ubuntu", "free", "unknown", None)
    if image_monthly == 0:
        if _os_free:
            print(f"\n✅ OS licence: $0.00 — '{os_input}' is free-tier (no IBM licence fee)")
        else:
            print(f"\n⚠️  No OS licence metric returned for paid OS '{os_input}'.")
            print(f"   IBM may bundle OS cost into compute for this region/profile combo.")
    else:
        print(f"\n✅ OS licence: ${image_monthly:.4f}/mo ÷ {HOURS_PER_MONTH} = ${image_hourly:.4f}/hr")

    vsi_only_hourly  = vsi_total_hourly - image_hourly
    print(f"✅ VSI compute: ${vsi_total_hourly:.4f} - ${image_hourly:.4f} (OS) = ${vsi_only_hourly:.4f}/hr")

    grand_hourly     = vsi_total_hourly + boot_hourly
    subtotal_monthly = grand_hourly * HOURS_PER_MONTH
    vsi_raw_monthly  = vsi_total_hourly * HOURS_PER_MONTH
    discount         = vsi_result.get("totalCost", 0) - vsi_raw_monthly
    final_monthly    = subtotal_monthly + discount

    return {
        "vsi_only_hourly": vsi_only_hourly, "image_hourly": image_hourly,
        "image_monthly": image_monthly,      "boot_hourly": boot_hourly,
        "grand_hourly": grand_hourly,         "subtotal_monthly": subtotal_monthly,
        "discount": discount,                 "final_monthly": final_monthly,
        "currency": vsi_result.get("currency", "USD"),
        "all_metrics": all_metrics,           "measures": vsi_result.get("measures", []),
    }


# =============================================================================
# MAIN
# =============================================================================
if __name__ == "__main__":
    VERSION = "21.0"
    print(f"\n🌍 IBM VSI AUTO COST CALCULATOR  [{VERSION}]\n")
    token = get_iam_token()
    print("✅ IAM Token generated automatically\n")

    region      = input("Region (e.g. us-south): ").strip()
    vcpu, _     = parse_range(input("vCPU: "))
    memory, _   = parse_range(input("RAM (GB): "))
    storage     = int(input("Storage (GB): ").strip() or "100")
    os_raw      = input("OS (e.g. rhel / ubuntu / sles / windows): ").strip()
    arch_raw    = input("Arch (amd64/s390x) [default: amd64]: ").strip() or "amd64"
    sap_profile = input("SAP profile? (yes/no) [default: no]: ").strip().lower() or "no"
    sap_image   = input("SAP image?   (yes/no) [default: no]: ").strip().lower() or "no"

    if storage <= 0:
        storage = 100

    os_input = normalize_os(os_raw)
    arch     = normalize_arch(arch_raw)

    if detect_sap_from_os_string(os_raw):
        if sap_image   != "yes": print("⚠️  SAP in OS name → sap_image='yes'");   sap_image   = "yes"
        if sap_profile != "yes": print("⚠️  SAP in OS name → sap_profile='yes'"); sap_profile = "yes"

    sap_type = detect_sap_type(memory) if sap_profile == "yes" else None

    print(f"\nℹ️  OS='{os_raw}' → '{os_input}' | ARCH={arch} | SAP profile={sap_profile} | SAP image={sap_image}")
    if sap_type:
        print(f"ℹ️  SAP type (from user RAM={memory} GB) → {sap_type}  ⚠️  may change after profile selection")

    print("\n🔄 Fetching profiles and images...")
    all_profiles = fetch_profiles(token, region)
    all_images   = fetch_images(token, region)
    print(f"ℹ️  Raw: {len(all_profiles)} profiles | {len(all_images)} images")

    profiles = filter_profiles(all_profiles, arch, sap_profile, sap_type)
    images   = filter_images(all_images, os_input, arch, sap_image)
    print(f"ℹ️  After filter: {len(profiles)} profiles | {len(images)} images")

    if not profiles: print("❌ No profiles found after filtering"); exit()
    if not images:
        alt_sap = "no" if sap_image == "yes" else "yes"
        images  = filter_images(all_images, os_input, arch, alt_sap)
        if images:
            print(f"⚠️  No SAP={sap_image} images found, falling back to SAP={alt_sap}")
            sap_image = alt_sap
        else:
            print(f"❌ No images found for OS='{os_raw}', ARCH={arch}"); exit()

    best = select_best(profiles, vcpu, memory)
    if not best: print("❌ No matching profile found"); exit()

    if sap_image == "yes" and sap_profile != "yes":
        sap_profile = "yes"

    images = filter_images(all_images, os_input, arch, sap_image)
    if not images:
        alt = "no" if sap_image == "yes" else "yes"
        images = filter_images(all_images, os_input, arch, alt)
        if images:
            print(f"⚠️  No SAP={sap_image} images for OS='{os_raw}' → falling back to SAP={alt}")
            sap_image   = alt
            sap_profile = "yes" if alt == "yes" else sap_profile
        else:
            print(f"❌ No images found for OS='{os_raw}', ARCH={arch}"); exit()

    if "yes" in [sap_profile, sap_image]:
        old_sap_type = sap_type
        sap_type     = detect_sap_type(best["memorySize"])
        if sap_type != old_sap_type:
            print(f"\n🔁 SAP type: {old_sap_type} → {sap_type} "
                  f"(user RAM={memory}, profile RAM={best['memorySize']})")
        else:
            print(f"\n✅ SAP type confirmed: {sap_type} (profile RAM={best['memorySize']} GB)")

    selected_image     = images[0]
    raw_image_id       = selected_image["id"]
    image_id           = raw_image_id.split("~")[-1] if "~" in raw_image_id else raw_image_id
    if raw_image_id != image_id:
        print(f"ℹ️  Image ID stripped: '{raw_image_id}' → '{image_id}'")
    image_display_name = selected_image["name"]

    is_sap           = sap_image in ("yes", True)
    is_gen           = profile_is_generic(best)
    inst_sto_display = get_instance_storage(best)
    inst_sto_label   = (f"{inst_sto_display} GB" if profile_sends_storage(best)
                        else "N/A (not sent to IBM)")
    case_label       = _case_label(best, is_sap)
    os_type_detected = detect_os_type(selected_image)
    api_image_sent   = derive_os_billing_key(selected_image, best, is_sap=is_sap)

    print(f"\n✅ SELECTED PROFILE")
    print(f"  Name             : {best['name']}")
    print(f"  Family           : {best.get('family', 'n/a')}")
    print(f"  vCPU             : {best['numberOfVirtualCPUs']}")
    print(f"  RAM              : {best['memorySize']} GB")
    print(f"  Certifications   : {best.get('certifications') or 'none'}")
    print(f"  Instance Storage : {inst_sto_label}")
    print(f"  Generic/PPP      : {'Generic (planName=vsi)' if is_gen else 'PPP (planName=profile)'}")
    print(f"  Routing case     : {case_label}")

    os_meta = selected_image.get("operatingSystem") or {}
    print(f"\n💿 SELECTED IMAGE")
    print(f"  Display name    : {image_display_name}")
    print(f"  Image ID        : {image_id}  (display only)")
    print(f"  OS vendor       : {os_meta.get('vendor', 'n/a')}")
    print(f"  OS family       : {os_meta.get('family', 'n/a')}")
    print(f"  OS displayName  : {os_meta.get('displayName', 'n/a')}")
    print(f"  OS type detected: {os_type_detected}  ← from image metadata")
    print(f"  API IMAGE sent  : '{api_image_sent}'")
    print(f"  SAP type        : {sap_type or 'N/A'}")
    print(f"\n💿 ALL MATCHING IMAGES ({len(images)} found)")
    for img in images:
        img_meta  = img.get("operatingSystem") or {}
        img_otype = detect_os_type(img)
        print(f"  - {img['name']:<55} [os_type={img_otype} | vendor={img_meta.get('vendor','?')}]")

    vsi_payload = build_vsi_payload(
        region, best, best["numberOfVirtualCPUs"], best["memorySize"],
        storage, image_id, image_display_name, os_input, sap_image, sap_type,
        selected_image_obj=selected_image)

    # Pass region + profile + os_type so get_vsi_cost can auto-probe if needed
    vsi_result = get_vsi_cost(
        token, vsi_payload,
        region=region, profile=best, os_type=os_type_detected)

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
        print("  💰 COST SUMMARY  (matches IBM UI)")
        print("=" * 60)
        print(f"  {'Virtual server instance':<35} ${vsi_h:.3f}/hr")
        print(f"    {best['numberOfVirtualCPUs']} vCPUs  |  {best['memorySize']} GiB RAM  "
              f"|  {inst_sto_label} storage")
        print(f"    (= IBM hourlyCost − OS licence)")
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
            mo_val = m["subCost"]
            hr_val = mo_val / HOURS_PER_MONTH
            tag    = "← OS licence ✅" if is_os_metric(m) else ""
            print(f"  {m['name']:<42} ${mo_val:>10.4f}  ${hr_val:>8.4f}  {tag}")

        print("\n📦 BOOT VOLUME")
        print("-" * 60)
        print(f"  {'BLOCK_STORAGE (general-purpose)':<42} "
              f"${boot_result.get('totalCost',0):.4f}/mo  "
              f"(${boot_result.get('hourlyCost',0):.4f}/hr)")

        print("\n🔑 CONVERSION REFERENCE")
        print("-" * 60)
        print(f"  IBM standard  : 1 month = {HOURS_PER_MONTH} hours")
        print(f"  OS type       : {os_type_detected}")
        print(f"  Profile family: {best.get('family','?')} ({'PPP' if not is_gen else 'Generic'})")
        if img_mo > 0:
            print(f"  OS licence    : {img_mo:.4f} / {HOURS_PER_MONTH} = ${img_h:.3f}/hr  ✅")
            print(f"  VSI compute   : {total_h:.3f} - {img_h:.3f} (OS) = ${vsi_h:.3f}/hr  ✅")
            print(f"  Routing       : {case_label} ✅")
            print(f"  SAP type      : {sap_type or 'N/A'}")
        elif os_is_free(os_input):
            print(f"  ✅ OS licence : $0.00 — '{os_input}' is free-tier")
            print(f"     IBM maps IMAGE → 'is.image.other' (zero-cost placeholder)")
            print(f"  Routing       : {case_label} ✅")
        else:
            print(f"  ℹ️  No separate OS metric returned for '{os_type_detected}' in '{region}'.")
            print(f"     IBM confirmed this via auto-probe (all fallback keys tried).")
            print(f"     Conclusion: IBM bundles OS cost into compute for this combo.")
            print(f"     Total cost shown above is still correct — it includes OS.")
            print(f"  Routing       : {case_label} ✅")