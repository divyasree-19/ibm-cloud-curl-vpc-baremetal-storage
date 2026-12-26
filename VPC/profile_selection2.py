import requests
from collections import defaultdict, Counter

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"

def fetch_profiles(region_id, bss_account, account_context):
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      flavors(filter: $filter) {
        nodes {
          id
          name
          memorySize
          numberOfVirtualCPUs
          family
          generation
          userInterfaceCategories
          availableZones {
            name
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

    params = {
        "bss_account": "",
        "account_context": "",
        "country": "IND"
    }

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Referer": "https://cloud.ibm.com/"
    }

    response = requests.post(
        IBM_GRAPHQL_URL,
        params=params,
        json=payload,
        headers=headers
    )

    if response.status_code != 200:
        print("❌ Request failed:", response.status_code, response.text)
        return []

    try:
        return response.json()["data"]["flavors"]["nodes"]
    except Exception as e:
        print("❌ Parse error:", e)
        return []


# -------------------------------------------------------
# Map raw family names → UI display category
# (matches IBM Cloud UI groupings from your screenshot)
# -------------------------------------------------------
FAMILY_TO_UI_CATEGORY = {
    # Flex
    "flex-balanced":        "Flex",
    "flex-compute":         "Flex",
    "flex-memory":          "Flex",
    "flex-nano":            "Flex",

    # Balanced
    "balanced":             "Balanced",

    # Compute
    "compute":              "Compute",

    # Memory
    "memory":               "Memory",

    # GPU & Accelerated
    "gpu-a100p":            "GPU & Accelerated",
    "gpu-gaudi3":           "GPU & Accelerated",
    "gpu-h100":             "GPU & Accelerated",
    "gpu-h200":             "GPU & Accelerated",
    "gpu-l4":               "GPU & Accelerated",
    "gpu-l40s":             "GPU & Accelerated",
    "gpu-v100":             "GPU & Accelerated",

    # Storage Optimized
    "storage-optimized":    "Storage Optimized",

    # Ultra High Memory
    "high-memory":          "Ultra High Memory",
    "very-high-memory":     "Ultra High Memory",
}

def categorize_profiles(profiles):
    """Group profiles by UI category and identify uncategorized ones."""
    grouped   = defaultdict(list)
    excluded  = []   # z-series / hidden profiles

    for p in profiles:
        family = p.get("family", "")
        pid    = p.get("id", "")

        # Z-series profiles (bz2, cz2, mz2) — hidden in standard UI
        if any(pid.startswith(prefix) for prefix in ("bz", "cz", "mz")):
            excluded.append(p)
            continue

        category = FAMILY_TO_UI_CATEGORY.get(family, "Other / Unknown")
        grouped[category].append(p)

    return grouped, excluded


def print_summary(grouped, excluded, total):
    """Print a clean category summary matching the UI layout."""

    # UI display order
    UI_ORDER = [
        "Flex",
        "Balanced",
        "Compute",
        "Memory",
        "GPU & Accelerated",
        "Storage Optimized",
        "Ultra High Memory",
    ]

    print("\n" + "=" * 55)
    print(f"{'CATEGORY':<30} {'COUNT':>6}   PROFILES")
    print("=" * 55)

    ui_total = 0
    for category in UI_ORDER:
        profiles_in_cat = grouped.get(category, [])
        count = len(profiles_in_cat)
        ui_total += count

        # Show profile IDs summarized (families inside)
        family_counts = Counter(p["family"] for p in profiles_in_cat)
        family_str = ", ".join(f"{fam}({cnt})" for fam, cnt in sorted(family_counts.items()))

        print(f"  {category:<28} {count:>5}   {family_str}")

    # Show any unknown families
    if grouped.get("Other / Unknown"):
        others = grouped["Other / Unknown"]
        print(f"\n  ⚠️  Other / Unknown            {len(others):>5}")
        for p in others:
            print(f"       {p['id']} | family: {p['family']}")

    print("-" * 55)
    print(f"  {'UI Total':<28} {ui_total:>5}")
    print(f"  {'Z-series (hidden in UI)':<28} {len(excluded):>5}")
    print(f"  {'API Grand Total':<28} {total:>5}")
    print("=" * 55)

    if excluded:
        print("\n🔒 Z-series profiles (not shown in standard UI):")
        for p in excluded:
            print(f"   {p['id']:<30} | family: {p['family']}")


# -----------------------------
# Example usage
# -----------------------------
if __name__ == "__main__":
    region         = "us-east"
    bss_account    = "b75a64ab8dd94659a6d40eefc1229198"
    account_context = "a:b75a64ab8dd94659a6d40eefc1229198"

    all_profiles = fetch_profiles(region, bss_account, account_context)
    print(f"\n📦 Total profiles fetched from API: {len(all_profiles)}")

    grouped, excluded = categorize_profiles(all_profiles)
    print_summary(grouped, excluded, total=len(all_profiles))