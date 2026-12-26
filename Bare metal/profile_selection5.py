import requests

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"


# =========================================================
# FETCH PROFILES
# =========================================================
def fetch_bare_metal_profiles(region_id):
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      bareMetalProfiles(filter: $filter) {
        nodes {
          id
          name
          memorySize
          numberOfVirtualCPUs
          family
          certifications
          workloads {
            className
            subclasses {
              subclassName
            }
          }
        }
      }
    }
    """

    payload = {
        "operationName": "provisionVSFetchSizeData",
        "query": query,
        "variables": {"filter": {"regionID": region_id}}
    }

    try:
        res = requests.post(IBM_GRAPHQL_URL, json=payload, timeout=30)
        data = res.json()
        return data.get("data", {}).get("bareMetalProfiles", {}).get("nodes", [])
    except Exception as e:
        print("❌ Fetch error:", e)
        return []


# =========================================================
# FETCH PRICE (may fail → handled)
# =========================================================
def fetch_price(profile_id, region):
    query = """
    query getPrices($region: String!) {
      bareMetalServerPrices(region: $region) {
        profileName
        hourlyPrice
      }
    }
    """

    try:
        res = requests.post(
            IBM_GRAPHQL_URL,
            json={"query": query, "variables": {"region": region}},
            timeout=20
        )
        data = res.json()
        prices = data.get("data", {}).get("bareMetalServerPrices", [])

        for p in prices:
            if p["profileName"] == profile_id:
                return float(p["hourlyPrice"])

    except Exception:
        pass

    return float("inf")  # fallback


# =========================================================
# UTIL
# =========================================================
def extract_values(profiles):
    v = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    r = sorted(set(p["memorySize"] for p in profiles))
    return v, r


def ceiling(val, arr):
    for x in arr:
        if x >= val:
            return x
    return arr[-1]


# =========================================================
# SAP FILTER
# =========================================================
def apply_sap_filter(profiles, sap_required):
    if not sap_required:
        return profiles

    result = []
    for p in profiles:
        certs = p.get("certifications") or []
        workloads = p.get("workloads") or []

        has_sap = any("sap" in str(c).lower() for c in certs) or any(
            "sap" in w.get("className", "").lower()
            for w in workloads
        )

        if has_sap:
            result.append(p)

    return result


# =========================================================
# PREFERENCE (IMPORTANT FIX)
# Prefer bx2 over bx2d when price not available
# =========================================================
def prefer_non_d(profiles):
    pure = []
    for p in profiles:
        name = p["id"]

        # Remove generation suffixes properly
        # bx2, bx2d → same family
        # mx3, mx3d, mx3de → same family

        if "d-metal" in name or "de-metal" in name:
            continue  # skip d / de variants

        pure.append(p)

    return pure if pure else profiles

# =========================================================
# MAIN SELECTION (FIXED)
# =========================================================
def select_profile(profiles, vcpu_input, ram_input, sap_required):

    profiles = apply_sap_filter(profiles, sap_required)

    if not profiles:
        print("❌ No profiles after SAP filter")
        return None

    vcpu_vals, ram_vals = extract_values(profiles)

    vcpu = ceiling(int(vcpu_input), vcpu_vals)
    ram  = ceiling(int(ram_input), ram_vals)

    print(f"\n🎯 Normalized → vCPU={vcpu}, RAM={ram}")

    # 1️⃣ Exact → collect ALL matches
    exact_matches = [
        p for p in profiles
        if p["numberOfVirtualCPUs"] == vcpu and p["memorySize"] == ram
    ]

    if exact_matches:
        print(f"✅ Exact matches found: {len(exact_matches)}")
        return exact_matches

    # 2️⃣ RAM fallback
    print("🔁 Trying RAM fallback...")
    for r in ram_vals:
        if r >= ram:
            matches = [
                p for p in profiles
                if p["numberOfVirtualCPUs"] == vcpu and p["memorySize"] == r
            ]
            if matches:
                print(f"✅ RAM fallback → {vcpu}x{r}")
                return matches

    # 3️⃣ vCPU fallback
    print("🔁 Trying vCPU fallback...")
    for v in vcpu_vals:
        if v >= vcpu:
            for r in ram_vals:
                matches = [
                    p for p in profiles
                    if p["numberOfVirtualCPUs"] == v and p["memorySize"] == r
                ]
                if matches:
                    print(f"✅ vCPU fallback → {v}x{r}")
                    return matches

    return None

# =========================================================
# ranking SELECTION
# =========================================================
def rank_profile(p):
    name = p["id"]

    # Priority:
    # 1 → pure (mx3, bx2)
    # 2 → d (mx3d)
    # 3 → de (mx3de)

    if "de-metal" in name:
        return 3
    if "d-metal" in name:
        return 2
    return 1

# =========================================================
# CHEAPEST SELECTION
# =========================================================
def select_best_profile(profiles, region):

    print("\n🔍 Selecting best profile...\n")

    # Try pricing
    best = None
    min_price = float("inf")

    for p in profiles:
        price = fetch_price(p["id"], region)
        print(f"{p['id']} → {price}/hr")

        if price < min_price:
            min_price = price
            best = p

    # If pricing failed → fallback
    if min_price == float("inf"):
        print("\n⚠️ Pricing unavailable → using intelligent ranking")
        profiles.sort(key=rank_profile)
        return profiles[0]

    print(f"\n🏆 Cheapest: {best['id']} @ {min_price}/hr")
    return best


# =========================================================
# DISPLAY
# =========================================================
def display(p):
    if not p:
        print("❌ No profile found")
        return

    print("\n✅ FINAL RESULT\n")
    print(f"ID   : {p['id']}")
    print(f"vCPU : {p['numberOfVirtualCPUs']}")
    print(f"RAM  : {p['memorySize']}")
    print(f"Family: {p.get('family')}")


# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":

    print("\n🖥️ IBM Bare Metal Smart Selector\n")

    region = input("Region: ").strip()
    vcpu   = input("vCPU: ").strip()
    ram    = input("RAM: ").strip()
    sap    = input("SAP? (y/n): ").strip().lower() == "y"

    profiles = fetch_bare_metal_profiles(region)

    print(f"\n📦 Profiles fetched: {len(profiles)}")

    selected = select_profile(profiles, vcpu, ram, sap)

    if not selected:
        print("❌ No match found")
        exit()

    best = select_best_profile(selected, region)

    display(best)