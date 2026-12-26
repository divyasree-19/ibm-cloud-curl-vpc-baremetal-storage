'''
🔥 profile fetching based om the input but see it provides 2 profiles not cost-based selection) 
'''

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
          numberOfCores
          numberOfSockets
          bandwidth
          family
          generation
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
        "variables": {
            "filter": {
                "regionID": region_id
            }
        }
    }

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Referer": "https://cloud.ibm.com/"
    }

    try:
        response = requests.post(
            IBM_GRAPHQL_URL,
            json=payload,
            headers=headers,
            timeout=30
        )

        if response.status_code != 200:
            print("❌ Request failed:", response.status_code)
            return []

        data = response.json()

        return (
            data.get("data", {})
                .get("bareMetalProfiles", {})
                .get("nodes", [])
        )

    except Exception as e:
        print("❌ Error:", e)
        return []


# =========================================================
# UTIL FUNCTIONS
# =========================================================
def extract_available_values(profiles):
    vcpus = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    rams  = sorted(set(p["memorySize"] for p in profiles))
    return vcpus, rams


def next_available(value, options):
    for opt in options:
        if opt >= value:
            return opt
    return None


def apply_sap_filter(profiles, sap_required):
    if not sap_required:
        return profiles

    filtered = []
    for p in profiles:
        certs = p.get("certifications", [])
        workloads = p.get("workloads", [])

        if any("sap" in str(c).lower() for c in certs) or \
           any("sap" in w.get("className", "").lower() for w in workloads):
            filtered.append(p)

    return filtered


def filter_profiles(profiles, vcpu_min, vcpu_max, ram_min, ram_max):
    return [
        p for p in profiles
        if vcpu_min <= p["numberOfVirtualCPUs"] <= vcpu_max
        and ram_min <= p["memorySize"] <= ram_max
    ]


# =========================================================
# MAIN SELECTION ENGINE
# =========================================================
def select_profile(profiles, vcpu_input, ram_input, sap_required):

    # Apply SAP filter
    profiles = apply_sap_filter(profiles, sap_required)

    if not profiles:
        print("❌ No profiles after SAP filter")
        return []

    vcpu_options, ram_options = extract_available_values(profiles)

    # Parse inputs
    if "-" in vcpu_input:
        vcpu_min, vcpu_max = map(int, vcpu_input.split("-"))
    else:
        vcpu_min = vcpu_max = int(vcpu_input)

    if "-" in ram_input:
        ram_min, ram_max = map(int, ram_input.split("-"))
    else:
        ram_min = ram_max = int(ram_input)

    # Adjust to next available values
    vcpu_min = next_available(vcpu_min, vcpu_options)
    vcpu_max = next_available(vcpu_max, vcpu_options)
    ram_min  = next_available(ram_min, ram_options)
    ram_max  = next_available(ram_max, ram_options)

    if None in [vcpu_min, vcpu_max, ram_min, ram_max]:
        print("❌ No valid matching base values")
        return []

    print(f"\n🎯 Initial Selection:")
    print(f"vCPU: {vcpu_min} - {vcpu_max}")
    print(f"RAM : {ram_min} - {ram_max}")

    # Try initial filter
    result = filter_profiles(profiles, vcpu_min, vcpu_max, ram_min, ram_max)

    if result:
        return result

    print("\n⚠️ No profiles found → Starting fallback...")

    # -----------------------------------------------------
    # FALLBACK 1 → Increase RAM
    # -----------------------------------------------------
    for r in ram_options:
        if r >= ram_max:
            temp = filter_profiles(profiles, vcpu_min, vcpu_max, ram_min, r)
            if temp:
                print(f"✅ Found by increasing RAM → {r}")
                return temp

    # -----------------------------------------------------
    # FALLBACK 2 → Increase vCPU
    # -----------------------------------------------------
    for v in vcpu_options:
        if v >= vcpu_max:
            temp = filter_profiles(profiles, vcpu_min, v, ram_min, ram_max)
            if temp:
                print(f"✅ Found by increasing vCPU → {v}")
                return temp

    print("❌ No matching profiles found even after fallback")
    return []


# =========================================================
# DISPLAY
# =========================================================
def display_profiles(profiles):
    if not profiles:
        print("❌ No profiles to display")
        return

    print(f"\n✅ FINAL MATCHES: {len(profiles)}\n")
    print(f"{'ID':<25} {'vCPU':>6} {'RAM':>8} {'Family':<10}")

    for p in profiles:
        print(
            f"{p.get('id'):<25} "
            f"{p.get('numberOfVirtualCPUs'):>6} "
            f"{p.get('memorySize'):>8} "
            f"{p.get('family', 'N/A'):<10}"
        )


# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":

    print("\n🖥️ IBM Bare Metal Smart Selector\n")

    region = input("Enter region (e.g. eu-de, us-south): ").strip()
    vcpu_input = input("Enter vCPU (e.g. 24 or 64-96): ").strip()
    ram_input = input("Enter RAM (e.g. 96 or 384-1536): ").strip()

    sap_profile = input("SAP workload for profile? (y/n): ").strip().lower() == "y"

    profiles = fetch_bare_metal_profiles(region)

    print(f"\n📦 Total profiles fetched: {len(profiles)}")

    selected = select_profile(profiles, vcpu_input, ram_input, sap_profile)

    display_profiles(selected)