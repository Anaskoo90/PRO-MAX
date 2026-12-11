# GitGuardian incident 42871909: evidence and verification procedure

## Current status (updated 2026-12-11)

| Item | State |
|---|---|
| GitGuardian incident 42871909 | **Ignored, reason: Test credential.** The Activity log shows the repository owner setting this three times, with two reopens in between; the last action is Ignored. Timestamps as the dashboard displays them: 2026-12-09 22:26, 22:26 and 22:35. The dashboard does not show a time zone; it appears to be UTC+02:00, because it shows the incident's occurred date as 2026-12-08 16:42, the author time of `d36436d` at +02:00. In UTC that is about 20:26 and 20:35. Locations (2, both checked 2026-12-11): `d36436d` (value added) and `5907ff9` (value removed), both in `services/platform/tests/platform_core/test_client_ip.py`. Tags "Test file" and "Publicly exposed" |
| PR #3 | **Merged** on 2026-12-09 21:33:56 UTC: final head `86263fb`, merge commit `dfa8f58` |
| GitGuardian Security Checks on PR #3 | Failed on every head from `449f5b1` to `9e6175e` (last failure 2026-12-09 17:51 UTC); **passed** on `b31ac04` (20:33 UTC, 32 commits scanned) and on the final head `86263fb` (21:05 UTC) |
| The flagged value in Git history | **Still present** in commits `d36436d`, `635afa4` and `449f5b1`, which are now part of `main`'s history in a public repository. It is not in the current tree of `main`. History has not been rewritten, and is not going to be |
| Environment verification (staging, production) | **Open.** Not yet run; see "Results" at the end of this file |

The value is a test credential: it was never generated as key material and no repository
configuration uses it (see the evidence below). It remains readable in history, so it must
never be used as a real key, and the application refuses it (see "Hardening in place"). The
GitGuardian classification records that judgement; it does not replace the environment check
below, which is still required.

## What was flagged

A Fernet-shaped value assigned to `GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY` in the unit test
`services/platform/tests/platform_core/test_client_ip.py`. It was used to build
production-profile settings in a test of client-IP handling.

The value itself is not reproduced here. The SHA-256 of its decoded 32 key bytes is:

`fd333ce2ab597292eb191c37f59910119d58d213a06e68d07820dafc3a50a640`

## Evidence that it is a test value

| Evidence | How it was checked |
|---|---|
| Its 32 decoded bytes are printable ASCII: a short English word repeated, ending in two digits. That is a hand-typed placeholder, not random key material: it uses only 7 distinct byte values, where a randomly generated 32-byte key typically has 27 to 31 | base64-decoded locally; neither the value nor its decoded text is reproduced here, and the check prints no key material |
| It appears in exactly three commits, all from the PR #3 branch and all in that one test file: `d36436d` (added, 2026-12-08 16:42 +02:00), `635afa4`, `449f5b1` | `git grep` of the value in every commit of the repository |
| It was removed from the tree 8 minutes later, in `5907ff9`; the test now generates a random key per run | `git show 5907ff9` |
| Since PR #3 was merged (2026-12-09), those three commits are in `main`'s history, but the value is not in the tree of any later commit, including PR #3's merge commit `dfa8f58` and `main` at `41496c6`. A build from `main` therefore does not contain it | fingerprint search of every commit reachable from `origin/main` (2026-12-11): matches only in `d36436d`, `635afa4`, `449f5b1`; none at `HEAD` |
| No configuration file, compose file, CI workflow or `.env` template in the repository uses it | repository-wide search; those files use the separate, documented development key, which staging and production already refuse at startup |

### What the evidence cannot show

Whether someone copied the value into a real environment by hand. Before PR #3,
production-profile settings refused only the documented development key, **not this value**
(see "Hardening in place" below). Because the value stays readable in public history, that
question cannot be closed by the GitGuardian classification. The verification below is
therefore still required for every environment, and must be done before any build containing
PR #3 is deployed there.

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
reads standard input (one trailing newline from the pipe is ignored).

It compares the **decoded key bytes**, not the text. One key can be written several ways in
base64, and an earlier version of this checker, which compared text, missed them (review
finding F2). It prints exactly one word; never the key, its bytes or a fingerprint.

```
python3 -c 'import base64,binascii,hashlib,hmac,os,sys
m=sys.argv[1];v=os.environ.get("GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY","") if m=="env" else sys.stdin.read()
v=v[:-1] if m=="stdin" and v.endswith("\n") else v
T="fd333ce2ab597292eb191c37f59910119d58d213a06e68d07820dafc3a50a640"
D="84e0c0eafaa95a34c293f278ac52e45ce537bab5e752a00e6959a13ae103b65a"
def out(w): print(w); sys.exit(0)
not v.strip() and out("NOT-SET")
try: b=base64.b64decode(v.strip().encode("ascii"),altchars=b"-_",validate=True)
except (binascii.Error,ValueError,UnicodeEncodeError): out("INVALID")
len(b)!=32 and out("INVALID")
f=hashlib.sha256(b).hexdigest()
hmac.compare_digest(f,T) and out("TEST-VALUE")
hmac.compare_digest(f,D) and out("DEV-KEY")
c=(base64.urlsafe_b64encode(b).decode(),base64.b64encode(b).decode())
out("OK" if any(hmac.compare_digest(v,x) for x in c) else "NON-CANONICAL")' MODE
```

`T` and `D` are SHA-256 fingerprints of the decoded 32 key bytes of the flagged test value
and of the documented development key. Below, `<checker>` means the quoted program and `MODE`
is `env` or `stdin`. The program is tested automatically against every case in this document
(`services/platform/tests/platform_core/test_incident_checker_doc.py`).

**Also check `ENVIRONMENT`** in the same place (not a secret): it must be exactly `staging` or
`production`. From PR #3 on, the application refuses to start without it; before PR #3, a
missing value silently skipped every staging/production check (review finding F4).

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
| `TEST-VALUE` | The flagged value is in use, in any spelling | **Stop.** Treat the incident as a real exposure. Do not swap the key: MFA secrets are encrypted under it, and a swap without re-encryption locks every MFA user out (recovery codes included). Plan a tested re-encryption first, then resolve the incident as remediated |
| `DEV-KEY` | The documented development key is in use, in any spelling | Stop and report; same rule as above: no key change without a tested re-encryption |
| `NOT-SET` | The variable is not where you looked | Run the variant for the place the key really comes from |
| `NON-CANONICAL` | A legitimate key, written in a non-standard base64 spelling (whitespace, wrong padding, mixed alphabets or non-zero unused bits). PR #3 refuses to start with it | **Do not generate a new key.** The same key bytes must be rewritten in canonical form (no re-encryption needed); this changes a production secret, so plan it and get approval |
| `INVALID` | Not a Fernet key at all (or not the value you meant to check) | Find out what is really stored before deploying |

Run it for **every** environment and every replica set that has its own configuration:
staging, production, and any preview or disaster-recovery environment.

## Closing the incident

| Step | State |
|---|---|
| 1. Run the checker in every environment and record the results below | **Open** |
| 2. In the dashboard, confirm every occurrence is in `test_client_ip.py` and comes from the commits that added or removed the test value (anything else is a different leak: stop) | Done 2026-12-11: the Locations tab lists exactly 2 occurrences, both in `services/platform/tests/platform_core/test_client_ip.py`: `d36436d` (added) and `5907ff9` (removed). `635afa4` and `449f5b1` carried the value unchanged, so they are not separate locations |
| 3. Classify as **Ignore, reason: Test credential** (**Resolve** is for real secrets that were rotated) | Done: the Activity log shows Ignored / Test credential, last set at 2026-12-09 22:35 dashboard time (about 20:35 UTC; time zone inferred, see "Current status"). No note linking to this file has been added to the incident |
| 4. Clear the failing GitGuardian check on PR #3 | Done: no re-run or skip was needed. The pull-request check scans every commit in the PR, so it failed on each push while `d36436d` was in range and the incident was untriaged. The first classification was at about 20:26 UTC, and the next scans passed: `b31ac04` at 20:33 UTC, then `86263fb` at 21:05 UTC |

If step 1 returns `TEST-VALUE` or `DEV-KEY` anywhere, reopen the incident in GitGuardian and
follow the "Action" column in "What the result means"; the Test credential classification
would then be wrong.

## Hardening in place

From PR #3 on, staging and production refuse to start if `field_encryption_key` is this
value or the documented development key, in any spelling. The check compares the SHA-256 of
the decoded key bytes (`_KNOWN_PUBLIC_FIELD_ENCRYPTION_KEY_SHA256` in
`app/platform_core/configuration/settings.py`), so the value itself is not in the code; every
environment also refuses non-canonical spellings, and validation errors never echo values. This prevents future
use. It does **not** replace the verification above: a deployment already running with the
value would fail to start after upgrading, so check before deploying.

## Results

| Environment | Where checked (variant) | Result | Checked by | Date |
|---|---|---|---|---|
| staging | | | | |
| production | | | | |
