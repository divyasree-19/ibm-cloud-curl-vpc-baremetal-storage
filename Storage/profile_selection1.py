import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"


# =========================================================
# IAM TOKEN
# =========================================================
def get_iam_token():
    api_key = os.getenv("IBM_CLOUD_API_KEY")

    response = requests.post(
        IBM_IAM_URL,
        data={
            "grant_type": "urn:ibm:params:oauth:grant-type:apikey",
            "apikey": api_key
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"}
    )

    return response.json()["access_token"]


# =========================================================
# FETCH IOPS PROFILES (BLOCK STORAGE)
# =========================================================
def fetch_iops_profiles(region):
    query = """
    query getIOPSProfile($regionID: String) {
      iopsProfiles(regionID: $regionID) {
        name
        family
        isCustomProfile
        storageGeneration
        unattachedCapacityUpdate
        unattachedIopsUpdate
        bootVolumeCapacityLimits {
          min
          max
        }
      }
    }
    """

    variables = {
        "regionID": region
    }

    token = get_iam_token()

    response = requests.post(
        IBM_GRAPHQL_URL,
        json={"query": query, "variables": variables},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
    )

    data = response.json()
    return data["data"]["iopsProfiles"]


# =========================================================
# DISPLAY PROFILES
# =========================================================
def display_profiles(profiles):
    print("\n📦 Available Block Storage IOPS Profiles:\n")

    for p in profiles:
        print(f"🔹 Name        : {p['name']}")
        print(f"   Family      : {p['family']}")
        print(f"   Custom      : {p['isCustomProfile']}")
        print(f"   Generation  : {p['storageGeneration']}")
        
        limits = p.get("bootVolumeCapacityLimits", {})
        print(f"   Capacity    : {limits.get('min')} GB → {limits.get('max')} GB")
        print("-" * 40)


# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":
    region = input("Enter region (e.g. in-mum): ")

    profiles = fetch_iops_profiles(region)
    display_profiles(profiles)