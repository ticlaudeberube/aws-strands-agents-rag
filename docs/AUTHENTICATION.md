# Authentication

Canonical reference for how users sign in to the deployed app, how API requests
are authorized, and how to add users. AWS (cloud) deployments only. Local
development runs without authentication.

## Overview

| Layer | Component | Responsibility |
|-------|-----------|----------------|
| Identity | Amazon Cognito user pool | Stores users, enforces the password policy, runs hosted sign-in |
| Browser | React app with AWS Amplify | Starts the OAuth flow, holds tokens in memory, refreshes them |
| API | API Gateway regional REST API, Cognito user-pool authorizer | Rejects `POST /chat` without a valid ID token (HTTP 401) |
| Lambda | Chat handler | Runs only for authorized requests; does not re-check the token |

Sign-up is invite-only. Users cannot register themselves.

## Resources

Terraform creates these in `infrastructure/terraform/modules/api/main.tf`:

- **User pool** (`<name_prefix>-users`): email is the username. Passwords need at
  least 12 characters, with upper- and lower-case letters, digits and symbols.
  `admin_create_user_config.allow_admin_create_user_only = true` blocks
  self-registration. Email uses Cognito's default sender (`COGNITO_DEFAULT`).
- **Hosted sign-in domain**: `<name_prefix>-<region>-<account_id>.auth.<region>.amazoncognito.com`.
- **App client** (`<name_prefix>-client`): public client, no secret. Authorization
  code flow with PKCE, scopes `openid` and `email`. Access and ID tokens last 1
  hour, refresh tokens 30 days. Token revocation is enabled.
- **Callback and sign-out URL**: the CloudFront origin (`cors_allow_origin`).
- **Cognito user-pool authorizer** on `POST /chat`: it validates tokens from the
  user pool for the app client. `GET /health` has no authorizer.

Terraform outputs `user_pool_id`, `user_pool_client_id`, and `cognito_domain`.
The frontend build reads them (see [Deployment](DEPLOYMENT.md)).

## Sign-in flow

1. The user opens the CloudFront URL. When auth is enabled and no valid session
   exists, the app redirects directly to Cognito managed login; it does not
   render a separate sign-in button.
2. Amplify redirects the browser to the Cognito hosted sign-in page using the
   authorization code flow with PKCE.
3. The user signs in. Cognito redirects back to the exact CloudFront origin with
   an authorization code, and Amplify exchanges it for tokens. A callback that
   cannot produce a session is shown as an error and is not redirected again.
4. The app keeps the ID token in memory. Amplify keeps the refresh token in
   memory too (`sharedInMemoryStorage`), so nothing is written to local storage.
5. Each API call sends `Authorization: Bearer <ID token>`. Because the REST
   method has no custom authorization scopes, API Gateway's Cognito authorizer
   validates the ID token's signature, issuer, expiry and client ID before
   invoking the Lambda.
6. A signed-in user can use **Logout**. Local development remains
   unauthenticated because the auth branch is disabled there.

### Token handling in the frontend

Implemented in `chatbots/react-chatbot/src/auth/`:

- `authFetch.js` attaches the bearer token. On a `401`, it forces one refresh
  and retries once. If the refresh fails, it redirects to sign-in.
- `cognito.js` configures Amplify and performs the refresh and redirect calls.
- `tokenStore.js` holds the ID token in a module variable.

A page reload clears the in-memory tokens. The next request then starts a new
sign-in. If the Cognito hosted session is still active, the redirect can complete
without a password prompt.

## Auth mode selection

Auth turns on only when all of these hold (`config/api.js`):

- `REACT_APP_API_URL` is set. This selects serverless mode. Without it, the build
  uses the local API and auth stays off, even if the Cognito variables are set.
- `REACT_APP_AUTH_ENABLED=true`, or both `REACT_APP_USER_POOL_ID` and
  `REACT_APP_USER_POOL_CLIENT_ID` are set.

Build-time variables:

| Variable | Value |
|----------|-------|
| `REACT_APP_API_URL` | API Gateway endpoint (`api_endpoint` output) |
| `REACT_APP_AUTH_ENABLED` | `true` |
| `REACT_APP_USER_POOL_ID` | `user_pool_id` output |
| `REACT_APP_USER_POOL_CLIENT_ID` | `user_pool_client_id` output |
| `REACT_APP_COGNITO_DOMAIN` | `cognito_domain` output |
| `REACT_APP_AWS_REGION` | The deployment region |

## Adding users

Administrators create users with the CLI. Cognito emails a temporary password.

Get the pool ID from the Terraform outputs of the environment you deployed:

```bash
cd infrastructure/terraform
terraform output -raw user_pool_id
```

Use the pool that Terraform created (`<name_prefix>-users`, for example
`strands-rag-dev-users` in `dev`). Do not add users to a pool created outside
Terraform.

Create the user. The pool signs users in by email, so `--username` is the email
address:

```bash
aws cognito-idp admin-create-user \
  --user-pool-id <user_pool_id> \
  --username user@example.com \
  --user-attributes Name=email,Value=user@example.com Name=email_verified,Value=true \
  --desired-delivery-mediums EMAIL
```

The user opens the app, is redirected to managed login, enters the temporary
password, and sets a permanent one. Cognito requires that password change on
first sign-in. Check the status without changing the account:

```bash
cd infrastructure/terraform
POOL_ID="$(terraform output -raw user_pool_id)"
read -r -p "Cognito email: " COGNITO_EMAIL
aws cognito-idp admin-get-user --user-pool-id "$POOL_ID" --username "$COGNITO_EMAIL"
```

`UserStatus` is `FORCE_CHANGE_PASSWORD` until the first sign-in, then `CONFIRMED`.
The command above is read-only. If the user is absent, an administrator can
create the dev user with this user-run command:

```bash
aws cognito-idp admin-create-user \
  --user-pool-id "$POOL_ID" \
  --username "$COGNITO_EMAIL" \
  --user-attributes "Name=email,Value=$COGNITO_EMAIL" "Name=email_verified,Value=true" \
  --desired-delivery-mediums EMAIL
```

For an existing user who needs a permanent password reset, an administrator can
enter the password without echoing it and run:

```bash
read -r -s -p "New permanent password: " NEW_PASSWORD; printf '\n'
aws cognito-idp admin-set-user-password \
  --user-pool-id "$POOL_ID" \
  --username "$COGNITO_EMAIL" \
  --password "$NEW_PASSWORD" \
  --permanent
unset NEW_PASSWORD
```

The create and reset commands change Cognito and were not run by this task.
There is no command that both creates or recovers a user and is non-mutating.
Use the Terraform output for the deployed environment so the email is checked
against the correct pool.

Other operations:

- **Resend the invitation**: add `--message-action RESEND` to the create command.
- **Remove a user**: `aws cognito-idp admin-delete-user --user-pool-id "$POOL_ID" --username "$COGNITO_EMAIL"`.
- **Force a reset on next sign-in**: `aws cognito-idp admin-reset-user-password --user-pool-id "$POOL_ID" --username "$COGNITO_EMAIL"`.
- **List users**: `aws cognito-idp list-users --user-pool-id "$POOL_ID"`.

## Email delivery

Email uses Cognito's default sender. It needs no SES setup and sends from a
Cognito address. Cognito limits the daily send volume on this sender. Switch to
Amazon SES (`email_sending_account = "DEVELOPER"` with a verified SES identity)
before inviting many users.

## Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| `Incorrect username or password` | This is a Cognito user or credential problem, not a callback problem. Check that the email exists in this pool, that the password belongs to this account, and that a temporary password has not expired. Use `admin-get-user` to check `UserStatus`; an invited user may still be `FORCE_CHANGE_PASSWORD`. |
| `Could not reset password for the account` | Cognito could not find or reset the requested user in this pool, or the account is not in a resettable state. Check the exact Terraform `user_pool_id`, email username, and user status before using the administrator reset command. |
| `401 {"message":"Unauthorized"}` from `/chat` | Missing or expired ID token, or issuer and client ID do not match the Terraform outputs. Check `REACT_APP_USER_POOL_CLIENT_ID`. |
| `Missing Cognito configuration: ...` in the browser console | A `REACT_APP_USER_POOL_*` or `REACT_APP_COGNITO_DOMAIN` value was not set at build time. Rebuild with all values. |
| Hosted sign-in shows `redirect_mismatch` | This is a client configuration problem. The browser origin must exactly match the deployed app client's callback and logout URL. The current dev deployment uses the CloudFront origin from Terraform. |
| The app immediately shows a callback/sign-in error | The browser returned from Cognito but Amplify did not obtain a session. Check the deployed client ID, domain, authorization-code settings, and callback URL. The app does not loop back to managed login for an OAuth callback error. |
| Invitation email never arrives | Check the spam folder and the address. The Cognito default sender has a daily cap. Resend with `--message-action RESEND`. |
| Sign-in page has no sign-up link | Expected. Invite-only sign-up hides self-registration. |
| Sign-in works locally but the app never asks for it | Local mode bypasses auth. Use a serverless build (`REACT_APP_API_URL` set to the API endpoint). |

## Local development

`api_server.py` and the local frontend build do not check tokens. The Cognito
pool and user-pool authorizer exist only in the deployed API Gateway. See
[SERVERLESS_LOCAL.md](SERVERLESS_LOCAL.md) for local serverless emulation,
which also runs without auth.
