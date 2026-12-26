import requests
import json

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
        "variables": {
            "filter": {
                "regionID": region_id
            }
        }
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

    try:
        response = requests.post(
            IBM_GRAPHQL_URL,
            params=params,
            json=payload,
            headers=headers,
            timeout=30
        )

        if response.status_code != 200:
            print("❌ Request failed:", response.status_code)
            print(response.text)
            return []

        data = response.json()

        # safe extraction
        return (
            data.get("data", {})
                .get("flavors", {})
                .get("nodes", [])
        )

    except requests.exceptions.RequestException as e:
        print("❌ Network error:", e)
        return []

    except Exception as e:
        print("❌ Unexpected error:", e)
        return []


# -----------------------------
# Example usage (USER INPUT ADDED)
# -----------------------------
if __name__ == "__main__":

    print("\n🌍 IBM Region Profile Fetcher\n")

    region = input("Enter region (e.g., us-east, us-south, eu-gb): ").strip()

    if not region:
        print("❌ Region cannot be empty")
        exit()

    # these must come from IBM session/network tab
    bss_account = "b75a64ab8dd94659a6d40eefc1229198"
    account_context = "a:b75a64ab8dd94659a6d40eefc1229198"

    profiles = fetch_profiles(region, bss_account, account_context)

    print(f"\n✅ Total profiles in {region}: {len(profiles)}\n")

    if not profiles:
        print("⚠️ No profiles found or API returned empty data")
        exit()

    for p in profiles:
        print(
            f"{p.get('id')} | "
            f"vCPU: {p.get('numberOfVirtualCPUs')} | "
            f"RAM: {p.get('memorySize')} | "
            f"Family: {p.get('family')}"
        )