# GitGuardian incident 42871909: evidence and verification procedure

**Status: open.** Do not ignore or resolve the incident until the verification below has
been completed for every environment, and its results recorded at the end of this file.

## What was flagged

A Fernet-shaped value assigned to `GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY` in the unit test
`services/platform/tests/platform_core/test_client_ip.py`. It was used to build
production-profile settings in a test of client-IP handling.

The value itself is not reproduced here. Its SHA-256 fingerprint (of the exact string as
committed) is:

`b8a0d1a281da4f47be7766b472f5dc748d2461a6e86aa6dc3fa59e0db398f7ef`

## Evidence that it is a test value

| Evidence | How it was checked |
|---|---|
| It decodes to the ASCII text `foobarfoobarfoobarfoobarfoobar12` (32 bytes): a placeholder pattern, not random key material | base64-decoded locally; no key material is printed by this check |
| It appears in exactly three commits, all on the PR #3 branch and all in that one test file: `d36436d` (added, 2026-12-08 16:42 +02:00), `635afa4`, `449f5b1` | `git grep` of the value in every commit of the repository |
| It was removed from the tree 8 minutes later, in `5907ff9`; the test now generates a random key per run | `git show 5907ff9` |
| It has never been on `main`, and PR #3 has never been merged, so no deployment from this repository has contained it | `git grep` on `origin/main`: 0 occurrences; PR #3 state: open, not merged |
| No configuration file, compose file, CI workflow or `.env` template in the repository uses it | repository-wide search; those files use the separate, documented development key, which staging and production already refuse at startup |

### What the evidence cannot show

Whether someone copied the value into a real environment by hand. Until PR #3,
production-profile settings refused only the documented development key, **not this value**
(see "Hardening in place" below). That is why the verification below is required before the
incident is closed, and before PR #3 is deployed.

## Safe verification procedure (staging, then production)

The check runs where the secret already lives. It compares SHA-256 fingerprints and prints
only one of four fixed words. It never prints, stores or transmits the secret. Nobody
(including me) needs to see or receive the value.

### Rules

- Do **not** `echo`, `cat`, `printenv` or `env` the secret. Do not paste it anywhere, including a chat, a ticket or this file.
- Do **not** run the shell with tracing (`set -x`). Use a terminal session that is not recorded.
- Run the commands exactly as written. The checker reads the value from an environment variable or standard input, never from its command line.
- Share only the single word the checker prints.

### The checker

Read it before running it. It is the same Python one-liner in every variant. Its last
argument says where the value comes from: `env` reads the environment variable, `stdin`
reads standard input.

```
python3 -c 'import hashlib,hmac,os,sys
v=(os.environ.get("GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY","") if sys.argv[1]=="env" else sys.stdin.read()).strip()
f=hashlib.sha256(v.encode()).hexdigest()
T="b8a0d1a281da4f47be7766b472f5dc748d2461a6e86aa6dc3fa59e0db398f7ef"
D="fa948ea79c5d65f7ca0f481cd656f92402e037f66d13d5f9ef789bdf24bc053e"
print("NOT-SET" if not v else "TEST-VALUE" if hmac.compare_digest(f,T) else "DEV-KEY" if hmac.compare_digest(f,D) else "OK")' MODE
```

`T` is the fingerprint of the flagged test value. `D` is the fingerprint of the documented
development key, which must not be in production either. Below, `<checker>` means the quoted
program and `MODE` is `env` or `stdin`.

### Where to run it

Pick the variant that matches where the key is kept.

1. **In the running API container** (checks what the application actually uses):
   - Kubernetes: `kubectl exec deploy/<api-deployment> -n <namespace> -- python3 -c '<checker>' env`
   - Docker: `docker exec <api-container> python3 -c '<checker>' env`
2. **From a secret manager** (checks the stored value). Pipe it straight in, never to the screen:
   - AWS Secrets Manager: `aws secretsmanager get-secret-value --secret-id <id> --query SecretString --output text | python3 -c '<checker>' stdin`
   - Vault: `vault kv get -field=<field> <path> | python3 -c '<checker>' stdin`
   - Kubernetes Secret: `kubectl get secret <name> -n <ns> -o jsonpath='{.data.<key>}' | base64 -d | python3 -c '<checker>' stdin`
3. **From an env file on a host:** `grep '^GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY=' <file> | cut -d= -f2- | python3 -c '<checker>' stdin`

If the key is a JSON field inside a larger secret, extract that one field with your secret
manager's own field selector before piping. Do not print the whole secret. If the file
quotes the value, remove the quotes in the pipeline (`| tr -d '"'`).

### What the result means

| Output | Meaning | Action |
|---|---|---|
| `OK` | The key is neither the test value nor the development key | Record it; nothing to rotate |
| `TEST-VALUE` | The flagged value is in use | **Stop.** Treat the incident as a real exposure: generate a new key, re-encrypt the protected fields under it (a planned key rotation, not a config swap, or encrypted data becomes unreadable), then resolve the incident as remediated |
| `DEV-KEY` | The documented development key is in use (the app should have refused to start in staging/production) | Stop and report; rotate as above |
| `NOT-SET` | The variable is not where you looked | Run the variant for the place the key really comes from |

Run it for **every** environment and every replica set that has its own configuration:
staging, production, and any preview or disaster-recovery environment.

## Closing the incident (after every environment shows `OK`)

1. Record the results below.
2. In the GitGuardian dashboard, open incident 42871909 and check that every occurrence is
   in `test_client_ip.py` in commits `d36436d`, `635afa4` or `449f5b1`. Anything else is a
   different leak: stop.
3. Close it with **Ignore, reason: Test credential**, adding a note that links to this
   file. (**Resolve** is for real secrets that were rotated.)
4. On PR #3, clear the failing **GitGuardian Security Checks** with *Skip: test
   credential*, or re-run it from the dashboard.

## Hardening in place

From PR #3 on, staging and production refuse to start if `field_encryption_key` is this
value. The check compares its SHA-256 fingerprint (`_KNOWN_PUBLIC_FIELD_ENCRYPTION_KEY_SHA256`
in `app/platform_core/configuration/settings.py`), so the value itself is not in the code,
and the error message contains neither the value nor its fingerprint. This prevents future
use. It does **not** replace the verification above: a deployment already running with the
value would fail to start after upgrading, so check before deploying.

## Results

| Environment | Where checked (variant) | Result | Checked by | Date |
|---|---|---|---|---|
| staging | | | | |
| production | | | | |
