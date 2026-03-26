import random
from datetime import datetime, timedelta

CUSTOMERS = ["Alice Johnson", "Bob Smith", "Carol Davis", "Diana Lee", "Eric Wang"]
STATUSES = ["processing", "shipped", "delivered"]
CARRIERS = ["UPS", "FedEx", "USPS", "DHL"]
ITEMS_POOL = [
    {"name": "Wireless Headphones", "price": 79.99},
    {"name": "USB-C Cable", "price": 12.99},
    {"name": "Mechanical Keyboard", "price": 149.99},
    {"name": "Running Shoes", "price": 129.99},
    {"name": "Water Bottle", "price": 24.99},
    {"name": "Laptop Stand", "price": 45.99},
    {"name": "Bluetooth Speaker", "price": 59.99},
    {"name": "Phone Case", "price": 19.99},
    {"name": "Webcam HD", "price": 89.99},
    {"name": "Mouse Pad XL", "price": 14.99},
]


def _generate_random_order(order_id):
    items = random.sample(ITEMS_POOL, k=random.randint(1, 3))
    items = [{"name": i["name"], "qty": random.randint(1, 3), "price": i["price"]} for i in items]
    total = round(sum(i["qty"] * i["price"] for i in items), 2)
    status = random.choice(STATUSES)
    carrier = random.choice(CARRIERS)
    days_offset = -1 if status == "delivered" else random.randint(2, 7)

    return {
        "order_id": order_id,
        "customer_name": random.choice(CUSTOMERS),
        "status": status,
        "items": items,
        "total": total,
        "shipping": {
            "carrier": carrier,
            "tracking": None if status == "processing" else f"TRK{random.randint(100000, 999999)}",
            "estimated_delivery": (datetime.now() + timedelta(days=days_offset)).strftime("%Y-%m-%d"),
        },
    }


def lambda_handler(event, context):
    """AgentCore Gateway target handler for order lookup."""
    # Strip the target name prefix from the tool name (format: TargetName___ToolName)
    delimiter = "___"
    original_tool_name = context.client_context.custom["bedrockAgentCoreToolName"]
    tool_name = original_tool_name[original_tool_name.index(delimiter) + len(delimiter):]

    if tool_name == "lookupOrder":
        order_id = event.get("order_id", "")
        if not order_id:
            return {"error": "order_id is required"}
        return _generate_random_order(order_id)

    return {"error": f"Unknown tool: {tool_name}"}
