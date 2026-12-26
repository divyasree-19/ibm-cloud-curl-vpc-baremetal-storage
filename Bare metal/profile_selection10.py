import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"

# =========================================================
# IBM UI IMAGE STRINGS for non-SAP OS cost lookups
# =========================================================
IBM_NON_SAP_IMAGE_STRINGS = {
    "ubuntu":  "Ubuntu Linux",
    "rhel":    "Red Hat Enterprise Linux",
    "windows": "Windows Server",
    "sles":    "SUSE Linux Enterprise Server x86",
    "linux":   "other",
}


# =========================================================
# IBM UI STORAGE LIMITS
# =========================================================
VOLUME_LIMITS = {
    "general-purpose": (10,  4800),
    "5iops-tier":      (5,   4800),
    "10iops-tier":     (10,  4800),
    "custom":          (100, 48000),
}


# =========================================================
# FETCH PROFILES
# =========================================================
def fetch_profiles(region):
    query = """
    query ($filter: ManagedResourcesFilter) {
      bareMetalProfiles(filter: $filter) {
        nodes {
          id
          name
          memorySize
          numberOfVirtualCPUs
          family
          certifications
        }
      }
    }
    """
    res = requests.post(
        IBM_GRAPHQL_URL,
        json={"query": query, "variables": {"filter": {"regionID": region}}},
        timeout=30
    )
    return res.json().get("data", {}).get("bareMetalProfiles", {}).get("nodes", [])


# =========================================================
# FETCH IMAGES
# =========================================================
def fetch_images(region):
    query = """
    query ($pagination: TokenPaginationInput, $filter: ImageFilter) {
      images(pagination: $pagination, filter: $filter) {
        nodes {
          id
          name
          architecture
          operatingSystem {
            displayName
            family
            name
            version
          }
          allowedUse {
            bareMetalServer
          }
        }
      }
    }
    """
    res = requests.post(
        IBM_GRAPHQL_URL,
        json={
            "query": query,
            "variables": {
                "pagination": {"limit": -1},
                "filter": {
                    "regionID": region,
                    "status": "available,partially_available",
                    "ownerType": "provider"
                }
            }
        },
        timeout=30
    )
    return res.json().get("data", {}).get("images", {}).get("nodes", [])


# =========================================================
# RESOLVE OS NAME FOR COST API
# =========================================================
def resolve_os_name_for_cost(image, sap_os, os_key):
    if sap_os:
        img_name = image.get("name")
        return img_name or "other"
    else:
        return IBM_NON_SAP_IMAGE_STRINGS.get(os_key, "other")


# =========================================================
# FETCH FULL BARE METAL COST
# =========================================================
def fetch_full_cost(profile_id, region, cores, sockets, os_name):

    query = """
    query getBMCost($bmCostInput: CalculateBareMetalCostInput!) {
      bareMetalResourceCost(input: $bmCostInput) {
        totalCost
        hourlyCost
        currency
        metrics {
          name
          hourlyCost
          monthlyLicenseCost
        }
      }
    }
    """

    variables = {
        "bmCostInput": {
            "regionId": region,
            "planName": profile_id,
            "measures": [
                {"measure": "BARE_METAL_INSTANCE", "quantity": 1},
                {"measure": "NumberOfCores",       "quantity": cores},
                {"measure": "NumberOfSockets",     "quantity": sockets},
                {"measure": "IMAGE",               "quantity": os_name},
                {"measure": "Bandwidth",           "quantity": 100000},
            ],
            "country": "USA",
            "currency": "USD"
        }
    }

    try:
        res = requests.post(
            IBM_GRAPHQL_URL,
            json={
                "operationName": "getBMCost",
                "query": query,
                "variables": variables
            },
            timeout=20
        )

        data = res.json().get("data", {}).get("bareMetalResourceCost")
        if not data:
            return None

        breakdown = {
            "server":        0.0,
            "bandwidth":     0.0,
            "os":            0.0,
            "total_hourly":  float(data.get("hourlyCost") or 0),
            "total_monthly": float(data.get("totalCost")  or 0),
            "currency":      data.get("currency", "USD"),
            "metrics_raw":   []
        }

        for m in data.get("metrics", []):
            name        = m.get("name", "")
            hourly      = float(m.get("hourlyCost")        or 0)
            monthly_lic = m.get("monthlyLicenseCost")
            monthly_val = float(monthly_lic) if monthly_lic not in (None, "", "0", "0.0") else 0.0

            breakdown["metrics_raw"].append({
                "name":               name,
                "hourlyCost":         hourly,
                "monthlyLicenseCost": monthly_val
            })

            if name == "BARE_METAL_SERVER_HOURS":
                breakdown["server"] = hourly
            elif name == "MBPS_HOURS":
                breakdown["bandwidth"] = hourly
            else:
                if monthly_val:
                    breakdown["os"] += monthly_val / 730
                elif hourly:
                    breakdown["os"] += hourly

        return breakdown

    except Exception as e:
        print(f"  ❌ Cost fetch error: {e}")
        return None


# =========================================================
# HELPERS
# =========================================================
def parse_int_input(raw):
    """
    Accept a plain integer OR a range like "16-24" / "16 - 24".
    Always returns a (min_val, max_val) tuple.
      Single value -> (val, val)
      Range        -> (lo, hi)
    """
    raw = raw.strip()
    if "-" in raw:
        parts = [p.strip() for p in raw.split("-", 1)]
        lo, hi = int(parts[0]), int(parts[1])
        print(f"  ℹ️  Range detected: {lo}–{hi}")
        return lo, hi
    val = int(raw)
    return val, val


def ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val:
            return x
    return arr[-1]


def normalize_os(os_input):
    os_input = os_input.lower().strip()
    if "ubuntu"  in os_input:                          return "ubuntu"
    if "rhel"    in os_input or "red hat" in os_input: return "rhel"
    if "windows" in os_input:                          return "windows"
    if "suse"    in os_input or "sles" in os_input:    return "sles"
    return "linux"


def normalize_arch(a):
    return "s390x" if a.strip().lower() in ["s390x", "z"] else "amd64"


OS_MAP = {
    "ubuntu":  "ubuntu",
    "rhel":    "red hat",
    "windows": "windows",
    "sles":    "suse",
    "linux":   None
}


# =========================================================
# FILTERS
# =========================================================
def filter_profiles(profiles, sap):
    if not sap:
        return profiles
    return [
        p for p in profiles
        if any("sap" in str(c).lower() for c in (p.get("certifications") or []))
    ]


def filter_images(images, os_key, arch, sap):
    keyword = OS_MAP.get(os_key)
    result  = []

    for img in images:
        name     = img["name"].lower()
        arch_img = img["architecture"]
        display  = (img.get("operatingSystem") or {}).get("displayName", "").lower()

        if arch == "amd64" and "s390x" in arch_img:     continue
        if arch == "s390x" and "s390x" not in arch_img: continue
        if keyword and keyword not in name and keyword not in display: continue

        if sap:
            if "sap" not in name and "sap" not in display: continue
        else:
            if "sap" in name or "sap" in display: continue

        if not (img.get("allowedUse") or {}).get("bareMetalServer"): continue

        result.append(img)

    return result


def sort_sap_images(images):
    def rank(img):
        name = img["name"].lower()
        if "hana" in name:        return 0
        if "application" in name: return 1
        return 2
    return sorted(images, key=rank)


# =========================================================
# PROFILE SELECTION
# =========================================================
def select_profiles(profiles, vcpu_range, ram_range):
    v_list = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    r_list = sorted(set(p["memorySize"]          for p in profiles))

    vcpu_min_in, vcpu_max_in = vcpu_range
    ram_min_in,  ram_max_in  = ram_range

    v_min = ceiling(vcpu_min_in, v_list)
    v_max = ceiling(vcpu_max_in, v_list)
    r_min = ceiling(ram_min_in,  r_list)
    r_max = ceiling(ram_max_in,  r_list)

    is_single_vcpu = (vcpu_min_in == vcpu_max_in)
    is_single_ram  = (ram_min_in  == ram_max_in)

    if is_single_vcpu and is_single_ram:
        print(f"\n🎯 Single value -> vCPU={v_min}, RAM={r_min} GB")
    else:
        print(f"\n🎯 Range -> vCPU=[{v_min}–{v_max}], RAM=[{r_min}–{r_max}] GB")

    def try_filter(v_lo, v_hi, r_lo, r_hi):
        return [
            p for p in profiles
            if v_lo <= p["numberOfVirtualCPUs"] <= v_hi
            and r_lo <= p["memorySize"] <= r_hi
        ]

    matches = try_filter(v_min, v_max, r_min, r_max)
    if matches:
        return matches

    print("  ⚠️  No profiles in initial range — expanding gradually...")

    r_candidates = [r for r in r_list if r > r_max]
    for r_expanded in r_candidates:
        matches = try_filter(v_min, v_max, r_min, r_expanded)
        if matches:
            print(f"  ✅  Found profiles after expanding RAM max -> {r_expanded} GB")
            return matches

    print("  ⚠️  Still no profiles — expanding vCPU max...")
    v_candidates = [v for v in v_list if v > v_max]
    for v_expanded in v_candidates:
        for r_limit in [r for r in r_list if r >= r_min]:
            matches = try_filter(v_min, v_expanded, r_min, r_limit)
            if matches:
                print(f"  ✅  Found profiles after expanding vCPU max -> {v_expanded}, RAM max -> {r_limit} GB")
                return matches

    print("  ❌  No profiles found even after full expansion.")
    return []


def infer_cores(profile):
    return max(1, profile["numberOfVirtualCPUs"] // 2)


# =========================================================
# CHOOSE BEST PROFILE
# =========================================================
def choose_best(profiles, region, os_name, vcpu_range, ram_range, debug=False):
    vcpu_min = vcpu_range[0]
    ram_min  = ram_range[0]

    best           = None
    best_score     = None
    best_breakdown = None

    print("\n💰 Server Cost Comparison:\n")
    print(f"  {'Profile':<30}  {'vCPU':>5}  {'RAM':>6}  {'Server':>10}  {'OS':>10}  {'BW':>10}  {'Total':>10}")
    print(f"  {'-'*30}  {'-'*5}  {'-'*6}  {'-'*10}  {'-'*10}  {'-'*10}  {'-'*10}")

    for p in profiles:
        cores     = infer_cores(p)
        cost_data = fetch_full_cost(p["id"], region, cores, 2, os_name)

        if not cost_data:
            print(f"  {p['id']} -> ❌ no cost data")
            continue

        vcpu        = p["numberOfVirtualCPUs"]
        ram         = p["memorySize"]
        vcpu_delta  = vcpu - vcpu_min
        ram_delta   = ram  - ram_min
        server_cost = cost_data["server"]

        score = (vcpu_delta, ram_delta, server_cost)

        print(f"  {p['id']:<30}  {vcpu:>5}  {ram:>5}G"
              f"  ${server_cost:>8.4f}/hr"
              f"  ${cost_data['os']:>8.4f}/hr"
              f"  ${cost_data['bandwidth']:>8.4f}/hr"
              f"  ${cost_data['total_hourly']:>8.4f}/hr"
              f"  [score: vcpu+{vcpu_delta}, ram+{ram_delta}]")

        if debug:
            for m in cost_data["metrics_raw"]:
                print(f"    {m['name']:<42}  "
                      f"hourly={str(m['hourlyCost']):<14}  "
                      f"monthlyLic={m['monthlyLicenseCost']}")

        if best_score is None or score < best_score:
            best_score     = score
            best           = p
            best_breakdown = cost_data

    return best, best_breakdown


# =========================================================
# PRINT COST SUMMARY
# =========================================================
def print_cost_summary(profile, cost, os_name_used, vcpu_range, ram_range):
    print("\n" + "=" * 57)
    print("💰  COST SUMMARY  (IBM Cloud UI Format)")
    print("=" * 57)
    print(f"  Profile    {profile['id']}")
    print(f"  vCPU       {profile['numberOfVirtualCPUs']}  (requested: {vcpu_range[0]}–{vcpu_range[1]})")
    print(f"  RAM        {profile['memorySize']} GB  (requested: {ram_range[0]}–{ram_range[1]} GB)")
    print(f"  OS token   {os_name_used}")
    print("-" * 57)
    print(f"  Virtual server instance   ${cost['server']:.4f}/hr")
    print(f"  Image (OS licence)        ${cost['os']:.4f}/hr")
    print(f"  Bandwidth                 ${cost['bandwidth']:.4f}/hr")
    print("-" * 57)
    print(f"  Total hourly              ${cost['total_hourly']:.4f}/hr")
    print(f"  Total monthly (~730 hrs)  ${cost['total_monthly']:.2f}")
    print(f"  Currency                  {cost['currency']}")
    print("=" * 57)
    print("\n  🏆 Selection rationale:")
    print(f"     Priority 1 → vCPU closest to requested min ({vcpu_range[0]})")
    print(f"     Priority 2 → RAM  closest to requested min ({ram_range[0]} GB)")
    print(f"     Priority 3 → Lowest server cost")


# =========================================================
# BLOCK STORAGE — VALIDATION
# =========================================================
def validate_volume(plan, volume_gb):
    if plan not in VOLUME_LIMITS:
        raise ValueError(
            f"❌ Unknown plan: '{plan}'. "
            f"Valid options: {', '.join(VOLUME_LIMITS.keys())}"
        )
    min_v, max_v = VOLUME_LIMITS[plan]
    if volume_gb < min_v or volume_gb > max_v:
        raise ValueError(
            f"❌ Invalid volume for '{plan}'. "
            f"Allowed range: {min_v} – {max_v} GB (got {volume_gb} GB)"
        )


# =========================================================
# BLOCK STORAGE — IAM TOKEN
# =========================================================
def get_iam_token():
    api_key = os.getenv("IBM_CLOUD_API_KEY")
    if not api_key:
        raise Exception(
            "IBM_CLOUD_API_KEY not set. "
            "Add it to your .env file or environment variables."
        )
    response = requests.post(
        IBM_IAM_URL,
        data={
            "grant_type": "urn:ibm:params:oauth:grant-type:apikey",
            "apikey": api_key
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=20
    )
    data = response.json()
    if "access_token" not in data:
        raise Exception(f"IAM token error: {data}")
    return data["access_token"]


# =========================================================
# BLOCK STORAGE — COST FETCH
# =========================================================
def get_block_storage_cost(region, plan_name, volume_gb, country="USA", currency="USD"):
    # Validate against UI limits before hitting the API
    validate_volume(plan_name, volume_gb)

    query = """
    query getVolumeCostFromStorageProvisionPage($volumeCostInput: CalculateVolumeCostInput!) {
      blockVolumeResourceCost(input: $volumeCostInput) {
        totalCost
        hourlyCost
        country
        currency
      }
    }
    """

    variables = {
        "volumeCostInput": {
            "planName":  plan_name,
            "regionId":  region,
            "country":   country,
            "currency":  currency,
            "measures": [
                {"measure": "VOLUME", "quantity": str(volume_gb)}
            ]
        }
    }

    token = get_iam_token()

    response = requests.post(
        IBM_GRAPHQL_URL,
        json={"query": query, "variables": variables},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        },
        timeout=20
    )

    data = response.json()
    if "errors" in data:
        raise Exception(f"GraphQL error: {data['errors']}")

    return data["data"]["blockVolumeResourceCost"]


# =========================================================
# PRINT STORAGE + GRAND TOTAL SUMMARY
# =========================================================
def print_storage_and_grand_total(storage_result, bm_monthly):
    storage_monthly = float(storage_result["totalCost"])
    storage_hourly  = float(storage_result["hourlyCost"])
    currency        = storage_result.get("currency", "USD")

    grand_total = bm_monthly + storage_monthly

    print("\n📦 BLOCK STORAGE COST")
    print("----------------------")
    print(f"💰 Total Cost : {storage_monthly:.2f} {currency}")
    print(f"⚡ Hourly Cost: {storage_hourly}")
    print("=" * 57)
    print(f"  Final cost totally with storage ==>")
    print(f"  ${bm_monthly:.2f} + ${storage_monthly:.2f} = ${grand_total:.2f}")
    print("=" * 57)


# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":

    print("\n🖥️  IBM Bare Metal Selector  (UI-Matching Cost)\n")

    # ── Collect ALL inputs first ───────────────────────────
    region     = input("Region                      : ").strip()
    vcpu_range = parse_int_input(input("vCPU  (e.g. 48 or 16-24)    : "))
    ram_range  = parse_int_input(input("RAM   (e.g. 256 or 128-256) : "))
    sap_prof   = input("SAP profile?  (y/n)         : ").strip().lower() == "y"
    sap_os     = input("SAP OS image? (y/n)         : ").strip().lower() == "y"
    os_key     = normalize_os(input("OS                          : "))
    arch       = normalize_arch(input("Arch (amd64/s390x) [amd64]  : ") or "amd64")
    debug      = input("Show raw metrics? (y/n)     : ").strip().lower() == "y"

    # ── Block Storage inputs (collected upfront) ──────────
    print("\n" + "=" * 57)
    print("💾  BLOCK STORAGE")
    print("=" * 57)
    print("  Plans: general-purpose / 5iops-tier / 10iops-tier / custom")

    storage_plan   = None
    storage_volume = None
    while True:
        try:
            storage_plan   = input("Storage plan                : ").strip()
            storage_volume = int(input("Volume (GB)                 : ").strip())
            validate_volume(storage_plan, storage_volume)   # fail-fast before any API call
            break
        except ValueError as ve:
            print(ve)
            retry = input("  Try again? (y/n)          : ").strip().lower()
            if retry != "y":
                print("  ⚠️  Skipping storage cost.")
                storage_plan   = None
                storage_volume = None
                break

    print(f"\n  os_key={os_key}  arch={arch}  sap_profile={sap_prof}  sap_os={sap_os}\n")

    # ── Bare Metal ────────────────────────────────────────
    profiles = fetch_profiles(region)
    images   = fetch_images(region)

    if not profiles:
        print("❌ No profiles returned — check region name.")
        exit(1)

    profiles = filter_profiles(profiles, sap_prof)
    images   = filter_images(images, os_key, arch, sap_os)
    if sap_os:
        images = sort_sap_images(images)

    if not images:
        print("⚠️  No matching images found — using os_name='other'")

    os_name = resolve_os_name_for_cost(images[0], sap_os, os_key) if images else "other"

    print(f"  OS token for cost API -> \"{os_name}\"")
    if images:
        display = (images[0].get("operatingSystem") or {}).get("displayName", "")
        print(f"  OS display name       -> \"{display}\"\n")

    selected = select_profiles(profiles, vcpu_range, ram_range)
    if not selected:
        print("❌ No matching profiles found.")
        exit(1)

    best, cost = choose_best(selected, region, os_name, vcpu_range, ram_range, debug=debug)

    print("\n✅ BEST PROFILE\n")
    print(best)

    if cost:
        print_cost_summary(best, cost, os_name, vcpu_range, ram_range)
    else:
        print("⚠️  Could not retrieve cost for selected profile.")

    print(f"\n💿 Matching Images ({len(images)} total, showing top 5):")
    for img in images[:5]:
        print(f"   - {img['name']}")

    # ── Block Storage (inputs already collected above) ────
    storage_result = None
    if storage_plan and storage_volume is not None:
        try:
            storage_result = get_block_storage_cost(region, storage_plan, storage_volume)
        except Exception as e:
            print(f"  ❌ Storage cost error: {e}")

    # ── Grand Total ───────────────────────────────────────
    if storage_result and cost:
        print_storage_and_grand_total(storage_result, cost["total_monthly"])
    elif cost:
        print(f"\n  Bare metal monthly total: ${cost['total_monthly']:.2f}")
        print("  (Storage cost unavailable — grand total not shown)")