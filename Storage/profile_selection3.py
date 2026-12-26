import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL = "https://iam.cloud.ibm.com/identity/token"


# =========================================================
# IBM UI STORAGE LIMITS (CRITICAL FIX)
# =========================================================
VOLUME_LIMITS = {
    "general-purpose": (10, 4800),
    "5iops-tier": (5, 4800),
    "10iops-tier": (10, 4800),
    "custom": (100, 48000)
}


# =========================================================
# VALIDATION (UI MATCHING LOGIC)
# =========================================================
def validate_volume(plan, volume_gb):
    if plan not in VOLUME_LIMITS:
        raise ValueError(f"❌ Unknown plan: {plan}")

    min_v, max_v = VOLUME_LIMITS[plan]

    if volume_gb < min_v or volume_gb > max_v:
        raise ValueError(
            f"❌ Invalid volume for '{plan}'. Allowed range: {min_v} - {max_v} GB"
        )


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

    data = response.json()

    if "access_token" not in data:
        raise Exception(f"Token error: {data}")

    return data["access_token"]


# =========================================================
# BLOCK STORAGE COST CALCULATION
# =========================================================
def get_block_storage_cost(region, plan_name, volume_gb, country="USA", currency="USD"):

    # ✅ UI validation BEFORE API call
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
            "planName": plan_name,
            "regionId": region,
            "country": country,
            "currency": currency,
            "measures": [
                {
                    "measure": "VOLUME",
                    "quantity": str(volume_gb)
                }
            ]
        }
    }

    token = get_iam_token()

    response = requests.post(
        IBM_GRAPHQL_URL,
        json={
            "query": query,
            "variables": variables
        },
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
    )

    data = response.json()

    if "errors" in data:
        raise Exception(f"GraphQL Error: {data['errors']}")

    return data["data"]["blockVolumeResourceCost"]


# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":
    try:
        print("\n🌍 IBM BLOCK STORAGE COST ENGINE (UI MATCH MODE)\n")

        region = input("Region (e.g. in-mum): ").strip()
        plan = input("Plan (general-purpose / 5iops-tier / 10iops-tier / custom): ").strip()
        volume = int(input("Volume (GB): ").strip())

        result = get_block_storage_cost(region, plan, volume)

        print("\n📦 BLOCK STORAGE COST")
        print("----------------------")
        print(f"💰 Total Cost : {result['totalCost']} {result['currency']}")
        print(f"⚡ Hourly Cost: {result['hourlyCost']}")
        print(f"🌍 Country    : {result['country']}")

    except ValueError as ve:
        print("\n🚨 VALIDATION ERROR")
        print(ve)

    except Exception as e:
        print("\n❌ ERROR OCCURRED")
        print(e)