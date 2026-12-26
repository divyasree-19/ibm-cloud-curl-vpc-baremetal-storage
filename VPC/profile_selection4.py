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
        "bss_account": bss_account,
        "account_context": account_context,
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
FAMILY_TO_UI_CATEGORY = {
    "flex-balanced": "Flex",
    "flex-compute": "Flex",
    "flex-memory": "Flex",
    "flex-nano": "Flex",
    "balanced": "Balanced",
    "compute": "Compute",
    "memory": "Memory",
    "gpu-a100p": "GPU & Accelerated",
    "gpu-gaudi3": "GPU & Accelerated",
    "gpu-h100": "GPU & Accelerated",
    "gpu-h200": "GPU & Accelerated",
    "gpu-l4": "GPU & Accelerated",
    "gpu-l40s": "GPU & Accelerated",
    "gpu-v100": "GPU & Accelerated",
    "storage-optimized": "Storage Optimized",
    "high-memory": "Ultra High Memory",
    "very-high-memory": "Ultra High Memory",
}


def categorize_profiles(profiles):
    grouped = defaultdict(list)
    excluded = []

    for p in profiles:
        family = p.get("family", "")
        pid = p.get("id", "")

        if any(pid.startswith(prefix) for prefix in ("bz", "cz", "mz")):
            excluded.append(p)
            continue

        category = FAMILY_TO_UI_CATEGORY.get(family, "Other / Unknown")
        grouped[category].append(p)

    return grouped, excluded


def print_summary(grouped, excluded, total):

    UI_ORDER = [
        "Flex",
        "Balanced",
        "Compute",
        "Memory",
        "GPU & Accelerated",
        "Storage Optimized",
        "Ultra High Memory",
        "Other / Unknown"
    ]

    print("\n" + "=" * 60)
    print(f"{'CATEGORY':<30} {'COUNT':>6}   DETAILS")
    print("=" * 60)

    ui_total = 0

    for category in UI_ORDER:
        profiles = grouped.get(category, [])
        count = len(profiles)
        ui_total += count

        family_counts = Counter(p.get("family", "unknown") for p in profiles)
        family_str = ", ".join(f"{k}({v})" for k, v in family_counts.items())

        print(f"{category:<30} {count:>6}   {family_str}")

    print("-" * 60)
    print(f"{'UI Total':<30} {ui_total:>6}")
    print(f"{'Z-series Hidden':<30} {len(excluded):>6}")
    print(f"{'API Total':<30} {total:>6}")
    print("=" * 60)

    if excluded:
        print("\n🔒 Hidden Z-series profiles:")
        for p in excluded:
            print(f"{p.get('id')} | family: {p.get('family')}")


# -----------------------------
# 🔥 FULL DYNAMIC ENTRY POINT
# -----------------------------
if __name__ == "__main__":

    print("\n🌍 IBM Dynamic Profile Explorer\n")

    # 1. REGION INPUT
    region = input("Enter region (e.g., us-east, us-south, eu-gb): ").strip()

    if not region:
        print("❌ Region is required")
        exit()

    # 2. OPTIONAL CREDENTIAL INPUT
    print("\n🔐 Enter IBM credentials (or press Enter to use default)\n")

    bss_account = input("bss_account: ").strip()
    account_context = input("account_context: ").strip()

    # fallback (so your script still works if user skips)
    if not bss_account:
        bss_account = "b75a64ab8dd94659a6d40eefc1229198"

    if not account_context:
        account_context = "a:b75a64ab8dd94659a6d40eefc1229198"

    # 3. FETCH
    profiles = fetch_profiles(region, bss_account, account_context)

    print(f"\n📦 Total profiles fetched: {len(profiles)}")

    if not profiles:
        print("⚠️ No data returned")
        exit()

    # 4. PROCESS
    grouped, excluded = categorize_profiles(profiles)

    # 5. DISPLAY
    print_summary(grouped, excluded, total=len(profiles))