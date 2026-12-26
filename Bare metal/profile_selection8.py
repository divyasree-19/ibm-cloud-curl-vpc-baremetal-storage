import requests

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"

# =========================================================
# IBM UI IMAGE STRINGS for non-SAP OS cost lookups
# These are the exact strings IBM's UI sends as IMAGE quantity
# for non-SAP images (NOT os.name, NOT displayName)
# =========================================================
IBM_NON_SAP_IMAGE_STRINGS = {
    "ubuntu":  "Ubuntu Linux",
    "rhel":    "Red Hat Enterprise Linux",
    "windows": "Windows Server",
    "sles":    "SUSE Linux Enterprise Server x86",
    "linux":   "other",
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
# ─────────────────────────────────────────────────────────
# SAP OS     → send image.name  (e.g. "ibm-redhat-9-6-amd64-sap-hana-4")
#              IBM resolves this to the correct SAP licence metric
#
# Non-SAP OS → send the IBM UI display string
#              (e.g. "Red Hat Enterprise Linux", "SUSE Linux Enterprise Server x86")
#              Using os.name (e.g. "red-8-amd64") returns $0.00 — wrong!
# =========================================================
def resolve_os_name_for_cost(image, sap_os, os_key):
    if sap_os:
        # SAP path: image.name is the right token
        img_name = image.get("name")
        return img_name or "other"
    else:
        # Non-SAP path: IBM UI sends a human-readable OS family string
        return IBM_NON_SAP_IMAGE_STRINGS.get(os_key, "other")


# =========================================================
# FETCH FULL COST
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
                # OS/licence metric: prefer monthlyLicenseCost → convert to hourly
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
def ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val:
            return x
    return arr[-1]


def normalize_os(os_input):
    os_input = os_input.lower().strip()
    if "ubuntu"  in os_input:                        return "ubuntu"
    if "rhel"    in os_input or "red hat" in os_input: return "rhel"
    if "windows" in os_input:                         return "windows"
    if "suse"    in os_input or "sles" in os_input:   return "sles"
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
def select_profiles(profiles, vcpu, ram):
    v_list = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    r_list = sorted(set(p["memorySize"]          for p in profiles))

    v = ceiling(vcpu, v_list)
    r = ceiling(ram,  r_list)

    print(f"\n🎯 Normalized → vCPU={v}, RAM={r} GB")

    matches = [p for p in profiles if p["numberOfVirtualCPUs"] == v and p["memorySize"] == r]
    if matches:
        return matches

    for rr in r_list:
        if rr >= r:
            matches = [p for p in profiles if p["numberOfVirtualCPUs"] == v and p["memorySize"] == rr]
            if matches:
                print(f"  ⚠️  No exact RAM match — using {rr} GB instead")
                return matches

    return []


def infer_cores(profile):
    return max(1, profile["numberOfVirtualCPUs"] // 2)


# =========================================================
# CHOOSE BEST PROFILE
# =========================================================
def choose_best(profiles, region, os_name, debug=False):
    best           = None
    best_cost      = float("inf")
    best_breakdown = None

    print("\n💰 Server Cost Comparison:\n")

    for p in profiles:
        cores     = infer_cores(p)
        cost_data = fetch_full_cost(p["id"], region, cores, 2, os_name)

        if not cost_data:
            print(f"  {p['id']} → ❌ no cost data")
            continue

        print(f"  {p['id']:<30}  server ${cost_data['server']:.4f}/hr | "
              f"os ${cost_data['os']:.4f}/hr | "
              f"bw ${cost_data['bandwidth']:.4f}/hr | "
              f"total ${cost_data['total_hourly']:.4f}/hr")

        if debug:
            for m in cost_data["metrics_raw"]:
                print(f"    {m['name']:<42}  "
                      f"hourly={str(m['hourlyCost']):<14}  "
                      f"monthlyLic={m['monthlyLicenseCost']}")

        if cost_data["server"] < best_cost:
            best_cost      = cost_data["server"]
            best           = p
            best_breakdown = cost_data

    return best, best_breakdown


# =========================================================
# PRINT COST SUMMARY
# =========================================================
def print_cost_summary(profile, cost, os_name_used):
    total_hourly  = cost['total_hourly']
    total_monthly = cost['total_monthly']

    subtotal = total_hourly * 730
    discount = total_monthly - subtotal   # negative value

    print("\n" + "=" * 57)
    print("💰  COST SUMMARY  (IBM Cloud UI Format)")
    print("=" * 57)
    print(f"  Profile    {profile['id']}")
    print(f"  vCPU       {profile['numberOfVirtualCPUs']}")
    print(f"  RAM        {profile['memorySize']} GB")
    print(f"  OS token   {os_name_used}")
    print("-" * 57)
    print(f"  Virtual server instance   ${cost['server']:.4f}/hr")
    print(f"  Image (OS licence)        ${cost['os']:.4f}/hr")
    print(f"  Bandwidth                 ${cost['bandwidth']:.4f}/hr")
    # ✅ IBM UI STYLE BREAKDOWN
    print("\n" + "=" * 57)
    print(f"\nSubtotal:                 ${subtotal:,.2f} (${total_hourly:.4f}/hr)")
    print(f"Sustained usage discount: -${abs(discount):,.2f}")
    print(f"Total estimated cost: ${total_monthly:,.2f}/mo")
    print("\n" + "=" * 57)

    print(f"  Total hourly              ${total_hourly:.4f}/hr")
    print(f"  Total monthly (~730 hrs)  ${total_monthly:.2f}")
    print(f"  Currency                  {cost['currency']}")
    print("=" * 57)

    

# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":

    print("\n🖥️  IBM Bare Metal Selector  (UI-Matching Cost)\n")

    region   = input("Region             : ").strip()
    vcpu     = int(input("vCPU               : ").strip())
    ram      = int(input("RAM (GB)           : ").strip())
    sap_prof = input("SAP profile?  (y/n): ").strip().lower() == "y"
    sap_os   = input("SAP OS image? (y/n): ").strip().lower() == "y"
    os_key   = normalize_os(input("OS                 : "))
    arch     = normalize_arch(input("Arch (amd64/s390x) [amd64]: ") or "amd64")
    debug    = input("Show raw metrics? (y/n): ").strip().lower() == "y"

    print(f"\n  os_key={os_key}  arch={arch}  sap_profile={sap_prof}  sap_os={sap_os}\n")

    # ── Fetch ─────────────────────────────────────────────
    profiles = fetch_profiles(region)
    images   = fetch_images(region)

    if not profiles:
        print("❌ No profiles returned — check region name.")
        exit(1)

    # ── Filter ────────────────────────────────────────────
    profiles = filter_profiles(profiles, sap_prof)
    images   = filter_images(images, os_key, arch, sap_os)
    if sap_os:
        images = sort_sap_images(images)

    if not images:
        print("⚠️  No matching images found — using os_name='other'")

    # ── Resolve OS token for cost API ─────────────────────
    # SAP OS     → image.name  (e.g. "ibm-redhat-9-6-amd64-sap-hana-4")
    # Non-SAP OS → IBM UI display string (e.g. "Red Hat Enterprise Linux")
    os_name = resolve_os_name_for_cost(images[0], sap_os, os_key) if images else "other"

    print(f"  OS token for cost API → \"{os_name}\"")
    if images:
        display = (images[0].get("operatingSystem") or {}).get("displayName", "")
        print(f"  OS display name       → \"{display}\"\n")

    # ── Select profiles ───────────────────────────────────
    selected = select_profiles(profiles, vcpu, ram)
    if not selected:
        print("❌ No matching profiles found.")
        exit(1)

    # ── Score & pick best ─────────────────────────────────
    best, cost = choose_best(selected, region, os_name, debug=debug)

    # ── Output ────────────────────────────────────────────
    print("\n✅ BEST PROFILE\n")
    print(best)

    if cost:
        print_cost_summary(best, cost, os_name)
    else:
        print("⚠️  Could not retrieve cost for selected profile.")

    print(f"\n💿 Matching Images ({len(images)} total, showing top 5):")
    for img in images[:5]:
        print(f"   - {img['name']}")