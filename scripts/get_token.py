#!/usr/bin/env python3
"""Print an ID token for a (persistent) dev test user, to feed the k6 load test.

    export ORDERFLOW_TEST_PASSWORD='<choose a strong password>'      # never commit this
    TOKEN=$(python scripts/get_token.py --region <r> --user-pool-id <id> --client-id <test client id>)
    API_URL=<api url> TOKEN=$TOKEN k6 run loadtest/k6-orders.js

The user is created on first use. Tokens last 60 minutes. Dev environment only (it needs the test
app client, which prod never has).
"""

import argparse
import contextlib
import os
import sys

import boto3


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--region", required=True)
    parser.add_argument("--user-pool-id", required=True)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--username", default="loadtest@example.com")
    args = parser.parse_args()

    password = os.environ.get("ORDERFLOW_TEST_PASSWORD")
    if not password:
        print("Set ORDERFLOW_TEST_PASSWORD first (see --help).", file=sys.stderr)
        return 1

    cognito = boto3.client("cognito-idp", region_name=args.region)
    with contextlib.suppress(cognito.exceptions.UsernameExistsException):
        cognito.admin_create_user(
            UserPoolId=args.user_pool_id, Username=args.username, MessageAction="SUPPRESS",
            UserAttributes=[{"Name": "email", "Value": args.username}, {"Name": "email_verified", "Value": "true"}],
        )
    cognito.admin_set_user_password(
        UserPoolId=args.user_pool_id, Username=args.username, Password=password, Permanent=True
    )
    result = cognito.initiate_auth(
        ClientId=args.client_id,
        AuthFlow="USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": args.username, "PASSWORD": password},
    )
    print(result["AuthenticationResult"]["IdToken"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
