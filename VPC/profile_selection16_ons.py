import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"

HOURS_PER_MONTH = 730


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
# DYNAMIC OS BILLING KEY DETECTION
#
# Instead of a hardcoded OS→billing-key map, we derive the billing key
# directly from the image's operatingSystem metadata returned by the IBM API.
# This means new OS types added by IBM tomorrow will be handled automatically.
#
# IBM billing tiers (verified):
#   PAID:   Red Hat Enterprise Linux  → "Red Hat Enterprise Linux x86" / "Red Hat Enterprise Linux-new"
#           SUSE Linux Enterprise     → "SUSE Linux Enterprise Server x86" / "is.image.suse"
#           Windows Server            → "Windows Server" / "Windows Server-new"
#   FREE:   Ubuntu, Debian, Rocky, CentOS, AlmaLinux, Fedora, unknown Linux
#           → "Ubuntu Linux x86" / "Ubuntu Linux-new"
#
# The x86 suffix variants apply to bx3d/cx3d/cxf/bxf/vx profiles (IBM UI verified).
# All other profiles use the -new / is.image.* variants.
# =============================================================================

# Paid OS vendor/family keywords (IBM charges licence fee)
_PAID_RHEL_KEYWORDS  = ("red hat", "rhel")
_PAID_SUSE_KEYWORDS  = ("suse", "sles")
_PAID_WIN_KEYWORDS   = ("windows", "microsoft")

# Free-tier OS list (no IBM licence fee)
FREE_OS = ("ubuntu", "debian", "rocky", "centos", "alma", "fedora", "linux")

def _is_x86_profile(profile_name):
    """
    bx3d / cx3d / cxf / bxf / vx all use the 'x86' billing string variant.
    IBM UI verified: bxf and vx3d use 'SUSE Linux Enterprise Server x86', not 'is.image.suse'.
    """
    n = profile_name.lower()
    return (n.startswith("bx3d") or n.startswith("cx3d")
            or n.startswith("cxf") or n.startswith("bxf")
            or n.startswith("vx"))

def derive_billing_key_from_image(image_obj, profile_name):
    """
    Dynamically derive the IBM IMAGE billing key from the image's OS metadata.

    Priority order:
      1. operatingSystem.vendor  (most reliable — set by IBM, e.g. "Red Hat")
      2. operatingSystem.family  (fallback, e.g. "rhel", "sles")
      3. image name              (last resort)
      4. Default → free-tier key (safe fallback for unknown future OS)

    Returns the correct billing string to send as IMAGE measure to IBM API.
    """
    os_info = image_obj.get("operatingSystem") or {}
    vendor  = os_info.get("vendor",      "").lower()
    family  = os_info.get("family",      "").lower()
    display = os_info.get("displayName", "").lower()
    name    = image_obj.get("name",      "").lower()
    x86     = _is_x86_profile(profile_name)

    # ── Windows ──────────────────────────────────────────────────────────────
    # IBM UI verified:
    #   cx3d/bx3d/cxf/bxf/vx → "Windows Server"     (IS_STORAGE = NOT sent for bxf/cxf)
    #   bx2/other             → "Windows Server-new" (IS_STORAGE = user_storage + 420)
    if any(k in vendor for k in _PAID_WIN_KEYWORDS) \
    or any(k in family for k in _PAID_WIN_KEYWORDS) \
    or "windows" in name:
        key = "Windows Server" if x86 else "Windows Server-new"
        print(f"  ℹ️  OS billing: Windows detected (vendor='{vendor}') → '{key}'")
        return key

    # ── RHEL-family (paid licence) ────────────────────────────────────────────
    if any(k in vendor for k in _PAID_RHEL_KEYWORDS) \
    or any(k in family for k in _PAID_RHEL_KEYWORDS) \
    or any(k in display for k in _PAID_RHEL_KEYWORDS):
        key = "Red Hat Enterprise Linux x86" if x86 else "Red Hat Enterprise Linux-new"
        print(f"  ℹ️  OS billing: RHEL detected (vendor='{vendor}') → '{key}'")
        return key

    # ── SUSE/SLES (paid licence) ──────────────────────────────────────────────
    # IBM UI verified:
    #   bxf/cx3d/bx3d/cxf/vx → "SUSE Linux Enterprise Server x86"
    #   bx2/other             → "is.image.suse"
    if any(k in vendor for k in _PAID_SUSE_KEYWORDS) \
    or any(k in family for k in _PAID_SUSE_KEYWORDS) \
    or any(k in display for k in _PAID_SUSE_KEYWORDS):
        key = "SUSE Linux Enterprise Server x86" if x86 else "is.image.suse"
        print(f"  ℹ️  OS billing: SUSE detected (vendor='{vendor}') → '{key}'")
        return key

    # ── Ubuntu (free, but has its own billing string) ─────────────────────────
    if "ubuntu" in vendor or "ubuntu" in family or "ubuntu" in name:
        key = "Ubuntu Linux x86" if x86 else "Ubuntu Linux-new"
        print(f"  ℹ️  OS billing: Ubuntu detected → '{key}'")
        return key

    # ── Free-tier Linux: Rocky, CentOS, Alma, Fedora, Debian, etc. ───────────
    # IBM bills all of these at $0 (no OS licence).
    # We use the Ubuntu/free-tier billing key — IBM returns is.image.other
    # for these, meaning no separate OS charge applies.
    free_linux_keywords = ("rocky", "centos", "alma", "fedora", "debian",
                           "oracle", "arch", "gentoo", "alpine", "opensuse")
    if any(k in name    for k in free_linux_keywords) \
    or any(k in vendor  for k in free_linux_keywords) \
    or any(k in family  for k in free_linux_keywords):
        key = "Ubuntu Linux x86" if x86 else "Ubuntu Linux-new"
        print(f"  ℹ️  OS billing: Free Linux detected (name='{image_obj.get('name','')}') → '{key}' (no licence fee)")
        return key

    # ── Unknown / future OS → safe free-tier default ─────────────────────────
    key = "Ubuntu Linux x86" if x86 else "Ubuntu Linux-new"
    print(f"  ⚠️  OS billing: Unknown OS (vendor='{vendor}', family='{family}', name='{name}')")
    print(f"       → Defaulting to free-tier key '{key}'")
    print(f"       → If this is wrong, check IBM UI and update _PAID_RHEL/SUSE/WIN_KEYWORDS.")
    return key


# =============================================================================
# GENERIC IMAGE BILLING (CASE 3 — planName="vsi", non-SAP, ux/mx/hx/ox)
# These use short is.image.* keys, not the x86/-new variants.
# NOTE: vx is intentionally excluded — it is planPerProfile=True (CASE 4b).
# =============================================================================
GENERIC_IMAGE_BILLING = {
    "rhel":    "is.image.rhel2",
    "ubuntu":  "is.image.ubuntu2",
    "debian":  "is.image.ubuntu2",
    "sles":    "is.image.sles2",
    "windows": "is.image.windows",
    "rocky":   "is.image.rhel2",
    "centos":  "is.image.rhel2",
    "alma":    "is.image.rhel2",
    "linux":   "is.image.ubuntu2",
}

def get_generic_image_billing(os_input):
    return GENERIC_IMAGE_BILLING.get(os_input, "is.image.ubuntu2")

def get_non_generic_image_billing(os_input, profile_name="", image_obj=None):
    """
    Returns the correct non-SAP IMAGE billing key for planPerProfile=True.

    If image_obj is provided, uses dynamic detection from OS metadata (preferred).
    Otherwise falls back to os_input string matching (legacy fallback).
    """
    if image_obj is not None:
        return derive_billing_key_from_image(image_obj, profile_name)

    # Legacy fallback (os_input string only — less reliable for new OS types)
    x86 = _is_x86_profile(profile_name)
    legacy_map_x86 = {
        "rhel":    "Red Hat Enterprise Linux x86",
        "ubuntu":  "Ubuntu Linux x86",
        "debian":  "Ubuntu Linux x86",
        "sles":    "SUSE Linux Enterprise Server x86",
        "windows": "Windows Server",
        "rocky":   "Red Hat Enterprise Linux x86",
        "centos":  "Red Hat Enterprise Linux x86",
        "alma":    "Red Hat Enterprise Linux x86",
        "linux":   "Ubuntu Linux x86",
    }
    legacy_map_std = {
        "rhel":    "Red Hat Enterprise Linux-new",
        "ubuntu":  "Ubuntu Linux-new",
        "debian":  "Ubuntu Linux-new",
        "sles":    "is.image.suse",
        "windows": "Windows Server-new",
        "rocky":   "Red Hat Enterprise Linux-new",
        "centos":  "Red Hat Enterprise Linux-new",
        "alma":    "Red Hat Enterprise Linux-new",
        "linux":   "Ubuntu Linux-new",
    }
    if x86:
        return legacy_map_x86.get(os_input, "Red Hat Enterprise Linux x86")
    return legacy_map_std.get(os_input, "Red Hat Enterprise Linux-new")


# =============================================================================
# OS LICENCE METRIC DETECTION
# =============================================================================
def extract_image_cost(metrics):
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

def is_os_metric(m):
    name = m.get("name", "").upper()
    return any(k in name for k in (
        "RHELSAPHANA", "RHELSAPNETWEAVER", "SUSESAP",
        "REDHAT", "UBUNTU", "WINDOWS", "SLES", "SUSE_INSTANCE",
    ))


# =============================================================================
# PROFILE TYPE HELPERS
# =============================================================================
def is_vsi_generic_profile(name):
    """
    ux/mx/hx/ox → planName='vsi', planPerProfile=False.
    NOTE: 'vx' (vx3d) is intentionally excluded — it uses planPerProfile=True.
    """
    return any(name.lower().startswith(p) for p in ("ux", "mx", "hx", "ox"))

def is_planperprofile_profile(name):
    """
    Profiles that use planName=profile_name, planPerProfile=True.
    IBM UI verified families: cx3d, bx3d, cxf, bxf, vx (vx3d).
    """
    n = name.lower()
    return (n.startswith("cx3d") or n.startswith("bx3d")
            or n.startswith("cxf") or n.startswith("bxf")
            or n.startswith("vx"))

def is_no_storage_profile(name):
    """
    Profiles where IS_STORAGE must NOT be sent (non-SAP).
    IBM UI verified: cxf and bxf do not send IS_STORAGE.
    vx3d DOES send IS_STORAGE (2 × per-disk formula).
    """
    n = name.lower()
    return n.startswith("cxf") or n.startswith("bxf")

def is_cxf_profile(name):
    """cxf profiles: planPerProfile=True, NO IS_STORAGE, MEMORY=user input."""
    return name.lower().startswith("cxf")


# =============================================================================
# FETCH PROFILES / IMAGES
# =============================================================================
def fetch_profiles(token, region):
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
    return data["data"]["flavors"]["nodes"]

def fetch_images(token, region):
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
def filter_profiles(profiles, arch, sap_flag, sap_type):
    result = []
    for p in profiles:
        name  = p["name"].lower()
        certs = p.get("certifications") or []

        if arch == "s390x" and "z" not in name: continue
        if arch == "amd64" and "z"     in name: continue

        if sap_flag == "yes":
            sap_cert_keys = ["SAP_HANA", "SAP_NETWEAVER", "SAP_HANA_OLTP", "SAP"]
            has_sap_cert = any(any(k in c for k in sap_cert_keys) for c in certs)
            if not has_sap_cert: continue
            if not name.startswith("cxf"):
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

def filter_images(images, os_input, arch, sap_flag):
    result     = []
    os_keyword = OS_DISPLAY_MAP.get(os_input)
    for img in images:
        name    = img["name"].lower()
        os_info = img.get("operatingSystem") or {}
        display = os_info.get("displayName", "").lower()
        vendor  = os_info.get("vendor",      "").lower()
        family  = os_info.get("family",      "").lower()
        if arch == "s390x" and "s390x" not in name: continue
        if arch == "amd64" and "s390x"     in name: continue
        if os_keyword:
            if not (os_keyword in display or os_keyword in vendor
                    or os_keyword in family or os_keyword in name): continue
        is_sap_flag = sap_flag == "yes" or sap_flag is True
        if is_sap_flag:
            if "sap" not in name and "sap" not in display: continue
        else:
            if "sap" in name or "sap" in display: continue
        result.append(img)
    return result


# =============================================================================
# INSTANCE STORAGE LOOKUP
# =============================================================================
INSTANCE_STORAGE_MAP = {
    "ux2d-2x56":    60,   "ux2d-4x112":   120,  "ux2d-8x224":   240,
    "ux2d-16x448":  480,  "ux2d-36x1008": 1080, "ux2d-54x1512": 1620,
    "ux2d-72x2016": 2160, "ux2d-100x2800":3000, "ux2d-200x5600":6000,
}

def get_instance_storage(profile_name, memory_size):
    name = profile_name.lower()
    if name in INSTANCE_STORAGE_MAP:
        return INSTANCE_STORAGE_MAP[name]
    if name.startswith("cx3d"):
        s = memory_size * 13
        print(f"  ℹ️  cx3d storage: {memory_size} × 13 = {s} GB")
        return s
    if name.startswith("bx3d"):
        s = int(memory_size * 6.5)
        print(f"  ℹ️  bx3d storage: {memory_size} × 6.5 = {s} GB")
        return s
    if name.startswith("vx"):
        # IBM UI verified: vx3d-44x704-spl → 2 × 715 GB = 1430 GB
        # Formula: each disk = round(memory × 715/704), total = 2 × that
        disk = round(memory_size * 715 / 704)
        s    = 2 * disk
        print(f"  ℹ️  vx3d storage: 2 × {disk} = {s} GB")
        return s
    return int(round((memory_size * 15 / 14) / 8) * 8)


# =============================================================================
# SELECT BEST PROFILE
# =============================================================================
def get_ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val: return x
    return arr[-1]

def select_best(profiles, vcpu_input, ram_input):
    vcpu_vals = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    ram_vals  = sorted(set(p["memorySize"]           for p in profiles))
    vcpu_t = get_ceiling(vcpu_input, vcpu_vals)
    ram_t  = get_ceiling(ram_input,  ram_vals)
    print(f"\n🔧 Normalized → vCPU={vcpu_t}, RAM={ram_t}")
    print(f"   Searching {len(profiles)} profiles: {[p['name'] for p in profiles[:10]]}" +
          ("..." if len(profiles) > 10 else ""))

    # Step 1: Exact vCPU + exact RAM match (user input)
    for p in profiles:
        if p["numberOfVirtualCPUs"] == vcpu_input and p["memorySize"] == ram_input:
            print(f"✅ Exact input match: {p['name']} ({vcpu_input} vCPU, {ram_input} GB RAM)")
            return p

    # Step 2: Ceiling vCPU + ceiling RAM exact match
    for p in profiles:
        if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == ram_t:
            print(f"✅ Exact ceiling match: {p['name']}")
            return p

    # Step 3: RAM fallback (same ceiling vCPU, next RAM up)
    print("🔁 Trying RAM fallback (same vCPU)...")
    for r in ram_vals:
        if r >= ram_t:
            for p in profiles:
                if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == r:
                    print(f"✅ RAM fallback → {p['name']}")
                    return p

    # Step 4: Full fallback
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
# BUILD VSI COST PAYLOAD
#
# ROUTING TABLE (IBM UI verified):
#
#  CASE 1     — SAP + generic (ux/mx/hx/ox):
#    planName="vsi", planPerProfile=False
#    IMAGE=display+"-vsi",  IS_STORAGE=map/formula
#
#  CASE 2     — SAP + bx2:
#    planName="vsi", planPerProfile=False
#    IMAGE=display+"-vsi",  NO IS_STORAGE
#
#  CASE 4a    — SAP + cx3d/bx3d/vx:
#    planName=profile, planPerProfile=True, INSTANCE_MULTI_TENANT=1
#    IMAGE=display+"-vsi",  IS_STORAGE=memory×formula
#                           (cx3d:×13, bx3d:×6.5, vx3d: 2×round(mem×715/704))
#
#  CASE 4a-ns — SAP + cxf/bxf:
#    planName=profile, planPerProfile=True, INSTANCE_MULTI_TENANT=1
#    IMAGE=display+"-vsi",  NO IS_STORAGE
#
#  CASE 3     — Non-SAP + generic (ux/mx/hx/ox):
#    planName="vsi", planPerProfile=False
#    IMAGE=short billing key (is.image.*),  IS_STORAGE=map/formula
#    NOTE: vx is NOT in this group — it uses CASE 4b.
#
#  CASE 4b-ns — Non-SAP + cxf/bxf:
#    planName=profile, planPerProfile=True, INSTANCE_MULTI_TENANT=1
#    IMAGE=x86 billing key,  NO IS_STORAGE
#
#  CASE 4b    — Non-SAP + bx2/bx3d/cx3d/vx:
#    planName=profile, planPerProfile=True, INSTANCE_MULTI_TENANT=1
#    IMAGE=dynamic billing key (derived from image OS metadata)
#    IS_STORAGE=instance_storage (memory formula) for Windows on cx3d/bx3d/vx
#    IS_STORAGE=user_storage+420 for all other OS on bx2/bx3d/cx3d
#    IS_STORAGE=2×round(mem×715/704) for vx3d (all OS, IBM UI verified)
# =============================================================================
def build_vsi_payload(region, profile, vcpu, memory, storage,
                      image_id, image_display_name,
                      os_input, sap_image_flag, sap_type=None,
                      selected_image_obj=None):

    name             = profile["name"]
    is_sap           = sap_image_flag in ("yes", True)
    is_generic       = is_vsi_generic_profile(name)
    is_ppp           = is_planperprofile_profile(name)
    is_ns            = is_no_storage_profile(name)   # cxf or bxf → no IS_STORAGE
    instance_storage = get_instance_storage(name, profile["memorySize"])

    # ── CASE 1: SAP + generic (ux/mx/hx/ox) ─────────────────────────────────
    if is_sap and is_generic:
        img = image_display_name + "-vsi"
        print(f"⚙️  Mode: CASE 1 — SAP generic")
        print(f"     Profile → {name} | planName='vsi' | planPerProfile=False")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → {instance_storage} GB")
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": "vsi", "country": "USA",
            "currency": "USD", "planPerProfile": False,
            "measures": [
                {"measure": "MEMORY",     "quantity": memory},
                {"measure": "VCPU",       "quantity": vcpu},
                {"measure": "IMAGE",      "quantity": img},
                {"measure": "IS_STORAGE", "quantity": instance_storage},
            ]}}}

    # ── CASE 4a-ns: SAP + cxf/bxf — no IS_STORAGE ───────────────────────────
    elif is_sap and is_ppp and is_ns:
        img = image_display_name + "-vsi"
        print(f"⚙️  Mode: CASE 4a-ns — SAP {name[:3]} (no IS_STORAGE)")
        print(f"     Profile → {name} | planName='{name}' | planPerProfile=True")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → NOT sent | MEMORY={memory} GB (user input)")
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": name, "country": "USA",
            "currency": "USD", "planPerProfile": True,
            "measures": [
                {"measure": "MEMORY",                "quantity": memory},
                {"measure": "VCPU",                  "quantity": vcpu},
                {"measure": "IMAGE",                 "quantity": img},
                {"measure": "INSTANCE_MULTI_TENANT", "quantity": 1},
            ]}}}

    # ── CASE 4a: SAP + cx3d/bx3d/vx — IS_STORAGE=memory×formula ─────────────
    elif is_sap and is_ppp:
        img = image_display_name + "-vsi"
        print(f"⚙️  Mode: CASE 4a — SAP planperprofile ({name[:4]})")
        print(f"     Profile → {name} | planName='{name}' | planPerProfile=True")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → {instance_storage} GB (memory×formula)")
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": name, "country": "USA",
            "currency": "USD", "planPerProfile": True,
            "measures": [
                {"measure": "MEMORY",                "quantity": memory},
                {"measure": "VCPU",                  "quantity": vcpu},
                {"measure": "IMAGE",                 "quantity": img},
                {"measure": "IS_STORAGE",            "quantity": instance_storage},
                {"measure": "INSTANCE_MULTI_TENANT", "quantity": 1},
            ]}}}

    # ── CASE 2: SAP + bx2 — no IS_STORAGE ────────────────────────────────────
    elif is_sap and not is_generic and not is_ppp:
        img = image_display_name + "-vsi"
        print(f"⚙️  Mode: CASE 2 — SAP non-generic (bx2)")
        print(f"     Profile → {name} | planName='vsi' | planPerProfile=False")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → NOT sent")
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": "vsi", "country": "USA",
            "currency": "USD", "planPerProfile": False,
            "measures": [
                {"measure": "MEMORY", "quantity": memory},
                {"measure": "VCPU",   "quantity": vcpu},
                {"measure": "IMAGE",  "quantity": img},
            ]}}}

    # ── CASE 3: Non-SAP + generic (ux/mx/hx/ox) ──────────────────────────────
    elif not is_sap and is_generic:
        img = get_generic_image_billing(os_input)
        print(f"⚙️  Mode: CASE 3 — Non-SAP generic")
        print(f"     Profile → {name} | planName='vsi' | planPerProfile=False")
        print(f"     IMAGE   → '{img}' | IS_STORAGE → {instance_storage} GB")
        return {"query": VSI_COST_QUERY, "variables": {"vsCostInput": {
            "regionId": region, "planName": "vsi", "country": "USA",
            "currency": "USD", "planPerProfile": False,
            "measures": [
                {"measure": "MEMORY",     "quantity": memory},
                {"measure": "VCPU",       "quantity": vcpu},
                {"measure": "IMAGE",      "quantity": img},
                {"measure": "IS_STORAGE", "quantity": instance_storage},
            ]}}}

    # ── CASE 4b-ns: Non-SAP + cxf/bxf — x86 billing key, no IS_STORAGE ──────
    # IBM UI verified: bxf sends IMAGE='SUSE Linux Enterprise Server x86'
    # (or equivalent x86 key for other OS) and does NOT send IS_STORAGE.
    elif not is_sap and is_ns:
        img = get_non_generic_image_billing(os_input, name, image_obj=selected_image_obj)
        print(f"⚙️  Mode: CASE 4b-ns — Non-SAP {name[:3]} (x86 billing key, no IS_STORAGE)")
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

    # ── CASE 4b: Non-SAP + bx2/bx3d/cx3d/vx ─────────────────────────────────
    # IS_STORAGE rules (IBM UI verified):
    #   vx3d (all OS)         → instance_storage (2 × per-disk formula)
    #   Windows on cx3d/bx3d  → instance_storage (memory × formula)
    #   All other OS + bx2    → user_storage + 420
    else:
        img    = get_non_generic_image_billing(os_input, name, image_obj=selected_image_obj)
        is_win = (selected_image_obj is not None and
                  any(k in (selected_image_obj.get("operatingSystem") or {}).get("vendor", "").lower()
                      for k in _PAID_WIN_KEYWORDS)) or os_input == "windows"
        is_vx  = name.lower().startswith("vx")

        if is_vx:
            # vx3d always uses its own IS_STORAGE formula regardless of OS
            eff     = instance_storage
            is_note = f"{instance_storage} (vx3d 2×disk formula, IBM UI verified)"
        elif is_win and _is_x86_profile(name):
            # Windows on cx3d/bx3d: IS_STORAGE = memory formula
            eff     = instance_storage
            is_note = f"{instance_storage} (memory formula, Windows x86 rule)"
        else:
            eff     = storage + 420
            is_note = f"{eff} (user {storage} + 420)"

        print(f"⚙️  Mode: CASE 4b — Non-SAP non-generic")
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
# API CALLS
# =============================================================================
def get_vsi_cost(token, payload):
    import json, copy
    print("\n🔍 EXACT PAYLOAD SENT TO IBM:")
    print(json.dumps(payload, indent=2))
    print("")
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()
    if "errors" not in data:
        print("✅ Primary payload accepted by IBM")
        return data["data"]["virtualServerResourceCost"]

    err_msg = data["errors"][0].get("message", "")
    print(f"\n❌ Primary payload rejected: {err_msg}")

    base_measures = payload["variables"]["vsCostInput"]["measures"]
    current_image = next((m["quantity"] for m in base_measures if m["measure"] == "IMAGE"), "")
    image_candidates = (
        [current_image[:-4], "is.image.rhelsaphana2", "is.image.rhelsapnetweaver", "is.image.susesap"]
        if current_image.endswith("-vsi") else
        [current_image + "-vsi", "is.image.rhelsaphana2", "is.image.rhelsapnetweaver", "is.image.susesap"]
    )
    for candidate in image_candidates:
        probe = copy.deepcopy(payload)
        for m in probe["variables"]["vsCostInput"]["measures"]:
            if m["measure"] == "IMAGE": m["quantity"] = candidate
        print(f"\n🔬 Probing IMAGE='{candidate}'...")
        r = requests.post(IBM_GRAPHQL_URL, json=probe, headers=get_headers(token))
        d = r.json()
        if "errors" not in d:
            print(f"✅ IMAGE='{candidate}' WORKS!")
            return d["data"]["virtualServerResourceCost"]
        print(f"   ❌ rejected: {d['errors'][0].get('message', '')}")

    print("\n❌ All probes failed.")
    print(json.dumps(data, indent=2))
    return None

def get_boot_volume_cost(token, region, storage_gb):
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
def compute_costs(vsi_result, boot_result, os_input=None):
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

    os_is_free = os_input in FREE_OS
    if image_monthly == 0:
        if os_is_free:
            print(f"\n✅ OS licence: $0.00 — '{os_input}' is free-tier (no IBM licence fee)")
        else:
            print(f"\n⚠️  WARNING: No OS licence metric found — unexpected for paid OS '{os_input}'!")
    else:
        print(f"\n✅ OS licence: ${image_monthly:.4f}/mo ÷ {HOURS_PER_MONTH} = ${image_hourly:.4f}/hr")

    vsi_only_hourly = vsi_total_hourly - image_hourly
    print(f"✅ VSI compute: ${vsi_total_hourly:.4f} - ${image_hourly:.4f} (OS) = ${vsi_only_hourly:.4f}/hr")

    grand_hourly     = vsi_total_hourly + boot_hourly
    subtotal_monthly = grand_hourly * HOURS_PER_MONTH
    vsi_raw_monthly  = vsi_total_hourly * HOURS_PER_MONTH
    discount         = vsi_result.get("totalCost", 0) - vsi_raw_monthly
    final_monthly    = subtotal_monthly + discount

    return {
        "vsi_only_hourly": vsi_only_hourly, "image_hourly": image_hourly,
        "image_monthly": image_monthly, "boot_hourly": boot_hourly,
        "grand_hourly": grand_hourly, "subtotal_monthly": subtotal_monthly,
        "discount": discount, "final_monthly": final_monthly,
        "currency": vsi_result.get("currency", "USD"),
        "all_metrics": all_metrics, "measures": vsi_result.get("measures", []),
    }


# =============================================================================
# MAIN
# =============================================================================
if __name__ == "__main__":
    print("\n🌍 IBM VSI AUTO COST CALCULATOR\n")
    token = get_iam_token()
    print("✅ IAM Token generated automatically\n")

    region      = input("Region (e.g. us-south): ").strip()
    vcpu, _     = parse_range(input("vCPU: "))
    memory, _   = parse_range(input("RAM (GB): "))
    storage     = int(input("Storage (GB): ").strip() or "100")
    os_raw      = input("OS (e.g. rhel / ubuntu / sles / Red Hat Enterprise Linux for SAP): ").strip()
    arch_raw    = input("Arch (amd64/s390x) [default: amd64]: ").strip() or "amd64"
    sap_profile = input("SAP profile? (yes/no) [default: no]: ").strip().lower() or "no"
    sap_image   = input("SAP image?   (yes/no) [default: no]: ").strip().lower() or "no"

    if storage <= 0:
        storage = 100

    os_input = normalize_os(os_raw)
    arch     = normalize_arch(arch_raw)

    # Auto-detect SAP from OS string
    if detect_sap_from_os_string(os_raw):
        if sap_image   != "yes": print("⚠️  SAP in OS name → sap_image='yes'");   sap_image   = "yes"
        if sap_profile != "yes": print("⚠️  SAP in OS name → sap_profile='yes'"); sap_profile = "yes"

    # Use user's sap_profile to pre-filter profiles for selection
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

    # Post-selection: if sap_image=yes, ensure sap_profile=yes
    if sap_image == "yes" and sap_profile != "yes":
        sap_profile = "yes"

    # Re-filter images with final sap_image value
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

    # Recalculate sap_type from ACTUAL profile RAM
    if "yes" in [sap_profile, sap_image]:
        old_sap_type = sap_type
        sap_type     = detect_sap_type(best["memorySize"])
        if sap_type != old_sap_type:
            print(f"\n🔁 SAP type: {old_sap_type} → {sap_type} (user RAM={memory}, profile RAM={best['memorySize']})")
        else:
            print(f"\n✅ SAP type confirmed: {sap_type} (profile RAM={best['memorySize']} GB)")

    selected_image     = images[0]
    raw_image_id       = selected_image["id"]
    image_id           = raw_image_id.split("~")[-1] if "~" in raw_image_id else raw_image_id
    if raw_image_id != image_id:
        print(f"ℹ️  Image ID stripped: '{raw_image_id}' → '{image_id}'")
    image_display_name = selected_image["name"]

    is_sap     = sap_image in ("yes", True)
    is_generic = is_vsi_generic_profile(best["name"])
    is_ppp     = is_planperprofile_profile(best["name"])
    is_ns      = is_no_storage_profile(best["name"])
    instance_storage_display = get_instance_storage(best["name"], best["memorySize"])

    # Determine the API IMAGE string to display (for info only — actual key set in build_vsi_payload)
    if is_sap:
        api_image_sent = image_display_name + "-vsi"
    elif is_generic:
        api_image_sent = get_generic_image_billing(os_input)
    else:
        api_image_sent = derive_billing_key_from_image(selected_image, best["name"])

    # Case label for display
    if   is_sap and is_generic:           case_label = "CASE 1 — SAP generic"
    elif is_sap and is_ppp and is_ns:     case_label = f"CASE 4a-ns — SAP {best['name'][:3]} (no IS_STORAGE)"
    elif is_sap and is_ppp:               case_label = f"CASE 4a — SAP {best['name'][:4]}"
    elif is_sap:                          case_label = "CASE 2 — SAP bx2"
    elif is_generic:                      case_label = "CASE 3 — Non-SAP generic"
    elif is_ns:                           case_label = f"CASE 4b-ns — Non-SAP {best['name'][:3]} (no IS_STORAGE)"
    else:                                 case_label = "CASE 4b — Non-SAP non-generic"

    print(f"\n✅ SELECTED PROFILE")
    print(f"  Name             : {best['name']}")
    print(f"  vCPU             : {best['numberOfVirtualCPUs']}")
    print(f"  RAM              : {best['memorySize']} GB")
    print(f"  Certifications   : {best.get('certifications') or 'none'}")
    print(f"  Instance Storage : {instance_storage_display} GB")
    print(f"  Routing case     : {case_label}")

    os_meta = selected_image.get("operatingSystem") or {}
    print(f"\n💿 SELECTED IMAGE")
    print(f"  Display name    : {image_display_name}")
    print(f"  Image ID        : {image_id}  (display only)")
    print(f"  OS vendor       : {os_meta.get('vendor', 'n/a')}")
    print(f"  OS family       : {os_meta.get('family', 'n/a')}")
    print(f"  OS displayName  : {os_meta.get('displayName', 'n/a')}")
    print(f"  API IMAGE sent  : '{api_image_sent}'")
    print(f"  SAP type        : {sap_type or 'N/A'}")
    print(f"\n💿 ALL MATCHING IMAGES ({len(images)} found)")
    for img in images:
        img_meta = img.get("operatingSystem") or {}
        print(f"  - {img['name']}  [vendor={img_meta.get('vendor','?')} | family={img_meta.get('family','?')}]")

    vsi_payload = build_vsi_payload(
        region, best, best["numberOfVirtualCPUs"], best["memorySize"],
        storage, image_id, image_display_name, os_input, sap_image, sap_type,
        selected_image_obj=selected_image)

    vsi_result = get_vsi_cost(token, vsi_payload)

    print(f"\n⚙️  Fetching boot volume cost  (VOLUME={storage} GB)")
    boot_result = get_boot_volume_cost(token, region, storage)

    if vsi_result and boot_result:
        costs   = compute_costs(vsi_result, boot_result, os_input=os_input)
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
        print(f"    {best['numberOfVirtualCPUs']} vCPUs  |  {best['memorySize']} GiB RAM  |  {instance_storage_display} GB storage")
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
              f"${boot_result.get('totalCost',0):.4f}/mo  (${boot_result.get('hourlyCost',0):.4f}/hr)")

        print("\n🔑 CONVERSION REFERENCE")
        print("-" * 60)
        print(f"  IBM standard : 1 month = {HOURS_PER_MONTH} hours")
        if img_mo > 0:
            print(f"  OS licence   : {img_mo:.4f} / {HOURS_PER_MONTH} = ${img_h:.3f}/hr  ✅")
            print(f"  VSI compute  : {total_h:.3f} - {img_h:.3f} (OS) = ${vsi_h:.3f}/hr  ✅")
            print(f"  Routing      : {case_label} ✅")
            print(f"  SAP type     : {sap_type or 'N/A'}")
        elif os_input in FREE_OS:
            print(f"  ✅ OS licence: $0.00 — '{os_input}' is free-tier, no separate metric expected.")
            print(f"     IBM maps IMAGE → 'is.image.other' (zero-cost placeholder)")
            print(f"  ✅ All compute cost bundled into INSTANCE_HOURS_MULTI_TENANT")
            print(f"  Routing: {case_label} ✅")
        else:
            print(f"  ⚠️  OS metric still missing — IMAGE sent: '{api_image_sent}'")
            print(f"  Region '{region}' may not support this billing key for profile '{best['name']}'.")
            print(f"  OS vendor='{os_meta.get('vendor','?')}' | family='{os_meta.get('family','?')}'")
            print(f"  → Check if '{image_display_name}' has a billing key in IBM UI for this region.")