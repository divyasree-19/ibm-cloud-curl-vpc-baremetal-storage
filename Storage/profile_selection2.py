import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL = "https://iam.cloud.ibm.com/identity/token"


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

    return data["data"]["blockVolumeResourceCost"]


# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":
    region = input("Region (e.g. in-mum): ")
    plan = input("Plan (general-purpose / 10iops-tier / custom): ")
    volume = input("Volume (GB): ")
   

    result = get_block_storage_cost(
        region,
        plan,
        int(volume),
      
    )

    print("\n📦 BLOCK STORAGE COST")
    print("----------------------")
    print("💰 Total Cost :", result["totalCost"], result["currency"])
    print("⚡ Hourly Cost:", result["hourlyCost"])
    print("🌍 Country    :", result["country"])