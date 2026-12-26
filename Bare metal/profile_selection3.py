'''price fetching '''
import requests
import json

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"


def fetch_bare_metal_cost(
    region_id,
    plan_name,
    country="USA",
    currency="USD",
    number_of_cores=48,
    number_of_sockets=2,
    image="ibm-redhat-9-6-amd64-sap-applications-4",
    bandwidth=100000
):
    query = """
    query getBMCost($bmCostInput: CalculateBareMetalCostInput!) {
      bareMetalResourceCost(input: $bmCostInput) {
        totalCost
        hourlyCost
        country
        currency
        measures {
          measure
          quantity
          __typename
        }
        metrics {
          name
          subCost
          hourlyCost
          monthlyLicenseCost
          measureKey
          __typename
        }
        __typename
      }
    }
    """

    payload = {
        "operationName": "getBMCost",
        "query": query,
        "variables": {
            "bmCostInput": {
                "regionId": region_id,
                "planName": plan_name,
                "measures": [
                    {"measure": "BARE_METAL_INSTANCE", "quantity": 1},
                    {"measure": "NumberOfCores", "quantity": number_of_cores},
                    {"measure": "NumberOfSockets", "quantity": number_of_sockets},
                    {"measure": "IMAGE", "quantity": image},
                    {"measure": "Bandwidth", "quantity": bandwidth}
                ],
                "country": country,
                "currency": currency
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
            print(response.text)
            return None

        data = response.json()

        return (
            data.get("data", {})
                .get("bareMetalResourceCost", {})
        )

    except requests.exceptions.RequestException as e:
        print("❌ Network error:", e)
        return None

    except Exception as e:
        print("❌ Unexpected error:", e)
        return None


def display_cost_breakdown(cost_data, plan_name, region_id):
    if not cost_data:
        print("⚠️ No cost data returned.")
        return

    print(f"\n📊 Cost Breakdown for: {plan_name} in {region_id}")
    print(f"   Country : {cost_data.get('country')}")
    print(f"   Currency: {cost_data.get('currency')}")
    print(f"   Hourly  : {cost_data.get('hourlyCost'):.6f}")
    print(f"   Monthly : {cost_data.get('totalCost'):.2f}")

    metrics = cost_data.get("metrics", [])
    if metrics:
        print("\n   📌 Metric Breakdown:")
        for m in metrics:
            print(
                f"     - {m.get('name'):<35} "
                f"SubCost: {m.get('subCost', 0):>10.4f}  "
                f"Hourly: {m.get('hourlyCost', 0):>10.6f}"
            )


# -----------------------------
# Example usage
# -----------------------------
if __name__ == "__main__":

    print("\n🖥️  IBM Bare Metal Cost Fetcher\n")

    region = input("Enter region (e.g., eu-de, us-south, eu-gb): ").strip()
    if not region:
        print("❌ Region cannot be empty")
        exit()

    plan = input("Enter plan name (e.g., bx2-metal-96x384): ").strip()
    if not plan:
        print("❌ Plan name cannot be empty")
        exit()

    country  = input("Enter country code [default: USA]: ").strip() or "USA"
    currency = input("Enter currency [default: USD]: ").strip() or "USD"

    cost_data = fetch_bare_metal_cost(
        region_id=region,
        plan_name=plan,
        country=country,
        currency=currency
    )

    display_cost_breakdown(cost_data, plan, region)