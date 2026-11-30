# Tailscale subnet router (`apps/tailscale-router.yaml`)

`tars-router` joins the tailnet and advertises two LAN addresses, so my phone and laptop
can open `*.case.local` / `*.tars.local` names from anywhere:

| Route | What it is |
|---|---|
| `192.168.8.1/32` | GL.iNet router, the DNS server that answers `case.local` / `tars.local` |
| `192.168.8.250/32` | Nginx Proxy Manager; every `*.case.local` / `*.tars.local` name resolves here |

Nothing else on the LAN is reachable through it. Shared-in users (Gabe and the
`homebrew` share) don't get subnet routes; they only see devices shared with them.

## Setup (once, in this order: the pod won't start until step 3 is done)

### 1. Policy (admin console → Access controls), done 2026-11-30

Add a tag owner and auto-approve its two routes:

```jsonc
"tagOwners": {
  "tag:homelab-router": ["autogroup:admin", "ehulle117@gmail.com"],
},
"autoApprovers": {
  "routes": {
    "192.168.8.1/32":   ["tag:homelab-router"],
    "192.168.8.250/32": ["tag:homelab-router"],
  },
},
```

No extra grant: `group:admin`'s existing `"*:*"` ACL already reaches the routes. Don't
add an `autogroup:member` grant: the tailnet has other members (the Satisfactory and
Plex groups), and that would hand them DNS plus every `*.case.local` service.

### 2. Auth key

**Settings → Keys → Generate auth key**: not reusable, **pre-approved**. The pod asks for
`tag:homelab-router` itself, and tagged devices don't expire.

### 3. Secret

```sh
kubectl create secret generic tailscale-router-auth --namespace apps \
  --from-literal=TS_AUTHKEY='tskey-auth-…'
```

### 4. Deploy

Push the manifest and let Argo CD sync it. Check that it's up and advertising:

```sh
kubectl -n apps exec deploy/tailscale-router -- tailscale status
```

### 5. Split DNS (admin console → DNS → Nameservers → Add nameserver → Custom)

Nameserver `192.168.8.1`, **Restrict to domain** on, for `case.local` and again for
`tars.local`.

### 6. Test

On the phone, with WiFi off and Tailscale on, open `http://homeassist.case.local`.

To turn it off: delete the `tars-router` machine in the admin console, or scale the
Deployment to 0 by removing the file.
