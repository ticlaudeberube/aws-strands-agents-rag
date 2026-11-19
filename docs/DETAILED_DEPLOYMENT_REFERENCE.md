# Detailed AWS deployment reference

This document holds the evidence behind the AWS (cloud) architecture: observed resources, the
detailed diagram, and what is still unconfirmed. For the high-level design, see
[ARCHITECTURE.md](ARCHITECTURE.md). For deploy steps, see [DEPLOYMENT.md](DEPLOYMENT.md).

## Detailed diagram

For implementation and deployment evidence only, the [detailed Graphviz source](assets/aws-architecture/strands-rag-aws-architecture-detailed.dot), [detailed SVG](assets/aws-architecture/strands-rag-aws-architecture-detailed.svg), and [detailed PNG](assets/aws-architecture/strands-rag-aws-architecture-detailed.png) preserve the earlier resource-level view. The detailed artifacts are reference material, not the primary presentation diagram.

## Observed resources

The detailed reference distinguishes observed deployed resources from local-only components and from Terraform-intended or unconfirmed relationships. The deployed inventory is the stack in `us-east-1`, inspected read-only through the connected AWS MCP server. Repository evidence comes from the Terraform modules and the shared graph implementation. The detailed reference does not claim that the logical `rag-kb` or `rag-cache` indexes contain data.

The deployed cloud path is Browser → CloudFront and private S3 frontend → Cognito managed login → regional API Gateway REST API → chat Lambda → shared topic/security/RAG graph → Bedrock, OpenSearch Serverless, Redis, DynamoDB, Secrets Manager, and observability. S3 `documents/` object creation invokes the indexing Lambda. The deployed cache-prime Lambda is shown as an operator-only path. AgentCore, a diagnostic or repair Lambda, SNS alarm actions, NAT, and an internet gateway are not shown as deployed components because the inspection did not find them.

The live inspection left one relationship unresolved. The AOSS network policy returned `AllowFromPublic=true` and a source VPC endpoint that differs from the active managed endpoint, so the detailed reference does not label AOSS access as confirmed private-only. The `strands-rag-dev-waf` Web ACL is confirmed on the API Gateway `default` stage; CloudFront has no WebACL ID, so WAF is not associated with CloudFront.

The REST API's `/health` route is a public mock integration and does not invoke Lambda. The observed `default` stage also exposes Cognito-authorized `/chat`, `GET /cache/questions` (both proxying to the chat Lambda), and CORS `OPTIONS` routes. CloudFront distribution `E396PGKL9XA204` reads the private S3 bucket through SigV4 Origin Access Control for the `frontend/` prefix; S3 object creation under `documents/` invokes the indexing Lambda. Lambda traffic to Bedrock, OpenSearch Serverless, Secrets Manager, S3, and DynamoDB uses the observed VPC endpoints. Redis is reached inside the VPC. The detailed reference leaves AOSS private-only access explicitly unconfirmed because live state does not match the Terraform-intended relationship. It shows the confirmed API Gateway `default` stage WAF association separately from CloudFront, which has no WebACL association.

The dev-only cache-prime Lambda is shown as an operator-only path and is not connected to API Gateway. The source package also contains an `agentcore_handler`, but AgentCore is not deployed; Terraform deploys Lambda directly. The frontend has no username/password form: an unauthenticated browser session redirects to Cognito managed login and returns to the registered frontend callback. Sign-up is invite-only. See [AUTHENTICATION.md](AUTHENTICATION.md) for the sign-in flow, user management, and token handling. Local development bypasses AWS authentication.

The synchronous cloud chat path records sanitized numeric timings for validation,
DynamoDB history and persistence, graph/RAG routing, and the available Bedrock,
Guardrail, Redis, and OpenSearch calls. Session persistence uses bounded
DynamoDB connect/read timeouts and total attempts. The handler checks Lambda's
remaining time before starting a write and fails open when the reserve is too
small or a write times out, preserving the computed response. CloudWatch
receives stage duration and stage-error metrics through EMF logging; direct
CloudWatch metric API publishing stays off the request critical path. Logs
contain no question text, answers, retrieved text, tokens, cookies, credentials,
or authorization values. The REST API Gateway integration limit is 29,000 ms,
independent of the Lambda timeout, so this persistence guard does not remove the
API Gateway synchronous ceiling. The browser contract remains synchronous while
normal cloud p95/p99 measurements are collected. A 202/status-polling queue is a
separately approved future migration, not an automatic timeout fix. Existing
evidence is deployment history and local validation unless a qualified
CloudWatch/X-Ray measurement says otherwise.


Both AWS Lambda functions use active X-Ray tracing, which does not depend on
ADOT. The Terraform `enable_otel` setting separately controls the chat Lambda's
`AWS_LAMBDA_EXEC_WRAPPER` variable. The wrapper may be enabled only after a
compatible ADOT Lambda layer is attached and verified to provide
`/opt/otel-instrument`; adding `aws-opentelemetry-distro` to the ZIP does not
create that `/opt` path. The dev stage sets `enable_otel = false` because the
deployed dev functions have no such layer. The chat and indexing functions
therefore start without the wrapper in dev while both retain X-Ray Active
tracing. Staging and production keep the existing default of `true` and need
the compatible layer before deployment.
