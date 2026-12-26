import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL = "https://iam.cloud.ibm.com/identity/token"

# -----------------------------
# GET IAM TOKEN AUTOMATICALLY
# -----------------------------
def get_iam_token():
    api_key = os.getenv("IBM_CLOUD_API_KEY")

    if not api_key:
        raise Exception("❌ IBM_API_KEY not found in .env file")

    payload = {
        "grant_type": "urn:ibm:params:oauth:grant-type:apikey",
        "apikey": api_key
    }

    response = requests.post(
        IBM_IAM_URL,
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"}
    )

    data = response.json()

    if "access_token" not in data:
        raise Exception(f"❌ Token error: {data}")

    return data["access_token"]

# -----------------------------
# HEADERS
# -----------------------------
def get_headers(token):
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }

# -----------------------------
# AUTO FIX INPUTS
# -----------------------------
def normalize_inputs(vcpu, memory, storage, image):
    # Fix storage issue
    if storage <= 0:
        storage = 100

    # Auto image mapping (basic smart fix)
    image_map = {
        "sap": "is.image.rhelsaphana2",
        "rhel": "is.image.rhel8",
        "ubuntu": "is.image.ubuntu22"
    }

    for key in image_map:
        if key in image.lower():
            image = image_map[key]
            break

    return vcpu, memory, storage, image

# -----------------------------
# BUILD PAYLOAD
# -----------------------------
def build_cost_payload(region_id, plan_name, vcpu, memory, image, storage, country="USA", currency="USD"):
    query = """
    query getVSICost($vsCostInput: CalculateVirtualServerCostInput!) {
      virtualServerResourceCost(input: $vsCostInput) {
        totalCost
        hourlyCost
        currency
        country
        measures {
          measure
          quantity
        }
        metrics {
          name
          subCost
          measureKey
        }
      }
    }
    """

    variables = {
        "vsCostInput": {
            "regionId": region_id,
            "planName": plan_name,
            "country": country,
            "currency": currency,
            "planPerProfile": True,
            "measures": [
                {"measure": "MEMORY", "quantity": memory},
                {"measure": "VCPU", "quantity": vcpu},
                {"measure": "IMAGE", "quantity": image},
                {"measure": "IS_STORAGE", "quantity": storage},
                {"measure": "INSTANCE_MULTI_TENANT", "quantity": 1}
            ]
        }
    }

    return {"query": query, "variables": variables}

# -----------------------------
# FETCH COST
# -----------------------------
def get_vsi_cost(token, payload):
    response = requests.post(
        IBM_GRAPHQL_URL,
        json=payload,
        headers=get_headers(token)
    )

    data = response.json()

    if "errors" in data:
        print("\n❌ IBM Error:")
        print(data["errors"])
        return None

    return data["data"]["virtualServerResourceCost"]

# -----------------------------
# MAIN
# -----------------------------
if __name__ == "__main__":
    print("\n🌍 IBM VSI Cost Calculator (AUTO TOKEN VERSION)\n")

    # AUTO TOKEN (NO PASTE REQUIRED)
    iam_token = get_iam_token()
    print("✅ IAM Token generated automatically")

    region = input("Region (e.g. us-south): ").strip()
    plan = input("Plan name (e.g. cx3d-24x60): ").strip()

    vcpu = int(input("vCPU: "))
    memory = int(input("RAM (GB): "))
    storage = int(input("Storage (GB): "))
    image = input("OS Image (sap/rhel/ubuntu or full id): ").strip()

    # FIX INPUTS
    vcpu, memory, storage, image = normalize_inputs(vcpu, memory, storage, image)

    payload = build_cost_payload(
        region_id=region,
        plan_name=plan,
        vcpu=vcpu,
        memory=memory,
        image=image,
        storage=storage
    )

    result = get_vsi_cost(iam_token, payload)

    if result:
        print("\n💰 COST DETAILS")
        print("---------------------")
        print("Hourly Cost :", result["hourlyCost"],"Total Cost  :", result["totalCost"],"Currency    :", result["currency"])
    