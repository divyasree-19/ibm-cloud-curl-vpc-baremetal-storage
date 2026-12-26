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

    response = requests.post(
        IBM_GRAPHQL_URL,
        params=params,
        json=payload,
        headers=headers
    )

    if response.status_code != 200:
        print("❌ Request failed:", response.status_code, response.text)
        return []

    data = response.json()

    # extract flavors safely
    try:
        return data["data"]["flavors"]["nodes"]
    except Exception as e:
        print("❌ Parse error:", e)
        print(data)
        return []


# -----------------------------
# Example usage
# -----------------------------
if __name__ == "__main__":
    region = "us-east"

    # you must get these from IBM session/network tab
    bss_account = "b75a64ab8dd94659a6d40eefc1229198"
    account_context = "a:b75a64ab8dd94659a6d40eefc1229198"

    profiles = fetch_profiles(region, bss_account, account_context)

    print(f"\n✅ Total profiles in {region}: {len(profiles)}\n")

    for p in profiles:  # print first 10
        print(
            p["id"],
            "| vCPU:", p["numberOfVirtualCPUs"],
            "| RAM:", p["memorySize"],
            "| Family:", p["family"]
        )