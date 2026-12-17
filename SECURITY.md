# Security

A portfolio project built the way a production service would be.

## Controls
- **Identity**: Cognito with the authorization code flow + PKCE (no client secret in the browser); API Gateway validates the JWT before any code runs; the caller is always the verified `sub` claim, never a value from the request.
- **Authorization**: users can only read their own orders (other users' orders return 404, so ids cannot be probed); pagination tokens are bound to the caller.
- **Least privilege**: one IAM role per function with only the actions and resources it uses; the CI deploy role is scoped per environment and cannot attach managed policies.
- **No long-lived credentials**: GitHub Actions deploys through OIDC, trusted only for this repo and the matching GitHub Environment.
- **Input validation**: strict validation on every request; prices come from the database, never from the client.
- **Web**: strict Content-Security-Policy (no inline script or style), HSTS, no framing, private bucket reachable only through CloudFront.
- **Supply chain**: pinned dependencies, `pip-audit` and Trivy (vulnerabilities and secrets) as pipeline gates, Dependabot.
- **Data**: encryption at rest and in transit by default; payment tokens are simulated and never put on the event bus or in logs.

## Known limitations (documented trade-offs)
- DynamoDB, SQS and SNS use AWS-owned keys rather than customer-managed KMS keys.
- CloudFront uses its default certificate (no custom domain), which limits the minimum TLS version.
- No WAF in front of the API (adds a monthly fixed cost); throttling is the only abuse control.
- The ID token is kept in `sessionStorage`; a backend-for-frontend with an HttpOnly cookie would be stronger.

## Reporting a vulnerability
Open a private security advisory on this repository.
