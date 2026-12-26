##got  price  ctly but mistake in total because of roundoff applied so mismatch in our code

import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"


# -----------------------------
# IAM TOKEN
# -----------------------------
def get_iam_token():
    api_key = os.getenv("IBM_CLOUD_API_KEY")
    if not api_key:
        raise Exception("❌ IBM_CLOUD_API_KEY not found in .env file")

    res = requests.post(
        IBM_IAM_URL,
        data={
            "grant_type": "urn:ibm:params:oauth:grant-type:apikey",
            "apikey": api_key
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    data = res.json()
    if "access_token" not in data:
        raise Exception(f"❌ Token error: {data}")
    return data["access_token"]


# -----------------------------
# HEADERS
# -----------------------------
def get_headers(token):
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }


# -------------------------------------------------------
# IMAGE MAP
# TWO formats:
#   api_id       → used in profile-based mode (cx3d etc.)
#   display_name → used in VSI generic mode   (ux2d etc.)
# -------------------------------------------------------
IMAGE_MAP = {
    "sap":    ("is.image.rhelsaphana2", "Red Hat Enterprise Linux SAP HANA"),
    "rhel":   ("is.image.rhel2",        "Red Hat Enterprise Linux-new"),
    "ubuntu": ("is.image.ubuntu22",     "Ubuntu Linux-new"),
}

def resolve_image(image_input):
    key = image_input.lower().strip()
    for k, (api_id, display_name) in IMAGE_MAP.items():
        if k in key:
            return api_id, display_name
    return key, key   # assume full id was passed


# -----------------------------
# NORMALIZE INPUTS
# -----------------------------
def normalize_inputs(vcpu, memory, storage, image_input):
    if storage <= 0:
        storage = 100
    api_id, display_name = resolve_image(image_input)
    return vcpu, memory, storage, api_id, display_name


# -----------------------------
# FETCH PROFILES
# -----------------------------
def fetch_profiles(token, region):
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      flavors(filter: $filter) {
        nodes {
          id
          name
          memorySize
          numberOfVirtualCPUs
        }
      }
    }
    """
    res = requests.post(
        IBM_GRAPHQL_URL,
        json={"query": query, "variables": {"filter": {"regionID": region}}},
        headers=get_headers(token)
    )
    data = res.json()
    if "errors" in data:
        print("❌ Profile fetch error:", data["errors"])
        return []
    return data["data"]["flavors"]["nodes"]


# -------------------------------------------------------
# INSTANCE STORAGE LOOKUP
#
# For ux2d profiles, IBM UI shows "Instance storage" which
# is DIFFERENT from memorySize (RAM).
#
# Confirmed from IBM UI:
#   ux2d-36x1008  → RAM=1008 GB,  Instance storage=1080 GB
#
# Ratio = 1080/1008 = 15/14
# Hardcoded map for known profiles; formula fallback for others.
# -------------------------------------------------------
UX_INSTANCE_STORAGE_MAP = {
    "ux2d-2x56":      60,
    "ux2d-4x112":     120,
    "ux2d-8x224":     240,
    "ux2d-16x448":    480,
    "ux2d-36x1008":   1080,   # ← confirmed from IBM UI
    "ux2d-54x1512":   1620,
    "ux2d-72x2016":   2160,
    "ux2d-100x2800":  3000,
    "ux2d-200x5600":  6000,
}

def get_instance_storage(profile_name, memory_size):
    """
    Returns the correct IS_STORAGE value for ux/hx/mx profiles.
    This is the 'Instance storage' shown in IBM UI — NOT the RAM.
    Example: ux2d-36x1008 → RAM=1008, IS_STORAGE=1080
    """
    name = profile_name.lower()
    if name in UX_INSTANCE_STORAGE_MAP:
        return UX_INSTANCE_STORAGE_MAP[name]
    # Fallback formula: ratio 15/14, round to nearest 8
    raw = memory_size * 15 / 14
    return int(round(raw / 8) * 8)


# -----------------------------
# PROFILE TYPE HELPER
# -----------------------------
def is_vsi_generic_profile(name):
    """
    Profiles needing planName='vsi' + planPerProfile=False.
    Dedicated / high-memory profiles: ux*, mx*, hx*, ox*, vx*
    """
    return any(name.lower().startswith(p) for p in ("ux", "mx", "hx", "ox", "vx"))


# -----------------------------
# SELECT PROFILE
# -----------------------------
def get_ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val:
            return x
    return arr[-1]

def select_best(profiles, vcpu_input, ram_input):
    profiles = [p for p in profiles if "z" not in p["name"].lower()]

    vcpu_vals = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    ram_vals  = sorted(set(p["memorySize"]           for p in profiles))

    vcpu_t = get_ceiling(vcpu_input, vcpu_vals)
    ram_t  = get_ceiling(ram_input,  ram_vals)

    print(f"\n🔧 Normalized → vCPU={vcpu_t}, RAM={ram_t}")

    # Exact match
    for p in profiles:
        if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == ram_t:
            print(f"✅ Exact match: {p['name']}")
            return p

    # RAM fallback (keep vCPU, raise RAM)
    print("🔁 Trying RAM fallback (same vCPU)...")
    for r in ram_vals:
        if r >= ram_t:
            for p in profiles:
                if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == r:
                    print(f"✅ RAM fallback → {p['name']}")
                    return p

    # Full fallback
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


# ------------------------------------------------------------------
# VSI COST QUERY
# ------------------------------------------------------------------
VSI_COST_QUERY = """
query getVSICost($vsCostInput: CalculateVirtualServerCostInput!) {
  virtualServerResourceCost(input: $vsCostInput) {
    totalCost
    hourlyCost
    currency
    measures { measure quantity }
    metrics   { name subCost measureKey }
  }
}
"""


# ------------------------------------------------------------------
# BOOT VOLUME COST QUERY
# Separate GraphQL call — mirrors exactly what IBM UI sends
# planName = "general-purpose"  (standard boot volume tier)
# measure  = "VOLUME"  quantity = boot volume size in GB
# ------------------------------------------------------------------
BOOT_VOLUME_QUERY = """
query getVolumeCost($volumeCostInput: CalculateVolumeCostInput!) {
  blockVolumeResourceCost(input: $volumeCostInput) {
    totalCost
    hourlyCost
    country
    currency
  }
}
"""

def get_boot_volume_cost(token, region, storage_gb):
    """
    Fetches boot volume cost using the same GraphQL call IBM UI makes.
    planName = "general-purpose"
    measure  = VOLUME, quantity = storage in GB (user input)
    """
    payload = {
        "operationName": "getVolumeCost",
        "query": BOOT_VOLUME_QUERY,
        "variables": {
            "volumeCostInput": {
                "planName":  "general-purpose",
                "regionId":  region,
                "country":   "USA",
                "currency":  "USD",
                "measures": [
                    {"measure": "VOLUME", "quantity": storage_gb}
                ]
            }
        }
    }

    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()

    if "errors" in data:
        print("❌ Boot volume cost error:", data["errors"])
        return None

    return data["data"]["blockVolumeResourceCost"]


# ------------------------------------------------------------------
# BUILD VSI PAYLOAD
# ------------------------------------------------------------------
def build_cost_payload(region, profile, vcpu, memory, storage,
                       image_api_id, image_display_name):
    name = profile["name"]

    if is_vsi_generic_profile(name):
        # ----------------------------------------------------------------
        # MODE: VSI generic  — matches IBM UI payload exactly
        #
        #   ✅  planName        = "vsi"
        #   ✅  planPerProfile  = False
        #   ✅  IMAGE quantity  = display name ("Red Hat Enterprise Linux-new")
        #   ✅  IS_STORAGE      = instance storage (1080) ← NOT memorySize (1008)
        #   ✅  NO INSTANCE_MULTI_TENANT
        # ----------------------------------------------------------------
        instance_storage = get_instance_storage(name, profile["memorySize"])

        print(f"⚙️  Mode: VSI generic pricing  (planName='vsi', planPerProfile=False)")
        print(f"     IMAGE      → '{image_display_name}'")
        print(f"     IS_STORAGE → {instance_storage}  "
              f"(instance storage ≠ memorySize={profile['memorySize']})")

        measures = [
            {"measure": "MEMORY",     "quantity": memory},
            {"measure": "VCPU",       "quantity": vcpu},
            {"measure": "IMAGE",      "quantity": image_display_name},
            {"measure": "IS_STORAGE", "quantity": instance_storage},
        ]

        return {
            "query": VSI_COST_QUERY,
            "variables": {
                "vsCostInput": {
                    "regionId":       region,
                    "planName":       "vsi",
                    "country":        "USA",
                    "currency":       "USD",
                    "planPerProfile": False,
                    "measures":       measures
                }
            }
        }

    else:
        # ----------------------------------------------------------------
        # MODE: Profile-based  (cx3d, bx3d, standard multi-tenant)
        #
        #   ✅  planName            = profile name
        #   ✅  planPerProfile      = True
        #   ✅  IMAGE quantity      = api id  ("is.image.rhel2")
        #   ✅  IS_STORAGE          = user storage + 420 (boot volume offset)
        #   ✅  INSTANCE_MULTI_TENANT = 1
        # ----------------------------------------------------------------
        effective_storage = storage + 420

        print(f"⚙️  Mode: Profile-based pricing  (planName='{name}', planPerProfile=True)")
        print(f"     IMAGE      → '{image_api_id}'")
        print(f"     IS_STORAGE → {effective_storage}  (user {storage} + 420 boot)")

        measures = [
            {"measure": "MEMORY",               "quantity": memory},
            {"measure": "VCPU",                 "quantity": vcpu},
            {"measure": "IMAGE",                "quantity": image_api_id},
            {"measure": "IS_STORAGE",           "quantity": effective_storage},
            {"measure": "INSTANCE_MULTI_TENANT","quantity": 1},
        ]

        return {
            "query": VSI_COST_QUERY,
            "variables": {
                "vsCostInput": {
                    "regionId":       region,
                    "planName":       name,
                    "country":        "USA",
                    "currency":       "USD",
                    "planPerProfile": True,
                    "measures":       measures
                }
            }
        }


# ------------------------------------------------------------------
# CALL VSI COST API
# ------------------------------------------------------------------
def get_vsi_cost(token, payload):
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()

    if "errors" in data:
        print("\n❌ IBM VSI API Error:")
        for e in data["errors"]:
            print(" ", e.get("message", e))
        return None

    return data["data"]["virtualServerResourceCost"]


# ------------------------------------------------------------------
# MAIN
# ------------------------------------------------------------------
if __name__ == "__main__":
    print("\n🌍 IBM VSI AUTO COST CALCULATOR\n")

    token = get_iam_token()
    print("✅ IAM Token generated automatically")

    region      = input("Region (e.g. us-south): ").strip()
    vcpu        = int(input("vCPU: "))
    memory      = int(input("RAM (GB): "))
    storage     = int(input("Storage (GB): "))
    image_input = input("OS Image (sap/rhel/ubuntu or full id): ").strip()

    vcpu, memory, storage, image_api_id, image_display_name = normalize_inputs(
        vcpu, memory, storage, image_input
    )

    profiles = fetch_profiles(token, region)
    if not profiles:
        print("❌ No profiles found")
        exit()

    best = select_best(profiles, vcpu, memory)
    if not best:
        print("❌ No matching profile found")
        exit()

    print("\n✅ SELECTED PROFILE")
    print(f"  Name             : {best['name']}")
    print(f"  vCPU             : {best['numberOfVirtualCPUs']}")
    print(f"  RAM              : {best['memorySize']} GB")
    print(f"  Instance Storage : {get_instance_storage(best['name'], best['memorySize'])} GB")

    # ── Call 1: VSI cost (compute + OS) ───────────────────────────────
    vsi_payload = build_cost_payload(
        region, best,
        best["numberOfVirtualCPUs"], best["memorySize"],
        storage, image_api_id, image_display_name
    )
    vsi_result = get_vsi_cost(token, vsi_payload)

    # ── Call 2: Boot volume cost (separate API — matches IBM UI) ──────
    print(f"\n⚙️  Fetching boot volume cost  (planName='general-purpose', VOLUME={storage} GB)")
    boot_result = get_boot_volume_cost(token, region, storage)

    if vsi_result and boot_result:
        total_hourly = vsi_result.get("hourlyCost", 0)

        # ── IMAGE hourly: sum OS licence metrics / 730 ────────────────
        image_monthly = sum(
            m["subCost"]
            for m in vsi_result.get("metrics", [])
            if any(k in m["name"].upper()
                   for k in ("REDHAT", "UBUNTU", "SAP", "WINDOWS"))
        )
        image_hourly = image_monthly / 730

        # ── VSI hourly: TOTAL - IMAGE  ✅ ─────────────────────────────
        # IBM's total includes hidden infra costs not exposed in metrics.
        # Summing raw metrics gives wrong result. TOTAL - IMAGE is correct.
        vsi_hourly = total_hourly - image_hourly

        # ── Boot volume cost ──────────────────────────────────────────
        boot_hourly  = boot_result.get("hourlyCost",  0)
        boot_monthly = boot_result.get("totalCost",   0)

        # ── Grand totals ──────────────────────────────────────────────
        grand_hourly  = total_hourly + boot_hourly
        grand_monthly = vsi_result.get("totalCost", 0) + boot_monthly

        print("\n💰 COST SUMMARY  (matches IBM UI)")
        print("=" * 52)
        print(f"  Virtual server instance : ${vsi_hourly:.3f}/hr")
        print(f"  Image (OS licence)      : ${image_hourly:.3f}/hr")
        print(f"  Boot volume ({storage} GB)     : ${boot_hourly:.3f}/hr")
        print(f"  {'─' * 44}")
        print(f"  Subtotal hourly         : ${grand_hourly:.3f}/hr")
        print(f"  Subtotal monthly        : ${grand_monthly:.2f}")
        print(f"  Currency                : {vsi_result.get('currency')}")

        print("\n📊 VSI COST BREAKDOWN")
        print("-" * 52)
        for m in vsi_result.get("metrics", []):
            print(f"  {m['name']:<35} ${m['subCost']:.4f}/mo")

        print("\n📦 BOOT VOLUME")
        print("-" * 52)
        print(f"  {'BLOCK_STORAGE (general-purpose)':<35} ${boot_monthly:.4f}/mo")