# ruff: noqa
# fmt: off
# The incident 42871909 field-key checker, copied byte for byte from
# docs/security/gitguardian-incident-42871909.md (section "The checker"); a test keeps
# them identical. Usage: python3 field_key_check.py env|stdin. Prints one word.
import base64,binascii,hashlib,hmac,os,sys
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
out("OK" if any(hmac.compare_digest(v,x) for x in c) else "NON-CANONICAL")
