#!/usr/bin/env python3
"""Load the product catalog and stock levels into the DynamoDB table.

    python scripts/seed_inventory.py --table orderflow-dev --region <your-region> --if-missing

--if-missing only creates products that do not exist yet, so re-running it (as the deploy pipeline
does) never resets stock that customers have already consumed. Without it, stock is reset.
Credentials come from your normal AWS login (AWS_PROFILE / SSO), never from this repository.
"""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", required=True, help="DynamoDB table name (terraform output table_name)")
    parser.add_argument("--region", help="AWS region (defaults to AWS_REGION / AWS_DEFAULT_REGION)")
    parser.add_argument("--file", default=str(ROOT / "scripts" / "inventory.json"))
    parser.add_argument("--if-missing", action="store_true", help="never overwrite an existing product")
    args = parser.parse_args()

    os.environ["TABLE_NAME"] = args.table
    if args.region:
        os.environ["AWS_DEFAULT_REGION"] = args.region

    from orderflow.common import store  # imported late: it reads TABLE_NAME at call time

    products = json.loads(Path(args.file).read_text(encoding="utf-8"))
    existing = store.get_stock([p["sku"] for p in products]) if args.if_missing else {}

    for product in products:
        if product["sku"] in existing:
            print(f"keep    {product['sku']} (already exists, {existing[product['sku']]['available']} in stock)")
            continue
        store.put_stock(product["sku"], product["name"], product["price"], product["available"])
        print(f"seeded  {product['sku']}: {product['available']} x {product['price'] / 100:.2f}")


if __name__ == "__main__":
    main()
